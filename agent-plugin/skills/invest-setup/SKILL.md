---
name: invest-setup
description: Find or install a working copy of NatCap InVEST so it can be scripted or run from the command line — reuse an installed InVEST Workbench, pull the ghcr.io/natcap/invest Docker image, or create a mamba/conda environment with natcap.invest. Use whenever a task needs a runnable `invest` command or `import natcap.invest` and one hasn't been set up yet in this session, or when someone asks to "install InVEST", "set up InVEST for scripting", "get InVEST <version> working", "use my workbench from the command line", or "make an InVEST environment". Other InVEST skills that need to run a model should use this first.
---

# Overview

The goal is a verified, reusable way to run InVEST at a version the user has
agreed to. Work through the steps in order and stop as soon as one gives a
working installation:

1. Look for installed InVEST Workbench apps.
2. Check whether `python3 -m natcap.invest` already works, then offer the
   user every existing install found.
3. If none is found or the user declines, ask which version they want.
4. Find which installers are present: Docker, mamba, conda.
5. Install with Docker (pull from `ghcr.io/natcap/invest`) or with
   mamba/conda (a new environment). Prefer mamba over conda.
6. Verify the install and report the exact command to use from then on.

**Success test:** `<invest command> list` prints the list of InVEST models
and exits with code 0. Note the spelling: it is the `list` *subcommand*, not
a `--list` flag. `invest --list` fails with
`unrecognized arguments: --list`.

Ask the user only at the decision points marked **Ask** below. Use your
question tool when there is one, and give each question enough context to
answer on its own.

# Step 1: Look for installed Workbenches

Each Workbench comes with a standalone `invest` executable. Its install
folder is named `InVEST <version> Workbench`, so the version is in the name
(for example `InVEST 3.21.0 Workbench`, or a dev build such as
`InVEST 3.20.3.dev34+g298547e97 Workbench`). The user may have several.

**macOS:** look in `/Applications` and `~/Applications`:

```bash
for d in /Applications ~/Applications; do
  ls -d "$d"/InVEST*Workbench.app 2>/dev/null
done
# executable: "<app>/Contents/Resources/invest/invest"
```

**Windows:** the NSIS installer puts per-user installs (the default) under
`%LOCALAPPDATA%\Programs` and all-users installs under Program Files. Check
all of them:

```powershell
$roots = @("$env:LOCALAPPDATA\Programs", $env:ProgramFiles, ${env:ProgramFiles(x86)}, $env:LOCALAPPDATA, $env:APPDATA) | Where-Object { $_ }
Get-ChildItem -Path $roots -Directory -Filter 'InVEST*Workbench' -ErrorAction SilentlyContinue | Select-Object -ExpandProperty FullName
# executable: "<dir>\resources\invest\invest.exe"
```

If you're in Git Bash or WSL on Windows, run the same search through
`powershell.exe -NoProfile -Command "..."`.

**Linux:** no Workbench installer exists for Linux, so skip this search.

For each one you find, confirm the executable exists and read its real
version with `"<exe>" --version`. The folder name normally matches, but trust
the `--version` output. Install paths contain spaces, so always quote them.

**Run every check in parallel, each with its own time limit.** Each
`--version` call starts a full frozen Python, which takes several seconds
(much longer on a first launch). Running them one after another wastes time
and lets one slow build block the rest. Start all the Workbench `--version`
checks **and** the Python checks from Step 2 at the same time, then collect
the results. Either send them as parallel tool calls in one turn, or start
background jobs in one script and wait for all of them. Give each check a
limit of about 60 seconds (120 seconds for the Python check).

macOS has no `timeout` command by default, but `perl` is always there:
`perl -e 'alarm shift; exec @ARGV' 60 <cmd> <args>` kills `<cmd>` after 60
seconds and exits with code 142. Run this with `bash`, because zsh aborts on
an unmatched glob:

```bash
shopt -s nullglob
out=$(mktemp -d)
i=0
for exe in /Applications/InVEST*Workbench.app/Contents/Resources/invest/invest \
           ~/Applications/InVEST*Workbench.app/Contents/Resources/invest/invest; do
  [ -x "$exe" ] || continue
  i=$((i+1))
  ( perl -e 'alarm shift; exec @ARGV' 60 "$exe" --version >"$out/wb$i.out" 2>/dev/null
    printf '%s\t%s\n' "$?" "$exe" >"$out/wb$i.status" ) &
done
( perl -e 'alarm shift; exec @ARGV' 120 python3 -m natcap.invest list >"$out/py.out" 2>&1
  echo "$?" >"$out/py.status" ) &
wait
for s in "$out"/wb*.status; do
  IFS=$'\t' read -r code exe <"$s"
  case "$code" in
    0)   echo "OK $(head -1 "${s%.status}.out")  $exe" ;;
    142) echo "TIMEOUT  $exe" ;;
    *)   echo "FAILED($code)  $exe" ;;
  esac
done
echo "python3 -m natcap.invest list: exit $(cat "$out/py.status")"
rm -rf "$out"
```

On Windows (PowerShell), start every process and then wait for them
together. `Wait-Process` with several processes and `-Timeout` waits up to
the limit in total, not once per process:

```powershell
$exes = Get-ChildItem -Path $roots -Directory -Filter 'InVEST*Workbench' -ErrorAction SilentlyContinue |
  ForEach-Object { Join-Path $_.FullName 'resources\invest\invest.exe' } | Where-Object { Test-Path $_ }
$checks = foreach ($exe in $exes) {
  $o = New-TemporaryFile
  [pscustomobject]@{ Exe = $exe; Out = $o
    P = Start-Process -FilePath $exe -ArgumentList '--version' -NoNewWindow -PassThru -RedirectStandardOutput $o }
}
# Also start the Python checks from Step 2 here, the same way: python3/python/py -3 with
# -m natcap.invest list.
$checks.P | Wait-Process -Timeout 60 -ErrorAction SilentlyContinue
foreach ($c in $checks) {
  if (-not $c.P.HasExited) { Stop-Process $c.P -Force; "TIMEOUT  $($c.Exe)" }
  elseif ($c.P.ExitCode -eq 0) { "OK $(Get-Content $c.Out -TotalCount 1)  $($c.Exe)" }
  else { "FAILED($($c.P.ExitCode))  $($c.Exe)" }
}
```

If a check times out, make sure its process has stopped, and leave that
install out of the offer. Mention it to the user ("`<path>` didn't respond
to `--version`, so I left it out"). The first run of a newly installed
Workbench can be slow (macOS Gatekeeper checks, and Matplotlib building its
font cache), so retry the timed-out installs once, in parallel, with a
longer limit (about 180 seconds) before leaving them out.

Don't ask the user anything yet. Once all the checks from Step 1 and Step 2
are back, offer every existing install in a single question.

# Step 2: Check for natcap.invest in an existing Python

The user may already have natcap.invest installed in their default Python.
Start this check at the same time as the Workbench checks in Step 1, not
after them (see the parallel scripts above). The check is:

```bash
python3 -m natcap.invest list; echo "exit: $?"
```

On Windows, `python3` is often missing or is the Microsoft Store stub (it
exits non-zero, or opens the Store, without running anything). So on
Windows, run `python3`, `python -m natcap.invest list`, and
`py -3 -m natcap.invest list` in parallel with each other and with the
Workbench checks, and use the first one that passes.

It counts as found only when it passes the success test: exit code 0 and
models listed. A `No module named natcap.invest` error means it isn't
installed there, which is a normal result. If it passes, record:

- the version: `python3 -m natcap.invest --version`
- the interpreter's absolute path: `python3 -c "import sys; print(sys.executable)"`.
  Use this path from now on, not the bare `python3`, so a later change to
  PATH or the active environment can't switch interpreters.
- what environment it is, if it's clear from the path (e.g. a conda env, a
  venv, Homebrew, system Python).

**Ask** (only if Step 1 or Step 2 found something): list every install
found, with its version and path. That means each Workbench and the Python
install. Ask whether to use one of them, and also offer "use a different
version". Put the newest release (not a `.dev` or `.post` build) first. If the user's
goal is a Python script, put the Python install first instead, since it's
the only option here that can `import natcap.invest`.

Mention the trade-offs when they matter:

- **Workbench:** it ships a frozen executable. It supports the full `invest`
  CLI (`run`, `validate`, `getspec`, `export-py`, ...), but it has **no
  Python interpreter** the user can `import natcap.invest` from. If the user
  wants to write Python scripts that import InVEST, recommend the existing
  Python install or a new conda environment instead (or Docker if the script
  uses nothing beyond natcap.invest and its dependencies).
