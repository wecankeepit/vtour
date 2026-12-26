"""Phase 9 hybrid bake: the moving parts from the Google 3D Tiles mesh, the stops from the panoramas.

Between stops the camera is one continuous move over the Google Photorealistic
3D Tiles mesh (a low "virtual dashcam" follow along the smoothed Rail); at each
stop it settles, eases down to the panorama's own height and position with the
headings aligned, and crossfades into the real Street View panorama for the
dwell and its narration, then crossfades back and climbs away. One transition
per stop instead of one every 12 m.

The mesh frames are drawn by the player's capture page (player/mesh.html,
driven by player/scripts/mesh_capture.mjs on a dev server whose origin the
browser key allows): fixed clock, fixed tile selection, every frame waits for
its tiles. The flat cut is one 80° view along the gaze; the 360 frame is six
cube faces (FACE_FOV, slightly over 90° so the seams sample inside a face)
stitched to equirect around the gaze. Tiles are streamed only for the views
the timeline needs and are never written to disk; the JPEG frames are
intermediate and deleted with the chunk once encoded.

Heights: the Rail's SRTM ground is off by up to 28 m on this rail, so the
camera rides on a profile of the rendered mesh itself (ground_profile: the
most detailed mesh height at every Rail sample, a low percentile over a moving
window to reject cars, awnings and tree crowns, then smoothed).
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
MESH_DIR = ROOT / "data" / "mesh"
DRIVER = ROOT / "player" / "scripts" / "mesh_capture.mjs"
R_EARTH = 6371008.8

CRUISE_H_M = 10.0        # camera height above the mesh ground while moving (task 1 sweep)
CRUISE_PITCH = -10.0     # flat cut looks slightly down while moving
STOP_H_M = 6.0           # the mesh camera ends this high over the panorama: at its own 2.5 m it sits in melted
                         # street furniture (the Battle Monument base), so the crossfade carries the last drop
DESCEND_S = 6.0          # ease down (and onto the panorama) over the last seconds of the approach
XFADE_S = 1.6            # mesh <-> panorama crossfade, ending on arrival / starting on departure
FACE = 1080              # cube face size (4320-wide equirect, downsampled to the output)
FACE_FOV = 92.0
FLAT_HFOV = 80.0
PATH_SIGMA_M = 6.0       # camera path: the Rail's position smoothed (kerb jogs and crossings are the Rail's, not the camera's)
GROUND_WIN_M = 30.0
GROUND_PCT = 20
GROUND_SIGMA_M = 12.0
CLEAR_M = 2.0            # stay this far over a crown or awning on the Rail (mesh trees are solid lumps)
CLEAR_WIN_M = 25.0
CLEAR_SIGMA_M = 8.0
SIDE_OFFS = np.arange(-14.0, 14.01, 2.0)  # mesh probes across the path, m (right +)
SIDE_MAX_M = 10.0        # the camera moves at most this far off the Rail
SIDE_CLEAR_M = 6.0       # and wants nothing reaching its height within this distance either side
SIDE_MARGIN_M = 1.0
SIDE_HOLD_M = 15.0
SIDE_SIGMA_M = 10.0
OBST_LAT_M = 7.0         # an obstacle is mesh within this distance across of the camera (6 m, plus the probes' 2 m spacing) ...
OBST_BELOW_M = 3.0       # ... reaching above the camera height minus this
OBST_PUSH_M = 6.0        # the camera moves at most this far sideways to get away from obstacles ...
OBST_SIGMA_M = 15.0
LIFT_MAX_M = 8.0         # ... and lifts over those that remain only if they top out less than this above it
CLEAR_OFFROAD_M = 4.0    # crown clearance off the roads (parks, plazas), where the camera flies over the trees
AVOID_S_M = 15.0        # within this much Rail of a stop ...
AVOID_PUSH_M = 4.0       # ... the camera leans this far away from the stop's object (to the road's far side)
NARROW_M = 10.0          # facades this close on both sides make a narrow street (Saint Paul Place: 8 to 12 m) ...
NARROW_H_M = 15.0        # ... flown at this height instead
ROAD_MAX_M = 15.0        # the camera flies the nearest road centreline within this distance of the Rail
ROAD_FAR_M = 35.0        # stretches with no road that close (a park beside its street) take one this far away
CORNER_GAIN_M2 = 50.0    # outward lean at a corner: curvature (rad/m) times this, metres ...
CORNER_MAX_M = 4.0       # ... at most this
CORNER_SIGMA_M = 8.0
CAMERA_RULES = ["road centre", "canopy clearance", "narrow streets 15 m", "obstacles (push, lift)", "bridge decks as ground",
                "off-road runs fly the street beside", "corner lean", "gaze 50 m ahead", "tight corners 15 m"]
CORNER_TURN_DEG = 45.0   # a turn sharper than this ...
CORNER_CLOSE_M = 6.0
CORNER_SPAN_M = 30.0     # ... within this much Rail lifts the camera toward NARROW_H_M (the 360 sees the corner every way)
LOOKAHEAD_M = 50.0      # the gaze aims at the Rail this far ahead
ROAD_MAX_ANGLE = 35.0    # running roughly the same way as the Rail (not the cross street at a corner)
# Roads a camera may follow: not footways (the Rail's own pavements), tracks, alleys, aisles or driveways.
ROAD_EXCLUDE = "footway|path|steps|cycleway|corridor|bridleway|track|elevator|platform|construction|proposed|abandoned"
SERVICE_EXCLUDE = {"alley", "parking_aisle", "driveway", "drive-through", "emergency_access"}
OVERPASS_URL = os.environ.get("OVERPASS_URL", "http://127.0.0.1:12345/api/interpreter")
SSE = 16                 # 8 needed ~0.6 s a view and a 2 GB tile cache; 16 is ~0.25 s


def log(msg):
    print(f"[hybrid] {msg}", file=sys.stderr, flush=True)


def _smooth(x):
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3 - 2 * x)


def _gauss1d(y: np.ndarray, sigma_samples: float) -> np.ndarray:
    if sigma_samples <= 0:
        return y
    r = int(3 * sigma_samples) + 1
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma_samples) ** 2)
    k /= k.sum()
    pad = np.pad(y, (r, r), mode="edge")
    return np.convolve(pad, k, mode="valid")


# --- the capture driver ------------------------------------------------------

def player_url() -> str:
    return os.environ.get("JE_PLAYER_URL", "http://localhost:4175")


def run_driver(mode: str, job: dict, out: Path, log_path: Path | None = None) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    job_path = out.with_suffix(".job.json") if mode == "ground" else out / "job.json"
    job_path.parent.mkdir(parents=True, exist_ok=True)
    job_path.write_text(json.dumps(job), encoding="utf-8")
    env = {**os.environ, "JE_PLAYER_URL": player_url()}
    with open(log_path or os.devnull, "a", encoding="utf-8") as lf:
        r = subprocess.run(["node", str(DRIVER), mode, str(job_path), str(out)], env=env, stdout=lf, stderr=subprocess.STDOUT)
    if r.returncode != 0:
        raise SystemExit(f"mesh capture ({mode}) failed; see {log_path}")


# --- ground under the camera ---------------------------------------------------

def ground_profile(rail: dict, refresh: bool = False) -> np.ndarray:
    """Mesh ground (ellipsoid metres) at every Rail sample, robust and smooth; cached per rail."""
    S = rail["samples"]
    cache = MESH_DIR / f"{rail['slug']}-ground.json"
    if refresh or not cache.exists():
        log(f"sampling mesh ground at {len(S)} Rail samples")
        run_driver("ground", {"w": 640, "h": 360, "sse": SSE, "points": [{"lat": p["lat"], "lon": p["lon"]} for p in S]},
                   cache, MESH_DIR / "ground.log")
    raw = json.loads(cache.read_text(encoding="utf-8"))["heights"]
    rail_g = np.array([p.get("groundEllM", p.get("groundM", 0.0) - 33.6) for p in S], dtype=float)
    h = np.array([np.nan if v is None else v for v in raw], dtype=float)
    # Misses fall back to the Rail's ground shifted by the median mesh offset.
    ok = np.isfinite(h)
    off = np.nanmedian(h - rail_g) if ok.any() else 0.0
    h = np.where(ok, h, rail_g + off)
    spacing = (S[-1]["s"] - S[0]["s"]) / max(1, len(S) - 1)
    half = max(1, int(GROUND_WIN_M / spacing / 2))
    low = np.array([np.percentile(h[max(0, i - half):i + half + 1], GROUND_PCT) for i in range(len(h))])
    return _gauss1d(low, GROUND_SIGMA_M / spacing)


def side_profile(rail: dict, path: "RailPath", refresh: bool = False) -> tuple[np.ndarray, np.ndarray]:
    """Top-most mesh surface on a line across the smoothed path at every sample (SIDE_OFFS); cached per rail."""
    cache = MESH_DIR / f"{rail['slug']}-sides.json"
    if refresh or not cache.exists():
        pts = path.side_points()
        log(f"sampling mesh tops at {len(pts)} points beside the Rail")
        run_driver("ground", {"w": 640, "h": 360, "sse": SSE, "points": pts}, cache, MESH_DIR / "ground.log")
    raw = json.loads(cache.read_text(encoding="utf-8"))["heights"]
    T = np.array([-1e9 if v is None else v for v in raw], dtype=float).reshape(len(path.s), len(SIDE_OFFS))
    return SIDE_OFFS.copy(), T


def roads(rail: dict, refresh: bool = False) -> list[list[tuple[float, float]]]:
    """OSM road centrelines (lat, lon polylines) around the Rail, from the local Overpass; cached per rail."""
    cache = MESH_DIR / f"{rail['slug']}-roads.json"
    if refresh or not cache.exists():
        import urllib.parse
        import urllib.request
        lat = [p["lat"] for p in rail["samples"]]
        lon = [p["lon"] for p in rail["samples"]]
        pad = 0.0005
        bbox = f"{min(lat) - pad},{min(lon) - pad},{max(lat) + pad},{max(lon) + pad}"
        q = f'[out:json][timeout:60];way["highway"]["highway"!~"^({ROAD_EXCLUDE})$"]({bbox});out geom;'
        req = urllib.request.Request(OVERPASS_URL, data=urllib.parse.urlencode({"data": q}).encode(),
                                     headers={"User-Agent": "journey-engine/phase9"})
        with urllib.request.urlopen(req, timeout=90) as r:
            els = json.loads(r.read().decode("utf-8"))["elements"]
        lines = [{"id": w["id"], "highway": w.get("tags", {}).get("highway"), "name": w.get("tags", {}).get("name"),
                  "geom": [[g["lat"], g["lon"]] for g in w.get("geometry", [])]} for w in els
                 if w.get("geometry") and w.get("tags", {}).get("service") not in SERVICE_EXCLUDE]
        MESH_DIR.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({"source": "OpenStreetMap via local Overpass (ODbL)", "query": q, "ways": lines}),
                         encoding="utf-8")
        log(f"{len(lines)} road ways around the Rail")
    return [[tuple(g) for g in w["geom"]] for w in json.loads(cache.read_text(encoding="utf-8"))["ways"]]


def top_profile(rail: dict) -> np.ndarray:
    """The top-most mesh surface over every Rail sample (tree crowns, awnings, bridges), from the ground cache."""
    raw = json.loads((MESH_DIR / f"{rail['slug']}-ground.json").read_text(encoding="utf-8"))["heights"]
    return np.array([-1e9 if v is None else v for v in raw], dtype=float)


# --- the camera path -----------------------------------------------------------

class RailPath:
    """The Rail in local metres, position smoothed along s, with the mesh ground."""

    def __init__(self, rail: dict, ground: np.ndarray, top: np.ndarray | None = None):
        S = rail["samples"]
        self.s = np.array([p["s"] for p in S])
        self.lat0, self.lon0 = S[0]["lat"], S[0]["lon"]
        self.k = math.cos(math.radians(self.lat0))
        e = np.array([math.radians(p["lon"] - self.lon0) * R_EARTH * self.k for p in S])
        n = np.array([math.radians(p["lat"] - self.lat0) * R_EARTH for p in S])
        self.spacing = (self.s[-1] - self.s[0]) / max(1, len(S) - 1)
        self.e, self.n = _gauss1d(e, PATH_SIGMA_M / self.spacing), _gauss1d(n, PATH_SIGMA_M / self.spacing)
        # Unit normal to the smoothed path, pointing right of travel.
        te, tn = np.gradient(self.e), np.gradient(self.n)
        tl = np.hypot(te, tn) + 1e-9
        self.re, self.rn = tn / tl, -te / tl
        self.g = ground
        self.top = top
        self.sides: tuple[np.ndarray, np.ndarray] | None = None  # (offsets, tops[sample, offset]) from side_profile
        self.road: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None  # (de, dn, on road) from snap_roads
        self.avoid: list[tuple[float, float, float]] = [(st["s"], *self.en(st["lat"], st["lon"])) for st in rail.get("stops", [])]
        self._cruise: dict = {}
        self._shift: dict = {}

    def snap_roads(self, lines: list[list[tuple[float, float]]], far_pass: bool = False) -> float:
        """Offset of every sample to the nearest road centreline within ROAD_MAX_M running the Rail's way.

        Walking Rails follow pavements a few metres from the facades; the mesh camera flies the road instead,
        with the Rail's s and the timeline's gaze unchanged. Returns the share of samples on a road."""
        seg = []
        for line in lines:
            pts = [self.en(lat, lon) for lat, lon in line]
            seg += [(*a, *b) for a, b in zip(pts, pts[1:]) if a != b]
        if not seg:
            self.road = None
            return 0.0
        S = np.array(seg)
        ax, ay, bx, by = S[:, 0], S[:, 1], S[:, 2], S[:, 3]
        vx, vy = bx - ax, by - ay
        L2 = vx * vx + vy * vy
        sdir = np.degrees(np.arctan2(vx, vy))
        de, dn, ok = np.zeros(len(self.s)), np.zeros(len(self.s)), np.zeros(len(self.s), bool)
        tdir = np.degrees(np.arctan2(np.gradient(self.e), np.gradient(self.n)))
        max_d = np.full(len(self.s), ROAD_FAR_M if far_pass else ROAD_MAX_M)
        for i in range(len(self.s)):
            px, py = self.e[i], self.n[i]
            t = np.clip(((px - ax) * vx + (py - ay) * vy) / L2, 0, 1)
            qx, qy = ax + t * vx, ay + t * vy
            d = np.hypot(qx - px, qy - py)
            ang = np.abs((sdir - tdir[i] + 90) % 180 - 90)  # undirected
            d = np.where((ang <= ROAD_MAX_ANGLE) & (d <= max_d[i]), d, np.inf)
            j = int(np.argmin(d))
            if np.isfinite(d[j]):
                de[i], dn[i], ok[i] = qx[j] - px, qy[j] - py, True
        # A single sample on or off a road between others is noise (a crossing, a gap in a way).
        ok = np.array([np.median(ok[max(0, i - 2):i + 3]) > 0.5 for i in range(len(ok))])
        if not far_pass and not ok.all():
            # A park or plaza with no road within ROAD_MAX_M: fly the street beside it instead (ROAD_FAR_M).
            near = (np.where(ok, de, 0.0), np.where(ok, dn, 0.0), ok)
            self.snap_roads(lines, far_pass=True)
            fe, fn, fok = self.road
            take = ~ok & fok
            # One street per off-road run: keep the side most of its samples found (a park between two streets
            # would otherwise swap sides mid-run) and fill the others in between along the run.
            side = np.sign(fe * self.re + fn * self.rn)
            i = 0
            while i < len(take):
                if not take[i]:
                    i += 1
                    continue
                j = i
                while j < len(take) and take[j]:
                    j += 1
                run = np.arange(i, j)
                # The side of the roads just before and after the run, when both agree, wins (no swing across
                # the park at each end); with no road on that side the camera bridges between them in a line.
                nb = [k for k in (i - 1, j) if 0 <= k < len(ok) and ok[k]]
                nside = {float(np.sign(near[0][k] * self.re[k] + near[1][k] * self.rn[k])) for k in nb}
                want = nside.pop() if len(nb) == 2 and len(nside) == 1 else \
                    (1.0 if (side[run] > 0).sum() >= (side[run] < 0).sum() else -1.0)
                keep = run[side[run] == want]
                if len(nb) == 2 and len(keep) < len(run) / 2:
                    keep = np.array(nb)
                    src_e, src_n = near[0], near[1]
                else:
                    src_e, src_n = fe, fn
                drop = np.setdiff1d(run, keep)
                if len(keep) and len(drop):
                    fe[drop], fn[drop] = np.interp(drop, keep, src_e[keep]), np.interp(drop, keep, src_n[keep])
                i = j
            self.road = (np.where(take, fe, near[0]), np.where(take, fn, near[1]), ok | take)
            self._shift.clear()
            self._cruise.clear()
            return float(self.road[2].mean())
        self.road = (np.where(ok, de, 0.0), np.where(ok, dn, 0.0), ok)
        self._shift.clear()
        self._cruise.clear()
        return float(ok.mean())

    def at(self, s: float) -> tuple[float, float, float]:
        return (float(np.interp(s, self.s, self.e)), float(np.interp(s, self.s, self.n)), float(np.interp(s, self.s, self.g)))

    def side_push(self, height: float) -> np.ndarray:
        """Sideways offset per sample (m, right +): the nearest place to the Rail with nothing within SIDE_CLEAR_M
        of the camera that reaches up to it (facades beside a pavement, crowns beside a path), smoothed."""
        if self.sides is None:
            return np.zeros(len(self.s))
        if ("side", height) not in self._shift:
            offs, T = self.sides
            x = np.zeros(len(self.s))
            for i in range(len(self.s)):
                blocked = T[i] > self.g[i] + height - SIDE_MARGIN_M
                best, cost = 0.0, 1e9
                for c in np.arange(-SIDE_MAX_M, SIDE_MAX_M + 0.01, 1.0):
                    near = np.abs(offs - c) <= SIDE_CLEAR_M
                    # Each blocked probe near the camera costs more than any shift; then the smallest shift wins.
                    k = 100.0 * blocked[near].sum() + abs(c)
                    if k < cost:
                        best, cost = c, k
                x[i] = best
            half = max(1, int(SIDE_HOLD_M / self.spacing))
            # Hold the widest shift a little either side (median keeps single-probe flicker out), then smooth.
            med = np.array([np.median(x[max(0, i - 2):i + 3]) for i in range(len(x))])
            held = np.array([med[max(0, i - half):i + half + 1][np.argmax(np.abs(med[max(0, i - half):i + half + 1]))]
                             for i in range(len(med))])
            self._shift[("side", height)] = held
        return self._shift[("side", height)]

    def shift(self, height: float) -> tuple[np.ndarray, np.ndarray]:
        """Camera offset from the smoothed Rail per sample (east, north): the road centre where there is one,
        the side-probe push elsewhere, blended and smoothed so the camera drifts between them."""
        if height not in self._shift:
            x = self.side_push(height)
            oe, on = x * self.re, x * self.rn
            if self.road is not None:
                de, dn, ok = self.road
                oe, on = np.where(ok, de, oe), np.where(ok, dn, on)
            # Near a stop, lean away from the stop's own object (a monument beside the road melts in the mesh).
            for ss, oe_, on_ in self.avoid:
                w = np.clip(1 - np.abs(self.s - ss) / AVOID_S_M, 0, 1)
                side = np.sign((oe_ - self.e) * self.re + (on_ - self.n) * self.rn)  # +1: object on the right
                oe, on = oe - side * w * AVOID_PUSH_M * self.re, on - side * w * AVOID_PUSH_M * self.rn
            # Obstacles: any mesh within OBST_LAT_M across of the camera reaching above its height minus
            # OBST_BELOW_M (a parking-deck ledge beside the road, a facade at a kerb). Move sideways, at most
            # OBST_PUSH_M, to the nearest place with fewer of them; cruise_h lifts over what is left if it is low.
            if self.sides is not None:
                offs, T = self.sides
                x0 = oe * self.re + on * self.rn
                hit = T > (self.g + height - OBST_BELOW_M)[:, None]
                push = np.zeros(len(self.s))
                for i in range(len(self.s)):
                    def count(c):
                        return int(hit[i][np.abs(offs - (x0[i] + c)) <= OBST_LAT_M].sum())
                    n0 = count(0.0)
                    if n0:
                        cands = [c for c in np.arange(-OBST_PUSH_M, OBST_PUSH_M + 0.01, 1.0) if abs(x0[i] + c) <= SIDE_MAX_M]
                        best = min(cands, key=lambda c: (count(c), abs(c)), default=0.0)
                        if count(best) < n0:
                            push[i] = best
                push = np.array([np.median(push[max(0, i - 2):i + 3]) for i in range(len(push))])
                half = max(1, int(SIDE_HOLD_M / self.spacing))
                push = np.array([push[max(0, i - half):i + half + 1][np.argmax(np.abs(push[max(0, i - half):i + half + 1]))]
                                 for i in range(len(push))])
                self.obstacle_share = float((np.abs(push) > 0.5).mean())
                push = _gauss1d(push, OBST_SIGMA_M / self.spacing)  # a slow sideways drift, never a dodge
                oe, on = oe + push * self.re, on + push * self.rn
            # Corners: lean toward the outside of the turn, so the building on the inside corner (which the gaze,
            # turning early, sweeps across) is not at arm's length.
            th = np.unwrap(np.arctan2(np.gradient(self.e), np.gradient(self.n)))  # compass bearing of travel
            kappa = _gauss1d(np.gradient(th) / self.spacing, CORNER_SIGMA_M / self.spacing)  # rad/m, + turning right
            lean = np.clip(-kappa * CORNER_GAIN_M2, -CORNER_MAX_M, CORNER_MAX_M)  # right turn: lean left
            oe, on = oe + lean * self.re, on + lean * self.rn
            sig = SIDE_SIGMA_M / self.spacing
            self._shift[height] = (_gauss1d(oe, sig), _gauss1d(on, sig))
        return self._shift[height]

    def lateral(self, height: float) -> np.ndarray:
        """The camera offset across the path (m, right +), for the clearance probes."""
        oe, on = self.shift(height)
        return oe * self.re + on * self.rn

    def cruise_at(self, s: float, height: float) -> tuple[float, float]:
        """Camera east/north while moving: the smoothed Rail plus shift()."""
        oe, on = self.shift(height)
        e, n, _ = self.at(s)
        return e + float(np.interp(s, self.s, oe)), n + float(np.interp(s, self.s, on))

    def cruise_h(self, s: float, height: float) -> float:
        """Camera height while moving: `height` over the ground, lifted CLEAR_M over any crown or awning under it.

        The lift is a plateau widened by CLEAR_WIN_M on each side and then smoothed, so the camera rises
        before a tree and settles after it instead of bobbing over each crown."""
        if height not in self._cruise:
            want = self.g + height
            top = self.top
            if self.sides is not None:
                offs, T = self.sides
                x = self.lateral(height)
                # Narrow streets: facades within NARROW_M on both sides of the camera lift it toward NARROW_H_M
                # (a plateau like the canopy lift), where the mesh walls would otherwise smear past at 10 m.
                if NARROW_H_M > height:
                    tall = T > (self.g + height - SIDE_MARGIN_M)[:, None]
                    rel = offs[None, :] - x[:, None]
                    narrow = ((tall & (rel > 0) & (rel <= NARROW_M)).any(1) & (tall & (rel < 0) & (rel >= -NARROW_M)).any(1))
                    narrow = np.array([np.median(narrow[max(0, i - 2):i + 3]) > 0.5 for i in range(len(narrow))])
                    half = max(1, int(CLEAR_WIN_M / self.spacing))
                    narrow = np.array([narrow[max(0, i - half):i + half + 1].any() for i in range(len(narrow))])
                    # Tight corners: the travel bearing turns more than CORNER_TURN_DEG within CORNER_SPAN_M. The gaze
                    # sweeps the inside-corner building there, so the camera rises over the corner like a narrow street.
                    oe, on = self.shift(height)
                    ce, cn = self.e + oe, self.n + on  # the camera's own path (road centre), not the pavement's jogs
                    th = np.degrees(np.unwrap(np.arctan2(np.gradient(ce), np.gradient(cn))))
                    k = max(1, int(CORNER_SPAN_M / 2 / self.spacing))
                    turn = np.abs(th[np.minimum(np.arange(len(th)) + k, len(th) - 1)] - th[np.maximum(np.arange(len(th)) - k, 0)])
                    # ... and only where a building comes within OBST_LAT_M of the camera there (an open corner is fine).
                    close = (tall & (np.abs(rel) <= CORNER_CLOSE_M)).any(1)
                    close = np.array([close[max(0, i - k):i + k + 1].any() for i in range(len(close))])
                    corner = (turn > CORNER_TURN_DEG) & close
                    corner = np.array([corner[max(0, i - half):i + half + 1].any() for i in range(len(corner))])
                    self.corner_share = float((corner & ~narrow).mean())
                    want = np.where(narrow | corner, self.g + NARROW_H_M, want)
                    self.narrow_share = float(narrow.mean())
                rel = offs[None, :] - x[:, None]
                base = want  # the camera height so far (narrow streets already lifted)
                top = np.where(np.abs(rel) <= 2.0, T, -1e9).max(1)  # what is under the camera
                if self.top is not None:
                    top = np.where(np.abs(x) < 1.0, np.maximum(top, self.top), top)
                # Off the roads (parks, plazas) the crowns under the camera get more room.
                off = ~self.road[2] if self.road is not None else np.ones(len(x), bool)
                # On a road the surface under the camera is the road itself (a bridge deck, a viaduct over the
                # Rail's ground): ride `height` over it, less 2 m so a bus or a crown over the lane is no jolt.
                need = top + np.where(off, CLEAR_OFFROAD_M, max(CLEAR_M, height - 2.0))
                # Low obstacles beside the camera that the sideways push could not clear: lift over them too
                # (tall facades are left to the push and the narrow-street lift; the camera never climbs a building).
                beside = (np.abs(rel) <= OBST_LAT_M) & (T > (base - OBST_BELOW_M)[:, None]) & (T < (base + LIFT_MAX_M)[:, None])
                need = np.maximum(need, np.where(beside, T, -1e9).max(1) + CLEAR_M)
                top = None
            else:
                need = top + CLEAR_M if top is not None else None
            if need is not None:
                half = max(1, int(CLEAR_WIN_M / self.spacing))
                need = np.array([need[max(0, i - half):i + half + 1].max() for i in range(len(need))])
                want = np.maximum(want, need)
            self._cruise[height] = _gauss1d(want, CLEAR_SIGMA_M / self.spacing)
        return float(np.interp(s, self.s, self._cruise[height]))

    def side_points(self) -> list[dict]:
        pts = []
        for i in range(len(self.s)):
            for o in SIDE_OFFS:
                lat, lon = self.to_ll(self.e[i] + o * self.re[i], self.n[i] + o * self.rn[i])
                pts.append({"lat": lat, "lon": lon})
        return pts

    def ground_en(self, e: float, n: float) -> float:
        """Ground at the Rail sample nearest a local point (panorama positions are a few metres off the Rail)."""
        i = int(np.argmin((self.e - e) ** 2 + (self.n - n) ** 2))
        return float(self.g[i])

    def to_ll(self, e: float, n: float) -> tuple[float, float]:
        return (self.lat0 + math.degrees(n / R_EARTH), self.lon0 + math.degrees(e / (R_EARTH * self.k)))

    def en(self, lat: float, lon: float) -> tuple[float, float]:
        return (math.radians(lon - self.lon0) * R_EARTH * self.k, math.radians(lat - self.lat0) * R_EARTH)


@dataclass
class Shot:
    """What one output frame shows: a mesh pose, a panorama, or a blend of both."""
    lat: float
    lon: float
    h: float           # ellipsoid metres
    heading: float     # gaze, compass
    pitch: float       # flat-cut pitch
    pano: int | None   # panorama index for the stop being entered, dwelt at or left
    w_pano: float      # 0 = all mesh, 1 = all panorama

    def key(self):
        return (round(self.lat, 7), round(self.lon, 7), round(self.h, 2), round(self.heading, 2), round(self.pitch, 2))


def plan_shots(tl, path: RailPath, panos, *, height: float = CRUISE_H_M, pitch: float = CRUISE_PITCH,
               stops: bool = True, mesh_stops: frozenset = frozenset()) -> list[Shot]:
    """One Shot per timeline frame: cruise at `height` over the mesh; at each stop descend onto its panorama and fade.

    The flat cut's pitch adds the timeline's (a dwellPano's pitch through the dwell, capped there).
    Stops in mesh_stops (no Street View line of sight) stay on the mesh at cruise height."""
    spans = []  # (t_arrive, t_leave, pano index, pano e, n, dwell pitch)
    if stops and panos is not None:
        for ev in tl.events:
            if ev["type"] != "stop":
                continue
            st = tl.stops[ev["stop"]]
            if st.i in mesh_stops:
                continue  # no Street View sees this stop: its dwell is filmed from the mesh
            # The pano the timeline placed the stop on (its dwellPano pick), else the nearest.
            ids = [x["id"] for x in panos.p]
            i = ids.index(st.dwell_pano_id) if st.dwell_pano_id in ids else int(np.argmin([abs(x - st.s) for x in panos.s]))
            pe, pn = path.en(panos.p[i]["lat"], panos.p[i]["lon"])
            from .timeline import DWELL_PITCH_MAX
            dp = max(-DWELL_PITCH_MAX, min(DWELL_PITCH_MAX, st.dwell_pitch or 0.0))
            spans.append((ev["t0"], ev["t1"], i, pe, pn, dp))
    shots = []
    for fr in tl.frames:
        _, _, g = path.at(fr.s)
        e, n = path.cruise_at(fr.s, height)
        hc = path.cruise_h(fr.s, height)
        h, p, pano, w = hc, pitch + fr.gaze_pitch, None, 0.0
        for t_in, t_out, i, pe, pn, dpitch in spans:
            # 0 far from the stop, 1 at it: down over DESCEND_S before arrival, up over DESCEND_S after leaving.
            if t_in - DESCEND_S <= fr.t <= t_out + DESCEND_S:
                k = 1.0 if t_in <= fr.t <= t_out else float(_smooth(1 - (t_in - fr.t) / DESCEND_S if fr.t < t_in
                                                                    else 1 - (fr.t - t_out) / DESCEND_S))
                e, n = e + k * (pe - e), n + k * (pn - n)
                gp = path.ground_en(pe, pn)
                h = hc + k * (gp + STOP_H_M - hc)
                # The dwell pano's pitch eases in with the 6 s descent and out with the climb (the timeline's
                # 0.6 s ease tilted Battle Monument's 30 degrees at 50 deg/s: 12 flow spikes in the flat cut).
                p = pitch * (1 - k) + k * dpitch
                pano = i
                if fr.t < t_in:
                    w = float(_smooth(1 - (t_in - fr.t) / XFADE_S))
                elif fr.t > t_out:
                    w = float(_smooth(1 - (fr.t - t_out) / XFADE_S))
                else:
                    w = 1.0
                break
        lat, lon = path.to_ll(e, n)
        shots.append(Shot(lat, lon, h, fr.gaze_yaw, p, pano, w))
    return shots


# --- views and the cube ----------------------------------------------------------

CUBE = [("f", 0, 0), ("r", 90, 0), ("b", 180, 0), ("l", 270, 0), ("u", 0, 90), ("d", 0, -90)]


def views_for(shot: Shot, name: str, kind: str) -> list[dict]:
    base = {"lon": shot.lon, "lat": shot.lat, "h": shot.h}
    if kind == "flat":
        return [{**base, "name": f"{name}-flat", "heading": shot.heading % 360, "pitch": shot.pitch, "fov": FLAT_HFOV}]
    return [{**base, "name": f"{name}-{c}", "heading": (shot.heading + dh) % 360, "pitch": dp, "fov": FACE_FOV} for c, dh, dp in CUBE]


_EQ: dict = {}


def _cube_maps(width: int, face: int):
    """Equirect (gaze at the centre column) <- 6-face atlas, faces in CUBE order, side by side."""
    key = (width, face)
    if key in _EQ:
        return _EQ[key]
    h = width // 2
    lon = (np.arange(width, dtype=np.float64) + 0.5) / width * 2 * np.pi - np.pi
    lat = np.pi / 2 - (np.arange(h, dtype=np.float64) + 0.5) / h * np.pi
    lon, lat = np.meshgrid(lon, lat)
    d = np.stack([np.cos(lat) * np.sin(lon), np.cos(lat) * np.cos(lon), np.sin(lat)], -1)  # east, north, up (gaze = north)
    t = math.tan(math.radians(FACE_FOV / 2))
    best = np.full(lon.shape, -np.inf)
    mx = np.zeros(lon.shape, np.float32)
    my = np.zeros(lon.shape, np.float32)
    for j, (_, hd, pd) in enumerate(CUBE):
        hr, pr = math.radians(hd), math.radians(pd)
        f = np.array([math.sin(hr) * math.cos(pr), math.cos(hr) * math.cos(pr), math.sin(pr)])
        r = np.array([math.cos(hr), -math.sin(hr), 0.0])
        u = np.cross(r, f)
        df = d @ f
        sel = df > best
        x = (d @ r) / np.maximum(df, 1e-9) / t
        y = (d @ u) / np.maximum(df, 1e-9) / t
        best = np.where(sel, df, best)
        mx = np.where(sel, ((x + 1) / 2 * face - 0.5 + j * face), mx).astype(np.float32)
        my = np.where(sel, ((1 - y) / 2 * face - 0.5), my).astype(np.float32)
    _EQ[key] = (mx, my)
    return _EQ[key]


def cube_to_equirect(faces: list[np.ndarray], width: int) -> np.ndarray:
    """Six faces (CUBE order) to a width x width/2 equirect around the gaze; OpenCL remap when available."""
    face = faces[0].shape[0]
    atlas = np.concatenate(faces, axis=1)
    mx, my = _cube_maps(width, face)
    if cv2.ocl.haveOpenCL():
        cv2.ocl.setUseOpenCL(True)
        return cv2.remap(cv2.UMat(atlas), cv2.UMat(mx), cv2.UMat(my), cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE).get()
    return cv2.remap(atlas, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


# --- capture ---------------------------------------------------------------------------

def capture(shots: list[Shot], idx: list[int], kind: str, out_dir: Path, log_path: Path) -> dict:
    """Capture the mesh views for frames `idx` (duplicate poses once); returns {frame index: frame name}."""
    w, h = (1920, 1080) if kind == "flat" else (FACE, FACE)
    names, views, seen = {}, [], {}
    for k in idx:
        sh = shots[k]
        if sh.w_pano >= 0.999:
            continue
        key = sh.key()
        if key not in seen:
            seen[key] = f"{k:06d}"
            views += views_for(sh, seen[key], kind)
        names[k] = seen[key]
    if views:
        t0 = time.time()
        run_driver("frames", {"w": w, "h": h, "sse": SSE, "quality": 93, "views": views}, out_dir, log_path)
        log(f"{kind}: {len(views)} views for {len(names)} frames in {time.time() - t0:.0f}s")
    return names


def load_mesh(out_dir: Path, name: str, kind: str, width360: int) -> np.ndarray:
    if kind == "flat":
        return cv2.imread(str(out_dir / f"{name}-flat.jpg"), cv2.IMREAD_COLOR)
    faces = [cv2.imread(str(out_dir / f"{name}-{c}.jpg"), cv2.IMREAD_COLOR) for c, _, _ in CUBE]
    return cube_to_equirect(faces, width360)


def mesh_credit(out_dir: Path) -> str:
    """The tileset's own credits as Cesium displayed them during capture, for the caption."""
    try:
        cr = json.loads((out_dir / "capture-log.json").read_text(encoding="utf-8")).get("credits", {})
    except (OSError, ValueError):
        cr = {}
    text = max(cr, key=cr.get) if cr else ""
    text = text.replace("Google", "").strip(" ·,")
    return "© Google · 3D Tiles" + (f" · {text}" if text else "")
