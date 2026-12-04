#!/usr/bin/env python3
"""Run one InVEST model over many jobs: sites, parameter sets, or both.

Uses only the Python standard library, so any Python 3.8+ can run it,
whatever InVEST runtime is in use (a Workbench executable, a conda env,
``python -m natcap.invest``, or Docker). InVEST itself is only ever called
through its command line.

Subcommands::

    plan          write one datastack per job, plus batch_config.json and
                  run_batch.sh, from a base datastack and a jobs table
    validate      validate every job (in parallel); runs nothing
    run           validate every selected job, then run them, P at a time
    status        summarize job statuses and suggest a parallel setting
    split-vector  split a vector into one file per feature, and write a
                  jobs table that uses them

The jobs table is a CSV with a ``job`` column (the job name, which is also
its folder name) and one column per arg that varies. Empty cells use the
base datastack's value. Columns starting with ``_`` are notes: they're
copied into the summary but never passed to InVEST. Relative paths in the
table are relative to the table's own folder.

Batch folder layout (all paths in batch_config.json are relative to it)::

    batch_config.json   what to run, how, and how many at once
    base_datastack.json the shared inputs (paths relative to this folder)
    jobs.csv            the jobs table (paths relative to this folder)
    invest_batch.py     a copy of this script
    run_batch.sh        runs the batch (run_batch.ps1 on Windows)
    environment.txt     the InVEST version
    batch_summary.csv   written by run/status
    <job>/              one InVEST workspace per job
        <model_id><suffix>_datastack.json
        batch_status.json, batch_console.txt, batch_validation.json
        ...model outputs

Exit codes: 0 success; 1 a job failed or the plan has problems;
2 validation failed (nothing was run); 130 interrupted.
"""
import argparse
import concurrent.futures
import csv
import datetime
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time

FORMAT_VERSION = 1
CONFIG_NAME = 'batch_config.json'
STATUS_NAME = 'batch_status.json'
CONSOLE_NAME = 'batch_console.txt'
VALIDATION_NAME = 'batch_validation.json'
SUMMARY_NAME = 'batch_summary.csv'
RESERVED_NAMES = {CONFIG_NAME, 'base_datastack.json', 'jobs.csv',
                  'invest_batch.py', 'run_batch.sh', 'run_batch.ps1',
                  'environment.txt', SUMMARY_NAME}
JOB_NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]*$')

# Spec types whose values are file or folder paths.
PATH_TYPES = {'raster', 'single_band_raster', 'vector', 'raster_or_vector',
              'csv', 'file', 'directory'}
NUMBER_TYPES = {'number', 'ratio', 'percent'}
# Args the batch sets itself; a jobs table may not set them.
BATCH_ARGS = {'workspace_dir', 'n_workers'}


class PlanError(Exception):
    """A problem with the inputs to ``plan`` or ``split-vector``."""


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _now():
    return datetime.datetime.now().isoformat(timespec='seconds')


def _abspath(path, base_dir):
    path = os.path.expandvars(os.path.expanduser(path))
    if not os.path.isabs(path):
        path = os.path.join(base_dir, path)
    return os.path.normpath(os.path.abspath(path))


MAX_UP_LEVELS = 4


def _relpath(path, start):
    """``path`` relative to ``start`` with forward slashes when it's nearby
    (at most MAX_UP_LEVELS "..", and not only sharing the filesystem root),
    otherwise absolute."""
    try:
        rel = os.path.relpath(path, start)
        common = os.path.commonpath([path, os.path.abspath(start)])
    except ValueError:  # different drives on Windows
        return path.replace(os.sep, '/')
    ups = 0
    for part in rel.split(os.sep):
        if part != os.pardir:
            break
        ups += 1
    if ups > MAX_UP_LEVELS or os.path.dirname(common) == common:
        return path.replace(os.sep, '/')
    return rel.replace(os.sep, '/')


def _read_json(path):
    with open(path, encoding='utf-8') as json_file:
        return json.load(json_file)


def _write_json(path, data):
    tmp_path = path + '.tmp'
    with open(tmp_path, 'w', encoding='utf-8') as json_file:
        json.dump(data, json_file, indent=4)
        json_file.write('\n')
    os.replace(tmp_path, path)


def _split_command(command):
    """Split an InVEST command string into a list of arguments."""
    return shlex.split(command, posix=(os.name != 'nt'))


def _total_ram_bytes():
    try:
        return os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES')
    except (AttributeError, ValueError, OSError):
        return None


def _format_command(command):
    if os.name == 'nt':
        return subprocess.list2cmdline(command)
    return ' '.join(shlex.quote(part) for part in command)


# ---------------------------------------------------------------------------
# Converting arg values with the model spec
# ---------------------------------------------------------------------------

def _option_keys(options):
    if isinstance(options, dict):
        return set(options)
    if isinstance(options, list):
        return {opt['key'] if isinstance(opt, dict) else opt
                for opt in options}
    return None


