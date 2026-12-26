"""Where the ambient place labels are in view (2026-11-22): worked out ahead of time, so a label shows only while its
place is actually seen.

worker3 gathers and ranks the places between the stops into data/ambient/<slug>.json (vtour-ambient/1: id, title,
lat, lon, optional dotUpM and area); worker1's player draws the dots and labels. This module writes the web
package's data/web/<slug>/ambient-view.json:

    {"format": "vtour-ambient-view/1",
     "places": [id, ...],                      the index every list below uses
     "dot": [[lat, lon, altEll], ...],         each place's dot, WGS84 ellipsoid metres (drone/track.json's datum)
     "drone": {"stepS": 0.5, "rangeM": 3000, "visible": [[placeIdx, t0, t1], ...]},
                                               base-film seconds (a speed film maps them through its timeMap)
     "panos": {"inset": {"<inset.json id>": [[placeIdx, bearingDeg, elevDeg, distM], ...]},
               "stops": {"<manifest.panos id>": [[...]]}}}

The dot: the place's ground (Re:Earth) plus dotUpM when worker3 gives it (a peak 0, a lighthouse 15), else the roof
of the mapped building the point stands in (or within OWN_NEAR_M of it), else TARGET_UP_M (8 m).

Drone: the base film's camera (drone/track.json) every STEP_S. A place is visible at a step when it lies in the
camera's view (the film's horizontal field of view, 16:9) within RANGE_M, and, unless worker3 marks it an area (a
village, a bay: shown whenever it is in view), the sightline from the camera to its dot keeps over the terrain (Re:Earth
on a grid, TERRAIN_MARGIN_M), passes through no building (OSM prisms with heights, Overture filling in: chase_los),
except the one the place stands in, and runs no more than CANOPY_MAX_M under a mapped canopy (stop_panos' rule:
OSM woods, scrub, olive groves, tree rows and trees at their nominal heights). Visible steps become intervals: gaps
up to MERGE_GAP_S are closed, runs shorter than MIN_RUN_S dropped.

Panoramas: each inset panorama (inset.json) and each package panorama (manifest.panos) whose north is trusted (not a
contributor's photosphere) lists the places within PANO_RANGE_M that it sees by stop_panos' test: the eye EYE_M over
its ground, no building crossed but the place's own, the terrain clear, at most CANOPY_MAX_M under a canopy (areas
untested), with the bearing (true north) and elevation angle from the eye to the dot and the distance.

Ground: Re:Earth (free, keyless, cached) on two grids over the route, saved in the journey folder: GRID_FAR_M over
the route buffered by the drone's reach, GRID_NEAR_M over the panoramas' reach; the near grid where it covers.

    python -m engine.ambientview <slug> [--data <data dir>] [--places <ambient.json>]
"""
from __future__ import annotations

import argparse
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from shapely import STRtree, points as shp_points
from shapely.geometry import LineString, Point, Polygon

from .chase_los import Frame, Scene, rail_ground
from .stop_panos import (CANOPY_M, CANOPY_MAX_M, CANOPY_NEAR_END_M, CANOPY_STEP_M, EYE_M, OWN_NEAR_M, TARGET_UP_M,
                         TERRAIN_MARGIN_M, TERRAIN_STEP_M, TREE_CROWN_M, bearing)

ROOT = Path(__file__).resolve().parents[1]
STEP_S = 0.5            # the drone film sampled this often
RANGE_M = 3000.0        # a place further from the camera is not labelled...
FAR_RANGE_M = 20000.0   # ...but a peak or a range (FAR_KINDS) up to this far (worker3's peaks 2-15 km off the route)
FAR_KINDS = {"peak", "natural_area", "ridge", "mountain_range", "volcano"}
REFRACTION_K = 0.13     # the usual coefficient of refraction (a far summit sinks by d^2 (1 - k) / 2R)
GRID_WIDE_M = 200.0     # the ground beyond the far grid, for those long sightlines
PANO_RANGE_M = 300.0    # a panorama in a village lists the places this near it...
PANO_RURAL_M = 150.0    # ...one outside, this near (the owner via the manager, 2026-11-22: a label floating over scrub
#                         breaks the sense of place more than a missing far one; unmapped trees hide more out there)
# An area place from the street (the manager, 2026-11-22: Salio Beach showed on a house wall in Old Kardamyli, the beach
# 150-300 m behind the houses): seen when a point of it is.
SMALL_MONUMENT_WORDS = ("bust", "statue", "memorial", "plaque", "cross", "fountain", "artwork", "obelisk")
SMALL_UP_M, POINT_UP_M = 2.0, 3.0  # a small monument's dot and another point's, over its ground (no dotUpM, no roof)
DRONE_AREA_SAMPLES = 120  # an area's samples for the drone (spread over the whole of it)...
DRONE_AREA_TESTS = 8      # ...and at most this many sightlines a step, nearest the frame's centre first
COAST_KINDS = {"beach"}  # mapped as a point only: placed on the coastline near it
COAST_NEAR_M = 60.0     # a beach point further than this from OSM's coastline is not placed
BEACH_STRIP_M = 15.0    # the beach: the coastline near its point, this far either side
SETTLEMENT_KINDS = {"settlement", "admin", "village", "town", "hamlet", "locality", "suburb"}
AREA_STEP_M = 15.0      # its outline and inside sampled this often...
AREA_NEAREST, AREA_MAX_SAMPLES = 30, 60  # ...the nearest 30 tested, and 30 more spread over the rest
AREA_UP_M = {"beach": 1.0, "bay": 1.0, "island": 2.0, "settlement": 8.0, "admin": 8.0}  # the sightline's end over ground
AREA_DISK_M = 40.0      # an area mapped as a point only: a disk this wide round it...
SETTLE_DISK_M = 150.0   # ...or this wide for a settlement with no settlement area near its point
SETTLE_NEAR_M = 150.0   # a settlement node's areas: those within this of its point
SETTLE_IN_M = 20.0      # a panorama this near a settlement's shape stands in it
VILLAGE_BUILDINGS = 10  # in a village: inside OSM's landuse=residential or a place area, or this many buildings...
VILLAGE_NEAR_M = 100.0  # ...within this of the panorama (Mani's villages are not all mapped as areas)
MERGE_GAP_S = 1.0       # a drone interval's gap this short is closed (a lamp post's flicker)...
MIN_RUN_S = 1.0         # ...and a run shorter than this dropped
UNMAPPED_HEIGHT_M = 7.0  # an Overture footprint with no height: a two-storey house
FRUSTUM_INSET = 0.97    # the dot this far inside the frame's edges (a label at the very edge is cut)
GRID_FAR_M, GRID_NEAR_M = 60.0, 30.0
FAR_STEP_M = 30.0       # the drone's sightline walked this often over the terrain
PLACE_BLD_R = 250       # buildings fetched around a point place this far off the route's corridor
VEG_CHUNK_DEG = 0.03    # the vegetation query in boxes this size (local Overpass)
FORMAT = "vtour-ambient-view/1"
BUILDING_KINDS = {"castle", "tower", "church", "monastery", "museum", "lighthouse", "chapel", "fort"}  # worker3's kinds
VERSION = 10             # the rules above; a view made by another is made again (webexport)


