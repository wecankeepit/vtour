"""Imagery index: the best Mapillary image per Rail sample, plus Street View
metadata (pano id only, free endpoint) for gaps.

Follows docs/PLAN.md "Imagery index":
1. Buffer the Rail by 25 m, cover it with 0.001-degree cells, one Graph API
   `images` call per cell (split into quarters past SPLIT_AT images). Not
   map tiles: the Graph API answers a box of 0.0025 degrees or more with a
   silent subset well under the limit (a zoom-14 tile found 0 of 125 images
   on one Mount Vernon block; measured 2026-11-04).
2. Keep images under 15 m from a sample whose heading is within 45 degrees of
   the Rail heading, or 360 images at any heading.
3. Score distance, heading alignment, recency and 360; choose per sample by
   dynamic programming with a continuity bonus for staying on one sequence
   and a ban on stepping backwards along the Rail inside a sequence.
4. Gaps are runs of samples over 40 m with no image. Street View metadata is
   probed every 10 m wherever Mapillary has no image; a key or quota error stops
   the pass and is recorded (route-streetview-video rule: systemic errors are
   fatal, not gaps). Stops get indoor panoramas from engine/indoor_panos.json.
5. Panoramax and KartaView (engine/open_imagery.py) are recorded beside it:
   per sample the nearest picture within 15 m (id, date, 360 or not), and
   their metres in the coverage report. Nothing is fetched.

Only ids, sequence ids, capture times, geometry and contributor names are
stored. Never image bytes or thumbnail URLs (those are temporary anyway).
"""
from __future__ import annotations

import json
import math
import re
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import shapely
from shapely.geometry import LineString

from . import net
from .geo import to_lonlat, to_metric

ROOT = Path(__file__).resolve().parents[1]
GRAPH = "https://graph.mapillary.com/images"
SV_META = "https://maps.googleapis.com/maps/api/streetview/metadata"
FIELDS = "id,sequence,captured_at,is_pano,compass_angle,computed_compass_angle,geometry,computed_geometry,camera_type,creator"
ZOOM = 14
BUFFER_M = 25.0
MAX_DIST_M = 15.0
MAX_ANGLE = 45.0
GAP_M = 40.0
SV_STEP_M = 10.0
LIMIT = 2000
CELL_DEG = 0.001  # Graph API bbox size that comes back complete
SPLIT_AT = 1000
FATAL_SV = {"REQUEST_DENIED", "OVER_QUERY_LIMIT", "INVALID_REQUEST", "OVER_DAILY_LIMIT"}


def log(msg):
    print(f"[index] {msg}", file=sys.stderr, flush=True)


def env_file() -> Path:
    """The .env with the keys: this checkout's, else the shared root's (a worktree has none of its own)."""
    import os
    own = ROOT / ".env"
    shared = Path(os.environ.get("JE_SHARED_ROOT") or ROOT) / ".env"
    return own if own.exists() else shared


def env(name: str) -> str:
    m = re.search(rf"^{name}=(.*)$", env_file().read_text(encoding="utf-8"), re.M)
    if not m or not m.group(1).strip():
        raise LookupError(f"{name} is not set in .env")
    return m.group(1).strip()


# --- tiles -------------------------------------------------------------------

def tile_of(lon, lat, z=ZOOM):
    n = 2 ** z
    x = int((lon + 180) / 360 * n)
    y = int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)
    return x, y


def tile_bounds(x, y, z=ZOOM):
    n = 2 ** z
    lon0, lon1 = x / n * 360 - 180, (x + 1) / n * 360 - 180
    lat0 = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + 1) / n))))
    lat1 = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    return lon0, lat0, lon1, lat1


