"""Check prepared InVEST inputs for problems that ``invest validate`` misses.

``invest validate`` checks that files open, that required inputs are
present, that CSVs have the required columns, that spatial inputs are
projected (when the spec requires it), and that they overlap.  It does not
check that:

* the inputs *cover* the analysis extent (not just overlap it);
* the spatial inputs share one coordinate reference system;
* rasters have a nodata value, and how much of the analysis extent is
  nodata;
* integer inputs (LULC, soil groups) really are stored as integers;
* every LULC code in an integer raster is in the table indexed by
  ``lucode`` (a missing code fails the run part-way through, not at
  validation);
* raster resolutions are reasonably close to each other.

This script checks those things and writes a report.

Usage::

    invest getspec --json <model_id> > spec.json
    python check_inputs.py --spec spec.json --datastack <datastack.json> \
        [--extent-vector <aoi_or_watersheds.shp>] [--report report.md]

``--extent-vector`` is the area the analysis must cover (for hydrological
models, the whole watersheds; for distance-effect models, the buffered AOI).
If it is omitted, coverage is not checked.

Exit code: 0 if there are no errors (warnings allowed), 1 if there are
errors, 2 if the inputs couldn't be read.

Requires GDAL's Python bindings and numpy (present in any natcap.invest
environment).  It only reads files; it never changes them.
"""
import argparse
import csv
import json
import math
import os
import sys

import numpy
from osgeo import gdal
from osgeo import ogr
from osgeo import osr

gdal.UseExceptions()
ogr.UseExceptions()
osr.UseExceptions()

LULC_INDEX_COLUMNS = {'lucode'}
# Pixel sizes differing by more than this factor get a warning.
RESOLUTION_RATIO_WARNING = 2.0
# Warn if more than this fraction of the extent vector's bounding box is
# nodata in a raster.
NODATA_FRACTION_WARNING = 0.25
INTEGER_GDAL_TYPES = {
    gdal.GDT_Byte, gdal.GDT_UInt16, gdal.GDT_Int16, gdal.GDT_UInt32,
    gdal.GDT_Int32}
for _name in ('GDT_Int8', 'GDT_UInt64', 'GDT_Int64'):
    if hasattr(gdal, _name):
        INTEGER_GDAL_TYPES.add(getattr(gdal, _name))


class Report:
    """Collects findings."""

    def __init__(self):
        self.errors = []
        self.warnings = []
        self.info = []

    def error(self, message):
        self.errors.append(message)

    def warn(self, message):
        self.warnings.append(message)

    def note(self, message):
        self.info.append(message)

    def markdown(self):
        lines = ['# Input check report', '']
        for title, items in (('Errors', self.errors),
                             ('Warnings', self.warnings),
                             ('Details', self.info)):
            lines.append(f'## {title} ({len(items)})')
            lines.append('')
            lines.extend(f'- {item}' for item in items)
            if not items:
                lines.append('- none')
            lines.append('')
        return '\n'.join(lines)


def _resolve(value, base_dir):
    value = os.path.expandvars(os.path.expanduser(value))
    if not os.path.isabs(value):
        value = os.path.join(base_dir, value)
    return os.path.normpath(value)


def _srs_from_wkt(wkt):
    if not wkt:
        return None
    srs = osr.SpatialReference()
    srs.ImportFromWkt(wkt)
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return srs


def _srs_label(srs):
    if srs is None:
        return 'no CRS'
    name = srs.GetName() or 'unnamed CRS'
    auth = srs.GetAuthorityName(None)
    code = srs.GetAuthorityCode(None)
    return f'{name} ({auth}:{code})' if auth and code else name


def describe_raster(path):
    dataset = gdal.Open(path)
    band = dataset.GetRasterBand(1)
    gt = dataset.GetGeoTransform()
    xs = [gt[0], gt[0] + gt[1] * dataset.RasterXSize]
    ys = [gt[3], gt[3] + gt[5] * dataset.RasterYSize]
    info = {
        'kind': 'raster',
        'srs': _srs_from_wkt(dataset.GetProjection()),
        'bbox': (min(xs), min(ys), max(xs), max(ys)),
        'pixel_size': (abs(gt[1]), abs(gt[5])),
        'rotated': gt[2] != 0 or gt[4] != 0,
        'size': (dataset.RasterXSize, dataset.RasterYSize),
        'datatype': band.DataType,
        'nodata': band.GetNoDataValue(),
        'bands': dataset.RasterCount,
    }
    return info