def places_sha(doc: dict) -> str:
    """What the view depends on in worker3's places: each one's id, position, dot height and area flag."""
    import hashlib
    key = [[p["id"], round(p["lat"], 7), round(p["lon"], 7), p.get("dotUpM"), bool(p.get("area"))] for p in doc["places"]]
    return hashlib.sha1(json.dumps(key).encode()).hexdigest()[:16]


def trusted(panos: list[dict]) -> list[tuple[str, float, float]]:
    """(id, lat, lon) of the panoramas whose north is trusted: not a contributor's photosphere."""
    return [(p["id"], p["lat"], p["lon"]) for p in panos if not p.get("contributor") and p.get("headingTrusted") is not False]


def stale(web: Path, places_doc: dict, stop_ids: list[str]) -> bool:
    """ambient-view.json is missing, from other rules, places or package panoramas, or older than the drone track or
    the inset it was made from."""
    f = web / "ambient-view.json"
    if not f.exists():
        return True
    src = json.loads(f.read_text(encoding="utf-8")).get("from") or {}
    if src != {"version": VERSION, "places": places_sha(places_doc), "stops": sorted(stop_ids)}:
        return True
    t = f.stat().st_mtime
    from .insetfiles import current
    return any(g is not None and g.exists() and g.stat().st_mtime > t for g in (web / "drone" / "track.json", current(web)))


def log(m: str) -> None:
    print(f"[ambient] {m}", flush=True)


# --- ground ------------------------------------------------------------------------------------------------------
class Grid:
    """Re:Earth ellipsoid heights on a regular grid in a Frame's metres; bilinear; NaN outside or unknown."""

    def __init__(self, x0: float, y0: float, step: float, z: np.ndarray):
        self.x0, self.y0, self.step, self.z = x0, y0, step, z

    def __call__(self, x, y) -> np.ndarray:
        x, y = np.asarray(x, float), np.asarray(y, float)
        fx, fy = (x - self.x0) / self.step, (y - self.y0) / self.step
        ny, nx = self.z.shape
        i, j = np.floor(fx).astype(int), np.floor(fy).astype(int)
        ok = (i >= 0) & (j >= 0) & (i < nx - 1) & (j < ny - 1)
        i, j = np.clip(i, 0, nx - 2), np.clip(j, 0, ny - 2)
        tx, ty = fx - i, fy - j
        z = self.z
        v = (z[j, i] * (1 - tx) * (1 - ty) + z[j, i + 1] * tx * (1 - ty) + z[j + 1, i] * (1 - tx) * ty
             + z[j + 1, i + 1] * tx * ty)
        return np.where(ok, v, np.nan)


def build_grid(frame: Frame, area, step: float, cache: Path, threads: int = 2) -> Grid:
    """Re:Earth over `area` (a shapely polygon in frame metres) every `step` m, cached at `cache` (npz)."""
    if cache.exists():
        d = np.load(cache)
        return Grid(float(d["x0"]), float(d["y0"]), float(d["step"]), d["z"])
    from . import terrain
    x0, y0, x1, y1 = area.bounds
    x0, y0 = math.floor(x0 / step) * step, math.floor(y0 / step) * step
    nx, ny = int(math.ceil((x1 - x0) / step)) + 2, int(math.ceil((y1 - y0) / step)) + 2
    xs, ys = x0 + step * np.arange(nx), y0 + step * np.arange(ny)
    gx, gy = np.meshgrid(xs, ys)
    inside = area.buffer(step * 1.5).contains(shp_points(gx.ravel(), gy.ravel()))
    idx = np.flatnonzero(inside)
    pts = [frame.latlon(gx.ravel()[k], gy.ravel()[k]) for k in idx]
    log(f"ground grid {step:g} m: {len(pts)} points from Re:Earth (cached on disk)")
    t0 = time.time()
    chunks = [pts[i:i + 32 * 8] for i in range(0, len(pts), 32 * 8)]
    with ThreadPoolExecutor(threads) as ex:
        res = list(ex.map(terrain.heights, chunks))
    flat = [h for r in res for h in r]
    z = np.full(nx * ny, np.nan)
    z[idx] = [h["ellipsoid"] if h else np.nan for h in flat]
    z = z.reshape(ny, nx)
    log(f"ground grid {step:g} m: {np.isfinite(z).sum()} heights in {time.time() - t0:.0f}s")
    tmp = cache.with_suffix(".tmp.npz")
    np.savez_compressed(tmp, x0=x0, y0=y0, step=step, z=z)
    tmp.replace(cache)
    return Grid(x0, y0, step, z)


class Ground:
    """The near grid where it has a height, else the far one, else the wide one."""

    def __init__(self, near: Grid, far: Grid, wide: Grid | None = None):
        self.near, self.far, self.wide = near, far, wide

    def __call__(self, x, y) -> np.ndarray:
        v = self.near(x, y)
        v = np.where(np.isfinite(v), v, self.far(x, y))
        return v if self.wide is None else np.where(np.isfinite(v), v, self.wide(x, y))


# --- vegetation ----------------------------------------------------------------------------------------------------
def fetch_vegetation(box: tuple[float, float, float, float], cache: Path) -> list[dict]:
    """OSM vegetation (stop_panos.vegetation's kinds) over a lat/lon box from the local Overpass, in boxes of
    VEG_CHUNK_DEG, cached at `cache`: [{kind, lat|geom}]."""
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))["elements"]
    import requests
    from .stop_panos import OVERPASS
    s, w, n, e = box
    out, seen = [], set()
    la = s
    while la < n:
        lo = w
        while lo < e:
            b = f"{la:.5f},{lo:.5f},{min(la + VEG_CHUNK_DEG, n):.5f},{min(lo + VEG_CHUNK_DEG, e):.5f}"
            q = (f'[out:json][timeout:25];(way["natural"~"^(wood|scrub|heath|tree_row)$"]({b});'
                 f'way["landuse"~"^(forest|orchard)$"]({b});node["natural"="tree"]({b}););out tags geom;')
            r = requests.post(OVERPASS, data={"data": q}, timeout=60)
            r.raise_for_status()
            for el in r.json().get("elements", []):
                key = (el["type"], el["id"])
                if key in seen:
                    continue
                seen.add(key)
                t = el.get("tags", {})
                kind = t.get("natural") or t.get("landuse")
                if el["type"] == "node":
                    out.append({"kind": kind, "lat": el["lat"], "lon": el["lon"]})
                else:
                    out.append({"kind": kind, "geom": [[g["lat"], g["lon"]] for g in el.get("geometry") or []]})
            lo += VEG_CHUNK_DEG
        la += VEG_CHUNK_DEG
    cache.write_text(json.dumps({"source": "OpenStreetMap via local Overpass (ODbL)", "box": box, "elements": out}),
                     encoding="utf-8")
    return out


