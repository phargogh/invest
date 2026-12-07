"""Compare InVEST outputs against a Google Earth Engine reimplementation.

Reads a ``comparison.json`` describing pairs of outputs (one from the
InVEST run, one exported from the GEE implementation) and writes:

* ``<out-dir>/metrics.json``: every metric for every pair (machine-readable);
* ``<out-dir>/comparison_report.md``: a short human-readable summary;
* ``<out-dir>/diff_<name>.tif``: ``gee - invest`` for continuous rasters,
  ``1`` where classes disagree for categorical rasters.

With ``--history <file>.jsonl``, also appends one summary line per run, so
agreement can be tracked over time as either implementation changes.

comparison.json::

    {
      "model_id": "carbon",
      "invest_version": "3.14.2",
      "gee_script": "gee_carbon.py",
      "pairs": [
        {"name": "c_storage_bas", "kind": "continuous",
         "invest": "carbon_workspace/c_storage_bas.tif",
         "gee": "gee_outputs/c_storage_bas.tif",
         "abs_tol": 0.01, "rel_tol": 1e-4},
        {"name": "lulc_check", "kind": "categorical",
         "invest": "...tif", "gee": "...tif"},
        {"name": "watershed_results", "kind": "table",
         "invest": "awy_workspace/output/watershed_results_wyield.gpkg",
         "gee": "gee_outputs/watershed_results.csv",
         "key": "ws_id", "fields": ["wyield_vol"], "rel_tol": 0.01}
      ]
    }

Paths are relative to the directory holding ``comparison.json``.  Raster
pairs are compared on the InVEST raster's grid.  If the GEE raster is on a
different grid it is warped onto it (nearest for categorical, bilinear for
continuous) and the report flags this, because resampling alone causes
differences.

Pass rule: a pair passes only if *every* pixel (or table row) matches.
For continuous rasters and tables, a value matches when
``|gee - invest| <= abs_tol + rel_tol * |invest|``; for categorical
rasters, when the classes are equal.  Any pixel valid on one side but
nodata on the other is a mismatch.  There is no "fraction of pixels"
threshold; ``abs_tol``/``rel_tol`` are the only knobs.

Exit codes: 0 if every pair passes, 1 if any pair fails, 2 on error.

Requires the GDAL Python bindings and numpy (both are in any InVEST
environment).
"""
import argparse
import datetime
import json
import math
import os
import subprocess
import sys

import numpy
from osgeo import gdal
from osgeo import ogr

gdal.UseExceptions()
ogr.UseExceptions()

DEFAULTS = {
    'abs_tol': 0.0,
    'rel_tol': 1e-6,
}
# Keys from earlier versions that allowed a fraction of pixels to differ.
REMOVED_KEYS = ('min_fraction_within', 'max_mask_mismatch', 'min_agreement')
ROWS_PER_BLOCK = 256
MAX_CONFUSION_ENTRIES = 25


def _grid(dataset):
    return {
        'size': (dataset.RasterXSize, dataset.RasterYSize),
        'geotransform': tuple(round(v, 9) for v in dataset.GetGeoTransform()),
        'srs': dataset.GetSpatialRef(),
    }


def _same_grid(a, b):
    if a['size'] != b['size']:
        return False
    if not numpy.allclose(a['geotransform'], b['geotransform'],
                          rtol=0, atol=1e-6 * abs(a['geotransform'][1])):
        return False
    if a['srs'] is None or b['srs'] is None:
        return a['srs'] is b['srs']
    return bool(a['srs'].IsSame(b['srs']))


def _open_aligned(invest_path, gee_path, categorical):
    """Open both rasters, warping the GEE one onto the InVEST grid if needed."""
    invest_ds = gdal.Open(invest_path)
    gee_ds = gdal.Open(gee_path)
    invest_grid = _grid(invest_ds)
    resampled = not _same_grid(invest_grid, _grid(gee_ds))
    if resampled:
        gt = invest_grid['geotransform']
        width, height = invest_grid['size']
        bounds = (gt[0], gt[3] + gt[5] * height, gt[0] + gt[1] * width, gt[3])
        gee_nodata = gee_ds.GetRasterBand(1).GetNoDataValue()
        gee_ds = gdal.Warp(
            '', gee_ds, format='MEM',
            dstSRS=invest_ds.GetProjection(), outputBounds=bounds,
            width=width, height=height,
            resampleAlg='near' if categorical else 'bilinear',
            srcNodata=gee_nodata, dstNodata=gee_nodata)
    return invest_ds, gee_ds, resampled


