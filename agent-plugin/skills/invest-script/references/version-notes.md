# InVEST version notes for scripts

These are the version differences that change how a script must be
written. They were checked against the release tags in the natcap/invest
repository. The installed version's own spec
(`invest getspec --json <model_id>`) is always the authority, so when a
detail matters, check it there rather than relying on this table.

## Model spec and entry points

| Versions | Spec object | How to run a model from Python |
|---|---|---|
| ≤ 3.12 | `ARGS_SPEC` (dict) | `module.execute(args)`, which writes no logfile. Wrap it in `utils.prepare_workspace(workspace, name)` for one. |
| 3.13 – 3.15 | `MODEL_SPEC` (dict, with an `args` key) | Same as above. |
| 3.16 | `MODEL_SPEC` (object built by `spec.build_model_spec`) | Same as above. `natcap.invest.models` (`model_id_to_pyname`, `model_id_to_spec`) is new. |
| ≥ 3.17 | `MODEL_SPEC` (`spec.ModelSpec` object) | `MODEL_SPEC.execute(args, create_logfile=True, generate_metadata=True, save_file_registry=True)` matches `invest run` (logfile, metadata, `file_registry.json`). `module.execute(args)` still works, but writes none of those. |
| ≥ 3.18 | same | `MODEL_SPEC.execute(..., generate_report=True)` also writes `<model_id>_report<suffix>.html` for models whose `MODEL_SPEC.reporter` is set. |

The template (`assets/script_template.py`) detects which of these applies
at run time, so one script body works across versions.

`invest getspec --json <model_id>` exists in every version from 3.9 on.
Its output always has an `args` mapping of input id → details (`type`,
`required`, `name`, `about`, ...). That's the easiest way to read the spec,
whatever the version.

## Module paths

From 3.18, models live in subpackages (`natcap.invest.carbon.carbon`,
`natcap.invest.sdr.sdr`, ...). Each package re-exports `execute`,
`validate`, and `MODEL_SPEC`, so `import natcap.invest.<model_id-ish>`
(e.g. `natcap.invest.carbon`, `natcap.invest.sdr`) works in every version.
To get the exact module name:

- ≥ 3.16: `natcap.invest.models.model_id_to_pyname[model_id]`
- 3.11 – 3.15: `natcap.invest.model_metadata.MODEL_METADATA[model_id].pyname`
- ≤ 3.10: `natcap.invest.MODEL_METADATA[model_id].pyname`

`validate(args)` returns a list of `([arg ids], message)` pairs. It has the
same shape in every 3.x version, and an empty list means valid.

## Datastack files

- ≤ 3.15 writes `"model_name": "<python module>"` (e.g.
  `natcap.invest.carbon`).
- ≥ 3.16 writes `"model_id": "<model id>"` (e.g. `carbon`), and still reads
  the old form.
- Old datastacks often store numbers and booleans as strings (`"0.13"`,
  `"true"`). Write real numbers and booleans in a script's args.

## Input (args) changes that break old scripts

These come from comparing each model's args between 3.14.0 and 3.21.0. A
script written for the older version fails validation on the newer one (or
silently loses an option):

| Model | Version | Change |
|---|---|---|
| Carbon | 3.15.0 | `lulc_cur_path` → `lulc_bas_path`, `lulc_cur_year` → `lulc_bas_year`, `lulc_fut_path` → `lulc_alt_path`, `lulc_fut_year` → `lulc_alt_year`. The REDD scenario (`do_redd`, `lulc_redd_path`) was removed. |
| Seasonal Water Yield | 3.17.0 | `precip_dir` / `et0_dir` (folders of monthly rasters) → `precip_raster_table` / `et0_raster_table` (CSV tables listing the monthly rasters). |
| SDR, NDR | 3.15.0 | Optional `flow_dir_algorithm` added (options `D8` and `MFD`). Earlier versions always used MFD routing. |
| NDR | 3.15.0 | Optional `runoff_proxy_av` added. |

Habitat Quality, Annual Water Yield, Urban Cooling, Pollination, and Urban
Flood Risk Mitigation args were unchanged between 3.14.0 and 3.21.0. Models
not listed here weren't compared. For any other pair of versions, compare
the two versions' `getspec --json` args.

Output file names also change between versions (for example, NDR's
`n_export.tif` became `n_total_export.tif`, and Urban Nature Access outputs
gained `percapita`). Scripts that post-process outputs should look them up in
`file_registry.json` (≥ 3.17) rather than hard-coding file names. HISTORY.rst
lists the renames.

## Command line

- `invest run <model> -d <datastack> -w <workspace>` runs without a GUI.
  Older versions needed `-l` / `--headless`, and newer ones still accept it
  with a deprecation warning.
- `invest validate --json <datastack>` exits 0 even when inputs are invalid.
  Check that `validation_results` is empty.
- `invest export-py <model_id>` (≥ 3.9.1) writes the same kind of script as
  the Workbench's "Save to Python script": a bare `module.execute(args)`, with
  no validation, no version check, and (on ≥ 3.17) no logfile.
