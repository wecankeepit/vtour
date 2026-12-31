"""Geocoding and routing for generated tours, anywhere on earth.

Geocoding: Nominatim through net.cached_json (one request per text and reading, cached a year).
engine/geocode.py biases every query to Baltimore; here each text is read twice, with that bias
and without it (worldwide), and the pair of readings for From and To that lie closest together
wins, so "Mount Vernon Place" stays in Baltimore next to "Inner Harbor" while "Lincoln Memorial"
to "US Capitol" resolves in Washington. A point the web app already has (lat/lon) is used as is.

Routing: the local GraphHopper (8989, built from the Maryland extract) when both ends snap to its
graph within SNAP_M; otherwise FOSSGIS OSRM at routing.openstreetmap.de (keyless, one request per
route, cached on disk, a generic User-Agent). Walk uses the foot profile; ride uses GraphHopper's
bike profile (its graph has no car profile) or OSRM's car.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

from . import net
from .geo import haversine_m

ROOT = Path(__file__).resolve().parents[1]
SHARED = Path(os.environ.get("JE_SHARED_ROOT") or ROOT)
NOMINATIM = "https://nominatim.openstreetmap.org/search"
BALTIMORE_VIEWBOX = "-76.80,39.45,-76.45,39.15"
OSRM = {"walk": "https://routing.openstreetmap.de/routed-foot/route/v1/foot/",
        "ride": "https://routing.openstreetmap.de/routed-car/route/v1/driving/"}
GH_URL = "http://localhost:8989"
GH_PROFILE = {"walk": "foot", "ride": "bike"}
SNAP_M = 150.0
UA = "journey-engine/0.1 (personal non-commercial tour planner)"
net.MIN_SPACING.setdefault("routing.openstreetmap.de", 1.5)


class RouteError(RuntimeError):
    pass


def _nominatim(text: str, biased: bool) -> dict | None:
    params = {"q": text, "format": "jsonv2", "limit": 1}
    if biased:
        params.update({"viewbox": BALTIMORE_VIEWBOX, "bounded": 0, "countrycodes": "us"})
    hits = net.cached_json("geocode", NOMINATIM, params=params, max_age_days=365)
    if not hits:
        return None
    h = hits[0]
    return {"lat": float(h["lat"]), "lon": float(h["lon"]), "displayName": h.get("display_name", "")[:300],
            "source": "Nominatim (OpenStreetMap contributors, ODbL)" + ("" if biased else ", worldwide")}


def readings(end: dict) -> list[dict]:
    if end.get("lat") is not None and end.get("lon") is not None:
        return [{"lat": float(end["lat"]), "lon": float(end["lon"]), "displayName": (end.get("text") or "")[:300],
                 "source": "picked in the web app"}]
    text = (end.get("text") or "").strip()[:300]
    if not text:
        raise RouteError("an end has neither text nor a point")
    out = [r for r in (_nominatim(text, True), _nominatim(text, False)) if r]
    if not out:
        raise RouteError(f"Nominatim found nothing for {text!r}; try a fuller name")
    return out


def resolve(frm: dict, to: dict) -> tuple[dict, dict]:
    ra, rb = readings(frm), readings(to)
    best = min(((a, b) for a in ra for b in rb), key=lambda p: haversine_m(p[0]["lat"], p[0]["lon"], p[1]["lat"], p[1]["lon"]))
    return best


# --- GraphHopper --------------------------------------------------------------------------------

def port_open(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


GH_MIN_FREE_MB = 4096  # its 3 GB heap plus headroom (a 16 GB PC shared with Overpass and builds)


def free_memory_mb() -> int | None:
    if os.name != "nt":
        from . import procs
        free = procs.free_bytes()
        return None if free is None else free >> 20
    import ctypes

    class MS(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
    m = MS()
    m.dwLength = ctypes.sizeof(MS)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
        return None
    return int(m.ullAvailPhys // 2**20)


def ensure_graphhopper(wait_s: int = 300) -> bool:
    """As engine/journey.py's ensure_graphhopper: start it detached with a 3 GB heap when it is down.
    Never stops it."""
    if port_open(8989):
        return True
    router = SHARED / "router"
    if not (router / "graphhopper-web-11.1.jar").exists():
        return False
    free = free_memory_mb()
    if free is not None and free < GH_MIN_FREE_MB:
        print(f"[tourroute] not starting GraphHopper: {free} MB free, it needs {GH_MIN_FREE_MB} (OSRM instead)",
              file=sys.stderr, flush=True)
        return False
    print("[tourroute] starting GraphHopper (3 GB heap)", file=sys.stderr, flush=True)
    (router / "logs").mkdir(exist_ok=True)
    from . import procs
    with open(router / "logs" / "tourd-graphhopper.log", "ab") as out:
        subprocess.Popen(["java", "-Xmx3g", "-jar", "graphhopper-web-11.1.jar", "server", "config.yml"], cwd=router,
                         stdout=out, stderr=subprocess.STDOUT,
                         **procs.detached())
    for _ in range(wait_s):
        if port_open(8989):
            return True
        time.sleep(1)
    return False


_gh_bbox = None


def gh_bbox():
    global _gh_bbox
    if _gh_bbox is None:
        import requests
        _gh_bbox = requests.get(f"{GH_URL}/info", timeout=10).json()["bbox"]  # [w, s, e, n]
    return _gh_bbox


def in_bbox(p: dict, bb) -> bool:
    return bb[0] <= p["lon"] <= bb[2] and bb[1] <= p["lat"] <= bb[3]


def graphhopper(points: list[dict], mode: str) -> dict | None:
    """GraphHopper path, or None when an end does not snap to its graph."""
    import requests
    body = {"points": [[p["lon"], p["lat"]] for p in points], "profile": GH_PROFILE[mode], "points_encoded": False,
            "elevation": True, "instructions": False, "calc_points": True, "details": ["street_name", "road_class"]}
    r = requests.post(f"{GH_URL}/route", json=body, timeout=180)
    if r.status_code != 200:
        return None
    path = r.json()["paths"][0]
    snapped = path.get("snapped_waypoints", {}).get("coordinates", [])
    for p, s in zip(points, snapped):
        if haversine_m(p["lat"], p["lon"], s[1], s[0]) > SNAP_M:
            return None
    return path


def osrm(points: list[dict], mode: str) -> dict:
    url = OSRM[mode] + ";".join(f"{p['lon']:.6f},{p['lat']:.6f}" for p in points)
    params = {"overview": "full", "geometries": "geojson", "steps": "false"}
    key = url + "?" + json.dumps(params, sort_keys=True)
    cp = net.cache_path("tour-osrm", key)
    if cp.exists():
        d = json.loads(cp.read_text(encoding="utf-8"))
    else:
        r = net.get(url, params=params, timeout=60, headers={"User-Agent": UA})
        if r.status_code != 200:
            raise RouteError(f"OSRM {r.status_code}: {r.text[:200]}")
        d = r.json()
        if d.get("code") == "Ok":
            cp.write_text(r.text, encoding="utf-8")
    if d.get("code") != "Ok" or not d.get("routes"):
        raise RouteError(f"OSRM found no route: {d.get('code')} {d.get('message', '')[:150]}")
    rt = d["routes"][0]
    return {"distance": rt["distance"], "time": rt["duration"] * 1000,
            "points": {"coordinates": [[c[0], c[1]] for c in rt["geometry"]["coordinates"]]}, "details": {}}


# --- a stop's road point: one a car can stop on (2026-11-25) --------------------------------------------------------
# OSRM's car router snaps a place to its nearest road, any road: Heritage Square Museum (LA) snapped to the Arroyo Seco
# Parkway beside it, and the tour walked a 1.3 km foot spur along a freeway no one can stop on. FOSSGIS's car profile
# has no excludable classes ("exclude=motorway": "Exclude flag combination is not supported") and reports no road
# classes, so the class comes from the local Overpass by the OSM node ids OSRM's nearest service gives for each
# candidate segment; a name check stands in when Overpass is down.
OSRM_NEAREST = {"ride": "https://routing.openstreetmap.de/routed-car/nearest/v1/driving/"}
OVERPASS_LOCAL = os.environ.get("OVERPASS_URL", "http://127.0.0.1:12345/api/interpreter")
NO_STOP_HIGHWAYS = ("motorway", "motorway_link")
NEAREST_N = 10
_NO_STOP_NAME = None


def osrm_nearest(place: dict, mode: str = "ride", n: int = NEAREST_N) -> list[dict]:
    """OSRM's nearest road segments to a place, nearest first: [{location [lon, lat], name, distance, nodes}] (cached)."""
    url = OSRM_NEAREST[mode] + f"{place['lon']:.6f},{place['lat']:.6f}"
    params = {"number": n}
    cp = net.cache_path("tour-osrm-nearest", url + "?" + json.dumps(params, sort_keys=True))
    if cp.exists():
        d = json.loads(cp.read_text(encoding="utf-8"))
    else:
        r = net.get(url, params=params, timeout=60, headers={"User-Agent": UA})
        if r.status_code != 200:
            raise RouteError(f"OSRM nearest {r.status_code}: {r.text[:200]}")
        d = r.json()
        if d.get("code") == "Ok":
            cp.write_text(r.text, encoding="utf-8")
    return d.get("waypoints") or [] if d.get("code") == "Ok" else []