def _valid_mask(array, nodata):
    mask = numpy.isfinite(array) if array.dtype.kind == 'f' else (
        numpy.ones(array.shape, dtype=bool))
    if nodata is not None:
        if isinstance(nodata, float) and math.isnan(nodata):
            mask &= ~numpy.isnan(array)
        else:
            mask &= ~numpy.isclose(array, nodata, rtol=0, atol=0)
    return mask


def _blocks(height):
    for row in range(0, height, ROWS_PER_BLOCK):
        yield row, min(ROWS_PER_BLOCK, height - row)


def _new_diff_raster(path, like_ds, gdal_type, nodata):
    driver = gdal.GetDriverByName('GTiff')
    ds = driver.Create(
        path, like_ds.RasterXSize, like_ds.RasterYSize, 1, gdal_type,
        options=['COMPRESS=DEFLATE', 'TILED=YES', 'BIGTIFF=IF_SAFER'])
    ds.SetGeoTransform(like_ds.GetGeoTransform())
    ds.SetProjection(like_ds.GetProjection())
    ds.GetRasterBand(1).SetNoDataValue(nodata)
    return ds


def _mask_reasons(n_both, n_only_invest, n_only_gee):
    """Fail reasons for masks: any pixel valid on only one side fails."""
    reasons = []
    if not n_both:
        reasons.append('no pixels valid in both rasters')
    if n_only_invest:
        reasons.append(f'{n_only_invest} pixels valid in InVEST but nodata in GEE')
    if n_only_gee:
        reasons.append(f'{n_only_gee} pixels valid in GEE but nodata in InVEST')
    return reasons


