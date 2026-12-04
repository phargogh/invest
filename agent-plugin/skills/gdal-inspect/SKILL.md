---
name: gdal-inspect
description: Read and inspect geospatial data files with the GDAL/OGR command-line utilities — rasters (GeoTIFF, COG, NetCDF, HDF, IMG, VRT, ASC, GRIB) and vectors (Shapefile, GeoPackage, GeoJSON, FileGDB, KML, FlatGeobuf, Parquet). Use this whenever a task involves looking inside a spatial file: checking CRS/projection, extent, resolution, band count, data type, nodata value, statistics, overviews, attribute schema, field values, feature counts, or pixel values at specific coordinates; diagnosing why two layers don't align or why a model rejected an input; or making read-oriented conversions like clipping a window, converting formats, or rendering a quicklook PNG. Trigger this even when the user never says "GDAL" — any mention of .tif, .tiff, .shp, .gpkg, .geojson, .nc, .hdf, .img, .vrt, .asc, raster, shapefile, land cover map, DEM, watershed, projection, or "what's in this file" should pull it in. Spatial files are generally binary and can be very large: never cat, head, or Read them directly.
---

# Reading spatial files with GDAL

## Why this skill exists

A spatial file is a binary container carrying a lot of state that is invisible unless you
ask for it: a coordinate reference system, a geotransform, nodata sentinels, band
interpretations, sidecar files, embedded subdatasets, sometimes a whole SQLite database.
GDAL already knows how to parse 200+ such formats, so reaching for its utilities beats
both of the tempting alternatives.

There are two failure modes this skill is designed to prevent.

**Reading the file as text.** `cat`, `head`, `Read`, and `grep` on a `.tif` or `.shp`
return binary noise, waste a large amount of context, and tell you nothing. The only
spatial formats that are genuinely text are `.geojson`, `.kml`/`.gpx`, `.asc`, `.vrt`, and
`.prj` — and even those are usually better summarized by GDAL than read end to end,
because a GeoJSON of 40,000 features is still 40,000 features.

**Dumping everything into context.** This is the subtler and more common mistake.
`ogrinfo dataset.gpkg -al` prints *every attribute of every feature of every layer*.
`gdalinfo -stats` on a large mosaic forces a full raster scan that can take minutes. Get in
the habit of asking for a summary first and drilling down only where the question actually
requires it.

## Step 0 — confirm GDAL is available

Run this once per session before anything else. Script paths in this skill
are relative to the skill's own directory.

```bash
python3 scripts/gdal_check.py
```

It reports which utilities are on `PATH`, the GDAL version (several flags used below are
version-gated), and whether Python bindings exist as a fallback.

Three outcomes are possible, and they call for different responses.

**GDAL is on PATH.** Note the version and carry on.

**GDAL is installed but not on PATH.** The check script looks in Homebrew, conda/mamba,
and pixi locations and reports what it finds. This is common on machines with per-project
environments. Don't install anything — just point the tools at it:

```bash
export GDAL_BIN=/path/to/env/bin          # inspect_spatial.py honors this
export PATH="$GDAL_BIN:$PATH"             # and so do the raw utilities
```

On Windows, a conda environment keeps the GDAL executables in
`<env>\Library\bin`, not `<env>\bin`.

