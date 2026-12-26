"""Pano packages: a Rail plus one equirectangular image per selected panorama,
playable in the player with no key and no network (`?package=<name>`).

Layout, under data/packages/<name>/ (gitignored with the rest of data/):

    package.json   format, provider, attribution, the embedded Rail, and panos[]
    panos/<id>.jpg one equirectangular image per panorama (2:1)

panos[] entries: id, file, lat, lon, s (the Rail's own s at the pano's projection
onto it, mapped through the samples by rail_s; `resync` rewrites an old package),
offsetM (distance from the Rail), centerHeading (true bearing of the image's
centre column), capturedAt (ms or "YYYY-MM"), credit (creator or copyright),
width, height, provider.

Providers:
- mapillary: spherical Mapillary images within 15 m of the Rail, from the
  index's cached Graph API responses. Imagery is CC BY-SA 4.0; files come from
  the Graph API thumbnail URLs (2048 px wide by default, `--original` for full
  size).
- streetview: Google Street View panoramas the Rail index selects, captured
  for the owner's personal, private offline journeys (docs/PLAN.md, decision of
  2026-10-21). Selection: the distinct official pano ids of the index's
  fallback, plus, for samples whose only imagery is flat (non-spherical)
  Mapillary, the official pano the free metadata endpoint returns within 15 m
  every 10 m. No neighbours, no area sweeps, no contributor photospheres.
  A pano captured before 2015 is swapped for the newest official pano within
  10 m of it (and 15 m of the Rail) when one exists, or dropped when that
  newer pano is already selected: the location lookup returns the nearest
  pano, which is sometimes a 2007-2011 one beside a 2023-2026 one.
  A pano id Google has retired (metadata by id answers ZERO_RESULTS) and not
  yet captured is looked up again, uncached, at its Rail sample.
  Panos under 2 m apart are one place: the newer is kept (a tie keeps the one
  already captured).
  A rebuild keeps a captured pano of the existing package over an uncaptured
  pick within 6 m of it (re-published ids), so only deliberate changes churn.
  `--refresh` starts from the existing package and keeps every pano in it;
  with fresh metadata (no cache) it runs only the date rule and the dwell
  picks again, so it captures only a newer swap or a new dwell pick. `--newer` also re-probes
  each Google sample and lets newer imagery replace captured panos, which
  costs one load per new pano (qa/worker3-refresh.md). `--passes` follows one
  capture pass per stretch between stops (engine/passes.py), so a hyperlapse
  does not flicker between drives. `--runs` (or JE_PANO_RULE=runs; default off) chooses
  the whole sequence as a least-cost path that stays on one capture run as long as it
  can, so the walk does not weave between lanes and pavements (engine/runpick.py).
  Each stop's dwell pano (engine/stop_panos.py) is captured too and written to
  rail.stops[i].dwellPano. `--dry-run` prints the selection and stops.
  Each pano is shown once in a Maps JavaScript API StreetViewPanorama in
  headless Edge (player/scripts/sv_capture.mjs, browser key, 1.5 s between
  panos), screenshotted as eleven 90° views and stitched to a 4096 x 2048
  equirectangular image (engine/stitch.py). Raw views stay in
  data/captures/<slug>/ (gitignored, never committed or shared; disposable
  once stitched). The capture job and logs, and the pass walk's logs, go to
  data/passes/<slug>/ (kept: they are the billing record, engine/budget.py).

    .venv\\Scripts\\python -m engine package <slug> [--provider mapillary|streetview] [--original] [--name NAME]

A drone-led tour (options.streetview "stops", 2026-11-18; `--stops`): the drone film carries the ride, and Street
View panoramas stand only at the stops: each stop's dwell pick and the panos within STOP_SPAN_M either side of the
stop along the route (about 5 at the usual 10 m), plus the route's first and last, from the pools as any tour.
Between stops, Mapillary 360 panoramas where they exist (mapillary_fill: spherical, within NEAR_M of the route, at
most one every MLY_SPACING_M, outside the stops' spans), free, with provider "mapillary", capture date, creator and
licence (CC BY-SA 4.0); without a MAPILLARY_CLIENT_TOKEN in .env the tour is built without them and the package's
stats.mapillary says so. The package says `layout: "drone-led"`.
"""
from __future__ import annotations

import glob
import json
import math
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import shapely
from shapely.geometry import LineString, Point

from . import net
from .geo import haversine_m, to_metric
from .imagery import SV_STEP_M, _sv_meta, env

ROOT = Path(__file__).resolve().parents[1]
# A git worktree reads the shared packages and captures of the main checkout (JE_SHARED_ROOT).
SHARED = Path(os.environ.get("JE_SHARED_ROOT") or ROOT)
PACKAGES = SHARED / "data" / "packages"
# Capture and walk logs live apart from the raw captures so a clean-up of
# data/captures (disposable once stitched) cannot take the billing record.
LOGS = ROOT / "data" / "passes"
FORMAT = "journey-pano-package/1"
SPHERICAL = {"spherical", "equirectangular"}
NEAR_M = 15.0
MIN_SPACING_M = 4.0  # keep one panorama per few metres of Rail
OLD_BEFORE = "2015"  # panos captured before this are checked for a newer one nearby
NEWER_NEAR_M = 10.0
DEDUPE_M = 2.0  # panos closer than this are one place: keep one
KEEP_NEAR_M = 6.0  # a rebuild keeps a captured pano this close to a newly named one
STOP_SPAN_M = 20.0  # a drone-led tour: the panos within this of a stop, either side along the route
MLY_SPACING_M = 150.0  # a drone-led tour: at most one Mapillary panorama every this many metres between stops
STOP_REACH_M = 150.0  # a drone-led tour: a stop with no panorama in its span takes the nearest within this
MLY_CELL_DEG = 0.004  # the Graph API boxes along the route (about 400 m; a dense box is split, imagery.fetch_box)
MLY_LICENSE = "CC BY-SA 4.0"


def log(msg):
    print(f"[package] {msg}", file=sys.stderr, flush=True)


def _rail_line(rail):
    S = rail["samples"]
    x, y = to_metric([p["lon"] for p in S], [p["lat"] for p in S])
    return LineString(np.column_stack([np.asarray(x), np.asarray(y)]))


def rail_s(rail):
    """Rail s for a length along the sample polyline. The Rail's s (samples,
    stops) runs along the router's own geometry, which is about 1% longer
    than the 5 m chords between samples, so a projected length is not an s:
    it falls behind by up to 1% of the distance (12 m at 1.1 km on Mount
    Vernon). Map it through the samples instead."""
    S = rail["samples"]
    x, y = to_metric([p["lon"] for p in S], [p["lat"] for p in S])
    cum = np.concatenate([[0.0], np.cumsum(np.hypot(np.diff(np.asarray(x)), np.diff(np.asarray(y))))])
    sv = np.array([p["s"] for p in S], dtype=float)
    return lambda length: float(np.interp(length, cum, sv))


_PKG_DIRS: list = []


def _package_dirs() -> list[Path]:
    if not _PKG_DIRS and PACKAGES.exists():
        _PKG_DIRS.extend(d for d in PACKAGES.iterdir() if (d / "panos").is_dir())
    return _PKG_DIRS


def stitched_jpg(pid: str, exclude: str | None = None) -> Path | None:
    """The pano's stitched jpg in any package (a <slug>-streetview package first), else None."""
    hits = [f for d in _package_dirs() if d.name != exclude and (f := d / "panos" / f"{pid}.jpg").exists()]
    return min(hits, key=lambda f: not f.parent.parent.name.endswith("-streetview")) if hits else None


def has_capture(slug: str, pid: str) -> bool:
    """A pano counts as captured when its raw views are on disk or its stitched
    jpg is in any package: raw captures are disposable once stitched
    (2026-11-04), and a rebuild must not capture them again. The capture
    driver (sv_capture.mjs) skips by the same test."""
    from .capdir import capture_dir
    return (capture_dir(ROOT / "data" / "captures" / slug, pid) / "h315p-45.png").exists() or stitched_jpg(pid) is not None


def _mapillary_candidates(rail):
    seen = {}
    for f in glob.glob(str(ROOT / "data" / "cache" / "mapillary" / "*.json")):
        for im in json.loads(Path(f).read_text(encoding="utf-8")):
            if im.get("camera_type") in SPHERICAL or im.get("is_pano"):
                seen[im["id"]] = im
    line, to_s = _rail_line(rail), rail_s(rail)
    out = []
    for im in seen.values():
        lon, lat = (im.get("computed_geometry") or im["geometry"])["coordinates"]
        p = Point(*to_metric(lon, lat))
        d = line.distance(p)
        if d <= NEAR_M:
            out.append({"id": im["id"], "lat": lat, "lon": lon, "s": round(to_s(line.project(p)), 1), "offsetM": round(d, 1)})
    # Distinct panoramas along the Rail: the nearest one per MIN_SPACING_M of s.
    out.sort(key=lambda c: (c["s"], c["offsetM"]))
    kept = []
    for c in out:
        if kept and c["s"] - kept[-1]["s"] < MIN_SPACING_M:
            if c["offsetM"] < kept[-1]["offsetM"]:
                kept[-1] = c
            continue
        kept.append(c)
    return kept