def compare_continuous(pair, base_dir, out_dir):
    invest_ds, gee_ds, resampled = _open_aligned(
        os.path.join(base_dir, pair['invest']),
        os.path.join(base_dir, pair['gee']), categorical=False)
    abs_tol = pair.get('abs_tol', DEFAULTS['abs_tol'])
    rel_tol = pair.get('rel_tol', DEFAULTS['rel_tol'])
    inv_band = invest_ds.GetRasterBand(1)
    gee_band = gee_ds.GetRasterBand(1)
    inv_nodata = inv_band.GetNoDataValue()
    gee_nodata = gee_band.GetNoDataValue()

    diff_nodata = -3.4e38
    diff_path = os.path.join(out_dir, f'diff_{pair["name"]}.tif')
    diff_ds = _new_diff_raster(diff_path, invest_ds, gdal.GDT_Float32,
                               diff_nodata)
    diff_band = diff_ds.GetRasterBand(1)

    n_total = n_both = n_only_invest = n_only_gee = n_within = 0
    s_inv = s_gee = s_inv2 = s_gee2 = s_cross = 0.0
    s_abs = s_sq = 0.0
    max_abs = 0.0
    max_abs_location = None
    width = invest_ds.RasterXSize
    for row, n_rows in _blocks(invest_ds.RasterYSize):
        inv = inv_band.ReadAsArray(0, row, width, n_rows).astype(numpy.float64)
        gee = gee_band.ReadAsArray(0, row, width, n_rows).astype(numpy.float64)
        inv_valid = _valid_mask(inv, inv_nodata)
        gee_valid = _valid_mask(gee, gee_nodata)
        both = inv_valid & gee_valid
        n_total += inv.size
        n_both += int(both.sum())
        n_only_invest += int((inv_valid & ~gee_valid).sum())
        n_only_gee += int((gee_valid & ~inv_valid).sum())

        diff_block = numpy.full(inv.shape, diff_nodata, dtype=numpy.float32)
        if both.any():
            a = inv[both]
            b = gee[both]
            d = b - a
            abs_d = numpy.abs(d)
            diff_block[both] = d
            n_within += int((abs_d <= abs_tol + rel_tol * numpy.abs(a)).sum())
            s_inv += a.sum()
            s_gee += b.sum()
            s_inv2 += (a * a).sum()
            s_gee2 += (b * b).sum()
            s_cross += (a * b).sum()
            s_abs += abs_d.sum()
            s_sq += (d * d).sum()
            block_max_index = int(abs_d.argmax())
            if abs_d[block_max_index] > max_abs:
                max_abs = float(abs_d[block_max_index])
                rows, cols = numpy.nonzero(both)
                max_abs_location = {
                    'row': int(rows[block_max_index]) + row,
                    'col': int(cols[block_max_index]),
                    'invest': float(a[block_max_index]),
                    'gee': float(b[block_max_index]),
                }
        diff_band.WriteArray(diff_block, 0, row)
    diff_band.FlushCache()
    diff_ds = None

    n_valid_any = n_both + n_only_invest + n_only_gee
    metrics = {
        'pixels_total': n_total,
        'pixels_valid_both': n_both,
        'pixels_valid_only_invest': n_only_invest,
        'pixels_valid_only_gee': n_only_gee,
        'mask_mismatch_fraction': (
            (n_only_invest + n_only_gee) / n_valid_any if n_valid_any else 0.0),
        'resampled_gee_to_invest_grid': resampled,
        'abs_tol': abs_tol,
        'rel_tol': rel_tol,
        'diff_raster': os.path.relpath(diff_path, out_dir),
    }
    if n_both:
        mean_inv = s_inv / n_both
        mean_gee = s_gee / n_both
        var_inv = s_inv2 / n_both - mean_inv ** 2
        var_gee = s_gee2 / n_both - mean_gee ** 2
        cov = s_cross / n_both - mean_inv * mean_gee
        denom = math.sqrt(max(var_inv, 0) * max(var_gee, 0))
        metrics.update({
            'sum_invest': s_inv,
            'sum_gee': s_gee,
            'sum_relative_difference': (
                (s_gee - s_inv) / abs(s_inv) if s_inv else None),
            'mean_invest': mean_inv,
            'mean_gee': mean_gee,
            'bias_mean_gee_minus_invest': mean_gee - mean_inv,
            'mae': s_abs / n_both,
            'rmse': math.sqrt(s_sq / n_both),
            'max_abs_diff': max_abs,
            'max_abs_diff_at': max_abs_location,
            'pearson_r': cov / denom if denom > 0 else None,
            'fraction_within_tol': n_within / n_both,
        })
    metrics['pixels_outside_tol'] = n_both - n_within
    reasons = _mask_reasons(n_both, n_only_invest, n_only_gee)
    if n_both and n_within < n_both:
        reasons.append(
            f'{n_both - n_within} of {n_both} pixels outside tolerance')
    return metrics, reasons


