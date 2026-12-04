---
name: invest-script
description: Generate a runnable, version-pinned Python script that executes a NatCap InVEST model on a directory of input data — mapping the files onto the model's args for that exact version, flagging inferred values, validating before running, and producing the same logfile/file registry/report as `invest run`. Use whenever someone wants a Python script (rather than a one-off CLI run) for an InVEST model, has a folder of inputs (sample data, a client dataset, an unpacked datastack) and wants code to run it, mentions natcap.invest, an args dict, execute(args), MODEL_SPEC, the Workbench's "Save to Python script" / `invest export-py`, or pins a version like 3.14.2. Trigger even when "script" isn't said — "give me Python to run carbon on this folder with InVEST 3.14" is this skill. For a recorded CLI run with results presented, use invest-run-model instead.
---

# Writing an InVEST run script

The args dict for an InVEST model depends on the version, and the file
names in a data folder rarely match the arg ids. So writing the script is
really two problems:

1. **Mapping:** which file or value goes in each arg.
2. **Version pinning:** the arg ids, the spec, and the entry points all
   differ between releases.

The code itself comes from a template.

## What you get out of this

A single self-contained `.py` file (from `assets/script_template.py`) that:
- runs with the InVEST version the user named, against the data they named,
  with no editing needed (except values flagged `TODO(user)`);
- uses paths relative to the script's own folder, so the script and its
  data can be moved together;
- creates its own workspace (default `<script folder>/<model_id>_workspace`);
- refuses to run on a different InVEST version, unless given
  `--allow-version-mismatch`;
- **validates before running**, and stops if validation fails.
  `--validate-only` only validates;
- writes the logfile, `file_registry.json`, and (on ≥ 3.18, for models
  with a reporter) the HTML report, like `invest run` does. A bare
  `execute(args)` script, like the Workbench and `invest export-py`
  produce, writes none of these on ≥ 3.17.

One script runs one model. For several models or scenarios, write one script
each, or see the `invest-marginal-value` skill for scenario comparisons.

## Inputs this skill needs

| Input | Required | If missing |
| --- | --- | --- |
| InVEST version | yes | Use the version of the runtime `invest-setup` set up. If none has been set up, **Ask**, offering the latest release. |
| Data directory | yes | **Ask**. If there's no data yet, offer the model's sample data or the `invest-locate-data` skill (as in `invest-run-model` Step 3). |
| Model | yes | Infer it (Step 2), and **Ask** if it's ambiguous. |
| Workspace dir | no | `<script folder>/<model_id>_workspace` |
| Script location | no | The current directory, named `run_<model_id>.py`. |

## Step 1: Pin the version

Get a real InVEST runtime at that version, so Steps 3–6 come from the
actual package rather than memory. Run the `invest-setup` skill for that
version (or reuse the runtime already set up in this session), and tell it
**the goal is a Python script**. A Workbench can't run Python, so it will
prefer an existing Python, a conda env, or Docker. Record the runtime's
Python interpreter path, and the exact `natcap.invest.__version__` (it goes
into `INVEST_VERSION` in the script).

If the user explicitly doesn't want anything installed, you can still write
the script from a spec read some other way (Step 3). But say that it's
unverified, and skip Step 6's validation.

Read `references/version-notes.md` for the version differences that affect
scripts.

## Step 2: Identify the model

In order:

1. **A datastack or logfile in the folder names the model outright.** Use
   it, and start the args from it:
   - `*.invs.json` / `*.invest.json`: `model_id` (≥ 3.16) or `model_name`
     (a module path, ≤ 3.15);
   - `InVEST-<model>-log-*.txt`: the `Arguments for InVEST <model_id> ...`
     header.

   Then skip to Step 3.
2. **NatCap sample data** is named after the model: the folder (`Carbon`,
   `SDR`, `ScenicQuality`, ...), and file names such as
   `carbon_pools_*.csv`, `biophysical_table*.csv`, or `threats*.csv`.
3. **Otherwise,** look at the kinds of input. A DEM plus watersheds could
   be SDR, NDR, or Seasonal Water Yield. A LULC plus a carbon pools table is
   Carbon. When several models fit, **Ask**. Don't guess.

Check the answer against `invest list` for this version, as in
`invest-run-model` Step 2, and use the canonical model id, not an alias.
Also find the module name (see the version notes): `MODEL_MODULE` should be
the import path that works in every version, such as `natcap.invest.carbon`.

## Step 3: Read the model spec for that version

```bash
<invest command> getspec --json <model_id> > spec.json
```

(`<python> -m natcap.invest getspec --json <model_id>` also works.)

`args` maps each input id to its `type` (`raster`, `vector`, `csv`,
`directory`, `number`, `ratio`, `percent`, `integer`, `boolean`,
`option_string`, `freestyle_string`, ...), its `required` value (`true`,
`false`, or a condition expression such as `"do_valuation"`), its `name`,
and its `about`. Options are under `options`, and table columns under
`columns`. Use the arg ids exactly as they appear here.

