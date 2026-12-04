# Finding data in STAC catalogs

STAC (SpatioTemporal Asset Catalog) is the common format for catalogs of
geospatial data. A **catalog** holds **collections** (one dataset each, e.g.
ESA WorldCover). A collection holds **items** (one tile or time step each),
and an item holds **assets** (the actual files, e.g. a Cloud-Optimized
GeoTIFF, plus previews and metadata).

There are two kinds of catalog:

- A **STAC API** (a landing page with a `search` link) can search items by
  bounding box, date, and filter. Use it whenever there is one.
- A **static catalog** is a tree of JSON files (`catalog.json`,
  `collection.json`, item files) linked together. It can only be walked one
  file at a time, so it's slow for big catalogs.

`scripts/stac_find.py` works with both. It uses only the Python standard
library:

```bash
python3 scripts/stac_find.py collections <URL> [--search "land cover"]
python3 scripts/stac_find.py collection  <URL> <collection id>
python3 scripts/stac_find.py search      <URL> --collections <id>[,<id>] \
    --bbox <W> <S> <E> <N> [--datetime 2021] [--filter "eo:cloud_cover < 10"] \
    [--sortby +eo:cloud_cover] [--max-items 200] --out items.geojson
python3 scripts/stac_find.py hrefs items.geojson --asset <key> --gdal --out files.txt
python3 scripts/stac_find.py token <collection id>     # Planetary Computer Zarr/NetCDF
```

- `--datetime` takes shorthand: `2021` (the whole year), `2024-02`,
  `2020/2021`, `2019/..`. **Annual products** often give each item a range
  such as `2022-01-01/2023-01-01`, which also touches 2023. Ask for a
  mid-year date (`--datetime 2023-06-01`), or choose by item id.
- `--filter` takes CQL2, as text (sent with GET) or JSON (sent with POST),
  for APIs that support filtering (their `conformsTo` lists `filter`). Use
  `--query` for older APIs that only have the `query` extension.
- `collection` prints the licence, dates, extent, and each asset's type,
  data type, nodata, resolution, units, and **class legend**
  (`classification:classes`). The legend tells you the LULC codes that the
  biophysical table needs.
- Exit code 2 means nothing was found.

## Microsoft Planetary Computer (start here)

- STAC API: `https://planetarycomputer.microsoft.com/api/stac/v1`. It has
  about 140 collections. It supports item search, CQL2 filters, `query`,
  `sortby`, and `fields`. Checked on 2026-12-04.
- **Files need a token.** Assets live in Azure Blob Storage
  (`https://<account>.blob.core.windows.net/...`). Reading them without a
  token fails with HTTP 409. `hrefs` (with the default `--sign auto`) gets a
  free SAS token for each collection from
  `https://planetarycomputer.microsoft.com/api/sas/v1/token/<collection id>`
  and appends it to each URL. No account is needed, except for collections
  marked `msft:requires_account` (e.g. `sentinel-1-rtc`).
- **Tokens expire** after about an hour. `hrefs` prints the expiry time.
  Sign again for later reads. **Never** write signed URLs into a datastack,
  a run script, or any other record. Record the collection, item ids, and
  asset key instead: those can be signed again at any time.
- Setting `PC_SDK_SUBSCRIPTION_KEY` (a free key from a Planetary Computer
  account) raises the rate limits. It's optional.
- **Data cubes** (TerraClimate, gridMET, Daymet, ...) are a single Zarr
  store for the whole collection (a collection asset, `zarr-https` /
  `zarr-abfs`), not items. GDAL reads them through `/vsiaz/` with the
  token's environment variables:

  ```bash
  eval "$(python3 scripts/stac_find.py token terraclimate | grep ^export)"
  gdalinfo 'ZARR:"/vsiaz/cpdata/terraclimate.zarr":/ppt'   # one band per month
  gdal_translate -b 763 -a_srs EPSG:4326 -projwin <W> <N> <E> <S> \
      'ZARR:"/vsiaz/cpdata/terraclimate.zarr":/ppt' ppt_2021_07.tif
  ```

  Each band's `DIM_time_VALUE` (with `DIM_time_UNIT`) gives its date. For
  TerraClimate, band *n* is month *n* counting from January 1958, so July
  2021 is band (2021 − 1958) × 12 + 7 = 763. Its CRS is unlabelled WGS84,
  so set `-a_srs EPSG:4326`. Building monthly averages over many years
  needs a short Python script (GDAL and numpy, e.g. in the InVEST conda
  env), or xarray.