def fetch_box(token, box, depth=0, clip=None) -> list[dict]:
    w, s, e, n = box
    if clip is not None and not shapely.box(*box).intersects(clip):
        return []
    params = {"bbox": f"{w:.6f},{s:.6f},{e:.6f},{n:.6f}", "fields": FIELDS, "limit": LIMIT}
    # The token is sent with the request but kept out of the cache key.
    key = GRAPH + "?" + json.dumps(params, sort_keys=True)
    p = net.cache_path("mapillary", key)
    too_much = False
    if p.exists():
        data = json.loads(p.read_text(encoding="utf-8"))
    else:
        r = net.get(GRAPH, params={**params, "access_token": token}, timeout=60)
        if r.status_code >= 500:
            r = net.get(GRAPH, params={**params, "access_token": token}, timeout=60)
        # Dense boxes answer 500 ("reduce the amount of data" or "unknown error"):
        # split them like a full one.
        too_much = r.status_code >= 500
        if r.status_code != 200 and not (too_much and depth < 4):
            raise RuntimeError(f"Mapillary Graph API {r.status_code}: {r.text[:300]}")
    if too_much:
        data = []
    else:
        if not p.exists():
            data = r.json().get("data", [])
            # Keep only what the index needs: ids, geometry, times, creator name.
            data = [{k: d.get(k) for k in FIELDS.split(",")} for d in data]
            for d in data:
                d["creator"] = (d.get("creator") or {}).get("username")
            p.write_text(json.dumps(data), encoding="utf-8")
    if too_much or (len(data) >= SPLIT_AT and depth < 4):
        mx, my = (w + e) / 2, (s + n) / 2
        out = []
        for b in ((w, s, mx, my), (mx, s, e, my), (w, my, mx, n), (mx, my, e, n)):
            out += fetch_box(token, b, depth + 1, clip)
        return out
    return data


# --- scoring -----------------------------------------------------------------

def angle_diff(a, b):
    return np.abs((np.asarray(a) - np.asarray(b) + 180) % 360 - 180)


def choose_geometry(images, line):
    """Pick geometry or computed_geometry by which sits closer to the Rail
    (median over images that have both). PLAN.md: one forum report found the
    computed field worse in places, so measure rather than assume."""
    both = [im for im in images if im.get("geometry") and im.get("computed_geometry")]
    if not both:
        return "geometry", {}
    stats = {}
    for field in ("geometry", "computed_geometry"):
        c = np.array([im[field]["coordinates"] for im in both])
        x, y = to_metric(c[:, 0], c[:, 1])
        d = shapely.distance(line, shapely.points(np.asarray(x), np.asarray(y)))
        near = d[d < 30]
        stats[field] = {"medianM": round(float(np.median(near)), 2) if near.size else None, "within30m": int(near.size)}
    g, cg = stats["geometry"]["medianM"], stats["computed_geometry"]["medianM"]
    pick = "computed_geometry" if (cg is not None and (g is None or cg <= g)) else "geometry"
    return pick, stats


