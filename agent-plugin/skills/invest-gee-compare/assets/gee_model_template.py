"""@@MODEL_TITLE@@ (`@@MODEL_ID@@`) reimplemented in Google Earth Engine.

Mirrors:   natcap.invest @@INVEST_VERSION@@, `@@MODEL_MODULE@@`
Approach:  @@APPROACH@@
Mode:      @@MODE@@
Generated: @@DATE@@ by the invest-gee-compare skill; edit freely, but keep
           the `# MIRRORS:` and `# DEVIATION:` comments up to date.

Known deviations from InVEST (each is also marked `# DEVIATION:` below):
@@DEVIATIONS@@

Outputs are computed server-side, then downloaded onto the *exact* grid of
the matching InVEST output (CRS, transform, size), so that
`compare_outputs.py` compares pixel-for-pixel without resampling.

Usage::

    python @@SCRIPT_NAME@@ --project <gcp-project> [--out-dir gee_outputs]
        [--only <output>,<output>] [--print-graph]

Requires `earthengine-api` and the GDAL Python bindings (install
`earthengine-api` into the InVEST environment).  Authenticate first with
`earthengine authenticate`.
"""
import argparse
import json
import logging
import os
import sys

import ee
import numpy
from osgeo import gdal
from osgeo import osr

gdal.UseExceptions()
osr.UseExceptions()
LOGGER = logging.getLogger(os.path.splitext(os.path.basename(__file__))[0])

HERE = os.path.dirname(os.path.abspath(__file__))
INVEST_VERSION = "@@INVEST_VERSION@@"
NODATA = -9999.0  # Written to every exported float raster; masked pixels.

# Largest tile requested per computePixels call.  The API caps a request at
# 48 MB and 32768 px per side; 1024 x 1024 float64 x a few bands fits.
TILE_SIZE = 1024

# ---------------------------------------------------------------------------
# Model parameters: the same values used in the InVEST run (`run_@@MODEL_ID@@.py`
# or its datastack), so the two implementations differ only in code/data.
# ---------------------------------------------------------------------------
PARAMS = {
@@PARAMS_BODY@@
}

# ---------------------------------------------------------------------------
# Output grids.  Each GEE output is downloaded onto the grid of the InVEST
# raster named here (path relative to this script).  Vector outputs list the
# InVEST vector whose features are reduced over.
# ---------------------------------------------------------------------------
REFERENCE_GRIDS = {
@@REFERENCE_GRIDS_BODY@@
}


# ---------------------------------------------------------------------------
# Inputs.  Every dataset gets a short ASSUMES comment: what it is, units,
# scale factor, nodata/mask, resolution, time window, and version.  When an
# input is the InVEST input uploaded as an asset, say so and name the file.
# ---------------------------------------------------------------------------
def load_inputs():
    """Return a dict of ee.Image / ee.FeatureCollection / ee.Dictionary inputs."""
@@INPUTS_BODY@@


# ---------------------------------------------------------------------------
# Model.  One function per InVEST step, each with a `# MIRRORS:` comment
# naming the InVEST function (file:function) it reproduces.
# ---------------------------------------------------------------------------
def remap_table(image, table, value_column, key_column='lucode',
                default=None):
    """Reclassify an integer image with a lookup table (dict of dicts).

    MIRRORS: the `utils.read_csv_to_dataframe` + `reclassify_raster` pattern
    used throughout InVEST.  Unmapped classes become masked unless
    `default` is given, matching InVEST's "missing lucode" error only
    loosely (InVEST raises; here we mask, and `check_unmapped` warns).
    """
    keys = [int(k) for k in table]
    values = [float(row[value_column]) for row in table.values()]
    if default is None:
        return image.remap(keys, values).rename(value_column)
    return image.remap(keys, values, default).rename(value_column)


def check_unmapped(image, table, region, scale):
    """Warn about classes present in `image` but absent from `table`."""
    histogram = image.reduceRegion(
        ee.Reducer.frequencyHistogram(), region, scale, maxPixels=1e13,
        bestEffort=True).values().get(0).getInfo() or {}
    unmapped = sorted(set(int(float(k)) for k in histogram) -
                      set(int(k) for k in table))
    if unmapped:
        LOGGER.warning(f'classes missing from table: {unmapped}')


def build_model(inputs):
    """Return {output_id: ee.Image or ee.FeatureCollection}."""
@@MODEL_BODY@@


# ---------------------------------------------------------------------------
# Export.  Nothing below should need model-specific edits.
# ---------------------------------------------------------------------------
def _reference_grid(path):
    ds = gdal.Open(path)
    gt = ds.GetGeoTransform()
    srs = ds.GetSpatialRef()
    epsg = None
    if srs is not None and srs.AutoIdentifyEPSG() == 0:
        epsg = srs.GetAuthorityCode(None)
    return {
        'width': ds.RasterXSize,
        'height': ds.RasterYSize,
        'geotransform': gt,
        'wkt': ds.GetProjection(),
        'crs_code': f'EPSG:{epsg}' if epsg else None,
        'datatype': ds.GetRasterBand(1).DataType,
    }


