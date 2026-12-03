"""Compute marginal values between InVEST scenario runs.

A marginal value layer is the pixel-by-pixel difference between the same
model output in two scenarios::

    marginal value = <scenario> - <reference scenario>

The scenarios must be runs of the same InVEST model whose inputs are
identical except for one argument (usually the LULC raster).  This script
checks that, finds each scenario's output layers in its
``file_registry<suffix>.json``, computes the differences with
``pygeoprocessing.multiprocessing.raster_calculator``, and writes a summary
CSV.

Usage::

    python compute_marginal_values.py marginal_value_config.json
    python compute_marginal_values.py --check-only marginal_value_config.json

``--check-only`` checks the config and that the scenario datastacks differ
only in ``varying_arg``, without needing any model outputs.  Run it before
the model runs.

Config file (JSON; relative paths are relative to the config file)::

    {
        "model_id": "sdr",
        "varying_arg": "lulc_path",
        "scenarios": {
            "baseline":    {"datastack": "baseline/sdr_datastack.json"},
            "development": {"datastack": "development/sdr_datastack.json"}
        },
        "outputs": ["sed_export", "avoided_erosion"],
        "comparisons": [["development", "baseline"]],
        "output_dir": "marginal_values",
        "units": {"sed_export": "t/pixel"},
        "n_workers": 8
    }

* ``scenarios``: scenario name -> the datastack used for its run.  The
  scenario workspace is the datastack's ``workspace_dir`` (resolved relative
  to the datastack), unless ``"workspace"`` is also given.
* ``outputs``: output ids, as they appear in the model spec's ``outputs`` and
  in ``file_registry.json``.  Each must be a single raster.
* ``comparisons``: ``[scenario, reference]`` pairs; each produces
  ``<output>_<scenario>_minus_<reference>.tif``.
* ``units`` (optional): output id -> units, copied into the summary CSV.
* ``n_workers`` (optional): worker processes for raster_calculator.  Defaults
  to the CPU count.
* ``allowed_differences`` (optional): extra args that may differ between
  scenarios besides ``varying_arg``.  ``workspace_dir`` and ``n_workers``
  are always allowed, since they don't change the results.

Requires numpy, GDAL, and pygeoprocessing with the ``multiprocessing``
submodule (all present in a natcap.invest environment).
"""
import argparse
import csv
import json
import logging
import math
import multiprocessing
import os
import sys

import numpy
from osgeo import gdal
from osgeo import osr

import pygeoprocessing
import pygeoprocessing.multiprocessing

gdal.UseExceptions()
LOGGER = logging.getLogger('compute_marginal_values')

ALWAYS_ALLOWED_DIFFERENCES = {'workspace_dir', 'n_workers'}
FLOAT32_NODATA = float(numpy.finfo(numpy.float32).min)
FLOAT64_NODATA = float(numpy.finfo(numpy.float64).min)


def _valid_mask(array, nodata):
    """Return a boolean mask of pixels in ``array`` that are not nodata."""
    valid = numpy.ones(array.shape, dtype=bool)
    if numpy.issubdtype(array.dtype, numpy.floating):
        valid &= ~numpy.isnan(array)
    if nodata is not None and not (isinstance(nodata, float)
                                   and math.isnan(nodata)):
        valid &= ~numpy.isclose(array, nodata)
    return valid


def _difference_op(scenario, reference, scenario_nodata, reference_nodata,
                   target_nodata):
    """``scenario - reference`` where both are valid, else nodata.

    Defined at module level so the multiprocessing workers can pickle it.
    """
    result = numpy.full(scenario.shape, target_nodata, dtype=numpy.float64)
    valid = (_valid_mask(scenario, scenario_nodata) &
             _valid_mask(reference, reference_nodata))
    result[valid] = (scenario[valid].astype(numpy.float64) -
                     reference[valid].astype(numpy.float64))
    return result


