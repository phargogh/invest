# GEE feasibility by model

A starting point, not a verdict.  It was written against the 3.20 source
tree.  Before you rely on a row, check the pinned version's `execute()`
(Step 2 of the skill).  Models change between releases: Habitat Quality
switched from convolution to a distance transform, and Carbon's outputs
switched from Mg per pixel to Mg/ha.

**Tiers**

- **Direct**: every step maps onto GEE primitives (`remap`, band math,
  `convolve`, `fastDistanceTransform`, `reduceRegions`, `focal*`).  Only
  edge handling, kernel truncation, and float precision should differ.
- **Partial**: most of the model is pixel or neighbourhood math, but one
  step has no GEE primitive.  That step is usually D8/MFD flow routing,
  something iterative, or a geometric step on vectors.  Offer the
  alternatives below.
- **Not feasible**: the core algorithm or the data has no GEE equivalent.
  Offer only the alternatives.

## Blocking primitives

| InVEST primitive | GEE situation |
|---|---|
| `pygeoprocessing.routing.fill_pits`, `flow_dir_d8/mfd`, `flow_accumulation_*`, `distance_to_channel_*` | **No primitive.** GEE has no flow routing.  Precomputed global flow products exist (MERIT Hydro `upa`/`dir`, HydroSHEDS `flow_acc`/`dir`), but they are on their own DEM and grid, and they're D8 only. |
| `sdr_core` / `ndr_core` / `seasonal_water_yield_core` (Cython) | Downslope or upslope recursion along flow paths.  **No primitive.**  An iterative `focal`/`neighborhoodToBands` loop can approximate it on small areas only (each iteration moves one pixel; it hits memory and timeout limits quickly). |
| `pygeoprocessing.convolve_2d` | `ee.Image.convolve(ee.Kernel.*)`.  Large kernels are slow.  A kernel over about 100k cells may fail, so use `ee.Kernel.fixed` at a coarser scale, or `reduceNeighborhood` with `optimization: 'boxcar'`.  Edges differ: InVEST pads with zeros (and normalizes in some models), while GEE masks at the image footprint. |
| `pygeoprocessing.distance_transform_edt` | `ee.Image.fastDistanceTransform(neighborhood, 'pixels', 'squared_euclidean')`, then `.sqrt().multiply(pixel_size)`.  `neighborhood` caps the search distance (in pixels).  Set it to at least the model's max distance, or pixels farther away are masked. |
| `scipy.spatial.cKDTree` nearest-N (Forest Carbon Edge) | No k-nearest-points primitive.  Use `reduceToImage` + `focal` / `reduceNeighborhood` on an image of plot points, or a `Join` with `ee.Filter.withinDistance` on small point sets. |
| `natcap.invest.scenic_quality.viewshed` | **No primitive.**  `ee.Terrain` has hillshade and slope, but no viewshed.  Line-of-sight can be done with `ee.Image.sample` along rays for a few viewpoints only. |
| Vector geometry (fetch rays, shore points, overlap of polygons) | `ee.Geometry` ops work, but they're slow and limited to client-built geometries for ray fans. |
| Remote data or services (Recreation's PUD/TUD server) | Not available in GEE. |

## Per model

| Model (`model_id`) | Tier | Blocking step | Alternatives to offer |
|---|---|---|---|
| Carbon (`carbon`) | Direct | none | n/a |
| Annual Water Yield (`annual_water_yield`) | Direct | none (per-pixel Budyko, then sums over watersheds/sub-watersheds) | n/a.  Watershed totals use `reduceRegions(ee.Reducer.sum())`.  Match InVEST's pixel-inclusion rule with `ee.Reducer.sum().unweighted()` or the comparison will be off at polygon edges. |
| Urban Flood Risk Mitigation (`urban_flood_risk_mitigation`) | Direct | none (SCS-CN per pixel; zonal sums) | n/a |
| Urban Stormwater Retention (`stormwater`) | Direct | none (remap; convolution and distance for the optional adjacent-impervious step) | n/a |
| Urban Cooling (`urban_cooling_model`) | Direct | none (remap; exponential and dichotomous convolutions) | n/a.  Watch the kernel size at fine resolution. |
| Urban Mental Health (`urban_mental_health`) | Direct | none (NDVI buffers via convolution) | n/a |
| Urban Nature Access (`urban_nature_access`) | Direct (mostly) | Large search-radius convolutions; per-group radii multiply the work | If kernels are too large: (a) compute at a coarser scale and compare with that tolerance; (b) hybrid (run the convolutions locally and upload them). |
| Crop Production Percentile / Regression (`crop_production_*`) | Direct | none.  Needs InVEST's global crop yield and climate-bin rasters uploaded (they are not in the GEE catalog). | n/a |
| Crop Pollination (`pollination`) | Direct | none (per-species exponential convolutions) | n/a.  Many species × seasons can mean many convolutions, so export in batches. |
| Habitat Quality (`habitat_quality`) | Direct | Distance transform + decay in current versions (check yours) | n/a |
| Habitat Risk Assessment (`habitat_risk_assessment`) | Direct (mostly) | Distance decay via distance transform; criteria rating tables | The vector criteria rasterization is easier done locally, then uploaded. |
| Forest Carbon Edge Effect (`forest_carbon_edge_effect`) | Partial | KD-tree of the N nearest regression points (global biomass model) | (a) GEE nearest-N via `reduceNeighborhood` on a plot-point image (approximate); (b) hybrid: compute the per-pixel regression coefficients locally and upload them, then do the edge distance and biomass in GEE; (c) use only the IPCC (non-regression) path. |
| Coastal Blue Carbon (`coastal_blue_carbon`) | Direct | none (per-pixel transitions across snapshot years); long but simple | n/a.  Many snapshot years mean deep graphs, so export intermediate years if it times out. |
| Scenario Generator: Proximity (`scenario_generator_proximity`) | Partial | Iterative conversion, nearest/farthest first, until an area target is met | (a) Approximate: rank pixels by distance and threshold with a percentile from `reduceRegion` (one pass, not iterative); (b) hybrid. |
| Sediment Delivery Ratio (`sdr`) | Partial | Pit fill, flow direction, flow accumulation, `d_dn`, and sediment deposition routing | See "Routing models" below. |
| Nutrient Delivery Ratio (`ndr`) | Partial | Same as SDR, plus the retention-length routing in `ndr_core` | See "Routing models". |
| Seasonal Water Yield (`seasonal_water_yield`) | Partial | Monthly quickflow is per-pixel (direct), but `L_avail`/`B` need routing | See "Routing models".  The quickflow part alone can be compared directly. |
| RouteDEM (`routedem`), DelineateIt (`delineateit`) | Not feasible | The model *is* routing | (a) Compare against MERIT Hydro / HydroSHEDS products as a data comparison, not a reimplementation; (b) don't reimplement. |
| Scenic Quality (`scenic_quality`) | Not feasible | Viewshed | (a) Hybrid: compute viewsheds locally (InVEST's own `viewshed`), upload them, and do the valuation, weighting, and quality classes in GEE; (b) approximate line-of-sight in GEE for a handful of viewpoints (ray sampling), as a sanity check only; (c) don't reimplement. |
| Coastal Vulnerability (`coastal_vulnerability`) | Partial | Shore point generation, fetch ray casting, and geomorphology overlaps on vectors | (a) Hybrid: generate shore points and fetch locally, then do the exposure ranks and index in GEE; (b) a raster approximation of fetch (distance to land along 16 directions, via `fastDistanceTransform` on directional masks), clearly labelled as a different method. |
| Wave Energy (`wave_energy`) | Partial | Point wave data, interpolation (`scipy.interpolate`), and distance to grid connections | (a) Hybrid: interpolate locally; (b) GEE `interpolate`/kriging (`FeatureCollection.kriging`) as a method substitution. |
| Wind Energy (`wind_energy`) | Partial | Same pattern as Wave (point wind data, harvested energy curves, distance) | As for Wave. |
| Recreation (`recreation`) | Not feasible | Depends on NatCap's PUD/TUD photo-user-day server | (a) Reimplement only the regression on predictors you can build in GEE, using InVEST's PUD output as the response; (b) don't reimplement. |

## Routing models (SDR, NDR, SWY)

Offer these, recommending **H** for a parity check:

- **H. Hybrid: routing local, everything else in GEE.**  Run InVEST's
  routing (or `pygeoprocessing.routing`) locally on the *same* DEM, and
  upload the flow direction, flow accumulation, stream mask, and
  `d_dn`/`d_up` (or InVEST's own intermediates from
  `intermediate_outputs/`, via the `invest-upload-gee` skill with a
  `--registry`).  Do all the remaining per-pixel math (USLE, IC, SDR, NDR
  efficiencies, quickflow) in GEE.  The comparison then isolates the
  non-routing code.  The downslope routing of `sed_deposition` / NDR's
  effective retention still can't be done in GEE.  Either upload it too,
  or leave those outputs out of the comparison and say so.
- **P. Precomputed global flow products.**  Use MERIT Hydro (`upa`,
  `dir`, `hnd`) or HydroSHEDS for flow accumulation, and derive slope and
  `d_up` from them.  `d_dn` (downslope flow-path distance weighted by
  `1/(C·P·S)`) still needs routing, so approximate it with MERIT's
  `hnd`/distance-to-stream or with straight-line distance to streams.
  This is a *method and data* substitution: expect large pixel
  differences and judge it on watershed totals.  It's the option to pick
  if the goal is a fully GEE-native pipeline.
- **I. Iterative neighbourhood routing in GEE.**  Propagate along D8
  directions with repeated `neighborhoodToBands` / `focal` steps.  It's
  exact for D8, but only feasible for small rasters (well under 1000
  pixels across), and the iteration count must cover the longest flow
  path.  It's a curiosity, not a production option.  Offer it only if the
  user asks for "pure GEE" and the area is small.
- **X. Don't reimplement the routed outputs.**  Compare only the per-pixel
  outputs (e.g. SDR's `usle`/`rkls`, NDR's `load`, SWY's monthly
  quickflow).