def index(rail: dict) -> dict:
    token = env("MAPILLARY_CLIENT_TOKEN")
    samples = rail["samples"]
    lon = np.array([p["lon"] for p in samples])
    lat = np.array([p["lat"] for p in samples])
    s = np.array([p["s"] for p in samples])
    hdg = np.array([p["heading"] for p in samples])
    sx, sy = (np.asarray(v) for v in to_metric(lon, lat))
    line = LineString(np.column_stack([sx, sy]))

    # 1. Small cells over the buffered Rail.
    from .open_imagery import cells
    buf_ll = shapely.transform(line.buffer(BUFFER_M), lambda c: np.column_stack(to_lonlat(c[:, 0], c[:, 1])))
    boxes = list(cells(buf_ll, CELL_DEG))
    images: dict[str, dict] = {}
    for b in boxes:
        for im in fetch_box(token, b, clip=buf_ll):
            images[im["id"]] = im
    images_l = list(images.values())
    log(f"{len(boxes)} cells of {CELL_DEG} deg, {len(images_l)} images")

    field, geo_stats = choose_geometry(images_l, line)
    log(f"geometry field: {field} {geo_stats}")
    pts = [im for im in images_l if im.get(field) or im.get("geometry")]
    c = np.array([(im.get(field) or im["geometry"])["coordinates"] for im in pts])
    ix, iy = (np.asarray(v) for v in to_metric(c[:, 0], c[:, 1]))
    near = shapely.distance(line, shapely.points(ix, iy)) <= BUFFER_M
    pts = [im for im, k in zip(pts, near) if k]
    ix, iy = ix[near], iy[near]
    along = np.array([line.project(shapely.Point(a, b)) for a, b in zip(ix, iy)])
    comp = np.array([im.get("computed_compass_angle") if im.get("computed_compass_angle") is not None
                     else (im.get("compass_angle") or 0.0) for im in pts])
    pano = np.array([bool(im.get("is_pano")) for im in pts])
    now_ms = datetime.now(timezone.utc).timestamp() * 1000
    age_y = np.array([(now_ms - (im.get("captured_at") or 0)) / 3.156e10 for im in pts])
    recency = np.clip(1 - age_y / 10, 0, 1)

    # 2. Candidates per sample: images within 15 m with acceptable heading.
    cands: list[list[tuple[int, float]]] = []
    for i in range(len(samples)):
        d = np.hypot(ix - sx[i], iy - sy[i])
        ok = np.flatnonzero(d <= MAX_DIST_M)
        row = []
        for k in ok:
            ang = float(angle_diff(comp[k], hdg[i]))
            if not pano[k] and ang > MAX_ANGLE:
                continue
            align = 1.0 if pano[k] else math.cos(math.radians(ang))
            score = 0.45 * (1 - d[k] / MAX_DIST_M) + 0.3 * align + 0.15 * recency[k] + (0.1 if pano[k] else 0)
            row.append((int(k), float(score)))
        row.sort(key=lambda r: -r[1])
        cands.append(row[:12])

    # 3. Dynamic programming over samples; state = chosen image or none (-1).
    SAME_SEQ, SAME_IMG, SWITCH = 0.35, 0.15, -0.05
    back: list[dict] = []
    best_prev = {-1: (0.0, None)}
    for i, row in enumerate(cands):
        cur = {}
        states = [(-1, 0.0)] + row
        for k, base in states:
            best = (-1e9, None)
            for pk, (pscore, _) in best_prev.items():
                t = 0.0
                if k >= 0 and pk >= 0:
                    if k == pk:
                        t = SAME_IMG
                    elif pts[k]["sequence"] == pts[pk]["sequence"]:
                        # Same sequence must not step backwards along the Rail.
                        t = SAME_SEQ if along[k] >= along[pk] - 2 else -1.0
                    else:
                        t = SWITCH
                v = pscore + base + t
                if v > best[0]:
                    best = (v, pk)
            cur[k] = best
        back.append({k: v[1] for k, v in cur.items()})
        best_prev = cur
    k = max(best_prev, key=lambda kk: best_prev[kk][0])
    chosen = [None] * len(samples)
    for i in range(len(samples) - 1, -1, -1):
        chosen[i] = k
        k = back[i][k]

    # 4. Write per-sample image refs; find gaps.
    covered = np.array([c_ is not None and c_ >= 0 for c_ in chosen])
    seg = np.diff(s, append=s[-1])
    for i, k in enumerate(chosen):
        samples[i].pop("image", None)
        samples[i].pop("fallback", None)
        if k is not None and k >= 0:
            im = pts[k]
            samples[i]["image"] = {
                "provider": "mapillary", "id": im["id"], "sequence": im["sequence"], "pano": bool(im.get("is_pano")),
                "capturedAt": im.get("captured_at"), "creator": im.get("creator"),
                "compass": round(float(comp[k]), 1), "distM": round(float(np.hypot(ix[k] - sx[i], iy[k] - sy[i])), 1)}
    gaps, i = [], 0
    while i < len(samples):
        if covered[i]:
            i += 1
            continue
        j = i
        while j + 1 < len(samples) and not covered[j + 1]:
            j += 1
        if s[j] - s[i] + seg[j] >= GAP_M:
            gaps.append({"s0": float(s[i]), "s1": float(s[j]), "lengthM": round(float(s[j] - s[i] + seg[j]), 1),
                         "i0": i, "i1": j})
        i = j + 1

    # 5. Street View metadata for gap samples every 10 m (free, no panorama loads).
    sv = streetview_fallback(samples, covered)
    sv["indoor"] = indoor_stops(rail.get("stops", []))

    # 6. Panoramax and KartaView beside it (coverage only).
    others = open_sources(samples, buf_ll, sx, sy, seg)

    covered_m = float(seg[covered].sum())
    sv_m = float(sum(seg[i] for i, p in enumerate(samples) if not covered[i] and p.get("fallback")))
    sv_official_m = float(sum(seg[i] for i, p in enumerate(samples)
                              if not covered[i] and p.get("fallback", {}).get("official")))
    total = float(s[-1])
    seqs = {p["image"]["sequence"] for p in samples if p.get("image")}
    creators = sorted({p["image"]["creator"] for p in samples if p.get("image") and p["image"].get("creator")})
    uncovered = total - covered_m - sv_m
    rail["imagery"] = {
        "indexedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "provider": "mapillary",
        "license": "Mapillary imagery CC BY-SA 4.0",
        "geometryField": field, "geometryComparison": geo_stats,
        "cells": len(boxes), "cellDeg": CELL_DEG, "imagesInCells": len(images_l), "imagesNearRail": len(pts),
        "coverage": {"totalM": round(total, 1), "mapillaryM": round(covered_m, 1), "streetViewM": round(sv_m, 1), "streetViewGoogleM": round(sv_official_m, 1),
                     "streetViewContributorM": round(sv_m - sv_official_m, 1),
                     "uncoveredM": round(uncovered, 1), "uncoveredPct": round(100 * uncovered / total, 1),
                     "flagged": uncovered / total > 0.2},
        "sequences": len(seqs), "creators": creators,
        "gaps": [{k: g[k] for k in ("s0", "s1", "lengthM")} for g in gaps],
        "streetView": sv,
        "others": others,
    }
    return rail


