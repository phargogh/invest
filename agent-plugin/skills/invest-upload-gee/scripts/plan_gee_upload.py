"""Plan an upload of InVEST outputs to Google Earth Engine.

Reads an InVEST workspace's ``file_registry<suffix>.json`` and the model's
spec (``invest getspec --json <model_id>``), and writes an upload folder
containing:

* ``upload_to_gee.sh``: a re-runnable bash script that converts the
  chosen outputs into upload-ready files, copies them to Google Cloud
  Storage, creates the Earth Engine folder, and starts the uploads;
* ``manifests/*.json``: Earth Engine manifests (for ``--method cog``);
* ``upload_plan.md``: a human-readable summary to review before running.

This script only reads the workspace and writes the upload folder. It never
contacts Google Cloud or Earth Engine.  Set ``DRY_RUN=1`` when running
``upload_to_gee.sh`` to do the local conversions and print the cloud
commands instead of running them.

Usage::

    python plan_gee_upload.py --workspace <workspace> --spec spec.json \
        --project <gcp-project> --asset-folder invest/sdr_baseline \
        --bucket gs://<bucket>/<prefix> --outputs sed_export,avoided_erosion \
        [--method ingest|cog] [--suffix _run2] [--registry reg.json] \
        [--invest-version 3.21.0] \
        [--property scenario=baseline] [--time-start 2020-01-01] \
        [--out-dir <workspace>/gee_upload]

Requires the GDAL command-line tools (``gdalinfo``, ``gdal_translate``,
``ogr2ogr``, ``ogrinfo``) on PATH.  No GDAL Python bindings needed.
"""
import argparse
import json
import os
import re
import shlex
import subprocess
import sys

RASTER_EXTENSIONS = ('.tif', '.tiff')
VECTOR_EXTENSIONS = ('.gpkg', '.shp', '.geojson', '.json')
ASSET_NAME_RE = re.compile(r'[^A-Za-z0-9_-]')
MAX_PROPERTY_LENGTH = 1000


def _gdal_json(command):
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f'{" ".join(command)} failed: {result.stderr.strip()}')
    return json.loads(result.stdout)


def raster_info(path):
    info = _gdal_json(['gdalinfo', '-json', '-nomd', '-norat', '-noct', path])
    bands = info.get('bands', [])
    return {
        'band_count': len(bands),
        'nodata': bands[0].get('noDataValue') if bands else None,
        'datatype': bands[0].get('type') if bands else None,
    }


def vector_info(path):
    info = _gdal_json(['ogrinfo', '-json', '-so', '-al', path])
    layers = info.get('layers', [])
    return {
        'layers': [layer['name'] for layer in layers],
        'fields': [field['name'] for layer in layers[:1]
                   for field in layer.get('fields', [])],
        'feature_count': layers[0].get('featureCount') if layers else None,
    }


def asset_name(text):
    """Make ``text`` safe for an Earth Engine asset id segment."""
    name = ASSET_NAME_RE.sub('_', text).strip('_')
    return name or 'output'


def quote(value):
    return shlex.quote(str(value))


def property_flags(properties):
    flags = []
    for key, value in properties.items():
        value = str(value)[:MAX_PROPERTY_LENGTH]
        flags.append(f'-p {quote(f"(string){key}={value}")}')
    return ' '.join(flags)