def download_on_grid(image, reference_path, target_path, nodata=NODATA):
    """Download `image` band 0 onto the reference raster's grid, tile by tile.

    Uses ee.data.computePixels with an explicit pixel grid, so GEE does the
    reprojection server-side to exactly the InVEST grid.  Masked pixels are
    written as `nodata`.  `image` should already carry the projection and
    resampling it needs (`.reproject`, `.resample`, `.reduceResolution`);
    otherwise GEE resamples with nearest neighbour.
    """
    grid = _reference_grid(reference_path)
    gt = grid['geotransform']
    if gt[2] or gt[4]:
        raise ValueError(f'{reference_path}: rotated grids are not supported')
    band_name = image.bandNames().get(0)
    image = image.select([band_name], ['b']).toDouble().unmask(
        nodata, sameFootprint=False)

    driver = gdal.GetDriverByName('GTiff')
    out = driver.Create(
        target_path, grid['width'], grid['height'], 1, gdal.GDT_Float64,
        options=['COMPRESS=DEFLATE', 'TILED=YES', 'BIGTIFF=IF_SAFER'])
    out.SetGeoTransform(gt)
    out.SetProjection(grid['wkt'])
    band = out.GetRasterBand(1)
    band.SetNoDataValue(nodata)

    for row in range(0, grid['height'], TILE_SIZE):
        for col in range(0, grid['width'], TILE_SIZE):
            width = min(TILE_SIZE, grid['width'] - col)
            height = min(TILE_SIZE, grid['height'] - row)
            pixel_grid = {
                'dimensions': {'width': width, 'height': height},
                'affineTransform': {
                    'translateX': gt[0] + col * gt[1],
                    'translateY': gt[3] + row * gt[5],
                    'scaleX': gt[1], 'scaleY': gt[5],
                    'shearX': 0, 'shearY': 0,
                },
            }
            if grid['crs_code']:
                pixel_grid['crsCode'] = grid['crs_code']
            else:
                pixel_grid['crsWkt'] = grid['wkt']
            array = ee.data.computePixels({
                'expression': image,
                'fileFormat': 'NUMPY_NDARRAY',
                'grid': pixel_grid,
            })
            band.WriteArray(numpy.asarray(array['b'], dtype=numpy.float64),
                            col, row)
        LOGGER.info(f'{os.path.basename(target_path)}: rows '
                    f'{min(row + TILE_SIZE, grid["height"])}/{grid["height"]}')
    band.FlushCache()
    out = None


def download_table(collection, target_path):
    """Write a FeatureCollection's properties (no geometry) to CSV."""
    features = collection.getInfo()['features']
    columns = sorted({k for f in features for k in f['properties']})
    with open(target_path, 'w') as table:
        table.write(','.join(columns) + '\n')
        for feature in features:
            props = feature['properties']
            table.write(','.join(
                '' if props.get(c) is None else str(props[c])
                for c in columns) + '\n')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--project', required=True,
                        help='Google Cloud project registered for Earth Engine.')
    parser.add_argument('--out-dir', default=os.path.join(HERE, 'gee_outputs'))
    parser.add_argument('--only', default=None,
                        help='Comma-separated output ids to export.')
    parser.add_argument('--print-graph', action='store_true',
                        help='Print each output\'s serialized EE graph and exit '
                             '(useful for diffing changes without running).')
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO,
                        format='%(asctime)s %(levelname)s %(message)s')

    ee.Initialize(project=args.project)
    outputs = build_model(load_inputs())
    selected = (args.only.split(',') if args.only else list(outputs))
    unknown = set(selected) - set(outputs)
    if unknown:
        parser.error(f'unknown outputs {sorted(unknown)}; have {sorted(outputs)}')

    if args.print_graph:
        for name in selected:
            print(f'## {name}\n{outputs[name].serialize(for_cloud_api=True)}')
        return 0

    os.makedirs(args.out_dir, exist_ok=True)
    manifest = {'invest_version_mirrored': INVEST_VERSION,
                'params': PARAMS, 'outputs': {}}
    for name in selected:
        result = outputs[name]
        reference = os.path.join(HERE, REFERENCE_GRIDS[name])
        if isinstance(result, ee.Image):
            target = os.path.join(args.out_dir, f'{name}.tif')
            download_on_grid(result, reference, target)
        else:
            target = os.path.join(args.out_dir, f'{name}.csv')
            download_table(result, target)
        manifest['outputs'][name] = os.path.relpath(target, HERE)
        LOGGER.info(f'wrote {target}')
    with open(os.path.join(args.out_dir, 'gee_run.json'), 'w') as fh:
        json.dump(manifest, fh, indent=2)
    return 0


if __name__ == '__main__':
    sys.exit(main())