def _mapillary_details(ids, original):
    token = env("MAPILLARY_CLIENT_TOKEN")
    field = "thumb_original_url" if original else "thumb_2048_url"
    out = {}
    for i in range(0, len(ids), 50):
        chunk = ids[i:i + 50]
        r = net.get("https://graph.mapillary.com/images", params={
            "access_token": token, "image_ids": ",".join(chunk),
            "fields": f"id,width,height,camera_type,computed_compass_angle,compass_angle,captured_at,creator,{field}"}, timeout=60)
        r.raise_for_status()
        for d in r.json().get("data", []):
            d["url"] = d.pop(field, None)
            out[d["id"]] = d
    return out


def spur_spans(rail: dict) -> list[tuple[float, float]]:
    """The Rail's foot spurs to stops off the road (rail.spurs [{s0, s1, stopId, mode}], engine/stopreach.py): (s0,
    s1) over the out-and-back."""
    return sorted((float(x["s0"]), float(x["s1"])) for x in rail.get("spurs") or [] if float(x["s1"]) > float(x["s0"]))


def stops_windows(rail: dict, span_m: float = STOP_SPAN_M) -> list[tuple[float, float]]:
    """A drone-led tour's stretches of route where it wants Street View: span_m plus a probe step either side of
    each stop (its standing point: a spur's end when the route walks to it), each foot spur's whole length, and a
    probe step at each end (stops_select keeps the panos there)."""
    S = rail["samples"]
    lo, hi = float(S[0]["s"]), float(S[-1]["s"])
    w = [(lo, lo + SV_STEP_M), (hi - SV_STEP_M, hi)]
    w += [(float(st["s"]) - span_m - SV_STEP_M, float(st["s"]) + span_m + SV_STEP_M)
          for st in rail.get("stops") or [] if st.get("s") is not None]
    w += [(a - SV_STEP_M, b + SV_STEP_M) for a, b in spur_spans(rail)]
    return sorted(w)


def _streetview_candidates(rail, newer=False, windows=None):
    """Distinct official Street View panos the Rail index selects, in Rail order.
    newer: probe every Google sample again (every 10 m) instead of trusting
    the index's pano ids, which date from when the Rail was indexed, and let
    newer imagery replace captured panos (costs loads).
    windows: [(s0, s1)]: only these stretches of the route (a drone-led tour's stops and ends: stops_windows), so
    its selection costs a few dozen metadata probes whatever the route's length; a generated tour's Rail has no
    index, and the whole route was walked every 10 m (request syb9kDzPXQauKVEDbMgg, 2026-11-18)."""
    S = rail["samples"]
    key = env("GOOGLE_MAPS_SERVER_API_KEY")
    every = max(1, round(SV_STEP_M / 5.0))
    picks, probes = [], 0
    for i, p in enumerate(S):
        if windows is not None and not any(a - 1e-6 <= p["s"] <= b + 1e-6 for a, b in windows):
            continue
        fb = p.get("fallback")
        if fb and not (newer and fb.get("official")):
            if fb.get("official"):
                picks.append((p["s"], fb))
            continue
        # Flat Mapillary only, or a refresh of a Google sample: probe like the fallback does.
        if i % every == 0:
            d = _sv_meta(key, p["lat"], p["lon"], 15, "outdoor")
            probes += 1
            if d.get("status") == "OK" and "Google" in (d.get("copyright") or ""):
                loc = d.get("location") or {}
                picks.append((p["s"], {"panoId": d["pano_id"], "date": d.get("date"), "copyright": d.get("copyright"),
                                       "lat": loc.get("lat"), "lon": loc.get("lng")}))
    seen, out = set(), []
    for s, fb in picks:
        if fb["panoId"] not in seen:
            seen.add(fb["panoId"])
            out.append({"panoId": fb["panoId"], "firstS": s, "date": fb.get("date"), "copyright": fb.get("copyright"),
                        "lat": fb.get("lat"), "lon": fb.get("lon")})
    out, retired, n_ret = _refresh_retired(out, rail, key)
    out, swaps, more = _prefer_newer(out, rail, key)
    out, kept = _keep_captured(out, rail, newer=newer)
    out, dups = _dedupe_cands(out, rail)
    return out, probes + n_ret + more, retired + swaps + kept + dups


def _dedupe_close(items, captured=frozenset(), protect=frozenset()):
    """Panos under DEDUPE_M apart are one place (Google re-publishes a spot
    under a second id; two exact s ties on Canton). Keep the newer capture;
    on a tie the one already captured, then a protected one (a dwell pick),
    then the earlier in Rail order. items: dicts with id, lat, lon, date, s.
    Returns (kept, dropped)."""
    def rank(x):
        return str(x.get("date") or ""), x["id"] in captured, x["id"] in protect

    kept, dropped = [], []
    for c in sorted(items, key=lambda x: x["s"]):
        clash = None
        if c.get("lat") is not None:
            clash = next((k for k in reversed(kept[-12:]) if k.get("lat") is not None
                          and haversine_m(c["lat"], c["lon"], k["lat"], k["lon"]) < DEDUPE_M), None)
        if clash is None:
            kept.append(c)
            continue
        win, lose = (c, clash) if rank(c) > rank(clash) else (clash, c)
        if win is c:
            kept[kept.index(clash)] = c
        dropped.append({"kept": win["id"], "keptDate": win.get("date"), "dropped": lose["id"],
                        "droppedDate": lose.get("date"), "distM": round(haversine_m(c["lat"], c["lon"], clash["lat"],
                                                                                     clash["lon"]), 2)})
    return kept, dropped


def _dedupe_cands(cands, rail):
    """_dedupe_close over a selection (positions from the candidate or metadata by id)."""
    cap = ROOT / "data" / "captures" / rail["slug"]
    items = []
    for c in cands:
        lat, lon = c.get("lat"), c.get("lon")
        if lat is None:
            loc = _sv_meta_pano(c["panoId"]).get("location") or {}
            lat, lon = loc.get("lat"), loc.get("lng")
        items.append({"id": c["panoId"], "lat": lat, "lon": lon, "date": c.get("date"), "s": c["firstS"], "cand": c})
    captured = {i["id"] for i in items if has_capture(rail["slug"], i["id"])}
    kept, dropped = _dedupe_close(items, captured)
    return [k["cand"] for k in kept], [{**d, "action": "dropped; duplicate under 2 m"} for d in dropped]


def _keep_captured(cands, rail, near=KEEP_NEAR_M, newer=False):
    """Rebuilds should not churn a package: Google re-publishes the same pano
    under a new id, and a later metadata answer can name it. A pick with no
    capture yet (and not a deliberate swap) gives way to a captured pano of
    the existing package within `near` m that the selection no longer has,
    unless `newer` and the new pick is newer imagery. Returns (cands, swaps)."""
    path = PACKAGES / f"{rail['slug']}-streetview" / "package.json"
    if not path.exists():
        return cands, []
    cap = ROOT / "data" / "captures" / rail["slug"]
    old = [p for p in json.loads(path.read_text(encoding="utf-8"))["panos"]
           if p.get("provider") != "mapillary"
           and not str(p.get("id") or "").startswith("mly-")
           and not p.get("contributor")
           and has_capture(rail["slug"], p["id"])]
    chosen = {c["panoId"] for c in cands}
    out, swaps = [], []
    for c in cands:
        if c.get("replaces") or has_capture(rail["slug"], c["panoId"]):
            out.append(c)
            continue
        lat, lon = c.get("lat"), c.get("lon")
        if lat is None:
            loc = _sv_meta_pano(c["panoId"]).get("location") or {}
            lat, lon = loc.get("lat"), loc.get("lng")
        if lat is None:
            out.append(c)
            continue
        near_old = sorted((haversine_m(lat, lon, o["lat"], o["lon"]), o["id"]) for o in old if o["id"] not in chosen)
        if not near_old or near_old[0][0] > near:
            out.append(c)
            continue
        o = next(x for x in old if x["id"] == near_old[0][1])
        if newer and (c.get("date") or "") > (o.get("capturedAt") or ""):
            out.append(c)  # newer imagery at the same spot: worth a capture
            continue
        chosen.add(o["id"])
        swaps.append({"old": c["panoId"], "new": o["id"], "distM": round(near_old[0][0], 1), "firstS": c["firstS"],
                      "action": "kept captured; same spot as the new id"})
        out.append({**c, "panoId": o["id"], "date": o.get("capturedAt"), "copyright": o.get("credit"),
                    "lat": o["lat"], "lon": o["lon"]})
    return out, swaps


