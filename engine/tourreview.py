"""The review before a tour starts (docs/VTOUR-GENERATE.md, "review"): what each option would cost in Street View
loads, clips, drone flight and time, from the route's length and stops alone, at once.

    review(route_m, n_stops, mode) -> {routeM, rough, allowance, streetview: [full, sparse], clips, drone, timeMin}

No browser, no capture, no paid call: arithmetic on the route length and this month's loads (engine/budget.py).
`rough` is always true here: the panorama counts are upper bounds (a pano every SPACING_FULL_M along the route plus
one per stop; panoramas already captured are free and dedupe trims more), as tourd's own rough estimate.

Options (`options` on go_requested): {streetview: "full" | "sparse" | "stops", clips: bool, drone: bool, droneCruiseMps}.
- full: a pano about every 10 m (the package's own rule, engine/imagery.SV_STEP_M). Clips are offered only with it.
- sparse: one pano every spacingM, chosen so the tour's panoramas fit the month's free room across the three pools
  (dynamic, tiles, static: engine/svpools.py) with a 10% margin,
  never under 25 m nor over 250 m, rounded up to 5 m; every stop's standing pano regardless (package.thin).
  No clips: the player cross-fades the panoramas.
- stops (2026-11-18): the drone-led tour, for long rides and months the pools cannot cover. Street View only at the
  stops (each stop's standing pano and those within 20 m either side, about 5 a stop) and the route's ends; between
  them the drone film, and Mapillary 360 panoramas where they exist (mapillary: is a token configured; the count is
  found at capture, never here). requiresDrone: the drone is part of it. spacingM null. No clips.
- overUsd is information only: what Google would bill beyond its 5,000 free Dynamic Street View loads a month at
  $14.00 per 1,000 (Google Maps Platform pricing, Dynamic Street View, read 2026-11-18). The capture guard
  (budget.STOP_AT) still never makes a paid load: an option that does not fit waits for next month.
- drone: the chase path flies the drone clock of the tour's mode (engine/timeline.drone_clock: 10 m/s in Ride, 3 in
  Walk, or options.droneCruiseMps 3-25), so a flight lasts the route at that speed, the speed-ups and slow-ins at
  drone_accel, and each stop's dwell, flown in real time; at the AirGPU hourly rate in tourd (a placeholder: no
  AirGPU price is recorded in the code or docs). drone_estimate() is the same figure for tourgen when a Go's
  droneCruiseMps differs from the speed the review used. `drone.cruiseChoices` lists the speeds the review screen
  offers (timeline.DRONE_CRUISE_CHOICES: Ride 10, 15, 20, 25; Walk 3), each with its own flight and cost, so the
  screen can send options.droneCruiseMps.
"""
from __future__ import annotations

import math
import os
import time

