#!/usr/bin/env python3
"""Find data in any STAC catalog: a STAC API or a static catalog.

Has extra support for Microsoft's Planetary Computer, whose data files
need a short-lived access token (a SAS token) before they can be read.

Uses only the Python standard library. The GDAL command-line tools (not
needed by this script) read the files it lists.

Subcommands::

    collections URL [--search WORDS]     list (or search) the collections
    collection URL ID                    describe one collection: licence,
                                         dates, assets, bands, class legend
    search URL --collections ID[,ID]     find items by bbox, date, and filter;
           --bbox W S E N [...]          writes them to a GeoJSON file
    hrefs ITEMS.geojson --asset KEY      list one asset's files, as GDAL paths
           [--sign auto|pc|none]         (signed for the Planetary Computer)
    token COLLECTION_ID                  print a Planetary Computer SAS token
                                         and the matching GDAL settings

URL is a STAC API landing page (e.g.
https://planetarycomputer.microsoft.com/api/stac/v1) or a static catalog's
catalog.json / collection.json.

Only search parameters (collection ids, a bounding box, dates, filters) are
sent. Never put personal details or the user's file contents in a query.

Exit codes: 0 success, 1 an error (printed), 2 nothing found.
"""
import argparse
import datetime
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

USER_AGENT = 'invest-locate-data-stac/1.0'
PC_HOST = 'planetarycomputer.microsoft.com'
PC_API = 'https://planetarycomputer.microsoft.com/api/stac/v1'
PC_TOKEN_URL = 'https://planetarycomputer.microsoft.com/api/sas/v1/token/{}'
# Optional Planetary Computer subscription key (raises rate limits).
PC_KEY_ENV = 'PC_SDK_SUBSCRIPTION_KEY'


class StacError(Exception):
    pass


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

def _request(url, body=None, method=None, tries=4):
    """GET (or POST ``body`` as JSON) and return the decoded JSON."""
    headers = {'User-Agent': USER_AGENT, 'Accept': 'application/json'}
    if PC_HOST in urllib.parse.urlparse(url).netloc and \
            os.environ.get(PC_KEY_ENV):
        headers['Ocp-Apim-Subscription-Key'] = os.environ[PC_KEY_ENV]
    data = None
    if body is not None:
        data = json.dumps(body).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    for attempt in range(tries):
        request = urllib.request.Request(
            url, data=data, headers=headers,
            method=method or ('POST' if body is not None else 'GET'))
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                return json.loads(response.read().decode('utf-8'))
        except urllib.error.HTTPError as error:
            if error.code in (429, 500, 502, 503, 504) and \
                    attempt < tries - 1:
                time.sleep(2 ** attempt * 2)
                continue
            detail = error.read().decode('utf-8', 'replace')[:500]
            raise StacError(f'HTTP {error.code} from {url}: {detail}')
        except (urllib.error.URLError, TimeoutError) as error:
            if attempt < tries - 1:
                time.sleep(2 ** attempt * 2)
                continue
            raise StacError(f'could not reach {url}: {error}')
        except ValueError:
            raise StacError(f'{url} did not return JSON')


def _link(doc, rel):
    for link in doc.get('links', []):
        if link.get('rel') == rel:
            return link
    return None


def _links(doc, rel):
    return [link for link in doc.get('links', []) if link.get('rel') == rel]


def _resolve(href, base):
    return urllib.parse.urljoin(base, href)


def open_root(url):
    """Open a STAC API landing page or a static catalog.

    Returns (doc, kind), where kind is 'api' (has item search) or 'static'.
    """
    doc = _request(url)
    if _link(doc, 'search') or any(
            'item-search' in c for c in doc.get('conformsTo', [])):
        return doc, 'api'
    return doc, 'static'


def _is_pc(url):
    return PC_HOST in urllib.parse.urlparse(url or '').netloc


# ---------------------------------------------------------------------------
# collections / collection
# ---------------------------------------------------------------------------