def _refresh_retired(cands, rail, key):
    """Google re-publishes stretches under new pano ids, and the index's cached
    answers keep the old ones, which then load as ZERO_RESULTS. A pano whose id
    the metadata endpoint no longer knows is looked up again, uncached, at the
    Rail sample that chose it (outdoor, 15 m), or dropped if nothing new is
    there. A retired id that is already captured keeps its capture: its
    imagery is still good, and a rebuild should not churn a package.
    Returns (cands, swaps, probes)."""
    S = rail["samples"]
    cap = ROOT / "data" / "captures" / rail["slug"]
    chosen = {c["panoId"] for c in cands}
    out, swaps, probes = [], [], 0
    for c in cands:
        if has_capture(rail["slug"], c["panoId"]):
            out.append(c)
            continue
        d = _sv_meta_pano(c["panoId"])
        if d.get("status") != "ZERO_RESULTS":
            out.append(c)
            continue
        k = min(range(len(S)), key=lambda j: abs(S[j]["s"] - c["firstS"]))
        n = _sv_meta(key, S[k]["lat"], S[k]["lon"], 15, "outdoor", fresh=True)
        probes += 1
        new = n.get("pano_id") if n.get("status") == "OK" and "Google" in (n.get("copyright") or "") else None
        swap = {"old": c["panoId"], "oldDate": c.get("date"), "new": new, "newDate": n.get("date"), "firstS": c["firstS"]}
        if not new or new in chosen:
            swaps.append({**swap, "action": "dropped; id retired" + ("; its replacement is already selected" if new else "")})
            continue
        chosen.add(new)
        loc = n.get("location") or {}
        swaps.append({**swap, "action": "re-resolved; id retired"})
        out.append({**c, "panoId": new, "date": n.get("date"), "copyright": n.get("copyright"),
                    "lat": loc.get("lat"), "lon": loc.get("lng"), "replaces": c["panoId"]})
    return out, swaps, probes


def _offset(lat, lon, d, bearing):
    dn, de = d * math.cos(math.radians(bearing)), d * math.sin(math.radians(bearing))
    return lat + dn / 111320.0, lon + de / (111320.0 * math.cos(math.radians(lat)))


def nearby_official(key, lat, lon, near=NEWER_NEAR_M, meta=None):
    """Distinct official panos within `near` m of a point, from free metadata
    probes (radius 5 m, outdoor and default) at the point and on rings 4 m and
    8 m around it. Returns ({panoId: info}, probes)."""
    pts = [(lat, lon)] + [_offset(lat, lon, r, b) for r in (4, 8) for b in range(0, 360, 45)]
    found, probes = {}, 0
    for la, lo in pts:
        for src in ("outdoor", "default"):
            d = (meta or _sv_meta)(key, la, lo, 5, src)
            probes += 1
            if d.get("status") != "OK" or "Google" not in (d.get("copyright") or ""):
                continue
            loc = d["location"]
            dist = haversine_m(lat, lon, loc["lat"], loc["lng"])
            if dist <= near:
                found[d["pano_id"]] = {"panoId": d["pano_id"], "date": d.get("date"), "copyright": d.get("copyright"),
                                       "distM": round(dist, 1), "lat": loc["lat"], "lon": loc["lng"]}
    return found, probes


def _prefer_newer(cands, rail, key):
    """Swap each pre-OLD_BEFORE pano for the newest official pano within
    NEWER_NEAR_M of it and NEAR_M of the Rail, or drop it when that pano is
    already selected. Returns (cands, swaps, probes)."""
    line, S = _rail_line(rail), rail["samples"]
    chosen = {c["panoId"] for c in cands}
    out, swaps, probes = [], [], 0
    for c in cands:
        if (c.get("date") or "9999") >= OLD_BEFORE:
            out.append(c)
            continue
        lat, lon = c.get("lat"), c.get("lon")
        if lat is None:
            loc = _sv_meta_pano(c["panoId"]).get("location") or {}
            lat, lon = loc.get("lat"), loc.get("lng")
        if lat is None:
            # Some old ids answer ZERO_RESULTS by id: look around the Rail sample that chose it.
            k = min(range(len(S)), key=lambda j: abs(S[j]["s"] - c["firstS"]))
            lat, lon = S[k]["lat"], S[k]["lon"]
        found, n = nearby_official(key, lat, lon)
        probes += n
        newer = [a for a in found.values() if (a["date"] or "") > c["date"]
                 and line.distance(Point(*to_metric(a["lon"], a["lat"]))) <= NEAR_M]
        if not newer:
            out.append(c)
            continue
        best = max(newer, key=lambda a: (a["date"], -a["distM"]))
        swap = {"old": c["panoId"], "oldDate": c["date"], "new": best["panoId"], "newDate": best["date"],
                "distM": best["distM"], "firstS": c["firstS"]}
        if best["panoId"] in chosen:
            swaps.append({**swap, "action": "dropped; newer pano already selected"})
            continue
        chosen.add(best["panoId"])
        swaps.append({**swap, "action": "replaced"})
        out.append({**c, "panoId": best["panoId"], "date": best["date"], "copyright": best["copyright"],
                    "lat": best["lat"], "lon": best["lon"], "replaces": c["panoId"]})
    return out, swaps, probes


def _sv_meta_pano(pano_id: str) -> dict:
    """Street View metadata for one pano id (free; cached)."""
    from .imagery import SV_META
    from .imagery import stale
    cp = net.cache_path("streetview-meta", f"{SV_META}?pano={pano_id}")
    if not stale(cp):
        return json.loads(cp.read_text(encoding="utf-8"))
    d = net.get(SV_META, params={"pano": pano_id, "key": env("GOOGLE_MAPS_SERVER_API_KEY")}, timeout=20).json()
    if d.get("status") == "OK":
        cp.write_text(json.dumps(d), encoding="utf-8")
    elif cp.exists():
        cp.unlink()  # retired since it was cached
    return d


def _previous_panos(name: str) -> dict:
    """The existing package's panos by id: a rebuild keeps their positions and
    descriptions, which came from the capture run that showed them (later
    runs skip them, and a retired id no longer answers metadata by id)."""
    path = PACKAGES / name / "package.json"
    if not path.exists():
        return {}
    return {p["id"]: p for p in json.loads(path.read_text(encoding="utf-8"))["panos"]}


def _package_candidates(prev: dict, rail: dict):
    """A refresh starts from the existing package, not from new probes: every
    pano in it stays (its imagery is on disk, whatever Google calls it now),
    and only the deliberate rules run again on fresh metadata: the date rule
    here and the dwell picks after. Returns (cands, probes, swaps)."""
    cands = [{"panoId": p["id"], "firstS": p["s"], "date": p.get("capturedAt"), "copyright": p.get("credit"),
              "lat": p["lat"], "lon": p["lon"]} for p in sorted(prev.values(), key=lambda p: p["s"])]
    cands, swaps, probes = _prefer_newer(cands, rail, env("GOOGLE_MAPS_SERVER_API_KEY"))
    cands, dups = _dedupe_cands(cands, rail)
    return cands, probes, swaps + dups


def repick() -> bool:
    """JE_PANO_REPICK=1: a deliberate re-pick of a tour that already has its panoramas (never by default)."""
    return os.environ.get("JE_PANO_REPICK") == "1"


def _frozen_selection(name: str) -> tuple[list, dict]:
    """A tour that already has its package keeps its selection: the package's panos verbatim, in route order,
    and its stops' dwell picks. No metadata, no links walk, no probes, no date-rule swaps: its clips are keyed
    to these picks (Canton: 148 paid clips on 149 picks, 2026-11-17). Returns (cands, dwell)."""
    pkg = json.loads((PACKAGES / name / "package.json").read_text(encoding="utf-8"))
    cands = [{"panoId": p["id"], "firstS": p["s"], "date": p.get("capturedAt"), "copyright": p.get("credit"),
              "lat": p["lat"], "lon": p["lon"]} for p in sorted(pkg["panos"], key=lambda p: p["s"])]
    dwell = {st["id"]: st["dwellPano"] for st in pkg.get("rail", {}).get("stops", [])
             if st.get("id") and isinstance(st.get("dwellPano"), dict) and st["dwellPano"].get("panoId")}
    return cands, dwell


def _dwell_panos(rail, cands, prev=None, layout: str = "street") -> dict:
    """The dwell pano per stop (engine/stop_panos.py, for the layout: a drone-led tour's may be off the route); one
    the selection lacks is appended to cands so it is captured. Returns {stop id: pick}."""
    from .stop_panos import choose

    S = rail["samples"]
    prev = prev or {}
    panos = []
    for c in cands:
        old = prev.get(c["panoId"]) or {}
        lat, lon = old.get("lat") or c.get("lat"), old.get("lon") or c.get("lon")
        if lat is None:
            loc = _sv_meta_pano(c["panoId"]).get("location") or {}
            lat, lon = loc.get("lat"), loc.get("lng")
        if lat is None:
            k = min(range(len(S)), key=lambda j: abs(S[j]["s"] - c["firstS"]))
            lat, lon = S[k]["lat"], S[k]["lon"]
        panos.append({"id": c["panoId"], "lat": lat, "lon": lon, "s": c["firstS"], "capturedAt": c.get("date"),
                      "credit": c.get("copyright")})
    picks = {r["stop"]: r["dwellPano"] for r in choose({"rail": rail, "panos": panos}, env("GOOGLE_MAPS_SERVER_API_KEY"),
                                                        layout=layout)}
    have = {c["panoId"] for c in cands}
    for p in picks.values():
        if p and not p.get("indoor") and p["panoId"] not in have:
            have.add(p["panoId"])
            cands.append({"panoId": p["panoId"], "firstS": p["s"], "date": p["date"], "copyright": p.get("credit"),
                          "lat": p["lat"], "lon": p["lon"], "dwell": True,
                          **({"contributor": True} if p.get("contributor") else {})})
    log(f"dwell panos: {sum(1 for p in picks.values() if p)} of {len(picks)} stops, "
        f"{sum(1 for c in cands if c.get('dwell'))} added to the capture")
    return picks