def describe_vector(path):
    dataset = gdal.OpenEx(path, gdal.OF_VECTOR)
    layer = dataset.GetLayer()
    minx, maxx, miny, maxy = layer.GetExtent()
    return {
        'kind': 'vector',
        'srs': layer.GetSpatialRef(),
        'bbox': (minx, miny, maxx, maxy),
        'feature_count': layer.GetFeatureCount(),
        'geometry_type': ogr.GeometryTypeToName(layer.GetGeomType()),
    }


def _transform_bbox(bbox, source_srs, target_srs):
    """Transform a bbox between CRSs (densified edges)."""
    if source_srs is None or target_srs is None or \
            source_srs.IsSame(target_srs):
        return bbox
    source = osr.SpatialReference(source_srs.ExportToWkt())
    target = osr.SpatialReference(target_srs.ExportToWkt())
    source.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    target.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    transform = osr.CoordinateTransformation(source, target)
    return transform.TransformBounds(*bbox, 21)


def _bbox_contains(outer, inner, tolerance):
    return (outer[0] <= inner[0] + tolerance and
            outer[1] <= inner[1] + tolerance and
            outer[2] >= inner[2] - tolerance and
            outer[3] >= inner[3] - tolerance)


def nodata_fraction_in_bbox(path, info, bbox):
    """Fraction of pixels inside ``bbox`` (raster CRS) that are nodata."""
    gt_x0, gt_y0 = info['bbox'][0], info['bbox'][3]
    px, py = info['pixel_size']
    col0 = max(0, int(math.floor((bbox[0] - gt_x0) / px)))
    col1 = min(info['size'][0], int(math.ceil((bbox[2] - gt_x0) / px)))
    row0 = max(0, int(math.floor((gt_y0 - bbox[3]) / py)))
    row1 = min(info['size'][1], int(math.ceil((gt_y0 - bbox[1]) / py)))
    if col1 <= col0 or row1 <= row0:
        return None
    dataset = gdal.Open(path)
    band = dataset.GetRasterBand(1)
    nodata = info['nodata']
    total = 0
    missing = 0
    block_rows = max(1, min(row1 - row0, 2 ** 22 // max(1, col1 - col0)))
    for row in range(row0, row1, block_rows):
        n_rows = min(block_rows, row1 - row)
        array = band.ReadAsArray(col0, row, col1 - col0, n_rows)
        invalid = numpy.zeros(array.shape, dtype=bool)
        if numpy.issubdtype(array.dtype, numpy.floating):
            invalid |= numpy.isnan(array)
        if nodata is not None:
            invalid |= numpy.isclose(array, nodata)
        total += array.size
        missing += int(invalid.sum())
    return missing / total if total else None


def unique_values(path, nodata, limit=10000):
    """Unique non-nodata values of band 1 (stops after ``limit`` values)."""
    dataset = gdal.Open(path)
    band = dataset.GetRasterBand(1)
    values = set()
    block_x, block_y = band.GetBlockSize()
    n_cols, n_rows = dataset.RasterXSize, dataset.RasterYSize
    rows_per_read = max(block_y, 2 ** 22 // max(1, n_cols))
    for row in range(0, n_rows, rows_per_read):
        array = band.ReadAsArray(0, row, n_cols, min(rows_per_read,
                                                     n_rows - row))
        array = array[~numpy.isnan(array)] if numpy.issubdtype(
            array.dtype, numpy.floating) else array.ravel()
        if nodata is not None:
            array = array[~numpy.isclose(array, nodata)]
        values.update(numpy.unique(array).tolist())
        if len(values) > limit:
            break
    return values


def read_index_column(path, index_col):
    """Return the values in ``index_col`` of a CSV (case-insensitive)."""
    with open(path, newline='', encoding='utf-8-sig') as csv_file:
        reader = csv.reader(csv_file)
        header = [h.strip().lower() for h in next(reader)]
        if index_col.lower() not in header:
            return None, header
        index = header.index(index_col.lower())
        values = [row[index].strip() for row in reader
                  if len(row) > index and row[index].strip()]
    return values, header


def main(user_args=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--spec', required=True,
                        help='Output of `invest getspec --json <model_id>`')
    parser.add_argument('--datastack', required=True)
    parser.add_argument('--extent-vector',
                        help='Vector of the area the inputs must cover')
    parser.add_argument('--report', help='Write a Markdown report here')
    args = parser.parse_args(user_args)

    report = Report()
    try:
        with open(args.spec, encoding='utf-8') as spec_file:
            spec = json.load(spec_file)
        datastack_path = os.path.abspath(args.datastack)
        with open(datastack_path, encoding='utf-8') as ds_file:
            datastack = json.load(ds_file)
    except Exception as error:  # noqa
        print(f'Could not read the spec or datastack: {error}',
              file=sys.stderr)
        return 2
    datastack_dir = os.path.dirname(datastack_path)
    ds_args = datastack['args']
    spec_args = spec['args']

    spatial = {}
    tables = {}
    for arg_id, value in ds_args.items():
        arg_spec = spec_args.get(arg_id)
        if arg_spec is None or not isinstance(value, str) or not value:
            continue
        arg_type = arg_spec.get('type')
        if arg_type not in ('raster', 'vector', 'csv'):
            continue
        if '://' in value or value.startswith('/vsi'):
            report.note(f'`{arg_id}`: remote path, not checked: {value}')
            continue
        path = _resolve(value, datastack_dir)
        if not os.path.exists(path):
            report.error(f'`{arg_id}`: file not found: {path}')
            continue
        try:
            if arg_type == 'raster':
                spatial[arg_id] = dict(describe_raster(path), path=path,
                                       spec=arg_spec)
            elif arg_type == 'vector':
                spatial[arg_id] = dict(describe_vector(path), path=path,
                                       spec=arg_spec)
            else:
                tables[arg_id] = dict(path=path, spec=arg_spec)
        except Exception as error:  # noqa
            report.error(f'`{arg_id}`: could not open {path}: {error}')

    # --- Per-input checks -------------------------------------------------
    for arg_id, info in spatial.items():
        srs = info['srs']
        label = f'`{arg_id}` ({os.path.basename(info["path"])})'
        detail = f'{label}: {_srs_label(srs)}'
        if info['kind'] == 'raster':
            detail += (f', {info["size"][0]}x{info["size"][1]} px, pixel '
                       f'{info["pixel_size"][0]:g} x {info["pixel_size"][1]:g}'
                       f', {gdal.GetDataTypeName(info["datatype"])}, '
                       f'nodata={info["nodata"]}')
        else:
            detail += (f', {info["feature_count"]} '
                       f'{info["geometry_type"]} features')
        report.note(detail)

        if srs is None:
            report.error(f'{label} has no coordinate reference system.')
        elif info['spec'].get('projected') and not srs.IsProjected():
            report.error(f'{label} must be in a projected CRS (it is '
                         f'{_srs_label(srs)}).')
        elif srs.IsProjected():
            units = srs.GetLinearUnitsName()
            wanted = info['spec'].get('projection_units')
            if wanted and wanted.lower() not in units.lower():
                report.error(f'{label} must have linear units of {wanted} '
                             f'(it has {units}).')
            elif units.lower() not in ('metre', 'meter', 'm'):
                report.warn(f'{label} has linear units of {units}. Most '
                            'InVEST distance and area parameters assume '
                            'metres.')

        if info['kind'] != 'raster':
            continue
        if info['rotated']:
            report.error(f'{label} is rotated (non-north-up). Warp it to a '
                         'north-up grid.')
        if info['nodata'] is None:
            report.warn(f'{label} has no nodata value. Any fill value in '
                        'the file (e.g. -9999, 0 or 255) will be treated as '
                        'real data.')
        if info['spec'].get('data_type') == 'integer' and \
                info['datatype'] not in INTEGER_GDAL_TYPES:
            report.error(f'{label} must contain integers but is stored as '
                         f'{gdal.GetDataTypeName(info["datatype"])}. '
                         'Convert it to an integer type after checking the '
                         'values are whole numbers.')

    # --- Consistency between inputs ---------------------------------------
    srs_groups = {}
    for arg_id, info in spatial.items():
        if info['srs'] is not None:
            key = next((k for k in srs_groups
                        if srs_groups[k][0].IsSame(info['srs'])), None)
            if key is None:
                key = _srs_label(info['srs'])
                srs_groups[key] = (info['srs'], [])
            srs_groups[key][1].append(arg_id)
    if len(srs_groups) > 1:
        listing = '; '.join(f'{k}: {", ".join(v[1])}'
                            for k, v in srs_groups.items())
        message = f'Spatial inputs use {len(srs_groups)} different CRSs ({listing}).'
        if spec.get('different_projections_ok'):
            report.warn(message + ' This model reprojects them, but one '
                        'shared CRS is safer.')
        else:
            report.error(message + ' This model needs them all in one CRS.')

    rasters = {k: v for k, v in spatial.items() if v['kind'] == 'raster'}
    if len(rasters) > 1:
        sizes = {k: max(v['pixel_size']) for k, v in rasters.items()}
        smallest = min(sizes.values())
        largest = max(sizes.values())
        if smallest > 0 and largest / smallest > RESOLUTION_RATIO_WARNING:
            listing = ', '.join(f'`{k}` {v:g}' for k, v in sizes.items())
            report.warn(f'Raster resolutions differ by more than '
                        f'{RESOLUTION_RATIO_WARNING:g}x ({listing}). The model '
                        'will resample them to one pixel size; check that this '
                        'is intended.')

    # --- Coverage of the analysis extent ----------------------------------
    if args.extent_vector:
        try:
            extent = describe_vector(os.path.abspath(args.extent_vector))
        except Exception as error:  # noqa
            report.error(f'Could not open the extent vector: {error}')
            extent = None
        if extent is not None:
            report.note(f'Extent vector: {_srs_label(extent["srs"])}, bbox '
                        f'{tuple(round(v, 3) for v in extent["bbox"])}')
            # Only rasters need to cover the extent. Vector inputs are
            # features (points, lines, polygons) that only need to overlap
            # it, which `invest validate` already checks.
            for arg_id, info in rasters.items():
                label = f'`{arg_id}`'
                try:
                    target_bbox = _transform_bbox(
                        extent['bbox'], extent['srs'], info['srs'])
                except Exception as error:  # noqa
                    report.warn(f'{label}: could not compare with the '
                                f'extent vector: {error}')
                    continue
                if not _bbox_contains(info['bbox'], target_bbox,
                                      max(info['pixel_size'])):
                    report.error(f'{label} does not fully cover the analysis '
                                 'extent. Its bounding box stops short of the '
                                 'extent vector\'s.')
                fraction = nodata_fraction_in_bbox(
                    info['path'], info, target_bbox)
                if fraction is None:
                    report.error(f'{label} has no pixels inside the '
                                 'analysis extent.')
                elif fraction > NODATA_FRACTION_WARNING:
                    report.warn(f'{label}: {fraction:.0%} of the pixels '
                                'inside the analysis extent\'s bounding '
                                'box are nodata. Some of this may be '
                                'outside the extent polygon itself (e.g. '
                                'sea); check for gaps or voids.')
                else:
                    report.note(f'{label}: {fraction:.1%} nodata inside '
                                'the analysis extent\'s bounding box.')

    # --- LULC codes vs tables ---------------------------------------------
    lulc_rasters = {
        k: v for k, v in rasters.items()
        if v['spec'].get('data_type') == 'integer' and
        any(word in k.lower() for word in ('lulc', 'landcover', 'land_use'))}
    lulc_tables = {k: v for k, v in tables.items()
                   if str(v['spec'].get('index_col', '')).lower()
                   in LULC_INDEX_COLUMNS}
    for table_id, table in lulc_tables.items():
        index_col = table['spec']['index_col']
        try:
            codes, header = read_index_column(table['path'], index_col)
        except Exception as error:  # noqa
            report.error(f'`{table_id}`: could not read: {error}')
            continue
        if codes is None:
            report.error(f'`{table_id}` has no `{index_col}` column '
                         f'(columns: {", ".join(header)}).')
            continue
        duplicates = sorted({c for c in codes if codes.count(c) > 1})
        if duplicates:
            report.error(f'`{table_id}`: duplicate `{index_col}` values: '
                         f'{", ".join(duplicates)}')
        try:
            table_codes = {int(float(c)) for c in codes}
        except ValueError:
            report.error(f'`{table_id}`: `{index_col}` has non-integer '
                         'values.')
            continue
        for raster_id, info in lulc_rasters.items():
            raster_codes = unique_values(info['path'], info['nodata'])
            raster_codes = {int(v) for v in raster_codes
                            if float(v).is_integer()}
            missing = sorted(raster_codes - table_codes)
            unused = sorted(table_codes - raster_codes)
            if missing:
                report.error(f'`{raster_id}` has codes missing from '
                             f'`{table_id}`: {missing}. The model will fail '
                             'on these.')
            else:
                report.note(f'All {len(raster_codes)} codes in '
                            f'`{raster_id}` are in `{table_id}`.')
            if unused:
                report.note(f'`{table_id}` has codes not present in '
                            f'`{raster_id}` (harmless): {unused[:30]}'
                            f'{" ..." if len(unused) > 30 else ""}')

    text = report.markdown()
    print(text)
    if args.report:
        with open(args.report, 'w', encoding='utf-8') as report_file:
            report_file.write(text)
    return 1 if report.errors else 0


if __name__ == '__main__':
    sys.exit(main())