def compare_categorical(pair, base_dir, out_dir):
    invest_ds, gee_ds, resampled = _open_aligned(
        os.path.join(base_dir, pair['invest']),
        os.path.join(base_dir, pair['gee']), categorical=True)
    inv_band = invest_ds.GetRasterBand(1)
    gee_band = gee_ds.GetRasterBand(1)
    inv_nodata = inv_band.GetNoDataValue()
    gee_nodata = gee_band.GetNoDataValue()
    diff_path = os.path.join(out_dir, f'diff_{pair["name"]}.tif')
    diff_ds = _new_diff_raster(diff_path, invest_ds, gdal.GDT_Byte, 255)
    diff_band = diff_ds.GetRasterBand(1)

    confusion = {}
    n_total = n_both = n_agree = n_only_invest = n_only_gee = 0
    width = invest_ds.RasterXSize
    for row, n_rows in _blocks(invest_ds.RasterYSize):
        inv = inv_band.ReadAsArray(0, row, width, n_rows)
        gee = gee_band.ReadAsArray(0, row, width, n_rows)
        inv_valid = _valid_mask(inv, inv_nodata)
        gee_valid = _valid_mask(gee, gee_nodata)
        both = inv_valid & gee_valid
        n_total += inv.size
        n_both += int(both.sum())
        n_only_invest += int((inv_valid & ~gee_valid).sum())
        n_only_gee += int((gee_valid & ~inv_valid).sum())
        block = numpy.full(inv.shape, 255, dtype=numpy.uint8)
        if both.any():
            a = inv[both].astype(numpy.int64)
            b = gee[both].astype(numpy.int64)
            agree = a == b
            n_agree += int(agree.sum())
            block[both] = (~agree).astype(numpy.uint8)
            pairs, counts = numpy.unique(
                numpy.stack([a, b], axis=1), axis=0, return_counts=True)
            for (ca, cb), count in zip(pairs.tolist(), counts.tolist()):
                confusion[(ca, cb)] = confusion.get((ca, cb), 0) + count
        diff_band.WriteArray(block, 0, row)
    diff_band.FlushCache()
    diff_ds = None

    # Cohen's kappa from the confusion counts.
    kappa = None
    if n_both:
        row_totals, col_totals = {}, {}
        for (ca, cb), count in confusion.items():
            row_totals[ca] = row_totals.get(ca, 0) + count
            col_totals[cb] = col_totals.get(cb, 0) + count
        p_o = n_agree / n_both
        p_e = sum(row_totals.get(c, 0) * col_totals.get(c, 0)
                  for c in set(row_totals) | set(col_totals)) / n_both ** 2
        kappa = (p_o - p_e) / (1 - p_e) if p_e < 1 else 1.0
    disagreements = sorted(
        ((count, ca, cb) for (ca, cb), count in confusion.items() if ca != cb),
        reverse=True)[:MAX_CONFUSION_ENTRIES]
    n_valid_any = n_both + n_only_invest + n_only_gee
    metrics = {
        'pixels_total': n_total,
        'pixels_valid_both': n_both,
        'pixels_valid_only_invest': n_only_invest,
        'pixels_valid_only_gee': n_only_gee,
        'mask_mismatch_fraction': (
            (n_only_invest + n_only_gee) / n_valid_any if n_valid_any else 0.0),
        'resampled_gee_to_invest_grid': resampled,
        'agreement': n_agree / n_both if n_both else None,
        'cohens_kappa': kappa,
        'top_disagreements': [
            {'invest_class': ca, 'gee_class': cb, 'pixels': count}
            for count, ca, cb in disagreements],
        'diff_raster': os.path.relpath(diff_path, out_dir),
    }
    metrics['pixels_disagreeing'] = n_both - n_agree
    reasons = _mask_reasons(n_both, n_only_invest, n_only_gee)
    if n_both and n_agree < n_both:
        reasons.append(f'{n_both - n_agree} of {n_both} pixels disagree')
    return metrics, reasons


def _read_table(path, key, fields):
    """Read ``{key: {field: value}}`` from any OGR-readable table or vector."""
    ds = ogr.Open(path)
    layer = ds.GetLayer(0)
    defn = layer.GetLayerDefn()
    names = {defn.GetFieldDefn(i).GetName().lower(): defn.GetFieldDefn(i).GetName()
             for i in range(defn.GetFieldCount())}
    missing = [f for f in [key] + fields if f.lower() not in names]
    if missing:
        raise ValueError(f'{path}: missing fields {missing}; has {sorted(names.values())}')
    rows = {}
    for feature in layer:
        key_value = feature.GetField(names[key.lower()])
        if isinstance(key_value, float) and key_value.is_integer():
            key_value = int(key_value)
        rows[str(key_value).strip()] = {
            f: feature.GetField(names[f.lower()]) for f in fields}
    return rows


