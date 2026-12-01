# How each InVEST model uses space

Use this to decide how far beyond the user's area of interest (AOI) the
input data must reach (Step 3 of the skill). Parameter names are the ids in
each model's `MODEL_SPEC`. Check the user's InVEST version: parameters and
behaviour can change between releases, and `invest getspec --json <model_id>`
is the authority for the installed version.

Groups:

- **Hydrological**: routes flow downslope, or reports results per
  watershed. The data extent must cover every watershed that drains through
  the AOI (Step 3a).
- **Distance effect**: a pixel's result depends on the land around it, up to
  some distance. Buffer the AOI (Step 3b).
- **Local**: each pixel or feature depends only on its own inputs. A margin
  of a few pixels is enough (Step 3c).

| Model (id) | Group | What sets the extent | Suggested data extent |
|---|---|---|---|
| Annual Water Yield (`annual_water_yield`) | Hydrological | `watersheds_path` (and optional `sub_watersheds_path`); results are summed per watershed. No flow routing, but a clipped watershed gives a wrong total. | Whole watersheds that intersect the AOI, expanded upstream; downstream to the point of interest (reservoir, intake). |
| Seasonal Water Yield (`seasonal_water_yield`) | Hydrological | Routes quickflow and baseflow over the DEM; `aoi_path` summarizes results. | Whole watersheds, expanded upstream, plus a small DEM buffer. |
| Sediment Delivery Ratio (`sdr`) | Hydrological | Routes over the DEM; `watersheds_path` summarizes results. | Whole watersheds, expanded upstream, plus a small DEM buffer. |
| Nutrient Delivery Ratio (`ndr`) | Hydrological | Routes over the DEM; `watersheds_path` summarizes results. Subsurface flow uses `subsurface_critical_length_n`. | Whole watersheds, expanded upstream, plus a small DEM buffer. |
| DelineateIt (`delineateit`) | Hydrological | Delineates upstream areas of outlets (`outlet_vector_path`) from the DEM; `snap_distance` moves outlets to streams. | DEM covering the entire upstream area of every outlet. A DEM that stops short gives truncated watersheds without an error. |
| RouteDEM (`routedem`) | Hydrological | Flow direction and accumulation over the DEM. | DEM covering the whole watersheds of interest. |
| Urban Flood Risk Mitigation (`urban_flood_risk_mitigation`) | Local (per pixel), summarized by `aoi_watersheds_path` | Runoff retention is computed per pixel from curve numbers; no routing. | AOI watersheds plus a few pixels. Use watershed boundaries for the summary units. |
| Urban Stormwater Retention (`stormwater`) | Local, or distance effect if `adjust_retention_ratios` is on | `retention_radius` (in the raster's CRS units) around connected impervious LULC and roads (`road_centerlines_path`). | AOI plus `retention_radius` when adjusting retention ratios; otherwise AOI plus a few pixels. |
| Crop Pollination (`pollination`) | Distance effect | `alpha` (m) per guild in the guild table. The foraging decay kernel extends to 5 × `alpha`. `farm_vector_path` summarizes results. | AOI (or farms) buffered by 5 × the largest `alpha`; at least 2–3 × `alpha`, where most of the kernel's weight lies. |
| Habitat Quality (`habitat_quality`) | Distance effect | `max_dist` (m) per threat in the threats table; threat rasters are counted up to that distance. | AOI buffered by the largest `max_dist`, for the threat rasters and LULC. Threats outside the buffer cannot affect the AOI. |
| Urban Cooling (`urban_cooling_model`) | Distance effect | `green_area_cooling_distance` (m) for large green areas; air mixing uses an exponential kernel set by `t_air_average_radius` (m) that extends to about 5 × that radius. | AOI buffered by `green_area_cooling_distance` + 5 × `t_air_average_radius` (conservative). The reference temperature `t_ref` is for a rural area, which may lie outside the AOI. |
| Urban Nature Access (`urban_nature_access`) | Distance effect | `search_radius_m` (uniform, per urban nature class, or per population group, depending on `search_radius_mode`). | AOI buffered by the largest search radius, for LULC and population. `admin_boundaries_vector_path` sets the reporting units. |
| Urban Mental Health (`urban_mental_health`) | Distance effect | `search_radius` (m) for exposure to nature around each population pixel. | AOI buffered by `search_radius` for NDVI/LULC and population. |
| Scenic Quality (`scenic_quality`) | Distance effect | `RADIUS` field per viewpoint/structure in `structure_path`; optional `max_valuation_radius`. Structures outside the AOI can be visible from inside it. | AOI buffered by the largest viewing radius, for the DEM and structures. Include tall terrain that can block views. |
| Forest Carbon Edge Effect (`forest_carbon_edge_effect`) | Distance effect | Distance of each forest pixel to the nearest forest edge; edges just outside the AOI change carbon inside it. `n_nearest_model_points` sets how many regression points are averaged. | AOI buffered by a few kilometres of LULC so forest edges near the boundary are correct. Check the User's Guide for the edge distances the regression uses. |
| Coastal Vulnerability (`coastal_vulnerability`) | Distance effect (coastal) | `max_fetch_distance` (m) for wind/wave exposure across water; `dem_averaging_radius` (m) for relief; `population_radius` (m); habitat `protection distance (m)` in the habitat table. | AOI buffered by `max_fetch_distance` for the landmass and bathymetry, so fetch rays find the opposite shores. Other layers need the largest of the other radii. |
| Habitat Risk Assessment (`habitat_risk_assessment`) | Distance effect | `stressor buffer (meters)` per stressor in the info table. | AOI buffered by the largest stressor buffer for the stressor layers. |
| Wind Energy (`wind_energy`) | Distance effect | `min_distance` / `max_distance` from shore; grid connection points and `avg_grid_distance` for valuation. | AOI plus the land polygon and grid points within `max_distance`. |
| Wave Energy (`wave_energy`) | Distance effect (valuation) | Distances to landing and grid points for valuation; wave data come as pre-packaged regional tables. | AOI plus landing/grid points used in valuation. |
| Visitation: Recreation and Tourism (`recreation`) | Local per cell, with optional predictors | Photo-user-days are counted per AOI cell (`cell_size`); predictors are summarized per cell. Predictors such as "distance to nearest road" need features beyond the AOI edge. | AOI, plus a buffer for distance-type predictors. |
| Carbon Storage and Sequestration (`carbon`) | Local | Per pixel from LULC and carbon pools. | AOI plus a few pixels. |
| Coastal Blue Carbon (`coastal_blue_carbon`, `coastal_blue_carbon_preprocessor`) | Local | Per pixel from LULC snapshots. | AOI plus a few pixels. |
| Crop Production: Percentile / Regression (`crop_production_percentile`, `crop_production_regression`) | Local | Per pixel from LULC and global crop yield data; `aggregate_polygon_path` summarizes results. | AOI plus a few pixels. |
| Scenario Generator: Proximity Based (`scenario_generator_proximity`) | Distance effect (conversion order) | Converts LULC by distance from or toward focal land-cover types, inside `aoi_path`. | AOI buffered enough to include the focal habitat edges that set conversion order. |

## Notes for combining models

- The *data extent* is the union of the extents each chosen model needs;
  results should still be reported for the user's AOI.
- When a hydrological model and a distance-effect model are both chosen
  (for example, SDR and Pollination), the watershed extent is usually much
  larger and covers the buffer. Check rather than assume.
- Shared inputs (LULC, DEM) should be prepared once over the full data
  extent, in one projected CRS, so models can share them.