def iter_collections(url):
    doc, kind = open_root(url)
    if kind == 'api' or _link(doc, 'data'):
        data = _link(doc, 'data')
        next_url = (_resolve(data['href'], url) if data
                    else url.rstrip('/') + '/collections')
        while next_url:
            page = _request(next_url)
            for collection in page.get('collections', []):
                yield collection
            nxt = _link(page, 'next')
            next_url = _resolve(nxt['href'], next_url) if nxt else None
        return
    # Static catalog: collections are child links (one level is enough for
    # most catalogs; deeper ones are found by `search`).
    if doc.get('type') == 'Collection':
        yield doc
    for child in _links(doc, 'child'):
        child_url = _resolve(child['href'], url)
        try:
            child_doc = _request(child_url)
        except StacError as error:
            print(f'warning: {error}', file=sys.stderr)
            continue
        if child_doc.get('type') == 'Collection':
            child_doc.setdefault('_href', child_url)
            yield child_doc


def _interval(collection):
    try:
        start, end = collection['extent']['temporal']['interval'][0]
    except (KeyError, IndexError, TypeError, ValueError):
        return ''
    return f'{(start or "..")[:10]}/{(end or "..")[:10]}'


def cmd_collections(options):
    phrase = (options.search or '').lower().strip()
    words = phrase.split()
    scored = []
    for collection in iter_collections(options.url):
        head = ' '.join([collection.get('id', ''),
                         collection.get('title') or '',
                         ' '.join(collection.get('keywords') or [])]).lower()
        text = ' '.join([head, collection.get('description') or '',
                         collection.get('msft:short_description') or '']
                        ).lower()
        if not all(w in text for w in words):
            continue
        # Best first: the phrase in the id, title or keywords; then the
        # phrase anywhere; then all the words somewhere.
        score = 2 if phrase in head else 1 if phrase in text else 0
        scored.append((-score, len(scored), collection))
    rows = [collection for _, _, collection in sorted(scored)]
    if options.json:
        json.dump(rows, sys.stdout, indent=1)
        print()
        return 0 if rows else 2
    for collection in rows:
        print(f'{collection["id"]} | {collection.get("title") or ""} | '
              f'{_interval(collection)} | {collection.get("license") or ""}')
    print(f'{len(rows)} collection(s)', file=sys.stderr)
    return 0 if rows else 2


def _find_collection(url, collection_id):
    doc, kind = open_root(url)
    if kind == 'api' or _link(doc, 'data'):
        return _request(f'{url.rstrip("/")}/collections/'
                        f'{urllib.parse.quote(collection_id)}')
    for collection in iter_collections(url):
        if collection.get('id') == collection_id:
            return collection
    raise StacError(f'collection {collection_id} not found in {url}')


def _short_type(media_type):
    media_type = media_type or ''
    if 'cloud-optimized' in media_type:
        return 'COG'
    return media_type.split(';')[0]


def _describe_asset(key, asset, out):
    roles = ','.join(asset.get('roles', []))
    out.append(f'  {key}: {_short_type(asset.get("type"))}'
               + (f' [{roles}]' if roles else '')
               + (f' - {asset["title"]}' if asset.get('title') else ''))
    for band in asset.get('raster:bands', [])[:6]:
        parts = [f'{k}={band[k]}' for k in (
            'data_type', 'nodata', 'spatial_resolution', 'unit', 'scale',
            'offset') if k in band]
        if parts:
            out.append('      band: ' + ', '.join(parts))
    for band in asset.get('eo:bands', [])[:12]:
        out.append(f'      eo band: {band.get("name")} '
                   f'{band.get("common_name") or ""} '
                   f'{band.get("center_wavelength") or ""}'.rstrip())
    classes = asset.get('classification:classes') or asset.get('file:values')
    if classes:
        out.append(f'      classes ({len(classes)}):')
        for item in classes[:40]:
            value = item.get('value', item.get('values'))
            if isinstance(value, list):
                value = ','.join(str(v) for v in value)
            label = (item.get('description') or item.get('name') or
                     item.get('summary') or '')
            out.append(f'        {value}: {label}')
        if len(classes) > 40:
            out.append('        ...')
    if asset.get('href'):
        out.append(f'      href: {asset["href"]}')


