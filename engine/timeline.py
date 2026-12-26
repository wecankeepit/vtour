"""The bake timeline: where the traveller is, how fast, and where they look, frame by frame.

Authored from the Rail (phase 8). The traveller cruises at a set speed, slows
into each stop at a comfortable deceleration, dwells there (at least DWELL_S,
longer when the narration needs it) and pulls away again. The gaze faces the
direction of travel, eases toward the stop's look-at target as the traveller
slows in, holds it through the dwell and eases back to forward after leaving.
Long stretches with no panoramas (over GAP_M) are crossed quickly (GAP_S at
most) rather than at walking pace. The start holds for the title card and the
end holds for the credits.

Everything is in compass degrees and metres along the Rail (s). The renderer
reads one Frame per output frame; playback rate stays the viewer's control.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

CRUISE_MPS = 3.0
ACCEL = 0.6            # m/s², both speeding up and slowing in
CREEP_MPS = 0.25       # minimum speed while still short of a stop
DWELL_S = 8.0
NARRATION_PAD_S = 1.5  # silence after a stop's narration before moving on
GAZE_IN_S = 3.0        # turn toward a stop over the last seconds of the approach
GAZE_OUT_S = 3.0       # and back to forward after leaving
TITLE_HOLD_S = 4.0
END_HOLD_S = 10.0
GAP_M = 40.0
GAP_S = 3.0
# ...but never faster than GAP_MAX_FACTOR times the cruise speed (2026-11-18): the Canton walk film the owner
# accepted crossed its widest gap at 24.1 m/s against a 3 m/s cruise (8.03x); a drone-led tour's package, with
# panoramas only at its stops, made its whole 23.8 km route "gap" at some 600 m/s (request syb9kDzPXQauKVEDbMgg).
GAP_MAX_FACTOR = 8.1
# The rule the clock was built by, recorded in camera-msfs.json (camera.timeline): a journey whose drone clock was
# made by an older rule is exported again (engine/tourgen.py clock_matches). 3 (2026-11-19): the route's clock
# stands each stop at its own s (the route reaches the stop: its standing point, a foot spur's end) and rides the
# Rail's spurs at SPUR_MPS.
TIMELINE_RULE_VERSION = 3
SPUR_MPS = 3.0  # the route's clock rides a foot spur (rail.spurs, engine/stopreach.py) out and back at walking pace
STOP_SNAP_M = 0.05
STOP_SNAP_MAX_M = 25.0  # a stop moves to the nearest panorama within this distance
STOP_PANO_REACH_M = 30.0  # ...or to its dwell pick within this along the route; beyond, the stop has no panorama of its
#   own and stands at its s (2026-11-19: the Kardamyli ride held its stops 50-684 m from them, at their picks)
DWELL_PITCH_IN_S = 2.5  # dwellPano pitch eases in over this at the start of the dwell (0.6 s tilted at
                        # ~50 deg/s: worker2's flow scores counted 12 spikes at Battle Monument)...
DWELL_PITCH_OUT_S = 2.5  # ...and out over this after departure,
DWELL_PITCH_MAX = 35.0  # capped
GAZE_SMOOTH_M = 40.0   # forward gaze follows the heading averaged over this much Rail (street crossings
                       # and kerb jogs turn the Rail, not the traveller's eyes)
# The drone's excursion to a site off the road (the owner, 2026-11-30: no foot spurs; the tourer is a compass that stands at the
# road point, and the drone visits the site). Where a stop's place is more than EXCURSION_MIN_M from the road point its
# dwell becomes: the aim point flies the straight line to the site (out), holds there (the stop view, centred on the
# site itself, for the narration as before), and flies straight back (back). Time is added to the dwell, the tourer's s
# stays the stop's, the phase stays "dwell" (so the player, the speed films' holds and the track need nothing new).
# 10 m/s, the ride's default and the clean side of 3D Tiles' pop-in (3.0 per 100 m at 8 m/s, 15.2 at 15), eased over
# EXCURSION_EASE_S at each end: a constant, so the Review's film seconds do not depend on the tour's own pace. Below
# EXCURSION_MIN_M (about the camera's trail) the chase camera's dwell shot (engine/chase_v2.py dwell_shots) already
# centres the place from the road point. EXCURSION_WARN_M: the Review flags a site this far from the road.
EXCURSION_MPS = 10.0
EXCURSION_EASE_S = 4.0
EXCURSION_MIN_M = 150.0
EXCURSION_WARN_M = 1000.0
EXCURSION_RISE_M = 30.0      # the camera climbs this much above its base height mid-flight, for context
EXCURSION_TURN_DPS = 8.0     # the peak turn rate into and out of the flight's heading: at the longest trail (a 120 m camera, 208 m back)
                             # the camera moves 29 m/s round its aim point, under the planner's CAMERA_REL_MAX_MPS (30)


def excursion_leg_s(dist_m: float) -> float:
    """Seconds for one way: the distance at EXCURSION_MPS plus the two eased ends (each loses half its ease time)."""
    return dist_m / EXCURSION_MPS + EXCURSION_EASE_S


def excursion_added_s(dist_m: float) -> float:
    """The film seconds a stop's out-and-back adds to its dwell (0 within EXCURSION_MIN_M of the road)."""
    return 2.0 * excursion_leg_s(dist_m) if dist_m > EXCURSION_MIN_M else 0.0