def compare_table(pair, base_dir, out_dir):
    key = pair['key']
    fields = pair['fields']
    abs_tol = pair.get('abs_tol', DEFAULTS['abs_tol'])
    rel_tol = pair.get('rel_tol', DEFAULTS['rel_tol'])
    inv = _read_table(os.path.join(base_dir, pair['invest']), key, fields)
    gee = _read_table(os.path.join(base_dir, pair['gee']), key, fields)
    common = sorted(set(inv) & set(gee))
    per_field = {}
    reasons = []
    for field in fields:
        a = numpy.array([float(inv[k][field]) if inv[k][field] is not None
                         else numpy.nan for k in common])
        b = numpy.array([float(gee[k][field]) if gee[k][field] is not None
                         else numpy.nan for k in common])
        ok = numpy.isfinite(a) & numpy.isfinite(b)
        d = b[ok] - a[ok]
        within = numpy.abs(d) <= abs_tol + rel_tol * numpy.abs(a[ok])
        worst = None
        if d.size:
            i = int(numpy.argmax(numpy.abs(d)))
            worst = {'key': [k for k, o in zip(common, ok) if o][i],
                     'invest': float(a[ok][i]), 'gee': float(b[ok][i])}
        per_field[field] = {
            'n_compared': int(ok.sum()),
            'n_missing_value': int((~ok).sum()),
            'sum_invest': float(a[ok].sum()),
            'sum_gee': float(b[ok].sum()),
            'max_abs_diff': float(numpy.abs(d).max()) if d.size else None,
            'worst': worst,
            'fraction_within_tol': float(within.mean()) if d.size else None,
        }
        if not d.size:
            reasons.append(f'{field}: no comparable values')
        elif not within.all():
            reasons.append(
                f'{field}: {int((~within).sum())} of {d.size} rows outside tolerance')
    only_invest = sorted(set(inv) - set(gee))
    only_gee = sorted(set(gee) - set(inv))
    if only_invest or only_gee:
        reasons.append(
            f'keys differ: {len(only_invest)} only in InVEST, '
            f'{len(only_gee)} only in GEE')
    metrics = {
        'key': key,
        'rows_invest': len(inv),
        'rows_gee': len(gee),
        'rows_matched': len(common),
        'keys_only_invest': only_invest[:20],
        'keys_only_gee': only_gee[:20],
        'abs_tol': abs_tol,
        'rel_tol': rel_tol,
        'fields': per_field,
    }
    return metrics, reasons


COMPARATORS = {
    'continuous': compare_continuous,
    'categorical': compare_categorical,
    'table': compare_table,
}


def _git_state(path):
    def git(*args):
        result = subprocess.run(['git', '-C', path, *args],
                                capture_output=True, text=True)
        return result.stdout.strip() if result.returncode == 0 else None
    commit = git('rev-parse', '--short', 'HEAD')
    if commit is None:
        return None
    return {'commit': commit, 'dirty': bool(git('status', '--porcelain', '.'))}


def _fmt(value):
    if value is None:
        return 'n/a'
    if isinstance(value, float):
        return f'{value:.6g}'
    return str(value)