def main(user_args=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--workspace', required=True)
    parser.add_argument('--spec', required=True)
    parser.add_argument('--project', required=True,
                        help='Google Cloud project registered for Earth Engine')
    parser.add_argument('--asset-folder', required=True,
                        help='Folder under projects/<project>/assets/')
    parser.add_argument('--bucket', required=True,
                        help='gs://bucket/prefix for staging the uploads')
    parser.add_argument('--outputs', required=True,
                        help='Comma-separated output ids from file_registry.json')
    parser.add_argument('--method', choices=['ingest', 'cog'], default='ingest')
    parser.add_argument('--suffix', default='',
                        help='results_suffix of the run (file_registry<suffix>.json)')
    parser.add_argument('--registry', default='',
                        help='JSON of {output_id: path} to use instead of the '
                             "workspace's file_registry (e.g. for marginal "
                             'value rasters)')
    parser.add_argument('--invest-version', default='')
    parser.add_argument('--property', action='append', default=[],
                        help='Extra key=value property for every asset')
    parser.add_argument('--time-start', default='')
    parser.add_argument('--out-dir', default='')
    args = parser.parse_args(user_args)

    workspace = os.path.abspath(args.workspace)
    with open(args.spec, encoding='utf-8') as spec_file:
        spec = json.load(spec_file)
    registry_path = (os.path.abspath(args.registry) if args.registry else
                     os.path.join(workspace, f'file_registry{args.suffix}.json'))
    with open(registry_path, encoding='utf-8') as registry_file:
        registry = json.load(registry_file)

    if not args.bucket.startswith('gs://'):
        sys.exit('--bucket must start with gs://')
    bucket = args.bucket.rstrip('/')
    out_dir = os.path.abspath(args.out_dir or os.path.join(workspace, 'gee_upload'))
    staging_rel = 'staging'
    os.makedirs(os.path.join(out_dir, staging_rel), exist_ok=True)
    manifest_dir = os.path.join(out_dir, 'manifests')

    asset_root = (f'projects/{args.project}/assets/'
                  + '/'.join(asset_name(part) for part in
                             args.asset_folder.strip('/').split('/')))
    extra_properties = {}
    for item in args.property:
        if '=' not in item:
            sys.exit(f'--property must be key=value, got {item!r}')
        key, value = item.split('=', 1)
        extra_properties[key.strip()] = value.strip()

    spec_outputs = spec.get('outputs', {})
    if isinstance(spec_outputs, list):
        spec_outputs = {o['id']: o for o in spec_outputs}

    plan = []
    problems = []
    for output_id in [o.strip() for o in args.outputs.split(',') if o.strip()]:
        if output_id not in registry:
            problems.append(f'`{output_id}` is not in {os.path.basename(registry_path)}')
            continue
        path = registry[output_id]
        if not isinstance(path, str):
            problems.append(f'`{output_id}` is a group of files; list the '
                            'individual files instead')
            continue
        if not os.path.exists(path):
            # The registry holds absolute paths from where the model ran
            # (another machine, or inside a Docker container).
            problems.append(f'`{output_id}`: file not found: {path}')
            continue
        output_spec = spec_outputs.get(output_id, {})
        properties = {
            'invest_model_id': spec.get('model_id', ''),
            'invest_version': args.invest_version,
            'invest_output_id': output_id,
            'units': output_spec.get('units') or '',
            'results_suffix': args.suffix,
            'source_file': os.path.relpath(path, workspace).replace('\\', '/'),
            'description': ' '.join((output_spec.get('about') or '').split()),
        }
        properties.update(extra_properties)
        properties = {k: v for k, v in properties.items() if v not in ('', None)}
        name = asset_name(output_id + args.suffix)
        entry = {'output_id': output_id, 'source': path,
                 'asset_id': f'{asset_root}/{name}', 'properties': properties}

        lower = path.lower()
        if lower.endswith(RASTER_EXTENSIONS):
            info = raster_info(path)
            categorical = output_spec.get('data_type') == 'integer'
            entry.update(
                kind='raster', categorical=categorical,
                pyramiding='MODE' if categorical else 'MEAN',
                overview_resampling='MODE' if categorical else 'AVERAGE',
                nodata=info['nodata'], datatype=info['datatype'],
                band_count=info['band_count'],
                staged=f'{staging_rel}/{name}.tif',
                gcs=f'{bucket}/{name}.tif')
            if info['nodata'] is None:
                problems.append(f'`{output_id}` has no nodata value; Earth Engine '
                                'will show every pixel as valid')
        elif lower.endswith(VECTOR_EXTENSIONS):
            info = vector_info(path)
            entry.update(kind='vector', layers=info['layers'],
                         fields=info['fields'],
                         feature_count=info['feature_count'],
                         staged=f'{staging_rel}/{name}.csv',
                         gcs=f'{bucket}/{name}.csv')
            if len(info['layers']) > 1:
                problems.append(f'`{output_id}` has {len(info["layers"])} layers; '
                                f'only the first ({info["layers"][0]}) is planned')
            if args.method == 'cog':
                entry['note'] = 'vectors are always ingested as tables'
        else:
            problems.append(f'`{output_id}` ({os.path.basename(path)}) is not a '
                            'raster or vector; skipped')
            continue
        plan.append(entry)

    if not plan:
        sys.exit('Nothing to upload:\n  ' + '\n  '.join(problems))

    # --- Write the upload script --------------------------------------------
    lines = [
        '#!/usr/bin/env bash',
        '# Upload InVEST outputs to Google Earth Engine.',
        f'# Model:     {spec.get("model_id", "")} ({spec.get("model_title", "")})',
        f'# InVEST:    {args.invest_version or "unknown"}',
        f'# Workspace: {workspace}',
        f'# Project:   {args.project}',
        f'# Assets:    {asset_root}',
        f'# Staging:   {bucket}',
        f'# Method:    {args.method}',
        '#',
        '# Set DRY_RUN=1 to run only the local conversions and print the',
        '# Google Cloud / Earth Engine commands instead of running them.',
        'set -euo pipefail',
        'cd "$(dirname "${BASH_SOURCE[0]}")"',
        '',
        'cloud() {',
        '    if [ "${DRY_RUN:-0}" = "1" ]; then',
        '        printf "DRY RUN:"; printf " %q" "$@"; printf "\\n"',
        '    else',
        '        "$@"',
        '    fi',
        '}',
        '',
        f'EE="earthengine --project {quote(args.project)}"',
        '',
        '# 1. Convert outputs to upload-ready files (local only).',
    ]
    for entry in plan:
        if entry['kind'] == 'raster':
            lines.append(
                'gdal_translate -q -of COG -co COMPRESS=DEFLATE -co BLOCKSIZE=512 '
                f'-co OVERVIEW_RESAMPLING={entry["overview_resampling"]} '
                '-co BIGTIFF=IF_SAFER '
                f'{quote(entry["source"])} {quote(entry["staged"])}')
        else:
            layer = entry['layers'][0] if entry['layers'] else ''
            lines.append(
                'ogr2ogr -f CSV -overwrite -t_srs EPSG:4326 -dim XY -lco GEOMETRY=AS_WKT '
                f'{quote(entry["staged"])} {quote(entry["source"])} {quote(layer)}')
    lines += ['', '# 2. Copy the files to Cloud Storage.']
    for entry in plan:
        lines.append(f'cloud gcloud storage cp {quote(entry["staged"])} '
                     f'{quote(entry["gcs"])}')
    lines += ['', '# 3. Create the Earth Engine folder (no-op if it exists).',
              f'cloud $EE create folder -p {quote(asset_root)}', '',
              '# 4. Start the uploads.']
    for entry in plan:
        time_flag = (f'--time_start {quote(args.time_start)} '
                     if args.time_start else '')
        if entry['kind'] == 'raster' and args.method == 'cog':
            manifest = {
                'name': entry['asset_id'],
                'tilesets': [{'id': 'default',
                              'sources': [{'uris': [entry['gcs']]}]}],
                'bands': [{'id': asset_name(entry['output_id']),
                           'tilesetId': 'default', 'tilesetBandIndex': 0,
                           'pyramidingPolicy': entry['pyramiding']}],
                'properties': entry['properties'],
            }
            if entry['nodata'] is not None:
                manifest['missingData'] = {'values': [entry['nodata']]}
            if args.time_start:
                manifest['startTime'] = f'{args.time_start}T00:00:00Z' \
                    if len(args.time_start) == 10 else args.time_start
            os.makedirs(manifest_dir, exist_ok=True)
            manifest_rel = f'manifests/{asset_name(entry["output_id"] + args.suffix)}.json'
            with open(os.path.join(out_dir, manifest_rel), 'w',
                      encoding='utf-8') as manifest_file:
                json.dump(manifest, manifest_file, indent=2)
            lines.append(f'cloud $EE upload external_image --manifest '
                         f'{quote(manifest_rel)}')
        elif entry['kind'] == 'raster':
            nodata_flag = (f'--nodata_value {quote(entry["nodata"])} '
                           if entry['nodata'] is not None else '')
            lines.append(
                f'cloud $EE upload image --asset_id {quote(entry["asset_id"])} '
                f'--pyramiding_policy {entry["pyramiding"].lower()} '
                f'--bands {quote(asset_name(entry["output_id"]))} '
                f'{nodata_flag}{time_flag}'
                f'{property_flags(entry["properties"])} {quote(entry["gcs"])}')
        else:
            lines.append(
                f'cloud $EE upload table --asset_id {quote(entry["asset_id"])} '
                f'--primary_geometry_column WKT {time_flag}'
                f'{property_flags(entry["properties"])} {quote(entry["gcs"])}')
    lines += ['', '# 5. Check progress (ingestion runs as Earth Engine tasks).',
              'cloud $EE task list', '']
    script_path = os.path.join(out_dir, 'upload_to_gee.sh')
    with open(script_path, 'w', encoding='utf-8') as script_file:
        script_file.write('\n'.join(lines))
    os.chmod(script_path, 0o755)

    # --- Write the plan summary ----------------------------------------------
    md = ['# Earth Engine upload plan', '',
          f'- Project: `{args.project}`', f'- Asset folder: `{asset_root}`',
          f'- Staging bucket: `{bucket}`', f'- Method: `{args.method}`', '',
          '| Output | Kind | Asset id | Pyramiding | Nodata | Units |',
          '|---|---|---|---|---|---|']
    for entry in plan:
        md.append(f'| `{entry["output_id"]}` | {entry["kind"]} | '
                  f'`{entry["asset_id"]}` | {entry.get("pyramiding", "–")} | '
                  f'{entry.get("nodata", "–")} | '
                  f'{entry["properties"].get("units", "")} |')
    if problems:
        md += ['', '## Problems', ''] + [f'- {p}' for p in problems]
    md += ['', 'Properties set on every asset: ' + ', '.join(
        f'`{k}`' for k in sorted(set().union(*(e['properties'] for e in plan))))]
    with open(os.path.join(out_dir, 'upload_plan.md'), 'w',
              encoding='utf-8') as md_file:
        md_file.write('\n'.join(md) + '\n')
    with open(os.path.join(out_dir, 'upload_plan.json'), 'w',
              encoding='utf-8') as json_file:
        json.dump({'method': args.method, 'asset_root': asset_root,
                   'bucket': bucket, 'outputs': plan, 'problems': problems},
                  json_file, indent=2)

    print('\n'.join(md))
    print(f'\nWrote {script_path}')
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
