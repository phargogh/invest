#!/usr/bin/env python3
"""Compact summary of raster and vector spatial files, via the GDAL/OGR utilities.

Auto-detects whether each path is a raster or a vector, prints the facts that usually
matter, and stays quiet about the ones that usually don't. Given more than one path it
also compares CRS and extents, which answers most "why don't these line up?" questions.

    python3 inspect_spatial.py dem.tif
    python3 inspect_spatial.py --stats dem.tif
    python3 inspect_spatial.py --features 5 parcels.gpkg
    python3 inspect_spatial.py dem.tif watersheds.shp        # comparison mode
    python3 inspect_spatial.py --json dem.tif                # raw gdalinfo/ogrinfo JSON

Reading never writes: statistics run with GDAL_PAM_ENABLED=NO so no .aux.xml sidecars
are left behind.

If GDAL is installed but not on PATH, point at it with GDAL_BIN=/path/to/env/bin or
--gdal-bin. Run gdal_check.py first if you are unsure.
"""

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile

GDAL_BIN = os.environ.get("GDAL_BIN", "")


def tool(name):
    """Resolve a GDAL utility, honoring GDAL_BIN for installs that aren't on PATH."""
    if GDAL_BIN:
        # On Windows the utilities have an .exe suffix.
        for candidate_name in (name, name + ".exe"):
            candidate = os.path.join(GDAL_BIN, candidate_name)
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
    return shutil.which(name)