- Every collection also has a `geoparquet-items` asset, holding all its items
  in one GeoParquet file. It's useful for bulk work with geopandas, but the
  API is enough for an AOI.

### Planetary Computer collections for InVEST inputs

Checked on 2026-12-04 with `collections` and `collection`. Re-check
before recommending one: collections are added and retired.

| InVEST input | Collection id (asset key) | Coverage / resolution / years | Notes |
|---|---|---|---|
| LULC | `esa-worldcover` (`map`) | Global, 10 m, 2020, 2021 | CC-BY-4.0. 11 classes, codes 10–100, nodata 0. Data Hub has matching biophysical tables. |
| LULC | `io-lulc-annual-v02` (`data`) | Global, 10 m, annual 2017–2023 | CC-BY-4.0. 9 classes (1 water, 2 trees, 4 flooded vegetation, 5 crops, 7 built, 8 bare, 9 snow/ice, 10 clouds, 11 rangeland), nodata 0. Tiles are UTM zones. Good for change over time. |
| LULC | `esa-cci-lc` (`lccs_class`) | Global, 300 m, annual 1992–2020 | 37 LCCS classes (0 is no data). Long time series. |
| LULC (regional) | `usda-cdl`, `usgs-lcmap-conus-v13` (`lcpri`), `noaa-c-cap`, `nrcan-landcover`, `chesapeake-lc-13`, `gap` | US / Canada / regional | National products, often better classes. Check each licence. |
| DEM | `cop-dem-glo-30`, `cop-dem-glo-90` (`data`) | Global, 30 m / 90 m | A surface model (includes canopy and buildings). **No nodata value set** (the sea is 0). Set one when it matters. |
| DEM | `nasadem` (`elevation`), `alos-dem` (`data`) | 60° N–56° S / global, 30 m | Alternatives. |
| DEM (US) | `3dep-seamless` (`data`), `3dep-lidar-dtm` | US, 10–30 m / lidar | Bare-earth. Best for small US watersheds. |
| Precipitation, ET0 (monthly) | `terraclimate` (Zarr: `ppt`, `pet` in mm) | Global, ~4 km, monthly 1958–2021 | CC0. `pet` is reference ET (Penman–Monteith). Seasonal Water Yield; sum the months for Annual Water Yield. |
| Precipitation, ET0 (daily, US) | `gridmet` (Zarr: `precipitation_amount`, `potential_evapotranspiration` in mm) | CONUS, ~4 km, 1979–2020 | CC0. Daily, so aggregate. |
| Precipitation (US) | `noaa-nclimgrid-monthly` (`prcp`), `daymet-monthly-na` (Zarr `prcp`) | CONUS / North America | COG / Zarr. |
| Future climate | `nasa-nex-gddp-cmip6` (NetCDF), `cil-gdpcir-*` | Global, ~25 km, to 2100 | For climate scenarios. Daily, so aggregate. |
| Soils (US) | `gnatsgo-rasters` (`aws0_100` available water storage, `soc0_100` organic carbon, `tk0_100a`, `mukey`, ...) | US, 10–30 m | CC0. Hydrologic soil groups and K factors are in the SSURGO-style tables of `gnatsgo-tables` (`component.hydgrp`; `chorizon.kwfact`, joined through `cokey` and `mukey`). |
| Carbon / biomass | `hgb` (`aboveground`, `belowground`) | Global, 300 m, 2010 | Biomass carbon density. Useful to check carbon pool values. |
| Carbon / biomass | `chloris-biomass` (`biomass`) | Global, ~4.6 km, 2003–2019 | **CC-BY-NC-SA** (non-commercial). Tonnes, nodata 2147483647. |
| Surface water | `jrc-gsw` (`occurrence`, `extent`, ...) | Global, 30 m, 1984–2020 | Water masks, reservoir checks. |
| Actual / potential ET (MODIS) | `modis-16A3GF-061` (`ET_500m`, `PET_500m`) | Global, 500 m, yearly | Not the same as FAO reference ET0. Check which the model wants. |
| Vegetation index | `modis-13Q1-061` (`250m_16_days_NDVI`), `sentinel-2-l2a`, `landsat-c2-l2` | Global | Urban Mental Health NDVI, calibration. |
| Buildings | `ms-buildings` (GeoParquet) | Global | ODbL. Vectors for urban models. |
| Population, census (US) | `us-census` (GeoParquet) | US | |
| Biodiversity | `io-biodiversity`, `mobi` (US), `gbif` | Global / US | Context for Habitat Quality. |