def convert_value(arg_id, value, arg_spec, base_dir, where):
    """Convert one arg value to the type the spec says it has.

    Strings from a CSV or an old datastack ("0.13", "true") become numbers
    and booleans, and paths become absolute (relative to ``base_dir``).
    Raises PlanError if the value doesn't fit the type.
    """
    arg_type = arg_spec.get('type') if arg_spec else None
    if value is None:
        return None
    if arg_type in PATH_TYPES:
        if not isinstance(value, str):
            raise PlanError(f'{where}: {arg_id} should be a path, got '
                            f'{value!r}')
        if value == '':
            return ''
        if '://' in value or value.startswith('/vsi'):
            return value
        path = _abspath(value, base_dir)
        if not os.path.exists(path):
            raise PlanError(f'{where}: {arg_id}: {path} does not exist')
        return path
    if arg_type in NUMBER_TYPES or arg_type == 'integer':
        if isinstance(value, bool):
            raise PlanError(f'{where}: {arg_id} should be a number, got '
                            f'{value!r}')
        if isinstance(value, str):
            if value.strip() == '':
                return None
            try:
                number = float(value)
            except ValueError:
                raise PlanError(f'{where}: {arg_id} should be a number, got '
                                f'{value!r}')
        else:
            number = value
        if arg_type == 'integer':
            if float(number) != int(number):
                raise PlanError(f'{where}: {arg_id} should be a whole number,'
                                f' got {value!r}')
            return int(number)
        return number
    if arg_type == 'boolean':
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in ('true', 'yes', '1'):
            return True
        if text in ('false', 'no', '0'):
            return False
        raise PlanError(f'{where}: {arg_id} should be true or false, got '
                        f'{value!r}')
    if arg_type == 'option_string':
        keys = _option_keys(arg_spec.get('options'))
        if keys and value not in keys:
            raise PlanError(f'{where}: {arg_id} must be one of '
                            f'{sorted(keys)}, got {value!r}')
        return value
    if arg_spec is None and isinstance(value, str) and value:
        # Not in the spec: resolve it only if it's an existing path.
        candidate = _abspath(value, base_dir)
        if os.path.exists(candidate):
            return candidate
    return value


def _args_for_datastack(args, spec_args, datastack_dir):
    """Write path args relative to ``datastack_dir``."""
    out = {}
    for arg_id, value in args.items():
        arg_type = spec_args.get(arg_id, {}).get('type')
        if (isinstance(value, str) and value and os.path.isabs(value) and
                (arg_type in PATH_TYPES or os.path.exists(value))):
            value = _relpath(value, datastack_dir)
        out[arg_id] = value
    return out


# ---------------------------------------------------------------------------
# Running the InVEST command line
# ---------------------------------------------------------------------------

def _to_runtime_path(path, config):
    """Map a host path to the path the InVEST command sees (Docker)."""
    mount = config.get('container_mount')
    if not mount:
        return path
    host = mount['host']
    rel = os.path.relpath(path, host)
    if rel.startswith('..'):
        raise ValueError(f'{path} is outside the container mount {host}')
    return mount['container'].rstrip('/') + '/' + rel.replace(os.sep, '/')


def _run_capture(command, timeout=600, cwd=None):
    proc = subprocess.run(command, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=timeout, cwd=cwd,
                          universal_newlines=True)
    return proc.returncode, proc.stdout, proc.stderr


def get_version(invest_cmd):
    code, out, err = _run_capture(invest_cmd + ['--version'], timeout=180)
    if code != 0:
        raise PlanError(f'"{_format_command(invest_cmd)} --version" failed '
                        f'with exit code {code}: {err.strip()[-500:]}')
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    return lines[-1] if lines else ''


def get_spec(invest_cmd, model_id):
    code, out, err = _run_capture(
        invest_cmd + ['getspec', '--json', model_id], timeout=300)
    if code != 0:
        raise PlanError(f'getspec failed for {model_id} with exit code '
                        f'{code}: {err.strip()[-500:]}')
    return json.loads(out[out.index('{'):])


# ---------------------------------------------------------------------------
# plan
# ---------------------------------------------------------------------------

def read_jobs_table(path, spec_args):
    """Read the jobs table. Returns (columns, rows), where rows are dicts."""
    with open(path, newline='', encoding='utf-8-sig') as table_file:
        reader = csv.DictReader(table_file)
        columns = [c.strip() for c in (reader.fieldnames or [])]
        reader.fieldnames = columns
        rows = [row for row in reader
                if any((v or '').strip() for v in row.values())]
    if 'job' not in columns:
        raise PlanError(f'{path}: the jobs table needs a "job" column')
    problems = []
    for column in columns:
        if column == 'job' or column.startswith('_'):
            continue
        if column in BATCH_ARGS:
            problems.append(
                f'{path}: column "{column}" is set by the batch itself '
                '(workspace_dir is the job folder; set n_workers with '
                '--n-workers)')
        elif column not in spec_args:
            problems.append(f'{path}: column "{column}" is not an arg of '
                            'this model (check the spec for its exact id)')
    seen = {}
    for number, row in enumerate(rows, start=2):
        name = (row.get('job') or '').strip()
        row['job'] = name
        if not JOB_NAME_RE.match(name):
            problems.append(
                f'{path} line {number}: job name {name!r} must start with a '
                'letter or digit and use only letters, digits, "_", "-" '
                'and "."')
        elif name in RESERVED_NAMES:
            problems.append(f'{path} line {number}: job name {name!r} is '
                            'reserved')
        elif name.lower() in seen:
            problems.append(f'{path} line {number}: job name {name!r} '
                            f'repeats line {seen[name.lower()]} (names are '
                            'compared ignoring case)')
        else:
            seen[name.lower()] = number
    if not rows:
        problems.append(f'{path}: the jobs table has no jobs')
    if problems:
        raise PlanError('\n'.join(problems))
    return columns, rows


def _check_mount(path, mount, where):
    if mount and os.path.relpath(path, mount['host']).startswith('..'):
        raise PlanError(f'{where}: {path} is outside the container mount '
                        f'{mount["host"]}, so the container can\'t read it')