def run(args, timeout=300):
    exe = tool(args[0])
    if not exe:
        return 127, "", f"{args[0]} not found"
    try:
        p = subprocess.run([exe] + args[1:], capture_output=True, text=True,
                           timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 1, "", f"{args[0]} timed out after {timeout}s"
    except OSError as exc:
        return 1, "", str(exc)


# --------------------------------------------------------------------------- CRS

def crs_info(wkt):
    """Extract name, EPSG code, geographic/projected, and units from a WKT string."""
    out = {"name": None, "code": None, "kind": "unknown", "units": None, "wkt": wkt}
    if not wkt:
        return out

    m = re.match(r'\s*(\w+)\s*\[\s*"([^"]*)"', wkt)
    if m:
        keyword, out["name"] = m.group(1).upper(), m.group(2)
        if keyword.startswith(("GEOGCRS", "GEOGCS", "GEODCRS", "GEOCCS")):
            out["kind"] = "geographic"
        elif keyword.startswith(("PROJCRS", "PROJCS")):
            out["kind"] = "projected"
        elif keyword.startswith(("COMPOUNDCRS", "COMPD_CS")):
            out["kind"] = "compound"

    # The authority code for the CRS as a whole is the last ID/AUTHORITY in the string;
    # earlier ones belong to nested datum, ellipsoid and unit definitions.
    ids = re.findall(r'(?:ID|AUTHORITY)\s*\[\s*"EPSG"\s*,\s*"?(\d+)"?\s*\]', wkt)
    if ids:
        out["code"] = ids[-1]

    if out["kind"] == "geographic":
        out["units"] = "degrees"
    else:
        units = re.findall(r'(?:LENGTHUNIT|UNIT)\s*\[\s*"([^"]+)"', wkt)
        length = [u for u in units if u.lower() not in ("degree", "radian", "grad",
                                                        "arc-second", "unity")]
        if length:
            out["units"] = length[-1]
    return out


def crs_label(info):
    if not info or not info.get("name"):
        return "NONE — file carries no coordinate reference system"
    label = info["name"]
    if info.get("code"):
        label += f" (EPSG:{info['code']})"
    bits = [b for b in (info.get("kind") if info.get("kind") != "unknown" else None,
                        info.get("units")) if b]
    if bits:
        label += " — " + ", ".join(bits)
    return label


def to_wgs84_bbox(bbox, wkt):
    """Reproject a (minx, miny, maxx, maxy) bbox to lon/lat using gdaltransform."""
    if not bbox or not wkt:
        return None
    info = crs_info(wkt)
    if info["kind"] == "geographic":
        return bbox

    minx, miny, maxx, maxy = bbox
    corners = [(minx, miny), (minx, maxy), (maxx, miny), (maxx, maxy)]
    prj = None
    try:
        if info.get("code"):
            src = f"EPSG:{info['code']}"
        else:
            fd, prj = tempfile.mkstemp(suffix=".prj")
            with os.fdopen(fd, "w") as fh:
                fh.write(wkt)
            src = prj
        stdin = "\n".join(f"{x} {y}" for x, y in corners) + "\n"
        exe = tool("gdaltransform")
        if not exe:
            return None
        p = subprocess.run([exe, "-s_srs", src, "-t_srs", "EPSG:4326"],
                           input=stdin, capture_output=True, text=True, timeout=60)
        if p.returncode != 0:
            return None
        pts = []
        for line in p.stdout.strip().splitlines():
            parts = line.split()
            if len(parts) >= 2:
                try:
                    pts.append((float(parts[0]), float(parts[1])))
                except ValueError:
                    pass
        if not pts:
            return None
        return (min(p[0] for p in pts), min(p[1] for p in pts),
                max(p[0] for p in pts), max(p[1] for p in pts))
    except (OSError, subprocess.SubprocessError):
        return None
    finally:
        if prj and os.path.exists(prj):
            os.unlink(prj)


def fmt_coord(v, units):
    if v is None:
        return "?"
    if units == "degrees":
        return f"{v:.6f}"
    return f"{v:,.2f}" if abs(v) >= 1 else f"{v:.6g}"


def fmt_res(v):
    if v is None:
        return "?"
    a = abs(v)
    if a == 0:
        return "0"
    if a >= 1:
        return f"{a:,.4g}"
    return f"{a:.9g}"


# ------------------------------------------------------------------------ probing

def probe(path, want_stats=None):
    """Return (kind, payload). kind is 'raster', 'vector', 'vector-text' or 'error'."""
    rargs = ["gdalinfo", "-json", path]
    if want_stats == "exact":
        rargs.insert(1, "-stats")
    elif want_stats == "approx":
        rargs.insert(1, "-approx_stats")
    env_note = ["--config", "GDAL_PAM_ENABLED", "NO"]
    rargs = [rargs[0]] + env_note + rargs[1:]

    rc, out, err = run(rargs)
    if rc == 0 and out.strip():
        try:
            return "raster", json.loads(out)
        except json.JSONDecodeError:
            pass
    raster_err = err.strip()

    rc, out, err = run(["ogrinfo", "-json", "-so", "-al", path])
    if rc == 0 and out.strip():
        try:
            return "vector", json.loads(out)
        except json.JSONDecodeError:
            pass

    # Older GDAL (<3.7) has no ogrinfo -json; fall back to the text report.
    rc, out, err = run(["ogrinfo", "-so", "-al", path])
    if rc == 0 and out.strip():
        return "vector-text", out

    return "error", (raster_err or err.strip() or "could not be opened by GDAL or OGR")


# ------------------------------------------------------------------------- render

def show_raster(path, d, args, out):
    warn = []
    driver = f"{d.get('driverShortName', '?')} / {d.get('driverLongName', '?')}"
    size = d.get("size") or [None, None]
    bands = d.get("bands") or []
    gt = d.get("geoTransform")
    cs = (d.get("coordinateSystem") or {}).get("wkt")
    info = crs_info(cs)
    units = info.get("units") or "units"

    subdatasets = ((d.get("metadata") or {}).get("SUBDATASETS") or {})
    if not bands and subdatasets:
        out.append(f"  type        raster container ({driver}) — no bands of its own")
        names = [v for k, v in sorted(subdatasets.items()) if k.endswith("_NAME")]
        descs = [v for k, v in sorted(subdatasets.items()) if k.endswith("_DESC")]
        out.append(f"  subdatasets {len(names)} — open one directly to read it:")
        width = max((len(n) for n in names[:20]), default=0)
        for i, name in enumerate(names[:20]):
            desc = f"  {descs[i]}" if i < len(descs) else ""
            out.append(f"                {name:<{width}}{desc}")
        if len(names) > 20:
            out.append(f"                ... and {len(names) - 20} more")
        return {"kind": "raster", "crs": info, "wgs84": None}

    out.append(f"  type        raster ({driver})")
    out.append(f"  size        {size[0]:,} x {size[1]:,} px, {len(bands)} band"
               f"{'s' if len(bands) != 1 else ''}"
               if size[0] else f"  size        unknown, {len(bands)} bands")
    out.append(f"  crs         {crs_label(info)}")
    if not info.get("name"):
        warn.append("no CRS — nothing downstream can reproject or overlay this")

    if gt and len(gt) >= 6:
        px, py = gt[1], gt[5]
        extra = ""
        if info["kind"] == "geographic":
            cy = gt[3] + (py * (size[1] or 0)) / 2.0
            mx = abs(px) * 111320.0 * max(math.cos(math.radians(cy)), 0.0)
            my = abs(py) * 110540.0
            extra = f"  (~{mx:,.0f} x {my:,.0f} m at this latitude)"
        out.append(f"  pixel       {fmt_res(px)} x {fmt_res(py)} {units}{extra}")
        if gt[2] or gt[4]:
            warn.append("geotransform has rotation terms — the grid is not north-up")
        if py > 0:
            warn.append("positive pixel height — raster is stored south-up (flipped)")
        if px and py and abs(abs(px) - abs(py)) > 1e-9 * max(abs(px), abs(py)):
            warn.append("non-square pixels")

    corners = d.get("cornerCoordinates") or {}
    ul, lr = corners.get("upperLeft"), corners.get("lowerRight")
    if ul and lr:
        out.append(f"  extent      {fmt_coord(ul[0], units)}, {fmt_coord(lr[1], units)}"
                   f"  ->  {fmt_coord(lr[0], units)}, {fmt_coord(ul[1], units)} ({units})")

    wgs = None
    ext = d.get("wgs84Extent") or {}
    coords = (ext.get("coordinates") or [[]])[0]
    if coords:
        xs = [c[0] for c in coords]
        ys = [c[1] for c in coords]
        wgs = (min(xs), min(ys), max(xs), max(ys))
        if info["kind"] != "geographic":
            out.append(f"  wgs84       {wgs[0]:.6f}, {wgs[1]:.6f}  ->  "
                       f"{wgs[2]:.6f}, {wgs[3]:.6f} (lon/lat)")
    elif ul and lr and cs:
        wgs = to_wgs84_bbox((min(ul[0], lr[0]), min(ul[1], lr[1]),
                             max(ul[0], lr[0]), max(ul[1], lr[1])), cs)

    if info["kind"] == "geographic" and ul and lr:
        if max(abs(ul[0]), abs(lr[0])) > 180.01 or max(abs(ul[1]), abs(lr[1])) > 90.01:
            warn.append("CRS is geographic but coordinates exceed +/-180/+/-90 — "
                        "the CRS is probably mislabelled")

    for b in bands:
        idx = b.get("band", "?")
        parts = [b.get("type", "?")]
        nd = b.get("noDataValue", None)
        parts.append(f"nodata={nd}" if nd is not None else "NO NODATA")
        ci = b.get("colorInterpretation") or b.get("colorInterp")
        if ci and ci != "Undefined":
            parts.append(ci)
        blk = b.get("block")
        if blk:
            striped = blk[1] == 1 and blk[0] > 1
            parts.append(f"block {blk[0]}x{blk[1]}" + (" (striped)" if striped else ""))
        ovr = b.get("overviews") or []
        parts.append(f"{len(ovr)} overviews" if ovr else "no overviews")
        if b.get("scale") not in (None, 1) or b.get("offset") not in (None, 0):
            parts.append(f"scale={b.get('scale')} offset={b.get('offset')}")
        out.append(f"  band {idx:<6} " + ", ".join(str(p) for p in parts))

        if "minimum" in b or "computedMin" in b:
            lo = b.get("minimum", b.get("computedMin"))
            hi = b.get("maximum", b.get("computedMax"))
            stat = f"               min={lo} max={hi}"
            if b.get("mean") is not None:
                stat += f" mean={b['mean']:.6g} stddev={b.get('stdDev', float('nan')):.6g}"
            out.append(stat)
        cats = b.get("categoryNames") or []
        has_ct = bool(b.get("colorTable"))
        if cats:
            labelled = [f"{i}={n}" for i, n in enumerate(cats) if n]
            out.append(f"               categories: {', '.join(labelled[:12])}"
                       + (" ..." if len(labelled) > 12 else ""))
        if has_ct or ci == "Palette" or cats:
            bits = []
            if has_ct:
                bits.append(f"color table ({b['colorTable'].get('count', '?')} entries)")
            if cats:
                bits.append(f"{len([c for c in cats if c])} category names")
            out.append(f"               categorical: {', '.join(bits) or 'palette'}"
                       " — mean/stddev are not meaningful for class codes")

        if nd is None:
            warn.append(f"band {idx} has no nodata value — 0 will be read as real data")
        elif b.get("type") == "Byte" and isinstance(nd, (int, float)) and not 0 <= nd <= 255:
            warn.append(f"band {idx} is Byte but nodata is {nd}, which a Byte cannot hold")
        elif isinstance(nd, float) and math.isnan(nd):
            warn.append(f"band {idx} uses NaN as nodata — 'value == nodata' never matches it")

    if any((b.get("block") or [0, 0])[1] == 1 and (b.get("block") or [0, 0])[0] > 1
           for b in bands):
        warn.append("striped layout — slow for windowed reads and HTTP range requests")

    rat = d.get("rat")
    if rat:
        cols = [c.get("name") for c in (rat.get("fieldDefn") or [])]
        nrows = len(rat.get("row") or [])
        out.append(f"  rat         {nrows} rows, columns: {', '.join(str(c) for c in cols)}")
        out.append("               (class descriptions usually live here — "
                   "read with: gdalinfo -json FILE | jq .rat)")

    files = d.get("files") or []
    sidecars = [f for f in files if os.path.basename(f) != os.path.basename(path)]
    if sidecars:
        out.append(f"  sidecars    {', '.join(os.path.basename(f) for f in sidecars)}")

    for w in warn:
        out.append(f"  !  {w}")
    return {"kind": "raster", "crs": info, "wgs84": wgs}


def show_vector(path, d, args, out):
    warn = []
    driver = f"{d.get('driverShortName', '?')} / {d.get('driverLongName', '?')}"
    layers = d.get("layers") or []
    out.append(f"  type        vector ({driver})")
    out.append(f"  layers      {len(layers)}")

    first_crs, first_wgs = None, None
    for lyr in layers:
        name = lyr.get("name", "?")
        count = lyr.get("featureCount")
        gfields = lyr.get("geometryFields") or []
        gtypes = ", ".join(g.get("type", "?") for g in gfields) or "none"
        out.append("")
        out.append(f"  layer       {name}")
        out.append(f"    geometry  {gtypes}")
        out.append(f"    features  {count if count is not None else 'unknown'}")
        if count == 0:
            warn.append(f"layer '{name}' is empty")

        wkt = None
        for g in gfields:
            wkt = ((g.get("coordinateSystem") or {}).get("wkt")) or wkt
        info = crs_info(wkt)
        out.append(f"    crs       {crs_label(info)}")
        if not info.get("name"):
            warn.append(f"layer '{name}' has no CRS"
                        + (" — the .prj sidecar is missing"
                           if path.lower().endswith(".shp") else ""))
        if first_crs is None:
            first_crs = info

        units = info.get("units") or "units"
        for g in gfields:
            ext = g.get("extent")
            if ext and len(ext) >= 4:
                out.append(f"    extent    {fmt_coord(ext[0], units)}, "
                           f"{fmt_coord(ext[1], units)}  ->  {fmt_coord(ext[2], units)}, "
                           f"{fmt_coord(ext[3], units)} ({units})")
                if first_wgs is None:
                    first_wgs = (tuple(ext[:4]) if info["kind"] == "geographic"
                                 else to_wgs84_bbox(tuple(ext[:4]), wkt))

        fields = lyr.get("fields") or []
        if fields:
            out.append(f"    fields    {len(fields)}")
            for f in fields:
                spec = f.get("type", "?")
                if f.get("subType") and f["subType"] != "None":
                    spec += f"/{f['subType']}"
                if f.get("width"):
                    spec += f"({f['width']}"
                    spec += f".{f['precision']})" if f.get("precision") else ")"
                out.append(f"                {f.get('name', '?'):<24} {spec}")
        else:
            out.append("    fields    none (geometry only)")

        if path.lower().endswith(".shp"):
            long_names = [f.get("name", "") for f in fields if len(f.get("name", "")) >= 10]
            if long_names:
                warn.append("shapefile field names are capped at 10 chars and may have "
                            "been truncated: " + ", ".join(long_names))

    if args.features:
        for lyr in layers[: args.features_layers]:
            out.append("")
            out.append(f"  -- first {args.features} features of '{lyr.get('name')}' --")
            rc, txt, err = run(["ogrinfo", "-al", "-limit", str(args.features),
                                "-geom=SUMMARY", path, lyr.get("name", "")])
            if rc != 0:
                rc, txt, err = run([
                    "ogrinfo", "-geom=SUMMARY", "-dialect", "OGRSQL", "-sql",
                    f'SELECT * FROM "{lyr.get("name")}" LIMIT {args.features}', path])
            # ogrinfo prints the layer header and schema before the features; the
            # summary above already covered those, so start at the first feature.
            lines = txt.splitlines()
            start = next((i for i, ln in enumerate(lines)
                          if ln.startswith("OGRFeature")), None)
            if start is None:
                out.append(f"    (no features returned{': ' + err.strip() if err.strip() else ''})")
            else:
                body = [ln for ln in lines[start:] if ln.strip()]
                out.extend("    " + ln for ln in body[:120])
                if len(body) > 120:
                    out.append(f"    ... {len(body) - 120} more lines suppressed")

    for w in warn:
        out.append(f"  !  {w}")
    return {"kind": "vector", "crs": first_crs, "wgs84": first_wgs}


def compare(summaries, out):
    known = [s for s in summaries if s.get("crs") and s["crs"].get("name")]
    out.append("")
    out.append("=" * 70)
    out.append("comparison")
    out.append("=" * 70)

    keys = {}
    for s in summaries:
        c = s.get("crs") or {}
        keys[s["label"]] = (f"EPSG:{c['code']}" if c.get("code")
                            else c.get("name") or "NONE")
    if len(set(keys.values())) > 1:
        out.append("  !  CRS mismatch — layers will not overlay until one is reprojected:")
        for label, k in keys.items():
            out.append(f"       {label:<32} {k}")
        out.append("     gdalwarp -t_srs <crs> in.tif out.tif    (raster)")
        out.append("     ogr2ogr -t_srs <crs> out.gpkg in.shp    (vector)")
    elif known:
        out.append(f"  ok CRS matches across all inputs: {next(iter(set(keys.values())))}")

    boxes = [(s["label"], s["wgs84"]) for s in summaries if s.get("wgs84")]
    if len(boxes) > 1:
        out.append("")
        out.append("  extents in lon/lat:")
        for label, b in boxes:
            out.append(f"       {label:<32} {b[0]:.5f}, {b[1]:.5f} -> {b[2]:.5f}, {b[3]:.5f}")
        base = boxes[0][1]
        for label, b in boxes[1:]:
            disjoint = (b[2] < base[0] or b[0] > base[2] or
                        b[3] < base[1] or b[1] > base[3])
            if disjoint:
                out.append(f"  !  {boxes[0][0]} and {label} do not overlap at all")
            else:
                out.append(f"  ok {boxes[0][0]} and {label} overlap")
    elif len(summaries) > 1:
        out.append("  (not enough georeferencing to compare extents)")


def main():
    ap = argparse.ArgumentParser(
        description="Compact GDAL-based summary of raster and vector files.")
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--stats", action="store_true",
                    help="compute exact band statistics (full raster scan)")
    ap.add_argument("--approx-stats", action="store_true",
                    help="estimate band statistics from overviews (fast)")
    ap.add_argument("--features", type=int, metavar="N",
                    help="also dump the first N features of each vector layer")
    ap.add_argument("--features-layers", type=int, default=3, metavar="K",
                    help="dump features for at most K layers (default 3)")
    ap.add_argument("--json", action="store_true",
                    help="emit the raw gdalinfo/ogrinfo JSON instead of a summary")
    ap.add_argument("--gdal-bin", metavar="DIR",
                    help="directory holding the GDAL utilities, if not on PATH")
    args = ap.parse_args()

    global GDAL_BIN
    if args.gdal_bin:
        GDAL_BIN = args.gdal_bin

    if not tool("gdalinfo"):
        sys.exit("gdalinfo not found. Run gdal_check.py for install options, or set "
                 "GDAL_BIN / --gdal-bin to the directory holding the GDAL utilities.")

    want_stats = "exact" if args.stats else ("approx" if args.approx_stats else None)
    summaries, blocks, failures = [], [], 0

    for path in args.paths:
        label = os.path.basename(path.rstrip("/")) or path
        if not path.startswith("/vsi") and not os.path.exists(path):
            blocks.append(f"=== {label} ===\n  !  no such file: {path}")
            failures += 1
            continue

        kind, payload = probe(path, want_stats)
        if args.json:
            if kind in ("raster", "vector"):
                print(json.dumps(payload, indent=2))
            else:
                print(json.dumps({"path": path, "error": str(payload)}, indent=2))
            continue

        out = [f"=== {label} ==="]
        if kind == "raster":
            summary = show_raster(path, payload, args, out)
        elif kind == "vector":
            summary = show_vector(path, payload, args, out)
        elif kind == "vector-text":
            out.append("  (this GDAL predates ogrinfo -json; raw summary follows)")
            out.extend("  " + ln for ln in payload.splitlines()[:200])
            summary = {"kind": "vector", "crs": None, "wgs84": None}
        else:
            out.append("  !  GDAL could not open this file.")
            out.append(f"     {payload}")
            out.append("     See references/troubleshooting.md — check the path, whether "
                       "it is inside an archive (/vsizip/), and `gdalinfo --formats`.")
            summary = None
            failures += 1

        blocks.append("\n".join(out))
        if summary:
            summary["label"] = label
            summaries.append(summary)

    if args.json:
        return 0

    print("\n\n".join(blocks))
    if len(summaries) > 1:
        tail = []
        compare(summaries, tail)
        print("\n".join(tail))
    print()
    return 1 if failures and not summaries else 0


if __name__ == "__main__":
    sys.exit(main())
