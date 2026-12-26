"""MSFS bird's-eye camera path: the journey's Rail, timeline and narration as a camera track.

    .venv\\Scripts\\python -m engine render <package> --export msfs [--height 120] [--msfs-pitch -30]
        [--cruise 3] [--export-fps 30]
    .venv\\Scripts\\python -m engine render <package> --export msfs-chase [--height-agl 90] [--pitch -40]
    .venv\\Scripts\\python -m engine render <package> --export msfs-ladder

Writes into data/journeys/<slug>/:

    camera-msfs.json   the contract the MSFS pipeline (godseye side) reads; schema in
                       docs/HANDBOOK.md, "MSFS camera path"
    camera-msfs.csv    the same samples, one row each
    narration.m4a      the journey's narration and ambient bed on the same clock (AAC 48 kHz stereo,
                       128 kbps; the MP4 edit list removes the encoder delay, so t = 0 lines up)
    <slug>.studio.json the Earth Studio export of the Rail (engine/studio.py), kept alongside

The timeline is the street timeline (engine/timeline.py) with the package's stops,
dwells and narration lengths, at the given cruise speed (default 3 m/s, the 1x
walk). The camera flies HEIGHT_M above the Rail's ground, faces the direction of
travel pitched PITCH_DEG down, turns onto each stop with the timeline's gaze, and
through the dwell tilts down toward the stop's look-at point (at most 70 degrees;
the tilt is smoothed and limited to 15 degrees a second).
Heights: groundMslM is the Rail's groundM (SRTM, metres above the EGM96 geoid,
about MSL); altMslM = groundMslM + altAglM; altEllipsoidM adds the Rail's geoid
offset.
"""
from __future__ import annotations

import bisect
import csv
import json
import math
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from . import timeline as TL

ROOT = Path(__file__).resolve().parents[1]
HEIGHT_M = 120.0
PITCH_DEG = -30.0
PITCH_MIN, PITCH_MAX = -70.0, -5.0  # a dwell looks down at most 70 degrees (directly over a stop it would be 90)
PITCH_TAU_S = 1.5        # zero-phase smoothing of the pitch...
PITCH_MAX_DPS = 15.0     # ...and a tilt-rate limit
FORMAT = "journey-camera-msfs/1"


def _ground(samples, s):
    xs = [p["s"] for p in samples]
    k = min(len(samples) - 1, max(1, bisect.bisect_left(xs, s)))
    a, b = samples[k - 1], samples[k]
    f = 0.0 if b["s"] == a["s"] else min(1.0, max(0.0, (s - a["s"]) / (b["s"] - a["s"])))
    return a["groundM"] + f * (b["groundM"] - a["groundM"])


def _dist_m(lat1, lon1, lat2, lon2):
    k = math.cos(math.radians((lat1 + lat2) / 2))
    return math.hypot(math.radians(lon2 - lon1) * 6371008.8 * k, math.radians(lat2 - lat1) * 6371008.8)


def _smooth_pitch(rows, fps):
    """Forward-backward exponential smoothing, then a rate limit, in place (as timeline._smooth_gaze)."""
    y = [r["pitchDeg"] for r in rows]
    a = 1.0 - math.exp(-1.0 / (PITCH_TAU_S * fps))
    for i in range(1, len(y)):
        y[i] = y[i - 1] + a * (y[i] - y[i - 1])
    for i in range(len(y) - 2, -1, -1):
        y[i] = y[i + 1] + a * (y[i] - y[i + 1])
    step = PITCH_MAX_DPS / fps
    for i in range(1, len(y)):
        y[i] = y[i - 1] + max(-step, min(step, y[i] - y[i - 1]))
    for r, v in zip(rows, y):
        r["pitchDeg"] = round(v, 2)


def tour_credits_of(pkg: dict) -> list[str]:
    """The tour's own credits (engine/webexport.tour_credits): no longer Explore Baltimore Heritage on every tour."""
    from .webexport import tour_credits
    return tour_credits(pkg)