def _placed(pick: dict, pano: dict, stop: dict) -> dict:
    """A dwell pick at its package pano's own position: s, lat and lon as the
    package has them, heading and distance to the stop recomputed from there."""
    from .stop_panos import bearing

    return {**pick, "s": pano["s"], "lat": pano["lat"], "lon": pano["lon"], "inPackage": True,
            "heading": round(bearing(pano["lat"], pano["lon"], stop["lat"], stop["lon"]), 1),
            "distM": round(haversine_m(pano["lat"], pano["lon"], stop["lat"], stop["lon"]), 1)}


def _pass_select(cands, rail, slug):
    """Pass-consistent selection (engine/passes.py): walk the links graph from
    the selection, group passes, follow one pass per stretch between stops.
    Returns (cands, info)."""
    from . import passes as P

    walked = P.walk(slug, [c["panoId"] for c in cands], rail, LOGS / slug, ROOT)
    line, to_s = _rail_line(rail), rail_s(rail)
    nodes, groups = P.group(walked["records"], line, to_s)
    before = [{"s": nodes[c["panoId"]]["s"] if c["panoId"] in nodes else c["firstS"],
               "month": (nodes.get(c["panoId"]) or {}).get("month") or (c.get("date") or "")[:7],
               "passId": (nodes.get(c["panoId"]) or {}).get("passId")} for c in cands]
    sel, stretches = P.select(nodes, groups, rail, {p for p in nodes if has_capture(slug, p)})
    out = [{"panoId": n["panoId"], "firstS": n["s"], "date": n["month"], "copyright": n["copyright"],
            "lat": n["lat"], "lon": n["lon"], "passId": n["passId"]} for n in sel]
    out, dups = _dedupe_cands(out, rail)
    used = {c["passId"] for c in out}
    info = {"walk": {"panos": len(walked["records"]), "official": len(nodes), "metadataCalls": walked["metadataCalls"],
                     "requests": walked["requests"]},
            "passesFound": len(groups), "passesUsed": len(used),
            "passes": [g for g in groups.values() if g["passId"] in used],
            "stretches": stretches, "duplicatesDropped": dups,
            "flickerBefore": P.flicker(before), "flickerAfter": P.flicker([{"s": c["firstS"], "month": c["date"],
                                                                          "passId": c["passId"]} for c in out])}
    log(f"passes: {len(groups)} found, {len(used)} used; month changes {info['flickerBefore']['monthChanges']} -> "
        f"{info['flickerAfter']['monthChanges']}; {walked['metadataCalls']} new metadata calls")
    return out, info