def open_sources(samples, buf_ll, sx, sy, seg) -> dict:
    """Per sample, the nearest Panoramax and KartaView picture within
    MAX_DIST_M ({id, date, spherical, distM}); their covered metres."""
    from . import open_imagery
    out = {"license": "Panoramax and KartaView contributors, CC BY-SA 4.0 (Panoramax per picture)"}
    for name, fetch in (("panoramax", lambda: open_imagery.panoramax(buf_ll)),
                        ("kartaview", lambda: open_imagery.kartaview(samples))):
        for p in samples:
            p.pop(name, None)
        try:
            pics = fetch()
        except Exception as e:  # a source being down must not fail the index
            out[name] = {"status": f"skipped: {str(e)[:200]}"}
            continue
        if pics:
            px, py = (np.asarray(v) for v in to_metric([q["lon"] for q in pics], [q["lat"] for q in pics]))
        covered_m = sph_m = 0.0
        for i, p in enumerate(samples):
            if not pics:
                break
            d = np.hypot(px - sx[i], py - sy[i])
            k = int(np.argmin(d))
            if d[k] <= MAX_DIST_M:
                q = pics[k]
                p[name] = {"id": q["id"], "date": q.get("date"), "spherical": bool(q.get("spherical")),
                           "distM": round(float(d[k]), 1)}
                covered_m += float(seg[i])
                # A 360 within 15 m of the sample, not only the nearest picture.
                if q.get("spherical") or any(pics[j].get("spherical") for j in np.flatnonzero(d <= MAX_DIST_M)):
                    sph_m += float(seg[i])
        near = sum(1 for q, dd in zip(pics, (np.hypot(px[j] - sx, py[j] - sy).min() for j in range(len(pics))))
                   if dd <= MAX_DIST_M) if pics else 0
        out[name] = {"status": "ok", "picturesNearRail": near, "coveredM": round(covered_m, 1),
                     "sphericalM": round(sph_m, 1)}
    return out


# Refresh runs (package --refresh) set this: every metadata answer is asked
# again once per run, so retired ids and newer imagery show through the cache.
REFRESH = False
_refreshed: set[str] = set()


def stale(cp: Path, fresh: bool = False) -> bool:
    """Whether a cached metadata answer must be asked again (once per refresh run)."""
    if not cp.exists():
        return True
    if (fresh or REFRESH) and str(cp) not in _refreshed:
        _refreshed.add(str(cp))
        return True
    return False


def _sv_meta(key, lat, lon, radius, source, fresh=False):
    """Street View metadata (free, no billable event). Cached: coverage changes slowly.
    fresh=True (or a refresh run) asks Google again and replaces the cached answer."""
    params = {"location": f"{lat:.6f},{lon:.6f}", "radius": radius, "source": source}
    cache_key = SV_META + "?" + json.dumps(params, sort_keys=True)
    cp = net.cache_path("streetview-meta", cache_key)
    if not stale(cp, fresh):
        return json.loads(cp.read_text(encoding="utf-8"))
    d = net.get(SV_META, params={**params, "key": key}, timeout=20).json()
    d.pop("error_message", None) if d.get("status") == "OK" else None
    if d.get("status") in ("OK", "ZERO_RESULTS"):
        cp.write_text(json.dumps(d), encoding="utf-8")
    return d


_tls = threading.local()
RETRY_STATUS = {"OVER_QUERY_LIMIT", "UNKNOWN_ERROR"}