## Other STAC catalogs

The same commands work on any STAC API or static catalog. These
answered on 2026-12-04:

| Catalog | URL | Notes |
|---|---|---|
| Element 84 Earth Search | `https://earth-search.aws.element84.com/v1` | Sentinel-2, Landsat, Copernicus DEM, NAIP on AWS. Assets are `s3://` URLs, and `hrefs --gdal` turns them into `/vsis3/` paths. For public buckets, set `AWS_NO_SIGN_REQUEST=YES`. |
| USGS LandsatLook | `https://landsatlook.usgs.gov/stac-server` | Landsat Collection 2. Some files are on requester-pays S3. |
| NASA CMR-STAC | `https://cmr.earthdata.nasa.gov/stac` | NASA's archives (e.g. HLS, SMAP). Reading the files needs a free Earthdata login. |
| Copernicus Data Space | `https://stac.dataspace.copernicus.eu/v1` | Sentinel missions. Downloads need a free account. |
| Digital Earth Africa | `https://explorer.digitalearth.africa/stac` | Analysis-ready data for Africa. |
| STAC Index | `https://stacindex.org` | A directory of public catalogs: search it for regional or national ones. |

**Requester pays.** `hrefs` warns when files are "requester pays": reading
them needs AWS credentials, and the reader is billed. Ask the user before
using them. Logins (Earthdata, Copernicus) are the user's to make. Never
ask for or handle their password.

## From items to model-ready rasters

Reading a COG over the network reads only the part needed. But it is still
a download, so **ask first**, saying what will be read and roughly how
much. Then:

```bash
export GDAL_DISABLE_READDIR_ON_OPEN=EMPTY_DIR       # no sidecar-file probes
python3 scripts/stac_find.py hrefs items.geojson --asset map --gdal --out files.txt
gdalbuildvrt -input_file_list files.txt mosaic.vrt  # all tiles as one raster
gdalwarp -ovr NONE -te <xmin> <ymin> <xmax> <ymax> -t_srs EPSG:<projected> \
    -tr <size> <size> -r mode -dstnodata <nodata> \
    -co COMPRESS=DEFLATE -co TILED=YES mosaic.vrt lulc_<product>_<year>.tif
```

- **`-ovr NONE`** makes GDAL resample from full-resolution pixels. Without
  it, gdalwarp silently reads a coarser overview when the target pixel is
  larger. In testing, that changed 3% of the pixels of a 10 m → 30 m
  WorldCover clip.
- **Resampling:** `mode` (or `near`) for class rasters (LULC, soil
  groups), and `bilinear` or `average` for continuous ones (DEM, climate).
  Never average class codes.
- **Extent:** use the data extent from Step 3 (in the target CRS, with
  `-te`, or `-te_srs EPSG:4326` for lon/lat), not just the AOI.
- **Mosaics:** check that all tiles are the same year and version. Sentinel-2
  and some other collections list a scene more than once (reprocessed
  versions). Keep the newest processing.
- **Nodata:** set it (`-dstnodata`) when the source has none, and check that
  it isn't a real value.
- Signed URLs in `files.txt` and `mosaic.vrt` expire. Make the local file
  promptly, and delete those two files afterwards, or keep them only as
  scratch.

Record where each file came from, next to the data (e.g. in a
`<file>.source.txt` or the data checklist): the catalog URL, collection id,
item ids, asset key, the date retrieved, the licence, and the gdalwarp
command. That's enough to make the file again without the signed URLs.
