# The NatCap Data Hub and its Abstraction Layer (DHAL)

The NatCap Data Hub (https://data.naturalcapitalalliance.stanford.edu) is a
CKAN catalog of datasets curated for InVEST: global rasters (LULC, DEMs,
erosivity, erodibility, soils, population, ...) and biophysical tables made
to match particular LULC products. The **Data Hub Abstraction Layer (DHAL)**
is a small FastAPI service that turns InVEST-style queries into CKAN/Solr
searches and returns results in a form suited to InVEST inputs. The InVEST
Workbench's "search the Data Hub" button on an input calls it.

Sources (read these if behaviour seems to have changed):

- DHAL: https://github.com/natcap/data-hub-abstraction-layer
  (`src/dhal_api/main.py`, `models.py`, `utils.py`)
- Input keywords: `src/natcap/invest/keywords.py` and the `keywords=` on
  inputs in each model's `MODEL_SPEC`, on the natcap/invest branch
  `feature/datahub-integration` (not in a release as of 3.21.0).
- Workbench client: `workbench/src/renderer/components/DataHubSearchModal/`
  and `SetupTab/ArgInput/index.jsx` (`collectKeywords`) on the same branch.

## Endpoint

```
GET https://data.naturalcapitalalliance.stanford.edu/dhal/search_dataset/
```

No authentication. Repeat a parameter to pass a list
(`?tags=A&tags=B&extent=74&extent=10&...`).

| Parameter | Required | Meaning |
|---|---|---|
| `tags` | yes | Keywords for the input. Results must have **at least one** (OR). |
| `index_tags` | no | Keywords of a table's index column (usually `LAND USE/LAND COVER`). When given, results must match one `index_tags` term **AND** one of the other `tags`. |
| `datatype` | yes | `raster` (`.tif`), `vector` (`.shp`, `.gpkg`, `.geojson`), or `table` (`.csv`). |
| `extent` | no | Four numbers, `minx, miny, maxx, maxy` in WGS84 (EPSG:4326). Spatial filter: datasets whose extent intersects it. No infinities. |
| `sibling` | no | A Data Hub collection name (e.g. `ESA CCI LULC`). Restricts results to datasets in that collection. |

Results are sorted by relevance. A dataset is left out if it has no file of
the requested type, or more than one (ambiguous).

Each result in `datasets` has: `name`, `description`, `dataset_url` (direct
file link), `source_catalog_url` (the Data Hub page), `extent` (WGS84),
`pixel_size` and `crs_units` (rasters, when recorded), `crs_wkt`, `tags`,
`places`, `collection`, `license` (`id`, `title`, `url`), `author`,
`created`, `last_updated`. Errors come back as
`{"error_code": ..., "error_message": ...}`.

## How the Workbench builds a query for an input

1. `tags` = the input's own keywords plus the keywords of its children
   (`fields` of a vector, `columns` of a table, `contents` of a directory),
   each keyword's `value` **and** its `aliases`.
2. For a CSV with an `index_col`, the keywords on that index column go to
   `index_tags` instead of `tags`.
3. `datatype` = the input type (`csv` becomes `table`).
4. `extent` = the AOI's bounding box in WGS84, **for rasters only**. Tables
   are searched without an extent. The Workbench does not offer search for
   vectors yet, though DHAL supports `datatype=vector`.
5. `sibling`: after the user picks a LULC raster, the biophysical-table search
   is limited to that raster's `collection`, and vice versa (currently wired
   for `lulc_path` and `biophysical_table_path`, i.e. AWY, NDR, SDR, UFRM).
   This keeps the table's LULC codes consistent with the raster.

`scripts/search_data_hub.py` reproduces this. It reads keywords from
`invest getspec --json <model>` when the installed InVEST has them, and
otherwise from `references/data-hub-keywords.json` (extracted from the
branch above; regenerate it if the keywords change).

## Practical notes (checked 2026-11-30)

- Most Data Hub rasters are **global** layers, so any AOI matches them. The
  extent filter mostly removes regional datasets from other places.
- Data Hub rasters checked were Cloud-Optimized GeoTIFFs (`gdalinfo` shows
  `LAYOUT=COG`). These can be clipped to the data extent without downloading
  the global file, e.g.
  `gdal_translate -projwin <W> <N> <E> <S> /vsicurl/<dataset_url> clip.tif`.
  Check the layout first; a non-COG file needs a full download. Even a
  clipped read fetches data, so treat it as a download and ask first.
- **No results does not mean no data.** Some model keywords do not yet match
  Hub tags. For example, `PRECIPITATION RATE` and `REFERENCE
  EVAPOTRANSPIRATION` returned nothing, while `EVAPOTRANSPIRATION` found the
  CGIAR annual ET layer, and `POPULATION` found LandScan and GPW. A broader
  term (the keyword's parent in its GCMD `full_path`, or a plain word) can
  find candidates, but those results are less certain: check that each one
  is the right quantity and unit for the input (an ET0 raster rather than
  actual ET; a population **count** rather than density or a deprivation
  index).
- Biophysical tables on the Hub are global default values for a specific LULC
  product (ESA WorldCover, ESA CCI, ...). They are a starting point; tell the
  user that local calibration values are better where available.
- Check the licence of every result. Some (e.g. LandScan) have terms beyond
  CC BY.
