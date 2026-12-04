# Candidate datasets for InVEST inputs

Starting points for finding data. These are commonly used global or
regional datasets, not endorsements, and local or national data is often
better. Links, versions, licences, and download methods change: check the
dataset's current page before recommending it, and tell the user about
licences and logins. Never download without the user's OK.

Many of these (ESA WorldCover, ESA CCI, Copernicus DEM, NASADEM,
TerraClimate, JRC surface water, Microsoft building footprints, and US
national products) are also on the Microsoft Planetary Computer, where they
can be searched and clipped by area. `references/stac.md` gives the
collection ids.

## Watersheds and hydrography

| Dataset | Coverage / resolution | Notes |
|---|---|---|
| HydroSHEDS HydroBASINS | Global; nested basins at Pfafstetter levels 1–12 | https://www.hydrosheds.org/products/hydrobasins. Files are per continent (`hybas_<region>_lev<NN>_v1c`). Topology fields: `HYBAS_ID`, `NEXT_DOWN`, `NEXT_SINK`, `MAIN_BAS`, `UP_AREA`, `SUB_AREA`, `ENDO`, `COAST`. Use `NEXT_DOWN` to walk upstream. |
| HydroSHEDS HydroRIVERS | Global river network | Useful to check where streams cross the AOI and to place outlets. |
| HydroSHEDS conditioned DEM / flow direction | Global, ~90 m (3 arc-seconds) and coarser | Hydrologically conditioned; good for checking routing. |
| USGS Watershed Boundary Dataset (WBD) | United States; HUC2 to HUC12 | Preferred in the US. |
| CCM2 (JRC) | Europe | European catchments and rivers. |
| InVEST DelineateIt | Any, from a DEM | For watersheds above specific outlets (dams, intakes, gauges). |

## Elevation (DEM)

| Dataset | Coverage / resolution | Notes |
|---|---|---|
| Copernicus DEM GLO-30 / GLO-90 | Global, 30 m / 90 m | Surface model (includes buildings, canopy). |
| NASA SRTM | 60° N–56° S, 30 m | Gaps in steep terrain in older versions. |
| FABDEM | Global, 30 m | Copernicus DEM with forests and buildings removed; check licence (non-commercial). |
| National lidar DEMs | Varies | Often far better for small watersheds and urban models. |

## Land use / land cover (LULC)

| Dataset | Coverage / resolution | Notes |
|---|---|---|
| ESA WorldCover | Global, 10 m, 2020 and 2021 | 11 classes. |
| ESA CCI Land Cover / C3S Land Cover | Global, 300 m, annual from 1992 | Long time series; good for change. |
| Dynamic World | Global, 10 m, near real time | Probabilities per class; via Google Earth Engine. |
| MODIS MCD12Q1 | Global, 500 m, annual | Coarse. |
| National products (e.g. NLCD in the US, CORINE in Europe, MapBiomas in South America) | Varies | Usually better classes for the region. |

The LULC map sets the codes used in every biophysical table, so choose it
first. Scenario LULC maps usually need to be made (for example with the
Scenario Generator, or from a land-use plan).

## Climate

| Input | Datasets | Notes |
|---|---|---|
| Precipitation | CHIRPS (50° S–50° N, ~5 km, daily/monthly), WorldClim (global, ~1 km, monthly climatology), CHELSA, ERA5-Land | Annual totals for Annual Water Yield and Stormwater; monthly for Seasonal Water Yield. |
| Reference evapotranspiration (ET0) | Global Aridity Index and PET database (CGIAR-CSI, ~1 km), FAO WaPOR (Africa / Near East), ERA5-Land | Monthly rasters for Seasonal Water Yield; annual for Annual Water Yield and Urban Cooling. |
| Rainfall erosivity (R) | Global Rainfall Erosivity (GloREDa, ESDAC/JRC) | Needs a request form; check units (MJ·mm/(ha·h·yr)) for SDR. |
| Air temperature | WorldClim, ERA5-Land, local weather stations | Urban Cooling `t_ref` and `uhi_max` are usually from stations or literature. |
| Rain events per month | Station records, or values derived from daily precipitation (CHIRPS) | Seasonal Water Yield climate zones table. |
| Wave and wind | WAVEWATCH III (pre-packaged for Coastal Vulnerability in the InVEST sample data), Global Wind Atlas | |

## Soils

| Input | Datasets | Notes |
|---|---|---|
| Soil erodibility (K) | Derived from SoilGrids or HWSD texture and organic carbon | SDR needs K in t·ha·h/(ha·MJ·mm). |
| Depth to root-restricting layer | SoilGrids, HWSD | Annual Water Yield. |
| Plant available water content | SoilGrids, HWSD | Annual Water Yield (fraction 0–1). |
| Hydrologic soil groups | HYSOGs250m (ORNL DAAC, global 250 m) | Seasonal Water Yield and Urban Flood Risk Mitigation (A–D). |

## People and the built environment

| Input | Datasets | Notes |
|---|---|---|
| Population | WorldPop (100 m), GHSL GHS-POP, LandScan (licence) | Urban Nature Access, Urban Mental Health, Coastal Vulnerability. Check the year and whether counts or densities. |
| Buildings, roads | OpenStreetMap, Overture Maps, Microsoft / Google building footprints, GHSL built-up | Urban Cooling, Urban Flood Risk Mitigation, Stormwater, Scenic Quality. |
| Administrative boundaries | GADM, geoBoundaries, national statistics offices | AOIs and summary units. Check licences (GADM is non-commercial). |
| Vegetation greenness (NDVI) | Sentinel-2, Landsat, MODIS | Urban Mental Health. |

## Coastal and marine

| Input | Datasets | Notes |
|---|---|---|
| Bathymetry | GEBCO (global ~450 m), national charts | Coastal Vulnerability, Wind and Wave Energy. |
| Landmass | OpenStreetMap land polygons, GSHHG | Coastal Vulnerability, Wind Energy. |
| Coastal habitats | Global Mangrove Watch, Allen Coral Atlas, UNEP-WCMC seagrass and saltmarsh | Coastal Vulnerability, Coastal Blue Carbon, HRA. |
| Sea level rise | IPCC AR6 projections (NASA sea level projection tool) | Coastal Vulnerability. |

## Agriculture and biodiversity

| Input | Datasets | Notes |
|---|---|---|
| Crop yields and climate bins | Included in the InVEST Crop Production sample data (Monfreda et al. / EarthStat based) | Crop Production models. |
| Fertilizer application | EarthStat, national statistics | NDR nutrient loads, Crop Production Regression. |
| Pollinator guilds | Literature for the region; InVEST sample tables as a template | Pollination. |
| Protected areas | WDPA (Protected Planet) | Habitat Quality access, AOIs. |

## Biophysical tables

Most tables come from the literature for the region, the InVEST User's
Guide, and the InVEST sample data (as templates only: values from the
sample area may not apply elsewhere). The NatCap Community Forum
(https://community.naturalcapitalalliance.org) has many threads on sources
of table values for particular regions.
