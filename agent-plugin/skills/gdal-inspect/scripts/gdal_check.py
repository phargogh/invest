#!/usr/bin/env python3
"""Report what GDAL tooling is available, and how to get it if it isn't.

Run this once before inspecting spatial files. Several flags used by this skill are
version-gated, so knowing the version up front avoids confusing "unknown option" errors
that look like file problems.
"""

import glob
import os
import platform
import shutil
import subprocess
import sys

CORE = ["gdalinfo", "ogrinfo", "gdal_translate", "ogr2ogr"]
EXTRA = ["gdallocationinfo", "gdalsrsinfo", "gdaltransform", "gdalwarp",
         "gdalbuildvrt", "gdaladdo", "gdalmanage", "gdal"]

# Flags this skill uses that only exist from a given version onward.
VERSION_GATES = [
    ((3, 6), "gdalinfo -json includes STAC keys (proj:epsg)"),
    ((3, 7), "ogrinfo -json"),
    ((3, 9), "ogrinfo -limit / -extent3D, gdallocationinfo -E / -field_sep"),
    ((3, 10), "gdalinfo -nonodata / -nomask, gdallocationinfo -r"),
    ((3, 11), "unified 'gdal raster info' / 'gdal vector info' CLI"),
]


def run(cmd):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except (OSError, subprocess.SubprocessError):
        return 1, "", ""


def parse_version(text):
    """Pull (major, minor) out of a 'GDAL 3.8.4, released ...' banner."""
    for token in text.replace(",", " ").split():
        parts = token.split(".")
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            return int(parts[0]), int(parts[1])
    return None


def find_unused_installs():
    """Look for GDAL in common places even when it isn't on PATH."""
    if platform.system() == "Windows":
        home = os.path.expanduser("~")
        program_files = [os.environ.get(v) for v in
                         ("ProgramFiles", "ProgramFiles(x86)") if os.environ.get(v)]
        patterns = [
            r"C:\OSGeo4W\bin\gdalinfo.exe", r"C:\OSGeo4W64\bin\gdalinfo.exe",
            # conda/mamba put GDAL's executables in Library\bin on Windows.
            os.path.join(home, "*conda*", "Library", "bin", "gdalinfo.exe"),
            os.path.join(home, "*forge*", "Library", "bin", "gdalinfo.exe"),
            os.path.join(home, "*conda*", "envs", "*", "Library", "bin", "gdalinfo.exe"),
            os.path.join(home, "*forge*", "envs", "*", "Library", "bin", "gdalinfo.exe"),
            os.path.join(home, ".pixi", "envs", "*", "Library", "bin", "gdalinfo.exe"),
        ]
        for root in program_files:
            # QGIS bundles the GDAL utilities.
            patterns.append(os.path.join(root, "QGIS*", "bin", "gdalinfo.exe"))
    else:
        patterns = [
            "/opt/homebrew/bin/gdalinfo", "/usr/local/bin/gdalinfo",
            "/opt/local/bin/gdalinfo", "/usr/bin/gdalinfo",
            os.path.expanduser("~/*conda*/bin/gdalinfo"),
            os.path.expanduser("~/*forge*/bin/gdalinfo"),
            os.path.expanduser("~/*conda*/envs/*/bin/gdalinfo"),
            os.path.expanduser("~/*forge*/envs/*/bin/gdalinfo"),
            os.path.expanduser("~/micromamba/envs/*/bin/gdalinfo"),
            os.path.expanduser("~/.pixi/envs/*/bin/gdalinfo"),
            "/opt/homebrew/Caskroom/miniforge/base/bin/gdalinfo",
            "/opt/homebrew/Caskroom/miniforge/base/envs/*/bin/gdalinfo",
            "/opt/*conda*/envs/*/bin/gdalinfo",
            # QGIS bundles the GDAL utilities inside the app on macOS.
            "/Applications/QGIS*.app/Contents/MacOS/gdalinfo",
            "/Applications/QGIS*.app/Contents/MacOS/bin/gdalinfo",
        ]
    found = []
    for pat in patterns:
        found.extend(glob.glob(pat))
    return sorted(set(os.path.realpath(p) for p in found))