def excursion_dist_at(dist_m: float, tau: float) -> float:
    """Metres along the leg after tau seconds: speed rises on a smoothstep over EXCURSION_EASE_S, holds, and falls the
    same way, so the leg takes excursion_leg_s(dist_m)."""
    e, v = EXCURSION_EASE_S, EXCURSION_MPS
    total = excursion_leg_s(dist_m)
    tau = min(max(tau, 0.0), total)

    def ramp(x: float) -> float:   # distance covered while the speed rises: v * e * (u^3 - u^4 / 2), u = x / e
        u = min(max(x / e, 0.0), 1.0)
        return v * e * (u ** 3 - u ** 4 / 2.0)
    if tau >= total - e:           # the way down mirrors the way up
        return dist_m - ramp(total - tau)
    return ramp(tau) if tau <= e else v * e / 2.0 + v * (tau - e)


def film_time(seconds: float) -> str:
    """'4 min 20 s' for a Review line."""
    sec = int(round(seconds))
    return f"{sec // 60} min {sec % 60:02d} s" if sec >= 60 else f"{sec} s"


# The drone's clock per tour mode (2026-11-18, after the ride-speed flights: MSFS photogrammetry keeps up at
# 25 m/s at 90 m). The drone film's base flight and chase (engine/msfs.py, engine/chase_v2.py) cruise at the
# mode's speed, overridable per job (options.droneCruiseMps, DRONE_CRUISE_RANGE); they speed up and slow into
# each stop at drone_accel(v), at cruise within DRONE_RUNUP_M (0.6 m/s^2, the walk's, at 3 m/s; 1 at 10), and
# dwell at stops as usual. A ride's film is 60 fps (the recordings are 60: the player's Ride plays it slower than
# it was shot, down to 1.4 m/s, so the frames are kept); a walk's stays 30.
# Ride's default is 10 m/s (the manager, 2026-11-18): the corrected ride-speed check put pop-in's knee between
# 8 m/s (3.0 per 100 m, as walking) and 15 (15.2), so the default sits on the clean side; 25 stays on offer.
DRONE_CRUISE_MPS = {"walk": 3.0, "ride": 10.0}
DRONE_CRUISE_CHOICES = {"walk": (3.0,), "ride": (10.0, 15.0, 20.0, 25.0)}  # what the review screen offers
DRONE_CRUISE_RANGE = (3.0, 25.0)
DRONE_FPS = {"walk": 30, "ride": 60}
DRONE_RUNUP_M = 50.0
LOOKAHEAD_M = 150.0    # look-at gaze: aim at the smoothed Rail this far ahead...
LOOK_STOP_M = 250.0    # ...or, closer than this to the next stop, ease onto the stop itself
GAZE_TAU_S = 0.5       # zero-phase smoothing of the gaze, so corners and gaps never snap
GAZE_MAX_DPS = 40.0    # and the camera never turns faster than this


@dataclass
class Stop:
    i: int
    s: float
    title: str
    lat: float
    lon: float
    dwell_s: float
    narration_s: float = 0.0
    dwell_heading: float | None = None   # from rail.stops[i].dwellPano when its pano is in the package
    dwell_pano_id: str | None = None     # the pano the dwell holds (the renderer shows exactly this one)
    dwell_pitch: float | None = None     # applied to the flat cut's gaze during the dwell (capped)
    unfilmed: bool = False               # no Street View sees the stop: the dwell shows its story card
    excursion: dict | None = None        # {distM, bearing, outS, holdS, backS, roadLat, roadLon, siteLat, siteLon}: the
                                         # drone's visit to a site off the road (route clock only, EXCURSION_MIN_M and over)