def plan(options):
    invest_cmd = _split_command(options.invest_cmd)
    batch_dir = os.path.abspath(options.batch_dir)
    base_path = os.path.abspath(options.base)
    jobs_path = os.path.abspath(options.jobs)
    base = _read_json(base_path)
    model_id = options.model or base.get('model_id')
    if not model_id:
        raise PlanError(
            f'{base_path} has no "model_id" (older datastacks store a module '
            'path in "model_name"). Pass --model <model_id>.')
    if options.parallel < 1:
        raise PlanError('--parallel must be 1 or more')

    mount = None
    if options.container_mount:
        host, _, container = options.container_mount.rpartition(':')
        if not host or not container.startswith('/'):
            raise PlanError('--container-mount must look like '
                            '<host folder>:<container folder>, e.g. '
                            '"$PWD:/natcap"')
        mount = {'host': os.path.abspath(host), 'container': container}
        _check_mount(batch_dir, mount, 'batch folder')

    version = get_version(invest_cmd)
    spec = (_read_json(options.spec) if options.spec
            else get_spec(invest_cmd, model_id))
    if spec.get('model_id') and spec['model_id'] != model_id:
        raise PlanError(f'The spec is for {spec["model_id"]}, not '
                        f'{model_id}')
    spec_args = spec['args']

    # The shared args, with paths made absolute.
    base_dir = os.path.dirname(base_path)
    shared = {}
    notes = []
    for arg_id, value in base.get('args', {}).items():
        if arg_id in BATCH_ARGS:
            continue
        if arg_id not in spec_args:
            notes.append(f'base datastack arg "{arg_id}" is not in this '
                         'version\'s spec; dropped')
            continue
        shared[arg_id] = convert_value(arg_id, value, spec_args[arg_id],
                                       base_dir, 'base datastack')
    base_version = base.get('invest_version')
    if base_version and base_version != version:
        notes.append(f'base datastack was written by InVEST {base_version};'
                     f' this batch uses {version}')

    columns, rows = read_jobs_table(jobs_path, spec_args)
    varying = [c for c in columns if c != 'job' and not c.startswith('_')]
    note_columns = [c for c in columns if c.startswith('_')]
    jobs_dir = os.path.dirname(jobs_path)

    problems = []
    jobs = []
    for row in rows:
        name = row['job']
        args = dict(shared)
        for column in varying:
            cell = (row.get(column) or '').strip()
            if cell == '':
                continue
            try:
                args[column] = convert_value(column, cell, spec_args[column],
                                             jobs_dir, f'job {name}')
            except PlanError as error:
                problems.append(str(error))
        for arg_id, value in args.items():
            if (mount and isinstance(value, str) and os.path.isabs(value)
                    and spec_args.get(arg_id, {}).get('type') in PATH_TYPES):
                try:
                    _check_mount(value, mount, f'job {name}: {arg_id}')
                except PlanError as error:
                    problems.append(str(error))
        jobs.append({'name': name, 'args': args,
                     'notes': {c: row.get(c, '') for c in note_columns}})
    if problems:
        raise PlanError('\n'.join(problems))

    os.makedirs(batch_dir, exist_ok=True)
    suffix = shared.get('results_suffix') or ''
    datastack_name = f'{model_id}{suffix}_datastack.json'
    messages = []
    config_jobs = []
    for job in jobs:
        job_dir = os.path.join(batch_dir, job['name'])
        os.makedirs(job_dir, exist_ok=True)
        args = {'workspace_dir': '.'}
        args.update(_args_for_datastack(job['args'], spec_args, job_dir))
        args['n_workers'] = options.n_workers
        datastack = {'invest_version': version, 'model_id': model_id,
                     'args': args}
        datastack_path = os.path.join(job_dir, datastack_name)
        status_path = os.path.join(job_dir, STATUS_NAME)
        old = _read_json(datastack_path) if os.path.exists(
            datastack_path) else None
        if old != datastack:
            status = (_read_json(status_path) if os.path.exists(status_path)
                      else {})
            only_workers = old is not None and (
                {k: v for k, v in old.get('args', {}).items()
                 if k != 'n_workers'} ==
                {k: v for k, v in args.items() if k != 'n_workers'} and
                {k: v for k, v in old.items() if k != 'args'} ==
                {k: v for k, v in datastack.items() if k != 'args'})
            if only_workers and status.get('status') == 'succeeded':
                messages.append(f'{job["name"]}: already succeeded; kept its '
                                'datastack (only n_workers would change)')
            else:
                _write_json(datastack_path, datastack)
                if os.path.exists(status_path):
                    os.remove(status_path)
                    if status.get('status') == 'succeeded':
                        messages.append(f'{job["name"]}: inputs changed '
                                        'since it succeeded, so it will run '
                                        'again')
        config_jobs.append({
            'name': job['name'],
            'workspace': job['name'],
            'datastack': f'{job["name"]}/{datastack_name}',
            'notes': job['notes'],
        })

    existing = sorted(
        entry for entry in os.listdir(batch_dir)
        if os.path.isdir(os.path.join(batch_dir, entry)) and
        os.path.exists(os.path.join(batch_dir, entry, STATUS_NAME)) and
        entry not in {j['name'] for j in jobs})
    if existing:
        messages.append('job folders not in this jobs table (left alone): ' +
                        ', '.join(existing))

    # Portable copies of the base datastack and jobs table.
    base_copy = {'invest_version': version, 'model_id': model_id,
                 'args': _args_for_datastack(shared, spec_args, batch_dir)}
    if 'n_workers' in base.get('args', {}):
        base_copy['args']['n_workers'] = base['args']['n_workers']
    _write_json(os.path.join(batch_dir, 'base_datastack.json'), base_copy)
    table_rows = []
    for job, row in zip(jobs, rows):
        out_row = {'job': job['name']}
        for column in varying:
            cell = (row.get(column) or '').strip()
            value = job['args'].get(column) if cell else ''
            if (isinstance(value, str) and os.path.isabs(value) and
                    spec_args[column].get('type') in PATH_TYPES):
                value = _relpath(value, batch_dir)
            out_row[column] = value
        out_row.update(job['notes'])
        table_rows.append(out_row)
    table_path = os.path.join(batch_dir, 'jobs.csv')
    with open(table_path + '.tmp', 'w', newline='',
              encoding='utf-8') as table_file:
        writer = csv.DictWriter(table_file,
                                ['job'] + varying + note_columns)
        writer.writeheader()
        writer.writerows(table_rows)
    os.replace(table_path + '.tmp', table_path)

    script_copy = os.path.join(batch_dir, 'invest_batch.py')
    this_script = os.path.abspath(__file__)
    if os.path.normcase(this_script) != os.path.normcase(script_copy):
        shutil.copyfile(this_script, script_copy)

    config = {
        'batch_format': FORMAT_VERSION,
        'created': _now(),
        'model_id': model_id,
        'invest_version': version,
        'invest_cmd': invest_cmd,
        'container_mount': mount,
        'parallel': options.parallel,
        'n_workers': options.n_workers,
        'varying_args': varying,
        'base_datastack': 'base_datastack.json',
        'jobs_table': 'jobs.csv',
        'jobs': config_jobs,
    }
    _write_json(os.path.join(batch_dir, CONFIG_NAME), config)
    _write_run_script(batch_dir, config, options)
    with open(os.path.join(batch_dir, 'environment.txt'), 'w',
              encoding='utf-8') as env_file:
        env_file.write(f'InVEST command: {_format_command(invest_cmd)}\n'
                       f'InVEST version: {version}\n'
                       f'Batch runner Python: {sys.executable} '
                       f'({sys.version.split()[0]})\n')

    print(f'Planned {len(jobs)} {model_id} jobs in {batch_dir}')
    print(f'  InVEST {version}; varying: {", ".join(varying) or "(none)"}')
    print(f'  parallel={options.parallel}, n_workers={options.n_workers}')
    for line in notes + messages:
        print(f'  note: {line}')
    _print_machine()
    return 0