def _resolve(path, base_dir):
    """Return ``path`` as an absolute path, relative to ``base_dir``."""
    path = os.path.expandvars(os.path.expanduser(path))
    if not os.path.isabs(path):
        path = os.path.join(base_dir, path)
    return os.path.normpath(os.path.abspath(path))


def _normalize_arg(value, datastack_dir):
    """Normalize a datastack arg value so values from different datastacks
    can be compared.

    Paths are made absolute relative to their datastack (so the same file
    written relative to two different datastacks compares equal), and the
    string forms of booleans and numbers that old datastacks use are
    converted to real values.
    """
    if isinstance(value, dict):
        return {k: _normalize_arg(v, datastack_dir) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_arg(v, datastack_dir) for v in value]
    if isinstance(value, str):
        if value.lower() in ('true', 'false'):
            return value.lower() == 'true'
        try:
            return float(value)
        except ValueError:
            pass
        if value and '://' not in value and not value.startswith('/vsi'):
            candidate = _resolve(value, datastack_dir)
            if os.path.exists(candidate):
                return candidate
        return value
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return float(value)
    return value


def load_scenarios(config, config_dir):
    """Load each scenario's datastack and work out its workspace and suffix.

    Returns:
        dict: scenario name -> {'datastack', 'args', 'workspace', 'suffix'}
    """
    scenarios = {}
    for name, info in config['scenarios'].items():
        datastack_path = _resolve(info['datastack'], config_dir)
        with open(datastack_path, encoding='utf-8') as datastack_file:
            datastack = json.load(datastack_file)
        model_id = datastack.get('model_id')
        if model_id is not None and model_id != config['model_id']:
            raise ValueError(
                f'Scenario "{name}" datastack is for model "{model_id}", '
                f'not "{config["model_id"]}": {datastack_path}')
        datastack_dir = os.path.dirname(datastack_path)
        args = datastack['args']
        if 'workspace' in info:
            workspace = _resolve(info['workspace'], config_dir)
        else:
            workspace = _resolve(args.get('workspace_dir') or '.',
                                 datastack_dir)
        scenarios[name] = {
            'datastack': datastack_path,
            'args': {k: _normalize_arg(v, datastack_dir)
                     for k, v in args.items()},
            'workspace': workspace,
            'suffix': args.get('results_suffix') or '',
        }
    return scenarios


def check_consistency(scenarios, varying_arg, allowed_differences):
    """Check that the scenarios differ only in ``varying_arg``.

    Raises:
        ValueError: if any other arg differs between scenarios.
    """
    allowed = (ALWAYS_ALLOWED_DIFFERENCES | set(allowed_differences) |
               {varying_arg})
    names = list(scenarios)
    reference_name = names[0]
    reference_args = scenarios[reference_name]['args']
    problems = []
    for name in names[1:]:
        args = scenarios[name]['args']
        for key in sorted(set(reference_args) | set(args)):
            if key in allowed:
                continue
            if reference_args.get(key) != args.get(key):
                problems.append(
                    f'  {key}: {reference_name}={reference_args.get(key)!r} '
                    f'vs {name}={args.get(key)!r}')
    if problems:
        raise ValueError(
            'Scenario inputs must be identical except for '
            f'"{varying_arg}", but these args differ:\n' + '\n'.join(problems))

    varying_values = [scenarios[n]['args'].get(varying_arg) for n in names]
    if any(v in (None, '') for v in varying_values):
        raise ValueError(
            f'Every scenario must set "{varying_arg}"; values: '
            f'{dict(zip(names, varying_values))}')
    if len(set(map(str, varying_values))) < len(varying_values):
        LOGGER.warning(
            'Two or more scenarios use the same "%s" value, so their marginal '
            'values will be zero: %s', varying_arg,
            dict(zip(names, varying_values)))