def overpass_ways(node_ids: list[int]) -> list[tuple[set, dict]]:
    """The highways through these OSM nodes (local Overpass, cached): [(their node ids, tags)]."""
    import urllib.parse
    import urllib.request
    ids = sorted({int(i) for i in node_ids if i})
    if not ids:
        return []
    q = f"[out:json][timeout:25];node(id:{','.join(map(str, ids))});way(bn)[highway];out body qt;"
    cp = net.cache_path("tour-overpass-ways", q)
    if cp.exists():
        d = json.loads(cp.read_text(encoding="utf-8"))
    else:
        req = urllib.request.Request(OVERPASS_LOCAL, data=urllib.parse.urlencode({"data": q}).encode(),
                                     headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=60) as r:
            text = r.read().decode("utf-8")
        d = json.loads(text)
        cp.write_text(text, encoding="utf-8")
    return [(set(e.get("nodes") or []), e.get("tags") or {}) for e in d.get("elements") or [] if e.get("type") == "way"]


def stoppable(tags: dict) -> bool:
    """A road a car can stop on: not a motorway or its link, nor a trunk built like one (motorroad or expressway)."""
    hw = tags.get("highway")
    if hw in NO_STOP_HIGHWAYS:
        return False
    if hw in ("trunk", "trunk_link") and (tags.get("motorroad") == "yes" or tags.get("expressway") == "yes"):
        return False
    return True