def _write_run_script(batch_dir, config, options):
    header = [
        f'InVEST batch: {config["model_id"]}, InVEST {config["invest_version"]}',
        f'Runtime: {_format_command(config["invest_cmd"])}',
        f'Jobs: {len(config["jobs"])} (see jobs.csv); varying: '
        f'{", ".join(config["varying_args"]) or "(none)"}',
        f'parallel={config["parallel"]}, n_workers={config["n_workers"]}',
        f'Planned: {config["created"]}',
        'Validates every selected job, then runs them. Extra arguments are '
        'passed on,',
        'e.g. --jobs <name>,<name> to run some jobs, --rerun to re-run '
        'succeeded ones.',
    ]
    if os.name == 'nt':
        path = os.path.join(batch_dir, 'run_batch.ps1')
        lines = [f'# {line}' for line in header] + [
            f'& "{sys.executable}" "$PSScriptRoot\\invest_batch.py" run '
            f'"$PSScriptRoot\\{CONFIG_NAME}" @args',
            'exit $LASTEXITCODE', '']
    else:
        path = os.path.join(batch_dir, 'run_batch.sh')
        lines = ['#!/bin/bash'] + [f'# {line}' for line in header] + [
            'cd "$(dirname "$0")" || exit 1',
            f'exec {shlex.quote(sys.executable)} invest_batch.py run '
            f'{CONFIG_NAME} "$@"', '']
    with open(path, 'w', encoding='utf-8', newline='\n') as script_file:
        script_file.write('\n'.join(lines))
    if os.name != 'nt':
        os.chmod(path, 0o755)


def _print_machine():
    ram = _total_ram_bytes()
    ram_text = f', {ram / 2**30:.1f} GiB RAM' if ram else ''
    print(f'  this machine: {os.cpu_count()} CPUs{ram_text}')


# ---------------------------------------------------------------------------
# validate / run / status
# ---------------------------------------------------------------------------

def load_config(path):
    path = os.path.abspath(path)
    config = _read_json(path)
    if config.get('batch_format') != FORMAT_VERSION:
        raise PlanError(f'{path} is not a batch config this script can read')
    config['_dir'] = os.path.dirname(path)
    for job in config['jobs']:
        job['_workspace'] = _abspath(job['workspace'], config['_dir'])
        job['_datastack'] = _abspath(job['datastack'], config['_dir'])
    return config


def select_jobs(config, names):
    if not names:
        return list(config['jobs'])
    wanted = [n.strip() for n in names.split(',') if n.strip()]
    by_name = {job['name']: job for job in config['jobs']}
    unknown = [n for n in wanted if n not in by_name]
    if unknown:
        raise PlanError(f'unknown job(s): {", ".join(unknown)}')
    return [by_name[n] for n in wanted]


def read_status(job):
    path = os.path.join(job['_workspace'], STATUS_NAME)
    if os.path.exists(path):
        try:
            return _read_json(path)
        except ValueError:
            pass
    return {'status': 'pending'}


def write_status(job, status):
    _write_json(os.path.join(job['_workspace'], STATUS_NAME), status)