- **Existing Python install:** this is the user's own environment. If the
  script needs extra packages, ask before installing anything into it, and
  offer a new environment (Step 5b) as the safer choice.

Then go to Step 6 with the command for the user's choice:

- Workbench: `INVEST_CMD="<path to the invest executable>"`
- Existing Python: `INVEST_CMD="<sys.executable path> -m natcap.invest"`.
  The Python interpreter is that same path.

If nothing was found, or the user chose "use a different version", go to
Step 3.

# Step 3: Choose a version

You get here when no existing install was found or the user declined the
ones that were. **Ask:** "Should a different InVEST version be used? If so, which
one?" Offer the latest release as the default option. If the user says no
and no existing install is in use, stop and say that InVEST was not set up.

To find the released versions:

- PyPI: `https://pypi.org/pypi/natcap.invest/json` (`.releases` keys), or
  `pip index versions natcap.invest`.
- conda-forge: `mamba search -c conda-forge natcap.invest`.
- Docker tags: see Step 5a.

Release versions look like `3.21.1`. Dev builds such as
`3.20.3.dev34+g298547e97` are not on PyPI, conda-forge, or the Docker
version tags. If the user needs a dev build, tell them it can only come from
a Workbench of that build or from installing the matching git commit with
pip. Confirm before doing either.

# Step 4: Find the installers

Check for all three, for example with `command -v docker mamba micromamba conda`
in POSIX shells or `Get-Command docker, mamba, conda` in PowerShell. `mamba`
and `conda` are often shell functions or aliases that only exist after the
user's shell init has run. If they aren't found, also try a login shell
(`zsh -lc 'type mamba conda'` / `bash -lc ...`) and the usual install
locations (`~/miniforge3`, `~/mambaforge`, `~/miniconda3`, `~/anaconda3`,
`~/micromamba`, `/opt/homebrew/bin`, `%USERPROFILE%\miniforge3`).
`micromamba` can stand in for `mamba`.

For Docker, `docker` being on PATH isn't enough. `docker info` must succeed,
which means the daemon is running. If it fails, ask the user to start Docker
Desktop, or fall back to mamba/conda.

