# Worked example: Carbon (Direct, same-inputs)

The placeholder bodies for `assets/gee_model_template.py`, for the Carbon
sample data on InVEST 3.20.  It shows the comment conventions.  Valuation
is left out for brevity.  A real port includes it, mirroring
`carbon.py:_calculate_valuation_constant`.

`@@APPROACH@@` → `Direct`
`@@MODE@@` → `same-inputs`
`@@DEVIATIONS@@` →

```
- Unmapped LULC codes are masked instead of raising (InVEST raises).
```

`@@PARAMS_BODY@@`:

```python
    "carbon_pools_path": os.path.join(HERE, "data", "carbon_pools_samp.csv"),
    "calc_sequestration": True,
```

`@@REFERENCE_GRIDS_BODY@@`:

```python
    "c_storage_bas": "carbon_workspace/c_storage_bas.tif",
    "c_storage_alt": "carbon_workspace/c_storage_alt.tif",
    "c_change_bas_alt": "carbon_workspace/c_change_bas_alt.tif",
```

`@@INPUTS_BODY@@`:

```python
    import csv
    with open(PARAMS["carbon_pools_path"], newline="") as table_file:
        # MIRRORS: MODEL_SPEC carbon_pools_path (index lucode, lower-cased cols)
        pools = {int(row["lucode"]): {k.lower(): v for k, v in row.items()}
                 for row in csv.DictReader(table_file)}
    return {
        # ASSUMES: InVEST input `lulc_bas_path` (lulc_samp_cur.tif) uploaded
        # unchanged via invest-upload-gee (MODE pyramids); nodata -> mask.
        "lulc_bas": ee.Image("projects/<p>/assets/invest/carbon_inputs/lulc_bas"),
        # ASSUMES: InVEST input `lulc_alt_path` (lulc_samp_fut.tif), same grid
        # as lulc_bas (InVEST requires identical size and pixel size).
        "lulc_alt": ee.Image("projects/<p>/assets/invest/carbon_inputs/lulc_alt"),
        "pools": pools,
    }
```

`@@MODEL_BODY@@`:

```python
    pools = inputs["pools"]
    grid = inputs["lulc_bas"].projection()  # model grid = LULC grid

    def carbon_storage(lulc):
        # MIRRORS: carbon.py:_generate_carbon_map (x4 pools) + sum_op.
        # Units: Mg C / ha (MODEL_SPEC c_storage_* units), not Mg per pixel.
        total = ee.Image.constant(0)
        for pool in ("c_above", "c_below", "c_soil", "c_dead"):
            total = total.add(remap_table(lulc, pools, pool))
        return total.rename("c_storage").reproject(grid)

    check_unmapped(inputs["lulc_bas"], pools,
                   inputs["lulc_bas"].geometry(), grid.nominalScale())
    outputs = {"c_storage_bas": carbon_storage(inputs["lulc_bas"])}
    if PARAMS["calc_sequestration"]:
        outputs["c_storage_alt"] = carbon_storage(inputs["lulc_alt"])
        # MIRRORS: carbon.py execute(): numpy.subtract(alt, bas)
        outputs["c_change_bas_alt"] = (
            outputs["c_storage_alt"].subtract(outputs["c_storage_bas"])
            .rename("c_change_bas_alt"))
    return outputs
```

`comparison.json`:

```json
{
  "model_id": "carbon",
  "invest_version": "3.20.3",
  "gee_script": "gee_carbon.py",
  "pairs": [
    {"name": "c_storage_bas", "kind": "continuous",
     "invest": "carbon_workspace/c_storage_bas.tif",
     "gee": "gee_outputs/c_storage_bas.tif",
     "rel_tol": 1e-5, "abs_tol": 1e-4, "min_fraction_within": 0.999},
    {"name": "c_change_bas_alt", "kind": "continuous",
     "invest": "carbon_workspace/c_change_bas_alt.tif",
     "gee": "gee_outputs/c_change_bas_alt.tif",
     "rel_tol": 1e-5, "abs_tol": 1e-4, "min_fraction_within": 0.999}
  ]
}
```

A native-data variant would swap `lulc_bas` for a catalog LULC, with its
`ASSUMES` comment and a class crosswalk to the pools table's lucodes.
Expect to compare only the totals (`sum_relative_difference`), with a
tolerance chosen and justified in the README.