def validate_one(config, job):
    """Run ``invest validate --json`` on one job's datastack.

    Returns (ok, messages).
    """
    command = config['invest_cmd'] + [
        'validate', '--json', _to_runtime_path(job['_datastack'], config)]
    try:
        code, out, err = _run_capture(command, timeout=1800,
                                      cwd=job['_workspace'])
    except subprocess.TimeoutExpired:
        return False, ['validation timed out after 30 minutes']
    record = {'command': command, 'exit_code': code, 'stdout': out,
              'stderr': err[-5000:], 'time': _now()}
    _write_json(os.path.join(job['_workspace'], VALIDATION_NAME), record)
    if code != 0:
        tail = (err.strip() or out.strip()).splitlines()[-3:]
        return False, [f'validate exited {code}: ' + ' / '.join(tail)]
    try:
        results = json.loads(out[out.index('{'):])['validation_results']
    except (ValueError, KeyError):
        if '"validation_results": []' in out:
            return True, []
        return False, ['could not read the validation output']
    messages = []
    for arg_ids, message in results:
        messages.append(f'{", ".join(arg_ids)}: {message}')
    return not results, messages


def validate_jobs(config, jobs):
    """Validate jobs in parallel. Returns {job name: (ok, messages)}."""
    if not jobs:
        return {}
    threads = max(1, min(len(jobs), os.cpu_count() or 1, 16))
    results = {}
    with concurrent.futures.ThreadPoolExecutor(threads) as executor:
        futures = {executor.submit(validate_one, config, job): job
                   for job in jobs}
        for future in concurrent.futures.as_completed(futures):
            job = futures[future]
            try:
                results[job['name']] = future.result()
            except Exception as error:  # e.g. the command doesn't exist
                results[job['name']] = (False, [f'{type(error).__name__}: '
                                                f'{error}'])
    return results


def report_validation(jobs, results):
    failed = [job for job in jobs if not results[job['name']][0]]
    print(f'Validation: {len(jobs) - len(failed)} of {len(jobs)} jobs '
          'passed')
    for job in failed:
        for message in results[job['name']][1] or ['(no message)']:
            print(f'  {job["name"]}: {message}')
    return failed


class Runner:
    """Runs jobs P at a time, and stops them all on an interrupt."""

    def __init__(self, config, stop_on_failure):
        self.config = config
        self.stop_on_failure = stop_on_failure
        self.stop = threading.Event()
        self.interrupted = False
        self.lock = threading.Lock()
        self.procs = {}

    def _launch(self, command, job, console):
        kwargs = {}
        if os.name == 'nt':
            kwargs['creationflags'] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs['start_new_session'] = True  # so the group can be killed
        proc = subprocess.Popen(command, stdout=console,
                                stderr=subprocess.STDOUT,
                                cwd=job['_workspace'], **kwargs)
        with self.lock:
            self.procs[job['name']] = proc
        return proc

    @staticmethod
    def _wait(proc):
        """Wait for ``proc``. Returns (exit code, peak memory in MiB)."""
        if hasattr(os, 'wait4'):
            while True:
                try:
                    _, wait_status, usage = os.wait4(proc.pid, 0)
                    break
                except InterruptedError:
                    continue
            if os.WIFSIGNALED(wait_status):
                code = -os.WTERMSIG(wait_status)
            else:
                code = os.WEXITSTATUS(wait_status)
            proc.returncode = code
            # ru_maxrss is in bytes on macOS and KiB on Linux.
            scale = 1 if sys.platform == 'darwin' else 1024
            return code, round(usage.ru_maxrss * scale / 2**20, 1)
        return proc.wait(), None

    def run_job(self, job):
        if self.stop.is_set():
            return 'skipped'
        config = self.config
        command = config['invest_cmd'] + [
            'run', config['model_id'],
            '-d', _to_runtime_path(job['_datastack'], config),
            '-w', _to_runtime_path(job['_workspace'], config)]
        start = time.time()
        status = {'status': 'running', 'started': _now(),
                  'command': command, 'n_workers': config['n_workers'],
                  'runner_pid': os.getpid()}
        write_status(job, status)
        console_path = os.path.join(job['_workspace'], CONSOLE_NAME)
        with open(console_path, 'w', encoding='utf-8') as console:
            try:
                proc = self._launch(command, job, console)
            except OSError as error:
                status.update(status='failed', exit_code=None,
                              finished=_now(), seconds=0,
                              error=f'could not start: {error}')
                write_status(job, status)
                return 'failed'
            code, peak = self._wait(proc)
        with self.lock:
            self.procs.pop(job['name'], None)
        seconds = round(time.time() - start, 1)
        if self.interrupted:
            result = 'interrupted'
        else:
            result = 'succeeded' if code == 0 else 'failed'
        status.update(status=result, exit_code=code, finished=_now(),
                      seconds=seconds, peak_memory_mib=peak)
        status.pop('runner_pid', None)
        if result == 'interrupted':
            status['error'] = 'stopped by an interrupt; run again to resume'
        elif result != 'succeeded':
            status['error'] = last_error(console_path)
        write_status(job, status)
        print(f'  {job["name"]}: {result} in {seconds:.1f} s'
              + (f' (exit code {code})' if code else ''), flush=True)
        if result == 'failed' and self.stop_on_failure:
            self.stop.set()
        return result

    def kill_all(self):
        self.interrupted = True
        self.stop.set()
        with self.lock:
            procs = list(self.procs.values())
        for proc in procs:
            self._signal(proc, terminate=True)
        deadline = time.time() + 15
        while time.time() < deadline:
            with self.lock:
                if not self.procs:
                    break
            time.sleep(0.2)
        with self.lock:
            left = list(self.procs.values())
        for proc in left:
            self._signal(proc, terminate=False)
        if os.name == 'nt':
            return
        # Each job runs in its own process group. Worker processes can
        # outlive the job's main process, so kill what's left of each group.
        deadline = time.time() + 5
        groups = [proc.pid for proc in procs]
        while groups and time.time() < deadline:
            groups = [g for g in groups if self._group_alive(g)]
            time.sleep(0.2)
        for group in groups:
            try:
                os.killpg(group, signal.SIGKILL)
            except OSError:
                pass

    @staticmethod
    def _group_alive(group):
        try:
            os.killpg(group, 0)
            return True
        except ProcessLookupError:
            return False
        except OSError:
            return True

    @staticmethod
    def _signal(proc, terminate):
        try:
            if os.name == 'nt':
                proc.terminate() if terminate else proc.kill()
            else:
                os.killpg(proc.pid,
                          signal.SIGTERM if terminate else signal.SIGKILL)
        except (OSError, ProcessLookupError):
            pass

    def run(self, jobs, parallel):
        results = {}
        executor = concurrent.futures.ThreadPoolExecutor(parallel)
        futures = {executor.submit(self.run_job, job): job for job in jobs}
        try:
            pending = set(futures)
            while pending:
                done, pending = concurrent.futures.wait(
                    pending, timeout=0.5,
                    return_when=concurrent.futures.FIRST_COMPLETED)
                for future in done:
                    results[futures[future]['name']] = future.result()
        except KeyboardInterrupt:
            print('\nInterrupted: stopping running jobs...', flush=True)
            self.kill_all()
            for future, job in futures.items():
                try:
                    results[job['name']] = future.result()
                except Exception:
                    results[job['name']] = 'interrupted'
        finally:
            executor.shutdown(wait=True)
        return results


