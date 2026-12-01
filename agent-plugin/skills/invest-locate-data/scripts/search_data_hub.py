"""Search the NatCap Data Hub for datasets that fit an InVEST model's inputs.

Queries the Data Hub Abstraction Layer (DHAL) the same way the InVEST
Workbench does: one request per input, using that input's keywords as
``tags``, the keywords of a table's index column as ``index_tags``, the input
type as ``datatype``, and (for rasters and vectors) the WGS84 bounding box as
``extent``.

Uses only the Python standard library.

Examples:
    python search_data_hub.py sdr --bbox 74 10 77 14
    python search_data_hub.py sdr --bbox 74 10 77 14 --input lulc_path
    python search_data_hub.py sdr --input biophysical_table_path \\
        --sibling "ESA CCI LULC"
    python search_data_hub.py --list-models
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

DHAL_URL = 'https://data.naturalcapitalalliance.stanford.edu/dhal/search_dataset/'
KEYWORDS_JSON = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), '..', 'references',
    'data-hub-keywords.json')


def _kw_strings(keywords):
    out = []
    for kw in keywords or []:
        out.append(kw['value'])
        out.extend(kw.get('aliases', []))
    return out


def inputs_from_installed_invest(model_id):
    """Read keywords from `invest getspec --json`, if this InVEST has them."""
    import subprocess
    try:
        proc = subprocess.run(
            ['invest', 'getspec', '--json', model_id],
            capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0 or '"keywords"' not in proc.stdout:
        return None
    model_spec = json.loads(proc.stdout)
    type_map = {'raster': 'raster', 'vector': 'vector', 'csv': 'table'}
    # `invest getspec --json` serializes inputs as "args", keyed by input id.
    inputs = model_spec.get('args') or model_spec.get('inputs') or {}
    if isinstance(inputs, dict):
        inputs = [dict(v, id=k) for k, v in inputs.items()]
    rows = []
    for inp in inputs:
        dtype = type_map.get(inp.get('type'))
        tags = _kw_strings(inp.get('keywords'))
        index_tags = []
        index_col = inp.get('index_col')
        children = inp.get('fields') or inp.get('columns') or inp.get('contents') or []
        if isinstance(children, dict):
            children = [dict(v, id=k) for k, v in children.items()]
        for child in children:
            child_tags = _kw_strings(child.get('keywords'))
            if index_col and child.get('id') == index_col:
                index_tags += child_tags
            else:
                tags += child_tags
        if dtype and (tags or index_tags):
            rows.append({'input': inp['id'], 'datatype': dtype,
                         'required': inp.get('required', True),
                         'tags': sorted(set(tags)),
                         'index_tags': sorted(set(index_tags))})
    return rows or None


def inputs_from_bundled_table(model_id):
    with open(KEYWORDS_JSON) as f:
        table = json.load(f)
    if model_id not in table['models']:
        sys.exit(f'No Data Hub keywords recorded for model "{model_id}". '
                 f'Known models: {", ".join(sorted(table["models"]))}')
    return table['models'][model_id]


def search(row, bbox, sibling, use_extent_for_tables):
    params = [('tags', t) for t in row['tags']]
    params += [('index_tags', t) for t in row['index_tags']]
    params.append(('datatype', row['datatype']))
    if bbox and (row['datatype'] != 'table' or use_extent_for_tables):
        params += [('extent', str(c)) for c in bbox]
    if sibling:
        params.append(('sibling', sibling))
    url = f'{DHAL_URL}?{urllib.parse.urlencode(params)}'
    request = urllib.request.Request(
        url, headers={'User-Agent': 'invest-locate-data-skill'})
    try:
        with urllib.request.urlopen(request, timeout=120) as resp:
            return url, json.load(resp)
    except urllib.error.HTTPError as error:
        body = error.read().decode('utf-8', 'replace')[:500]
        return url, {'error': f'HTTP {error.code}: {body}'}
    except urllib.error.URLError as error:
        return url, {'error': str(error.reason)}


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('model_id', nargs='?')
    parser.add_argument('--bbox', nargs=4, type=float,
                        metavar=('WEST', 'SOUTH', 'EAST', 'NORTH'),
                        help='Data extent in WGS84 decimal degrees.')
    parser.add_argument('--input', action='append',
                        help='Only search this input id (repeatable).')
    parser.add_argument('--sibling', help=(
        'A Data Hub collection name (e.g. "ESA CCI LULC") to restrict results '
        'to datasets made to go with an already-chosen dataset.'))
    parser.add_argument('--table-extent', action='store_true', help=(
        'Also send the extent for table searches (the Workbench does not).'))
    parser.add_argument('--json', action='store_true',
                        help='Print the raw DHAL responses as JSON.')
    parser.add_argument('--list-models', action='store_true')
    args = parser.parse_args()

    if args.list_models:
        with open(KEYWORDS_JSON) as f:
            print('\n'.join(sorted(json.load(f)['models'])))
        return
    if not args.model_id:
        parser.error('model_id is required')

    rows = inputs_from_installed_invest(args.model_id)
    source = 'installed InVEST (invest getspec)'
    if rows is None:
        rows = inputs_from_bundled_table(args.model_id)
        source = 'bundled references/data-hub-keywords.json'
    if args.input:
        rows = [r for r in rows if r['input'] in args.input]
        if not rows:
            sys.exit(f'None of {args.input} have Data Hub keywords for {args.model_id}.')

    all_results = {}
    print(f'# {args.model_id}: keywords from {source}', file=sys.stderr)
    for row in rows:
        if row['datatype'] in ('raster', 'vector') and not args.bbox:
            print(f'\n## {row["input"]} ({row["datatype"]}): skipped, needs --bbox')
            continue
        url, result = search(row, args.bbox, args.sibling, args.table_extent)
        all_results[row['input']] = {'query': url, **row, 'response': result}
        if args.json:
            continue
        print(f'\n## {row["input"]} ({row["datatype"]}, required: {row["required"]})')
        print(f'tags: {row["tags"]}' + (
            f'  index_tags: {row["index_tags"]}' if row['index_tags'] else ''))
        if 'error' in result or 'datasets' not in result:
            print(f'  ERROR: {result.get("error", result)}')
            continue
        if not result['datasets']:
            print('  no matches')
        for ds in result['datasets']:
            pixel = ds.get('pixel_size')
            print(f'  - {ds["name"]}')
            print(f'    url: {ds["dataset_url"]}')
            print(f'    catalog: {ds["source_catalog_url"]}')
            print(f'    extent: {ds.get("extent")}  pixel: {pixel} {ds.get("crs_units") or ""}'
                  f'  collection: {ds.get("collection")}  license: {ds["license"].get("title")}')
    if args.json:
        json.dump(all_results, sys.stdout, indent=1)


if __name__ == '__main__':
    main()