SPACING_FULL_M = 10.0          # engine/imagery.SV_STEP_M: the package's rule probes every 10 m
STOP_SPAN_M = 20.0             # engine/package.STOP_SPAN_M: a drone-led tour's panos either side of a stop
SPARSE_MIN_M, SPARSE_MAX_M, SPARSE_ROUND_M = 25.0, 250.0, 5.0
SPARSE_MARGIN = 0.10           # a sparse tour leaves 10% of the free loads unused
FREE_PER_MONTH = 5000          # Google's free Dynamic Street View loads a month (engine/budget.py)
USD_PER_1000_OVER = 14.00      # Dynamic Street View beyond the free tier, per 1,000 (Google's pricing page, 2026-11-18)
CLIP_USD = 0.05                # engine/wan_fast_replicate.USD_PER_VIDEO
STOP_HOLD_S = 25.0             # a stop's dwell on that clock: DWELL_S 8 s, stretched to its narration (15-30 s measured)
TITLE_END_S = 12.0             # the title and end holds
DRONE_SETUP_MIN = 20.0         # the manager's set-up per flight (launch, load the path, start the recording)
# The drone stage's other costs (measured 2026-11-18: qa/drone_plan_timing.py, qa/recording_size_check.py).
# Planning the chase path on this PC: per km a fixed part (the buildings from the local Overpass and Overture, the
# Re:Earth ground), a part per 60 fps frame (the base clock, the rows, the line-of-sight report) and a part per
# planner sample (one every 1.5 m, or 0.49 s above 3.1 m/s): 0.0068 s in the country (the Peloponnese, villages
# included), 0.5 s in a city (Canton, Baltimore). 5.0 s a km for a ride at 10 m/s; about 5.6 min a km for a city walk.
PLAN_FIXED_S_PER_KM = 2.6
PLAN_S_PER_FRAME = 1.7e-4
PLAN_S_PER_SAMPLE = {"ride": 0.0068, "walk": 0.5}
PLAN_SAMPLE_M, PLAN_SAMPLE_S = 1.5, 0.487
# The recording on the AirGPU machine, uploaded through the quick tunnel at UPLOAD_MB_S. Two profiles
# (JE_DRONE_RECORDING):
# - "today" (the default): OBS's GEV profile as deployed, HEVC CQP 18 at 1920x1080, one file uploaded after landing.
#   The Kardamyli ride (2026-11-19) was 14.22 GB for 42 min: 339 MB a minute.
# - "crop" (docs/AIRGPU-RECORDING.md): OBS records the sim view's crop at RECORD_MBPS, split every 5 min, each piece
#   uploaded during the flight, so only the last is left after landing. 0.3-0.55 dB off the delivered film
#   (qa/recording-size-check.json).
RECORD_PROFILE = os.environ.get("JE_DRONE_RECORDING") or "today"
RECORD_MBPS = 10.0
RECORD_MB_PER_MIN = {"today": 14220.0 / 42.0, "crop": RECORD_MBPS * 60.0 / 8.0}
RECORD_LEAD_MIN = 2.0          # the recording runs a little before and after the flight
SEGMENT_MIN = 5.0
UPLOAD_MB_S = 3.5
# The PC's work on the film once it is home, measured on the Kardamyli ride (42.0 min of film at 60 fps, 2026-11-19):
# chasefilm's cut 3,605 s, webexport's film and segments 2,286 s, the delivered segments 1.5 GB, the package's
# upload 1,544 MB in about 29 min. Per second of film at 60 fps (a 30 fps walk's film costs half).
CUT_S_PER_FILM_S = 3605.0 / 2518.0
EXPORT_S_PER_FILM_S = 2286.0 / 2518.0
FILM_MB_PER_MIN = 1500.0 / (2518.0 / 60.0)    # the delivered drone segments: about 36 MB a minute of film
PACKAGE_UPLOAD_MB_S = 1544.0 / (29.0 * 60.0)  # to Firebase Storage: about 0.89 MB/s
# The speed films (webexport.speed_films, measured on Kardamyli 2026-11-22: x2.78 783 MB for 1,012 s, x6.94 422 MB for
# 441 s, x25 204 MB for 166 s, against the base film's 0.62 MB/s): a faster film costs more a second, about
# 1 + SPEED_MB_LOG ln(factor) times the base film's rate, and takes about SPEED_ENCODE_S_PER_FRAME to make a frame.
SPEED_MB_LOG = 0.28
# The Cesium film, measured on Baltimore (2026-11-29, 252,078 frames at 30 fps): the delivered base film 8.85 GB = 35.1 KB a
# frame (63 MB a film minute, not the 36 of the MSFS films above) and its three speed films 6.85 GB over 137,000 frames
# = 50 KB a frame. With the 36 the review put Baltimore at 5 GB and webupload's limit refused its 17 GB.
CESIUM_KB_PER_FRAME = 8854.0 * 1024 / 252078
CESIUM_SPEED_KB_PER_FRAME = 6849.0 * 1024 / 137000
SPEED_ENCODE_S_PER_FRAME = 2194.0 / (60708 + 26452 + 9958)
PACKAGE_REST_GB = 0.5          # a tour's panoramas, track and narration beside its film, generously
AIRGPU_USD_PER_HOUR = float(os.environ.get("JE_AIRGPU_USD_PER_HOUR") or 1.0)  # tourd's placeholder rate
AIRGPU_PLACEHOLDER = not os.environ.get("JE_AIRGPU_USD_PER_HOUR")
# Seconds per item, measured (engine/tourgen.RATES): capture 10.5 s a new pano, export 1.6 s a pano, upload about
# 1.2 MB a pano at 1.0 MB/s; a clip 10 s wall (4 in flight) + 1.5 s colour + 6 s encode + 0.5 MB upload.
CAPTURE_S, EXPORT_S, UPLOAD_S_PANO = 10.5, 1.6, 1.2
CLIP_S = 10.0 + 1.5 + 6.0 + 0.5
# Capture seconds a pano by pool: dynamic 10.5 (the browser, five runs); tiles and static measured on one pano each
# (2026-11-18, sequential: 16.2 s for 32 tiles, 5.7 s for 6 images), now fetched 8 and 6 at a time: about 3 s and 2 s.
POOL_S = {"dynamic": CAPTURE_S, "tiles": 3.0, "static": 2.0}