def find_output(scenario, output_id):
    """Return the path to ``output_id`` in a scenario's file registry."""
    registry_path = os.path.join(
        scenario['workspace'], f'file_registry{scenario["suffix"]}.json')
    if not os.path.exists(registry_path):
        raise FileNotFoundError(
            f'No file registry at {registry_path}. Has this scenario been run '
            'successfully?')
    with open(registry_path, encoding='utf-8') as registry_file:
        registry = json.load(registry_file)
    if output_id not in registry:
        raise KeyError(
            f'Output "{output_id}" is not in {registry_path}. Available: '
            f'{", ".join(sorted(registry))}')
    path = registry[output_id]
    if not isinstance(path, str):
        raise ValueError(
            f'Output "{output_id}" is a group of files ({path!r}), not a '
            'single raster. Choose a single-raster output.')
    if not os.path.exists(path):
        raise FileNotFoundError(f'Output "{output_id}" is missing: {path}')
    try:
        pygeoprocessing.get_raster_info(path)
    except Exception as error:
        raise ValueError(
            f'Output "{output_id}" is not a raster: {path} ({error})')
    return path


def _same_grid(info_a, info_b):
    """Whether two rasters share size, geotransform, and projection."""
    if tuple(info_a['raster_size']) != tuple(info_b['raster_size']):
        return False
    if not numpy.allclose(info_a['geotransform'], info_b['geotransform']):
        return False
    wkt_a, wkt_b = info_a['projection_wkt'], info_b['projection_wkt']
    if not wkt_a or not wkt_b:
        return wkt_a == wkt_b
    srs_a, srs_b = osr.SpatialReference(), osr.SpatialReference()
    srs_a.ImportFromWkt(wkt_a)
    srs_b.ImportFromWkt(wkt_b)
    return bool(srs_a.IsSame(srs_b))


def align_if_needed(scenario_path, reference_path, aligned_dir, label):
    """Return paths to the two rasters on a common grid.

    If the rasters already share a grid they're returned unchanged.
    Otherwise both are resampled (nearest neighbour) onto the reference's
    pixel size over the intersection of their extents.
    """
    scenario_info = pygeoprocessing.get_raster_info(scenario_path)
    reference_info = pygeoprocessing.get_raster_info(reference_path)
    if _same_grid(scenario_info, reference_info):
        return scenario_path, reference_path

    LOGGER.warning(
        '%s: scenario and reference outputs are on different grids; '
        'aligning both to the reference pixel size over their intersection '
        '(nearest neighbour).', label)
    os.makedirs(aligned_dir, exist_ok=True)
    aligned = [os.path.join(aligned_dir, f'{label}_scenario.tif'),
               os.path.join(aligned_dir, f'{label}_reference.tif')]
    pygeoprocessing.align_and_resize_raster_stack(
        [scenario_path, reference_path], aligned, ['near', 'near'],
        reference_info['pixel_size'], 'intersection',
        raster_align_index=1)
    return aligned[0], aligned[1]


def raster_summary(path):
    """Return (sum, mean, min, max, valid pixel count) of a raster."""
    nodata = pygeoprocessing.get_raster_info(path)['nodata'][0]
    total = 0.0
    count = 0
    minimum = math.inf
    maximum = -math.inf
    for _, block in pygeoprocessing.iterblocks((path, 1)):
        values = block[_valid_mask(block, nodata)].astype(numpy.float64)
        if values.size == 0:
            continue
        total += float(values.sum())
        count += int(values.size)
        minimum = min(minimum, float(values.min()))
        maximum = max(maximum, float(values.max()))
    if count == 0:
        return (0.0, math.nan, math.nan, math.nan, 0)
    return (total, total / count, minimum, maximum, count)