def sv_meta_fast(key, lat, lon, radius, source, sleeps=(1, 2, 4, 8, 16)):
    """_sv_meta for parallel callers (engine/runpick.py's probes): the same disk cache, but no per-host
    spacing (net.get serialises every call to one host) and a session per thread. Free endpoint;
    a 429, a 5xx or OVER_QUERY_LIMIT/UNKNOWN_ERROR backs off and asks again."""
    import requests
    params = {"location": f"{lat:.6f},{lon:.6f}", "radius": radius, "source": source}
    cp = net.cache_path("streetview-meta", SV_META + "?" + json.dumps(params, sort_keys=True))
    if not stale(cp):
        try:
            return json.loads(cp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    if getattr(_tls, "session", None) is None:
        _tls.session = requests.Session()
        _tls.session.headers["User-Agent"] = net.USER_AGENT
    d: dict = {}
    for wait in (*sleeps, None):
        try:
            r = _tls.session.get(SV_META, params={**params, "key": key}, timeout=20)
            retry = r.status_code == 429 or r.status_code >= 500
            d = {} if retry else r.json()
        except (requests.RequestException, ValueError):
            retry = True
        if not retry and d.get("status") not in RETRY_STATUS:
            break
        if wait is None:
            return d or {"status": "UNKNOWN_ERROR"}
        time.sleep(wait)
    d.pop("error_message", None) if d.get("status") == "OK" else None
    if d.get("status") in ("OK", "ZERO_RESULTS"):
        tmp = cp.with_suffix(f".{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(d), encoding="utf-8")
        tmp.replace(cp)
    return d


def _fallback(d, lat, lon):
    from .geo import haversine_m
    loc = d.get("location") or {}
    return {"provider": "streetview", "panoId": d.get("pano_id"), "date": d.get("date"),
            "copyright": d.get("copyright"), "official": "Google" in (d.get("copyright") or ""),
            "distM": round(haversine_m(lat, lon, loc.get("lat", lat), loc.get("lng", lon)), 1)}


def streetview_fallback(samples, covered) -> dict:
    """Probe every sample Mapillary does not cover, every 10 m, with the free
    metadata endpoint (outdoor panoramas within 15 m). Only pano ids, dates and
    copyright are stored; nothing is loaded until the player reaches them.
    A key or quota error stops the pass and is recorded (systemic, not a gap)."""
    out = {"endpoint": "Street View metadata (free; no panoramas loaded)", "probes": 0, "found": 0, "panos": 0}
    try:
        key = env("GOOGLE_MAPS_SERVER_API_KEY")
    except LookupError as e:
        out["status"] = f"skipped: {e}"
        return out
    every = max(1, round(SV_STEP_M / 5.0))
    seen = set()
    i, n = 0, len(samples)
    while i < n:
        if covered[i]:
            i += 1
            continue
        j = i
        while j + 1 < n and not covered[j + 1]:
            j += 1
        for k in range(i, j + 1, every):
            p = samples[k]
            d = _sv_meta(key, p["lat"], p["lon"], 15, "outdoor")
            out["probes"] += 1
            st = d.get("status")
            if st in FATAL_SV:
                out["status"] = f"stopped: {st}"
                out["message"] = (d.get("error_message") or "")[:200]
                return out
            if st == "OK":
                fb = _fallback(d, p["lat"], p["lon"])
                for m in range(k, min(k + every, j + 1)):
                    samples[m]["fallback"] = fb
                out["found"] += 1
                seen.add(fb["panoId"])
        i = j + 1
    out["panos"] = len(seen)
    out["status"] = "ok"
    return out


def indoor_stops(stops) -> dict:
    """Indoor panoramas per stop, from engine/indoor_panos.json only. Entries
    marked playable: false (contributor photospheres whose tiles answer 429)
    are kept there for the record and not attached. The old metadata heuristic
    (a source=default pano that differs from the source=outdoor one within 60 m)
    is off: it attached contributor photospheres, which play black."""
    out = {"method": "curated engine/indoor_panos.json only (playable entries)", "stops": 0, "found": 0}
    curated_path = Path(__file__).with_name("indoor_panos.json")
    curated = json.loads(curated_path.read_text(encoding="utf-8")).get("stops", {}) if curated_path.exists() else {}
    for st in stops:
        st.pop("indoorPanos", None)
        out["stops"] += 1
        playable = [p for p in curated.get(st.get("id")) or [] if p.get("playable", True)]
        if playable:
            st["indoorPanos"] = [{"provider": "streetview", "kind": "curated", **p} for p in playable]
            out["found"] += 1
    out["status"] = "ok"
    return out


def run(slug: str, rails_dir: Path) -> dict:
    path = rails_dir / f"{slug}.json"
    rail = json.loads(path.read_text(encoding="utf-8"))
    rail = index(rail)
    path.write_text(json.dumps(rail, indent=1, ensure_ascii=False), encoding="utf-8")
    report = {"rail": path.name, **rail["imagery"]}
    (rails_dir / f"{slug}.coverage.json").write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    return report