Prefer a conda/mamba or Homebrew GDAL when there's a choice. A **QGIS
install** also bundles the GDAL utilities (on macOS in
`/Applications/QGIS*.app/Contents/MacOS/`, on Windows in
`<QGIS>\bin\`). But called from outside QGIS, they can't find PROJ's
database (`Cannot find proj.db`), and then CRS lookups fail. If you use them,
point `PROJ_DATA` at the folder holding `proj.db` inside the QGIS install
(on macOS, `<app>/Contents/Resources/qgis/proj`; elsewhere, find it with a
file search for `proj.db`):

```bash
export PROJ_DATA="/Applications/QGIS-LTR.app/Contents/Resources/qgis/proj"
```

An InVEST conda environment (from the `invest-setup` skill) also has GDAL,
and its Python bindings too.

**GDAL is genuinely absent.** The script prints platform-appropriate install commands.
Show them to the user and let them choose — installing GDAL pulls in PROJ, GEOS, and a
large dependency tree, and on a machine with several environments it matters a great deal
*which* one receives it. Don't run the install unprompted.

## Step 1 — take the standard first look

For nearly any "what is this file?" question, start here:

```bash
python3 scripts/inspect_spatial.py <path> [<path> ...]
```

It auto-detects raster vs. vector, prints a compact summary of the things that
usually matter (driver, CRS with EPSG code, extent, resolution or feature count, data
types, nodata, field schema), and stays quiet about the things that usually don't. It
accepts several paths at once and, when given more than one, adds a comparison section
flagging CRS and extent mismatches — which is the answer to most "why don't these line up?"
questions.

Useful flags: `--stats` (band statistics, slower), `--features N` (dump N sample features),
`--json` (raw machine-readable output for further processing).

Go to the raw utilities when you need something the script doesn't cover. The script is a
convenience, not a wall — `gdalinfo` and `ogrinfo` are the ground truth.

## Step 2 — choose the right utility

| You want to know | Use |
| --- | --- |
| Everything about a raster | `gdalinfo -json file.tif` |
| Raster summary, no metadata noise | `gdalinfo -nomd -norat -noct file.tif` |
| Band min/max/mean/stddev | `gdalinfo -stats` (exact) or `-approx_stats` (fast) |
| Pixel value at a coordinate | `gdallocationinfo -valonly -wgs84 file.tif <lon> <lat>` |
| What layers are in this vector dataset | `ogrinfo file.gpkg` (bare — lists layer names only) |
| Layer schema, CRS, extent, feature count | `ogrinfo -so -al file.gpkg` |
| Actual feature contents | `ogr2ogr -f GeoJSON /vsistdout/ file.shp -limit 5` |
| Distinct values of an attribute | `ogrinfo -sql "SELECT DISTINCT lucode FROM layer" file.shp` |
| Just the CRS | `gdalsrsinfo -e file.tif` (reports EPSG codes) |
| Clip / subset / convert a raster | `gdal_translate` |
| Filter / convert a vector | `ogr2ogr` |

If the check script reported GDAL 3.11 or newer, `gdal raster info` and `gdal vector info`
are equivalent modern spellings of `gdalinfo -json` and `ogrinfo -json`. Prefer the classic
names anyway unless the user asks otherwise — they work on every GDAL 3.x, and shared
commands are more likely to run on someone else's machine.

## Step 3 — keep the output small

These habits are what separate a useful inspection from a context dump.

**Summarize before you enumerate.** `-so` on `ogrinfo` and `-nomd` on `gdalinfo` are the
defaults you want. Add detail deliberately.

**Filter JSON instead of printing it.** `gdalinfo -json` on a multi-band raster is long.
Pipe it through `jq`:

```bash
gdalinfo -json dem.tif | jq '{size, crs: .coordinateSystem.wkt[0:60], geoTransform,
  bands: [.bands[] | {band, type, noDataValue, colorInterp}]}'
```

**Cap feature output.** `-limit` on `ogrinfo` (GDAL 3.9+) and `ogr2ogr` keeps a large layer
from flooding the terminal. On older GDAL, use `-sql "SELECT * FROM layer LIMIT 5"`.

**Let SQL do the aggregating.** Counting or grouping in SQL is far cheaper than dumping
features and counting them yourself:

```bash
ogrinfo -dialect SQLITE -sql \
  "SELECT lucode, COUNT(*) n FROM parcels GROUP BY lucode ORDER BY n DESC" parcels.gpkg