def compute_difference(scenario_path, reference_path, target_path, n_workers):
    """Write ``scenario - reference`` to ``target_path``."""
    scenario_info = pygeoprocessing.get_raster_info(scenario_path)
    reference_info = pygeoprocessing.get_raster_info(reference_path)
    if gdal.GDT_Float64 in (scenario_info['datatype'],
                            reference_info['datatype']):
        target_type, target_nodata = gdal.GDT_Float64, FLOAT64_NODATA
    else:
        target_type, target_nodata = gdal.GDT_Float32, FLOAT32_NODATA

    pygeoprocessing.multiprocessing.raster_calculator(
        [(scenario_path, 1), (reference_path, 1),
         (scenario_info['nodata'][0], 'raw'),
         (reference_info['nodata'][0], 'raw'),
         (target_nodata, 'raw')],
        _difference_op, target_path, target_type, target_nodata,
        n_workers=n_workers)


def main(user_args=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('config', help='Path to marginal_value_config.json')
    parser.add_argument(
        '--check-only', action='store_true',
        help='Only check the config and scenario consistency, then exit.')
    args = parser.parse_args(user_args)

    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s %(name)s %(levelname)s %(message)s')

    config_path = os.path.abspath(args.config)
    config_dir = os.path.dirname(config_path)
    with open(config_path, encoding='utf-8') as config_file:
        config = json.load(config_file)

    output_dir = _resolve(config.get('output_dir', 'marginal_values'),
                          config_dir)
    os.makedirs(output_dir, exist_ok=True)
    n_workers = int(config.get('n_workers') or
                    max(1, multiprocessing.cpu_count()))
    units = config.get('units', {})

    scenarios = load_scenarios(config, config_dir)
    for pair in config['comparisons']:
        for name in pair:
            if name not in scenarios:
                raise KeyError(f'Comparison {pair} names unknown scenario '
                               f'"{name}"; known: {", ".join(scenarios)}')
    check_consistency(scenarios, config['varying_arg'],
                      config.get('allowed_differences', []))
    LOGGER.info('Scenario inputs are consistent: only "%s" differs.',
                config['varying_arg'])
    if args.check_only:
        return 0

    summary_rows = []
    for scenario_name, reference_name in config['comparisons']:
        for output_id in config['outputs']:
            label = f'{output_id}_{scenario_name}_minus_{reference_name}'
            scenario_path = find_output(scenarios[scenario_name], output_id)
            reference_path = find_output(scenarios[reference_name], output_id)
            scenario_path, reference_path = align_if_needed(
                scenario_path, reference_path,
                os.path.join(output_dir, 'aligned'), label)

            target_path = os.path.join(output_dir, f'{label}.tif')
            LOGGER.info('Computing %s', target_path)
            compute_difference(scenario_path, reference_path, target_path,
                               n_workers)

            pixel_x, pixel_y = pygeoprocessing.get_raster_info(
                target_path)['pixel_size']
            ref_sum = raster_summary(reference_path)[0]
            scen_sum = raster_summary(scenario_path)[0]
            diff_sum, diff_mean, diff_min, diff_max, diff_count = (
                raster_summary(target_path))
            summary_rows.append({
                'output': output_id,
                'units': units.get(output_id, ''),
                'scenario': scenario_name,
                'reference': reference_name,
                'scenario_sum': scen_sum,
                'reference_sum': ref_sum,
                'marginal_sum': diff_sum,
                'marginal_mean': diff_mean,
                'marginal_min': diff_min,
                'marginal_max': diff_max,
                'valid_pixels': diff_count,
                # In the raster's projected units squared (usually m^2).
                # Multiply a per-area sum by this to get a total.
                'pixel_area': abs(pixel_x * pixel_y),
                'marginal_value_raster': os.path.relpath(
                    target_path, config_dir).replace('\\', '/'),
            })

    summary_path = os.path.join(output_dir, 'marginal_values_summary.csv')
    with open(summary_path, 'w', newline='', encoding='utf-8') as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=list(summary_rows[0]))
        writer.writeheader()
        writer.writerows(summary_rows)
    LOGGER.info('Wrote %s', summary_path)
    return 0


if __name__ == '__main__':
    # Needed for multiprocessing on Windows/macOS (spawn) and frozen builds.
    multiprocessing.freeze_support()
    sys.exit(main())