## Step 4: Map the directory onto the args dict

This is the core of the skill.

1. **Inventory the folder.** List the files. Inspect spatial files with the
   `gdal-inspect` skill (CRS, data type, and geometry type tell inputs
   apart), and read the header row of each CSV.
2. **Match on type first, then on name.** A raster can only fill a raster
   arg, and a CSV only a CSV arg. Among those that fit, match by file name
   against the arg's id and `name` (`dem`, `lulc`/`landcover`,
   `erosivity`, `watershed`, `biophysical`). For CSVs, the required
   `columns` are the strongest signal: a table with `lucode, usle_c,
   usle_p` is SDR's biophysical table. For rasters, check that
   `data_type: integer` inputs are integer rasters.
3. **Fill required and conditionally required args.** Evaluate each
   `required` condition against the values you've chosen, e.g. valuation
   inputs only if `do_valuation` is true.
4. **Find the args that can't be inferred,** such as calibration and
   threshold numbers (`threshold_flow_accumulation`, `k_param`, `sdr_max`,
   `ic_0_param`), scenario years, valuation prices and discount rates, and
   on/off choices like `calc_sequestration`:
   - if a datastack gave a value, use it;
   - if the spec or the User's Guide has a recommended default, use it,
     marked `# INFERRED: User's Guide default`;
   - otherwise, **Ask**. If the user wants the script anyway, write
     `None  # TODO(user): <what's needed, with units>`. The script refuses
     to run while any value is `None`.
5. **Mark every value** in the generated args:
   - `# INFERRED: from <file> (<why>)` on matches you made from names or
     types, and on defaults you chose;
   - `# TODO(user): ...` on values the user must supply;
   - no marker on values the user or a datastack gave you.
6. **List unclaimed files** (in the `Unused files` line of the docstring) so
   a reviewer can see what was left out, e.g. a future-scenario LULC.
7. **Confirm.** **Ask:** show the mapping as a short table (arg → file or
   value, with its marker) before writing the script.

Use real Python types: numbers, `True`/`False`, and strings for option
values. Write paths as `os.path.join(DATA_DIR, "<file>")`. Use an absolute
path only for data that can't be expressed relative to the script (e.g. on
another drive).

## Step 5: Emit the script

Copy `assets/script_template.py` and replace each `@@PLACEHOLDER@@` with
`str.replace` (not `str.format`, because the braces in the args dict would
break it). Check that no `@@` is left. The placeholders are:

| Placeholder | Value |
|---|---|
| `@@MODEL_TITLE@@`, `@@MODEL_ID@@` | From the spec / `invest list`. |
| `@@MODEL_MODULE@@` | e.g. `natcap.invest.carbon` (see the version notes). |
| `@@INVEST_VERSION@@` | The exact `natcap.invest.__version__` of the runtime. |
| `@@RUNTIME@@` | The interpreter or env path, or the Docker image *with digest*. |
| `@@DATA_SOURCE@@` | Where the data came from (folder, sample data URL, datastack). |
| `@@DATE@@`, `@@SCRIPT_NAME@@` | Today's date, and the script's file name. |
| `@@DATA_DIR_REL@@`, `@@WORKSPACE_DIR_REL@@` | Paths relative to the script's folder. |
| `@@ARGS_BODY@@` | The model-specific args lines, indented 4 spaces, each ending in a comma, with their markers. |
| `@@UNUSED_FILES@@` | A comma-separated list, or `none`. |

Everything else stays fixed: the version check, validation before
execution, the version-aware `execute()` that writes the logfile and file
registry, and `freeze_support()` for multiprocessing. Keep `n_workers` at
`-1` unless the user asks otherwise, as `invest-run-model` recommends for a
first run.

## Step 6: Check it before handing it over

The default is to check in this order, each step a little slower than the
last:

1. **No placeholders are left:** `grep -n "@@" run_<model_id>.py` finds
   nothing.
2. **Every path in the args exists.**
3. **The model's own validation passes:**
   `<python> run_<model_id>.py --validate-only` exits 0.

Report any `TODO(user)` values, which make step 3 fail by design. Don't
run the model itself unless the user asks, or the task was to run it. A
real run can take hours. If they do want it run, run the script (in the
background for long runs), then check its exit code and logfile, and present
the results as in `invest-run-model` Step 8.

Hand over the script's path, the mapping table, the list of `INFERRED` and
`TODO(user)` values, and the exact command to run it with the pinned
interpreter.

## Version gotchas

See `references/version-notes.md`. In short:
- the spec changed form (`ARGS_SPEC`, then the `MODEL_SPEC` dict, then the
  `ModelSpec` object);
- `MODEL_SPEC.execute` (≥ 3.17) is needed for the logfile and file registry;
- models moved into subpackages in 3.18, but the package imports still work;
- datastacks switched from `model_name` to `model_id` in 3.16;
- some args were renamed (for example, Carbon in 3.15 and Seasonal Water
  Yield in 3.17).
