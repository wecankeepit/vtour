"""Chase camera v2: the tourer in sight. The v1 chase (engine/msfs.py chase_rows) trails a fixed 90 m /
-30 deg behind the tourer and turns onto each stop's gaze at a dwell; a third of its flown film hid
the tourer behind buildings and trees. v2, for any route:

- Ground: Re:Earth terrain (ellipsoid; what the flight sim's ground follows). The camera's height is
  above that ground and it aims at the tourer's ground point there, so the tourer is at frame centre
  (v1 aimed at the Rail's SRTM groundM, a surface model 8-28 m above the streets).
- Heading: the direction of travel, smoothed, its turn held to CAMERA_REL_MAX_MPS round the tourer at the trail
  (capped_headings: 11 deg/s at the base 156 m trail, never over 15; the old 20 deg/s cap swung the camera at 54-60
  m/s on a hairpin). The programme below gives a step of the settings only what that rotation leaves of the 30 m/s. At a dwell it keeps trailing: the approach heading into the stop,
  easing (smoothstep) to the departure heading over the dwell. A dwell standing short of its place is a shot of the
  place instead (the last point below).
- Line of sight (engine/chase_los.py: OSM footprints with heights, Overture filling missing heights,
  as prisms on Re:Earth ground). Every SAMPLE_M (1.5 m) of the tourer's travel the camera may take any setting on a grid of
  pitch (-30 to -50), height above the ground (90 to 150 m) and trailing azimuth offset (+-45 deg off
  the direction of travel); a setting is hidden when the sightline to the tourer enters a building
  before it reaches the camera, and forbidden when the camera would be within CAMERA_CLEARANCE_M of a
  building (hidden is judged with the neighbouring settings and a CLEAR_MARGIN_M margin, so the
  path between samples keeps clear too). A dynamic programme picks the path through the grid that moves at most one grid step per
  sample in each of the three (GRID_STEP / SAMPLE_M = 5/3 deg, 5/3 m and 5/3 deg per metre of travel: 5 deg/s,
  5 m/s, 5 deg/s at the walk's 3 m/s; per metre, so the camera meets a building the same way at any speed,
  2026-11-18), but never more than RATE_MAX_PER_S (15 deg/s, 15 m/s, 15 deg/s), nor faster than
  CAMERA_REL_MAX_MPS (30 m/s) for the camera relative to the tourer (along its trail as the pitch and height
  change, round it as the azimuth does: at -30 deg one pitch step moves it 14.6 m), whichever is tighter. The
  flown Canton film, which the owner accepted by eye, peaked at 28 m/s relative to the tourer (67 absolute). Above
  3.1 m/s the samples are thinned to one every min_sample_s() (0.487 s: one pitch step at -30 deg at 30 m/s), and a
  step that moves several settings at once is allowed only when its own displacement keeps to 30 m/s over its
  interval. Costs least:
  hidden samples first, then the azimuth swing, then the height, then the pitch, so it steepens the
  pitch first, raises the height next and swings off the street last, ramping in before a blocked
  stretch and out after it. A stretch no setting clears stays hidden and is reported.
  At a given pitch the sightline is the same ray whatever the height (a higher camera only sits
  further back along it), so the height never clears a sightline; it lifts the camera clear of
  buildings it would otherwise sit in.
- Between samples the settings are linear in s, then a SMOOTH_M (1.5 m) moving average along s (both keep the
  per-metre rates). While the tourer stands (title, dwell, end) the settings hold.
- A stop's place is the dwell's subject (2026-11-19: the Kardamyli ride's drone never looked at its stops' places;
  the owner: MSFS models the whole world, so the drone can show a place with no Street View). With the places given
  (export_chase_v2: camera-msfs.json's dwells[].lookAt), a dwell whose standing point is within PLACE_CENTRE_M (25 m)
  of its place keeps the tourer-centred trail: the place is in frame beside it. A dwell that stands short of its place
  (further than that: the route's approach "short", or a large site's centre) gets a shot of the place (dwell_shots):
  the camera aims at the place's own ground point, at frame centre, from the heading, steepness and height that see
  it (no building between, on chase_los's prisms; the terrain under the sightline, Re:Earth) and cost least: the
  tourer kept in frame (within TOURER_IN of the half-frame) where some framing allows it, then the least turn from
  the trail, the least steepness and height. The shot is laid over the planned path (apply_shots): before the dwell
  the aim point slides from the tourer to the place and the camera's heading, steepness and height ease to the
  shot's (smoothstep), finishing as the tourer stops; it holds through the dwell; after it, back to the planned
  trail. Each transition is the shortest that, laid and measured (shot_time), keeps the camera within
  CAMERA_REL_MAX_MPS of the tourer (or the planned trail's own fastest there) and within RATE_MAX_PER_S.
- Trees are not modelled (no canopy heights): a tourer under a canopy is not caught.
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from shapely.geometry import Point

from .chase_los import CAMERA_CLEARANCE_M, TOURER_EYE_M, Scene
from .chasefilm import crop_hfov
from .msfs import _write_doc, bearing_deg, chase_track_from_msfs, smooth_heading

BASE_HEIGHT_M = 90.0  # at the 10 m/s cap; the pace scales it (camera_heights): lower and closer at walking pace
BASE_PITCH_DEG = -30.0
STEEP_PITCH_DEG = -50.0
MAX_HEIGHT_M = 150.0
MAX_AZ_DEG = 45.0  # +-45: lets a stop clear a tower beside it (Preston Gardens needed -45); the cost order keeps swings minimal
SAMPLE_M = 1.5        # a sample every 1.5 m of the tourer's travel (0.5 s at the walk's 3 m/s, as before)
RATE_PER_M = {"pitch": 5.0 / 3.0, "height": 5.0 / 3.0, "az": 5.0 / 3.0}  # deg/m, m/m, deg/m (5 a second at 3 m/s)
GRID_STEP = {k: v * SAMPLE_M for k, v in RATE_PER_M.items()}  # one grid step per sample = the rate
RATE_MAX_PER_S = {"pitch": 15.0, "height": 15.0, "az": 15.0}  # deg/s, m/s, deg/s: the ceiling over the per-metre rate
CAMERA_REL_MAX_MPS = 30.0  # the camera's speed relative to the tourer: the flown Canton film's (28 m/s relative peak)
COST = {"hidden": 1e6, "az": 300.0, "height": 10.0, "pitch": 1.0, "move": 3.0}  # per sample, per grid step; "move" per step changed (holds a setting through short gaps rather than flutter)
SMOOTH_M = 1.5        # the settings' moving average along s (0.5 s at 3 m/s, as before)
CLEAR_MARGIN_M = 5.0
INSIDE_MARGIN_M = 3.0  # and this much more clearance from buildings than the final check asks  # the camera this much nearer the tourer than the first wall on its sightline
DWELL_SPAN_M = 15.0   # the approach / departure heading: the Rail's heading this far before / after a stop
FILM_CROP = "1360:765:280:157"  # the chase film's crop of the sim view (engine/chasefilm.py): its field of view
FRAME_HFOV_DEG = crop_hfov(FILM_CROP)  # 72.0
FRAME_VFOV_DEG = math.degrees(2 * math.atan(math.tan(math.radians(30.0)) * 765 / 1080))  # 44.5: MSFS's 60 over 1080 rows
PLACE_CENTRE_M = 25.0  # a standing point this near its place keeps the tourer-centred trail; further, a shot of the place
PLACE_UP_M = 5.0      # the sightline's end over the place's ground (half way up its building when it stands in one)
TOURER_IN = 0.85      # the tourer counts as in frame within this of the half-width and half-height
SHOT_HEADING_STEP = 10.0
SHOT_STEEP = (30.0, 35.0, 40.0, 45.0, 50.0)  # the shot's steepness (deg down) and height (m over the place's ground)
SHOT_HEIGHT = (90.0, 100.0, 110.0, 120.0, 130.0, 140.0, 150.0)
SHOT_COST = {"tourerOut": 1000.0, "turn": 1.0, "steep": 2.0, "height": 1.0}  # per case, per deg, per deg, per m
SHOT_REL_MPS = 24.0   # dwell_shots' first estimate of a shot's transitions (apply_shots times them by trying: shot_time)
SHOT_TERRAIN_STEP_M = 30.0  # the shot's sightline checked against Re:Earth this often...
SHOT_TERRAIN_TRIES = 12     # ...for the cheapest shots in turn, until one is clear
TURN_MIN_S = 2.0      # a transition takes at least this long
FORMAT_V2 = "journey-camera-msfs-chase/2"


def _circ_interp(s, xs, deg):
    """The compass heading at s along samples (xs, deg), interpolated on the circle."""
    r = np.radians(deg)
    return math.degrees(math.atan2(np.interp(s, xs, np.sin(r)), np.interp(s, xs, np.cos(r)))) % 360.0


def dwell_runs(track: list[dict]) -> list[tuple[int, int]]:
    """(first, last) row of each dwell: a run of rows with phase 'dwell' at one stop."""
    runs, i, n = [], 0, len(track)
    while i < n:
        if track[i].get("phase") != "dwell":
            i += 1
            continue
        j = i
        while j + 1 < n and track[j + 1].get("phase") == "dwell" and track[j + 1].get("stop") == track[i].get("stop"):
            j += 1
        runs.append((i, j))
        i = j + 1
    return runs


def _smoothstep(f):
    f = min(1.0, max(0.0, f))
    return f * f * (3 - 2 * f)


def frame_xy(cam, view_deg, pitch_deg, pt):
    """Where pt (x east, y north, z up, metres) lands in the chase film's frame from cam looking along view_deg
    (compass) at pitch_deg (negative: down): (x right, y up) as fractions of the half-width and half-height (the
    frame is -1..1 both ways), or None behind the camera. Numpy arrays broadcast."""
    h, p = np.radians(view_deg), np.radians(pitch_deg)
    vx, vy, vz = (np.asarray(pt[0]) - cam[0]), (np.asarray(pt[1]) - cam[1]), (np.asarray(pt[2]) - cam[2])
    fx, fy, fz = np.sin(h) * np.cos(p), np.cos(h) * np.cos(p), np.sin(p)
    rx, ry = np.cos(h), -np.sin(h)
    ux, uy, uz = -np.sin(h) * np.sin(p), -np.cos(h) * np.sin(p), np.cos(p)  # r x f
    zf = vx * fx + vy * fy + vz * fz
    with np.errstate(divide="ignore", invalid="ignore"):
        x = (vx * rx + vy * ry) / zf / math.tan(math.radians(FRAME_HFOV_DEG) / 2)
        y = (vx * ux + vy * uy + vz * uz) / zf / math.tan(math.radians(FRAME_VFOV_DEG) / 2)
    return np.where(zf > 1.0, x, np.nan), np.where(zf > 1.0, y, np.nan)


def in_frame(x, y, m: float = 1.0) -> bool:
    """(x, y) from frame_xy within m of the half-width and half-height (False behind the camera)."""
    return bool(np.isfinite(x) and np.isfinite(y) and abs(float(x)) <= m and abs(float(y)) <= m)


def place_point(scene: Scene, lat: float, lon: float, ground_fn=None) -> dict:
    """A stop's place in the scene's frame: {x, y, ground (ellipsoid), z (the sightline's end), own (its building's
    prism id or None)}: z half way up the building it stands in (or within 8 m of: a node beside its footprint), else
    PLACE_UP_M over its Re:Earth ground (the nearest Rail sample's when Re:Earth does not answer)."""
    x, y = scene.frame.xy(lat, lon)
    pt = Point(x, y)
    if ground_fn is None:
        from . import terrain
        ground_fn = terrain.heights
    h = ground_fn([(lat, lon)])[0]
    if h is None:
        k = int(np.argmin((scene.rail_xy[:, 0] - x) ** 2 + (scene.rail_xy[:, 1] - y) ** 2))
        g = float(scene.ground[k])
    else:
        g = float(h["ellipsoid"])
    if len(scene.prisms):
        near = [(scene.prisms[int(k)].poly.distance(pt), int(k))
                for k in scene.tree.query(pt, predicate="dwithin", distance=8.0)]
        if near:
            pr = scene.prisms[min(near)[1]]
            return {"x": x, "y": y, "ground": g, "z": g + (pr.top - pr.base) / 2, "own": pr.id}
    return {"x": x, "y": y, "ground": g, "z": g + PLACE_UP_M, "own": None}


def _offset(view_deg: float, steep: float, height: float) -> tuple[float, float, float]:
    """The camera relative to its aim point for a view heading, steepness (deg down) and height: (dx, dy, dz)."""
    d = height / math.tan(math.radians(steep))
    b = math.radians(view_deg + 180.0)
    return d * math.sin(b), d * math.cos(b), height


def _terrain_clear(scene: Scene, cam, tgt, ground_fn) -> bool | None:
    """Does the sightline cam -> tgt keep over Re:Earth's ground (every SHOT_TERRAIN_STEP_M, the ends left out), and
    the camera CAMERA_CLEARANCE_M over its own ground? None when the ground is not known."""
    L = math.hypot(tgt[0] - cam[0], tgt[1] - cam[1])
    n = max(2, int(L // SHOT_TERRAIN_STEP_M))
    fs = [k / n for k in range(n)]
    pts = [scene.frame.latlon(cam[0] + (tgt[0] - cam[0]) * f, cam[1] + (tgt[1] - cam[1]) * f) for f in fs]
    hs = ground_fn(pts)
    if any(h is None for h in hs):
        return None
    if hs[0]["ellipsoid"] > cam[2] - CAMERA_CLEARANCE_M:
        return False
    return all(h["ellipsoid"] <= cam[2] + (tgt[2] - cam[2]) * f for h, f in zip(hs[1:], fs[1:]))


def choose_shot(scene: Scene, place: dict, tourer, view0: float, ground_fn) -> dict:
    """The shot of a place: {viewDeg, steepDeg, heightM, tourerIn, sightClear, terrain}, the cheapest (SHOT_COST) of
    the headings, steepnesses and heights whose camera is clear of buildings and sees the place; tourer (x, y, z) is
    the tourer's eye; view0 the trail's view heading as the dwell starts (the turn is counted from it)."""
    tgt = (place["x"], place["y"], place["z"])
    ex = {place["own"]} if place["own"] else None
    cands = []
    for k in range(int(round(360.0 / SHOT_HEADING_STEP))):
        h = k * SHOT_HEADING_STEP
        turn = abs(((h - view0 + 540.0) % 360.0) - 180.0)
        for p in SHOT_STEEP:
            for H in SHOT_HEIGHT:
                dx, dy, dz = _offset(h, p, H)
                cam = (place["x"] + dx, place["y"] + dy, place["ground"] + dz)
                if scene.inside(cam):
                    continue
                clear = not scene.blocked(cam, tgt, exclude=ex)
                x, y = frame_xy(cam, h, -p, tourer)
                t_in = in_frame(x, y, TOURER_IN)
                c = ((0.0 if t_in else SHOT_COST["tourerOut"]) + SHOT_COST["turn"] * turn
                     + SHOT_COST["steep"] * (p - SHOT_STEEP[0]) + SHOT_COST["height"] * (H - SHOT_HEIGHT[0])
                     + (0.0 if clear else 1e6))
                cands.append((c, h, p, H, t_in, clear, cam))
    cands.sort(key=lambda r: r[0])
    pick, terrain = None, None
    for r in cands[:SHOT_TERRAIN_TRIES]:
        t = _terrain_clear(scene, r[6], tgt, ground_fn)
        if t is not False:
            pick, terrain = r, t
            break
    if pick is None:
        pick, terrain = cands[0], False
    c, h, p, H, t_in, clear, _ = pick
    return {"viewDeg": h, "steepDeg": p, "heightM": H, "tourerIn": t_in, "sightClear": clear,
            "terrain": {True: "clear", False: "blocks", None: "unknown"}[terrain]}


def dwell_shots(track: list[dict], pl: dict, scene: Scene, places: dict, ground_fn=None) -> dict:
    """{stop: shot or None}: per dwell with a place (places[stop] = (lat, lon)), None when it stands within
    PLACE_CENTRE_M of it, else choose_shot's shot with the place, the standing point and its transitions' times."""
    if ground_fn is None:
        from . import terrain
        ground_fn = terrain.heights
    poser = pl["poser"]
    shots = {}
    for (i, j) in dwell_runs(track):
        st = track[i].get("stop")
        if st is None or st not in places:
            continue
        place = place_point(scene, *places[st], ground_fn)
        tx, ty = poser.tx[i]
        g = poser.g[i][2]
        reach = math.hypot(place["x"] - tx, place["y"] - ty)
        if reach <= PLACE_CENTRE_M:
            shots[st] = None
            continue
        view0 = (pl["heads"][i] + float(pl["az"][i])) % 360.0
        shot = choose_shot(scene, place, (tx, ty, g + TOURER_EYE_M), view0, ground_fn)
        rel_shot = np.array([place["x"] - tx, place["y"] - ty, place["ground"] - g]) + np.array(
            _offset(shot["viewDeg"], shot["steepDeg"], shot["heightM"]))
        times = {}
        for key, k in (("in", i), ("out", j)):
            v0 = (pl["heads"][k] + float(pl["az"][k])) % 360.0
            p0, h0 = -float(pl["pitch"][k]), float(pl["height"][k])
            rel0 = np.array(_offset(v0, p0, h0))
            dv = abs(((shot["viewDeg"] - v0 + 540.0) % 360.0) - 180.0)
            trail = max(h0 / math.tan(math.radians(p0)), shot["heightM"] / math.tan(math.radians(shot["steepDeg"])))
            path = float(np.linalg.norm(rel_shot - rel0)) + trail * math.radians(dv)
            times[key] = math.ceil(max(TURN_MIN_S, 1.5 * path / SHOT_REL_MPS, 1.5 * dv / RATE_MAX_PER_S["az"],
                                       1.5 * abs(shot["steepDeg"] - p0) / RATE_MAX_PER_S["pitch"],
                                       1.5 * abs(shot["heightM"] - h0) / RATE_MAX_PER_S["height"]) * 100) / 100
        shots[st] = {**shot, "stop": st, "reachM": round(reach, 1), "place": place, "stand": (tx, ty, g),
                     "inS": times["in"], "outS": times["out"]}
    return shots


def shot_weights(track: list[dict], shots: dict) -> dict[int, tuple[float, dict]]:
    """{row: (w, shot)}: each shot's weight on the rows round its dwell: rising (smoothstep) over its inS before the
    dwell's first row, 1 through the dwell, falling over its outS after its last row."""
    tt = [float(r["t"]) for r in track]
    out = {}
    for (i, j) in dwell_runs(track):
        sh = shots.get(track[i].get("stop"))
        if not sh:
            continue
        sh["rows"] = (i, j)
        t0, t1 = tt[i], tt[j]
        k = i
        while k >= 0 and tt[k] >= t0 - sh["inS"] - 1e-9:
            w = 1.0 if k >= i else _smoothstep((tt[k] - (t0 - sh["inS"])) / sh["inS"])
            out[k] = (max(w, out.get(k, (0.0,))[0]), sh)
            k -= 1
        for k in range(i, j + 1):
            out[k] = (1.0, sh)
        k = j + 1
        while k < len(track) and tt[k] <= t1 + sh["outS"] + 1e-9:
            w = 1.0 - _smoothstep((tt[k] - t1) / sh["outS"])
            if w > out.get(k, (0.0,))[0]:
                out[k] = (w, sh)
            k += 1
    return out


def rel_peak(rows: list[dict], track: list[dict], scene: Scene, ks: list[int]) -> float:
    """The fastest the camera moves relative to the tourer over rows ks (0.25 s windows), m/s."""
    if len(ks) < 3:
        return 0.0
    ks = list(range(max(ks[0] - 1, 0), min(ks[-1] + 2, len(rows))))
    t = np.array([float(track[k]["t"]) for k in ks])
    n = max(1, int(round(0.25 / (float(np.median(np.diff(t))) or 1.0))))
    if len(ks) <= n:
        return 0.0
    rel = np.array([(*scene.frame.xy(float(rows[k]["lat"]), float(rows[k]["lon"])), float(rows[k]["altEllipsoidM"]))
                    for k in ks]) - np.array([(*scene.frame.xy(track[k]["lat"], track[k]["lon"]), 0.0) for k in ks])
    return float((np.linalg.norm(rel[n:] - rel[:-n], axis=1) / (t[n:] - t[:-n])).max())


def transition_excess(rows: list[dict], track: list[dict], scene: Scene, ks: list[int]) -> float:
    """The worst of a stretch of rows (ks, consecutive) against the planner's limits, as a ratio (1: at a limit):
    heading, steepness and height per second against RATE_MAX_PER_S, and the camera's speed relative to the tourer
    against CAMERA_REL_MAX_MPS, each over 0.25 s."""
    if len(ks) < 3:
        return 0.0
    ks = list(range(max(ks[0] - 1, 0), min(ks[-1] + 2, len(rows))))
    t = np.array([float(track[k]["t"]) for k in ks])
    dt = float(np.median(np.diff(t))) or 1.0
    n = max(1, int(round(0.25 / dt)))
    if len(ks) <= n:
        return 0.0
    span = t[n:] - t[:-n]
    hd = np.unwrap(np.radians([float(rows[k]["headingDeg"]) for k in ks]))
    pt = np.array([float(rows[k]["pitchDeg"]) for k in ks])
    ht = np.array([float(rows[k]["altAglM"]) for k in ks])
    cam = np.array([(*scene.frame.xy(float(rows[k]["lat"]), float(rows[k]["lon"])), float(rows[k]["altEllipsoidM"]))
                    for k in ks])
    tr = np.array([(*scene.frame.xy(track[k]["lat"], track[k]["lon"]), 0.0) for k in ks])
    rel = cam - tr
    r = [np.degrees(np.abs(hd[n:] - hd[:-n])) / span / RATE_MAX_PER_S["az"],
         np.abs(pt[n:] - pt[:-n]) / span / RATE_MAX_PER_S["pitch"],
         np.abs(ht[n:] - ht[:-n]) / span / RATE_MAX_PER_S["height"],
         np.linalg.norm(rel[n:] - rel[:-n], axis=1) / span / CAMERA_REL_MAX_MPS]
    return float(max(x.max() for x in r))


def shot_turns(sh: dict, pl: dict, ks: list[int]) -> dict[int, float]:
    """{row: degrees}: the turn from the trail's view heading to the shot's at each row of a transition (ks: the
    rows on one side of the dwell, any order), followed row by row from the dwell's edge, so it never jumps a
    whole turn as the trail swings (a hairpin turns the trail's heading 180 degrees through the Kardamyli
    Christeas stop's departure)."""
    i, j = sh["rows"]
    before = bool(ks) and min(ks) < i
    order = sorted(ks, reverse=before)
    out, prev_raw, turn = {}, None, None
    for k in order:
        v0 = (pl["heads"][k] + float(pl["az"][k])) % 360.0
        raw = ((sh["viewDeg"] - v0 + 540.0) % 360.0) - 180.0
        turn = raw if turn is None else turn + (((raw - prev_raw) + 540.0) % 360.0) - 180.0
        prev_raw = raw
        out[k] = turn
    return out


def apply_shots(rows: list[dict], track: list[dict], pl: dict, scene: Scene) -> list[dict]:
    """rows with each dwell's shot laid over them (_lay_shots), each transition timed by trying it (shot_time). No
    transition reaches more than half way to the neighbouring dwell, so two shots never overlap. Each shot records
    `excess` (the laid rows' worst ratio to a limit, transition_excess), `excessPlanned` (the planned trail's own
    there), and `relPeakMps` / `relPeakPlannedMps` (the camera's fastest relative to the tourer, laid and planned)."""
    shots = pl.get("shots") or {}
    if not any(shots.values()):
        return rows
    tt = [float(r["t"]) for r in track]
    runs = dwell_runs(track)
    shot_weights(track, shots)  # (each shot's dwell rows)
    room = {}
    for n_, (i, j) in enumerate(runs):
        before = (tt[i] - tt[runs[n_ - 1][1]]) / 2 if n_ else tt[i] - tt[0]
        after = (tt[runs[n_ + 1][0]] - tt[j]) / 2 if n_ + 1 < len(runs) else tt[-1] - tt[j]
        room[(i, j)] = (before, after)

    def window(sh, key, t=None):
        i, j = sh["rows"]
        t = sh[key] if t is None else t
        if key == "inS":
            return [k for k in range(i + 1) if tt[i] - t - 1e-9 <= tt[k]]
        return [k for k in range(j, len(track)) if tt[k] <= tt[j] + t + 1e-9]

    for st, sh in shots.items():
        if not sh:
            continue
        for key, lim in (("inS", room[sh["rows"]][0]), ("outS", room[sh["rows"]][1])):
            sh[key] = shot_time(rows, track, pl, scene, st, sh, key, lim, window)
    out = _lay_shots(rows, track, pl, scene, shots)
    for sh in shots.values():
        if sh:
            sh["excess"] = round(max(transition_excess(out, track, scene, window(sh, k)) for k in ("inS", "outS")), 3)
            sh["excessPlanned"] = round(max(transition_excess(rows, track, scene, window(sh, k)) for k in ("inS", "outS")), 3)
            sh["relPeakMps"] = round(max(rel_peak(out, track, scene, window(sh, k)) for k in ("inS", "outS")), 1)
            sh["relPeakPlannedMps"] = round(max(rel_peak(rows, track, scene, window(sh, k)) for k in ("inS", "outS")), 1)
    return out


SHOT_TIME_STEP = 1.25  # shot_time tries a transition this much longer each time...
SHOT_TIME_TRIES = 16   # ...this many times at most


def shot_time(rows, track, pl, scene, st, sh, key, lim, window) -> float:
    """A transition's time, found by trying it: from the least its turn, steepness and height allow (RATE_MAX_PER_S,
    smoothstep's 1.5 peak, TURN_MIN_S) upward by SHOT_TIME_STEP to the room it has (lim), the shortest whose laid
    rows keep the camera within CAMERA_REL_MAX_MPS of the tourer, or within the planned trail's own fastest in the
    same rows where that is faster; failing all, the one that comes nearest. A bound worked out in advance did not
    do: on a hairpin the trail turns at the whole 30 m/s, and on a departure the tourer drives away from the place
    while the shot lets go of it, so the further the window reaches the more it takes in (the Kardamyli ride's
    Fermor, Leuktron and Christeas shots ran to the half-way limit, 2026-11-19)."""
    poser = pl["poser"]
    i, j = sh["rows"]
    edge = i if key == "inS" else j
    p0, h0 = -float(pl["pitch"][edge]), float(pl["height"][edge])
    v0 = (pl["heads"][edge] + float(pl["az"][edge])) % 360.0
    turn = abs(((sh["viewDeg"] - v0 + 540.0) % 360.0) - 180.0)
    t = max(TURN_MIN_S, 1.5 * max(turn / RATE_MAX_PER_S["az"], abs(sh["steepDeg"] - p0) / RATE_MAX_PER_S["pitch"],
                                  abs(sh["heightM"] - h0) / RATE_MAX_PER_S["height"]))
    t = min(t, lim)
    best = None
    for _ in range(SHOT_TIME_TRIES):
        trial = {**sh, key: t}
        ks = window(trial, key)
        out = _lay_shots(rows, track, pl, scene, {st: trial})
        laid = rel_peak(out, track, scene, ks)
        allowed = max(CAMERA_REL_MAX_MPS, rel_peak(rows, track, scene, ks)) * 1.01
        if laid <= allowed:
            return round(t, 2)
        if best is None or laid / allowed < best[0]:
            best = (laid / allowed, t)
        if t >= lim - 1e-6:
            break
        t = min(lim, t * SHOT_TIME_STEP)
    sh["stretched"] = "limit"
    return round(best[1], 2)


def _lay_shots(rows: list[dict], track: list[dict], pl: dict, scene: Scene, shots: dict) -> list[dict]:
    """rows with each dwell's shot laid over them (shot_weights): the aim point slides from the tourer to the place's
    ground point by w, and the view heading, steepness and height ease from the planned trail's to the shot's."""
    poser = pl["poser"]
    out = list(rows)
    weights = shot_weights(track, shots)
    turns = {}
    for sh in shots.values():
        if sh:
            i, j = sh["rows"]
            ks = [k for k, (w, s2) in weights.items() if s2 is sh]
            turns.update(shot_turns(sh, pl, [k for k in ks if k <= i]))
            turns.update(shot_turns(sh, pl, [k for k in ks if k >= j]))
    for k, (w, sh) in weights.items():
        if w <= 0:
            continue
        tx, ty = poser.tx[k]
        g, g_msl = poser.g[k][2], poser.g[k][3]
        pc = sh["place"]
        ax, ay = tx + w * (pc["x"] - tx), ty + w * (pc["y"] - ty)
        ag = g + w * (pc["ground"] - g)
        ag_msl = ag - (g - g_msl)
        v0 = (pl["heads"][k] + float(pl["az"][k])) % 360.0
        # The turn follows the trail row by row from the dwell's edge (shot_turns): taken afresh at each row, a shot
        # nearly opposite the trail flipped sides as the trail's heading moved (the Kardamyli Leuktron shot: 529
        # deg/s). In the dwell (w 1) it is the shot's heading whatever the turn.
        view = (v0 + w * turns.get(k, ((sh["viewDeg"] - v0 + 540.0) % 360.0) - 180.0)) % 360.0
        steep = -float(pl["pitch"][k]) + w * (sh["steepDeg"] + float(pl["pitch"][k]))
        H = float(pl["height"][k]) + w * (sh["heightM"] - float(pl["height"][k]))
        dx, dy, _ = _offset(view, steep, H)
        clat, clon = scene.frame.latlon(ax + dx, ay + dy)
        alat, alon = scene.frame.latlon(ax, ay)
        out[k] = {**rows[k], "lat": round(clat, 7), "lon": round(clon, 7), "altMslM": round(ag_msl + H, 2),
                  "altAglM": round(H, 2), "groundMslM": round(ag_msl, 2), "altEllipsoidM": round(ag + H, 2),
                  "headingDeg": round(bearing_deg(clat, clon, alat, alon), 2), "pitchDeg": round(-steep, 2),
                  "targetLat": round(alat, 7), "targetLon": round(alon, 7), "trailM": round(math.hypot(dx, dy), 2),
                  "azOffsetDeg": round(((view - pl["heads"][k] + 540.0) % 360.0) - 180.0, 2)}
    return out


def travel_headings(track: list[dict], rail: dict) -> list[float]:
    """The direction of travel per track row: the Rail's forward heading at s; through a dwell (a run
    of rows with phase 'dwell') the approach heading easing to the departure heading."""
    S = rail["samples"]
    xs = np.array([p["s"] for p in S])
    hd = np.array([p["heading"] for p in S])
    out = [_circ_interp(r["s"], xs, hd) for r in track]
    i = 0
    n = len(track)
    while i < n:
        if track[i].get("phase") != "dwell":
            i += 1
            continue
        j = i
        while j + 1 < n and track[j + 1].get("phase") == "dwell" and track[j + 1].get("stop") == track[i].get("stop"):
            j += 1
        s0 = track[i]["s"]
        a = _circ_interp(s0 - DWELL_SPAN_M, xs, hd)
        b = _circ_interp(s0 + DWELL_SPAN_M, xs, hd)
        d = ((b - a + 540.0) % 360.0) - 180.0
        t0, t1 = track[i]["t"], track[j]["t"]
        for k in range(i, j + 1):
            f = (track[k]["t"] - t0) / (t1 - t0) if t1 > t0 else 1.0
            f = f * f * (3 - 2 * f)
            out[k] = (a + d * f) % 360.0
        i = j + 1
    return out


HEIGHT_AT_PACE = ((3.0, 60.0), (10.0, 90.0))  # the base height at walking pace and at the 10 m/s cap (2026-11-21)
HEIGHT_SPAN_M = 60.0  # the planner may rise this far over the base


def base_height_for(cruise: float | None) -> float:
    """The chase's base height for the flight's pace: 60 m at 3 m/s rising linearly to 90 m at 10 m/s (the trail,
    height / tan 30 deg, from 104 m to 156 m); the pace's own length rule (engine/tourreview.pace_for)."""
    (v0, h0), (v1, h1) = HEIGHT_AT_PACE
    if not cruise:
        return h1
    f = min(1.0, max(0.0, (float(cruise) - v0) / (v1 - v0)))
    return round(h0 + f * (h1 - h0), 1)


from contextlib import contextmanager  # noqa: E402


@contextmanager
def camera_heights(base: float):
    """Plan (and report) with the base height `base` and the grid up to base + HEIGHT_SPAN_M, the place shots' heights
    too; the module's own values come back after."""
    g = globals()
    keep = (g["BASE_HEIGHT_M"], g["MAX_HEIGHT_M"], g["SHOT_HEIGHT"])
    g["BASE_HEIGHT_M"], g["MAX_HEIGHT_M"] = float(base), float(base) + HEIGHT_SPAN_M
    g["SHOT_HEIGHT"] = tuple(float(base) + 10.0 * k for k in range(int(HEIGHT_SPAN_M // 10) + 1))
    try:
        yield
    finally:
        g["BASE_HEIGHT_M"], g["MAX_HEIGHT_M"], g["SHOT_HEIGHT"] = keep


def capped_headings(raw: list[float], fps: float, trail: np.ndarray) -> list[float]:
    """The trail's heading: raw (travel_headings) smoothed as before (msfs.smooth_heading's zero-phase smoothing), then
    each row's turn held to min(RATE_MAX_PER_S["az"], CAMERA_REL_MAX_MPS / trail) (the camera's speed round the tourer,
    trail metres out, keeps to the 30 m/s rule; the old 20 deg/s cap let a hairpin swing it at 54-60 m/s, the
    Kardamyli ride's Leuktron and Christeas bends). The cap is centred: the mean of a forward and a backward pass
    (each keeps the cap, so their mean does), so the turn starts before the bend as much as it ends after it."""
    y = np.unwrap(np.radians(smooth_heading(raw, fps, max_dps=1e9)))
    cap = np.radians(np.minimum(RATE_MAX_PER_S["az"], np.degrees(CAMERA_REL_MAX_MPS / np.maximum(trail, 1.0)))) / fps
    f, b = y.copy(), y.copy()
    for i in range(1, len(y)):
        f[i] = f[i - 1] + np.clip(f[i] - f[i - 1], -cap[i], cap[i])
    for i in range(len(y) - 2, -1, -1):
        b[i] = b[i + 1] + np.clip(b[i] - b[i + 1], -cap[i + 1], cap[i + 1])
    return (np.degrees((f + b) / 2) % 360.0).tolist()


def moving_average(y: np.ndarray, n: int) -> np.ndarray:
    if n <= 1:
        return y
    k = np.ones(n) / n
    pad = np.pad(y, (n // 2, n - 1 - n // 2), mode="edge")
    return np.convolve(pad, k, mode="valid")


class Poser:
    """Camera and tourer points for a track row under (pitch, height, azimuth offset)."""

    def __init__(self, scene: Scene, track: list[dict], heads: list[float]):
        self.scene, self.track, self.heads = scene, track, heads
        # Arrays, not a tuple a frame (a 360k-frame route's lists were ~115 MB; 2026-11-23).
        lat = np.array([r["lat"] for r in track], float) if not hasattr(track, "column") else track.column("lat")
        lon = np.array([r["lon"] for r in track], float) if not hasattr(track, "column") else track.column("lon")
        s = np.array([r["s"] for r in track], float) if not hasattr(track, "column") else track.column("s")
        f = scene.frame
        self.tx = np.column_stack([np.radians(lon - f.lon0) * 6371008.8 * f.k, np.radians(lat - f.lat0) * 6371008.8])
        self.g = np.column_stack([np.interp(s, scene.rail_s, scene.rail_xy[:, 0]), np.interp(s, scene.rail_s, scene.rail_xy[:, 1]),
                                  np.interp(s, scene.rail_s, scene.ground), np.interp(s, scene.rail_s, scene.ground_msl)])
        # (x, y, ground ell, ground msl): scene.at(s) for every frame at once

    def points(self, i: int, pitch: float, height: float, az: float):
        x, y = float(self.tx[i, 0]), float(self.tx[i, 1])
        g_ell = float(self.g[i, 2])
        d = height / math.tan(math.radians(-pitch))
        b = math.radians(self.heads[i] + 180.0 + az)
        cam = (x + d * math.sin(b), y + d * math.cos(b), g_ell + height)
        return cam, (x, y, g_ell + TOURER_EYE_M), d

    def clear(self, i, pitch, height, az) -> bool:
        cam, tgt, _ = self.points(i, pitch, height, az)
        return not self.scene.inside(cam) and not self.scene.blocked(cam, tgt)


def grid():
    """The settings grid: steepness (deg, positive), height (m), azimuth offset (deg)."""
    def lad(lo, hi, st):
        return np.round(np.arange(lo, hi + st / 2, st), 6)
    return (lad(-BASE_PITCH_DEG, -STEEP_PITCH_DEG, GRID_STEP["pitch"]),
            lad(BASE_HEIGHT_M, MAX_HEIGHT_M, GRID_STEP["height"]),
            lad(-MAX_AZ_DEG, MAX_AZ_DEG, GRID_STEP["az"]))


def deviation(P, H, A) -> np.ndarray:
    """Each setting's cost of leaving the base setting (steepness x height x azimuth)."""
    return ((COST["pitch"] * np.round((P - P[0]) / GRID_STEP["pitch"]))[:, None, None]
            + (COST["height"] * np.round((H - H[0]) / GRID_STEP["height"]))[None, :, None]
            + (COST["az"] * np.round(np.abs(A) / GRID_STEP["az"]))[None, None, :])


def sample_costs(poser: Poser, i: int, P, H, A, fast: bool = True) -> np.ndarray:
    """Cost of each grid setting at row i (steepness x height x azimuth): hidden, forbidden (inf: the
    camera in a building) or its deviation from the base setting. With no building within the camera's
    reach of the tourer (its longest trail, plus every margin), nothing can hide it or hold the camera off:
    the deviation alone, no ray cast (a country road, 2026-11-18)."""
    x, y = poser.tx[i]
    g = poser.g[i][2]
    tgt = (x, y, g + TOURER_EYE_M)
    T = np.tan(np.radians(P))                       # per steepness
    D = H[None, :] / T[:, None]                     # horizontal trail (pitch x height)
    rmax = float(D.max()) + 1.0
    reach = rmax + CLEAR_MARGIN_M + INSIDE_MARGIN_M + CAMERA_CLEARANCE_M + 1.0
    if fast and (not len(poser.scene.prisms)
                 or not len(poser.scene.tree.query(Point(x, y), predicate="dwithin", distance=reach))):
        return deviation(P, H, A)
    first = np.array([[poser.scene.first_hit(tgt, poser.heads[i] + 180.0 + a, -p, rmax) for a in A] for p in P])
    # Hidden: the camera beyond the first wall the line meets. Conservatively, with the neighbouring
    # pitch and azimuth settings' walls and a margin, so the path between samples (interpolated and
    # smoothed, while the heading turns) does not graze a wall the samples just cleared.
    pad = np.pad(first, 1, mode="edge")
    near = np.min([pad[1 + d0:1 + d0 + first.shape[0], 1 + d1:1 + d1 + first.shape[1]]
                   for d0 in (-1, 0, 1) for d1 in (-1, 0, 1)], axis=0)
    hidden = D[:, :, None] > near[:, None, :] - CLEAR_MARGIN_M
    b = np.radians(poser.heads[i] + 180.0 + A)
    cx = x + D[:, :, None] * np.sin(b)[None, None, :]
    cy = y + D[:, :, None] * np.cos(b)[None, None, :]
    cz = np.broadcast_to((g + H)[None, :, None], cx.shape)
    inside = poser.scene.inside_many(np.stack([cx.ravel(), cy.ravel(), cz.ravel()], 1), INSIDE_MARGIN_M).reshape(cx.shape)
    c = deviation(P, H, A) + COST["hidden"] * hidden
    c[inside] = np.inf
    return c


NEIGHBOURS = [(d0, d1, d2) for d0 in (-1, 0, 1) for d1 in (-1, 0, 1) for d2 in (-1, 0, 1)]


def _min_neighbours(v: np.ndarray, forbid: np.ndarray | None = None):
    """For each cell, the least of its 27 neighbours (one grid step or none in each axis) plus the
    move cost, and which neighbour (an index into NEIGHBOURS: the step from it to the cell). forbid
    (27, cells): steps not allowed into each cell (the camera's speed relative to the tourer)."""
    pad = np.pad(v, 1, constant_values=np.inf)
    best = np.full(v.shape, np.inf)
    arg = np.zeros(v.shape, np.int8)
    n0, n1, n2 = v.shape
    for k, (d0, d1, d2) in enumerate(NEIGHBOURS):
        # The neighbour the cell is reached from sits at cell - step.
        cand = pad[1 - d0:1 - d0 + n0, 1 - d1:1 - d1 + n1, 1 - d2:1 - d2 + n2] + COST["move"] * (abs(d0) + abs(d1) + abs(d2))
        if forbid is not None:
            cand = np.where(forbid[k], np.inf, cand)
        better = cand < best
        best[better] = cand[better]
        arg[better] = k
    return best, arg


def rel_offset(P, H, A):
    """The camera's position relative to the tourer's ground point for steepness P (deg, positive), height H and
    azimuth offset A (deg), in the frame of the trailing direction: (across, back, up), metres."""
    d = H / np.tan(np.radians(P))
    a = np.radians(A)
    return d * np.sin(a), d * np.cos(a), H


def step_displacement(P, H, A) -> np.ndarray:
    """(27, nP, nH, nA): how far the camera moves relative to the tourer on the grid step NEIGHBOURS[k] into each
    cell (from cell - step), metres; inf where that neighbour is off the grid."""
    pp, hh, aa = np.meshgrid(P, H, A, indexing="ij")
    x1, y1, z1 = rel_offset(pp, hh, aa)
    out = np.full((len(NEIGHBOURS),) + pp.shape, np.inf)
    for k, (d0, d1, d2) in enumerate(NEIGHBOURS):
        p0 = pp - d0 * GRID_STEP["pitch"]
        h0 = hh - d1 * GRID_STEP["height"]
        a0 = aa - d2 * GRID_STEP["az"]
        ok = (p0 >= P[0] - 1e-6) & (p0 <= P[-1] + 1e-6) & (h0 >= H[0] - 1e-6) & (h0 <= H[-1] + 1e-6) \
            & (a0 >= A[0] - 1e-6) & (a0 <= A[-1] + 1e-6)
        x0, y0, z0 = rel_offset(p0, h0, a0)
        out[k] = np.where(ok, np.sqrt((x1 - x0) ** 2 + (y1 - y0) ** 2 + (z1 - z0) ** 2), np.inf)
    return out


def min_sample_s() -> float:
    """The least time between samples: one grid step in any single setting, at the base height, keeps to
    RATE_MAX_PER_S and moves the camera no faster than CAMERA_REL_MAX_MPS (the worst is a pitch step at -30 deg,
    14.6 m: 0.487 s at 30 m/s). Higher up a pitch step moves it further (24.4 m at 150 m); plan() forbids such a step over
    an interval too short for it, so the camera ramps its pitch in before it rises, or rises only where it can."""
    P, _, A = grid()
    disp = step_displacement(P, np.array([BASE_HEIGHT_M]), A)  # (a height step there is 5 m: 0.08 s)
    single = [k for k, st in enumerate(NEIGHBOURS) if sum(abs(x) for x in st) == 1]
    worst = max(float(np.max(np.where(np.isfinite(disp[k]), disp[k], 0.0))) for k in single)
    return max(max(GRID_STEP[k] / RATE_MAX_PER_S[k] for k in GRID_STEP), worst / CAMERA_REL_MAX_MPS)


def _arrive(ts, tt, x):
    """The time the tourer reaches s = x (its first row there)."""
    return float(tt[min(int(np.searchsorted(ts, x - 1e-9, side="left")), len(ts) - 1)])


def _leave(ts, tt, x):
    """The time it leaves s = x (its last row there: after a stop's dwell, the departure)."""
    return float(tt[max(int(np.searchsorted(ts, x + 1e-9, side="right")) - 1, 0)])


def sample_frames(track: list[dict], sample_m: float = SAMPLE_M, min_dt: float | None = None) -> tuple[list[int], list[float]]:
    """(rows, s): where the planner decides. Each sample is sample_m of the tourer's s after the one before (from
    the first row's s, so below the ceiling they sit at exact multiples and 3 m/s at 30 fps and 20 m/s at 60 fps
    plan alike), or, when the tourer covers that in less than min_dt, where it is min_dt later (the per-second
    ceilings: min_dt is min_sample_s(), so above sample_m / min_dt, 3.1 m/s, the samples are min_dt apart). Each
    is judged at the row
    nearest it and placed at its exact s; the last row's s ends the list. Rows where the tourer stands add none."""
    min_dt = min_sample_s() if min_dt is None else min_dt
    ts = np.array([float(r["s"]) for r in track])
    tt = np.array([float(r.get("t", k)) for k, r in enumerate(track)]) if min_dt > 0 else None
    s_end = float(ts[-1])

    def arrive(x):
        return _arrive(ts, tt, x)

    def leave(x):
        return _leave(ts, tt, x)

    def row_at(x):
        i = min(int(np.searchsorted(ts, x - 1e-9, side="left")), len(ts) - 1)
        if i > 0 and abs(ts[i - 1] - x) < abs(ts[i] - x):
            i = int(np.searchsorted(ts, ts[i - 1] - 1e-9, side="left"))  # the first row at that s
        return i

    rows, at = [0], [float(ts[0])]
    while True:
        x = at[-1] + sample_m
        if x > s_end + 1e-9:
            break
        if tt is not None:
            # timed from leaving the sample before (a stop's dwell does not count) to reaching this one, on the
            # rows themselves; too soon, and the sample moves to the first row at least min_dt on
            t_prev = leave(at[-1])
            if arrive(x) - t_prev < min_dt - 1e-9:
                k = int(np.searchsorted(tt, t_prev + min_dt - 1e-9, side="left"))
                if k >= len(ts):
                    break
                x = float(ts[k])
                if x <= at[-1] + 1e-9:
                    break
        rows.append(row_at(x))
        at.append(x)
    if s_end - at[-1] > 1e-6:
        if tt is not None and len(at) > 1 and arrive(s_end) - leave(at[-1]) < min_dt - 1e-9:
            rows.pop()  # the end comes too soon after the last sample: it takes that sample's place
            at.pop()
        rows.append(len(ts) - 1)
        at.append(s_end)
    return rows, at


def along_s(track_s: np.ndarray, sample_s: np.ndarray, values: np.ndarray, smooth_m: float = SMOOTH_M) -> np.ndarray:
    """The sampled settings at each row: linear in s between samples, then averaged over smooth_m of s (a box
    along the route, so the per-metre rate holds at any speed and a standing tourer's camera holds still)."""
    if len(sample_s) == 1:
        return np.full(len(track_s), float(values[0]))
    h = smooth_m / 2
    lo, hi = float(sample_s[0]) - h, float(sample_s[-1]) + h
    g = np.arange(lo, hi + 0.05, 0.05)
    F = np.concatenate([[0.0], np.cumsum(np.interp(g, sample_s, values)[:-1] * np.diff(g))])
    a = np.clip(track_s - h, lo, g[-1])
    b = np.clip(track_s + h, lo, g[-1])
    return (np.interp(b, g, F) - np.interp(a, g, F)) / np.maximum(b - a, 1e-9)


def plan(track: list[dict], rail: dict, scene: Scene, fps: float, sample_m: float = SAMPLE_M, log=print,
         places: dict | None = None, ground_fn=None) -> dict:
    """The v2 settings per track row: pitch, height and azimuth offset (deg; + swings the camera
    clockwise round the tourer), and the per-sample choices. A sample every sample_m of the tourer's s.
    places: {stop: (lat, lon)}, each dwell's place: a dwell standing short of it gets a shot of it (dwell_shots,
    laid over the rows by rows_from_plan)."""
    raw = travel_headings(track, rail)
    trail = np.full(len(track), BASE_HEIGHT_M / math.tan(math.radians(-BASE_PITCH_DEG)))
    pl = _plan_pass(track, scene, capped_headings(raw, fps, trail), sample_m, log)
    # Where the plan rose or flattened on a bend (a longer trail than the base), the cap is the planned trail's: the
    # heading is capped again from it and the plan made once more.
    trail = pl["height"] / np.tan(np.radians(-pl["pitch"]))
    rate = np.abs(np.diff(np.unwrap(np.radians(pl["heads"])), prepend=np.radians(pl["heads"][0]))) * fps
    if (rate * trail > CAMERA_REL_MAX_MPS * 1.02).any():
        log("[chase-v2] the plan's trail is longer on a bend: heading capped again from it, planned again")
        pl = _plan_pass(track, scene, capped_headings(raw, fps, np.maximum(trail, BASE_HEIGHT_M / math.tan(
            math.radians(-BASE_PITCH_DEG)))), sample_m, log)
        pl["passes"] = 2
    else:
        pl["passes"] = 1
    pl["places"] = places or {}
    pl["shots"] = dwell_shots(track, pl, scene, places, ground_fn) if places else {}
    return pl


BACK_RAM_MB = 64.0  # the planner's back pointers held in memory up to this, on disk past it


def back_store(n: int, shape: tuple[int, int, int]):
    """(array (n, *shape) int8, its TemporaryDirectory or None): in memory up to BACK_RAM_MB, else a memory-mapped
    file in a temporary folder (cleaned up by the caller)."""
    if n * int(np.prod(shape)) <= BACK_RAM_MB * 2 ** 20:
        return np.zeros((n, *shape), np.int8), None
    import tempfile
    td = tempfile.TemporaryDirectory(prefix="chase-v2-back-")
    arr = np.lib.format.open_memmap(str(Path(td.name) / "back.npy"), mode="w+", dtype=np.int8, shape=(n, *shape))
    return arr, td


def _plan_pass(track: list[dict], scene: Scene, heads: list[float], sample_m: float, log) -> dict:
    """The dynamic programme over the settings grid for the trail along heads (plan's doc)."""
    poser = Poser(scene, track, heads)
    n = len(track)
    idx, nominal = sample_frames(track, sample_m)
    P, H, A = grid()
    disp = step_displacement(P, H, A)
    moving = disp > 1e-9  # (holding a setting is always allowed: the trail's own rotation cannot be stepped out of)
    trail_cell = (H[None, :] / np.tan(np.radians(P))[:, None])[:, :, None]  # (nP, nH, 1): each setting's trail
    hrad = np.unwrap(np.radians(heads))
    ts_all = np.array([float(r["s"]) for r in track])
    tt_all = np.array([float(r.get("t", k)) for k, r in enumerate(track)])
    base = (0, 0, int(np.argmin(np.abs(A))))
    # Forward: the least cost of reaching each setting at each sample, from the base setting. The back pointers (int8,
    # one grid a sample: 8 KB) go to a disk-backed array once they would pass BACK_RAM_MB (a 56 km route: 37,500
    # samples, 300 MB; 2026-11-23), so the planner's memory does not grow with the route's length.
    from . import memguard
    acc = None
    back, back_file = back_store(len(idx), (len(P), len(H), len(A)))
    blocked_base = 0
    for c, i in enumerate(idx):
        if c % 500 == 0:
            memguard.check(f"chase-v2 plan, sample {c} of {len(idx)}")
        cost = sample_costs(poser, i, P, H, A)
        blocked_base += int(not cost[base] < COST["hidden"])
        if acc is None:
            # The first sample may take any setting: the camera has not moved yet, so starting steep or swung costs
            # only its deviation, where starting at the base setting behind a building hid the tourer until the
            # ramp was done (6.4 s of the Kardamyli ride's title hold, 2026-11-18).
            acc = np.where(np.isfinite(cost), cost, np.inf)
            if not np.isfinite(acc).any():
                acc[base] = COST["hidden"] * 10
            continue
        # The time this step takes (from leaving the sample before to reaching this one): a step whose camera
        # displacement would be faster than CAMERA_REL_MAX_MPS over it is not allowed. The trail's heading turns over
        # the same interval and carries the camera round the tourer by trail x turn: the step has only what is left
        # (on a bend the rotation took the whole 30 m/s and the settings' own steps came on top: 46 m/s on the
        # Kardamyli ride, 2026-11-19).
        dt = _arrive(ts_all, tt_all, nominal[c]) - _leave(ts_all, tt_all, nominal[c - 1])
        rot = trail_cell * abs(float(hrad[i] - hrad[idx[c - 1]]))
        best, arg = _min_neighbours(acc, moving & (disp > CAMERA_REL_MAX_MPS * max(dt, 1e-6) - rot[None] + 1e-6))
        acc = best + cost
        if not np.isfinite(acc).any():  # every setting forbidden here: pass through at a large cost
            acc = best + COST["hidden"] * 10
        back[c] = arg
        if c % 200 == 0:
            log(f"[chase-v2] sample {c}/{len(idx)}")
    # Finish at the base setting when it costs no more hidden samples than the best ending.
    end = base if acc[base] < np.min(acc) + COST["hidden"] / 2 else tuple(int(v) for v in np.unravel_index(np.argmin(acc), acc.shape))
    path = [end]
    for c in range(len(idx) - 1, 0, -1):
        d = NEIGHBOURS[int(back[c][path[-1]])]
        path.append(tuple(int(path[-1][k] - d[k]) for k in range(3)))
    path.reverse()
    del back
    if back_file is not None:
        back_file.cleanup()
    sp = np.array([P[p[0]] for p in path])
    sh = np.array([H[p[1]] for p in path])
    sa = np.array([A[p[2]] for p in path])
    ts = np.array([float(r["s"]) for r in track])
    ss = np.array(nominal)
    pitch = -along_s(ts, ss, sp)
    height = along_s(ts, ss, sh)
    az = along_s(ts, ss, sa)
    return {"heads": heads, "poser": poser, "pitch": pitch, "height": height, "az": az, "samples": idx,
            "chosen": {i: (float(sa[k]), float(sh[k]), float(sp[k])) for k, i in enumerate(idx)},
            "blockedAtBase": blocked_base}


def framing_report(rows: list[dict], track: list[dict], scene: Scene, pl: dict, ground_fn=None) -> list[dict]:
    """Per dwell with a place: where the place (its ground point) and the tourer sit in the path's frame (the rows' own
    camera, heading and pitch) at the dwell's start, middle and end, as fractions of the frame's width and height
    from its top left (0.5, 0.5 the centre), in frame or not; and the dwell's shot, if it has one."""
    out = []
    shots = pl.get("shots") or {}
    for (i, j) in dwell_runs(track):
        st = track[i].get("stop")
        if st not in (pl.get("places") or {}):
            continue
        sh = shots.get(st)
        place = sh["place"] if sh else place_point(scene, *pl["places"][st], ground_fn)
        pts = []
        for k in (i, (i + j) // 2, j):
            r = rows[k]
            cx, cy = scene.frame.xy(float(r["lat"]), float(r["lon"]))
            cam = (cx, cy, float(r["altEllipsoidM"]))
            tx, ty = scene.frame.xy(track[k]["lat"], track[k]["lon"])
            row = {"t": r["t"]}
            for name, pt in (("place", (place["x"], place["y"], place["ground"])),
                             ("tourer", (tx, ty, pl["poser"].g[k][2] + TOURER_EYE_M))):
                x, y = (float(v) for v in frame_xy(cam, float(r["headingDeg"]), float(r["pitchDeg"]), pt))
                row[name] = {"fx": round((x + 1) / 2, 3) if np.isfinite(x) else None,
                             "fy": round((1 - y) / 2, 3) if np.isfinite(y) else None, "inFrame": in_frame(x, y)}
            pts.append(row)
        tx, ty = pl["poser"].tx[i]
        out.append({"stop": st, "reachM": round(math.hypot(place["x"] - tx, place["y"] - ty), 1),
                    "subject": "place" if sh else "tourer",
                    **({"shot": {k2: sh.get(k2) for k2 in ("viewDeg", "steepDeg", "heightM", "tourerIn", "sightClear",
                                                            "terrain", "inS", "outS", "stretched", "excess",
                                                            "excessPlanned", "relPeakMps", "relPeakPlannedMps")}} if sh else {}),
                    "frame": pts})
    return out


def rows_from_plan(track: list[dict], pl: dict, scene: Scene) -> list[dict]:
    """The camera rows of a plan, each dwell's shot of its place laid over them (apply_shots), and the drone's
    excursions to sites off the road (lay_excursions)."""
    return lay_excursions(apply_shots(_plan_rows(track, pl, scene), track, pl, scene), track, pl, scene)


# --- the drone's excursion to a site off the road (the owner, 2026-11-30; engine/timeline.py) ---------------------------
# The clock stands the tourer at the stop's road point for out + hold + back seconds and writes where the drone aims
# (track lat/lon, rows with `exc` out / hold / back). The planner above never sees those rows (it plans by the tourer's s, and
# a standing tourer adds no samples), so they are laid over its rows here: the camera trails the aim point along the
# flight's heading at the plan's own pitch and height, rising EXCURSION_RISE_M mid-flight for context and as much more as
# clears the buildings under it; over the last EXC_BLEND_S of the way out it eases into the stop's shot of the site
# (choose_shot: a view clear of buildings and terrain, aimed at the site's ground point at frame centre) and eases out of it
# over the first EXC_BLEND_S back. The hold is that shot.
EXC_BLEND_S = 8.0
EXC_LIFT_STEP_M = 10.0
EXC_LIFT_MAX_M = 150.0
EXC_LIFT_RATE = 12.0     # m/s: the lift over buildings changes no faster (the planner's own ceiling is 15)
EXC_LIFT_SPAN_S = 6.0    # a lift is held this long either side of the sample that needs it
EXC_GROUND_STEP_M = 60.0


def excursion_windows(track: list[dict]) -> list[tuple[int, int]]:
    """(first, last) track row of each dwell that holds an excursion (rows with `exc`)."""
    return [(i, j) for (i, j) in dwell_runs(track) if track[i].get("exc")]


def _ang_diff(a: float, b: float) -> float:
    return ((b - a + 540.0) % 360.0) - 180.0


def lay_excursions(rows: list[dict], track: list[dict], pl: dict, scene: Scene, ground_fn=None) -> list[dict]:
    """rows with each excursion laid over its dwell's rows (see above); rows untouched where there is none."""
    wins = excursion_windows(track)
    if not wins:
        return rows
    if ground_fn is None:
        from . import terrain
        ground_fn = terrain.heights
    from .timeline import EXCURSION_RISE_M
    poser = pl["poser"]
    out = list(rows)
    f = scene.frame
    for (i, j) in wins:
        n = j - i + 1
        ks = np.arange(i, j + 1)
        t = np.array([float(track[k]["t"]) for k in ks])
        fps = 1.0 / max(float(np.median(np.diff(t))) if n > 1 else 1 / 30, 1e-6)
        exc = [track[k]["exc"] for k in ks]
        lat = np.array([float(track[k]["lat"]) for k in ks])
        lon = np.array([float(track[k]["lon"]) for k in ks])
        ax = np.radians(lon - f.lon0) * 6371008.8 * f.k
        ay = np.radians(lat - f.lat0) * 6371008.8
        stop = track[i].get("stop")
        site = (ax[[e == "hold" for e in exc].index(True)], ay[[e == "hold" for e in exc].index(True)])
        road = (ax[0], ay[0])
        d_line = math.hypot(site[0] - road[0], site[1] - road[1])
        along = np.hypot(ax - road[0], ay - road[1])
        frac = np.clip(along / max(d_line, 1e-6), 0.0, 1.0)
        # the ground under the aim point: Re:Earth along the line, else the road point's
        m = max(2, int(d_line // EXC_GROUND_STEP_M) + 1)
        fs = np.linspace(0.0, 1.0, m)
        pts = [f.latlon(road[0] + (site[0] - road[0]) * q, road[1] + (site[1] - road[1]) * q) for q in fs]
        hs = ground_fn(pts)
        if any(h is None for h in hs):
            g_ell = np.full(n, float(poser.g[i][2]))
            g_msl = np.full(n, float(poser.g[i][3]))
        else:
            g_ell = np.interp(frac, fs, [float(h["ellipsoid"]) for h in hs])
            g_msl = np.interp(frac, fs, [float(h["elevation"]) for h in hs])
        # the view the plan holds as the dwell starts, and the shot at the site
        p0, h0 = -float(pl["pitch"][i]), float(pl["height"][i])
        h_out = float(track[i + [e == "hold" for e in exc].index(True)]["heading"])
        place = place_point(scene, float(lat[exc.index("hold")]), float(lon[exc.index("hold")]), ground_fn)
        # (the tourer is not the subject here: it stands at the road point, out of the site's frame; the site stands in for
        # it, so the shot is the one nearest the flight's own heading, steepness and height that sees the site)
        shot = choose_shot(scene, place, (place["x"], place["y"], place["z"]), h_out, ground_fn)
        view_off = _ang_diff(h_out, shot["viewDeg"])   # the shot's view against the flight's heading at the site
        trail0 = np.full(n, h0 / math.tan(math.radians(p0)))
        # the flight's heading (engine/timeline.excursion_heading: its turns peak at EXCURSION_TURN_DPS, which at the longest
        # trail keeps the camera within CAMERA_REL_MAX_MPS round its aim point), from the planned camera's own view as the
        # dwell starts to its view as the dwell ends, so the excursion joins the planned rows at both ends
        from .timeline import excursion_heading
        tt = t - t[0]
        out_s, hold_s = float(t[exc.index("hold")] - t[0]), float(sum(1 for e in exc if e == "hold") / fps)
        back_s = float(t[-1] - t[0]) + 1.0 / fps - out_s - hold_s
        v_start = (float(pl["heads"][i]) + float(pl["az"][i])) % 360.0
        v_end = (float(pl["heads"][j]) + float(pl["az"][j])) % 360.0
        heads = np.array([excursion_heading(float(x), out_s, hold_s, back_s, h_out, v_start, v_end) for x in tt])
        rise = np.array([EXCURSION_RISE_M * math.sin(math.pi * q) if e != "hold" else 0.0 for q, e in zip(frac, exc)])
        # lift over buildings: the smallest lift whose camera (trailing the aim along the heading) clears them
        step = max(1, int(round(fps * 0.5)))
        sel = np.arange(0, n, step)
        if sel[-1] != n - 1:
            sel = np.append(sel, n - 1)
        need = np.zeros(len(sel))
        if len(scene.prisms):
            todo = np.ones(len(sel), bool)
            b = np.radians(heads[sel] + 180.0)
            d0 = trail0[sel]
            for lift in np.arange(0.0, EXC_LIFT_MAX_M + 1e-9, EXC_LIFT_STEP_M):
                cams = np.column_stack([ax[sel] + d0 * np.sin(b), ay[sel] + d0 * np.cos(b), g_ell[sel] + h0 + rise[sel] + lift])
                bad = scene.inside_many(cams, margin=2.0)
                need[todo & ~bad] = lift
                todo &= bad
                if not todo.any():
                    break
            need[todo] = EXC_LIFT_MAX_M
        lift = np.interp(np.arange(n), sel, need)
        w_ = int(EXC_LIFT_SPAN_S * fps)
        lift = np.array([lift[max(0, q - w_):q + w_ + 1].max() for q in range(n)])   # held either side of a need
        lift = np.convolve(np.pad(lift, (w_, w_), mode="edge"), np.ones(2 * w_ + 1) / (2 * w_ + 1), mode="valid")
        cap = EXC_LIFT_RATE / fps
        for q in range(1, n):                      # rate-limited both ways (the mean of the two passes keeps the cap)
            lift[q] = lift[q - 1] + max(-cap, min(cap, lift[q] - lift[q - 1]))
        hold_rows = [q for q, e in enumerate(exc) if e == "hold"]
        t_out_end, t_back = t[hold_rows[0]], t[hold_rows[-1]]
        for q, k in enumerate(ks):
            if exc[q] == "hold":
                w = 1.0
            elif exc[q] == "out":
                u = (t_out_end - t[q]) / EXC_BLEND_S
                w = 0.0 if u >= 1.0 else _smoothstep(1.0 - u)
            else:
                u = (t[q] - t_back) / EXC_BLEND_S
                w = 0.0 if u >= 1.0 else _smoothstep(1.0 - u)
            view = (heads[q] + w * view_off) % 360.0   # (a fixed offset, so the blend adds no turn of its own to the flight's)
            steep = p0 + w * (shot["steepDeg"] - p0)
            H = (h0 + rise[q] + lift[q]) * (1 - w) + shot["heightM"] * w
            dx, dy, _ = _offset(view, steep, H)
            clat, clon = f.latlon(ax[q] + dx, ay[q] + dy)
            row = rows[k]
            out[k] = {**row, "lat": round(clat, 7), "lon": round(clon, 7), "altMslM": round(g_msl[q] + H, 2),
                      "altAglM": round(H, 2), "groundMslM": round(g_msl[q], 2), "altEllipsoidM": round(g_ell[q] + H, 2),
                      "headingDeg": round(bearing_deg(clat, clon, float(lat[q]), float(lon[q])), 2),
                      "pitchDeg": round(-steep, 2), "targetLat": round(float(lat[q]), 7), "targetLon": round(float(lon[q]), 7),
                      "trailM": round(math.hypot(dx, dy), 2), "azOffsetDeg": round(_ang_diff(float(heads[q]), view), 2)}
    return out


def _plan_rows(track: list[dict], pl: dict, scene: Scene) -> list[dict]:
    poser = pl["poser"]
    rows = []
    for i, r in enumerate(track):
        p, h, a = float(pl["pitch"][i]), float(pl["height"][i]), float(pl["az"][i])
        cam, _, d = poser.points(i, p, h, a)
        clat, clon = scene.frame.latlon(cam[0], cam[1])
        g_ell, g_msl = poser.g[i][2], poser.g[i][3]
        rows.append({"t": round(r["t"], 3), "s": round(r["s"], 2), "lat": round(clat, 7), "lon": round(clon, 7),
                     "altMslM": round(g_msl + h, 2), "altAglM": round(h, 2), "groundMslM": round(g_msl, 2),
                     "altEllipsoidM": round(g_ell + h, 2), "headingDeg": round(bearing_deg(clat, clon, r["lat"], r["lon"]), 2),
                     "pitchDeg": round(p, 2), "rollDeg": 0.0, "speedMps": round(r.get("v", 0.0), 3),
                     "phase": r.get("phase", "cruise"), "stop": r.get("stop"),
                     "targetLat": round(r["lat"], 7), "targetLon": round(r["lon"], 7), "trailM": round(d, 2),
                     "azOffsetDeg": round(a, 2)})
    return rows


def v1_rows(out: Path, step: int = 3) -> list[dict]:
    """Every step-th row of the v1 chase path (its CSV, read a line at a time; else its JSON): what sight needs."""
    import csv
    f = out / "camera-msfs-chase.csv"
    if not f.exists():
        return json.loads((out / "camera-msfs-chase.json").read_text(encoding="utf-8"))["samples"][::step]
    keep = ("t", "s", "lat", "lon", "altEllipsoidM")
    with f.open(encoding="utf-8", newline="") as fh:
        return [{k: r[k] for k in keep} for i, r in enumerate(csv.DictReader(fh)) if i % step == 0]


def sight(rows: list[dict], track: list[dict], scene: Scene, step: int = 3,
          stepped: bool = False) -> list[tuple[float, float, bool, bool]]:
    """(t, s, hidden, camera in a building) every `step` rows of a chase path (v1 or v2), the camera at
    its own lat/lon/altEllipsoidM, the tourer a metre over Re:Earth ground at its s. stepped: rows already holds
    every step-th row only (v1_rows)."""
    out = []
    for j, i in enumerate(range(0, len(track) if stepped else len(rows), step)):
        if stepped and j >= len(rows):
            break
        r = rows[j] if stepped else rows[i]
        cx, cy = scene.frame.xy(float(r["lat"]), float(r["lon"]))
        cam = (cx, cy, float(r["altEllipsoidM"]))
        tx, ty = scene.frame.xy(track[i]["lat"], track[i]["lon"])
        g = scene.at(float(r["s"]))[2]
        out.append((float(r["t"]), float(r["s"]), bool(scene.blocked(cam, (tx, ty, g + TOURER_EYE_M))), scene.inside(cam)))
    return out


def stretches(sig, min_s: float = 5.0, gap_s: float = 1.0, key: int = 2) -> list[dict]:
    """Runs of hidden (key 2) or camera-in-building (key 3) samples, merging gaps up to gap_s, at least min_s long."""
    runs, cur = [], None
    for t, s, *flags in sig:
        on = flags[key - 2]
        if on:
            if cur and t - cur["t1"] <= gap_s + 1e-6:
                cur["t1"], cur["s1"] = t, s
            else:
                cur = {"t0": t, "t1": t, "s0": s, "s1": s}
                runs.append(cur)
    dt = sig[1][0] - sig[0][0] if len(sig) > 1 else 0.0
    out = []
    for r in runs:
        r["seconds"] = round(r["t1"] - r["t0"] + dt, 1)
        if r["seconds"] >= min_s:
            out.append({k: round(v, 1) for k, v in r.items()})
    return out


def ensure_overture(rail: dict, out: Path, log=print) -> bool:
    """buildings-overture.json along the route's corridor (chase_los.fetch_overture_corridor: the z14 blocks it touches,
    streamed, footprints within PAD_M kept), when it is missing; without it the heights are OSM's alone. It once read
    the route's whole box (a 56 km LA route: 300 km2, 292k footprints) and the PC froze, 2026-11-23."""
    from .chase_los import fetch_overture_corridor
    dst = out / "buildings-overture.json"
    if dst.exists():
        return True
    got = fetch_overture_corridor(rail, dst, log=log)
    if got is not None:
        log(f"[chase-v2] Overture: {got}")
    return got is not None


def export_chase_v2(name: str, *, fps_hint: float = 30, log=print) -> dict:
    """camera-msfs-chase-v2.json / .csv from the journey's camera-msfs.json clock, plus
    chase-v2-report.json (line-of-sight before and after) and chase-v2-plot.png. v1's files stay."""
    from .package import PACKAGES
    from .publish import JOURNEYS
    pkg = json.loads((PACKAGES / name / "package.json").read_text(encoding="utf-8"))
    rail = pkg["rail"]
    out = JOURNEYS / rail["slug"]
    from . import memguard
    base = json.loads((out / "camera-msfs.json").read_text(encoding="utf-8"))
    track = chase_track_from_msfs(base)
    base["samples"] = None  # (the track holds what is needed: 360k samples were ~0.5 GB on the LA route)
    fps = base["clock"]["fps"]
    memguard.check("chase-v2 track")
    ensure_overture(rail, out, log)
    scene = Scene.for_rail(rail, out / "buildings-osm.json", out / "buildings-overture.json")
    log(f"[chase-v2] {len(scene.prisms)} prisms; coverage {scene.coverage}")
    memguard.check("chase-v2 scene")
    places = {d["stop"]: (d["lookAt"]["lat"], d["lookAt"]["lon"]) for d in base.get("dwells") or []
              if d.get("stop") is not None and (d.get("lookAt") or {}).get("lat") is not None
              and not d.get("excursion")}   # a stop the drone flies out to has its own shot (lay_excursions)
    cruise = float(base.get("camera", {}).get("cruiseMps") or 0.0) or max((float(r.get("v") or 0) for r in track), default=0.0)
    with camera_heights(base_height_for(cruise)):
        return _export_chase_v2(name, out, rail, base, track, fps, scene, places, cruise, log)


def _export_chase_v2(name, out, rail, base, track, fps, scene, places, cruise, log) -> dict:
    pl = plan(track, rail, scene, fps, log=log, places=places)
    rows = rows_from_plan(track, pl, scene)
    framing = framing_report(rows, track, scene, pl)
    doc = {"format": FORMAT_V2, "mode": "chase-v2", "createdAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "route": {"title": rail["title"], "slug": rail["slug"], "lengthM": rail["samples"][-1]["s"]},
           "clock": {**base["clock"], "sameAs": "camera-msfs.json (built from its samples)"},
           "camera": {"base": {"heightAglM": BASE_HEIGHT_M, "pitchDeg": BASE_PITCH_DEG},
                      "limits": {"pitchDeg": [STEEP_PITCH_DEG, BASE_PITCH_DEG], "heightAglM": [BASE_HEIGHT_M, MAX_HEIGHT_M],
                                 "azOffsetDeg": [-MAX_AZ_DEG, MAX_AZ_DEG]},
                      "rates": {"perMetre": {"pitchDeg": round(RATE_PER_M["pitch"], 4), "heightM": round(RATE_PER_M["height"], 4),
                                             "azDeg": round(RATE_PER_M["az"], 4)},
                                "sampleM": SAMPLE_M, "smoothM": SMOOTH_M, "cruiseMps": round(cruise, 3),
                                "perSecondAtCruise": {"pitchDeg": round(RATE_PER_M["pitch"] * cruise, 2),
                                                      "heightM": round(RATE_PER_M["height"] * cruise, 2),
                                                      "azDeg": round(RATE_PER_M["az"] * cruise, 2)}},
                      "rule": __doc__.split("\n\n", 1)[0],
                      "ground": "Re:Earth terrain (groundMslM its elevation; altMslM = groundMslM + altAglM)",
                      "buildings": scene.source, "coverage": scene.coverage,
                      "s": "the tourer's route position (the v-tour player syncs on it)"},
           "dwells": base.get("dwells"), "narrationAudio": "narration.m4a"}
    files = _write_doc(out, "camera-msfs-chase-v2", doc, rows)
    v1 = v1_rows(out, 3)
    sig1, sig2 = sight(v1, track, scene, stepped=True), sight(rows, track, scene)
    rep = {"coverage": scene.coverage, "buildings": scene.source,
           "v1": {"hiddenS": round(sum(1 for x in sig1 if x[2]) * 3 / fps, 1), "stretches": stretches(sig1),
                  "cameraInBuilding": stretches(sig1, min_s=0.0, key=3)},
           "v2": {"hiddenS": round(sum(1 for x in sig2 if x[2]) * 3 / fps, 1), "stretches": stretches(sig2),
                  "cameraInBuilding": stretches(sig2, min_s=0.0, key=3),
                  "samplesBlockedAtBase": pl["blockedAtBase"]},
           "settings": {"pitchMin": round(float(pl["pitch"].min()), 1), "heightMax": round(float(pl["height"].max()), 1),
                        "azAbsMax": round(float(np.abs(pl["az"]).max()), 1)},
           "durationS": round(track[-1]["t"], 1), "framing": framing}
    (out / "chase-v2-report.json").write_text(json.dumps(rep, indent=1), encoding="utf-8")
    plot(rows, sig1, sig2, out / "chase-v2-plot.png")
    return {"folder": out.as_posix(), "files": files + ["chase-v2-report.json", "chase-v2-plot.png"],
            "v1HiddenS": rep["v1"]["hiddenS"], "v2HiddenS": rep["v2"]["hiddenS"], **rep["settings"]}


def plot(rows, sig1, sig2, path: Path, w: int = 1800, h: int = 900) -> None:
    """Pitch, height and azimuth offset along the film's clock (s marked along the top), with the
    hidden spans of v1 (red) and v2 (orange) under them."""
    import cv2
    img = np.full((h, w, 3), 255, np.uint8)
    T = rows[-1]["t"] or 1.0
    L, Rr, top = 90, 20, 40
    pw = w - L - Rr
    X = lambda t: int(L + pw * t / T)
    panels = [("pitchDeg", -55, -25, "pitch deg"), ("altAglM", 80, 160, "height m"), ("azOffsetDeg", -50, 50, "azimuth deg")]
    ph = (h - top - 120) // 3
    for k, (col, lo, hi, label) in enumerate(panels):
        y0 = top + k * ph
        cv2.rectangle(img, (L, y0), (L + pw, y0 + ph - 20), (220, 220, 220), 1)
        cv2.putText(img, label, (4, y0 + 20), 0, 0.5, (0, 0, 0), 1)
        for v in (lo, (lo + hi) / 2, hi):
            yy = int(y0 + (ph - 20) * (hi - v) / (hi - lo))
            cv2.putText(img, f"{v:g}", (40, yy + 4), 0, 0.4, (90, 90, 90), 1)
        pts = np.array([[X(r["t"]), int(y0 + (ph - 20) * (hi - float(r[col])) / (hi - lo))] for r in rows[::3]], np.int32)
        cv2.polylines(img, [pts], False, (180, 90, 20), 2, cv2.LINE_AA)
    yb = top + 3 * ph
    for lab, sig, col, dy in (("v1 hidden", sig1, (40, 40, 220), 0), ("v2 hidden", sig2, (0, 140, 255), 22)):
        cv2.putText(img, lab, (4, yb + dy + 14), 0, 0.45, (0, 0, 0), 1)
        for t, s, hid, ins in sig:
            if hid:
                cv2.line(img, (X(t), yb + dy), (X(t), yb + dy + 16), col, 1)
            if ins:
                cv2.line(img, (X(t), yb + dy + 16), (X(t), yb + dy + 20), (0, 0, 0), 1)
    last = -1e9
    for r in rows[::30]:
        if r["s"] - last >= 100:
            cv2.putText(img, f"s{int(r['s'])}", (X(r["t"]) - 10, 28), 0, 0.4, (60, 60, 60), 1)
            last = r["s"]
    for t in range(0, int(T) + 1, 60):
        cv2.putText(img, f"{t}s", (X(t) - 8, h - 50), 0, 0.4, (60, 60, 60), 1)
    cv2.putText(img, "chase v2: pitch, height and azimuth offset along the film (t; s along the top); bars: tourer hidden (black ticks: camera in a building)",
                (L, h - 20), 0, 0.45, (0, 0, 0), 1)
    cv2.imwrite(str(path), img)