def _raise_interrupt(signum, frame):
    raise KeyboardInterrupt


def last_error(console_path):
    """The most useful line from a job's console output."""
    try:
        with open(console_path, encoding='utf-8', errors='replace') as file:
            lines = [line.rstrip() for line in file if line.strip()]
    except OSError:
        return ''
    for line in reversed(lines):
        if ' ERROR ' in line or re.match(r'^\w*(Error|Exception)\b', line):
            return line[-400:]
    return lines[-1][-400:] if lines else ''


def _find_file(workspace, pattern, after=None):
    regex = re.compile(pattern)
    best = None
    try:
        entries = os.listdir(workspace)
    except OSError:
        return ''
    for entry in entries:
        if not regex.match(entry):
            continue
        path = os.path.join(workspace, entry)
        mtime = os.path.getmtime(path)
        if after is not None and mtime < after - 2:
            continue
        if best is None or mtime > best[0]:
            best = (mtime, path)
    return best[1] if best else ''


def write_summary(config, validation=None):
    """Write batch_summary.csv from every job's status. Returns the rows."""
    validation = validation or {}
    note_columns = []
    for job in config['jobs']:
        for column in job.get('notes', {}):
            if column not in note_columns:
                note_columns.append(column)
    rows = []
    for job in config['jobs']:
        status = read_status(job)
        name = job['name']
        state = status.get('status', 'pending')
        error = status.get('error', '')
        if name in validation and not validation[name][0]:
            state = 'invalid'
            error = ' | '.join(validation[name][1])
        started = None
        if status.get('started'):
            try:
                started = datetime.datetime.fromisoformat(
                    status['started']).timestamp()
            except ValueError:
                pass
        workspace = job['_workspace']
        suffix = ''
        try:
            suffix = _read_json(job['_datastack'])['args'].get(
                'results_suffix') or ''
        except (OSError, ValueError, KeyError):
            pass
        model_id = re.escape(config['model_id'])
        row = {
            'job': name,
            'status': state,
            'exit_code': status.get('exit_code', ''),
            'seconds': status.get('seconds', ''),
            'peak_memory_mib': status.get('peak_memory_mib', ''),
            'n_workers': status.get('n_workers', ''),
            'workspace': _relpath(workspace, config['_dir']),
            'logfile': _relpath(p, config['_dir']) if (p := _find_file(
                workspace, rf'^InVEST-{model_id}-log-.*\.txt$',
                started)) else '',
            'report': _relpath(p, config['_dir']) if (p := _find_file(
                workspace,
                rf'^{model_id}_report{re.escape(suffix)}\.html$',
                started)) and state == 'succeeded' else '',
            'error': error,
        }
        for column in note_columns:
            row[column] = job.get('notes', {}).get(column, '')
        rows.append(row)
    path = os.path.join(config['_dir'], SUMMARY_NAME)
    with open(path + '.tmp', 'w', newline='', encoding='utf-8') as file:
        writer = csv.DictWriter(file, list(rows[0]) if rows else ['job'])
        writer.writeheader()
        writer.writerows(rows)
    os.replace(path + '.tmp', path)
    return rows


def print_summary(config, rows):
    counts = {}
    for row in rows:
        counts[row['status']] = counts.get(row['status'], 0) + 1
    print('Status: ' + ', '.join(f'{n} {s}' for s, n in sorted(
        counts.items())))
    for row in rows:
        if row['status'] in ('failed', 'invalid', 'interrupted', 'running'):
            print(f'  {row["job"]}: {row["status"]}'
                  + (f': {row["error"]}' if row['error'] else ''))
    print(f'Summary: {os.path.join(config["_dir"], SUMMARY_NAME)}')
    suggest_parallel(config, rows)


