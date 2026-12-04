# Reading vectors

Contents: [Anatomy](#anatomy-of-a-vector-dataset) · [ogrinfo](#ogrinfo-in-practice) ·
[Layers](#discovering-layers) · [Schema](#the-field-schema) · [Geometry](#geometry-types-and-validity)
· [SQL](#sql-ogr-vs-sqlite) · [Filters](#attribute-and-spatial-filters) ·
[Seeing features](#actually-seeing-features) · [ogr2ogr](#ogr2ogr-for-reading)

## Anatomy of a vector dataset

An OGR **datasource** contains one or more **layers**. A layer has a CRS, a geometry type,
a field schema, and some number of features. A Shapefile holds exactly one layer; a
GeoPackage, FileGDB, or PostGIS connection can hold dozens. That distinction drives how you
open things: never assume the file is the layer.

The things worth reporting about a layer are its CRS, geometry type, feature count, extent,
and field schema. Everything else is drill-down.

## ogrinfo in practice

```bash
ogrinfo file.gpkg                          # bare: list layer names. Cheap. Start here.
ogrinfo -so -al file.gpkg                  # summary of every layer
ogrinfo -so file.gpkg layername            # summary of one layer
ogrinfo -json -so -al file.gpkg            # machine-readable (GDAL 3.7+)
ogrinfo -al -limit 5 file.shp              # first 5 features per layer (GDAL 3.9+)
ogrinfo -al -geom=NO -limit 5 file.shp     # attributes only, geometry suppressed
ogrinfo -al -fields=NO -limit 5 file.shp   # geometry only, attributes suppressed
ogrinfo -so -al -extent3D file.gpkg        # include Z in the extent (GDAL 3.9+)
ogrinfo -nocount -noextent -so -al big.gpkg  # skip expensive count/extent scans
ogrinfo -fielddomain dom_name file.gpkg    # describe a coded-value field domain (3.3+)
ogrinfo -listmdd file.gpkg                 # metadata domains
```

**`-so` is the flag that matters most.** Without it, `-al` prints every field of every
feature of every layer. On a parcels layer that is hundreds of thousands of lines. The two
are routinely used together — `-so -al` means "summarize all layers".

Version gates: `-json` is 3.7+, `-limit` and `-extent3D` are 3.9+, `-fielddomain` is 3.3+.
`-json` top-level keys are `description`, `driverShortName`, `driverLongName`, `layers`,
`metadata`, `domains`, `relationships`.

Handy `jq` filter over `-json -so -al`:

```bash
ogrinfo -json -so -al f.gpkg | jq '[.layers[] | {
  name, geometryFields: [.geometryFields[].type], featureCount,
  fields: [.fields[] | "\(.name):\(.type)"]}]'
```

## Discovering layers

Bare `ogrinfo file.gpkg` with no flags lists layer names and geometry types and reads
almost nothing. Do this first on any container format, then summarize only the layers you
actually care about. Running `-so -al` on a 40-layer FileGDB to answer a question about one
layer is wasted work and wasted context.

Feature counts and extents can themselves be expensive on large or remote layers, because
some drivers compute them by scanning. `-nocount` and `-noextent` skip them.

## The field schema

The schema is the list of attribute fields with their types, and it's usually what someone
means by "what's in this shapefile?".

```bash
ogrinfo -so -al f.shp | sed -n '/^Layer name/,$p'
ogrinfo -json -so -al f.shp | jq '.layers[0].fields'
```

Field types are `Integer`, `Integer64`, `Real`, `String`, `Date`, `DateTime`, `Binary`, and
list variants. Subtypes (`Boolean`, `Int16`, `Float32`) refine them.

Two schema facts cause recurring confusion:

- **Shapefile field names are capped at 10 characters** and get silently truncated on write.
  A layer with `POPULAT_20` and `POPULAT_21` probably started life with longer names. If a
  user's field name doesn't match what they expect, this is usually why.
- **Shapefiles cannot represent a true NULL** in numeric fields. Missing values arrive as
  `0`, which is indistinguishable from a real zero. GeoPackage has no such limitation.

Field domains (GeoPackage, FileGDB) enumerate the legal coded values for a field — the
vector equivalent of a raster attribute table, and the place to look for what codes mean.

## Geometry types and validity

The geometry type is per-layer, and GDAL reports things like `Point`, `Line String`,
`Polygon`, `Multi Polygon`, `3D Multi Polygon`, or `Unknown (any)`.

`Unknown (any)` is common in GeoJSON and GeoPackage and simply means the driver didn't
declare one. It isn't an error, but it does mean a layer may mix types, which some consumers
reject.

Polygon vs. Multi Polygon matters more than it looks: many tools accept only one. A
Shapefile always reports `Polygon` even when features are multipart, because the format
doesn't distinguish them.

To check for problems before a geoprocessing step fails on them:

```bash
# Count features with null/empty geometry
ogrinfo -dialect SQLITE -sql \
  "SELECT COUNT(*) FROM layer WHERE geom IS NULL" f.gpkg

# Invalid geometries (self-intersections, unclosed rings) — needs SQLITE dialect with GEOS
ogrinfo -dialect SQLITE -sql \
  "SELECT COUNT(*) AS invalid FROM layer WHERE ST_IsValid(geom) = 0" f.gpkg
```

The geometry column is named `geom` in most GeoPackages, `geometry` in others, and
`wkb_geometry` in some PostGIS exports. Check the summary output for the actual name rather
than guessing.

## SQL: OGR vs. SQLite

`-sql` accepts two dialects and the choice matters.

**OGR SQL** (the default) is a small dialect: `SELECT`, `WHERE`, `ORDER BY`, `GROUP BY`,
`DISTINCT`, `COUNT/SUM/MIN/MAX/AVG`, and simple joins. No spatial functions.

**SQLite dialect** (`-dialect SQLITE`) hands the query to SQLite, which brings subqueries,
CTEs, string and date functions, and — when GDAL is built with Spatialite — the whole
`ST_*` spatial function library. Use it for anything non-trivial.

```bash
# Distinct values of a categorical field
ogrinfo -dialect SQLITE -sql "SELECT DISTINCT lucode FROM parcels ORDER BY lucode" f.gpkg

# Value counts — the standard "what's the distribution?" query
ogrinfo -dialect SQLITE -sql \
  "SELECT lucode, COUNT(*) AS n FROM parcels GROUP BY lucode ORDER BY n DESC" f.gpkg

# Numeric summary
ogrinfo -dialect SQLITE -sql \
  "SELECT MIN(area_ha), MAX(area_ha), AVG(area_ha), COUNT(*) FROM parcels" f.gpkg

# Null audit across a few fields
ogrinfo -dialect SQLITE -sql \
  "SELECT SUM(name IS NULL) AS null_name, SUM(lucode IS NULL) AS null_code FROM parcels" f.gpkg

# Geometry measures in the layer's own CRS units
ogrinfo -dialect SQLITE -sql \
  "SELECT SUM(ST_Area(geom)) AS total_area FROM parcels" f.gpkg
```

In OGR SQL the layer name is the table name. Layer names containing spaces or dashes need
quoting: `FROM \"my layer\"`.

Aggregate queries are the right tool for characterizing a large layer. They return a handful
of rows instead of a hundred thousand.

## Attribute and spatial filters

```bash
ogrinfo -so -al -where "lucode = 3" f.gpkg              # count matching features
ogrinfo -al -limit 10 -where "area_ha > 100" f.gpkg     # inspect matching features
ogrinfo -so -al -spat <xmin> <ymin> <xmax> <ymax> f.gpkg  # bbox filter, source CRS units
ogrinfo -al -fid 42 f.gpkg layername                    # one feature by ID
```

`-where` uses restricted SQL WHERE syntax and pushes down to the driver where possible,
so it's much cheaper than filtering after the fact. `-spat` coordinates are in the layer's
own CRS — pass degrees to a UTM layer and you'll get zero features rather than an error.

## Actually seeing features

When you need real feature content rather than a schema, the cleanest route is writing
GeoJSON to stdout:

```bash
ogr2ogr -f GeoJSON /vsistdout/ f.shp -limit 3
ogr2ogr -f GeoJSON /vsistdout/ f.gpkg layername -limit 3 -select "name,lucode"
ogr2ogr -f CSV /vsistdout/ f.shp -limit 20 -select "name,lucode"   # attributes only
```

`/vsistdout/` writes to standard output instead of a file, so nothing touches disk. Pair it
with `-limit` and `-select` — an unbounded GeoJSON dump of a detailed polygon layer is
enormous, since each feature carries its full coordinate ring.

For a shape-free look at attributes, `-f CSV` drops geometry entirely and is far more
compact. When you do want geometry but not the full precision, `ogrinfo -al -geom=SUMMARY`
prints geometry type and point counts instead of coordinates.

## ogr2ogr for reading

```bash
# Format conversion
ogr2ogr -f GPKG /tmp/out.gpkg in.shp
ogr2ogr -f GeoJSON /tmp/out.geojson in.gpkg layername

# Reproject — the usual fix for "these two layers don't overlap"
ogr2ogr -f GPKG /tmp/out.gpkg in.shp -t_srs EPSG:4326

# Assign a CRS to a layer that has none (does NOT move coordinates)
ogr2ogr -f GPKG /tmp/out.gpkg in.shp -a_srs EPSG:26910

# Subset by attribute, by bbox, and by field
ogr2ogr -f GPKG /tmp/out.gpkg in.gpkg -where "lucode IN (1,2,3)"
ogr2ogr -f GPKG /tmp/out.gpkg in.gpkg -spat <xmin> <ymin> <xmax> <ymax>
ogr2ogr -f GPKG /tmp/out.gpkg in.gpkg -select "name,lucode"

# Extract a single layer out of a multi-layer container
ogr2ogr -f "ESRI Shapefile" /tmp/one.shp in.gpkg layername

# Merge/append a second source into an existing output
ogr2ogr -f GPKG /tmp/out.gpkg more.shp -append -nln combined
```

`-t_srs` **reprojects** coordinates; `-a_srs` **relabels** them without moving anything.
Confusing the two silently corrupts data — `-a_srs` on a layer that already has a correct
CRS will place it somewhere else on Earth. When a layer's CRS is genuinely missing and you
know what it should be, `-a_srs` is right; when the CRS is present but inconvenient,
`-t_srs` is right.

`-f "ESRI Shapefile"` will truncate field names to 10 characters and cannot store lists or
true NULLs, so prefer GPKG for any intermediate output unless the user needs a shapefile.