class Canopy:
    """The vegetation as polygons in frame metres, each with its nominal canopy height (stop_panos.CANOPY_M)."""

    def __init__(self, frame: Frame, elements: list[dict]):
        polys, tops = [], []
        for el in elements:
            if "lat" in el:
                poly = Point(*frame.xy(el["lat"], el["lon"])).buffer(TREE_CROWN_M)
            else:
                pts = [frame.xy(a, b) for a, b in el["geom"]]
                if el["kind"] == "tree_row" and len(pts) >= 2:
                    poly = LineString(pts).buffer(TREE_CROWN_M)
                elif len(pts) >= 4:
                    poly = Polygon(pts).buffer(0)
                else:
                    continue
            if poly.is_empty:
                continue
            polys.append(poly)
            tops.append(CANOPY_M.get(el["kind"], 5.0))
        self.polys, self.tops = polys, np.array(tops)
        self.tree = STRtree(polys) if polys else None
        self.max_top = float(self.tops.max()) if polys else 0.0

    def metres_under(self, xs: np.ndarray, ys: np.ndarray, over: np.ndarray, step: float) -> float:
        """Metres of a sightline (points every `step`, `over` their height over the ground) below a canopy."""
        if self.tree is None:
            return 0.0
        low = np.flatnonzero(over < self.max_top)
        if not len(low):
            return 0.0
        qi, ti = self.tree.query(shp_points(xs[low], ys[low]), predicate="within")
        hit = np.zeros(len(low), bool)
        ok = over[low][qi] < self.tops[ti]
        hit[qi[ok]] = True
        return float(hit.sum() * step)


