# Troubleshooting

Contents: [Open failures](#the-file-wont-open) · [CRS problems](#crs-problems) ·
[Alignment](#why-two-layers-dont-line-up) · [Nodata](#nodata-problems) ·
[Suspicious values](#values-look-wrong) · [Performance](#its-too-slow) ·
[Environment](#environment-and-install-problems)

## The file won't open

**`not recognized as a supported file format`**

GDAL tried every driver and none claimed the file. Work through:

1. Is the path right, and does the file have nonzero size? `ls -la <path>`
2. Is it actually the other kind? Try `ogrinfo` if `gdalinfo` failed, and vice versa.
3. Is it compressed or archived? Use `/vsizip/`, `/vsigzip/` rather than extracting.
4. Does this GDAL build have the driver? `gdalinfo --formats | grep -i <fmt>` or
   `ogrinfo --formats | grep -i <fmt>`. Missing Parquet, FileGDB, or NetCDF support is
   common in minimal builds, and the fix is a different GDAL install, not a different file.
5. Force a driver to get a more specific error: `gdalinfo -if GTiff file`.
6. Check the magic bytes: `file <path>` and `xxd -l 64 <path>`. HTML or JSON where you
   expected a TIFF usually means a failed download that saved an error page.

**`No such file or directory` on a file you can see**

With `/vsizip/` paths, the internal path is case-sensitive and must be exact —
`ogrinfo /vsizip/data.zip` lists what's really inside. For a Shapefile, a missing `.shx`
or `.dbf` sidecar produces confusing errors even though the `.shp` exists; `ls -la base.*`
shows the set.

**`Attempt to create new tiff file ... failed: Permission denied` while only reading**

Something tried to write a `.aux.xml` sidecar — almost always `-stats`. Add
`--config GDAL_PAM_ENABLED NO`.

**Dataset opens but has 0 bands**

A container format whose data lives in subdatasets. See the subdatasets section of
`references/raster.md`.

## CRS problems

**`Coordinate system: (unknown)` / layer SRS is null**

The file carries no CRS. For a Shapefile, the `.prj` is missing. For a GeoTIFF, check for a
`.tif.aux.xml` or `.tfw`. The data is not necessarily wrong — the coordinates are still
there — but nothing downstream can reproject it.

Do not guess and stamp a CRS on it. Infer a *candidate* from the coordinate ranges and ask
the user to confirm:

| Coordinate range | Likely |
|---|---|
| x ±180, y ±90 | Geographic degrees (EPSG:4326 or similar) |
| x 100k–1M, y 0–10M | UTM metres |
| x/y in the millions, both large | Web Mercator (EPSG:3857) or a national grid |
| x 1M–7M, y in the millions, US | State Plane in US survey feet |

Once confirmed: `ogr2ogr -a_srs EPSG:xxxx out.gpkg in.shp` for vectors,
`gdal_translate -a_srs EPSG:xxxx in.tif out.tif` for rasters. `-a_srs` **assigns without
moving coordinates** — using it when the CRS was already correct silently relocates the data.

**`PROJ: proj_create_from_database: Cannot find proj.db`**

PROJ's data directory isn't found. Usually a broken or mixed install — two GDALs on `PATH`,
or a conda environment shadowed by a Homebrew one. Check `PROJ_DATA` (PROJ 9+) or
`PROJ_LIB` (older), and confirm `which gdalinfo` points where you think.

**`Cannot find coordinate operations from X to Y`**

No transformation path between the two CRSs, sometimes because a datum grid isn't
installed. `projinfo -s EPSG:aaaa -t EPSG:bbbb` lists candidate operations and what they
need.

## Why two layers don't line up

Work down this list; the cause is nearly always in the first three.

1. **Different CRS.** The most common by far. Compare with
   `gdalsrsinfo -e a.tif` and `gdalsrsinfo -e b.shp`, or let
   `scripts/inspect_spatial.py a.tif b.shp` do the comparison. Fix by reprojecting one to
   match the other (`gdalwarp -t_srs` for rasters, `ogr2ogr -t_srs` for vectors).
2. **One has no CRS at all.** See above — assigning the wrong one produces exactly this
   symptom.
3. **Non-overlapping extents in the same CRS.** Genuinely different areas, or a sign
   somebody already mis-assigned a CRS. Compare `wgs84Extent` from `gdalinfo -json`, which
   normalizes both to lon/lat and makes the comparison meaningful.
4. **Different resolution or unaligned grid origins.** Two rasters can share a CRS and
   overlap yet have pixel edges that don't coincide. Compare geotransforms: the origins
   should differ by a whole number of pixels. Fix with
   `gdalwarp -tr <xres> <yres> -tap`.
5. **Axis order.** Older software wrote EPSG:4326 as lat/lon; GDAL 3 honors the authority's
   lon/lat order. Data that lands transposed — plotted in the Indian Ocean off Africa, the
   classic (0,0) neighborhood — is the tell.
6. **Datum shift.** Same projection, different datum (NAD27 vs. NAD83 vs. WGS84) gives an
   offset of tens to hundreds of metres. Small, systematic, and easy to miss.

## Nodata problems

**No nodata set.** `gdalinfo` reports no `NoData Value` line. Every pixel counts as valid,
including the zeros padding the edges, so statistics and any model consuming it are wrong.
Report it; don't silently patch it.

**Nodata that can't exist in the band's type.** `-9999` on a `Byte` band, for instance.
Misconfigured metadata.

**`nan` as nodata on a float band.** Legal, but `value == nodata` never matches `nan`, so
naive consumers treat it as data.

**Nodata set to a plausible real value** — `0` on an elevation raster covering sea level,
`255` on a land cover raster that genuinely uses class 255. Silently deletes real data.

**Mask bands.** Some rasters carry a separate mask instead of a nodata value. Look for
`Mask Flags:` in `gdalinfo` output.

## Values look wrong

Before concluding data is bad, rule these out:

- **Scale and offset.** Check `gdalinfo -json f.tif | jq '[.bands[] | {scale, offset}]'`.
  Real value is `raw * scale + offset`. Packed satellite and climate products almost always
  use this.
- **Statistics skewed by nodata.** If nodata isn't declared, `-9999` fill values drag the
  mean down hard. A mean far below the minimum plausible value is the signature.
- **Categorical data summarized as continuous.** Mean land cover class is meaningless.
- **`gdallocationinfo` returning nothing.** The point is outside the extent. Empty output
  is not zero. Check lon/lat order — `-wgs84` wants longitude first.
- **Everything reads as 0 or 255.** Often a quicklook artifact: `gdal_translate -ot Byte`
  without `-scale` clamps rather than rescales.

## It's too slow

- Use `-approx_stats` instead of `-stats`; it reads overviews rather than every pixel.
- Add `-so` to `ogrinfo` so it stops enumerating features.
- Add `-nocount -noextent` when the driver computes those by full scan.
- Push filters down with `-where` and `-spat` instead of filtering afterward.
- Over the network, only COG/FlatGeobuf-style layouts support efficient range requests;
  everything else pulls the whole file. Set `GDAL_DISABLE_READDIR_ON_OPEN=EMPTY_DIR` to
  stop GDAL probing for sidecars on object storage.
- Raise the block cache for heavy reads: `--config GDAL_CACHEMAX 512` (MB).
- If a first look on a huge file is all that's needed, `gdal_translate -outsize 1% 1%` into
  a temp file and inspect that instead.

## Environment and install problems

**Several GDALs installed.** Homebrew, conda, and system packages coexisting is the usual
cause of mismatched-version errors. Diagnose with:

```bash
which -a gdalinfo
gdalinfo --version
python3 -c "from osgeo import gdal; print(gdal.__version__, gdal.__file__)"
```

A Python binding version that differs from the CLI version means two installs, and the two
will disagree about drivers and PROJ data.

**Flag rejected as unknown.** Many flags in these references are version-gated — `-json` on
`ogrinfo` needs 3.7, `-limit` needs 3.9, `gdalinfo -nonodata` needs 3.10, the unified `gdal`
CLI needs 3.11. Check `gdalinfo --version` before blaming the file.

**Silencing noise.** GDAL warns liberally. `2>/dev/null` hides warnings when you only want
the answer, but read them first — warnings about missing `.prj` files or overridden CRSs are
frequently the actual answer to the user's question.

**Debugging.** `CPL_DEBUG=ON gdalinfo file.tif` traces driver selection and I/O, which is
the fastest way to see why a file opens as the wrong format or where a remote read is
spending its time.