def cmd_collection(options):
    collection = _find_collection(options.url, options.collection)
    if options.json:
        json.dump(collection, sys.stdout, indent=1)
        print()
        return 0
    out = [f'{collection["id"]}: {collection.get("title") or ""}']
    description = re.sub(r'\s+', ' ', collection.get(
        'msft:short_description') or collection.get('description') or '')
    if description:
        out.append(f'  {description[:700]}')
    license_links = [link['href'] for link in collection.get('links', [])
                     if link.get('rel') == 'license']
    out.append(f'  licence: {collection.get("license") or "?"}'
               + (f' ({license_links[0]})' if license_links else ''))
    providers = [p.get('name') for p in collection.get('providers', [])]
    if providers:
        out.append(f'  providers: {", ".join(filter(None, providers))}')
    out.append(f'  dates: {_interval(collection)}')
    try:
        out.append(f'  bbox: {collection["extent"]["spatial"]["bbox"][0]}')
    except (KeyError, IndexError):
        pass
    for key in ('sci:doi', 'sci:citation'):
        if collection.get(key):
            out.append(f'  {key}: {collection[key]}')
    if collection.get('msft:requires_account'):
        out.append('  NOTE: needs a Planetary Computer account to read')
    summaries = collection.get('summaries') or {}
    for key in ('gsd', 'proj:epsg', 'proj:code', 'platform', 'instruments'):
        if key in summaries:
            out.append(f'  {key}: {json.dumps(summaries[key])[:200]}')
    variables = collection.get('cube:variables') or {}
    data_vars = {k: v for k, v in variables.items()
                 if v.get('type') == 'data'}
    if data_vars:
        out.append('  variables (a data cube, e.g. Zarr):')
        for name, var in data_vars.items():
            unit = var.get('unit') or var.get('attrs', {}).get('units') or ''
            text = (var.get('description') or
                    var.get('attrs', {}).get('long_name') or '')
            out.append(f'    {name} [{unit}]: {text[:80]}')
    assets = {k: v for k, v in (collection.get('assets') or {}).items()
              if k != 'thumbnail' and
              not set(v.get('roles', [])) & {'thumbnail', 'overview'}}
    if assets:
        out.append('collection assets (files for the whole collection):')
        for key, asset in assets.items():
            _describe_asset(key, asset, out)
    item_assets = collection.get('item_assets') or {}
    if item_assets:
        out.append('item assets (in every item):')
        for key, asset in item_assets.items():
            _describe_asset(key, asset, out)
    print('\n'.join(out))
    return 0


# ---------------------------------------------------------------------------
# search
# ---------------------------------------------------------------------------

def _parse_time(text):
    if not text or text == '..':
        return None
    text = text.replace('Z', '+00:00')
    if len(text) == 4:
        text += '-01-01'
    if len(text) == 7:
        text += '-01'
    value = datetime.datetime.fromisoformat(text)
    if value.tzinfo is None:
        value = value.replace(tzinfo=datetime.timezone.utc)
    return value


def _time_range(datetime_param):
    if not datetime_param:
        return None, None
    start, end = rfc3339_interval(datetime_param).split('/', 1)
    return _parse_time(start), _parse_time(end)


def _item_times(item):
    props = item.get('properties', {})
    start = props.get('start_datetime') or props.get('datetime')
    end = props.get('end_datetime') or props.get('datetime')
    return _parse_time(start), _parse_time(end)


def _bbox_intersects(a, b):
    return not (a[2] < b[0] or a[0] > b[2] or a[3] < b[1] or a[1] > b[3])


def _matches(item, options, t_start, t_end, check_collection=True):
    if check_collection and options.collections and \
            item.get('collection') and \
            item['collection'] not in options.collections:
        return False
    if options.bbox and item.get('bbox'):
        box = item['bbox']
        if len(box) == 6:
            box = [box[0], box[1], box[3], box[4]]
        if not _bbox_intersects(box, options.bbox):
            return False
    if t_start or t_end:
        i_start, i_end = _item_times(item)
        if t_end and i_start and i_start > t_end:
            return False
        if t_start and i_end and i_end < t_start:
            return False
    return True