def stops_panos(n_stops: int) -> int:
    """A drone-led tour's pool panos, as an upper bound: per stop its standing pano and those within STOP_SPAN_M
    either side at the package's 10 m (5), plus the route's first and last (engine/package.stops_select)."""
    per_stop = 2 * int(STOP_SPAN_M // SPACING_FULL_M) + 1
    return n_stops * per_stop + 2


def mapillary_status() -> dict:
    """Whether a drone-led tour can fill between its stops with Mapillary: is MAPILLARY_CLIENT_TOKEN set in .env
    (read, never shown; no call is made: the count is found at capture)."""
    from .imagery import env
    try:
        env("MAPILLARY_CLIENT_TOKEN")
    except (LookupError, OSError):
        return {"available": False,
                "note": "no Mapillary token is configured: the tour is built without panoramas between the stops"}
    return {"available": True,
            "note": "Mapillary 360 panoramas between the stops where they exist (at most one every 150 m within 15 m "
                    "of the route, free); how many is found at capture"}


def panos_at(route_m: float, spacing_m: float, n_stops: int) -> int:
    """Panoramas for a route at one every spacing_m, plus one per stop (its standing pano), as an upper bound."""
    return int(math.ceil(max(route_m, 0.0) / spacing_m)) + 1 + n_stops


def sparse_spacing(route_m: float, n_stops: int, free_left: int) -> float:
    """The smallest spacing (to 5 m, 25-250 m) at which the tour's panoramas fit 90% of the free loads left."""
    budget = math.floor(free_left * (1.0 - SPARSE_MARGIN)) - 1 - n_stops
    if budget <= 0:
        return SPARSE_MAX_M
    sp = route_m / budget
    sp = math.ceil(sp / SPARSE_ROUND_M - 1e-9) * SPARSE_ROUND_M
    return float(min(SPARSE_MAX_M, max(SPARSE_MIN_M, sp)))


def over_usd(used: int, new_loads: int) -> float:
    """What Google would bill for new_loads beyond the month's free 5,000, after `used` (information only)."""
    over = max(0, used + new_loads - FREE_PER_MONTH) - max(0, used - FREE_PER_MONTH)
    return round(over * USD_PER_1000_OVER / 1000.0, 2)


def next_month_first(today: str | None = None) -> str:
    y, m = (int(x) for x in (today or time.strftime("%Y-%m-%d"))[:7].split("-"))
    y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return f"{y:04d}-{m:02d}-01"


def spurs_of(rail: dict | None = None, stops: list[dict] | None = None) -> tuple[float, int]:
    """(metres, count) of the route's foot spurs, out and back: the Rail's (rail.spurs [{s0, s1}]), else twice each
    stop's spurM (route-go.json's stops, engine/stopreach.py)."""
    if rail and rail.get("spurs"):
        sp = [max(0.0, float(x["s1"]) - float(x["s0"])) for x in rail["spurs"]]
    else:
        sp = [2.0 * float(st.get("spurM") or 0.0) for st in stops or [] if isinstance(st, dict)]
    sp = [x for x in sp if x > 0]
    return float(sum(sp)), len(sp)


def excursions_of(stops: list[dict] | None) -> tuple[float, int]:
    """(film seconds, count) the drone's excursions to sites off the road add (engine/timeline.py, engine/stopreach.py:
    each built stop's `excursionS`, or worked out from its `siteM`). Not part of pace_for: a tour's pace follows its
    route, and the excursions are on top of the film."""
    from .timeline import excursion_added_s
    secs = []
    for st in stops or []:
        if not isinstance(st, dict):
            continue
        v = st.get("excursionS")
        if v is None and st.get("approach") == "site":
            v = excursion_added_s(float(st.get("siteM") or st.get("reachM") or 0.0))
        if v and float(v) > 0:
            secs.append(float(v))
    return float(sum(secs)), len(secs)


FLIGHT_TARGET_MIN = 45.0        # a tour too long to walk flies at the pace for a flight about this long...
PACE_MPS = (3.0, 10.0)          # ...never over the ride test's clean speed; a walkable one flies at the lower
WALK_MPS = 5.0 / 3.6            # the walking speed (timeline.TOUR_SPEEDS)...
WALK_MAX_H = 4.0                # ...exists when the whole route walks in at most this long (the owner, 2026-11-22)
WALK_FLIGHT_FPS = 60            # a walkable tour's film: 3 m/s at 60 fps, walking plays it at 0.46x (about 28 fps)


def walkable(route_m: float) -> bool:
    """The route (spurs included) walks in at most WALK_MAX_H at WALK_MPS: about 20 km. Then the tour flies at walking
    pace and offers the walking speed."""
    return max(route_m, 0.0) / WALK_MPS <= WALK_MAX_H * 3600.0 + 1e-6


def pace_for(route_m: float, n_stops: int, spur_m: float = 0.0, n_spurs: int = 0, mode: str = "walk") -> float:
    """The drone's cruise for a tour (Walk and Ride alike; 2026-11-22): PACE_MPS[0] (3 m/s) when the route is walkable
    (walkable: at most 4 h at walking pace, whatever the flight's length); else the pace that makes the flight
    FLIGHT_TARGET_MIN (bisection on drone_estimate's flight, ramps, stops and spurs included), never over PACE_MPS[1]
    (the ride-speed test's clean speed) and never under PACE_MPS[0]."""
    lo, hi = PACE_MPS
    if walkable(route_m):
        return lo

    def minutes(v):
        return drone_estimate(route_m, n_stops, mode, v, spur_m, n_spurs)["flightSec"] / 60.0
    if minutes(lo) <= FLIGHT_TARGET_MIN:
        return lo
    if minutes(hi) >= FLIGHT_TARGET_MIN:
        return hi
    for _ in range(40):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if minutes(mid) > FLIGHT_TARGET_MIN else (lo, mid)
    return math.floor(lo * 100) / 100  # (down: the flight a little over the target, never under)


def speed_films_estimate(flight_s: float, n_stops: int, cruise: float, fps: int,
                         kb_per_frame: float | None = None) -> tuple[float, float]:
    """(GB, minutes to make) of the speed films a tour flown at `cruise` gets (timeline.tour_speeds: one for each speed
    above it, frames dropped by its factor, the stops' holds at 1x)."""
    from .timeline import tour_speeds
    held = min(n_stops * STOP_HOLD_S, flight_s)
    base_mb_s = FILM_MB_PER_MIN / 60.0 * fps / 60.0
    gb = frames = 0.0
    for sp in tour_speeds(cruise):
        if sp["film"] == "base":
            continue
        f = float(sp["factor"])
        film_s = (flight_s - held) / f + held
        if kb_per_frame:   # measured per frame (the Cesium film): a speed film's frames are not as cheap as the base film's
            gb += film_s * fps * kb_per_frame / 1e6
        else:
            gb += film_s * base_mb_s * (1.0 + SPEED_MB_LOG * math.log(f)) / 1000.0
        frames += film_s * fps
    return round(gb, 2), round(frames * SPEED_ENCODE_S_PER_FRAME * fps / 60.0 / 60.0, 1)


def _drone_estimate(route_m: float, n_stops: int, mode: str = "walk", cruise: float | None = None,
                    spur_m: float = 0.0, n_spurs: int = 0, backend: str | None = None, exc_s: float = 0.0,
                    n_exc: int = 0) -> dict:
    """{flightMin, usd, ratePerHourUsd, cruiseMps, accelMps2, fps, mode, note}: the drone flight at the mode's clock
    (engine/timeline.drone_clock). Each start and each stop costs cruise / (2 accel) s per speed change over
    the route at cruise (two at each stop, one at each end). spur_m of the route in n_spurs spurs (spurs_of: the foot
    spurs to stops off the road, out and back) is ridden at timeline.SPUR_MPS: each slows to it and back
    ((v - vs)^2 / (2 a v) s each way over cruising), and its stop's ramps are from vs, not v."""
    from . import cesium_render
    from .timeline import SPUR_MPS, drone_clock
    use_backend = backend or cesium_render.drone_backend()
    by_length = cruise is None
    if by_length:  # the tour's length sets the pace (pace_for)
        cruise = pace_for(route_m, n_stops, spur_m, n_spurs, mode)
    ck = drone_clock(mode, cruise, WALK_FLIGHT_FPS if by_length and walkable(route_m) else None)
    if by_length:
        ck["from"] = "the tour's length"
    v, a = ck["cruiseMps"], ck["accelMps2"]
    ramps_s = (2 + 2 * n_stops) * v / (2 * a)
    spur_m = min(max(spur_m, 0.0), max(route_m, 0.0))
    vs = min(v, SPUR_MPS)
    n_spurs = min(max(int(n_spurs), 1 if spur_m > 0 else 0), n_stops) if spur_m > 0 else 0
    spur_s = (spur_m / vs - spur_m / v + n_spurs * (2 * (v - vs) ** 2 / (2 * a * v) - 2 * (v - vs) / (2 * a))
              if spur_m > 0 else 0.0)
    # exc_s: the drone's out-and-back to sites off the road (excursions_of): film time on top of the route's
    flight_s = max(route_m, 0.0) / v + ramps_s + spur_s + n_stops * STOP_HOLD_S + TITLE_END_S + max(0.0, float(exc_s))
    flight_min = round(flight_s / 60.0, 1)
    km = max(route_m, 0.0) / 1000.0
    samples_per_km = 1000.0 / max(PLAN_SAMPLE_M, v * PLAN_SAMPLE_S)
    plan_s = km * (PLAN_FIXED_S_PER_KM + ck["fps"] * 1000.0 / v * PLAN_S_PER_FRAME
                   + samples_per_km * PLAN_S_PER_SAMPLE[ck["mode"]])
    plan_min = round(plan_s / 60.0, 1)
    film_s = flight_min * 60.0
    if use_backend == "cesium":
        ce = cesium_render.estimate_cesium_render(flight_s)
        from . import esrender
        es = esrender.preview(flight_s, ce)   # None unless JE_DRONE_FALLBACK=earthstudio and the 3D Tiles month cannot carry it
        if es:
            film_gb = round(ce["frames"] * CESIUM_KB_PER_FRAME / 1e6, 2)
            speeds_gb, speeds_min = speed_films_estimate(flight_s, n_stops, v, ce["fps"], kb_per_frame=CESIUM_SPEED_KB_PER_FRAME)
            export_min = round(film_s * EXPORT_S_PER_FILM_S * ce["fps"] / 60.0 / 60.0, 1)
            package_upload_min = round(film_gb * 1000.0 / PACKAGE_UPLOAD_MB_S / 60.0, 1)
            note = (f"{es['note']}: {flight_min:g} min of film at {ce['fps']} fps in {es['parts']} Cloud Render part(s) of at most "
                    f"{es['dailyFrames']:,} frames ({es['why']}); free, but it needs his Google sign-in in the Earth Studio window; "
                    f"planning about {plan_min:g} min; packaging about {export_min:g} min and uploading {film_gb:g} GB in "
                    f"{package_upload_min:g} min")
            return {"flightMin": flight_min, "flightSec": round(flight_s, 1), "usd": 0.0, "ratePerHourUsd": 0.0,
                    "backend": "earthstudio", "renderMin": 0.0, "waitDays": es["days"], "longWait": es["longWait"],
                    "dailyFrames": es["dailyFrames"], "filmMinPerDay": es["filmMinPerDay"], "parts": es["parts"],
                    "sessions": 0, "frames": ce["frames"], "cruiseMps": v, "accelMps2": a, "fps": ce["fps"], "mode": ck["mode"],
                    "planMin": plan_min, "uploadMin": 0.0, "uploadGb": 0.0, "uploadMinWithoutSplitting": 0.0,
                    "recordingProfile": "earthstudio", "cutMin": 0.0, "exportMin": export_min, "filmGb": film_gb,
                    "speedFilmsGb": speeds_gb, "speedFilmsMin": speeds_min, "packageUploadMin": package_upload_min,
                    "waitNote": es["note"], "note": note}
        left_note ="" if ce.get("monthLeft") is None else ", " + str(ce["monthLeft"]) + " left under our stop this month"
        per_frame = ce["fps"] / 60.0
        export_min = round(film_s * EXPORT_S_PER_FILM_S * per_frame / 60.0, 1)
        film_gb = round(ce["frames"] * CESIUM_KB_PER_FRAME / 1e6, 2)
        speeds_gb, speeds_min = speed_films_estimate(flight_s, n_stops, v, ce["fps"], kb_per_frame=CESIUM_SPEED_KB_PER_FRAME)
        package_upload_min = round(film_gb * 1000.0 / PACKAGE_UPLOAD_MB_S / 60.0, 1)
        note = (f"local CesiumJS 3D Tiles render at {v:g} m/s ({ck['mode']}{'' if ck['from'].startswith('the ') else ', as asked'}), "
                f"{flight_min:g} min of film at {ce['fps']} fps (~{ce['renderMin']:g} min on this PC, "
                f"~{ce['sessions']} Google 3D Tiles session{'' if ce['sessions'] == 1 else 's'} of the {cesium_render.FREE_SESSIONS_PER_MONTH:,}/mo free ones{left_note}, $0 AirGPU); "
                f"planning about {plan_min:g} min; packaging about {export_min:g} min and uploading {film_gb:g} GB in {package_upload_min:g} min")
        return {"flightMin": flight_min, "flightSec": round(flight_s, 1), "usd": 0.0, "ratePerHourUsd": 0.0,
                "backend": "cesium", "renderMin": ce["renderMin"], "sessions": ce["sessions"], "frames": ce["frames"],
                "cruiseMps": v, "accelMps2": a, "fps": ce["fps"], "mode": ck["mode"], "planMin": plan_min,
                "uploadMin": 0.0, "uploadGb": 0.0, "uploadMinWithoutSplitting": 0.0,
                "recordingProfile": "cesium", "cutMin": 0.0, "exportMin": export_min, "filmGb": film_gb,
                "speedFilmsGb": speeds_gb, "speedFilmsMin": speeds_min,
                "packageUploadMin": package_upload_min, "note": note}
    note = (f"the chase path flies at {v:g} m/s ({ck['mode']}{'' if ck['from'].startswith('the ') else ', as asked'}), "
            f"{flight_min / 60.0:.1f} h of flying for {route_m / 1000.0:.1f} km in real time counting about {STOP_HOLD_S:g} s "
            f"at each stop, filmed at {ck['fps']} fps, with about {DRONE_SETUP_MIN:g} min to set up; ")
    note += (f"${AIRGPU_USD_PER_HOUR:.2f}/h is a placeholder rate (no AirGPU price is recorded in the code or docs)"
             if AIRGPU_PLACEHOLDER else f"${AIRGPU_USD_PER_HOUR:.2f}/h from JE_AIRGPU_USD_PER_HOUR")
    rec_min = flight_min + RECORD_LEAD_MIN
    profile = RECORD_PROFILE if RECORD_PROFILE in RECORD_MB_PER_MIN else "today"
    mb_min = RECORD_MB_PER_MIN[profile]
    upload_gb = mb_min * rec_min / 1000.0
    upload_all_min = round(upload_gb * 1000.0 / UPLOAD_MB_S / 60.0, 1)  # the whole recording after landing
    if profile == "crop":  # split: each piece goes up during the flight; the last one is left after landing
        upload_min = round(min(rec_min, SEGMENT_MIN) * mb_min / UPLOAD_MB_S / 60.0 + 1.0, 1)
    else:
        upload_min = upload_all_min
    # The PC's work on the film once it is home (measured: the Kardamyli ride).
    per_frame = ck["fps"] / 60.0
    cut_min = round(film_s * CUT_S_PER_FILM_S * per_frame / 60.0, 1)
    export_min = round(film_s * EXPORT_S_PER_FILM_S * per_frame / 60.0, 1)
    film_gb = round(flight_min * FILM_MB_PER_MIN * per_frame / 1000.0, 2)
    speeds_gb, speeds_min = speed_films_estimate(flight_s, n_stops, v, ck["fps"])
    package_upload_min = round(film_gb * 1000.0 / PACKAGE_UPLOAD_MB_S / 60.0, 1)
    note += (f"; planning on the PC about {plan_min:g} min; the recording is about {upload_gb:.1f} GB "
             + (f"({RECORD_MBPS:g} Mb/s crop, uploaded while it flies, about {upload_min:g} min after landing)"
                if profile == "crop" else f"(as OBS records today), about {upload_min:g} min of upload after landing")
             + f"; then on the PC about {cut_min:g} min to cut the film and {export_min:g} min to package it, "
               f"and {package_upload_min:g} min to upload its {film_gb:g} GB")
    hours = (flight_min + DRONE_SETUP_MIN + upload_min) / 60.0
    return {"flightMin": flight_min, "flightSec": round(flight_s, 1), "usd": round(hours * AIRGPU_USD_PER_HOUR, 2), "ratePerHourUsd": AIRGPU_USD_PER_HOUR,
            "cruiseMps": v, "accelMps2": a, "fps": ck["fps"], "mode": ck["mode"], "planMin": plan_min,
            "uploadMin": upload_min, "uploadGb": round(upload_gb, 1), "uploadMinWithoutSplitting": upload_all_min,
            "recordingProfile": profile, "cutMin": cut_min, "exportMin": export_min, "filmGb": film_gb,
            "speedFilmsGb": speeds_gb, "speedFilmsMin": speeds_min,
            "packageUploadMin": package_upload_min, "note": note}


def drone_estimate(route_m: float, n_stops: int, mode: str = "walk", cruise: float | None = None,
                   spur_m: float = 0.0, n_spurs: int = 0, backend: str | None = None, exc_s: float = 0.0,
                   n_exc: int = 0) -> dict:
    """_drone_estimate with the excursions named in its answer: excursionS (film seconds they add) and excursions."""
    d = _drone_estimate(route_m, n_stops, mode, cruise, spur_m, n_spurs, backend, exc_s, n_exc)
    if exc_s and exc_s > 0:
        d["excursionS"], d["excursions"] = round(float(exc_s), 1), int(n_exc)
        d["note"] = (f"{d['note']}; includes {int(n_exc)} out-and-back flight(s) to sites off the road, "
                     f"{float(exc_s) / 60.0:.1f} min of film")
    return d


def drone_parts(d: dict) -> dict:
    """The drone stage's wall time in minutes, by part: planning on the PC, the set-up and flight and the recording's
    upload on AirGPU (or local CesiumJS render), and the film's cut, packaging and upload on the PC."""
    if d.get("backend") in ("cesium", "earthstudio"):   # Earth Studio's days of waiting are in waitDays, not in these minutes
        return {"plan": d["planMin"], "setup": 0.0, "flight": d.get("renderMin", d["flightMin"]),
                "recordingUpload": 0.0, "cut": 0.0, "export": d["exportMin"], "packageUpload": d["packageUploadMin"]}
    return {"plan": d["planMin"], "setup": DRONE_SETUP_MIN, "flight": d["flightMin"], "recordingUpload": d["uploadMin"],
            "cut": d["cutMin"], "export": d["exportMin"], "packageUpload": d["packageUploadMin"]}


def cruise_choices(route_m: float, n_stops: int, mode: str = "walk", spur_m: float = 0.0, n_spurs: int = 0,
                   exc_s: float = 0.0, n_exc: int = 0) -> list[dict]:
    """[{cruiseMps, accelMps2, flightMin, planMin, uploadMin, usd, default}] for each speed the review offers: the
    tour's own pace (pace_for, the default) and the mode's other choices."""
    from .timeline import DRONE_CRUISE_CHOICES, drone_clock
    m = drone_clock(mode)["mode"]
    pace = pace_for(route_m, n_stops, spur_m, n_spurs, m)
    out = []
    for v in sorted({pace, *DRONE_CRUISE_CHOICES[m]}):
        d = drone_estimate(route_m, n_stops, m, v, spur_m, n_spurs, exc_s=exc_s, n_exc=n_exc)
        out.append({"cruiseMps": v, "accelMps2": d["accelMps2"], "flightMin": d["flightMin"], "planMin": d["planMin"],
                    "uploadMin": d["uploadMin"], "usd": d["usd"], "default": v == pace})
    return out


def review(route_m: float, n_stops: int, mode: str = "walk", used: int | None = None, stop_at: int | None = None,
           today: str | None = None, pools: dict | None = None, drone_cruise: float | None = None,
           mapillary: dict | None = None, spur_m: float = 0.0, n_spurs: int = 0, exc_s: float = 0.0,
           n_exc: int = 0) -> dict:
    """The contract's `review` for a route of route_m metres with n_stops stops. used/stop_at default to this
    month's loads and the capture guard (engine/budget.py); pools to engine/svpools.allowance() (the tiles and static
    ledgers). Each Street View choice says which pools it would draw on, in the owner's order (dynamic, then tiles,
    then static): sources [{pool, panos}] (tiles also `days`: its daily stop spreads a large share over days), and
    withinFree is true when the three together cover it this month. The third choice, "stops", is the drone-led
    tour (stops_panos; requiresDrone; mapillary: mapillary_status(), or as given). spur_m and n_spurs: the route's
    foot spurs (spurs_of), which the drone rides at walking pace (drone_estimate)."""
    from . import svpools as SP
    if used is None or stop_at is None:
        from .budget import STOP_AT, month_to_date
        used = month_to_date()["loads"] if used is None else used
        stop_at = STOP_AT if stop_at is None else stop_at
    pools = pools or SP.allowance(int(used), int(stop_at))
    free_left = max(0, int(stop_at) - int(used))
    free_panos = sum(int(pools[p]["freePanos"]) for p in SP.ORDER)
    opts = []
    for key, sp in (("full", SPACING_FULL_M), ("sparse", sparse_spacing(route_m, n_stops, free_panos)), ("stops", None)):
        n = panos_at(route_m, sp, n_stops) if sp else stops_panos(n_stops)
        steps, left = SP.plan(n, pools)
        for st in steps:
            if st["pool"] == "tiles" and pools["tiles"].get("dayStop"):
                st["days"] = int(math.ceil(st["panos"] / max(1, pools["tiles"]["dayStop"] // SP.PER_PANO["tiles"])))
        dyn = next((st["panos"] for st in steps if st["pool"] == "dynamic"), 0)
        opts.append({"key": key, "spacingM": sp, "panos": n, "newLoads": n, "withinFree": left == 0,
                     "overUsd": over_usd(int(used), dyn + left), "sources": steps, "beyondPools": left})
    full, sparse, stops = opts
    stops.update(requiresDrone=True, mapillary=mapillary if mapillary is not None else mapillary_status())
    clips = max(0, full["panos"] - 1)
    drone = drone_estimate(route_m, n_stops, mode, drone_cruise, spur_m, n_spurs, exc_s=exc_s, n_exc=n_exc)
    drone["cruiseChoices"] = cruise_choices(route_m, n_stops, mode, spur_m, n_spurs, exc_s, n_exc)
    if spur_m > 0:
        drone["spurM"], drone["spurs"] = round(spur_m, 1), int(n_spurs)
    if drone.get("backend") == "cesium" and drone.get("frames"):
        # The per-tour "accelerate" choice (engine/cloudrender.py): the free local estimate and what a rented Google Cloud Spot GPU
        # would add, from the cached quota and price (the Review calls no Google API). Never raises: the film does not need it.
        try:
            from . import cloudrender
            drone["accelerate"] = cloudrender.review_fields(int(drone["frames"]), cloudrender.load_info())
        except Exception as e:  # noqa: BLE001
            drone["accelerate"] = {"available": False, "why": f"unavailable ({type(e).__name__})", "options": []}

    def minutes(o):
        per = {st["pool"]: st["panos"] for st in o["sources"]}
        s_ = sum(n * POOL_S[p] for p, n in per.items()) + o["beyondPools"] * POOL_S["dynamic"]
        return int(math.ceil((s_ + o["panos"] * (EXPORT_S + UPLOAD_S_PANO)) / 60.0))
    return {
        "routeM": round(float(route_m), 1), "rough": True,
        "allowance": {"used": int(used), "freeLeft": free_left, "stopAt": int(stop_at), "resetsOn": next_month_first(today),
                      "pools": pools, "freePanos": free_panos},
        "streetview": opts,
        "clips": {"count": clips, "usd": round(clips * CLIP_USD, 2), "onlyWith": ["full"]},
        "drone": drone,
        "timeMin": {"full": minutes(full), "sparse": minutes(sparse), "stops": minutes(stops),
                    "clipsExtra": int(math.ceil(clips * CLIP_S / 60.0)),
                    "droneExtra": int(math.ceil(sum(drone_parts(drone).values()))),
                    "droneParts": drone_parts(drone)},
    }


def option(review_doc: dict | None, key: str) -> dict | None:
    """One streetview option of a review ({key, spacingM, ...}), or None."""
    return next((o for o in (review_doc or {}).get("streetview") or [] if o.get("key") == key), None)


def options_of(job: dict) -> dict:
    """The request's options, filled with the full tour's defaults (a Go without options is a full tour)."""
    o = job.get("options") if isinstance(job.get("options"), dict) else {}
    sv = o.get("streetview") if o.get("streetview") in ("full", "sparse", "stops") else "full"
    cr = o.get("droneCruiseMps")
    cr = float(cr) if isinstance(cr, (int, float)) and not isinstance(cr, bool) else None
    # A drone-led tour ("stops") has no clips and needs its drone (the runner refuses a Go without it).
    return {"streetview": sv, "clips": bool(o.get("clips", True)) and sv == "full",
            "drone": True if sv == "stops" else bool(o.get("drone", True)), "droneCruiseMps": cr}
