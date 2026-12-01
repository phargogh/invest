# Common failure patterns in InVEST logs

These are hypotheses to check against the forum and the User's Guide, not
answers on their own. Always confirm with the sources before reporting.

## Validation failures (before the model runs)

- Messages from `natcap.invest.validation` name the input key and the
  reason (missing file, wrong file type, missing table column, value out of
  range, inputs not in the same projection, raster not projected, etc.).
  Match the key to the arguments block and to the input's description in the
  User's Guide.

## Spatial data problems

- **Projection mismatches or unprojected inputs**: errors or warnings
  mentioning spatial reference, projection, `linear units`, or bounding boxes
  that do not intersect. Many models require all spatial inputs to share one
  projected coordinate system in meters.
- **Non-overlapping extents**: errors about empty intersections, bounding
  boxes, or rasters of size 0 after alignment.
- **Nodata issues**: undefined or unusual nodata values (e.g. very large
  floats), or nodata inside the area of interest, causing NaNs, divisions by
  zero, or empty outputs.
- **Wrong data type**: a categorical raster (LULC) stored as float, or a
  continuous raster stored as an integer type that truncates values.
- **Invalid or complex vector geometries**: GEOS/OGR errors about invalid
  geometry, self-intersection, or unsupported geometry types. One example is
  `Vector geometry type must be Polygon or MultiPolygon` from
  `zonal_statistics`, caused by 3D/Measured polygons, null or empty
  geometries, or line layers. Another is
  `shapely.errors.GEOSException: TopologyException: ... at <x> <y>` (e.g.
  "side location conflict") from a union or overlay; the coordinates locate
  the invalid geometry in the vector's own CRS. The usual fixes are GIS
  "Fix geometries" / "Repair Geometry" or a zero-distance buffer.
- **GDAL errors** captured into the log (logger names like `osgeo` or
  messages beginning with `GDAL`/`CPLE_`): often unreadable files, corrupt
  rasters, unsupported formats, or paths GDAL cannot open.

## Table problems

- **LULC codes present in the raster but missing from a biophysical or
  other lookup table** (frequently a `KeyError` or a message listing missing
  codes).
- **Missing or misspelled required columns**, or column names that changed
  between InVEST versions — compare the user's version's guide with the
  latest.
- **Non-numeric values, blank cells, thousands separators, or a different
  decimal separator** in numeric columns; encoding problems (byte-order marks,
  non-UTF-8 files saved from Excel).

## Environment problems

- **Out of memory** (`MemoryError`, process killed, abrupt end of log without
  a traceback) — large rasters, high resolution, or a large area of interest.
- **Out of disk space** (`No space left on device`, GDAL write errors).
- **Paths** containing non-ASCII characters, very long Windows paths, or
  workspaces on network or cloud-synced drives (OneDrive, Dropbox) that lock
  files during the run (`PermissionError`, `file is being used by another
  process`).
- **Leftover workspace state**: taskgraph caches from a previous run in the
  same workspace; re-running into a fresh, empty workspace is a quick test.

## Model-specific behavior

- Some errors are known bugs fixed in later releases, often through a
  dependency update (pygeoprocessing, taskgraph, GDAL). SKILL.md Step 5 covers
  checking the changelog.