def export(name: str, *, height: float = HEIGHT_M, pitch: float = PITCH_DEG, cruise: float = TL.CRUISE_MPS,
           dwell: float = TL.DWELL_S, fps: int = 30, audio: bool = True, accel: float | None = None) -> dict:
    """accel: the timeline's speed-up and slow-in rate in m/s^2, else timeline.ACCEL (a tour's drone clock passes
    timeline.drone_accel(cruise): engine/tourgen.py)."""
    from . import audio as AU
    from .package import PACKAGES
    from .publish import JOURNEYS
    from .render import Panos
    from .studio import synthetic_export
    pdir = PACKAGES / name
    pkg = json.loads((pdir / "package.json").read_text(encoding="utf-8"))
    rail = pkg["rail"]
    panos = Panos(pkg, pdir, None)
    narr = AU.narrate_stops(rail) if audio else {}
    # A drone-led package has panoramas only at its stops: its clock comes from the route (timeline.build
    # route_clock), never from hopping the gaps between those panoramas.
    route_clock = pkg.get("layout") == "drone-led"
    tl = TL.build(rail, panos.s, fps=fps, cruise=cruise, dwell=dwell, pano_ids=panos.ids,
                  narration_s={i: n["seconds"] for i, n in narr.items()}, accel=accel, route_clock=route_clock)
    idx = TL._RailIndex(rail["samples"])
    geoid = (rail.get("heightDatum") or {}).get("geoidOffsetM", 0.0)
    rows = []
    has_exc = any(f.exc for f in tl.frames)
    for f in tl.frames:
        here = idx.at(f.s)
        if f.aim_lat is not None:   # the drone is on its excursion: lat/lon is where it aims (s stays the road point's)
            here = {**here, "lat": f.aim_lat, "lon": f.aim_lon}
        ground = _ground(rail["samples"], f.s)
        # Target pitch: the cruise pitch, or during a dwell the angle down to the stop's look-at point.
        # The series is smoothed and rate-limited below, which makes the tilt in and out.
        p = pitch
        if f.phase == "dwell" and f.stop is not None:
            st = tl.stops[f.stop]
            d = max(1.0, _dist_m(here["lat"], here["lon"], st.lat, st.lon))
            p = max(PITCH_MIN, min(PITCH_MAX, -math.degrees(math.atan2(height, d))))
        rows.append({"t": round(f.t, 3), "s": round(f.s, 2), "lat": round(here["lat"], 7), "lon": round(here["lon"], 7),
                     "altMslM": round(ground + height, 2), "altAglM": height, "groundMslM": round(ground, 2),
                     "altEllipsoidM": round(ground + height + geoid, 2), "headingDeg": round(f.gaze_yaw % 360.0, 2),
                     "pitchDeg": round(p, 2), "rollDeg": 0.0, "speedMps": round(f.v, 3), "phase": f.phase,
                     "stop": f.stop, **({"exc": f.exc or ""} if has_exc else {})})
    _smooth_pitch(rows, fps)
    stop_ev = {e["stop"]: e for e in tl.events if e["type"] == "stop"}
    dwells = []
    for st in tl.stops:
        e = stop_ev.get(st.i, {})
        here = idx.at(st.s)
        src = sorted(rail.get("stops", []), key=lambda x: x["s"])[st.i]
        dwells.append({"stop": st.i, "title": st.title, "s": round(st.s, 2), "lat": round(here["lat"], 7),
                       "lon": round(here["lon"], 7), "t0": round(e.get("t0", 0.0), 3), "t1": round(e.get("t1", 0.0), 3),
                       "holdS": round(st.dwell_s, 2), "lookAt": {"lat": st.lat, "lon": st.lon},
                       "narration": {"t0": round(e["narrationT0"], 3) if e.get("narrationT0") is not None else None,
                                     "seconds": round(st.narration_s, 2), "text": narr.get(st.i, {}).get("text")},
                       "source": src.get("source"), "sourceUrl": src.get("sourceUrl"),
                       "streetViewDwellPano": st.dwell_pano_id, "unfilmedByStreetView": st.unfilmed,
                       **({"excursion": {k: (round(v, 3) if isinstance(v, float) else v) for k, v in st.excursion.items()}}
                          if st.excursion else {})})
    out = JOURNEYS / rail["slug"]
    out.mkdir(parents=True, exist_ok=True)
    doc = {
        "format": FORMAT, "createdAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "route": {"title": rail["title"], "slug": rail["slug"], "lengthM": rail["samples"][-1]["s"]},
        "clock": {"fps": fps, "frames": len(rows), "durationS": round(tl.duration_s, 3),
                  "events": [{k: (round(v, 3) if isinstance(v, float) else v) for k, v in e.items()} for e in tl.events]},
        "camera": {"heightAglM": height, "cruisePitchDeg": pitch, "cruiseMps": cruise, "dwellMinS": dwell,
                   "accelMps2": accel or TL.ACCEL,
                   "timeline": {"rule": "route" if route_clock else "panoramas", "version": TL.TIMELINE_RULE_VERSION,
                                "gapMaxFactor": TL.GAP_MAX_FACTOR,
                                **({"excursions": {"mps": TL.EXCURSION_MPS, "minM": TL.EXCURSION_MIN_M,
                                                   "easeS": TL.EXCURSION_EASE_S, "riseM": TL.EXCURSION_RISE_M,
                                                   "stops": [d["stop"] for d in dwells if d.get("excursion")]}}
                                   if has_exc else {})},
                   "headingRule": "timeline gaze: smoothed direction of travel, turning onto each stop",
                   "pitchRule": "cruise pitch, tilting to centre the stop's look-at point through approach, dwell and departure"},
        "datum": {"groundMslM": "Rail groundM: GraphHopper SRTM 3 arc-second, metres above the EGM96 geoid (about MSL)",
                  "altMslM": "groundMslM + altAglM", "altEllipsoidM": f"altMslM + geoid offset {geoid} m (WGS84 ellipsoid)",
                  "heading": "degrees true, clockwise from north", "pitch": "degrees, negative looks down"},
        "dwells": dwells,
        "narrationAudio": "narration.m4a" if audio else None,
        "earthStudio": f"{rail['slug']}.studio.json",
        "attribution": [*tour_credits_of(pkg), "Narration: Windows SAPI voice"],
        "samples": rows,
    }
    (out / "camera-msfs.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    with open(out / "camera-msfs.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    if audio:
        import subprocess
        from .bake360 import ffmpeg_exe
        wav = out / "narration.tmp.wav"
        AU.mix(tl, narr, wav)
        subprocess.run([ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(wav), "-c:a", "aac", "-b:a", "128k",
                        "-ar", "48000", "-ac", "2", str(out / "narration.m4a")], check=True)
        wav.unlink()
        (out / "narration.wav").unlink(missing_ok=True)  # the format before Oct 30, 2026
    (out / f"{rail['slug']}.studio.json").write_text(json.dumps(synthetic_export(rail)), encoding="utf-8")
    return {"folder": out.as_posix(), "frames": len(rows), "durationS": round(tl.duration_s, 1), "dwells": len(dwells),
            "files": sorted(x.name for x in out.iterdir() if x.name.startswith(("camera-msfs", "narration.m4a")) or
                            x.name.endswith(".studio.json"))}


# --- chase camera (Nov 2026) ----------------------------------------------------------------------
# An oblique bird's-eye that trails the tourer: the camera sits behind the tourer along its smoothed
# direction of travel, CHASE_HEIGHT_M above the tourer's ground, and looks down CHASE_PITCH_DEG at the
# tourer's ground point, so the tourer is at the frame's centre by construction with the street ahead
# in view. Never straight down: the pitch is held to CHASE_PITCH_RANGE. Same clock, stops, dwells and
# narration as the 1x timeline (camera-msfs.json), and each row's s is the tourer's, so the v-tour
# player syncs a chase film with no change.

CHASE_HEIGHT_M = 90.0
CHASE_PITCH_DEG = -40.0
CHASE_PITCH_RANGE = (-50.0, -25.0)
CHASE_HEADING_TAU_S = 2.0      # zero-phase smoothing of the chase heading...
CHASE_HEADING_MAX_DPS = 20.0   # ...and a turn-rate limit, so corners swing gently
CHASE_FORMAT = "journey-camera-msfs-chase/1"
LADDER = {"s": (1100.0, 1200.0), "heights": (60.0, 90.0, 120.0), "pitches": (-30.0, -45.0), "passS": 15.0, "holdS": 2.0}
R_EARTH = 6371008.8


def check_pitch(pitch: float, lo: float = CHASE_PITCH_RANGE[0], hi: float = CHASE_PITCH_RANGE[1]) -> float:
    if not lo <= pitch <= hi:
        raise ValueError(f"chase pitch {pitch} deg is outside {lo}..{hi} (oblique only, never steeper)")
    return pitch


def trail_m(height: float, pitch: float) -> float:
    """Horizontal distance from the camera back to the tourer for a camera height above the tourer's
    ground and a downward pitch aimed at its ground point."""
    return height / math.tan(math.radians(-pitch))


def offset_latlon(lat: float, lon: float, heading_deg: float, dist_m: float) -> tuple[float, float]:
    """(lat, lon) dist_m metres from (lat, lon) along compass heading_deg (local flat earth)."""
    h = math.radians(heading_deg)
    dn = dist_m * math.cos(h)
    de = dist_m * math.sin(h)
    return (lat + math.degrees(dn / R_EARTH),
            lon + math.degrees(de / (R_EARTH * math.cos(math.radians(lat)))))


def bearing_deg(lat1, lon1, lat2, lon2) -> float:
    k = math.cos(math.radians((lat1 + lat2) / 2))
    return math.degrees(math.atan2(math.radians(lon2 - lon1) * k, math.radians(lat2 - lat1))) % 360.0


def smooth_heading(headings: list[float], fps: float, tau: float = CHASE_HEADING_TAU_S,
                   max_dps: float = CHASE_HEADING_MAX_DPS) -> list[float]:
    """Unwrap, forward-backward exponential smoothing over tau seconds, then a turn-rate limit."""
    if not headings:
        return []
    y = [headings[0]]
    for h in headings[1:]:
        d = ((h - y[-1] + 540.0) % 360.0) - 180.0
        y.append(y[-1] + d)
    a = 1.0 - math.exp(-1.0 / (tau * fps))
    for i in range(1, len(y)):
        y[i] = y[i - 1] + a * (y[i] - y[i - 1])
    for i in range(len(y) - 2, -1, -1):
        y[i] = y[i + 1] + a * (y[i] - y[i + 1])
    step = max_dps / fps
    for i in range(1, len(y)):
        y[i] = y[i - 1] + max(-step, min(step, y[i] - y[i - 1]))
    return [v % 360.0 for v in y]


def chase_rows(track: list[dict], *, height: float = CHASE_HEIGHT_M, pitch: float = CHASE_PITCH_DEG, fps: float = 30,
               geoid: float = 0.0, smooth: bool = True) -> list[dict]:
    """Camera rows for a tourer track: dicts with t, s, lat, lon, ground (MSL), heading (where the camera
    should look along: travel, or the stop at a dwell), and optionally phase, stop, v, pass. The camera
    trails trail_m(height, pitch) behind along the smoothed heading, height above the tourer's ground,
    looking at the tourer's ground point."""
    check_pitch(pitch)
    d = trail_m(height, pitch)
    heads = smooth_heading([r["heading"] for r in track], fps) if smooth else [r["heading"] % 360.0 for r in track]
    rows = []
    for r, h in zip(track, heads):
        clat, clon = offset_latlon(r["lat"], r["lon"], h + 180.0, d)
        alt = r["ground"] + height
        row = {"t": round(r["t"], 3), "s": round(r["s"], 2), "lat": round(clat, 7), "lon": round(clon, 7),
               "altMslM": round(alt, 2), "altAglM": round(height, 2), "groundMslM": round(r["ground"], 2),
               "altEllipsoidM": round(alt + geoid, 2), "headingDeg": round(bearing_deg(clat, clon, r["lat"], r["lon"]), 2),
               "pitchDeg": round(-math.degrees(math.atan2(height, d)), 2), "rollDeg": 0.0,
               "speedMps": round(r.get("v", 0.0), 3), "phase": r.get("phase", "cruise"), "stop": r.get("stop"),
               "targetLat": round(r["lat"], 7), "targetLon": round(r["lon"], 7), "trailM": round(d, 2)}
        if "pass" in r:
            row["pass"] = r["pass"]
        rows.append(row)
    return rows


def _write_doc(out: Path, stem: str, doc: dict, rows: list[dict]) -> list[str]:
    # The samples streamed a row at a time (one JSON document still): json.dumps of a 360k-row doc built a 120 MB
    # string first (the LA drone export, 2026-11-23).
    with open(out / f"{stem}.json", "w", encoding="utf-8") as fh:
        head = json.dumps({k: v for k, v in doc.items() if k != "samples"}, ensure_ascii=False)
        fh.write(head[:-1] + (", " if len(head) > 2 else "") + '"samples": [')
        for k, r in enumerate(rows):
            fh.write(("," if k else "") + json.dumps(r, ensure_ascii=False))
        fh.write("]}")
    with open(out / f"{stem}.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    return [f"{stem}.json", f"{stem}.csv"]


class FrameRow:
    """One frame of a FrameTable, read like the dict it replaces (row["lat"], row.get("v", 0.0))."""
    __slots__ = ("_t", "_i")

    def __init__(self, table: "FrameTable", i: int):
        self._t, self._i = table, i

    def __getitem__(self, key):
        return self._t.value(key, self._i)

    def get(self, key, default=None):
        return self._t.value(key, self._i) if key in self._t.cols else default

    def __contains__(self, key):
        return key in self._t.cols

    def keys(self):
        return list(self._t.cols)


class FrameTable:
    """A track as columns (numpy for numbers, lists for phase and stop) rather than a dict a frame: a 360k-frame
    route's track was ~250 MB of dicts (the LA drone export, 2026-11-23). Indexing gives a FrameRow; it is read only."""
    NUMERIC = ("t", "s", "lat", "lon", "ground", "heading", "v")

    def __init__(self, cols: dict):
        self.cols = cols
        self.n = len(cols["t"])

    def value(self, key, i):
        c = self.cols[key]
        return float(c[i]) if isinstance(c, np.ndarray) else c[i]

    def __len__(self):
        return self.n

    def __getitem__(self, i):
        if isinstance(i, slice):
            return [FrameRow(self, k) for k in range(*i.indices(self.n))]
        if i < 0:
            i += self.n
        if not 0 <= i < self.n:
            raise IndexError(i)
        return FrameRow(self, i)

    def __iter__(self):
        return (FrameRow(self, k) for k in range(self.n))

    def column(self, key) -> np.ndarray:
        return np.asarray(self.cols[key], float)


def chase_track_from_msfs(doc: dict) -> FrameTable:
    """The tourer track of an existing camera-msfs.json: its 1x camera flies over the tourer, so each
    sample's lat/lon/groundMslM is the tourer's, headingDeg its gaze (travel, turning onto each stop),
    with the same t, s, phase and stop. A chase path built from it has exactly that film's clock. A FrameTable:
    the rows read like dicts (t, s, lat, lon, ground, heading, phase, stop, v)."""
    S = doc["samples"]
    num = {"t": "t", "s": "s", "lat": "lat", "lon": "lon", "ground": "groundMslM", "heading": "headingDeg"}
    cols = {k: np.fromiter((float(r[src]) for r in S), float, len(S)) for k, src in num.items()}
    cols["v"] = np.fromiter((float(r.get("speedMps", 0.0) or 0.0) for r in S), float, len(S))
    cols["phase"] = [r["phase"] for r in S]
    cols["stop"] = [r.get("stop") for r in S]
    if any(r.get("exc") for r in S):   # a clock with the drone's excursions (engine/timeline.py): "", out, hold, back
        cols["exc"] = [r.get("exc") or "" for r in S]
    return FrameTable(cols)


def export_chase(name: str, *, height: float = CHASE_HEIGHT_M, pitch: float = CHASE_PITCH_DEG, cruise: float = TL.CRUISE_MPS,
                 dwell: float = TL.DWELL_S, fps: int = 30) -> dict:
    """camera-msfs-chase.json / .csv: the chase camera on the journey's 1x clock. Built from the
    journey's camera-msfs.json when there is one (so the frames, dwells and narration.m4a line up
    exactly with the bird's-eye film already flown), else from the timeline as export() builds it."""
    from .package import PACKAGES
    from .publish import JOURNEYS
    check_pitch(pitch)
    pdir = PACKAGES / name
    pkg = json.loads((pdir / "package.json").read_text(encoding="utf-8"))
    rail = pkg["rail"]
    geoid = (rail.get("heightDatum") or {}).get("geoidOffsetM", 0.0)
    out = JOURNEYS / rail["slug"]
    out.mkdir(parents=True, exist_ok=True)
    src = out / "camera-msfs.json"
    if src.exists():
        base = json.loads(src.read_text(encoding="utf-8"))
        track = chase_track_from_msfs(base)
        fps = base["clock"]["fps"]
        clock = {**{k: v for k, v in base["clock"].items()}, "sameAs": "camera-msfs.json (built from its samples)"}
        dwells = base.get("dwells")
    else:
        from . import audio as AU
        from .render import Panos
        panos = Panos(pkg, pdir, None)
        narr = AU.narrate_stops(rail)
        tl = TL.build(rail, panos.s, fps=fps, cruise=cruise, dwell=dwell, pano_ids=panos.ids,
                      narration_s={i: n["seconds"] for i, n in narr.items()})
        idx = TL._RailIndex(rail["samples"])
        track = []
        for f in tl.frames:
            here = idx.at(f.s)
            track.append({"t": f.t, "s": f.s, "lat": here["lat"], "lon": here["lon"], "ground": _ground(rail["samples"], f.s),
                          "heading": f.gaze_yaw, "phase": f.phase, "stop": f.stop, "v": f.v})
        clock = {"fps": fps, "frames": len(track), "durationS": round(tl.duration_s, 3), "sameAs": "the 1x timeline",
                 "events": [{k: (round(v, 3) if isinstance(v, float) else v) for k, v in e.items()} for e in tl.events]}
        dwells = None
    rows = chase_rows(track, height=height, pitch=pitch, fps=fps, geoid=geoid)
    doc = {"format": CHASE_FORMAT, "mode": "chase", "createdAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "route": {"title": rail["title"], "slug": rail["slug"], "lengthM": rail["samples"][-1]["s"]},
           "clock": clock,
           "camera": {"heightAglM": height, "pitchDeg": pitch, "trailM": round(trail_m(height, pitch), 2),
                      "headingRule": f"the 1x gaze (travel, turning onto each stop), smoothed over {CHASE_HEADING_TAU_S} s "
                                     f"and limited to {CHASE_HEADING_MAX_DPS} deg/s",
                      "positionRule": "trailM behind the tourer along the smoothed heading, heightAglM above the tourer's ground",
                      "aimRule": "at the tourer's ground point (targetLat, targetLon): the tourer is at the frame's centre",
                      "s": "the tourer's route position (the v-tour player syncs on it)"},
           "datum": {"groundMslM": "Rail groundM under the tourer (SRTM, about MSL)", "altMslM": "groundMslM + altAglM",
                     "altEllipsoidM": f"altMslM + geoid offset {geoid} m", "heading": "degrees true",
                     "pitch": "degrees, negative looks down"},
           "dwells": dwells,
           "narrationAudio": "narration.m4a"}
    files = _write_doc(out, "camera-msfs-chase", doc, rows)
    return {"folder": out.as_posix(), "frames": len(rows), "durationS": round(rows[-1]["t"], 1), "files": files,
            "trailM": round(trail_m(height, pitch), 1), "from": "camera-msfs.json" if src.exists() else "timeline"}


def ladder_track(rail: dict, *, s0: float = LADDER["s"][0], s1: float = LADDER["s"][1], heights=LADDER["heights"],
                 pitches=LADDER["pitches"], pass_s: float = LADDER["passS"], hold_s: float = LADDER["holdS"],
                 fps: int = 30) -> tuple[list[dict], list[dict]]:
    """Camera rows and pass labels for the height and pitch ladder: one pass per (height, pitch) over
    the block s0..s1, each holding hold_s at the block's start, then moving through it in pass_s."""
    idx = TL._RailIndex(rail["samples"])
    geoid = (rail.get("heightDatum") or {}).get("geoidOffsetM", 0.0)
    rows, passes, t = [], [], 0.0
    n_hold, n_move = int(round(hold_s * fps)), int(round(pass_s * fps))
    v = (s1 - s0) / pass_s
    for hgt in heights:
        for p in pitches:
            label = f"h{hgt:g}-p{-p:g}"
            track = []
            for k in range(n_hold + n_move + 1):
                s = s0 + max(0, k - n_hold) * (s1 - s0) / n_move
                here = idx.at(s)
                track.append({"t": t + k / fps, "s": s, "lat": here["lat"], "lon": here["lon"],
                              "ground": _ground(rail["samples"], s), "heading": here["forward"],
                              "phase": "ladder", "stop": None, "v": 0.0 if k < n_hold else v, "pass": label})
            rows += chase_rows(track, height=hgt, pitch=p, fps=fps, geoid=geoid)
            passes.append({"label": label, "heightAglM": hgt, "pitchDeg": p, "trailM": round(trail_m(hgt, p), 2),
                           "t0": round(t, 3), "t1": round(t + (n_hold + n_move) / fps, 3), "s": [s0, s1]})
            t += (n_hold + n_move + 1) / fps
    return rows, passes


def export_ladder(name: str, *, fps: int = 30, **kw) -> dict:
    """camera-msfs-ladder.json / .csv: six short passes over one block (heights 60, 90 and 120 m, each at
    pitch -30 and -45) to pick the chase height and pitch by eye. Not on the journey's clock."""
    from .package import PACKAGES
    from .publish import JOURNEYS
    pdir = PACKAGES / name
    rail = json.loads((pdir / "package.json").read_text(encoding="utf-8"))["rail"]
    rows, passes = ladder_track(rail, fps=fps, **kw)
    out = JOURNEYS / rail["slug"]
    out.mkdir(parents=True, exist_ok=True)
    doc = {"format": CHASE_FORMAT, "mode": "ladder", "createdAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "route": {"title": rail["title"], "slug": rail["slug"], "lengthM": rail["samples"][-1]["s"]},
           "clock": {"fps": fps, "frames": len(rows), "durationS": round(rows[-1]["t"], 3),
                     "note": "the passes follow one another; each starts with a hold at the block's start (a cut between passes)"},
           "passes": passes,
           "camera": {"aimRule": "chase: trailM behind and heightAglM above the tourer, looking at its ground point",
                      "headingRule": "the Rail's forward heading, smoothed"}}
    files = _write_doc(out, "camera-msfs-ladder", doc, rows)
    return {"folder": out.as_posix(), "frames": len(rows), "passes": [p["label"] for p in passes], "files": files}


# --- the godseye bridge's path file (Nov 2026) ------------------------------------------------------
# tools/msfs-renderer/bridge in godseye flies a camera path file, version 1 (CameraPath.cs,
# scripts/msfs/cameraPath.mjs): {"version": 1, "fps", "samples": [{"t", "lat", "lon", "alt_m" (above
# mean sea level), "heading_deg" (true), "pitch_deg" (positive nose up), "bank_deg", "fov_deg"}]}.
# fov_deg is the sim's vertical field of view over its whole 16:9 view (60: the chase film's
# 1360x765 crop is then 72.04 deg across; engine/chasefilm.py crop_hfov).

BRIDGE_VERSION = 1
BRIDGE_FOV_DEG = 60.0


def bridge_doc(rows: list[dict], fps: float, fov_deg: float = BRIDGE_FOV_DEG) -> dict:
    """The bridge's path file for camera rows (camera-msfs*.json samples): t, lat, lon, altMslM,
    headingDeg, pitchDeg, rollDeg. t must rise strictly, as the bridge checks."""
    samples = []
    last = -math.inf
    for r in rows:
        t = float(r["t"])
        if not t > last:
            raise ValueError(f"t {t} does not increase (after {last})")
        last = t
        samples.append({"t": t, "lat": float(r["lat"]), "lon": float(r["lon"]), "alt_m": float(r["altMslM"]),
                        "heading_deg": float(r["headingDeg"]), "pitch_deg": float(r["pitchDeg"]),
                        "bank_deg": float(r.get("rollDeg") or 0.0), "fov_deg": float(fov_deg)})
    return {"version": BRIDGE_VERSION, "fps": fps, "samples": samples}


def check_duration(seconds: float, expect_min: float | None) -> None:
    """Refuse a flight path whose duration is under half or over twice the review's estimate (tourreview
    drone_estimate flightMin): a drone-led tour's clock once hopped its whole route in 37 s against 43 min."""
    if not expect_min:
        return
    lo, hi = expect_min * 60 * 0.5, expect_min * 60 * 2.0
    if not lo <= seconds <= hi:
        raise SystemExit(f"the flight path lasts {seconds / 60:.1f} min but the estimate is {expect_min:.1f} min "
                         f"(allowed {lo / 60:.1f}-{hi / 60:.1f}): no bridge file written")


PROBE_STEP_M = 20.0    # the ground probe's points along the route (godseye bridge, Probe.cs; engine/simground.py)
TRIM_LEAD_S = 10.0     # a trimmed path (--s-range) starts this long before its first s: the sim settles there


def probe_points(rail_samples: list[dict], t, s, step: float = PROBE_STEP_M, s_range=None) -> list[dict]:
    """The bridge's ground-probe points: every step metres of route s (within s_range), each with its lat/lon on the
    Rail and t, the path time (from the path's first sample) the tourer first reaches it, so the bridge probes it
    while the camera is near. t, s: the camera rows' (numpy arrays, the tourer's s)."""
    rs = np.array([float(r["s"]) for r in rail_samples])
    la = np.array([float(r["lat"]) for r in rail_samples])
    lo = np.array([float(r["lon"]) for r in rail_samples])
    smax = np.maximum.accumulate(s)  # the first time s reaches a value (s never runs backwards for long)
    a, b = (float(s.min()), float(s.max())) if s_range is None else (max(s_range[0], float(s.min())), min(s_range[1], float(s.max())))
    out = []
    for sk in np.arange(np.ceil(a / step) * step, b + 1e-6, step):
        i = int(np.searchsorted(smax, sk))
        if i >= len(t):
            break
        out.append({"s": round(float(sk), 1), "lat": round(float(np.interp(sk, rs, la)), 7),
                    "lon": round(float(np.interp(sk, rs, lo)), 7), "t": round(float(t[i] - t[0]), 3)})
    return out


def export_bridge(name: str, src: str = "camera-msfs-chase-v2.json", fov_deg: float = BRIDGE_FOV_DEG,
                  expect_min: float | None = None, s_range: tuple[float, float] | None = None) -> dict:
    """<src stem>.bridge.json next to a camera path in the journey folder: one file to fly, with the ground probe's
    points (probe_points; 2026-11-24). expect_min: the review's flight estimate in minutes; a path under half or over
    twice it is refused (check_duration). s_range (a, b): only the stretch of the flight where the tourer is between
    route s a and b, from TRIM_LEAD_S before (a short check flight; <stem>.s<a>-<b>.bridge.json, no duration check)."""
    from .package import PACKAGES
    from .publish import JOURNEYS
    rail = json.loads((PACKAGES / name / "package.json").read_text(encoding="utf-8"))["rail"]
    out = JOURNEYS / rail["slug"]
    tag = f".s{s_range[0]:g}-{s_range[1]:g}" if s_range else ""
    dst = out / (Path(src).stem + tag + ".bridge.json")
    csv_path = (out / src).with_suffix(".csv")
    if not csv_path.exists():  # (a path with no CSV beside it: the whole document, as before)
        doc = json.loads((out / src).read_text(encoding="utf-8"))
        rows = doc["samples"]
        fps = doc["clock"]["fps"]
        t = np.array([float(r["t"]) for r in rows])
        sv = np.array([float(r["s"]) for r in rows])
    else:
        # A row at a time from the path's CSV: the LA route's 126 MB v2 JSON, loaded whole and made into 360k dicts
        # again, cost about as much memory as the export itself (2026-11-23). Two passes: t and s first (the window
        # and the probe points), then the samples written a row at a time.
        rows = None
        fps = doc_head(out / src)["clock"]["fps"]
        tt, ss = [], []
        with open(csv_path, encoding="utf-8", newline="") as fi:
            for r in csv.DictReader(fi):
                tt.append(float(r["t"]))
                ss.append(float(r["s"]))
        t, sv = np.array(tt), np.array(ss)
        del tt, ss
    lo_t, hi_t = float(t[0]), float(t[-1])
    if s_range:
        smax = np.maximum.accumulate(sv)
        i0, i1 = int(np.searchsorted(smax, s_range[0])), int(np.searchsorted(smax, s_range[1], side="right"))
        if i0 >= len(t):
            raise SystemExit(f"the flight never reaches s {s_range[0]:g} (its s ends at {sv.max():.0f})")
        lo_t, hi_t = max(float(t[0]), float(t[i0]) - TRIM_LEAD_S), float(t[max(min(i1, len(t)) - 1, i0)])  # the last row at or before s b
    keep = (t >= lo_t) & (t <= hi_t)
    probes = probe_points(rail["samples"], t[keep], sv[keep], s_range=s_range) if rail.get("samples") and keep.any() else []
    tmp = dst.with_suffix(".part")
    n, t0, last = 0, None, -math.inf

    def sample(r):
        return {"t": float(r["t"]), "lat": float(r["lat"]), "lon": float(r["lon"]), "alt_m": float(r["altMslM"]),
                "heading_deg": float(r["headingDeg"]), "pitch_deg": float(r["pitchDeg"]),
                "bank_deg": float(r.get("rollDeg") or 0.0), "fov_deg": float(fov_deg)}
    with open(tmp, "w", encoding="utf-8") as fo:
        fo.write(json.dumps({"version": BRIDGE_VERSION, "fps": fps}, separators=(",", ":"))[:-1] + ',"samples":[')
        fi = open(csv_path, encoding="utf-8", newline="") if rows is None else None
        try:
            for r in (csv.DictReader(fi) if fi else rows):
                tr = float(r["t"])
                if not lo_t <= tr <= hi_t:
                    continue
                if not tr > last:
                    raise ValueError(f"t {tr} does not increase (after {last})")
                t0 = tr if t0 is None else t0
                last = tr
                fo.write(("," if n else "") + json.dumps(sample(r), separators=(",", ":")))
                n += 1
        except ValueError:
            fo.close()
            tmp.unlink(missing_ok=True)
            raise
        finally:
            if fi:
                fi.close()
        fo.write('],"probes":' + json.dumps(probes, separators=(",", ":")) + "}")
    if not s_range:
        try:
            check_duration(last - t0, expect_min)
        except SystemExit:
            tmp.unlink(missing_ok=True)
            raise
    tmp.replace(dst)
    return {"file": dst.as_posix(), "samples": n, "durationS": round(last - t0, 3), "fps": fps, "fovDeg": fov_deg,
            "from": src, "probes": len(probes), **({"sRange": list(s_range), "startT": t0} if s_range else {})}


def doc_head(path: Path, limit: int = 4 << 20) -> dict:
    """A camera path document's fields before its samples, read from the file's start only (_write_doc and the older
    json.dumps both put the samples last)."""
    with open(path, encoding="utf-8") as f:
        text = f.read(limit)
    i = text.find('"samples": [')
    if i < 0:
        return {k: v for k, v in json.loads(text + f.read()).items() if k != "samples"}
    return json.loads(text[:i].rstrip().rstrip(",") + "}")