def suggest_parallel(config, rows):
    """Suggest parallel and n_workers values from the peak memory so far."""
    cpus = os.cpu_count() or 1
    ram = _total_ram_bytes()
    remaining = sum(1 for r in rows if r['status'] != 'succeeded')
    peaks = [float(r['peak_memory_mib']) for r in rows
             if r['status'] == 'succeeded' and r['peak_memory_mib'] != '']
    if not remaining or not peaks:
        return
    peak = max(peaks)
    by_memory = max(1, int(0.75 * ram / (peak * 2**20))) if ram else cpus
    model_seconds = [s for s in (
        _model_elapsed(os.path.join(config['_dir'], r['logfile']))
        for r in rows if r['status'] == 'succeeded' and r['logfile'])
        if s is not None]
    longest = max(model_seconds) if model_seconds else None
    parallel = max(1, min(remaining, cpus, by_memory))
    # Starting n_workers processes costs seconds per run, so short models
    # are faster with -1; only spare CPUs for long ones.
    if (longest is not None and longest >= 60 and remaining < cpus and
            cpus // parallel >= 2):
        workers = cpus // parallel
    else:
        workers = -1
    print(f'Suggestion for the {remaining} remaining jobs: '
          f'--parallel {parallel} --n-workers {workers}')
    print(f'  {cpus} CPUs; the largest job so far peaked at {peak:.0f} MiB, '
          f'so {by_memory} at once fit in 75% of '
          + (f'{ram / 2**30:.0f} GiB RAM' if ram else 'RAM')
          + (f'; the longest model run took {longest:.0f} s'
             if longest is not None else ''))
    print('  Peak memory is per process: n_workers > 0 adds worker '
          'processes, each with its own memory. Re-plan with the new '
          'values to apply them.')


def _model_elapsed(logfile):
    """The model's own run time, from the last "Elapsed time" log line."""
    try:
        with open(logfile, encoding='utf-8', errors='replace') as file:
            matches = re.findall(
                r'Elapsed time: (?:(\d+)h )?(?:(\d+)m )?([0-9.]+)s',
                file.read())
    except OSError:
        return None
    if not matches:
        return None
    hours, minutes, seconds = matches[-1]
    return int(hours or 0) * 3600 + int(minutes or 0) * 60 + float(seconds)


def cmd_validate(options):
    config = load_config(options.config)
    jobs = select_jobs(config, options.jobs)
    results = validate_jobs(config, jobs)
    failed = report_validation(jobs, results)
    write_summary(config, results)
    return 2 if failed else 0


def cmd_run(options):
    config = load_config(options.config)
    jobs = select_jobs(config, options.jobs)
    parallel = config['parallel']
    if not options.rerun:
        done = [j for j in jobs if read_status(j).get('status') ==
                'succeeded']
        if done:
            print(f'Skipping {len(done)} job(s) that already succeeded '
                  '(use --rerun to run them again)')
        jobs = [j for j in jobs if j not in done]
    if not jobs:
        rows = write_summary(config)
        print_summary(config, rows)
        return 0

    # Validate before running: all selected jobs must pass.
    results = validate_jobs(config, jobs)
    failed = report_validation(jobs, results)
    if failed:
        for job in failed:
            status = read_status(job)
            status.update(status='invalid',
                          error=' | '.join(results[job['name']][1]),
                          validated=_now())
            write_status(job, status)
        rows = write_summary(config)
        print('Nothing was run: fix the invalid jobs (or leave them out '
              'with --jobs) and run again.')
        return 2

    print(f'Running {len(jobs)} job(s), {parallel} at a time, '
          f'n_workers={config["n_workers"]}', flush=True)
    if os.name != 'nt':
        signal.signal(signal.SIGTERM, _raise_interrupt)
    runner = Runner(config, options.stop_on_failure)
    start = time.time()
    outcomes = runner.run(jobs, parallel)
    wall = time.time() - start
    rows = write_summary(config)
    job_seconds = sum(float(r['seconds']) for r in rows
                      if r['job'] in outcomes and r['seconds'] != '')
    print(f'Finished in {wall:.1f} s wall clock '
          f'({job_seconds:.1f} s of job time)')
    print_summary(config, rows)
    if runner.interrupted:
        return 130
    return 0 if all(v == 'succeeded' for v in outcomes.values()) else 1


def cmd_status(options):
    config = load_config(options.config)
    rows = write_summary(config)
    print_summary(config, rows)
    return 0


# ---------------------------------------------------------------------------
# split-vector
# ---------------------------------------------------------------------------

def _gdal_tool(name):
    for folder in filter(None, [os.environ.get('GDAL_BIN')]):
        for candidate in (name, name + '.exe'):
            path = os.path.join(folder, candidate)
            if os.path.exists(path):
                return path
    path = shutil.which(name)
    if not path:
        raise PlanError(f'{name} not found. Put the GDAL tools on PATH or '
                        'set GDAL_BIN (see the gdal-inspect skill).')
    return path


def _safe_name(text):
    name = re.sub(r'[^A-Za-z0-9_.-]+', '_', str(text)).strip('_.-')
    if not name or not name[0].isalnum():
        name = 'f' + name
    return name


def split_vector(options):
    vector = os.path.abspath(options.vector)
    out_dir = os.path.abspath(options.out_dir)
    table = os.path.abspath(options.jobs_csv)
    if os.path.exists(table) and not options.overwrite:
        raise PlanError(f'{table} already exists (use --overwrite)')
    ogrinfo, ogr2ogr = _gdal_tool('ogrinfo'), _gdal_tool('ogr2ogr')
    command = [ogrinfo, '-ro', '-q', '-geom=NO']
    command += [vector, options.layer] if options.layer else ['-al', vector]
    code, out, err = _run_capture(command, timeout=1800)
    if code != 0:
        raise PlanError(f'ogrinfo failed: {err.strip()[-500:]}')
    features = []  # (layer, fid, {field: value})
    feature_re = re.compile(r'^OGRFeature\((.*)\):(-?\d+)$')
    field_re = re.compile(r'^  (.+?) \(([A-Za-z0-9]+(?:\([^)]*\))?)\) = (.*)$')
    for line in out.splitlines():
        match = feature_re.match(line)
        if match:
            features.append((match.group(1), int(match.group(2)), {}))
            continue
        match = field_re.match(line)
        if match and features:
            features[-1][2][match.group(1)] = match.group(3)
    layers = {layer for layer, _, _ in features}
    if not features:
        raise PlanError(f'{vector} has no features')
    if len(layers) > 1:
        raise PlanError(f'{vector} has several layers ({", ".join(sorted(layers))}); '
                        'choose one with --layer')
    layer = layers.pop()

    names = []
    for _, fid, fields in features:
        if options.field:
            if options.field not in fields:
                raise PlanError(f'field "{options.field}" not found; fields '
                                f'are {", ".join(fields)}')
            value = fields[options.field]
            if value == '(null)':
                raise PlanError(f'feature {fid} has no {options.field} value')
            names.append(_safe_name(f'{options.prefix}{value}'))
        else:
            names.append(_safe_name(f'{options.prefix or layer + "_"}{fid}'))
    lowered = [n.lower() for n in names]
    duplicates = sorted({n for n in names if lowered.count(n.lower()) > 1})
    if duplicates:
        raise PlanError('these job names repeat, so the field doesn\'t '
                        'identify features uniquely: ' +
                        ', '.join(duplicates[:10]) +
                        ' (omit --field to name jobs by feature id)')

    os.makedirs(out_dir, exist_ok=True)
    rows = []
    for (_, fid, fields), name in zip(features, names):
        target = os.path.join(out_dir, f'{name}.gpkg')
        code, _, err = _run_capture(
            [ogr2ogr, '-f', 'GPKG', '-overwrite', target, vector, layer,
             '-fid', str(fid), '-nln', layer], timeout=1800)
        if code != 0:
            raise PlanError(f'ogr2ogr failed for feature {fid}: '
                            f'{err.strip()[-500:]}')
        row = {'job': name,
               options.arg: _relpath(target, os.path.dirname(table)),
               '_source_fid': fid}
        if options.field:
            row[f'_{options.field}'] = fields[options.field]
        rows.append(row)
    with open(table, 'w', newline='', encoding='utf-8') as table_file:
        writer = csv.DictWriter(table_file, list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print(f'Wrote {len(rows)} single-feature files to {out_dir}')
    print(f'Wrote the jobs table {table} (arg: {options.arg})')
    return 0


# ---------------------------------------------------------------------------

def build_parser():
    parser = argparse.ArgumentParser(
        description=__doc__.split('\n\n')[0])
    sub = parser.add_subparsers(dest='command', required=True)

    p = sub.add_parser('plan', help='write the job datastacks and config')
    p.add_argument('--base', required=True,
                   help='datastack with the inputs shared by every job')
    p.add_argument('--jobs', required=True, help='jobs table (CSV)')
    p.add_argument('--batch-dir', required=True,
                   help='folder for the batch (created if needed)')
    p.add_argument('--invest-cmd', required=True,
                   help='the InVEST command, as one string, e.g. '
                   '"/path/to/invest" or "python -m natcap.invest"')
    p.add_argument('--model', help='model id (default: the base '
                   'datastack\'s model_id)')
    p.add_argument('--spec', help='spec JSON from `invest getspec --json` '
                   '(default: fetched with --invest-cmd)')
    p.add_argument('--parallel', type=int, default=1,
                   help='jobs to run at once (default 1)')
    p.add_argument('--n-workers', type=int, default=-1,
                   help='n_workers for every job (default -1)')
    p.add_argument('--container-mount',
                   help='for Docker: <host folder>:<container folder>, '
                   'matching the -v in --invest-cmd')
    p.set_defaults(func=plan)

    for name, func, text in (
            ('validate', cmd_validate, 'validate jobs; run nothing'),
            ('run', cmd_run, 'validate, then run jobs'),
            ('status', cmd_status, 'summarize job statuses')):
        p = sub.add_parser(name, help=text)
        p.add_argument('config', help=f'the batch\'s {CONFIG_NAME}')
        if name != 'status':
            p.add_argument('--jobs', help='comma-separated job names '
                           '(default: all)')
        if name == 'run':
            p.add_argument('--rerun', action='store_true',
                           help='also run jobs that already succeeded')
            p.add_argument('--stop-on-failure', action='store_true',
                           help='start no new jobs after one fails')
        p.set_defaults(func=func)

    p = sub.add_parser('split-vector',
                       help='one file per feature, plus a jobs table')
    p.add_argument('--vector', required=True)
    p.add_argument('--layer', help='layer name (default: the only layer)')
    p.add_argument('--field', help='field whose values name the jobs '
                   '(must be unique; default: the feature id)')
    p.add_argument('--prefix', default='', help='prefix for job names')
    p.add_argument('--arg', required=True,
                   help='the model arg the files go into, e.g. aoi_path')
    p.add_argument('--out-dir', required=True,
                   help='folder for the single-feature files')
    p.add_argument('--jobs-csv', required=True, help='jobs table to write')
    p.add_argument('--overwrite', action='store_true')
    p.set_defaults(func=split_vector)
    return parser


def main(argv=None):
    options = build_parser().parse_args(argv)
    try:
        return options.func(options)
    except PlanError as error:
        print(f'ERROR: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