def install_help():
    system = platform.system()
    print("\nGDAL is not on PATH. Ways to install it:\n")
    if system == "Darwin":
        print("  Homebrew (simplest, gives you the CLI utilities):")
        print("      brew install gdal\n")
        print("  conda/mamba (best when you also want matching Python bindings):")
        print("      mamba create -n gdal -c conda-forge gdal")
        print("      mamba activate gdal\n")
        print("  Add to an existing environment instead:")
        print("      mamba install -n <env> -c conda-forge gdal")
    elif system == "Linux":
        print("  Debian/Ubuntu:   sudo apt-get install gdal-bin python3-gdal")
        print("  Fedora/RHEL:     sudo dnf install gdal gdal-python-tools")
        print("  conda/mamba:     mamba create -n gdal -c conda-forge gdal")
    else:
        print("  conda/mamba:     mamba create -n gdal -c conda-forge gdal")
        print("  Or the OSGeo4W installer: https://trac.osgeo.org/osgeo4w/")
    print("\nThis pulls in PROJ, GEOS and a sizeable dependency tree, and on a machine")
    print("with several environments it matters which one receives it. Confirm with the")
    print("user before installing rather than picking for them.")


def main():
    print("=" * 62)
    print("GDAL environment check")
    print("=" * 62)

    core_paths = {name: shutil.which(name) for name in CORE}
    have_core = all(core_paths.values())

    if not have_core:
        print("\nCore utilities: MISSING")
        for name, path in core_paths.items():
            print(f"  {'ok ' if path else 'no '} {name}")
        others = find_unused_installs()
        if others:
            print("\nFound GDAL installed but not on PATH:")
            for p in others:
                print(f"  {p}")
            print("\nEither add its directory to PATH, activate that environment, or call")
            print("the utilities by absolute path.")
        else:
            install_help()
    else:
        rc, out, _ = run(["gdalinfo", "--version"])
        version = parse_version(out) if rc == 0 else None
        print(f"\n{out or 'GDAL found (version unknown)'}")
        print(f"  gdalinfo: {core_paths['gdalinfo']}")

        dupes = [p for p in find_unused_installs()
                 if p != os.path.realpath(core_paths["gdalinfo"])]
        if dupes:
            print("\n  Note: other GDAL installs exist on this machine:")
            for p in dupes:
                print(f"    {p}")
            print("  Mixed installs are a common source of PROJ and driver errors.")

        print("\nUtilities on PATH:")
        available = [n for n in CORE + EXTRA if shutil.which(n)]
        missing = [n for n in CORE + EXTRA if not shutil.which(n)]
        print("  " + ", ".join(available))
        if missing:
            print("  missing: " + ", ".join(missing))

        if version:
            print(f"\nVersion-gated features (this build is {version[0]}.{version[1]}):")
            for gate, desc in VERSION_GATES:
                mark = "yes" if version >= gate else "no "
                print(f"  {mark}  {gate[0]}.{gate[1]}+  {desc}")

        rc, out, _ = run(["gdalinfo", "--formats"])
        n_raster = len(out.splitlines()) - 1 if rc == 0 else 0
        rc, out2, _ = run(["ogrinfo", "--formats"])
        n_vector = len(out2.splitlines()) - 1 if rc == 0 else 0
        print(f"\nDrivers: {max(n_raster, 0)} raster, {max(n_vector, 0)} vector")
        notable = {"Parquet": out2, "FileGDB": out2, "OpenFileGDB": out2,
                   "FlatGeobuf": out2, "netCDF": out, "HDF5": out, "COG": out}
        absent = [k for k, hay in notable.items() if k.lower() not in hay.lower()]
        if absent:
            print("  not in this build: " + ", ".join(absent))

    # Python bindings are a useful fallback and a version-mismatch tripwire.
    print("\nPython bindings:")
    for mod, attr in (("osgeo.gdal", "__version__"), ("rasterio", "__version__"),
                      ("fiona", "__version__"), ("pyproj", "__version__")):
        code = f"import {mod.split('.')[0]}; import {mod}; print({mod}.{attr})"
        rc, out, _ = run([sys.executable, "-c", code])
        print(f"  {'ok ' if rc == 0 else 'no '} {mod:<14} {out if rc == 0 else ''}")

    print()


if __name__ == "__main__":
    main()
