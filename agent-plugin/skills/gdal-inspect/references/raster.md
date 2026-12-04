# Reading rasters

Contents: [Anatomy](#anatomy-of-a-raster) · [gdalinfo](#gdalinfo-in-practice) ·
[Geotransform](#the-geotransform-and-resolution) · [Data types & nodata](#data-types-and-nodata)
· [Statistics](#statistics-and-histograms) · [Categorical rasters](#categorical-rasters-color-tables-and-rats)
· [Overviews & tiling](#overviews-blocks-and-tiling) · [Subdatasets](#subdatasets) ·
[Sampling pixels](#sampling-pixel-values) · [gdal_translate](#gdal_translate-for-reading)

## Anatomy of a raster

A GDAL raster dataset is a grid of pixels plus the metadata needed to place that grid on
the Earth. Five things determine whether it will behave correctly downstream:

- **Size** — width × height in pixels.
- **Geotransform** — six coefficients mapping pixel/line to georeferenced coordinates.
- **CRS** — the spatial reference the geotransform's coordinates live in.
- **Bands** — one or more, each with a data type, an optional nodata value, and an optional
  color interpretation.
- **Nodata** — the sentinel marking "no measurement here".

Everything else is detail. When you summarize a raster for a user, these are what to lead with.

## gdalinfo in practice

```bash
gdalinfo file.tif                      # human-readable, everything
gdalinfo -json file.tif                # machine-readable; pipe to jq
gdalinfo -nomd -norat -noct file.tif   # suppress metadata, RAT, color table
gdalinfo -mm file.tif                  # force actual min/max per band
gdalinfo -stats file.tif               # full statistics (scans the raster)
gdalinfo -approx_stats file.tif        # statistics from overviews/subset — much faster
gdalinfo -hist file.tif                # histogram per band
gdalinfo -checksum file.tif            # per-band checksum, useful for comparing two files
gdalinfo -listmdd file.tif             # what metadata domains exist
gdalinfo -mdd all file.tif             # dump all metadata domains
gdalinfo -sd 2 file.nc                 # open subdataset #2 directly
gdalinfo -proj4 file.tif               # PROJ.4 string for the CRS
gdalinfo -wkt_format WKT2 file.tif     # choose the WKT flavor printed
```

Version gates worth knowing: `-json` is GDAL 2.x+ and gained STAC keys in 3.6;
`-nomask` and `-nonodata` arrived in 3.10. If a flag errors out, check the version from
`gdalinfo --version` before assuming the file is at fault.

The `-json` top-level keys are `description`, `driverShortName`, `driverLongName`, `files`,
`size`, `coordinateSystem`, `geoTransform`, `metadata`, `cornerCoordinates`, `wgs84Extent`,
`bands`, and `stac`.

Two `jq` filters that cover most needs:

```bash
# Compact essentials
gdalinfo -json f.tif | jq '{size, geoTransform,
  crs: .coordinateSystem.wkt | capture("\"(?<n>[^\"]+)\"").n,
  bands: [.bands[] | {band, type, noDataValue, colorInterp}]}'

# Corner coordinates and the WGS84 footprint
gdalinfo -json f.tif | jq '{cornerCoordinates, wgs84Extent}'
```

`gdalsrsinfo -e file.tif` is the shortest route to an authority code when all you need is
"what EPSG is this?".

## The geotransform and resolution

The six coefficients are `[originX, pixelWidth, rowRotation, originY, columnRotation,
pixelHeight]`. In the overwhelmingly common north-up case, rotations are `0` and
`pixelHeight` is **negative**, because row indices increase southward while Y coordinates
increase northward. A positive `pixelHeight` means the raster is flipped — real, but rare
enough to be worth mentioning to the user when you see it.

Resolution is `abs(gt[1])` × `abs(gt[5])`, expressed in the CRS's units. Always check what
those units are before reporting a number:

- Projected CRS (UTM, Albers, State Plane) → metres, sometimes US survey feet.
- Geographic CRS (EPSG:4326 and friends) → **degrees**. A pixel size of `0.000277778` is
  1 arc-second, roughly 30 m at the equator and progressively narrower toward the poles.

Reporting "0.00027 m pixels" for a geographic raster is a real and costly mistake. The
inspect script prints units for this reason.

Non-square pixels (`abs(gt[1]) != abs(gt[5])`) are legal but frequently unintentional in
geographic CRSs. Flag them.

## Data types and nodata

Band types are `Byte`, `Int8`, `UInt16`, `Int16`, `UInt32`, `Int32`, `Int64`, `UInt64`,
`Float32`, `Float64`, and complex variants. The type constrains what nodata can be, and
mismatches here cause quiet data corruption:

- `Byte` holds 0–255 only. A nodata of `-9999` cannot be represented, so a Byte band
  claiming `-9999` is misconfigured.
- Float bands may use `nan` as nodata, which never compares equal to itself — code testing
  `value == nodata` silently fails. Note it when you see it.
- **No nodata at all** is the most consequential case. Zero then means a real measurement.
  On a land cover or elevation raster that is almost always wrong, and it will propagate
  through any model that consumes it. Say so plainly.

```bash
gdalinfo -json f.tif | jq '[.bands[] | {band, type, noDataValue}]'
```

`Scale` and `Offset` on a band mean stored values are not the real values: the true value
is `raw * scale + offset`. Common in NetCDF and satellite products packed into integers.
`gdallocationinfo` reports both raw and, where applicable, the interpretation — check for
scale/offset before telling a user what a pixel "is".

## Statistics and histograms

```bash
gdalinfo --config GDAL_PAM_ENABLED NO -stats f.tif        # exact, full scan
gdalinfo --config GDAL_PAM_ENABLED NO -approx_stats f.tif # fast, from overviews
gdalinfo --config GDAL_PAM_ENABLED NO -hist f.tif         # 256-bucket histogram
```

`-stats` reads every pixel. On a multi-gigabyte mosaic that is minutes of work, so reach
for `-approx_stats` when the user wants a sanity check rather than a precise number, and
say which one you used.

The `GDAL_PAM_ENABLED NO` config is not optional hygiene — without it GDAL writes a
`file.tif.aux.xml` sidecar to cache the statistics. That surprises users who asked you to
*read* their data, and it dirties git working trees.

Statistics respect nodata, so a mean computed over a raster with nodata misconfigured as 0
will be badly skewed. If mean and min look implausible together, suspect nodata first.

## Categorical rasters, color tables, and RATs

Land cover, soil class, and watershed ID rasters are categorical: the pixel value is a code,
not a measurement. Mean and standard deviation are meaningless for them, so don't report
those.

A color table (`-noct` suppresses it) maps values to RGB. A raster attribute table (`-norat`
suppresses it) maps values to rows of descriptive fields — often the human-readable class
names, which is exactly what someone wants when they ask "what do these codes mean?".

```bash
gdalinfo f.tif | sed -n '/Category Names/,/^Band/p'   # class names, if present
gdalinfo -json f.tif | jq '.rat'                      # raster attribute table
```

To count how many pixels fall in each class, the histogram on an integer band is the cheap
route; `gdalinfo -hist` gives bucket counts you can align to the value range.

## Overviews, blocks, and tiling

Overviews are downsampled copies stored inside the file (or in a `.ovr` sidecar). Their
presence makes `-approx_stats`, quicklooks, and any GIS display dramatically faster.

```bash
gdalinfo -json f.tif | jq '[.bands[] | {band, overviews: (.overviews // [] | length)}]'
gdalinfo -json f.tif | jq '.bands[0].block'    # internal block/tile size
gdalinfo f.tif | grep -i -E 'COMPRESSION|INTERLEAVE|LAYOUT'
```

Block size `[width, 1]` means the file is **striped** — stored row by row. Striped files are
slow for windowed reads and unusable for efficient HTTP range requests. `[256, 256]` or
`[512, 512]` means it's tiled.

A Cloud Optimized GeoTIFF is a tiled GeoTIFF with overviews and a specific layout. Validate
one with `python3 -m osgeo_utils.samples.validate_cloud_optimized_geotiff f.tif`, which ships
with GDAL's Python utilities.

Building overviews with `gdaladdo` **modifies the source file**. That is a write, not a read
— ask before doing it.

## Subdatasets

NetCDF, HDF4/HDF5, GRIB, and some others are containers holding multiple variables. Opening
the container itself yields a dataset with no bands and a `SUBDATASETS` metadata domain:

```bash
gdalinfo file.nc                                    # lists SUBDATASET_n_NAME entries
gdalinfo -json file.nc | jq '.metadata.SUBDATASETS'
gdalinfo 'NETCDF:"file.nc":precipitation'           # open one variable
gdalinfo -sd 3 file.nc                              # or by index, 1-based
```

The quoting matters: the variable syntax is `NETCDF:"path":varname`, and the inner quotes
must survive the shell, so wrap the whole argument in single quotes. HDF5 uses
`HDF5:"path":/group/var`.

If a user reports "gdalinfo says my NetCDF has no bands", this is the explanation.

## Sampling pixel values

```bash
gdallocationinfo -valonly -wgs84 f.tif -122.17 37.43    # by lon/lat
gdallocationinfo -valonly -geoloc f.tif 552000 4145000  # in the raster's own CRS
gdallocationinfo -valonly f.tif 100 250                 # by pixel/line
gdallocationinfo -valonly -l_srs EPSG:3310 f.tif <x> <y># in any CRS
gdallocationinfo -b 2 -b 3 f.tif 100 250                # selected bands only
gdallocationinfo -r bilinear -valonly f.tif 100 250     # interpolate (GDAL 3.10+)
```

Coordinate order for `-wgs84` is **longitude then latitude**, which is the reverse of how
people usually say it. Getting this backwards typically lands you in the ocean or outside
the extent, so sanity-check the result against the raster's `wgs84Extent`.

Batch sampling reads coordinate pairs from stdin, one per line — far better than a loop of
subprocess calls, which reopens the file every time:

```bash
printf '%s\n' "-122.17 37.43" "-122.20 37.40" \
  | gdallocationinfo -valonly -wgs84 -E -field_sep , f.tif
```

`-E` (GDAL 3.9+) echoes the input coordinates alongside each value so rows stay
identifiable. Without it you get a bare column of numbers.

A point outside the raster produces an empty line rather than an error. Empty output means
"off the edge", not "zero".

## gdal_translate for reading

`gdal_translate` is the general-purpose raster reader/converter. For inspection work:

```bash
# Geographic window (coordinates in the source CRS; upper-left then lower-right)
gdal_translate -projwin <ulx> <uly> <lrx> <lry> in.tif /tmp/sub.tif

# Window given in lon/lat regardless of the source CRS
gdal_translate -projwin_srs EPSG:4326 -projwin <ulx> <uly> <lrx> <lry> in.tif /tmp/sub.tif

# Pixel window: xoff yoff xsize ysize
gdal_translate -srcwin 0 0 512 512 in.tif /tmp/sub.tif

# Single band out of a stack
gdal_translate -b 3 in.tif /tmp/band3.tif

# Downsample to a manageable size
gdal_translate -outsize 10% 10% -r average in.tif /tmp/small.tif

# Quicklook PNG — PNG requires Byte, so rescale; bare -scale uses the band's min/max
gdal_translate -of PNG -outsize 800 0 -ot Byte -scale in.tif /tmp/look.png

# Dump a small raster as text to actually see the numbers
gdal_translate -of AAIGrid -srcwin 0 0 10 10 in.tif /dev/stdout

# A VRT is a tiny XML view of the source — zero-copy, good for staging reads
gdal_translate -of VRT in.tif /tmp/view.vrt
```

`-outsize 800 0` preserves aspect ratio by computing the second dimension. `-r average` is
the right resampler for downsampling continuous data; use `-r nearest` (the default) for
categorical data, because averaging class codes invents classes that don't exist.
