# coding=UTF-8
"""Run the @@MODEL_TITLE@@ InVEST model (@@MODEL_ID@@).

Generated: @@DATE@@
InVEST version: @@INVEST_VERSION@@ (the script refuses to run on any other
    version unless --allow-version-mismatch is given)
Runtime: @@RUNTIME@@
Data: @@DATA_SOURCE@@

Usage:
    python @@SCRIPT_NAME@@                  # validate, then run the model
    python @@SCRIPT_NAME@@ --validate-only  # only validate the inputs

Value markers in ARGS:
    # INFERRED: ...  matched from the data by file name/type, or a model
                     default; check it.
    # TODO(user): ... no value could be inferred; validation fails until it
                     is filled in.
    (no marker)      taken directly from the user or a datastack.

Unused files in the data directory: @@UNUSED_FILES@@
"""
import argparse
import importlib
import inspect
import logging
import os
import sys

import natcap.invest
import natcap.invest.utils

INVEST_VERSION = "@@INVEST_VERSION@@"
MODEL_ID = "@@MODEL_ID@@"
# Importable in every InVEST 3.x version (model packages re-export
# execute/validate/MODEL_SPEC).
MODEL_MODULE = "@@MODEL_MODULE@@"

# Paths are relative to this script's folder, so the script and its data
# can be moved together.
HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, r"@@DATA_DIR_REL@@")
WORKSPACE_DIR = os.path.join(HERE, r"@@WORKSPACE_DIR_REL@@")

ARGS = {
    "workspace_dir": WORKSPACE_DIR,
    "results_suffix": "",
    "n_workers": -1,
@@ARGS_BODY@@
}

LOGGER = logging.getLogger(os.path.splitext(os.path.basename(__file__))[0])


def configure_logging():
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter(
        fmt=natcap.invest.utils.LOG_FMT, datefmt='%m/%d/%Y %H:%M:%S '))
    logging.basicConfig(level=logging.INFO, handlers=[handler])


def check_version(allow_mismatch):
    installed = natcap.invest.__version__
    if installed == INVEST_VERSION:
        return
    message = (f"This script was written for InVEST {INVEST_VERSION}, but "
               f"InVEST {installed} is installed ({sys.executable}).")
    if allow_mismatch:
        LOGGER.warning(message + " Continuing because of "
                       "--allow-version-mismatch; args may not match.")
    else:
        sys.exit(message + " Use the matching environment, or pass "
                 "--allow-version-mismatch.")


def validate(model):
    """Return True if the model's own validation finds no problems."""
    missing = [key for key, value in ARGS.items() if value is None]
    if missing:
        LOGGER.error("These args still need values (TODO(user)): %s",
                     ", ".join(missing))
        return False
    try:
        warnings = model.validate(ARGS)
    except Exception:
        LOGGER.exception("Validation could not run on these args")
        return False
    for keys, message in warnings:
        LOGGER.error("Invalid %s: %s", ", ".join(keys), message)
    if not warnings:
        LOGGER.info("Validation passed.")
    return not warnings


def execute(model):
    """Run the model the way the `invest run` CLI does, where possible."""
    spec = getattr(model, "MODEL_SPEC", None)
    spec_execute = getattr(spec, "execute", None)
    if callable(spec_execute):
        # InVEST >= 3.17: writes the logfile and file_registry.json, and
        # (>= 3.18, for models with a reporter) the HTML report.
        kwargs = dict(create_logfile=True, generate_metadata=True,
                      save_file_registry=True)
        params = inspect.signature(spec_execute).parameters
        if "generate_report" in params:
            kwargs["generate_report"] = bool(getattr(spec, "reporter", ""))
        spec_execute(ARGS, **kwargs)
    else:
        # InVEST < 3.17: execute() alone writes no logfile, so wrap it.
        with natcap.invest.utils.prepare_workspace(
                ARGS["workspace_dir"], MODEL_ID, logging_level=logging.NOTSET):
            model.execute(ARGS)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--validate-only", action="store_true",
                        help="Validate the inputs and exit.")
    parser.add_argument("--allow-version-mismatch", action="store_true",
                        help="Run even if the installed InVEST version differs.")
    cli_args = parser.parse_args()

    configure_logging()
    check_version(cli_args.allow_version_mismatch)
    model = importlib.import_module(MODEL_MODULE)

    if not validate(model):
        return 1
    if cli_args.validate_only:
        return 0
    execute(model)
    LOGGER.info("Finished. Outputs are in %s", ARGS["workspace_dir"])
    return 0


if __name__ == "__main__":
    # Needed for n_workers > 0 on Windows/macOS and in frozen builds.
    import multiprocessing
    multiprocessing.freeze_support()
    sys.exit(main())