def search_api(root_url, landing, options):
    search = _link(landing, 'search')
    search_url = (_resolve(search['href'], root_url) if search
                  else root_url.rstrip('/') + '/search')
    methods = {link.get('method', 'GET').upper()
               for link in _links(landing, 'search')} or {'POST'}
    body = {'limit': min(options.max_items, options.page_size)}
    if options.collections:
        body['collections'] = options.collections
    if options.bbox:
        body['bbox'] = options.bbox
    if options.intersects:
        with open(options.intersects, encoding='utf-8') as file:
            geometry = json.load(file)
        if geometry.get('type') == 'FeatureCollection':
            if len(geometry['features']) != 1:
                raise StacError('--intersects needs a single geometry; '
                                'dissolve or simplify the AOI first')
            geometry = geometry['features'][0]['geometry']
        elif geometry.get('type') == 'Feature':
            geometry = geometry['geometry']
        body['intersects'] = geometry
    if options.datetime:
        body['datetime'] = rfc3339_interval(options.datetime)
    if options.ids:
        body['ids'] = options.ids
    if options.filter:
        if options.filter.lstrip().startswith('{'):
            body['filter'] = json.loads(options.filter)
            body['filter-lang'] = 'cql2-json'
        else:
            body['filter'] = options.filter
            body['filter-lang'] = 'cql2-text'
    if options.query:
        body['query'] = json.loads(options.query)
    if options.sortby:
        body['sortby'] = [
            {'field': f.lstrip('+-'),
             'direction': 'desc' if f.startswith('-') else 'asc'}
            for f in options.sortby.split(',')]

    items = []
    # CQL2 text filters can only be sent with GET (POST needs CQL2 JSON).
    text_filter = body.get('filter-lang') == 'cql2-text'
    use_post = 'POST' in methods and not text_filter
    request = (search_url, body if use_post else None)
    if not use_post:
        request = (search_url + '?' + _get_query(body), None)
    pages = 0
    seen = set()
    while request and len(items) < options.max_items:
        url, payload = request
        try:
            page = _request(url, body=payload)
        except StacError as error:
            if use_post and pages == 0 and 'HTTP 405' in str(error):
                use_post = False
                request = (search_url + '?' + _get_query(body), None)
                continue
            raise
        pages += 1
        for feature in page.get('features', []):
            key = (feature.get('collection'), feature.get('id'))
            if key not in seen:  # some APIs repeat items across pages
                seen.add(key)
                items.append(feature)
        nxt = _link(page, 'next')
        if not nxt or not page.get('features'):
            break
        if nxt.get('body') is not None:
            next_body = (dict(payload or {}, **nxt['body'])
                         if nxt.get('merge') else nxt['body'])
            request = (_resolve(nxt['href'], url), next_body)
        else:
            request = (_resolve(nxt['href'], url), None)
    return items[:options.max_items], body