```

**Don't let reading write.** Computing statistics normally persists them into a `.aux.xml`
sidecar next to the source file. When you're only inspecting someone's data — especially
data under version control or on a read-only share — suppress that:

```bash
gdalinfo --config GDAL_PAM_ENABLED NO -stats file.tif
```

Reading should leave no trace. Mention it if you do create a sidecar anyway.

## Going deeper

Load these when the task calls for them; each covers a domain end to end.

- **`references/raster.md`** — bands, data types and nodata, geotransforms and resolution,
  statistics and histograms, overviews, color tables and raster attribute tables,
  subdatasets, sampling pixel values, and the `gdal_translate` reading patterns.
- **`references/vector.md`** — layers, geometry types, field schemas and field domains,
  OGR SQL vs. SQLite dialect, attribute and spatial filters, inspecting features safely,
  and the `ogr2ogr` reading patterns.
- **`references/formats.md`** — per-format quirks worth knowing before you open something:
  Shapefile's sidecar files and 10-character field names, GeoPackage layer discovery,
  NetCDF/HDF subdatasets, COG validation, VRT, and the `/vsi*` virtual filesystems for
  reading inside zips and over HTTP/S3 without downloading.
- **`references/troubleshooting.md`** — decoding the common GDAL/PROJ errors, and a
  checklist for CRS and alignment mismatches between layers.

## Inspecting InVEST inputs and outputs

When the files are InVEST inputs, also check what InVEST cares about. For
each input's exact requirements, use the model spec
(`invest getspec --json <model_id>`):

- **CRS:** projected, in metres (spec `"projected": true`). All spatial
  inputs should share one CRS, unless the spec says
  `"different_projections_ok": true`.
- **Coverage:** rasters must cover the whole analysis extent (whole
  watersheds for hydrological models), not just overlap the AOI.
- **Nodata:** every raster needs a nodata value that isn't a real value.
  Flag an unlabelled fill value (`-9999`, `0` on a DEM, `255` on a Byte
  LULC).
- **Integer inputs** (spec `"data_type": "integer"`, e.g. LULC and soil
  groups) must be stored as an integer type, not float.
- **LULC codes:** list them with
  `gdalinfo -hist` or a `-dialect SQLITE` query (on a vector). Every code
  must be in the model's biophysical table (`lucode` column).

The `invest-prepare-inputs` skill's `scripts/check_inputs.py` checks all of
these against a datastack at once, and that skill fixes what's wrong.

In an InVEST **workspace**, `file_registry<suffix>.json` maps every output id
to its file. Read it to find outputs instead of searching the folder.
Files in `intermediate/` (or `intermediate_outputs/`) and `taskgraph_cache/`
are working files, not results.

## Reporting back

Lead with the facts that change what someone does next, not with a transcript of the tool
output. For a raster that's usually CRS (with EPSG code), pixel size and units, dimensions,
band count and data type, and the nodata value. For a vector it's CRS, geometry type,
feature count, and the field schema.

State units explicitly — "30 m pixels" and "0.00027° pixels" describe very different
rasters, and a bare "0.00027" invites a mistake. When a value looks suspicious, say so:
nodata left at 0 on an elevation raster, a CRS reported as unknown, an extent in degrees
that exceeds ±180/±90, a feature count of zero, or a "geographic" dataset whose
coordinates are clearly projected metres.

Paste raw utility output only when the detail is the point — a specific WKT string, an
error message, an exact band listing. Otherwise summarize and offer the full output.

## Light conversion for reading

Conversion is in scope when it serves inspection. Write outputs to a temp directory rather
than beside the user's data unless they asked for a file in a particular place.

```bash
# Clip a geographic window (upper-left / lower-right in the raster's CRS)
gdal_translate -projwin <ulx> <uly> <lrx> <lry> big.tif /tmp/subset.tif

# Clip a pixel window: offsets and size
gdal_translate -srcwin 1000 1000 512 512 big.tif /tmp/subset.tif

# Downsampled quicklook. PNG only accepts Byte, so rescale on the way out;
# -scale with no arguments maps the band's actual min/max onto 0-255.
gdal_translate -of PNG -outsize 5% 5% -ot Byte -scale dem.tif /tmp/quicklook.png

# Vector format conversion, keeping only the fields you care about
ogr2ogr -f GPKG /tmp/out.gpkg in.shp -select "name,lucode" -where "lucode > 3"

# Reproject a vector for comparison against another layer
ogr2ogr -f GeoJSON /tmp/wgs84.geojson in.shp -t_srs EPSG:4326
```

A quicklook PNG is worth generating whenever the user's question is really about what the
data *looks like* — coverage gaps, striping, obviously wrong values. Render it, then view
it with the Read tool, which displays images.

Anything that modifies the user's original files — overwriting in place, building overviews
into the source, writing `.aux.xml` sidecars they didn't ask for — is outside "reading".
Ask first.