@dataclass
class Frame:
    t: float
    s: float
    v: float
    heading: float        # direction of travel (compass)
    gaze_yaw: float       # where the camera looks (compass)
    gaze_pitch: float
    stop: int | None = None       # stop index while approaching or dwelling
    phase: str = "cruise"         # title | cruise | approach | dwell | depart | gap | end
    dwell_t: float = 0.0          # seconds into the current dwell
    pano: int | None = None       # connector timelines: the one pano this frame shows (hard cuts)
    hfov: float | None = None     # connector timelines: the flat cut's horizontal field of view
    exc: str | None = None        # "out" | "hold" | "back" while the drone is on its excursion (s stays the stop's)
    aim_lat: float | None = None  # ...and where it is aiming then (the camera's subject: not the tourer's road point)
    aim_lon: float | None = None


@dataclass
class Timeline:
    fps: int
    frames: list[Frame]
    stops: list[Stop]
    events: list[dict] = field(default_factory=list)  # narration starts, title/credit spans
    pano_ease: dict[int, float] = field(default_factory=dict)  # connector: 0 at a stop, 1 at full rate

    @property
    def duration_s(self) -> float:
        return len(self.frames) / self.fps


def _smooth(x: float) -> float:
    x = min(1.0, max(0.0, x))
    return x * x * (3 - 2 * x)


def _ang(a: float, b: float) -> float:
    """Signed shortest turn from a to b, degrees."""
    return (b - a + 540.0) % 360.0 - 180.0