def _rfc3339(text, end):
    """Expand a date shorthand (2021, 2021-06, 2021-06-15) to RFC 3339."""
    if text in ('', '..') or 'T' in text:
        return text
    if re.fullmatch(r'\d{4}', text):
        text = f'{text}-12-31' if end else f'{text}-01-01'
    elif re.fullmatch(r'\d{4}-\d{2}', text):
        year, month = map(int, text.split('-'))
        if end:
            following = datetime.date(year + month // 12, month % 12 + 1, 1)
            text = (following - datetime.timedelta(days=1)).isoformat()
        else:
            text += '-01'
    return text + ('T23:59:59Z' if end else 'T00:00:00Z')


def rfc3339_interval(text):
    """A STAC datetime parameter from shorthand: "2021" is the whole year,
    "2020/2021" two years, "2019/.." from 2019 on."""
    if '/' in text:
        start, end = text.split('/', 1)
        return f'{_rfc3339(start, False)}/{_rfc3339(end, True)}'
    if 'T' in text:
        return text
    return f'{_rfc3339(text, False)}/{_rfc3339(text, True)}'


def _get_query(body):
    params = {}
    for key, value in body.items():
        if key in ('collections', 'ids', 'bbox'):
            params[key] = ','.join(str(v) for v in value)
        elif key in ('intersects', 'query') or (key == 'filter' and
                                                isinstance(value, dict)):
            params[key] = json.dumps(value)
        elif key == 'sortby':
            params[key] = ','.join(
                ('-' if s['direction'] == 'desc' else '+') + s['field']
                for s in value)
        else:
            params[key] = value
    return urllib.parse.urlencode(params)


def search_static(root_url, root, options):
    """Walk a static catalog's child and item links.

    Every document is a separate request, so with --collections the walk
    goes into the wanted collections first.
    """
    t_start, t_end = _time_range(options.datetime)
    wanted = [c.lower() for c in (options.collections or [])]
    items = []
    # Entries: (url, document or None, collection id, inside a wanted one)
    queue = [(root_url, root, None, False)]
    seen = {root_url}
    requests = 0
    while queue and len(items) < options.max_items:
        url, doc, collection_id, inside = queue.pop(0)
        if doc is None:
            if requests >= options.max_requests:
                print(f'warning: stopped after {options.max_requests} '
                      'requests (raise --max-requests, or use a STAC API '
                      'if there is one)', file=sys.stderr)
                break
            try:
                doc = _request(url)
            except StacError as error:
                print(f'warning: {error}', file=sys.stderr)
                continue
            requests += 1
        if doc.get('type') == 'Feature':
            if not doc.get('collection') and collection_id:
                doc['collection'] = collection_id
            # The walk only enters wanted collections, so an item's own
            # (often more specific) collection id isn't checked again.
            if _matches(doc, options, t_start, t_end,
                        check_collection=not inside):
                doc['_href'] = url
                items.append(doc)
            continue
        if doc.get('type') == 'Collection':
            collection_id = doc.get('id')
            if options.collections and not inside:
                if collection_id not in options.collections:
                    continue
                inside = True
            if options.bbox:
                try:
                    box = doc['extent']['spatial']['bbox'][0]
                    if len(box) == 6:
                        box = [box[0], box[1], box[3], box[4]]
                    if not _bbox_intersects(box, options.bbox):
                        continue
                except (KeyError, IndexError):
                    pass
        front = []
        for link in doc.get('links', []):
            if link.get('rel') not in ('child', 'item'):
                continue
            href = _resolve(link['href'], url)
            if href in seen:
                continue
            seen.add(href)
            label = (link['href'] + ' ' + (link.get('title') or '')).lower()
            if inside or (wanted and any(c in label for c in wanted)):
                front.append((href, None, collection_id, inside))
            else:
                queue.append((href, None, collection_id, inside))
        queue[:0] = front
    return items[:options.max_items], {'static_catalog': root_url}


def _item_row(item):
    props = item.get('properties', {})
    if props.get('datetime'):
        when = props['datetime'][:10]
    else:
        when = (f'{(props.get("start_datetime") or "..")[:10]}/'
                f'{(props.get("end_datetime") or "..")[:10]}')
    extra = []
    if 'eo:cloud_cover' in props:
        extra.append(f'cloud {props["eo:cloud_cover"]:.0f}%')
    code = props.get('proj:code') or (
        f'EPSG:{props["proj:epsg"]}' if props.get('proj:epsg') else '')
    if code:
        extra.append(code)
    assets = ','.join(list(item.get('assets', {}))[:8])
    return (f'{item.get("collection") or ""} | {item.get("id")} | {when}'
            + (f' | {", ".join(extra)}' if extra else '')
            + f' | assets: {assets}')


def cmd_search(options):
    if options.collections:
        options.collections = [c.strip() for c in
                               options.collections.split(',') if c.strip()]
    if options.ids:
        options.ids = [i.strip() for i in options.ids.split(',')]
    if options.bbox:
        west, south, east, north = options.bbox
        if not (-180 <= west <= 180 and -180 <= east <= 180 and
                -90 <= south <= 90 and -90 <= north <= 90):
            raise StacError('--bbox must be W S E N in WGS84 degrees')
        if south > north:
            raise StacError('--bbox: south is greater than north (is the '
                            'order W S E N?)')
    landing, kind = open_root(options.url)
    if kind == 'api':
        items, params = search_api(options.url, landing, options)
    else:
        if options.filter or options.query:
            raise StacError('--filter and --query need a STAC API; a '
                            'static catalog can only be filtered by '
                            'collection, bbox and date')
        items, params = search_static(options.url, landing, options)
    for item in items:
        print(_item_row(item))
    print(f'{len(items)} item(s)'
          + (f' (stopped at --max-items {options.max_items})'
             if len(items) >= options.max_items else ''), file=sys.stderr)
    if options.out:
        collection = {
            'type': 'FeatureCollection',
            'stac_root': options.url,
            'search': params,
            'retrieved': datetime.datetime.now(
                datetime.timezone.utc).isoformat(timespec='seconds'),
            'features': items,
        }
        with open(options.out, 'w', encoding='utf-8') as file:
            json.dump(collection, file)
        print(f'wrote {options.out}', file=sys.stderr)
    return 0 if items else 2


# ---------------------------------------------------------------------------
# hrefs / token
# ---------------------------------------------------------------------------

_TOKENS = {}


def pc_token(collection_id):
    """A Planetary Computer SAS token for ``collection_id`` (cached)."""
    cached = _TOKENS.get(collection_id)
    if cached and cached[1] > time.time() + 300:
        return cached[0], cached[2]
    doc = _request(PC_TOKEN_URL.format(urllib.parse.quote(collection_id)))
    expiry_text = doc.get('msft:expiry', '')
    try:
        expiry = _parse_time(expiry_text).timestamp()
    except (TypeError, ValueError):
        expiry = time.time() + 1800
    _TOKENS[collection_id] = (doc['token'], expiry, expiry_text)
    return doc['token'], expiry_text


def to_gdal_path(href, token=None):
    """A path GDAL can open over the network, with the token if given."""
    if href.startswith('s3://'):
        return '/vsis3/' + href[5:]
    if href.startswith('gs://'):
        return '/vsigs/' + href[5:]
    if href.startswith(('abfs://', 'az://')):
        return '/vsiaz/' + href.split('://', 1)[1]
    if token:
        href += ('&' if '?' in href else '?') + token
    if href.startswith(('http://', 'https://')):
        return '/vsicurl/' + href
    return href


def cmd_hrefs(options):
    with open(options.items, encoding='utf-8') as file:
        collection = json.load(file)
    sign = options.sign
    if sign == 'auto':
        sign = 'pc' if _is_pc(collection.get('stac_root')) else 'none'
    lines = []
    missing = []
    expiries = set()
    for item in collection.get('features', []):
        asset = item.get('assets', {}).get(options.asset)
        if not asset:
            missing.append(item.get('id'))
            continue
        href = asset['href']
        base = item.get('_href')
        if base and not re.match(r'^[a-z][a-z0-9+.-]*://', href):
            href = _resolve(href, base)
        token = None
        if sign == 'pc' and '.blob.core.windows.net' in href:
            token, expiry = pc_token(item.get('collection'))
            expiries.add(expiry)
        lines.append(to_gdal_path(href, token) if options.gdal else
                     (href + ('&' if '?' in href else '?') + token
                      if token else href))
    if any(line.startswith(('/vsis3/', 's3://')) for line in lines):
        payer = any(
            (item.get('assets', {}).get(options.asset, {}).get(
                'storage:requester_pays') or item.get('properties', {}).get(
                'storage:requester_pays'))
            for item in collection.get('features', []))
        if payer:
            print('note: these S3 files are "requester pays": reading them '
                  'needs AWS credentials, AWS_REQUEST_PAYER=requester, and '
                  'costs the reader money. Ask the user first.',
                  file=sys.stderr)
        else:
            print('note: for public S3 buckets, set AWS_NO_SIGN_REQUEST=YES '
                  'before reading with GDAL.', file=sys.stderr)
    if missing:
        print(f'warning: {len(missing)} item(s) have no asset '
              f'"{options.asset}" (e.g. {missing[0]})', file=sys.stderr)
    if options.out:
        with open(options.out, 'w', encoding='utf-8') as file:
            file.write('\n'.join(lines) + ('\n' if lines else ''))
        print(f'wrote {len(lines)} path(s) to {options.out}',
              file=sys.stderr)
    else:
        print('\n'.join(lines))
    if expiries:
        print(f'signed URLs expire at {min(expiries)} (UTC); sign again '
              'after that. Never save them in a datastack or a record.',
              file=sys.stderr)
    return 0 if lines else 2


def cmd_token(options):
    token, expiry = pc_token(options.collection)
    collection = _request(f'{PC_API}/collections/'
                          f'{urllib.parse.quote(options.collection)}')
    account = collection.get('msft:storage_account')
    container = collection.get('msft:container')
    print(f'# Planetary Computer token for {options.collection}, expires '
          f'{expiry} (UTC)')
    if account:
        print(f'export AZURE_STORAGE_ACCOUNT={account}')
    print(f"export AZURE_STORAGE_SAS_TOKEN='{token}'")
    if account and container:
        print(f'# then open files as /vsiaz/{container}/<path>, e.g. a '
              'Zarr store: ZARR:"/vsiaz/<container>/<store>.zarr":/<var>')
    return 0


# ---------------------------------------------------------------------------

def build_parser():
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    sub = parser.add_subparsers(dest='command', required=True)

    p = sub.add_parser('collections', help='list or search collections')
    p.add_argument('url')
    p.add_argument('--search', help='words that must all appear in the id, '
                   'title, keywords or description')
    p.add_argument('--json', action='store_true')
    p.set_defaults(func=cmd_collections)

    p = sub.add_parser('collection', help='describe one collection')
    p.add_argument('url')
    p.add_argument('collection')
    p.add_argument('--json', action='store_true')
    p.set_defaults(func=cmd_collection)

    p = sub.add_parser('search', help='find items')
    p.add_argument('url')
    p.add_argument('--collections', help='comma-separated collection ids')
    p.add_argument('--bbox', nargs=4, type=float,
                   metavar=('W', 'S', 'E', 'N'), help='WGS84 degrees')
    p.add_argument('--intersects', help='GeoJSON file with one geometry '
                   '(WGS84), instead of --bbox')
    p.add_argument('--datetime', help='e.g. 2021, 2020-01-01/2020-12-31, '
                   '2019/..')
    p.add_argument('--ids', help='comma-separated item ids')
    p.add_argument('--filter', help='CQL2 filter: text, or JSON '
                   '(e.g. "eo:cloud_cover < 10")')
    p.add_argument('--query', help='STAC "query" extension JSON, e.g. '
                   '\'{"eo:cloud_cover": {"lt": 10}}\'')
    p.add_argument('--sortby', help='e.g. -datetime or +eo:cloud_cover')
    p.add_argument('--max-items', type=int, default=200)
    p.add_argument('--page-size', type=int, default=100)
    p.add_argument('--max-requests', type=int, default=500,
                   help='static catalogs: most documents to fetch')
    p.add_argument('--out', help='write the items to this GeoJSON file')
    p.set_defaults(func=cmd_search)

    p = sub.add_parser('hrefs', help='list asset files from a search')
    p.add_argument('items', help='GeoJSON written by search --out')
    p.add_argument('--asset', required=True, help='asset key, e.g. map, '
                   'data, B04')
    p.add_argument('--sign', choices=['auto', 'pc', 'none'], default='auto',
                   help='auto: sign Planetary Computer assets')
    p.add_argument('--gdal', action='store_true',
                   help='write GDAL paths (/vsicurl/, /vsis3/, ...)')
    p.add_argument('--out', help='write the list to a file (e.g. for '
                   'gdalbuildvrt -input_file_list)')
    p.set_defaults(func=cmd_hrefs)

    p = sub.add_parser('token', help='Planetary Computer SAS token')
    p.add_argument('collection')
    p.set_defaults(func=cmd_token)
    return parser


def main(argv=None):
    options = build_parser().parse_args(argv)
    try:
        return options.func(options)
    except StacError as error:
        print(f'ERROR: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
