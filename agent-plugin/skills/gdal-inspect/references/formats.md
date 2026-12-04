# Format quirks and virtual filesystems

Contents: [Identifying a format](#identifying-what-you-have) · [Shapefile](#shapefile) ·
[GeoPackage](#geopackage) · [GeoJSON](#geojson) · [FileGDB](#file-geodatabase) ·
[GeoTIFF & COG](#geotiff-and-cog) · [NetCDF/HDF/GRIB](#netcdf-hdf-and-grib) ·
[VRT](#vrt) · [ASCII grids](#ascii-grids) · [Parquet/FlatGeobuf](#geoparquet-and-flatgeobuf)
· [/vsi filesystems](#the-vsi-virtual-filesystems)

## Identifying what you have

Extension is a hint, not a guarantee. The reliable move is to let GDAL identify it:

```bash
gdalinfo file 2>/dev/null | head -2   # prints "Driver: GTiff/GeoTIFF" if raster
ogrinfo file 2>/dev/null | head -2    # prints "using driver `GPKG'" if vector
gdal dataset identify file            # GDAL 3.11+, handles both
```

Some formats are both: GeoPackage can carry raster tiles and vector layers in one file, and
NetCDF can be read by both APIs. If one utility reports nothing useful, try the other before
concluding the file is broken.

`gdalmanage identify file` also works across versions and is quieter than `gdalinfo`.

## Shapefile

Not one file — a set. `.shp` (geometry), `.shx` (index), and `.dbf` (attributes) are
required; `.prj` (CRS) and `.cpg` (attribute encoding) are optional but matter a lot.

- Point GDAL at the `.shp`. It finds the siblings itself.
- **A missing `.prj` means no CRS.** GDAL reports the layer as having none, and downstream
  tools will either refuse it or assume something wrong. Check for the sidecars whenever a
  shapefile behaves oddly: `ls -la basename.*`
- Field names truncate to 10 characters. Field values in `.dbf` cap at 254 characters.
- No true NULL in numeric fields; missing reads back as `0`.
- Without a `.cpg`, non-ASCII attribute text may be mis-decoded. Force it with
  `--config SHAPE_ENCODING UTF-8` or `-oo ENCODING=UTF-8`.
- 2 GB limit per component file.

Zipped shapefiles are readable in place — see the `/vsizip/` section below. Never unzip
just to look.

## GeoPackage

A SQLite database. One file can hold many vector layers, raster tile pyramids, attribute-only
tables, and field domains. Always list layers before assuming there's only one:

```bash
ogrinfo file.gpkg                        # layer names
gdalinfo file.gpkg                       # raster subdatasets, if any
ogrinfo -so -al file.gpkg | grep '^Layer'
```

Because it's SQLite, the `-dialect SQLITE` queries in `references/vector.md` run natively
and fast. Being a single file with no name-length limits and real NULL support makes GPKG
the right default for any intermediate output you create.

## GeoJSON

Text, and therefore tempting to read directly — resist it for anything but a tiny file. A
few thousand polygons is megabytes of coordinate arrays.

- The spec mandates EPSG:4326 with longitude/latitude order. Files claiming otherwise exist
  and are non-conformant; GDAL will usually honor an embedded `crs` member but consumers
  often won't.
- No schema: fields are per-feature, so different features can carry different properties.
  GDAL infers a union schema by scanning, which is why opening a large GeoJSON is slow.
  `-oo FLATTEN_NESTED_ATTRIBUTES=YES` surfaces nested properties as columns.
- Newline-delimited variants (`.geojsonl`, `.ndjson`) use the `GeoJSONSeq` driver and stream
  far better.

To peek without parsing the whole thing: `ogr2ogr -f CSV /vsistdout/ f.geojson -limit 5`.

## File Geodatabase

The `.gdb` is a **directory**, not a file — pass the directory path. Two drivers may be
available: `OpenFileGDB` (built into GDAL, read/write for recent versions, no external
dependency) and `FileGDB` (needs Esri's SDK). `OpenFileGDB` is the default and is fine for
reading.

Multi-layer by nature, so list before summarizing. Feature datasets appear as a flat layer
list. Attachments and annotation layers may show up and usually aren't what the user wants.

## GeoTIFF and COG

The workhorse. Things worth checking:

```bash
gdalinfo f.tif | grep -i -E 'COMPRESSION|INTERLEAVE|LAYOUT|Block'
gdalinfo -json f.tif | jq '.bands[0].block, (.metadata."IMAGE_STRUCTURE" // {})'
python3 -m osgeo_utils.samples.validate_cloud_optimized_geotiff f.tif
```

- **BigTIFF** lifts the 4 GB limit. Files over 4 GB must be BigTIFF; GDAL handles both
  transparently on read.
- **Striped vs. tiled**: block size `[W, 1]` is striped and slow for windowed access.
- A `.tfw` world file supplies a geotransform when the TIFF has no internal georeferencing;
  a `.tif.aux.xml` may supply CRS, statistics, or nodata. If a TIFF looks unreferenced,
  check for these sidecars before concluding it's broken.
- Compression is reported in the `IMAGE_STRUCTURE` metadata domain. `DEFLATE`, `LZW`,
  `ZSTD` are lossless; `JPEG` and `WEBP` (without `LOSSLESS`) are not, which matters if
  someone is about to do arithmetic on the values.

## NetCDF, HDF, and GRIB

Container formats holding multiple variables as **subdatasets**. Opening the container gives
you a dataset with zero bands — see the subdatasets section of `references/raster.md` for the
full treatment.

```bash
gdalinfo file.nc | grep SUBDATASET
gdalinfo 'NETCDF:"file.nc":tasmax'
gdalinfo 'HDF5:"file.h5"://group/dataset'
```

Extra things that bite:

- **Scale and offset** are routine here; stored integers are not the real values.
- Time is often a third dimension flattened into bands, one band per timestep. Band metadata
  carries the timestamp — `gdalinfo -json f.nc | jq '.bands[0].metadata'`.
- Latitude may be stored north-up or south-up; a positive `pixelHeight` in the geotransform
  signals the flipped case.
- CRS is frequently implicit or described by a grid-mapping variable GDAL may not fully
  translate. Verify rather than assume EPSG:4326.
- GRIB bands each carry their own rich metadata (element, level, forecast time); `-mdd all`
  is often necessary to figure out which band is which.

## VRT

An XML file describing a view onto other datasets — a mosaic, a band subset, a rescale, a
reprojection — computed on the fly with no pixel copying. Seeing a `.vrt` means the real
data lives elsewhere:

```bash
gdalinfo -json f.vrt | jq '.files'   # what it actually reads
cat f.vrt                            # genuinely text; safe and useful to read
```

A VRT breaks if its sources move, since paths may be relative to the VRT's location. "File
not found" errors from a VRT usually mean exactly that.

## ASCII grids

`.asc` (AAIGrid) is plain text: a small header of `ncols`/`nrows`/`xllcorner`/`yllcorner`/
`cellsize`/`NODATA_value`, then whitespace-separated values. `head -6 file.asc` is a
legitimate way to read the header. Reading the body is not — it's uncompressed and huge.

No embedded CRS; an accompanying `.prj` supplies it if present, otherwise the layer has none.

## GeoParquet and FlatGeobuf

Modern columnar/streaming vector formats, both well supported in recent GDAL.

- `.parquet` needs GDAL built with Arrow/Parquet support. Check with
  `ogrinfo --formats | grep -i parquet`. Column pruning via `-select` is genuinely cheap.
- `.fgb` (FlatGeobuf) is single-file, streamable, with an optional spatial index, and reads
  well over HTTP with `/vsicurl/`.

`ogrinfo --formats` and `gdalinfo --formats` list every driver the local build supports —
the definitive answer to "can this GDAL read X?".

## The /vsi virtual filesystems

GDAL can read inside archives and over the network without downloading or extracting. This
is often the single biggest time saver when inspecting someone's data.

| Prefix | Reads |
|---|---|
| `/vsizip/` | Inside a `.zip` |
| `/vsigzip/` | A `.gz` |
| `/vsitar/` | Inside `.tar`, `.tgz`, `.tar.gz` |
| `/vsicurl/` | HTTP/HTTPS, with range requests |
| `/vsis3/` | Amazon S3 (`AWS_*` env vars) |
| `/vsigs/`, `/vsiaz/` | Google Cloud Storage, Azure Blob |
| `/vsimem/` | In-memory, for temporary intermediates |
| `/vsistdout/` | Standard output |

```bash
# What's in the zip?
ogrinfo /vsizip/data.zip

# Read a shapefile inside it, nested path and all
ogrinfo -so -al /vsizip/data.zip/subdir/layer.shp

# Zipped shapefiles also work via the shorthand
ogrinfo -so -al /vsizip/data.zip

# Inspect a remote COG — reads only the header, a few KB
gdalinfo /vsicurl/https://example.com/data/dem.tif

# Zip on a server: chain the handlers, outermost first
ogrinfo /vsizip//vsicurl/https://example.com/data.zip/layer.shp

# Public S3 bucket
gdalinfo /vsis3/bucket/key.tif        # with AWS_NO_SIGN_REQUEST=YES if public
```

Chaining reads outside-in: `/vsizip//vsicurl/URL` is "the zip that lives at that URL". Note
the doubled slash between handlers.

Remote reads are only fast if the file is laid out for them — a COG or FlatGeobuf supports
range requests, a striped TIFF or a Shapefile does not and will pull most of the file.
Setting `CPL_VSIL_CURL_ALLOWED_EXTENSIONS` or `GDAL_DISABLE_READDIR_ON_OPEN=EMPTY_DIR`
cuts down on wasted directory-listing requests when reading from object storage.