def _bearing(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return math.degrees(math.atan2(x, y)) % 360.0


class _RailIndex:
    def __init__(self, samples):
        self.S = samples
        self.s = [p["s"] for p in samples]
        # Heading averaged (as unit vectors) over GAZE_SMOOTH_M of Rail.
        import numpy as np
        h = np.radians([p["heading"] for p in samples])
        sv = np.asarray(self.s)
        cs, sn = np.cumsum(np.cos(h)), np.cumsum(np.sin(h))
        lo = np.searchsorted(sv, sv - GAZE_SMOOTH_M / 2)
        hi = np.searchsorted(sv, sv + GAZE_SMOOTH_M / 2, side="right") - 1
        c = cs[hi] - np.where(lo > 0, cs[lo - 1], 0.0)
        s_ = sn[hi] - np.where(lo > 0, sn[lo - 1], 0.0)
        self.smooth = (np.degrees(np.arctan2(s_, c)) % 360.0).tolist()

    def at(self, s: float) -> dict:
        import bisect
        k = min(len(self.S) - 1, max(1, bisect.bisect_left(self.s, s)))
        a, b = self.S[k - 1], self.S[k]
        f = 0.0 if b["s"] == a["s"] else min(1.0, max(0.0, (s - a["s"]) / (b["s"] - a["s"])))
        ha, hb = self.smooth[k - 1], self.smooth[k]
        return {"lat": a["lat"] + f * (b["lat"] - a["lat"]), "lon": a["lon"] + f * (b["lon"] - a["lon"]),
                "heading": (a["heading"] + f * _ang(a["heading"], b["heading"])) % 360.0,
                "forward": (ha + f * _ang(ha, hb)) % 360.0}


def gaps(pano_s: list[float], length: float) -> list[tuple[float, float]]:
    """Stretches of Rail with no panorama for more than GAP_M."""
    pts = [0.0, *sorted(pano_s), length]
    return [(a, b) for a, b in zip(pts, pts[1:]) if b - a > GAP_M]


# The touring speeds (the owner, 2026-11-22): five, grounded in human experience, km/h. A tour offers each speed above its
# flight speed as a pre-rendered film (frames dropped; engine/webexport.py speed films) and each at or below it as the
# base film slowed, walking only while that plays at WALK_MIN_RATE or more.
TOUR_SPEEDS = (("walk", "Walk", 5.0), ("slowDrive", "Slow drive", 30.0), ("fastDrive", "Fast drive", 100.0),
               ("slowPlane", "Slow plane", 250.0), ("fastPlane", "Fast plane", 900.0))
WALK_MIN_RATE = 0.4


def tour_speeds(flight_mps: float) -> list[dict]:
    """[{key, label, kmh, mps, film, rate | factor}] the speeds a tour flown at flight_mps offers, slow to fast: at or
    below it, film "base" played at rate = mps / flight_mps (walking only when that is at least WALK_MIN_RATE);
    above it, a film of its own (film = key) dropping frames by factor = mps / flight_mps."""
    out = []
    for key, label, kmh in TOUR_SPEEDS:
        mps = kmh / 3.6
        r = mps / float(flight_mps)
        if r <= 1.0 + 1e-9:
            if r < WALK_MIN_RATE - 1e-9:
                continue
            out.append({"key": key, "label": label, "kmh": kmh, "mps": round(mps, 2), "film": "base", "rate": round(r, 4)})
        else:
            out.append({"key": key, "label": label, "kmh": kmh, "mps": round(mps, 2), "film": key, "factor": round(r, 4)})
    return out


def drone_accel(cruise: float) -> float:
    """The drone clock's speed-up and slow-in rate, m/s^2: at cruise within DRONE_RUNUP_M, never under ACCEL."""
    return max(ACCEL, cruise * cruise / (2.0 * DRONE_RUNUP_M))


def drone_clock(mode: str | None, cruise: float | None = None, fps: int | None = None) -> dict:
    """{mode, cruiseMps, accelMps2, fps, from}: the drone film's clock for a tour of `mode` (walk, ride; anything
    else is a walk), cruise (options.droneCruiseMps) overriding the mode's speed, held to DRONE_CRUISE_RANGE."""
    m = "ride" if mode == "ride" else "walk"
    if isinstance(cruise, (int, float)) and not isinstance(cruise, bool) and math.isfinite(cruise):
        v = min(DRONE_CRUISE_RANGE[1], max(DRONE_CRUISE_RANGE[0], float(cruise)))
        src = "options.droneCruiseMps"
    else:
        v, src = DRONE_CRUISE_MPS[m], f"the {m} default"
    return {"mode": m, "cruiseMps": v, "accelMps2": round(drone_accel(v), 4), "fps": int(fps or DRONE_FPS[m]), "from": src}


def build(rail: dict, pano_s: list[float], *, fps: int = 30, cruise: float = CRUISE_MPS, dwell: float = DWELL_S,
          narration_s: dict[int, float] | None = None, pitch: float = 0.0, accel: float | None = None,
          gaze: str = "forward", gaze_tau: float = GAZE_TAU_S, pano_ids: list[str] | None = None,
          lookahead: float = LOOKAHEAD_M, look_stop: float = LOOK_STOP_M, route_clock: bool = False) -> Timeline:
    """gaze="forward" faces the smoothed direction of travel; gaze="lookat" (hyperlapse)
    keeps the eyes on a target, so the view turns continuously while the position
    jumps from panorama to panorama: a point LOOKAHEAD_M along the Rail, eased
    onto the next stop from LOOK_STOP_M out."""
    a_max = accel or ACCEL
    idx = _RailIndex(rail["samples"])
    length = rail["samples"][-1]["s"]
    stops = _make_stops(rail, pano_s, pano_ids, dwell, narration_s, at_own_s=route_clock)
    if route_clock:
        for st_ in stops:
            st_.excursion = _excursion_of(idx, st_)
    spurs = spur_spans(rail) if route_clock else []
    # route_clock (a drone-led tour: its film carries the ride between the stops): the clock comes from the route
    # alone, cruise all along it with the stops' approach, dwell and departure, and no pano gap is hopped.
    gap_spans = [] if route_clock else gaps(pano_s, length)
    dt = 1.0 / fps
    frames: list[Frame] = []
    events: list[dict] = []
    s, v, t = 0.0, 0.0, 0.0

    def gaze_for(s_now, heading, stop: Stop | None, w: float):
        return _gaze_toward(idx, s_now, heading, stop, w)

    def base_gaze(here, s_now):
        if gaze != "lookat":
            return here["forward"]
        ahead = idx.at(min(length, s_now + lookahead))
        far = _bearing(here["lat"], here["lon"], ahead["lat"], ahead["lon"]) if s_now + 1.0 < length else here["forward"]
        nxt = stops[next_stop] if next_stop < len(stops) else None
        if nxt and 0 < nxt.s - s_now < look_stop:
            w = _smooth((look_stop - (nxt.s - s_now)) / (look_stop / 2))
            far = (far + w * _ang(far, _bearing(here["lat"], here["lon"], nxt.lat, nxt.lon))) % 360.0
        return far

    def pitch_for(phase, stop, w, dwell_t):
        return _pitch_for(pitch, phase, stop, w, dwell_t)

    def emit(phase, stop=None, w=0.0, dwell_t=0.0):
        here = idx.at(s)
        frames.append(Frame(round(t, 4), s, v, here["heading"], gaze_for(s, base_gaze(here, s), stop, w),
                            pitch_for(phase, stop, w, dwell_t), stop.i if stop else None, phase, dwell_t))

    next_stop = 0
    # Title: hold at the start.
    events.append({"type": "title", "t0": 0.0, "t1": TITLE_HOLD_S + 2.0})
    for _ in range(int(TITLE_HOLD_S * fps)):
        emit("title")
        t += dt
    last_stop: Stop | None = None
    left_at = -1e9
    while s < length - STOP_SNAP_M or next_stop < len(stops):
        stop = stops[next_stop] if next_stop < len(stops) else None
        target_s = stop.s if stop else length
        dist = target_s - s
        if dist <= STOP_SNAP_M:
            s = target_s
            v = 0.0
            if stop is None:
                break
            # Dwell at the stop (with the drone's excursion round it, where the place is off the road).
            ex = stop.excursion
            lead = ex["outS"] if ex else 0.0
            total = ex["outS"] + stop.dwell_s + ex["backS"] if ex else stop.dwell_s
            events.append({"type": "stop", "stop": stop.i, "title": stop.title, "t0": t, "t1": t + total,
                           "narrationT0": t + lead + 0.5 if stop.narration_s else None,
                           **({"excursion": {k_: (round(v_, 3) if isinstance(v_, float) else v_) for k_, v_ in ex.items()}}
                              if ex else {})})
            for k in range(int(total * fps)):
                emit("dwell", stop, 1.0, k * dt)
                if ex:
                    _excursion_frame(frames[-1], ex, k * dt, idx.at(stop.s)["heading"])
                t += dt
            last_stop, left_at = stop, t
            next_stop += 1
            continue
        in_gap = next((g for g in gap_spans if g[0] <= s < g[1]), None)
        if in_gap:
            # Cross the hole quickly: constant speed so it takes at most GAP_S.
            v_gap = min(max(cruise, (in_gap[1] - in_gap[0]) / GAP_S), cruise * GAP_MAX_FACTOR)
            v = min(v_gap, math.sqrt(2 * a_max * max(dist, 0.0)) if stop and dist < 20 else v_gap)
            phase = "gap"
        else:
            v_brake = math.sqrt(2 * a_max * max(dist, 0.0))
            v_lim = spur_limit(spurs, s, min(cruise, SPUR_MPS), a_max) if spurs else cruise
            v = max(min(cruise, v_lim, v + a_max * dt, v_brake), CREEP_MPS)
            phase = "approach" if v_brake < min(cruise, v_lim) else "cruise"
        s = min(target_s, s + v * dt)
        # Gaze: turn toward the stop ahead in the last GAZE_IN_S of the approach,
        # and back to forward over GAZE_OUT_S after leaving the last one.
        eta = (target_s - s) / max(v, CREEP_MPS) if stop else 1e9
        w_in = 1.0 - eta / GAZE_IN_S if stop and eta < GAZE_IN_S else 0.0
        w_out = 1.0 - (t - left_at) / GAZE_OUT_S if last_stop and t - left_at < GAZE_OUT_S else 0.0
        if w_in > 0:
            emit(phase if phase == "gap" else "approach", stop, w_in)
        elif w_out > 0:
            emit("depart", last_stop, w_out)
        else:
            emit(phase)
        t += dt
    events.append({"type": "credits", "t0": t, "t1": t + END_HOLD_S})
    for _ in range(int(END_HOLD_S * fps)):
        emit("end")
        t += dt
    _smooth_gaze(frames, fps, gaze_tau)
    return Timeline(fps, frames, stops, events)


def _excursion_of(idx, stop: Stop) -> dict | None:
    """The drone's visit to the stop's place, when the place is over EXCURSION_MIN_M from the road point the route
    stands at (the stop's s), else None."""
    from .geo import haversine_m
    here = idx.at(stop.s)
    d = haversine_m(here["lat"], here["lon"], stop.lat, stop.lon)
    if d <= EXCURSION_MIN_M:
        return None
    leg = excursion_leg_s(d)
    return {"distM": d, "bearing": _bearing(here["lat"], here["lon"], stop.lat, stop.lon), "outS": leg, "holdS": stop.dwell_s,
            "backS": leg, "roadLat": here["lat"], "roadLon": here["lon"], "siteLat": stop.lat, "siteLon": stop.lon}


def excursion_heading(tau: float, out_s: float, hold_s: float, back_s: float, h_out: float, h_start: float,
                      h_end: float) -> float:
    """Which way the drone faces tau seconds into the stop's dwell. Out along the straight line, easing from h_start (the
    road's, or the camera's as the dwell starts) to the line's h_out; the hold at the site; and back along the same line
    facing the same way (a pull-back, no spin round the site), easing to h_end for the last part. Each turn is a
    smoothstep over 1.5 x its angle / EXCURSION_TURN_DPS (so its peak rate is that) or the leg, if that is shorter."""
    turn_in = _ang(h_start, h_out)
    in_s = min(out_s, max(4.0, 1.5 * abs(turn_in) / EXCURSION_TURN_DPS))
    if tau < out_s:
        return (h_start + _smooth(tau / in_s) * turn_in) % 360.0
    if tau < out_s + hold_s:
        return h_out % 360.0
    turn_out = _ang(h_out, h_end)
    out2_s = min(back_s, max(4.0, 1.5 * abs(turn_out) / EXCURSION_TURN_DPS))
    u = tau - out_s - hold_s
    return (h_out + _smooth((u - (back_s - out2_s)) / out2_s) * turn_out) % 360.0


def _excursion_frame(f: Frame, ex: dict, tau: float, road_heading: float) -> None:
    """Fill the frame at tau seconds into the stop's dwell with where the drone is aiming (the straight line out, the
    site, the straight line back) and which way it faces (excursion_heading)."""
    out_s, hold_s, d = ex["outS"], ex["holdS"], ex["distM"]
    if tau < out_s:
        f.exc, along = "out", excursion_dist_at(d, tau)
    elif tau < out_s + hold_s:
        f.exc, along = "hold", d
    else:
        f.exc, along = "back", d - excursion_dist_at(d, tau - out_s - hold_s)
    k = along / d if d > 0 else 1.0
    f.aim_lat = ex["roadLat"] + (ex["siteLat"] - ex["roadLat"]) * k
    f.aim_lon = ex["roadLon"] + (ex["siteLon"] - ex["roadLon"]) * k
    f.gaze_yaw = excursion_heading(tau, out_s, hold_s, ex["backS"], ex["bearing"], road_heading, road_heading)


def _gaze_toward(idx, s_now, heading, stop: Stop | None, w: float) -> float:
    """Ease a heading toward the stop's look (its dwellPano heading, else the bearing to it) by w."""
    if stop is None or w <= 0:
        return heading
    here = idx.at(s_now)
    target = stop.dwell_heading if stop.dwell_heading is not None else _bearing(here["lat"], here["lon"], stop.lat, stop.lon)
    return (heading + _smooth(w) * _ang(heading, target)) % 360.0


def _pitch_for(pitch, phase, stop, w, dwell_t) -> float:
    """The dwell pano's pitch eases in at the start of the dwell and back out after departure."""
    if stop is None or not stop.dwell_pitch or phase not in ("dwell", "depart"):
        return pitch
    if phase == "dwell":
        k = _smooth(dwell_t / DWELL_PITCH_IN_S)
    else:
        since = (1.0 - w) * GAZE_OUT_S  # w eases 1 -> 0 over GAZE_OUT_S after leaving the stop
        k = _smooth(1.0 - since / DWELL_PITCH_OUT_S)
    return pitch + k * max(-DWELL_PITCH_MAX, min(DWELL_PITCH_MAX, stop.dwell_pitch))


def spur_spans(rail: dict) -> list[tuple[float, float]]:
    """The Rail's foot spurs as (s0, s1), in order (rail.spurs: [{s0, s1, stopId, mode}], engine/stopreach.py)."""
    return sorted((float(x["s0"]), float(x["s1"])) for x in rail.get("spurs") or [] if x.get("s1", 0) > x.get("s0", 0))


def spur_limit(spans: list[tuple[float, float]], s: float, v_spur: float, a_max: float) -> float:
    """The speed allowed at s by the spurs: v_spur on one, and before one no faster than can slow to v_spur at its
    start at a_max."""
    lim = math.inf
    for s0, s1 in spans:
        if s0 - 1e-9 <= s <= s1:
            return v_spur
        if s < s0:
            lim = min(lim, math.sqrt(v_spur ** 2 + 2 * a_max * (s0 - s)))
    return lim


def stop_pano(stop_s: float, dp: dict | None, pano_s: list[float], pano_ids: list[str] | None) -> int | None:
    """The index of the panorama a stop is held in: its dwell pick (dp, rail.stops[i].dwellPano) when the pick sees
    the place and lies within STOP_PANO_REACH_M of the stop's s along the route, else the nearest panorama within
    STOP_SNAP_MAX_M; None when none lies within reach (the stop then stands at its own s, and a pick further away is
    only a view of the place: webexport's viewPano)."""
    if not pano_s:
        return None
    dp = dp or {}
    if dp.get("lineOfSight") is not False and pano_ids and dp.get("panoId") in pano_ids:
        k = pano_ids.index(dp["panoId"])
        if abs(pano_s[k] - stop_s) <= STOP_PANO_REACH_M + 1e-6:
            return k
    k = min(range(len(pano_s)), key=lambda j: abs(pano_s[j] - stop_s))
    return k if abs(pano_s[k] - stop_s) <= STOP_SNAP_MAX_M + 1e-6 else None


def _make_stops(rail, pano_s, pano_ids, dwell, narration_s, at_own_s: bool = False) -> list[Stop]:
    """Each stop stands at its own s (where the route reaches it: its standing point) or, on the panoramas' clock,
    at its panorama when it has one within reach (stop_pano); never at a distant one (before 2026-11-19 the
    Kardamyli ride's first stop stood 429 m past its place, at the only panorama its package had). at_own_s (the
    route's clock, a drone-led tour): always at its own s."""
    length = rail["samples"][-1]["s"]
    narration_s = narration_s or {}
    stops = []
    for i, st in enumerate(sorted(rail.get("stops", []), key=lambda x: x["s"])):
        n = narration_s.get(i, 0.0)
        # Stop where a panorama is, so the dwell holds one real pano (a stop between two
        # would hold a half-and-half blend for the whole narration).
        s_stop = min(length, max(0.0, st["s"]))
        dp = st.get("dwellPano") or {}
        heading, dwell_id = None, None
        k = stop_pano(s_stop, dp, pano_s, pano_ids)
        if k is not None and not at_own_s:
            s_stop = pano_s[k]
        if k is not None and pano_ids and pano_ids[k] == dp.get("panoId"):
            # A deliberate dwell pick (dwellPano) within reach: held in it, facing the place.
            heading, dwell_id = dp.get("heading"), dp["panoId"]
        # No Street View sees this stop, or no panorama within reach (the pagoda, inside the park): the renderer
        # shows the stop's story card through the dwell (engine/storycard.py).
        unfilmed = dp.get("lineOfSight") is False or (bool(pano_s) and k is None)
        stops.append(Stop(i, s_stop, st.get("title") or "", st["lat"], st["lon"],
                          max(dwell, n + NARRATION_PAD_S if n else dwell), n, heading, dwell_id, dp.get("pitch"), unfilmed))
    return stops


def _smooth_gaze(frames: list[Frame], fps: int, tau: float = GAZE_TAU_S) -> None:
    """Forward-backward exponential smoothing of the unwrapped gaze, then a turn-rate limit."""
    import numpy as np
    y = np.unwrap(np.radians([f.gaze_yaw for f in frames]))
    a = 1.0 - math.exp(-1.0 / (tau * fps))
    for rng in (range(1, len(y)), range(len(y) - 2, -1, -1)):
        for i in rng:
            j = i - 1 if rng.step == 1 else i + 1
            y[i] = y[j] + a * (y[i] - y[j])
    step = math.radians(GAZE_MAX_DPS) / fps
    for i in range(1, len(y)):
        y[i] = y[i - 1] + max(-step, min(step, y[i] - y[i - 1]))
    for f, v in zip(frames, np.degrees(y)):
        f.gaze_yaw = float(v % 360.0)


# --- the dash-cam connector (connector v1, Nov 4, 2026) -------------------------------------
CONNECTOR_RATE = 12.0      # panos a second at full speed (the owner's default; the viewer's control later)
CONNECTOR_MIN_RATE = 5.0   # panos a second at a stop (and at the route's start and end)
CONNECTOR_EASE_M = 50.0    # the rate eases between the two over this much Rail into and out of each stop
CONNECTOR_HFOV = 112.3     # Hyperlapse.js's 80 deg vertical at 16:9, as the owner judged connector v1
DWELL_HFOV = 80.0          # the dwell cut's field of view (render.FLAT_HFOV)


def build_connector(rail: dict, pano_s: list[float], pano_heading: list[float], *, fps: int = 30,
                    rate: float = CONNECTOR_RATE, min_rate: float = CONNECTOR_MIN_RATE, ease_m: float = CONNECTOR_EASE_M,
                    dwell: float = DWELL_S, narration_s: dict[int, float] | None = None, pitch: float = 0.0,
                    pano_ids: list[str] | None = None, hfov: float = CONNECTOR_HFOV, dwell_hfov: float = DWELL_HFOV) -> Timeline:
    """Hard cuts from pano to pano (pano_s ascending, every pano of the package in Rail order), each
    held 1/r seconds with r easing from `rate` down to min(min_rate, rate) over the last ease_m metres
    into each stop and back up leaving it; each pano faces pano_heading[k] (the road's own direction).
    The stops, dwells, narration, title and credits are build()'s. Within GAZE_IN_S of arriving the
    gaze and the field of view ease from the connector's (heading, hfov) to the stop's look and
    dwell_hfov, and back out over GAZE_OUT_S after leaving. Frame.pano names the pano each frame
    shows; Timeline.pano_ease (0 at a stop, 1 at full rate) lets the renderer scale its blur too."""
    idx = _RailIndex(rail["samples"])
    n = len(pano_s)
    stops = _make_stops(rail, pano_s, pano_ids, dwell, narration_s)
    lo_rate = min(min_rate, rate)
    dt = 1.0 / fps
    frames: list[Frame] = []
    events: list[dict] = []
    ease: dict[int, float] = {}
    t = 0.0

    def stop_pano(st: Stop) -> int:
        if st.dwell_pano_id and pano_ids and st.dwell_pano_id in pano_ids:
            return pano_ids.index(st.dwell_pano_id)
        return min(range(n), key=lambda k: abs(pano_s[k] - st.s))

    def frame(k, phase, stop=None, w=0.0, dwell_t=0.0, v=0.0, prev=None, w_out=0.0):
        """w eases toward `stop` (the one ahead, or the dwell's); prev/w_out ease toward the stop just
        left. On a short leg both are under way at once: the look leaves prev and heads for stop."""
        s = pano_s[k]
        g = _gaze_toward(idx, s, pano_heading[k], prev, w_out)
        g = _gaze_toward(idx, s, g, stop, w)
        a = max(_smooth(w) if stop is not None else 0.0, _smooth(w_out) if prev is not None else 0.0)
        fov = dwell_hfov if phase == "dwell" else hfov + a * (dwell_hfov - hfov)
        pt = _pitch_for(pitch, phase, stop, w, dwell_t) if phase == "dwell" else _pitch_for(pitch, "depart", prev, w_out, 0.0)
        return Frame(round(t, 4), s, v, idx.at(s)["heading"], g, pt,
                     (stop or prev).i if (stop or prev) else None, phase, dwell_t, k, fov)

    events.append({"type": "title", "t0": 0.0, "t1": TITLE_HOLD_S + 2.0})
    for _ in range(int(TITLE_HOLD_S * fps)):
        # A route that starts at a stop shows the title over that stop's framing (no cut into the dwell).
        first = stops[0] if stops and stop_pano(stops[0]) == 0 else None
        frames.append(frame(0, "title", first, 1.0 if first else 0.0))
        t += dt
    cur, last_stop, left_at = 0, None, -1e9
    targets = [(st, stop_pano(st)) for st in stops] + [(None, n - 1)]
    for st, tk in targets:
        leg = list(range(cur + 1, tk + 1)) if tk > cur else []
        s_from, s_to = pano_s[cur], pano_s[tk]
        # Each pano's rate and hold, so the arrival time is known for the gaze ease-in.
        rates = []
        for k in leg:
            e = _smooth(min(pano_s[k] - s_from, s_to - pano_s[k]) / ease_m)
            ease[k] = e
            rates.append(lo_rate + (rate - lo_rate) * e)
        t_arrive = t + sum(1.0 / r for r in rates)
        # On a short leg the turns toward and away from the stops take at most 40% of it each, so
        # the middle faces the road (Mount Vernon's legs are about 4 s at 12 panos a second).
        g_in = min(GAZE_IN_S, 0.4 * (t_arrive - t))
        # The last leg runs into the end hold, so its turn away from the stop may run on into it.
        g_out = GAZE_OUT_S if st is None else min(GAZE_OUT_S, 0.4 * (t_arrive - t))
        t_pano = t
        for k, r in zip(leg, rates):
            t_pano += 1.0 / r
            v = r * (pano_s[k] - pano_s[k - 1])
            while t < t_pano - 1e-9:
                eta = t_arrive - t
                w_in = 1.0 - eta / g_in if st is not None and g_in > 0 and eta < g_in else 0.0
                w_out = 1.0 - (t - left_at) / g_out if last_stop is not None and g_out > 0 and t - left_at < g_out else 0.0
                phase = "approach" if w_in > 0 else "depart" if w_out > 0 else "cruise"
                frames.append(frame(k, phase, st if w_in > 0 else None, w_in, v=v,
                                    prev=last_stop if w_out > 0 else None, w_out=w_out))
                t += dt
        cur = max(cur, tk)
        if st is None:
            break
        ease[tk] = 0.0
        events.append({"type": "stop", "stop": st.i, "title": st.title, "t0": t, "t1": t + st.dwell_s,
                       "narrationT0": t + 0.5 if st.narration_s else None})
        for j in range(int(st.dwell_s * fps)):
            frames.append(frame(tk, "dwell", st, 1.0, j * dt))
            t += dt
        last_stop, left_at = st, t
    events.append({"type": "credits", "t0": t, "t1": t + END_HOLD_S})
    for _ in range(int(END_HOLD_S * fps)):
        # A route that ends at a stop holds that stop's framing under the credits.
        at_stop = last_stop is not None and stop_pano(last_stop) == n - 1
        w_end = 1.0 if at_stop else (1.0 - (t - left_at) / GAZE_OUT_S if last_stop is not None and t - left_at < GAZE_OUT_S else 0.0)
        frames.append(frame(n - 1, "end", prev=last_stop if w_end > 0 else None, w_out=w_end))
        t += dt
    return Timeline(fps, frames, stops, events, ease)