def write_report(path, record):
    lines = [
        f'# InVEST vs GEE: `{record["model_id"]}`',
        '',
        f'- Run: {record["timestamp"]}' + (
            f' ({record["label"]})' if record.get('label') else ''),
        f'- InVEST version: {record.get("invest_version") or "n/a"}',
        f'- GEE script: `{record.get("gee_script") or "n/a"}`',
        f'- Git: {record["git"]["commit"]}{" (dirty)" if record["git"]["dirty"] else ""}'
        if record.get('git') else '- Git: not a repository',
        f'- Overall: **{"PASS" if record["passed"] else "FAIL"}**',
        '',
        '| Pair | Kind | Result | Key numbers |',
        '|---|---|---|---|',
    ]
    for result in record['pairs']:
        m = result.get('metrics', {})
        if result['kind'] == 'continuous':
            key_numbers = (
                f'outside tol {_fmt(m.get("pixels_outside_tol"))} px, '
                f'r {_fmt(m.get("pearson_r"))}, rmse {_fmt(m.get("rmse"))}, '
                f'sum Δ {_fmt(m.get("sum_relative_difference"))}, '
                f'mask mismatch {_fmt(m.get("mask_mismatch_fraction"))}')
        elif result['kind'] == 'categorical':
            key_numbers = (
                f'disagreeing {_fmt(m.get("pixels_disagreeing"))} px, '
                f'agreement {_fmt(m.get("agreement"))}, '
                f'kappa {_fmt(m.get("cohens_kappa"))}, '
                f'mask mismatch {_fmt(m.get("mask_mismatch_fraction"))}')
        elif result['kind'] == 'table':
            key_numbers = '; '.join(
                f'{f}: max Δ {_fmt(v["max_abs_diff"])}'
                for f, v in m.get('fields', {}).items())
        else:
            key_numbers = ''
        status = 'PASS' if result['passed'] else 'FAIL'
        if result.get('error'):
            status = 'ERROR'
            key_numbers = result['error']
        lines.append(f'| `{result["name"]}` | {result["kind"]} | {status} | {key_numbers} |')
    notes = []
    for result in record['pairs']:
        for reason in result.get('reasons', []):
            notes.append(f'- `{result["name"]}`: {reason}')
        if result.get('metrics', {}).get('resampled_gee_to_invest_grid'):
            notes.append(
                f'- `{result["name"]}`: GEE raster was resampled onto the '
                'InVEST grid; export on the InVEST grid to remove this '
                'source of difference.')
    if notes:
        lines += ['', '## Notes', ''] + notes
    lines += ['', 'Full metrics: `metrics.json`.', '']
    with open(path, 'w') as report:
        report.write('\n'.join(lines))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--config', required=True, help='comparison.json')
    parser.add_argument('--out-dir', required=True)
    parser.add_argument('--label', default=None,
                        help='Short label for this run, e.g. "same-inputs".')
    parser.add_argument('--history', default=None,
                        help='JSONL file to append a summary line to.')
    parser.add_argument('--only', default=None,
                        help='Comma-separated pair names to compare.')
    args = parser.parse_args(argv)

    with open(args.config) as config_file:
        config = json.load(config_file)
    base_dir = os.path.dirname(os.path.abspath(args.config))
    os.makedirs(args.out_dir, exist_ok=True)
    only = set(args.only.split(',')) if args.only else None

    record = {
        'timestamp': datetime.datetime.now().astimezone().isoformat(
            timespec='seconds'),
        'label': args.label,
        'model_id': config.get('model_id'),
        'invest_version': config.get('invest_version'),
        'gee_script': config.get('gee_script'),
        'git': _git_state(base_dir),
        'pairs': [],
    }
    for pair in config['pairs']:
        if only and pair['name'] not in only:
            continue
        result = {'name': pair['name'], 'kind': pair['kind']}
        try:
            removed = [k for k in REMOVED_KEYS if k in pair]
            if removed:
                raise ValueError(
                    f'{removed} no longer supported: every pixel must match; '
                    'adjust abs_tol/rel_tol instead')
            metrics, reasons = COMPARATORS[pair['kind']](
                pair, base_dir, args.out_dir)
            result.update(metrics=metrics, reasons=reasons,
                          passed=not reasons)
        except Exception as error:  # report and carry on with other pairs
            result.update(error=f'{type(error).__name__}: {error}',
                          passed=False, reasons=[])
        record['pairs'].append(result)
        print(f'{pair["name"]}: {"PASS" if result["passed"] else "FAIL"}'
              + (f' ({result["error"]})' if result.get('error') else '')
              + ''.join(f'\n    {r}' for r in result['reasons']))
    record['passed'] = all(r['passed'] for r in record['pairs'])

    with open(os.path.join(args.out_dir, 'metrics.json'), 'w') as out:
        json.dump(record, out, indent=2, default=str)
    write_report(os.path.join(args.out_dir, 'comparison_report.md'), record)
    if args.history:
        summary = {k: v for k, v in record.items() if k != 'pairs'}
        summary['pairs'] = {}
        for r in record['pairs']:
            m = r.get('metrics', {})
            summary['pairs'][r['name']] = {
                'passed': r['passed'],
                **{k: m[k] for k in (
                    'pixels_outside_tol', 'pixels_disagreeing',
                    'fraction_within_tol', 'pearson_r', 'rmse', 'mae',
                    'sum_relative_difference', 'mask_mismatch_fraction',
                    'agreement', 'cohens_kappa') if m.get(k) is not None},
                **({'error': r['error']} if r.get('error') else {}),
            }
        with open(args.history, 'a') as history:
            history.write(json.dumps(summary, default=str) + '\n')
    print(f'Report: {os.path.join(args.out_dir, "comparison_report.md")}')
    return 0 if record['passed'] else 1


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as error:
        print(f'ERROR: {type(error).__name__}: {error}', file=sys.stderr)
        sys.exit(2)