First, work out whether the goal is to run a **Python script that needs
packages beyond natcap.invest and its own dependencies** (e.g. `geopandas`,
`xarray`, `seaborn`, `rasterstats`, a project's own modules). Check the
script's imports if there is one, or ask. If so, **prefer mamba/conda**:
the environment can hold the extra packages too, and the Docker image would
need a custom derived image or a per-run `pip install`.

Choosing:

- **Docker only** → Step 5a. If the script needs extra packages, tell the
  user they'll have to build a small image `FROM ghcr.io/natcap/invest:<version>`
  that installs them, or install Miniforge and use Step 5b instead. Ask which.
- **mamba/conda only** → Step 5b (mamba if present, otherwise conda).
- **Both, and the script needs extra packages** → Step 5b, without asking.
  Mention that Docker was also available.
- **Both, otherwise** → **Ask** which they prefer. Docker gives the
  officially built, reproducible runtime but needs file paths inside the
  container. A conda environment runs natively and is easier to script
  against local files.
- **Neither** → stop and tell the user. Suggest installing Miniforge
  (<https://conda-forge.org/download/>) or Docker Desktop. Don't install
  either one yourself unless the user directs you to do so.

# Step 5a: Docker

Images are published to `ghcr.io/natcap/invest`. Release versions are tags,
starting at `3.14.1` (e.g. `ghcr.io/natcap/invest:3.21.1`). To confirm a tag
exists without pulling:

```bash
TOKEN=$(curl -s "https://ghcr.io/token?scope=repository:natcap/invest:pull" | python3 -c 'import sys,json;print(json.load(sys.stdin)["token"])')
curl -s -H "Authorization: Bearer $TOKEN" "https://ghcr.io/v2/natcap/invest/tags/list?n=2000"
```

If the version has no image, tell the user and offer conda/mamba (if
present) or the nearest version that has an image.

Pull it (this takes a while; use a long timeout):

```bash
docker pull ghcr.io/natcap/invest:<version>
```

If the pull fails with `no matching manifest` on Apple Silicon, retry with
`--platform linux/amd64`, and use that same flag on every `docker run`.

The command to use from then on mounts the working directory at `/natcap`:

```bash
INVEST_CMD='docker run --rm -v "$PWD":/natcap -w /natcap ghcr.io/natcap/invest:<version> invest'
# Python: docker run --rm -v "$PWD":/natcap -w /natcap ghcr.io/natcap/invest:<version> python3 script.py
```

In `cmd.exe` use `%CD%`, and in PowerShell use `${PWD}`, in place of
`$PWD`. Inside the container, paths must be relative to the mounted folder
(or start with `/natcap/...`). Host paths like `/Users/...` or `C:\...`
won't exist there.

For reproducibility, record the image digest
(`docker inspect --format '{{index .RepoDigests 0}}' ghcr.io/natcap/invest:<version>`)
in the final report.

# Step 5b: mamba / conda

**Ask:** where the environment should go. The default is
`<current working directory>/InVEST-<version>-env`. If that path already
exists, look at what's there and ask before reusing or replacing it. Never
delete an existing directory without a yes.

Create the environment from conda-forge as a prefix env. Let the solver pick
a compatible Python version, because older InVEST releases don't support the
newest Python.

```bash
mamba create -y -p "<prefix>" -c conda-forge --override-channels "natcap.invest==<version>"
```

(Use `conda` in place of `mamba` if mamba isn't present. Use a long timeout;
solving and downloading can take several minutes.)

If conda-forge doesn't have that version (but PyPI does), or the solve fails, create the
environment with conda-forge's binary dependencies and install InVEST from
PyPI:

```bash
mamba create -y -p "<prefix>" -c conda-forge --override-channels python=3.12 gdal pip
mamba run -p "<prefix>" python -m pip install "natcap.invest==<version>"
```

If pip then tries to compile from source and fails, lower the Python pin
(e.g. 3.11 or 3.10) to one the release has wheels for and try again.

The command to use from then on is the environment's own executable, called
by absolute path, so no activation is needed:

- macOS/Linux: `INVEST_CMD="<prefix>/bin/invest"`, Python `"<prefix>/bin/python"`
- Windows: `INVEST_CMD="<prefix>\Scripts\invest.exe"`, Python `"<prefix>\python.exe"`

(`mamba run -p "<prefix>" invest` also works.)

If the user's script needs extra packages, install them into the same
environment, from conda-forge where possible
(`mamba install -y -p "<prefix>" -c conda-forge <pkgs>`, or add them to the
`mamba create` command above). Use pip only for packages conda-forge doesn't
have. Then confirm the script's imports work with
`"<python>" -c "import <each top-level module>"`.

conda-forge doesn't carry every release (some patch releases are only on
PyPI), so the pip fallback above is normal, not a sign of a problem.

# Step 6: Verify

Run the success test and check **both** the output and the exit code:

```bash
$INVEST_CMD list; echo "exit: $?"      # POSIX
& $INVEST_CMD list; "exit: $LASTEXITCODE"   # PowerShell
```

It passes only when the exit code is 0 *and* the output lists models (lines
such as `carbon`, `sdr`, `habitat_quality`, ...). Warnings on stderr
(GDAL `FutureWarning`s, "Matplotlib is building the font cache") are normal
and don't mean failure. Also run `$INVEST_CMD --version` and confirm it
matches the version the user chose. If the user will import InVEST in
Python, also check
`<python> -c "import natcap.invest; print(natcap.invest.__version__)"`.

If verification fails, read the error and fix it (common causes: wrong path
or missing quotes, a Docker volume path problem, a conda env that solved to an
incompatible GDAL). Then verify again. On macOS, if Gatekeeper blocks a
Workbench's `invest`, ask the user to open the Workbench app once (or approve
it under System Settings → Privacy & Security). Don't strip quarantine
attributes yourself. Never report success until the test passes.

# Report

Finish with a short summary:

- InVEST version, and the source (Workbench, Docker image + digest, or
  conda env path).
- The exact `invest` command to use, and the Python interpreter command if
  there is one.
- Proof of verification: the exit code and the first few model names from
  `invest list`.
- Caveats that matter for what comes next (Docker path mapping; Workbench
  has no importable Python).

Use that command for every later InVEST step in the session. If another
skill (such as `invest-script`) needs a runtime, pass it this command rather
than setting InVEST up again.