# --- the scene -----------------------------------------------------------------------------------------------------
class World:
    def __init__(self, frame: Frame, ground: Ground, scene: Scene, canopy: Canopy, settled: list | None = None):
        self.frame, self.ground, self.scene, self.canopy = frame, ground, scene, canopy
        self.tops = np.array([p.top for p in scene.prisms])
        self.settled = STRtree(settled) if settled else None

    def in_village(self, x: float, y: float) -> bool:
        """Inside a mapped settlement area, or among VILLAGE_BUILDINGS buildings within VILLAGE_NEAR_M."""
        pt = Point(x, y)
        if self.settled is not None and len(self.settled.query(pt, predicate="within")):
            return True
        return len(self.scene.tree.query(pt.buffer(VILLAGE_NEAR_M), predicate="intersects")) >= VILLAGE_BUILDINGS

    def own(self, x: float, y: float, near_m: float = OWN_NEAR_M):
        """The prism the place stands in: containing its point, else the nearest within near_m."""
        pt = Point(x, y)
        best, bd = None, math.inf
        for j in self.scene.tree.query(pt.buffer(max(near_m, 0.01)), predicate="intersects"):
            p = self.scene.prisms[int(j)]
            d = 0.0 if p.poly.contains(pt) else p.poly.distance(pt)
            if d < bd:
                best, bd = p, d
        return best

    def terrain_clear(self, a, b, step: float, end_m: float) -> bool:
        """The segment a -> b (x, y, z) keeps TERRAIN_MARGIN_M over the ground, its end_m at either end left out."""
        d = math.hypot(b[0] - a[0], b[1] - a[1])
        n = max(1, int(d // step))
        f = np.arange(1, n) / n
        f = f[(f * d >= end_m) & ((1 - f) * d >= end_m)]
        if not len(f):
            return True
        g = self.ground(a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f) - drop(f * d)  # the earth curves away
        z = a[2] + (b[2] - drop(d) - a[2]) * f
        return not bool(np.any(np.isfinite(g) & (g > z + TERRAIN_MARGIN_M)))

    def under_canopy(self, a, b, max_m: float | None = None) -> float:
        """stop_panos.canopy_metres over the grid: metres of a -> b under a canopy, its last CANOPY_NEAR_END_M out;
        with max_m only its first max_m (a distant summit: the canopy that matters is the one round the eye)."""
        d = math.hypot(b[0] - a[0], b[1] - a[1])
        if max_m is not None and d > max_m:
            b = np.asarray(a, float) + (np.asarray(b, float) - np.asarray(a, float)) * (max_m / d)
            d = max_m
        if d <= CANOPY_NEAR_END_M + CANOPY_STEP_M:
            return 0.0
        n = int((d - CANOPY_NEAR_END_M) // CANOPY_STEP_M)
        f = np.arange(n + 1) * CANOPY_STEP_M / d
        xs, ys = a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f
        g = self.ground(xs, ys)
        over = a[2] + (b[2] - a[2]) * f - np.where(np.isfinite(g), g, -1e9)
        return self.canopy.metres_under(xs, ys, over, CANOPY_STEP_M)


def small_monument(p: dict) -> bool:
    """A bust, a statue, a memorial, a plaque, a cross, a fountain or an artwork (worker3's kind or kindLabel)."""
    words = f"{p.get('kind') or ''} {p.get('kindLabel') or ''}".lower()
    return p.get("kind") == "monument" or any(w in words for w in SMALL_MONUMENT_WORDS)


def dot_up(p: dict) -> float:
    """The dot's height over the ground when worker3 gives no dotUpM and the place has no roof of its own: a small
    monument SMALL_UP_M, an area or a building's kind TARGET_UP_M, any other point POINT_UP_M (the manager,
    2026-11-22: Kardamyli's Kolokotronis bust floated 8 m up, +11 deg into the trees from 23 m)."""
    if p.get("area") or p.get("kind") in BUILDING_KINDS:
        return TARGET_UP_M
    return SMALL_UP_M if small_monument(p) else POINT_UP_M


def place_dots(world: World, places: list[dict]) -> tuple[np.ndarray, list]:
    """(n, 3) dots in frame metres (z ellipsoid) and each place's own prism (or None): worker3's dotUpM over the
    ground when given, else the roof of the building it stands in (not a small monument's), else dot_up."""
    out, owns = [], []
    for p in places:
        x, y = world.frame.xy(p["lat"], p["lon"])
        # worker3's ground (Re:Earth at the point itself) when given: a grid smooths a summit down
        g = float(p["groundEllM"]) if isinstance(p.get("groundEllM"), (int, float)) else \
            float(world.ground(np.array([x]), np.array([y]))[0])
        if not math.isfinite(g):
            g = 0.0
        # A building's own point may sit a few metres outside its footprint (stop_panos: the Christea tower's, 4 m); a
        # bust or a memorial beside a house does not stand in it (Kardamyli's Kitriniaris bust, 2026-11-22).
        own = None
        if not p.get("area") and not small_monument(p):
            own = world.own(x, y, OWN_NEAR_M if p.get("kind") in BUILDING_KINDS or not p.get("kind") else 0.0)
        if p.get("dotUpM") is not None:
            z = g + float(p["dotUpM"])
        elif own is not None:
            z = max(own.top, g + 1.0)
        else:
            z = g + dot_up(p)
        out.append((x, y, z))
        owns.append(own)
    return np.array(out, float), owns


def place_ranges(places: list[dict]) -> np.ndarray:
    """Each place's drone range: FAR_RANGE_M for a peak or a range (FAR_KINDS), else RANGE_M."""
    return np.array([FAR_RANGE_M if p.get("kind") in FAR_KINDS else RANGE_M for p in places])


def blocked_by_building(world: World, cam, tgt, own) -> bool:
    ex = {own.id} if own is not None else None
    return bool(world.scene.blocked(cam, tgt, exclude=ex))


def drop(d):
    """The earth's curve less refraction (k = 0.13) over d metres: what a summit far off sinks by."""
    return np.asarray(d, float) ** 2 * (1.0 - REFRACTION_K) / (2.0 * 6371008.8)


def sees(world: World, cam, tgt, own, far: bool, canopy: bool | float = True) -> bool:
    """The sightline test: terrain, buildings (3D prisms for the drone; any wall crossed at street level, as
    stop_panos), canopy (not for a distant summit: canopy=False)."""
    if far:
        if not world.terrain_clear(cam, tgt, FAR_STEP_M, FAR_STEP_M):
            return False
        if blocked_by_building(world, cam, tgt, own):
            return False
    else:
        if not world.terrain_clear(cam, tgt, TERRAIN_STEP_M, TERRAIN_STEP_M):
            return False
        seg = LineString([cam[:2], tgt[:2]])
        if own is not None:
            cut = seg.difference(own.poly)
            if cut.is_empty:
                return True
            seg = cut if cut.geom_type == "LineString" else min(getattr(cut, "geoms", [seg]),
                                                                 key=lambda s_: s_.distance(Point(cam[:2])))
        for j in world.scene.tree.query(seg, predicate="crosses"):
            if world.scene.prisms[int(j)] is not own:
                return False
    if canopy is False:
        return True
    return world.under_canopy(cam, tgt, None if canopy is True else float(canopy)) <= CANOPY_MAX_M


# --- the drone -----------------------------------------------------------------------------------------------------
def frustum(cam_xyz: np.ndarray, heading: float, pitch: float, dots: np.ndarray, hfov: float, aspect: float) -> np.ndarray:
    """Which dots the camera (heading clockwise from north, pitch up positive, no roll) frames."""
    h, p = math.radians(heading), math.radians(pitch)
    f = np.array([math.sin(h) * math.cos(p), math.cos(h) * math.cos(p), math.sin(p)])
    r = np.array([math.cos(h), -math.sin(h), 0.0])
    u = np.cross(r, f)
    d = dots - cam_xyz
    z = d @ f
    tx, ty = math.tan(math.radians(hfov) / 2) * FRUSTUM_INSET, math.tan(math.radians(hfov) / 2) / aspect * FRUSTUM_INSET
    with np.errstate(divide="ignore", invalid="ignore"):
        return (z > 1.0) & (np.abs(d @ r) < tx * z) & (np.abs(d @ u) < ty * z)


def runs(times: list[float], step: float) -> list[tuple[float, float]]:
    """Visible sample times -> [t0, t1] intervals (each sample covers step), gaps <= MERGE_GAP_S closed, runs
    shorter than MIN_RUN_S dropped."""
    out: list[list[float]] = []
    for t in times:
        if out and t - out[-1][1] <= MERGE_GAP_S + 1e-9:
            out[-1][1] = t + step
        else:
            out.append([t, t + step])
    return [(round(a, 3), round(b, 3)) for a, b in out if b - a >= MIN_RUN_S - 1e-9]


def drone_area_samples(world: World, shape, up: float) -> np.ndarray:
    """(m, 3) points of an area's outline (every AREA_STEP_M) and inside (a grid of AREA_STEP_M), at most
    DRONE_AREA_SAMPLES spread evenly, each `up` over its ground; none for an empty shape (not placed)."""
    if shape.is_empty:
        return np.zeros((0, 3))
    pts = []
    b = shape.boundary
    n = max(1, int(b.length // AREA_STEP_M))
    pts += [(q.x, q.y) for q in (b.interpolate(k * b.length / n) for k in range(n))]
    x0, y0, x1, y1 = shape.bounds
    gx, gy = np.meshgrid(np.arange(x0, x1, AREA_STEP_M), np.arange(y0, y1, AREA_STEP_M))
    if gx.size:
        inside = shape.contains(shp_points(gx.ravel(), gy.ravel()))
        pts += list(zip(gx.ravel()[inside], gy.ravel()[inside]))
    if len(pts) > DRONE_AREA_SAMPLES:
        k = len(pts) / DRONE_AREA_SAMPLES
        pts = [pts[int(j * k)] for j in range(DRONE_AREA_SAMPLES)]
    xy = np.array(pts, float).reshape(-1, 2)
    g = world.ground(xy[:, 0], xy[:, 1])
    ok = np.isfinite(g)
    return np.c_[xy[ok], g[ok] + up]


def off_centre(cam_xyz: np.ndarray, heading: float, pitch: float, pts: np.ndarray) -> np.ndarray:
    """How far each point is from the frame's centre (the tangent offsets' length; frustum's camera)."""
    h, p = math.radians(heading), math.radians(pitch)
    f = np.array([math.sin(h) * math.cos(p), math.cos(h) * math.cos(p), math.sin(p)])
    r = np.array([math.cos(h), -math.sin(h), 0.0])
    u = np.cross(r, f)
    d = pts - cam_xyz
    z = np.maximum(d @ f, 1e-6)
    return np.hypot(d @ r / z, d @ u / z)


def drone_visible(world: World, track: dict, dots: np.ndarray, owns: list, areas: np.ndarray,
                  step_s: float = STEP_S, aspect: float = 16 / 9, ranges: np.ndarray | None = None,
                  area_pts: dict | None = None) -> list[list]:
    """ranges: each place's range (RANGE_M, FAR_RANGE_M for a peak); a place past RANGE_M is tested over the terrain
    only (no canopy). area_pts: {placeIdx: (m, 3) samples} for an area (a beach, a bay, an island: not a settlement):
    it is visible while one of its samples is in frame and seen; the dot is the sample nearest the frame's centre,
    kept while it stays so; its rows carry that dot: [placeIdx, t0, t1, x, y, z] (frame metres; build turns them
    into lat, lon, ellipsoid alt)."""
    ranges = np.full(len(dots), RANGE_M) if ranges is None else ranges
    area_pts = area_pts or {}
    fps, rows = float(track["fps"]), track["rows"]
    every = max(1, int(round(step_s * fps)))
    hfov = float(track.get("hfovDeg") or 60.0)
    seen: dict[int, list[float]] = {}
    area_seen: dict[int, list[tuple[float, int]]] = {}
    held: dict[int, int] = {}
    tests = 0
    from . import memguard
    for k in range(0, len(rows), every):
        if k % (every * 500) == 0:
            memguard.check("ambient view: the drone's sightlines")
        r = rows[k]
        x, y = world.frame.xy(r[2], r[3])
        cam = np.array([x, y, r[4]])
        t = round(k / fps, 3)
        dist = np.hypot(dots[:, 0] - x, dots[:, 1] - y)
        near = dist <= ranges
        cand = np.flatnonzero(near & frustum(cam, r[5], r[6], dots, hfov, aspect))
        for i in cand:
            i = int(i)
            if i in area_pts:
                continue
            if not areas[i] or dist[i] > RANGE_M:  # an area far off (a ridge, a range) is tested at its point too
                tests += 1
                if not sees(world, cam, dots[i], owns[i], far=True, canopy=dist[i] <= RANGE_M):
                    continue
            seen.setdefault(i, []).append(t)
        for i, pts in area_pts.items():
            if not len(pts):
                continue
            d = np.hypot(pts[:, 0] - x, pts[:, 1] - y)
            inside = np.flatnonzero((d <= RANGE_M) & frustum(cam, r[5], r[6], pts, hfov, aspect))
            if not len(inside):
                held.pop(i, None)
                continue
            j = held.get(i)
            order = ([j] if j in set(inside.tolist()) else []) + \
                [int(q) for q in inside[np.argsort(off_centre(cam, r[5], r[6], pts[inside]))] if int(q) != j]
            got = None
            for q in order[:DRONE_AREA_TESTS]:
                tests += 1
                if sees(world, cam, pts[q], None, far=True):
                    got = q
                    break
            if got is None:
                held.pop(i, None)
                continue
            held[i] = got
            area_seen.setdefault(i, []).append((t, got))
    log(f"drone: {len(range(0, len(rows), every))} steps, {tests} sightlines tested")
    step = every / fps
    out = [[i, a, b] for i, ts in seen.items() for a, b in runs(ts, step)]
    for i, ts in area_seen.items():
        pts = area_pts[i]
        by: list[list] = []  # consecutive steps on one sample
        for t, q in ts:
            if by and by[-1][0] == q and t - by[-1][2] <= MERGE_GAP_S + 1e-9:
                by[-1][2] = t
            else:
                by.append([q, t, t])
        for q, a, b in by:
            if b + step - a >= MIN_RUN_S - 1e-9:
                out.append([i, round(a, 3), round(b + step, 3), *[float(v) for v in pts[q]]])
    return sorted(out, key=lambda v: (v[1], v[0]))


# --- panoramas -----------------------------------------------------------------------------------------------------
def area_samples(shape, x: float, y: float, reach: float) -> list[tuple[float, float, float]]:
    """(distance, x, y) of points on an area's outline (every AREA_STEP_M) and inside it (a grid of AREA_STEP_M)
    within reach of (x, y), nearest first: the nearest AREA_NEAREST, then every other one evenly, AREA_MAX_SAMPLES
    in all."""
    pts = []
    b = shape.boundary
    n = max(1, int(b.length // AREA_STEP_M))
    pts += [(q.x, q.y) for q in (b.interpolate(k * b.length / n) for k in range(n))]
    x0, y0, x1, y1 = shape.bounds
    gx, gy = np.meshgrid(np.arange(x0, x1, AREA_STEP_M), np.arange(y0, y1, AREA_STEP_M))
    if gx.size:
        inside = shape.contains(shp_points(gx.ravel(), gy.ravel()))
        pts += list(zip(gx.ravel()[inside], gy.ravel()[inside]))
    near = sorted((math.hypot(px - x, py - y), px, py) for px, py in pts)
    near = [q for q in near if q[0] <= reach]
    if len(near) <= AREA_MAX_SAMPLES:
        return near
    rest = near[AREA_NEAREST:]
    k = len(rest) / (AREA_MAX_SAMPLES - AREA_NEAREST)
    return near[:AREA_NEAREST] + [rest[int(j * k)] for j in range(AREA_MAX_SAMPLES - AREA_NEAREST)]


def area_shapes(world: World, places: list[dict], jdir: Path | None) -> dict:
    """{placeIdx: shape in frame metres} for the area places within reach of the street (not FAR_KINDS): its OSM way's
    or relation's outline (worker3's `osm`, fetched from the local Overpass, cached in the journey folder); a
    settlement mapped as a node, the settlement areas (landuse=residential, place areas) within SETTLE_NEAR_M of its
    point; else a disk of AREA_DISK_M (SETTLE_DISK_M for a settlement) round its point."""
    from .chase_los import _polygon
    want = {i: p for i, p in enumerate(places) if p.get("area") and p.get("kind") not in FAR_KINDS}
    refs = sorted({p["osm"] for p in want.values() if str(p.get("osm") or "").startswith(("way/", "relation/"))})
    geoms = fetch_osm_shapes(refs, jdir / "area-shapes-osm.json" if jdir else None) if refs else {}
    out = {}
    for i, p in want.items():
        x, y = world.frame.xy(p["lat"], p["lon"])
        shp = None
        el = geoms.get(p.get("osm"))
        if el:
            shp = _polygon(world.frame, el)
            if shp is None and el.get("outer"):  # an open way (a beach drawn as a line): its line, a little wide
                line = [world.frame.xy(a, o) for a, o in el["outer"][0]]
                shp = LineString(line).buffer(5.0) if len(line) >= 2 else None
        if shp is None and p.get("kind") in COAST_KINDS:
            # A beach mapped as a point only (Overture's often stand at the access road, 200-250 m inland: Kaminia,
            # Katafigio): the coastline within COAST_NEAR_M of its point, BEACH_STRIP_M wide; none that near: not
            # placed, so not labelled (an empty shape).
            coast = coastline(world, jdir)
            near_coast = [c for c in coast if c.distance(Point(x, y)) <= COAST_NEAR_M]
            if near_coast:
                from shapely.ops import unary_union
                shp = unary_union([c.intersection(Point(x, y).buffer(COAST_NEAR_M * 2)) for c in near_coast]) \
                    .buffer(BEACH_STRIP_M)
            else:
                out[i] = Polygon()
                continue
        if shp is None and p.get("kind") in SETTLEMENT_KINDS and world.settled is not None:
            pt = Point(x, y).buffer(SETTLE_NEAR_M)
            parts = [world.settled.geometries[int(j)] for j in world.settled.query(pt, predicate="intersects")]
            if parts:
                from shapely.ops import unary_union
                shp = unary_union(parts)
        if shp is None:
            shp = Point(x, y).buffer(SETTLE_DISK_M if p.get("kind") in SETTLEMENT_KINDS else AREA_DISK_M)
        out[i] = shp
    return out


def coastline(world: World, jdir: Path | None) -> list:
    """OSM's coastline (natural=coastline ways) round the route, in frame metres, from the local Overpass, cached in the
    journey folder (coastline-osm.json); [] when it cannot be had."""
    if getattr(world, "_coast", None) is not None:
        return world._coast
    cache = jdir / "coastline-osm.json" if jdir else None
    if cache and cache.exists():
        els = json.loads(cache.read_text(encoding="utf-8"))["elements"]
    else:
        (s0, w0), (n0, e0) = (world.frame.latlon(*world.scene.rail_xy.min(axis=0)),
                              world.frame.latlon(*world.scene.rail_xy.max(axis=0)))  # the route's box
        pad = math.degrees((RANGE_M + 500.0) / 6371008.8)
        b = f"{s0 - pad:.5f},{w0 - pad * 1.3:.5f},{n0 + pad:.5f},{e0 + pad * 1.3:.5f}"
        try:
            import requests
            from .stop_panos import OVERPASS
            r = requests.post(OVERPASS, data={"data": f'[out:json][timeout:25];way["natural"="coastline"]({b});out geom;'},
                              timeout=60)
            r.raise_for_status()
            els = [[[g["lat"], g["lon"]] for g in e.get("geometry") or []] for e in r.json().get("elements", [])]
        except Exception:  # noqa: BLE001 (Overpass down: no coastline, so a beach point is not placed)
            els = []
        if cache:
            cache.write_text(json.dumps({"source": "OpenStreetMap via local Overpass (ODbL)", "box": b, "elements": els}),
                             encoding="utf-8")
    world._coast = [LineString([world.frame.xy(a, o) for a, o in g]) for g in els if len(g) >= 2]
    return world._coast


def fetch_osm_shapes(refs: list[str], cache: Path | None) -> dict:
    """{"way/1": {outer, inner}} for OSM ways and relations, from the local Overpass, cached (refs added as needed)."""
    have = json.loads(cache.read_text(encoding="utf-8")) if cache and cache.exists() else {}
    todo = [r for r in refs if r not in have]
    if todo:
        import requests
        from .stop_panos import OVERPASS
        ways = ",".join(r.split("/")[1] for r in todo if r.startswith("way/"))
        rels = ",".join(r.split("/")[1] for r in todo if r.startswith("relation/"))
        q = "[out:json][timeout:25];(" + (f"way(id:{ways});" if ways else "") + (f"relation(id:{rels});" if rels else "") \
            + ");out geom;"
        r = requests.post(OVERPASS, data={"data": q}, timeout=60)
        r.raise_for_status()
        for el in r.json().get("elements", []):
            b = _to_building(el["type"][0] + str(el["id"]), el)
            if el["type"] == "way" and b is None and len(el.get("geometry") or []) >= 2:
                b = {"outer": [[[g["lat"], g["lon"]] for g in el["geometry"]]], "inner": []}
            have[f"{el['type']}/{el['id']}"] = {"outer": b["outer"], "inner": b["inner"]} if b else None
        for r_ in todo:
            have.setdefault(r_, None)
        if cache:
            cache.write_text(json.dumps(have), encoding="utf-8")
    return {r: have.get(r) for r in refs if have.get(r)}


def pano_places(world: World, panos: list[tuple[str, float, float]], dots: np.ndarray, owns: list,
                areas: np.ndarray, latlon: np.ndarray, far: np.ndarray | None = None, shapes: dict | None = None,
                kinds: list | None = None) -> dict:
    """{key: [[placeIdx, bearing, elev, distM], ...]} for (key, lat, lon) panoramas with trusted north. far: the
    places (FAR_KINDS: peaks, ranges) listed up to FAR_RANGE_M, by the same test with the earth's curve, the canopy
    only round the eye (its first PANO_RANGE_M) and the terrain every FAR_STEP_M. shapes: an area place's outline
    (area_shapes): it is listed when one of its samples (area_samples) within reach is seen, at the nearest seen one,
    AREA_UP_M over its ground; a settlement the panorama stands in is always listed, at the horizon towards its point,
    distM 0. An area without a shape is listed untested at its point."""
    out = {}
    shapes = shapes or {}
    kinds = kinds or [None] * len(dots)
    tree = STRtree(shp_points(dots[:, 0], dots[:, 1]))
    far_idx = np.flatnonzero(far) if far is not None else np.array([], int)
    for key, lat, lon in panos:
        x, y = world.frame.xy(lat, lon)
        g = float(world.ground(np.array([x]), np.array([y]))[0])
        if not math.isfinite(g):
            continue
        eye = np.array([x, y, g + EYE_M])
        rows = []
        reach = PANO_RANGE_M if world.in_village(x, y) else PANO_RURAL_M
        here = Point(x, y)
        near = [int(i) for i in tree.query(here.buffer(reach)) if int(i) not in shapes]
        for i, shp in shapes.items():
            if shp.is_empty:  # not placed (a beach point far from any coast)
                continue
            if kinds[i] in SETTLEMENT_KINDS and shp.buffer(SETTLE_IN_M).contains(here):
                rows.append([i, round(bearing(lat, lon, latlon[i, 0], latlon[i, 1]), 1), 0.0, 0])  # in it: the horizon
                continue
            if shp.distance(here) > reach:
                continue
            up = AREA_UP_M.get(kinds[i], 2.0)
            for d, sx, sy in area_samples(shp, x, y, reach):
                if d < 1.0:
                    continue
                sz = float(world.ground(np.array([sx]), np.array([sy]))[0])
                if not math.isfinite(sz):
                    continue
                tgt = np.array([sx, sy, sz + up])
                if sees(world, eye, tgt, None, far=False):
                    rows.append([i, round((math.degrees(math.atan2(sx - x, sy - y)) + 360.0) % 360.0, 1),
                                 round(math.degrees(math.atan2(tgt[2] - eye[2], d)), 1), round(d)])
                    break
        for i in sorted(set(near) | {int(j) for j in far_idx}):
            d = math.hypot(dots[i, 0] - x, dots[i, 1] - y)
            if d < 1.0 or d > (FAR_RANGE_M if far is not None and far[i] else reach):
                continue
            if d > PANO_RANGE_M:  # a distant summit
                if not (world.terrain_clear(eye, dots[i], FAR_STEP_M, FAR_STEP_M)  # areas too, this far
                                         and sees(world, eye, dots[i], owns[i], far=False, canopy=PANO_RANGE_M)):
                    continue
            elif not areas[i] and not sees(world, eye, dots[i], owns[i], far=False):
                continue
            rows.append([i, round(bearing(lat, lon, latlon[i, 0], latlon[i, 1]), 1),
                         round(math.degrees(math.atan2(dots[i, 2] - float(drop(d)) - eye[2], d)), 1), round(d)])
        if rows:
            out[str(key)] = sorted(rows, key=lambda v: v[3])
    return out


# --- the whole -----------------------------------------------------------------------------------------------------
def load_world(data: Path, slug: str, rail: dict, places: list[dict]) -> World:
    from . import terrain
    from .chase_los import fetch_osm_buildings
    jdir = data / "journeys" / slug
    S = rail["samples"]
    frame = Frame(S[0]["lat"], S[0]["lon"])
    route = LineString([frame.xy(p["lat"], p["lon"]) for p in S])
    far = build_grid(frame, route.buffer(RANGE_M + 200.0), GRID_FAR_M, jdir / f"ground-grid-{GRID_FAR_M:g}m.npz")
    near = build_grid(frame, route.buffer(PANO_RANGE_M + 100.0), GRID_NEAR_M, jdir / f"ground-grid-{GRID_NEAR_M:g}m.npz")
    # The wide grid, only when a peak lies past the far grid: the route buffered to the furthest of them.
    reach = max([route.distance(Point(*frame.xy(p["lat"], p["lon"]))) for p in places if p.get("kind") in FAR_KINDS]
                or [0.0])
    wide = None
    if reach > RANGE_M:
        wide_m = min(math.ceil((reach + 1000.0) / 1000.0) * 1000.0, FAR_RANGE_M)
        wide = build_grid(frame, route.buffer(wide_m), GRID_WIDE_M, jdir / f"ground-grid-{GRID_WIDE_M:g}m-{wide_m:g}.npz")
    ground = Ground(near, far, wide)
    # Buildings: the chase's corridor (OSM, Overture heights), plus OSM around each point place off it.
    osm = fetch_osm_buildings(rail, jdir / "buildings-osm.json")
    ov_f = jdir / "buildings-overture.json"
    from .chase_los import load_buildings
    ov = load_buildings(ov_f) if ov_f.exists() else None
    corridor = route.buffer(400.0)
    want = [p for p in places if not p.get("area") and not corridor.contains(Point(*frame.xy(p["lat"], p["lon"])))]
    extra = place_buildings(jdir / "buildings-ambient.json", want)
    have = {b["id"] for b in osm["buildings"]}
    allb = {**osm, "buildings": osm["buildings"] + [b for b in extra["buildings"] if b["id"] not in have]}
    ell, msl = rail_ground(S, terrain.heights)
    scene = Scene.build(rail, allb, ell, msl, heights=ov)
    for pr in scene.prisms:  # each prism on its own ground (the grid), not on the nearest route sample's (chase_los)
        c = pr.poly.representative_point()
        g = float(ground(np.array([c.x]), np.array([c.y]))[0])
        if math.isfinite(g):
            k = int(np.argmin((scene.rail_xy[:, 0] - c.x) ** 2 + (scene.rail_xy[:, 1] - c.y) ** 2))
            shift = g - float(scene.ground[k])
            pr.base, pr.top = pr.base + shift, pr.top + shift
    # Overture's footprints without a height (Microsoft's and Google's mapped-from-imagery houses) where OSM has none:
    # chase_los leaves them out, but an unmapped house hides a bust from the street (Kardamyli, 2026-11-22). Each a
    # prism of UNMAPPED_HEIGHT_M on its own ground.
    if ov:
        from .chase_los import Prism, _polygon
        ptree = STRtree([p.poly for p in scene.prisms])
        extra = []
        for b in ov["buildings"]:
            if b.get("tags", {}).get("height"):
                continue
            poly = _polygon(frame, b)
            if poly is None or any(scene.prisms[int(j)].poly.intersection(poly).area > 0.2 * poly.area
                                   for j in ptree.query(poly, predicate="intersects")):
                continue
            c = poly.representative_point()
            g = float(ground(np.array([c.x]), np.array([c.y]))[0])
            if math.isfinite(g):
                extra.append(Prism(b["id"], poly, g, g + UNMAPPED_HEIGHT_M, "overture-footprint", poly.area))
        scene = Scene(scene.frame, scene.prisms + extra, scene.rail_s, scene.rail_xy, scene.ground, scene.ground_msl,
                      scene.source + f"; {len(extra)} Overture footprints without a height at {UNMAPPED_HEIGHT_M:g} m")
    # Vegetation over the whole reach (the drone's low sightlines and the panoramas').
    lat = [p["lat"] for p in S]
    lon = [p["lon"] for p in S]
    dlat = math.degrees((RANGE_M + 200.0) / 6371008.8)
    dlon = dlat / math.cos(math.radians(sum(lat) / len(lat)))
    box = (min(lat) - dlat, min(lon) - dlon, max(lat) + dlat, max(lon) + dlon)
    veg = fetch_vegetation(box, jdir / "vegetation-osm.json")
    settled = fetch_settlements(frame, box, jdir / "settlements-osm.json")
    return World(frame, ground, scene, Canopy(frame, veg), settled)


def fetch_settlements(frame: Frame, box: tuple[float, float, float, float], cache: Path) -> list:
    """OSM's settlement areas over a lat/lon box (landuse=residential, place=village|town|hamlet|suburb|
    neighbourhood ways), from the local Overpass, cached at `cache`: polygons in frame metres."""
    if cache.exists():
        els = json.loads(cache.read_text(encoding="utf-8"))["elements"]
    else:
        import requests
        from .stop_panos import OVERPASS
        b = ",".join(f"{v:.5f}" for v in box)
        q = (f'[out:json][timeout:25];(way["landuse"="residential"]({b});'
             f'way["place"~"^(village|town|hamlet|suburb|neighbourhood)$"]({b}););out geom;')
        r = requests.post(OVERPASS, data={"data": q}, timeout=60)
        r.raise_for_status()
        els = [{"id": e["id"], "geom": [[g["lat"], g["lon"]] for g in e.get("geometry") or []]}
               for e in r.json().get("elements", [])]
        cache.write_text(json.dumps({"source": "OpenStreetMap via local Overpass (ODbL)", "box": box, "elements": els}),
                         encoding="utf-8")
    out = []
    for e in els:
        if len(e["geom"]) >= 4:
            poly = Polygon([frame.xy(a, o) for a, o in e["geom"]]).buffer(0)
            if not poly.is_empty:
                out.append(poly)
    return out


PLACE_BLD_SAVE_EVERY = 50  # places between saves of buildings-ambient.json


def place_buildings(extra_f: Path, want: list[dict], query=None, every: int = PLACE_BLD_SAVE_EVERY) -> dict:
    """OSM buildings around each point place off the corridor (PLACE_BLD_R), one local-Overpass query a place, kept in
    extra_f: {source, around: [[lat, lon], ...] (the places asked about), buildings}. Only places not in `around` are
    asked (the file grows as the place list changes), and the file is saved every `every` places, atomically, so a run
    stopped part way (LA, 2026-11-23: about 650 of 1,135 places lost to a RAM stop) resumes where it was."""
    extra = json.loads(extra_f.read_text(encoding="utf-8")) if extra_f.exists() else \
        {"source": "OpenStreetMap via local Overpass (ODbL)", "around": [], "buildings": []}
    done = {tuple(a) for a in extra.get("around", [])}
    todo = [p for p in want if (round(p["lat"], 6), round(p["lon"], 6)) not in done]
    if not todo:
        return extra
    from .chase_los import _bbox, _query
    query = query or _query

    def save():
        tmp = extra_f.with_suffix(".tmp")
        tmp.write_text(json.dumps(extra), encoding="utf-8")
        tmp.replace(extra_f)
    known = {b["id"] for b in extra["buildings"]}
    t0 = time.time()
    for i, p in enumerate(todo, 1):
        for el in query(_bbox([p["lat"]], [p["lon"]], PLACE_BLD_R)):
            k = f"{el['type'][0]}{el['id']}"
            b = _to_building(k, el) if k not in known else None
            if b:
                extra["buildings"].append(b)
                known.add(k)
        extra["around"].append([round(p["lat"], 6), round(p["lon"], 6)])
        if i % every == 0:
            save()
            log(f"buildings around places: {i} of {len(todo)} asked, {len(extra['buildings'])} buildings, "
                f"{time.time() - t0:.0f}s")
    save()
    return extra


def _to_building(key: str, el: dict) -> dict | None:
    """An Overpass element (out geom) in buildings-osm.json's form."""
    if el["type"] == "way":
        g = el.get("geometry") or []
        return {"id": key, "tags": el.get("tags", {}), "outer": [[[q["lat"], q["lon"]] for q in g]], "inner": []} \
            if len(g) >= 4 else None
    outer = [[[q["lat"], q["lon"]] for q in m.get("geometry") or []] for m in el.get("members", []) if m.get("role") == "outer"]
    inner = [[[q["lat"], q["lon"]] for q in m.get("geometry") or []] for m in el.get("members", []) if m.get("role") == "inner"]
    return {"id": key, "tags": el.get("tags", {}), "outer": outer, "inner": inner} if outer else None


def build(data: Path, slug: str, places_doc: dict, out: Path | None = None, stop_panos: list[dict] | None = None) -> dict:
    """ambient-view.json for the web package data/web/<slug>/ (written there unless out is given). stop_panos: the
    package's panoramas (manifest.panos' fields), else read from the package's manifest.json."""
    web = data / "web" / slug
    rail = _rail(data, slug)
    places = places_doc["places"]
    t0 = time.time()
    world = load_world(data, slug, rail, places)
    log(f"world ready in {time.time() - t0:.0f}s: {len(world.scene.prisms)} buildings, {len(world.canopy.polys)} "
        f"vegetation shapes")
    dots, owns = place_dots(world, places)
    areas = np.array([bool(p.get("area")) for p in places])
    latlon = np.array([[p["lat"], p["lon"]] for p in places])
    t1 = time.time()
    from .dronetrack import read_track
    from . import memguard
    memguard.check("ambient view: the world loaded")
    track = read_track(web / "drone" / "track.json")  # rows as one array: a 100 min ride is 360k frames
    shapes = area_shapes(world, places, data / "journeys" / slug)
    area_pts = {i: drone_area_samples(world, shp, AREA_UP_M.get(places[i].get("kind"), 2.0))
                for i, shp in shapes.items() if places[i].get("kind") not in SETTLEMENT_KINDS}
    vis = drone_visible(world, track, dots, owns, areas, ranges=place_ranges(places), area_pts=area_pts)
    for v in vis:  # an area's row: its own dot, frame metres -> lat, lon, ellipsoid alt
        if len(v) == 6:
            la, lo = world.frame.latlon(v[3], v[4])
            v[3:] = [round(la, 6), round(lo, 6), round(v[5], 1)]
    log(f"drone: {len(vis)} intervals over {len({v[0] for v in vis})} places in {time.time() - t1:.0f}s")
    t2 = time.time()
    inset = []
    from .insetfiles import current
    cur = current(web)  # the list the manifest names (inset-<v>.json; inset.json before 2026-11-24)
    if cur is not None:
        doc = json.loads(cur.read_text(encoding="utf-8"))
        inset = trusted(doc["panos"])
    if stop_panos is None:
        stop_panos = json.loads((web / "manifest.json").read_text(encoding="utf-8"))["panos"]
    stops = trusted(stop_panos)
    far = place_ranges(places) > RANGE_M
    kinds = [p.get("kind") for p in places]
    pin = pano_places(world, inset, dots, owns, areas, latlon, far, shapes, kinds)
    pst = pano_places(world, stops, dots, owns, areas, latlon, far, shapes, kinds)
    log(f"panoramas: {len(pin)} of {len(inset)} inset and {len(pst)} of {len(stops)} package panoramas see a place, "
        f"in {time.time() - t2:.0f}s")
    lla = [world.frame.latlon(x, y) for x, y in dots[:, :2]]
    doc = {"format": FORMAT, "createdAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "about": "dot: WGS84 ellipsoid metres (drone/track.json's altEll). drone.visible: [placeIdx, t0, t1] in the "
                    "base film's seconds, sorted by t0 (an area's row: [placeIdx, t0, t1, lat, lon, altEll], its dot "
                    "for that interval): the dot inside the drone frame (the track's hfovDeg, 16:9, 3% in "
                    "from the edges) within rangeM and not occluded (terrain, buildings, canopy); an area place (a "
                    "village, a bay) is not occlusion-tested. panos: by panorama id (inset.json's, manifest.panos'), "
                    "[placeIdx, bearing (true north), elevation from a 2.5 m eye, metres], trusted north only",
           "places": [p["id"] for p in places],
           "dot": [[round(a, 6), round(b, 6), round(float(z), 1)] for (a, b), z in zip(lla, dots[:, 2])],
           "drone": {"stepS": STEP_S, "rangeM": RANGE_M, "farRangeM": FAR_RANGE_M, "farKinds": sorted(FAR_KINDS),
                     "visible": vis},
           "panos": {"inset": pin, "stops": pst},
           "from": {"version": VERSION, "places": places_sha(places_doc), "stops": sorted(k for k, _, _ in stops)}}
    dst = out or (web / "ambient-view.json")
    tmp = dst.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    tmp.replace(dst)
    log(f"{dst}: {dst.stat().st_size / 1e6:.2f} MB in {time.time() - t0:.0f}s")
    return doc


def _rail(data: Path, slug: str) -> dict:
    for f in (data.parent / "rails" / f"{slug}.json", ROOT / "rails" / f"{slug}.json"):
        if f.exists():
            return json.loads(f.read_text(encoding="utf-8"))
    raise SystemExit(f"no Rail for {slug}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("slug")
    ap.add_argument("--data", default=str(ROOT / "data"))
    ap.add_argument("--places", default=None, help="the places (default <data>/ambient/<slug>.json)")
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    data = Path(a.data)
    pf = Path(a.places) if a.places else data / "ambient" / f"{a.slug}.json"
    build(data, a.slug, json.loads(pf.read_text(encoding="utf-8")), Path(a.out) if a.out else None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