def stoppable_name(name: str) -> bool:
    """Without Overpass: a name that says freeway is not stoppable (Freeway, Expressway, Motorway, Interstate, I-/US-)."""
    import re
    global _NO_STOP_NAME
    if _NO_STOP_NAME is None:
        _NO_STOP_NAME = re.compile(r"\b(freeway|fwy|expressway|expwy|motorway|interstate|autobahn|autoroute|autostrada)\b"
                                   r"|^(i|us)[ -]?\d", re.I)
    return not _NO_STOP_NAME.search(name or "")


def stop_road_point(place: dict, mode: str = "ride", nearest=None, ways=None) -> dict | None:
    """Where a drive should stop for a place: None when its nearest road is one a car can stop on (or on foot, which
    never routes on motorways), else the nearest stoppable road point among OSRM's NEAREST_N candidates:
    {lat, lon, road, highway, avoided, distM}. None too when no candidate is stoppable (the old snap stands)."""
    if mode != "ride":
        return None
    wps = (nearest or osrm_nearest)(place, mode)
    if not wps:
        return None
    try:
        ws = (ways or overpass_ways)([n for w in wps for n in (w.get("nodes") or [])])
    except Exception:  # noqa: BLE001 — no Overpass: the name check
        ws = None

    def judge(w):
        ns = [n for n in (w.get("nodes") or []) if n]
        if ws is not None and ns:
            for nodes, tags in ws:
                if all(n in nodes for n in ns):
                    return stoppable(tags), tags.get("highway")
        return stoppable_name(w.get("name") or ""), None
    ok, hw0 = judge(wps[0])
    if ok:
        return None
    for w in wps[1:]:
        good, hw = judge(w)
        if good:
            return {"lat": float(w["location"][1]), "lon": float(w["location"][0]), "road": w.get("name") or "",
                    "highway": hw, "avoided": f"{hw0 or 'freeway'} {wps[0].get('name') or ''}".strip(),
                    "distM": round(float(w.get("distance") or 0.0), 1)}
    return None


def route(points: list[dict], mode: str) -> tuple[dict, str]:
    """(path in GraphHopper's shape, engine name). points are {lat, lon}, ends first and last."""
    if mode not in GH_PROFILE:
        raise RouteError(f"unknown mode {mode!r}")
    try:
        if ensure_graphhopper() and all(in_bbox(p, gh_bbox()) for p in points):
            p = graphhopper(points, mode)
            if p:
                return p, f"GraphHopper 11.1 (local, Maryland, {GH_PROFILE[mode]})"
    except Exception as e:  # GraphHopper trouble: the public router still works
        print(f"[tourroute] GraphHopper failed: {e}", file=sys.stderr)
    return osrm(points, mode), f"OSRM (FOSSGIS routing.openstreetmap.de, {'foot' if mode == 'walk' else 'car'})"


def fill_elevation(path: dict, step_m: float = 25.0, max_points: int = 600) -> str:
    """Give an OSRM path [lon, lat, ele] coordinates from Re:Earth heights (keyless, cached),
    sampled every step_m along the line and interpolated onto every vertex."""
    import numpy as np

    from . import terrain
    coords = path["points"]["coordinates"]
    if coords and len(coords[0]) >= 3:
        return "router"
    lat = np.array([c[1] for c in coords])
    lon = np.array([c[0] for c in coords])
    seg = [haversine_m(lat[i], lon[i], lat[i + 1], lon[i + 1]) for i in range(len(coords) - 1)]
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    n = int(min(max_points, max(2, cum[-1] / step_m + 1)))
    ss = np.linspace(0, cum[-1], n)
    pts = list(zip(np.interp(ss, cum, lat), np.interp(ss, cum, lon)))
    hs = terrain.heights([(float(a), float(b)) for a, b in pts])
    ok = [(s, h["elevation"]) for s, h in zip(ss, hs) if h]
    if len(ok) < 2:
        ele = np.zeros(len(coords))
        src = "none (Re:Earth unreachable): 0 m"
    else:
        ele = np.interp(cum, [o[0] for o in ok], [o[1] for o in ok])
        src = f"Re:Earth at {len(ok)} of {n} points"
    path["points"]["coordinates"] = [[c[0], c[1], round(float(e), 2)] for c, e in zip(coords, ele)]
    d = np.diff(ele)
    path["ascend"], path["descend"] = float(d[d > 0].sum()), float(-d[d < 0].sum())
    return src
