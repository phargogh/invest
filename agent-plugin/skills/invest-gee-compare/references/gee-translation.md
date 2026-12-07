# Translating InVEST steps to Earth Engine

Patterns and the pitfalls that cause most spurious differences.  When a
comparison fails, check this list before blaming the model logic.

## Grid, projection, scale

- **Pin the computation grid.**  By default GEE computes in the
  *requested output's* projection, and pulls each input through nearest
  neighbour.  InVEST aligns all inputs to one grid (usually the LULC's or
  DEM's, see `pygeoprocessing.align_and_resize_raster_stack`, and note the
  resampling method each model uses).  Reproduce it explicitly:
  `img.reproject(crs=..., crsTransform=[...])` on inputs that InVEST
  resamples, with `.resample('bilinear')` where InVEST uses bilinear, or
  `.reduceResolution(ee.Reducer.mean())` before `reproject` where InVEST
  averages.
- **Export on the InVEST output's grid.**  The template's
  `download_on_grid` sends the reference raster's CRS, transform, and size
  to `ee.data.computePixels`, so no resampling happens in the comparison.
- **Pixel area.**  InVEST uses the projected pixel size (`abs(gt[1] *
  gt[5])`) in m².  `ee.Image.pixelArea()` is the *true* ellipsoidal area,
  which differs from the projected one in most projections.  Use the
  constant projected pixel area when mirroring InVEST, and mark it.
- **Units of distance.**  InVEST distances are in projection units
  (metres), so a kernel radius "in pixels" is `distance / pixel_size`,
  rounded the way the model rounds it (check for `int(numpy.round(...))`
  vs `int(...)`).

## Nodata and masks

- InVEST uses nodata *values*.  GEE uses *masks*.  An uploaded asset
  carries its nodata as the mask only if it was set at upload
  (`invest-upload-gee` does this).  An input with no nodata becomes fully
  valid in GEE.
- InVEST often propagates nodata (any input nodata gives output nodata).
  GEE's band math does the same with masks, but `remap` with a default,
  `unmask()`, `convolve` (it masks at the footprint), and `where()` can
  each *unmask*.  Compare the `mask_mismatch_fraction` first.
- Some InVEST ops treat nodata as 0 inside convolutions
  (`ignore_nodata_and_edges`, `mask_nodata`, `normalize_kernel` args of
  `convolve_2d`).  Read the call and reproduce it: for example,
  `img.unmask(0).convolve(k)`, then re-mask, or divide by
  `mask.convolve(k)` when InVEST normalizes by valid-pixel weight.

## Lookup tables

- Read the model's CSV locally (in the GEE script, with `csv` or
  `pandas`) and pass the values to `ee.Image.remap(keys, values)`.
  InVEST lower-cases column names and treats `lucode` as the index.  Do
  the same.
- InVEST raises on LULC codes missing from the table.  `remap` silently
  masks them (or uses the default).  Call the template's
  `check_unmapped` once.

## Kernels and neighbourhoods

| InVEST | GEE |
|---|---|
| `pygeoprocessing.kernels.exponential_decay_kernel(max_dist)` | Build the same weights in Python with numpy (copy the formula from the pinned `pygeoprocessing`), then `ee.Kernel.fixed(w, h, weights.tolist(), normalize=...)`.  Don't approximate with `ee.Kernel.gaussian`. |
| `dichotomous_kernel(max_dist)` | `ee.Kernel.circle(radius=max_dist, units='meters', normalize=False)`.  Check that the edge-inclusion rule matches (InVEST uses `<=`).  `fixed` with numpy weights avoids doubt. |
| `linear_decay_kernel` | numpy weights → `ee.Kernel.fixed`. |
| `distance_transform_edt` | `fastDistanceTransform(n, 'pixels', 'squared_euclidean').sqrt().multiply(pixel_size)`.  InVEST measures from pixel centres on its own grid, so `reproject` the source mask to that grid first. |

`convolve` is computed at the image's projection *at the requested
scale*.  Always `reproject` the input to the model grid before
convolving.  Otherwise GEE convolves at whatever scale the export or
`getInfo` asks for, and the kernel radius silently changes.

## Zonal statistics

- InVEST's `pygeoprocessing.zonal_statistics` counts a pixel if its
  *centre* falls in the polygon (or if it touches, for small polygons).
  `reduceRegions` weights pixels by fractional coverage, unless the
  reducer is `.unweighted()`.  Use `.unweighted()` and the model's
  `scale`/`crs` to match.
- Return feature properties with the same key field as the InVEST vector
  (`ws_id`, `subws_id`, `FID`), so `compare_outputs.py` can join them.

## Precision and float behaviour

- InVEST writes most outputs as Float32 and computes in float64 numpy.
  GEE computes in float64 unless an input is cast.  Expect relative
  differences of about 1e-6.  Set `rel_tol` around `1e-5`, not 0.
- `pow`, `log`, and `exp` of masked or negative values: GEE yields masked
  pixels where numpy yields `nan` / `inf` (which InVEST then often turns
  into nodata).  Usually equivalent, but check `mask_mismatch_fraction`.

## Using GEE catalog datasets (native-data mode)

Every catalog dataset gets an `# ASSUMES:` comment at the point it's
loaded.  Keep it to one or two lines, and include whichever of these
apply:

- the asset id **and version** (`ESA/WorldCover/v200`, not "WorldCover");
- **units and scale factor** (e.g. TerraClimate `pr` is mm/month, scale
  1; `aet` has a scale of 0.1);
- the **time window and reducer** (e.g. "2001–2020 mean of annual sums");
- the **native resolution**, and how it's resampled to the model grid;
- **nodata / mask** handling, and the **class mapping** for categorical
  data (point to the remap table);
- any **known caveat** that matters to this model (e.g. "Copernicus DEM
  is a surface model: canopy and buildings included, which inflates
  slopes in forests").

Example:

```python
# ASSUMES: ESA WorldCover v200 (2021), 10 m, classes 10-100; mapped to the
# InVEST lucodes via WORLDCOVER_TO_LUCODE below; mode-aggregated to 30 m.
lulc = (ee.ImageCollection('ESA/WorldCover/v200').first()
        .remap(list(WORLDCOVER_TO_LUCODE), list(WORLDCOVER_TO_LUCODE.values()))
        .reduceResolution(ee.Reducer.mode(), maxPixels=16)
        .reproject(MODEL_CRS, MODEL_TRANSFORM))
```

And for an InVEST input uploaded as-is:

```python
# ASSUMES: InVEST input `lulc_bas_path` (lulc_samp_cur.tif) uploaded unchanged
# via invest-upload-gee; nodata 255 -> mask; native grid = model grid.
lulc = ee.Image('projects/<p>/assets/invest/carbon_inputs/lulc_bas')
```

## Diffable source

- Keep the GEE script deterministic: no `Date.now()`, no
  `ee.ImageCollection.first()` on unsorted collections without a
  `.sort('system:time_start')`, and no `bestEffort=True` in anything that
  feeds an output.
- `--print-graph` prints each output's serialized EE graph.  Diffing the
  graphs between two commits shows whether a refactor changed the
  computation.