def _probe_records(rail, slug, frame, to_xy):
    """engine/runpick.probe_records for this Rail, kept in data/passes/<slug>/probe-records.json so an
    estimate, a capture and a re-Go of the same Rail share one probe pass (each answer is also in
    the metadata disk cache, data/cache/streetview-meta). Parallel; free metadata only."""
    import hashlib

    from . import runpick as RP
    from .geo import to_lonlat
    from .imagery import sv_meta_fast

    sig = hashlib.sha1(json.dumps([[round(p["lat"], 6), round(p["lon"], 6)] for p in rail["samples"]]).encode()).hexdigest()[:16]
    grid = {"rail": sig, "step": RP.PROBE_STEP_M, "offsets": list(RP.PROBE_OFFSETS), "radius": RP.PROBE_RADIUS,
            "centreRadius": RP.CENTRE_RADIUS, "window": RP.FAN_WINDOW, "spread": RP.FAN_SPREAD_M, "off": RP.FAN_OFF_M}
    f = LOGS / slug / "probe-records.json"
    if f.exists():
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            if d.get("grid") == grid:
                return d["records"], d["probes"], {**d["info"], "reused": True, "seconds": 0.0}
        except (OSError, ValueError, KeyError):
            pass
    key = env("GOOGLE_MAPS_SERVER_API_KEY")
    t0 = time.time()
    records, probes, info = RP.probe_records(frame, lambda x, y: tuple(map(float, to_lonlat(x, y))), to_xy,
                                             lambda lat, lon, r: sv_meta_fast(key, lat, lon, r, "outdoor"))
    info["seconds"] = round(time.time() - t0, 1)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".part.json")
    tmp.write_text(json.dumps({"grid": grid, "records": records, "probes": probes, "info": info,
                               "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}), encoding="utf-8")
    tmp.replace(f)
    log(f"runs: {probes} metadata probes ({info['centreProbes']} centre, {info['fanProbes']} fan at {info['fanned']} of "
        f"{info['stations']} stations) on {info['workers']} threads in {info['seconds']} s")
    return records, probes, info


def _links_records(rail, slug, frame, to_xy):
    """engine/svlinks.walk for this Rail (Map Tiles Street View metadata: createSession and metadata only,
    not billed), kept in data/passes/<slug>/links-records.json keyed by the Rail and the walk's settings.
    The key is the .env entry JE_MAPTILES_KEY names (default GOOGLE_MAPS_SERVER_API_KEY); a key that may
    not call Map Tiles makes createSession fail and the caller fall back to the probes. Returns (records, info)."""
    import hashlib

    from . import svlinks as SL
    from .geo import to_lonlat

    sig = hashlib.sha1(json.dumps([[round(p["lat"], 6), round(p["lon"], 6)] for p in rail["samples"]]).encode()).hexdigest()[:16]
    grid = {"rail": sig, "step": SL.SEED_STEP_M, "radius": SL.SEED_RADIUS_M, "corridor": SL.CORRIDOR_M}
    f = LOGS / slug / "links-records.json"
    if f.exists():
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            if d.get("grid") == grid:
                return d["records"], {**d["info"], "reused": True, "seconds": 0.0}
        except (OSError, ValueError, KeyError):
            pass
    key = env(os.environ.get("JE_MAPTILES_KEY") or "GOOGLE_MAPS_SERVER_API_KEY")
    tiles = SL.Tiles(key, session_file=ROOT / "data" / "cache" / "maptiles-session.json")
    records, info = SL.walk(frame, lambda x, y: tuple(map(float, to_lonlat(x, y))), to_xy, tiles)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".part.json")
    tmp.write_text(json.dumps({"grid": grid, "records": records, "info": info,
                               "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}), encoding="utf-8")
    tmp.replace(f)
    log(f"runs: Street View links: {info['panos']} panos in the corridor from {info['seeds']} seeds in {info['rounds']} "
        f"rounds, {info['requests']['metadata']} metadata requests, {info['seconds']} s")
    return records, info


def _runs_select(cands, rail, slug):
    """Run-continuous selection (engine/runpick.py): the least-cost sequence over the official panos
    within 20 m, staying on one capture run as long as it can. Candidates from the pass walk's cached
    records (data/passes/<slug>/graph-log.json) or, without one, free metadata probes across the
    route; no browser and no panorama object. Returns (cands, info)."""
    from . import runpick as RP

    line, to_s = _rail_line(rail), rail_s(rail)
    frame = RP.RouteFrame(np.array(line.coords), to_s)

    def to_xy(lon, lat):
        x, y = to_metric(lon, lat)
        return float(x), float(y)

    walk = LOGS / slug / "graph-log.json"
    probe_info = None
    if walk.exists():
        records, src, probes = json.loads(walk.read_text(encoding="utf-8"))["graph"], "pass walk (cached)", 0
    else:
        records = None
        probes_made = (LOGS / slug / "probe-records.json").exists() and not (LOGS / slug / "links-records.json").exists()
        if probes_made and not repick():
            # This Rail was selected from the probes before (its capture may have begun): the same records give
            # the same selection, where a links walk would pick differently.
            log("runs: this Rail was selected from metadata probes before; kept (JE_PANO_REPICK=1 to walk the links)")
        elif os.environ.get("JE_PANO_LINKS", "1") != "0":
            from .svlinks import LinksUnavailable
            try:
                records, probe_info = _links_records(rail, slug, frame, to_xy)
                probes = probe_info["requests"]["metadata"]
                src = f"Street View links (Map Tiles, {probes} metadata requests, {probe_info.get('seconds', 0)} s)"
            except (LinksUnavailable, LookupError) as e:
                log(f"runs: no Street View links ({e}); metadata probes instead")
        if records is None:
            records, probes, probe_info = _probe_records(rail, slug, frame, to_xy)
            src = f"metadata probes ({probes}, {probe_info.get('seconds', 0)} s)"
    fixed = {(st.get("dwellPano") or {}).get("panoId") for st in rail.get("stops", []) if isinstance(st.get("dwellPano"), dict)}
    extra = [{"id": c["panoId"], "lat": c.get("lat"), "lon": c.get("lon"), "month": c.get("date")} for c in cands]
    rc = RP.candidates(records, frame, to_xy, extra, fixed, lambda pid: has_capture(slug, pid))
    old_ids = {c["panoId"] for c in cands}
    before = sorted((c for c in rc if c.id in old_ids), key=lambda c: c.s)
    sel = RP.select(rc, frame, s_lo=0.0, s_hi=float(rail["samples"][-1]["s"]))
    out = [{"panoId": c.id, "firstS": round(c.s, 1), "date": c.month, "copyright": (records.get(c.id) or {}).get("copyright"),
            "lat": c.lat, "lon": c.lon, "run": c.run} for c in sel]
    info = {"source": src, "metadataProbes": probes, "probes": probe_info, "candidates": len(rc), "weights": vars(RP.Weights()),
            "before": RP.measures(before, frame), "after": RP.measures(sel, frame)}
    log(f"runs: {len(rc)} candidates from {src}; run changes {info['before']['runChanges']} -> "
        f"{info['after']['runChanges']}, date changes {info['before']['dateChanges']} -> {info['after']['dateChanges']}")
    return out, info


def _set_aside_blank(cap: Path, out: Path, ids) -> list[str]:
    """Captures whose views came back black (the pano answered OK but drew
    nothing; one Golden Gate pano did) are moved to <captures>/_blank/ with
    their stitched jpg, so the build captures them again. Returns their ids."""
    from PIL import Image, ImageStat

    from .capdir import capture_dir
    moved = []
    for pid in ids:
        views = [capture_dir(cap, pid) / f"{v}.png" for v in ("h0p0", "h90p0", "h180p0", "h270p0")]
        jpg = out / "panos" / f"{pid}.jpg"
        if all(v.exists() for v in views):
            if max(ImageStat.Stat(Image.open(v).convert("L")).mean[0] for v in views) >= 3:
                continue
        elif not jpg.exists() or ImageStat.Stat(Image.open(jpg).convert("L").resize((256, 128))).mean[0] >= 3:
            continue
        stamp = time.strftime("%Y%m%d-%H%M%S")
        if capture_dir(cap, pid).exists():
            (cap / "_blank").mkdir(exist_ok=True)
            capture_dir(cap, pid).rename(cap / "_blank" / f"{pid.rstrip('. ')}-{stamp}")
        if jpg.exists():
            jpg.rename(jpg.with_name(f"{pid}.blank-{stamp}.jpg"))
        moved.append(pid)
        log(f"{pid}: captured views are black; set aside for a new capture")
    return moved


def thin(cands: list[dict], spacing_m: float, keep: set) -> list[dict]:
    """A sparse tour (options.streetview "sparse"): along s, a pano only every spacing_m metres, plus every pano
    in keep (each stop's dwell pick: where the tour stands) and the route's first and last."""
    cs = sorted(cands, key=lambda c: c["firstS"])
    if len(cs) <= 2:
        return cs
    out, last = [], None
    for i, c in enumerate(cs):
        if c["panoId"] in keep or c.get("dwell") or i in (0, len(cs) - 1) or c["firstS"] - last >= spacing_m - 1e-6:
            out.append(c)
            last = c["firstS"]
    return out


def stops_select(cands: list[dict], rail: dict, keep: set, span_m: float = STOP_SPAN_M) -> list[dict]:
    """A drone-led tour's Street View panos: each stop's dwell pick (keep), the panos within span_m of a stop
    along the route, those along a foot spur (lanes often have none), and the route's first and last."""
    cs = sorted(cands, key=lambda c: c["firstS"])
    if len(cs) <= 2:
        return cs
    stop_s = [float(st["s"]) for st in rail.get("stops") or [] if st.get("s") is not None]
    spurs = spur_spans(rail)
    return [c for i, c in enumerate(cs)
            if i in (0, len(cs) - 1) or c["panoId"] in keep or c.get("dwell")
            or any(abs(c["firstS"] - x) <= span_m + 1e-6 for x in stop_s)
            or any(a - 1e-6 <= c["firstS"] <= b + 1e-6 for a, b in spurs)]


def stops_reach(cands: list[dict], rail: dict, key: str, meta=None, reach_m: float = STOP_REACH_M) -> tuple[list[dict], int, int]:
    """(cands, probes, added): a drone-led tour's stops with no Street View in their span (none within STOP_SPAN_M plus
    a probe step of the stop along the route) look further along the road: the route within reach_m either side of
    the stop is probed every SV_STEP_M as the coverage walk does (radius 15 m, official Google panos only), and the
    official panorama nearest the stop's standing point is taken (marked `dwell`, so stops_select keeps it and
    stop_panos can stand there). Three of the Kardamyli ride's five stops had no street view at all (2026-11-19). A
    single metadata call with a large radius is no use: it answers the nearest panorama, often a contributor's
    photosphere, which hides an official one behind it."""
    meta = meta or _sv_meta
    S = rail["samples"]
    every = max(1, round(SV_STEP_M / 5.0))
    have = {c["panoId"] for c in cands}
    out, probes, added = list(cands), 0, 0
    for st in rail.get("stops") or []:
        x = st.get("s")
        if x is None or any(abs(c["firstS"] - float(x)) <= STOP_SPAN_M + SV_STEP_M for c in out):
            continue
        best = None
        for i, p in enumerate(S):
            if i % every or abs(float(p["s"]) - float(x)) > reach_m + 1e-6:
                continue
            d = meta(key, p["lat"], p["lon"], 15, "outdoor")
            probes += 1
            if d.get("status") != "OK" or "Google" not in (d.get("copyright") or ""):
                continue
            gap = abs(float(p["s"]) - float(x))
            if best is None or gap < best[0]:
                loc = d.get("location") or {}
                best = (gap, {"panoId": d["pano_id"], "firstS": float(p["s"]), "date": d.get("date"),
                              "copyright": d.get("copyright"), "lat": loc.get("lat"), "lon": loc.get("lng"),
                              "dwell": True, "reachM": round(gap, 1)})
        if best and best[1]["panoId"] not in have:
            out.append(best[1])
            have.add(best[1]["panoId"])
            added += 1
    out.sort(key=lambda c: c["firstS"])
    return out, probes, added


def mapillary_spaced(cands: list[dict], stop_s: list[float], ends: tuple[float, float],
                     spacing_m: float = MLY_SPACING_M, span_m: float = STOP_SPAN_M) -> list[dict]:
    """The Mapillary panoramas a drone-led tour takes between its stops: candidates ({id, s, offsetM, ...}, within
    NEAR_M of the route) outside the stops' spans and the route's ends, at most one every spacing_m along s (the
    nearest to the route of those close together, by a first pass that keeps the first at least spacing_m on)."""
    lo, hi = ends
    ok = sorted((c for c in cands if lo + span_m < c["s"] < hi - span_m
                 and all(abs(c["s"] - x) > span_m for x in stop_s)), key=lambda c: (c["s"], c["offsetM"]))
    out = []
    for c in ok:
        if not out or c["s"] - out[-1]["s"] >= spacing_m - 1e-6:
            out.append(c)
    return out


def _mapillary_route_candidates(rail: dict, token: str, fetch=None) -> list[dict]:
    """Spherical Mapillary images within NEAR_M of the route: the Graph API by boxes along the route (cached by
    imagery.fetch_box, so a rerun asks nothing), each placed on the route's s."""
    from .imagery import fetch_box
    from .open_imagery import cells
    fetch = fetch or fetch_box
    line, to_s = _rail_line(rail), rail_s(rail)
    from .geo import to_lonlat
    buf_ll = shapely.transform(line.buffer(NEAR_M + 5.0), lambda c: np.column_stack(to_lonlat(c[:, 0], c[:, 1])))
    seen = {}
    for box in cells(buf_ll, MLY_CELL_DEG):
        for im in fetch(token, box, 0, buf_ll):
            if im.get("camera_type") in SPHERICAL or im.get("is_pano"):
                seen[im["id"]] = im
    out = []
    for im in seen.values():
        g = im.get("computed_geometry") or im.get("geometry")
        if not g:
            continue
        lon, lat = g["coordinates"]
        pt = Point(*to_metric(lon, lat))
        d = line.distance(pt)
        if d <= NEAR_M:
            out.append({"id": str(im["id"]), "lat": lat, "lon": lon, "s": round(to_s(line.project(pt)), 1),
                        "offsetM": round(d, 1), "capturedAt": im.get("captured_at"), "credit": im.get("creator")})
    return out


def mapillary_fill(rail: dict, out: Path, log=print, token_fn=None, candidates_fn=None, details_fn=None,
                   download_fn=None) -> tuple[list[dict], dict]:
    """(pano entries, info) for a drone-led tour's Mapillary panoramas between its stops (mapillary_spaced), their
    2048 px equirectangular thumbnails written to out/panos/<id>.jpg. Never fails the tour: no token, or Mapillary
    unreachable, is ([], {"available": False, "note"})."""
    token_fn = token_fn or (lambda: env("MAPILLARY_CLIENT_TOKEN"))
    try:
        token = token_fn()
    except LookupError:
        return [], {"available": False, "panos": 0,
                    "note": "no MAPILLARY_CLIENT_TOKEN in .env: built without Mapillary panoramas between the stops"}
    S = rail["samples"]
    stop_s = [float(st["s"]) for st in rail.get("stops") or [] if st.get("s") is not None]
    try:
        cands = (candidates_fn or _mapillary_route_candidates)(rail, token)
        picked = mapillary_spaced(cands, stop_s, (float(S[0]["s"]), float(S[-1]["s"])))
        details = (details_fn or (lambda ids: _mapillary_details(ids, False)))([c["id"] for c in picked]) if picked else {}
    except Exception as e:  # noqa: BLE001 - Mapillary is a free extra: the tour goes on without it
        return [], {"available": False, "panos": 0, "note": f"Mapillary did not answer ({type(e).__name__}): built without it"}
    download_fn = download_fn or _download
    (out / "panos").mkdir(parents=True, exist_ok=True)
    panos = []
    for c in picked:
        d = details.get(c["id"]) or {}
        if not d.get("url"):
            continue
        f = out / "panos" / f"mly-{c['id']}.jpg"
        if not f.exists():
            try:
                download_fn(d["url"], f)
            except Exception as e:  # noqa: BLE001
                log(f"mapillary: {c['id']} not fetched ({type(e).__name__}); skipped")
                continue
        creator = d.get("creator")
        creator = creator.get("username") if isinstance(creator, dict) else creator or c.get("credit")
        panos.append({"id": f"mly-{c['id']}", "mapillaryId": c["id"], "file": f"panos/mly-{c['id']}.jpg",
                      "lat": c["lat"], "lon": c["lon"], "s": c["s"], "offsetM": c["offsetM"],
                      "centerHeading": float(d.get("computed_compass_angle") or d.get("compass_angle") or 0.0),
                      "capturedAt": d.get("captured_at") or c.get("capturedAt"), "credit": creator,
                      "license": MLY_LICENSE, "width": int(d.get("width") or 2048), "height": int(d.get("height") or 1024),
                      "provider": "mapillary"})
    info = {"available": True, "panos": len(panos), "candidates": len(cands),
            "note": f"{len(panos)} Mapillary 360 panoramas between the stops (at most one every {MLY_SPACING_M:g} m, "
                    f"within {NEAR_M:g} m of the route; {len(cands)} candidates)"}
    return panos, info


def mapillary_count(rail: dict, token_fn=None, candidates_fn=None) -> dict:
    """Free and read-only: how many Mapillary 360 images lie within NEAR_M of a route, and how many a drone-led tour
    would take (mapillary_spaced), without building anything. Counts the Graph API requests it made (boxes already
    in the cache cost none). The route's metric CRS must be the process's (JE_METRIC_CRS = rail.metricCrs)."""
    from . import geo
    from .open_imagery import cells
    crs = rail.get("metricCrs")
    if crs and crs != geo.METRIC_CRS:
        raise SystemExit(f"this route is in {crs}: run with JE_METRIC_CRS={crs} (now {geo.METRIC_CRS})")
    token = (token_fn or (lambda: env("MAPILLARY_CLIENT_TOKEN")))()
    calls = {"n": 0}
    real_get = net.get

    def counted(*a, **k):
        calls["n"] += 1
        return real_get(*a, **k)
    line = _rail_line(rail)
    buf_ll = shapely.transform(line.buffer(NEAR_M + 5.0), lambda c: np.column_stack(geo.to_lonlat(c[:, 0], c[:, 1])))
    boxes = sum(1 for _ in cells(buf_ll, MLY_CELL_DEG))
    t0 = time.time()
    net.get = counted
    try:
        cands = (candidates_fn or _mapillary_route_candidates)(rail, token)
    finally:
        net.get = real_get
    S = rail["samples"]
    stop_s = [float(st["s"]) for st in rail.get("stops") or [] if st.get("s") is not None]
    picked = mapillary_spaced(cands, stop_s, (float(S[0]["s"]), float(S[-1]["s"])))
    years = {}
    for c in cands:
        if c.get("capturedAt"):
            y = datetime.fromtimestamp(c["capturedAt"] / 1000, timezone.utc).year
            years[y] = years.get(y, 0) + 1
    return {"route": rail.get("slug"), "lengthKm": round(float(S[-1]["s"]) / 1000.0, 2), "stops": len(stop_s),
            "spherical360Within15m": len(cands), "droneLedPicks": len(picked),
            "byYear": dict(sorted(years.items())), "boxes": boxes, "requests": calls["n"],
            "seconds": round(time.time() - t0, 1)}


def _download(url: str, dst: Path) -> None:
    r = net.get(url, timeout=120)
    r.raise_for_status()
    tmp = dst.with_suffix(".part.jpg")
    tmp.write_bytes(r.content)
    tmp.replace(dst)


def spread_order(cands: list[dict], missing: list[dict]) -> list[dict]:
    """The missing candidates coarse to fine (the inset's capture, 2026-11-23): every 4th candidate of the route
    first (about 80 m apart at 20 m), then every 2nd, then the rest, each in route order, so a capture the pools cut
    short still covers the whole route evenly."""
    rank = {c["panoId"]: (0 if i % 4 == 0 else 1 if i % 2 == 0 else 2, i) for i, c in enumerate(cands)}
    return sorted(missing, key=lambda c: rank.get(c["panoId"], (3, 0)))


def build_streetview(slug: str, name: str | None = None, face: int = 1024, dry_run: bool = False,
                     refresh: bool = False, newer: bool = False, passes: bool = False,
                     base: str | None = None, runs: bool | None = None, spacing_m: float | None = None,
                     pools: bool = False, stops_only: bool = False) -> Path | dict:
    """base: a sibling package (--name X --base <slug>-streetview) starts from that package when X has none
    yet: its panos, positions and stitched jpgs (copied, never changed), so a second selection of the same
    Rail sits beside the first for a side-by-side.
    spacing_m: a sparse tour, one pano every spacing_m along the route (thin()); a frozen selection is kept.
    pools: the missing panos are shared across Google's free pools in order (engine/svpools.py): dynamic (the browser
    capture) up to budget.STOP_AT, then Street View tiles, then Street View Static, by today's room in each; each pano's
    provider goes to logs/<slug>/sources.json and the package. Panos no pool can take today raise PoolsExhausted
    after the others are fetched (a rerun resumes); without pools, every missing pano is a dynamic capture (as before).
    stops_only: a drone-led tour (stops_select, then mapillary_fill between the stops; layout "drone-led")."""
    import shutil
    import subprocess

    from .stitch import stitch

    t0 = time.time()
    rail = json.loads((ROOT / "rails" / f"{slug}.json").read_text(encoding="utf-8"))
    name = name or f"{slug}-streetview"
    prev = _previous_panos(name)
    own_package = bool(prev)
    if not prev and base and base != name:
        prev = _previous_panos(base)
        log(f"{name}: no package yet; starting from {base} ({len(prev)} panos), which is left unchanged")
    if runs is None:
        runs = os.environ.get("JE_PANO_RULE") == "runs"
    # A tour with its panoramas captured keeps its selection on any later Go or estimate (its clips are keyed
    # to those picks); a re-pick only on purpose: JE_PANO_REPICK=1, --refresh or --newer.
    frozen = bool(runs and own_package and not refresh and not newer and not passes and not repick())
    frozen_dwell = None
    if frozen:
        cands, frozen_dwell = _frozen_selection(name)
        probes, swaps = 0, []
        log(f"runs: {name} already has its panoramas: its {len(cands)} picks are kept (JE_PANO_REPICK=1 to re-pick)")
    elif refresh and not newer and prev:
        cands, probes, swaps = _package_candidates(prev, rail)
    else:
        cands, probes, swaps = (_streetview_candidates(rail, newer, windows=stops_windows(rail)) if stops_only
                                else _streetview_candidates(rail, newer))
    count = lambda pre: sum(w["action"].startswith(pre) for w in swaps)  # noqa: E731
    log(f"{len(cands)} distinct official Street View panos selected for {slug} ({probes} extra metadata probes, "
        f"{count('re-resolved')} retired ids re-resolved, {count('dropped; id retired')} dropped; "
        f"{count('replaced')} old panos replaced by newer, {count('dropped; newer')} dropped; "
        f"{count('kept captured')} captured panos kept over re-published ids; "
        f"{count('dropped; duplicate')} duplicates under {DEDUPE_M:.0f} m dropped)")
    pass_info = runs_info = None
    if passes:
        cands, pass_info = _pass_select(cands, rail, slug)
    elif runs and not frozen:
        cands, runs_info = _runs_select(cands, rail, slug)
    if frozen:
        runs_info = {"source": "kept: the package's own selection", "frozen": True, "panos": len(cands)}
    if stops_only and not frozen:
        cands, n_reach, added = stops_reach(cands, rail, env("GOOGLE_MAPS_SERVER_API_KEY"))
        probes += n_reach
        log(f"drone-led: {added} stops without street view in their span took the nearest panorama within "
            f"{STOP_REACH_M:g} m ({n_reach} probes)")
    dwell = frozen_dwell if frozen else _dwell_panos(rail, cands, prev, **({"layout": "drone-led"} if stops_only else {}))
    if spacing_m and not frozen:
        keep = {p["panoId"] for p in (dwell or {}).values() if isinstance(p, dict) and p.get("panoId")}
        before = len(cands)
        cands = thin(cands, float(spacing_m), keep)
        log(f"sparse: one pano every {spacing_m:g} m and each stop's dwell pick: {len(cands)} of {before} kept")
    if stops_only and not frozen:
        keep = {p["panoId"] for p in (dwell or {}).values() if isinstance(p, dict) and p.get("panoId")}
        before = len(cands)
        cands = stops_select(cands, rail, keep)
        log(f"drone-led: the panos within {STOP_SPAN_M:g} m of each stop and the route's ends: {len(cands)} of {before} kept")
    if dry_run:
        cap = ROOT / "data" / "captures" / slug
        ids = {c["panoId"] for c in cands}
        return {"slug": slug, "refresh": refresh, "newer": newer, "selected": len(cands), "metadataProbes": probes,
                "vsPackage": {"before": len(prev), "after": len(cands),
                              "added": sorted(ids - set(prev)), "removed": sorted(set(prev) - ids),
                              "needCapture": sorted(i for i in ids if not has_capture(slug, i))},
                "newerSwaps": swaps, "dwellPanos": dwell, "passes": pass_info, "runs": runs_info,
                "panos": [{k: c.get(k) for k in ("panoId", "firstS", "date", "dwell")} for c in cands]}
    cap = ROOT / "data" / "captures" / slug
    cap.mkdir(parents=True, exist_ok=True)
    blank = _set_aside_blank(cap, PACKAGES / name, [c["panoId"] for c in cands])
    logs = LOGS / slug
    logs.mkdir(parents=True, exist_ok=True)
    t1 = time.time()
    missing = [c for c in cands if not has_capture(slug, c["panoId"])]
    if os.environ.get("JE_CAPTURE_SPREAD") == "1":
        missing = spread_order(cands, missing)
    # JE_CAPTURE_BATCH=N: at most N of them this run (a rerun resumes with the rest): with JE_DROP_RAW=1 below, the
    # raw views on disk never exceed a batch's (about 12 MB a pano from the dynamic capture; 2026-11-21, a dense tour).
    batch = int(os.environ.get("JE_CAPTURE_BATCH") or 0)
    if batch > 0 and len(missing) > batch:
        log(f"capture batch: {batch} of {len(missing)} missing panos this run")
        missing = missing[:batch]
    sources_file = logs / "sources.json"
    share = None
    if pools and missing:
        from . import svpools as SP
        share = SP.assign(missing, SP.allowance())
        log(f"pools: {len(share['dynamic'])} by dynamic, {len(share['tiles'])} by tiles, {len(share['static'])} by static, "
            f"{len(share['left'])} left for later")
        missing = share["dynamic"]
    # Only the missing panos: the driver skips a pano by its raw views alone, and a pano whose raw views were
    # recycled after stitching would be shown (billed) again (the Key Highway sibling run, 2026-11-04).
    (logs / "job.json").write_text(json.dumps({"face": face, "panos": missing}), encoding="utf-8")
    if missing:
        # Keep the previous run's log: it is the billing record (engine/budget.py), and the driver overwrites it.
        old_log = logs / "capture-log.json"
        if old_log.exists():
            started = (json.loads(old_log.read_text(encoding="utf-8")).get("startedAt") or "")[:19]
            stamp = started.replace(":", "").replace("-", "") or time.strftime("%Y%m%dT%H%M%S")
            old_log.rename(logs / f"capture-log-{stamp}.json")
        # Resumable: the driver skips panos whose views are all on disk.
        subprocess.run(["node", str(ROOT / "player" / "scripts" / "sv_capture.mjs"), "capture", str(logs / "job.json"), str(cap),
                        str(logs)], check=True)
    elif not share:
        log("all panos already captured; stitching only")
    if share:
        left = list(share["left"])
        for pool in ("tiles", "static"):
            if share[pool]:
                got, rest = SP.fetch_into(share[pool], pool, PACKAGES / name / "panos", sources_file,
                                          env("GOOGLE_MAPS_SERVER_API_KEY"), log=log)
                log(f"pools: {len(got)} of {len(share[pool])} by {pool}")
                left += rest
        if left:
            raise SP.PoolsExhausted(len(left), [c["panoId"] for c in left])
    capture_s = time.time() - t1
    # The last capture run's log (an older one may still sit in data/captures); none: positions come from the package.
    caplog_path = next((f for f in (logs / "capture-log.json", cap / "capture-log.json") if f.exists()), None)
    caplog = json.loads(caplog_path.read_text(encoding="utf-8")) if caplog_path else {"panos": []}
    shown = {r["panoId"]: r for r in caplog["panos"] if r.get("status") == "OK"}
    out = PACKAGES / name
    (out / "panos").mkdir(parents=True, exist_ok=True)
    line, to_s = _rail_line(rail), rail_s(rail)
    panos, bytes_, t2 = [], 0, time.time()
    sources = json.loads(sources_file.read_text(encoding="utf-8")) if sources_file.exists() else {}
    from .capdir import capture_dir
    for c in cands:
        pdir = capture_dir(cap, c["panoId"])  # (an id ending in "." too: engine/capdir.py)
        if not has_capture(slug, c["panoId"]):
            continue
        f = out / "panos" / f"{c['panoId']}.jpg"
        src = stitched_jpg(c["panoId"], exclude=name)
        if not f.exists() and src and not (pdir / "h315p-45.png").exists():  # fresh raw views win (a re-capture)
            tmp = f.with_suffix(".part.jpg")
            shutil.copy2(src, tmp)
            tmp.replace(f)
        if not f.exists():
            im, _ = stitch(pdir, 4 * face)
            tmp = f.with_suffix(".part.jpg")
            im.save(tmp, quality=88, format="JPEG")
            tmp.replace(f)  # atomic: an interrupted stitch never leaves a file that looks done
        if os.environ.get("JE_DROP_RAW") == "1" and f.exists() and (pdir / "h315p-45.png").exists():
            shutil.rmtree(pdir)  # the raw views, once stitched (has_capture then finds the jpg in this package)
        bytes_ += f.stat().st_size
        # Position and description: this run's capture, else the previous package (an earlier capture run),
        # else the selection, else metadata by id, else the Rail sample.
        src = sources.get(c["panoId"]) or {}  # a pano from tiles or static (svpools): its provider, size, place
        r = shown.get(c["panoId"]) or prev.get(c["panoId"]) or src
        lat, lon = r.get("lat") or c["lat"], r.get("lon") or c["lon"]
        if lat is None:
            # Captured in an earlier run: ask the free metadata endpoint by pano id.
            loc = (_sv_meta_pano(c["panoId"]).get("location") or {})
            lat, lon = loc.get("lat"), loc.get("lng")
        if lat is None:
            S = rail["samples"]
            k = min(range(len(S)), key=lambda j: abs(S[j]["s"] - c["firstS"]))
            lat, lon = S[k]["lat"], S[k]["lon"]
        pt = Point(*to_metric(lon, lat))
        panos.append({"id": c["panoId"], "file": f"panos/{c['panoId']}.jpg", "lat": lat, "lon": lon,
                      "s": round(to_s(line.project(pt)), 1), "offsetM": round(line.distance(pt), 1),
                      "centerHeading": float(src.get("centerHeading", 0.0)),
                      "capturedAt": src.get("date") or c.get("date"), "credit": c.get("copyright"),
                      "description": r.get("description"),
                      **({"passId": c["passId"]} if c.get("passId") else {}),
                      **({"sourcePanoId": src["sourcePanoId"]} if src.get("sourcePanoId") else {}),
                      "width": int(src.get("width") or (prev.get(c["panoId"]) or {}).get("width") or 4 * face),
                      "height": int(src.get("height") or (prev.get(c["panoId"]) or {}).get("height") or 2 * face),
                      "provider": src.get("provider") or (prev.get(c["panoId"]) or {}).get("provider") or "streetview",
                      **({"contributor": True} if c.get("contributor") or (prev.get(c["panoId"]) or {}).get("contributor")
                         else {})})
    mly_info = None
    if stops_only:
        mly, mly_info = mapillary_fill(rail, out, log)
        log(f"drone-led: {mly_info['note']}")
        have_ids = {p["id"] for p in panos}
        panos += [p for p in mly if p["id"] not in have_ids]
    panos.sort(key=lambda p: p["s"])
    stitch_s = time.time() - t2
    have = {p["id"]: p for p in panos}
    rail = {**rail, "stops": [{**st, "dwellPano": _placed(dwell[st["id"]], have[dwell[st["id"]]["panoId"]], st)}
                              if dwell.get(st.get("id")) and dwell[st["id"]]["panoId"] in have else st
                              for st in rail["stops"]]}
    state = caplog.get("state") or {}
    package = {
        "format": FORMAT,
        "name": name,
        "provider": "streetview",
        "createdAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "attribution": ["Imagery: © Google Street View (dates per panorama)",
                        *(["Imagery: Street View contributors' photospheres (photographer per panorama)"]
                          if any(p.get("contributor") for p in panos) else []),
                        *(["Imagery: Mapillary contributors, CC BY-SA 4.0 (creator per panorama)"]
                          if any(p.get("provider") == "mapillary" for p in panos) else []),
                        *rail["provenance"]["attribution"]],
        "layout": "drone-led" if stops_only else "street",
        "license": "Google Street View imagery, captured for the owner's personal, private offline use only; "
                   "never commit, publish, upload or share",
        "resolution": f"{4 * face}",
        "rail": {k: rail[k] for k in ("version", "slug", "title", "samples", "stops", "streets", "spurs", "heightDatum",
                                      "stats")
                 if k in rail},
        "panos": panos,
        "stats": {"panos": len(panos), "selected": len(cands), "bytes": bytes_,
                  "coveredSpanM": round(panos[-1]["s"] - panos[0]["s"], 1) if panos else 0,
                  "metadataProbes": probes, "newerSwaps": swaps, **({"passes": pass_info} if pass_info else {}),
                  **({"runs": runs_info} if runs_info else {}),
                  **({"blankRecaptured": blank} if blank else {}),
                  **({"mapillary": mly_info} if mly_info else {}),
                  "streetViewPanoramaObjects": state.get("objects"), "panoChanges": state.get("panoChanges"),
                  "googleRequests": caplog.get("requests"), "captureWallS": round(capture_s, 1),
                  "stitchS": round(stitch_s, 1),
                  "rawCaptureBytes": sum(f.stat().st_size for f in cap.rglob("*.png")),
                  "seconds": round(time.time() - t0, 1)},
    }
    # Atomic: a render reading package.json mid-rebuild sees the old file or the new one, never half.
    tmp = out / "package.part.json"
    tmp.write_text(json.dumps(package, ensure_ascii=False), encoding="utf-8")
    tmp.replace(out / "package.json")
    log(f"wrote {out} ({len(panos)} panos, {bytes_ / 1e6:.1f} MB)")
    try:
        from .storycard import ensure as story_cards
        cards = story_cards(name)  # once per package: the cards unfilmed stops dwell on
        log(f"story cards: {sum(c['kind'] == 'photo' for c in cards.values())} photo, "
            f"{sum(c['kind'] == 'map' for c in cards.values())} map")
    except Exception as e:  # noqa: BLE001 - a card can be fetched later (package --story-cards) or at render time
        log(f"story cards not fetched: {e}")
    return out


def build(slug: str, provider: str = "mapillary", original: bool = False, name: str | None = None,
          dry_run: bool = False, refresh: bool = False, newer: bool = False, passes: bool = False,
          base: str | None = None, runs: bool | None = None, spacing_m: float | None = None,
          pools: bool = False, stops_only: bool = False) -> Path | dict:
    if provider == "streetview":
        if refresh or newer:
            from . import imagery
            imagery.REFRESH = True
        return build_streetview(slug, name, dry_run=dry_run, refresh=refresh or newer, newer=newer, passes=passes,
                                base=base, runs=runs, spacing_m=spacing_m, pools=pools, stops_only=stops_only)
    if provider != "mapillary":
        raise SystemExit(f"unknown provider {provider}")
    t0 = time.time()
    rail = json.loads((ROOT / "rails" / f"{slug}.json").read_text(encoding="utf-8"))
    cands = _mapillary_candidates(rail)
    log(f"{len(cands)} spherical Mapillary panoramas within {NEAR_M:.0f} m of {slug}")
    details = _mapillary_details([c["id"] for c in cands], original)
    name = name or f"{slug}-mapillary"
    out = PACKAGES / name
    (out / "panos").mkdir(parents=True, exist_ok=True)
    panos, downloaded, bytes_ = [], 0, 0
    for c in cands:
        d = details.get(c["id"])
        if not d or not d.get("url"):
            continue
        f = out / "panos" / f"{c['id']}.jpg"
        if not f.exists():
            r = net.get(d["url"], timeout=120)
            r.raise_for_status()
            f.write_bytes(r.content)
            downloaded += 1
            time.sleep(0.2)
        bytes_ += f.stat().st_size
        heading = d.get("computed_compass_angle")
        if heading is None:
            heading = d.get("compass_angle") or 0.0
        panos.append({**c, "file": f"panos/{c['id']}.jpg", "centerHeading": round(float(heading), 2),
                      "capturedAt": d.get("captured_at"), "credit": (d.get("creator") or {}).get("username"),
                      "width": d.get("width"), "height": d.get("height"), "provider": "mapillary"})
    package = {
        "format": FORMAT,
        "name": name,
        "provider": provider,
        "createdAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "attribution": ["Imagery: Mapillary contributors, CC BY-SA 4.0", *rail["provenance"]["attribution"]],
        "license": "Mapillary imagery CC BY-SA 4.0; personal use; keep attribution with any derivative",
        "resolution": "original" if original else "2048",
        "rail": {k: rail[k] for k in ("version", "slug", "title", "samples", "stops", "streets", "spurs", "heightDatum",
                                      "stats")
                 if k in rail},
        "panos": panos,
        "stats": {"panos": len(panos), "downloaded": downloaded, "bytes": bytes_,
                  "coveredSpanM": round(panos[-1]["s"] - panos[0]["s"], 1) if panos else 0,
                  "seconds": round(time.time() - t0, 1)},
    }
    (out / "package.json").write_text(json.dumps(package, ensure_ascii=False), encoding="utf-8")
    log(f"wrote {out} ({len(panos)} panos, {bytes_ / 1e6:.1f} MB, {downloaded} downloaded)")
    return out


def resync(name: str, write: bool = False) -> dict:
    """Recompute every pano's s in the Rail's own frame (rail_s) from its
    position, drop duplicates under DEDUPE_M (their jpgs stay on disk), and,
    for Street View, each stop's dwell pick from the panos the package
    already has (no capture, no probes). Positions, files and every other
    field stay. Returns the before/after per pano and per stop."""
    from .stop_panos import choose

    path = PACKAGES / name / "package.json"
    pkg = json.loads(path.read_text(encoding="utf-8"))
    rail = pkg["rail"]
    line, to_s = _rail_line(rail), rail_s(rail)
    before = {p["id"]: p["s"] for p in pkg["panos"]}
    for p in pkg["panos"]:
        p["s"] = round(to_s(line.project(Point(*to_metric(p["lon"], p["lat"])))), 1)
    protect = {(st.get("dwellPano") or {}).get("panoId") for st in rail["stops"]}
    items = [{"id": p["id"], "lat": p["lat"], "lon": p["lon"], "date": p.get("capturedAt"), "s": p["s"], "pano": p}
             for p in pkg["panos"]]
    kept, dups = _dedupe_close(items, protect=protect)
    pkg["panos"] = sorted((k["pano"] for k in kept), key=lambda p: p["s"])
    if dups:
        pkg["stats"]["panos"] = len(pkg["panos"])
        pkg["stats"]["duplicatesDropped"] = pkg["stats"].get("duplicatesDropped", []) + dups
    if pkg["panos"]:
        pkg["stats"]["coveredSpanM"] = round(pkg["panos"][-1]["s"] - pkg["panos"][0]["s"], 1)
    shift = [p["s"] - before[p["id"]] for p in pkg["panos"]] or [0.0]
    stops = []
    if pkg.get("provider") == "streetview":
        have = {p["id"]: p for p in pkg["panos"]}
        picks = {r["stop"]: r["dwellPano"] for r in choose(pkg, None, package_only=True)}
        for st in rail["stops"]:
            old = st.get("dwellPano")
            new = picks.get(st.get("id"))
            if new and new["panoId"] in have:
                st["dwellPano"] = _placed(new, have[new["panoId"]], st)
            elif old and old["panoId"] in have:
                st["dwellPano"] = _placed(old, have[old["panoId"]], st)
            stops.append({"stop": st.get("title"), "stopS": st["s"], "before": old, "after": st.get("dwellPano")})
    if write:
        tmp = path.with_name("package.part.json")
        tmp.write_text(json.dumps(pkg, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    return {"name": name, "panos": len(pkg["panos"]), "duplicates": dups, "shiftM": {"min": round(min(shift), 1), "max": round(max(shift), 1),
            "mean": round(sum(shift) / len(shift), 1)} if shift else None, "stops": stops}
