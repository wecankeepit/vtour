"""Web package of one journey for the v-tour app (webapp/): everything the tour player loads.

    data/web/<slug>/
        manifest.json        vtour-package/1: panos, steps, stops, drone, minimap, attribution
        panos/<i>.jpg        each panorama at web size (4096x2048 equirect JPEG), in route order
        panos-lo/<i>.jpg     the same at 1024x512 (the ride's fallback when clips cannot keep up)
        steps/<i>.mp4        gate 19's in-between clip from pano i to i+1 (832x480, 81 frames at 16 fps:
        steps/<i>r.mp4       anchor A, the colour-matched frames, anchor B), and the same played backwards
        drone/seg/           the MSFS drone film (bird's-eye, or a chase film: engine/chasefilm.py) as ~4 s
                             fragmented-MP4 segments for Media Source Extensions: init.mp4, NNNN.m4s,
                             segments.json (engine/fmp4seg.py; manifest drone.segments), 1280x720, a keyframe
                             every half second, no audio. They are cut from a progressive drone.mp4 kept in
                             data/web-aside/<slug>-drone.mp4, outside the package (manifest drone.video is null)
        drone/speed/<key>/   a speed film (speed_films): the drone film faster than it was flown, by dropping frames,
                             each stop's dwell held at 1x; fMP4 segments like drone/seg/ plus film.json (its
                             timeMap from the base film's time, its holds); the manifest's speeds and drone.films
        terrain/ground.bin   Re:Earth ground about 25 m a cell within 1 km of the route, int16 (engine/terraingrid.py;
                             its header in terrain/ground.json and manifest.terrain)
        ambient.json         the ambient place labels between the stops (worker3's data/ambient/<slug>.json, unchanged)
        ambient-view.json    where each is in view: the drone film's intervals, each panorama's places with bearing and
                             elevation (engine/ambientview.py); manifest ambient {places, view}
        drone/track.json     its camera pose per frame (t, s, lat, lon, ellipsoid alt, heading, pitch,
                             phase, stop) and the route (s, lat, lon, ground ellipsoid height: Re:Earth)
        narration/<i>.m4a    each stop's narration (the films' TTS)
        minimap.png          the inlay map's static base at 2x (engine/inlay.py), drawn on by the app
        inlay.json           the journey's inlay data (map frame, route, stops, style)

Street View-derived media: private, under data/ (gitignored), never committed. Later it uploads to
Firebase Storage under tours/<slug>/.

    .venv\\Scripts\\python -m engine.webexport <package> [--data <journey-engine data dir>] [--gate19 <dir>]
        [--only panos,steps,drone,narration,minimap,manifest]
        [--drone-film msfs-chase-h90-p30.mp4 --drone-csv camera-msfs-chase.csv --drone-hfov 72.04]
        [--no-clips] [--no-drone]

--no-clips: a tour with no generated in-betweens (every step's clip is null; the player cross-fades the
panoramas). --no-drone: no drone film (manifest drone is null; the player hides the panel). The manifest's
hasClips and hasDrone say which. A journey folder without inlay.json gets no minimap (manifest minimap null).

The manifest's layout is the package's: "drone-led" for a drone-led tour (options.streetview "stops": Street View
at the stops, Mapillary between, the drone film carrying the ride; engine/package.py), "street" otherwise (absent
in manifests exported before 2026-11-18). Every pano says its provider ("streetview", or "mapillary" with its
credit and licence). In a drone-led tour a step between panos more than FAR_STEP_M (60 m) apart along the route is
`far: true` and has no clip and no reversed clip; every other layout exports its steps as before (a full tour's long
gap crossings keep their clips: Canton's are part of the film the owner accepted).

A step on a foot spur to a stop off the road (the manifest's `spurs`, engine/stopreach.py) is `spur: true` with its
`spurStopId`, which is the stop's `id` (every stop carries its Rail id). Each stop has both its place (lat, lon: the drone's video window anchors on it) and its standing point
(standLat, standLon: where the route reaches it; the route's point at the stop's s on an older Rail), with the
route's `approach`, `reachM` and `spurM` when the route recorded them; a contributor photosphere at a stop is
`contributor: true` with its `author` (engine/stop_panos.py).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import time
from pathlib import Path

import cv2
import numpy as np

from .dronetrack import (GUARD_EVERY, TRACK_COLUMNS, TRACK_PHASES, _guard, camera_columns,  # noqa: F401
                         dwell_runs, read_track, write_track)

ROOT = Path(__file__).resolve().parents[1]
CLIP_N, CLIP_FPS, CLIP_W, CLIP_H, CLIP_HFOV = 81, 16, 832, 480, 80.0
FAR_STEP_M = 60.0  # a drone-led tour: a step between panos further apart than this along the route is `far`, no clip
DRONE_W, DRONE_H, DRONE_GOP_S = 1280, 720, 0.5  # a keyframe every half second: 15 frames at 30 fps, 30 at a ride's 60
PANO_W = 4096
PANO_LO_W = 1024  # panos-lo/
PARTS = ("panos", "steps", "drone", "speeds", "narration", "minimap", "inset", "terrain", "ambient", "ground", "manifest")
SPEED_FILM_VERSION = 1  # the speed films' rule (speed_keep); a film made by another is made again


def stand_at(rail: dict, s: float) -> dict:
    """{standLat, standLon}: the route's point at s (a stop's standing point on a Rail that does not record one)."""
    S = rail["samples"]
    xs = [float(p["s"]) for p in S]
    return {"standLat": round(float(np.interp(s, xs, [p["lat"] for p in S])), 7),
            "standLon": round(float(np.interp(s, xs, [p["lon"] for p in S])), 7)}


SOURCE_CREDITS = {  # a stop's `source` -> its credit line, when the package records none of its own
    "Explore Baltimore Heritage": "Stories: Explore Baltimore Heritage",
    "Wikipedia": "Stop texts: Wikipedia (CC BY-SA 4.0)",
    "OpenStreetMap": "Stop features: OpenStreetMap contributors (ODbL)",
}


def tour_credits(pkg: dict) -> list[str]:
    """The tour's own credits besides its imagery: the package's attribution (its Rail's provenance: the route, the
    router, the heights and the stops' sources, written per tour by engine/tourd.py), less its imagery lines (the
    manifest names those itself). A package without any: OpenStreetMap's map data and what its stops' `source` says.
    Before 2026-11-19 every manifest credited Explore Baltimore Heritage, the Greek ride's too."""
    lines = [a for a in pkg.get("attribution") or [] if not str(a).startswith("Imagery:")]
    if lines:
        return lines
    srcs = {str(st.get("source") or "") for st in (pkg.get("rail") or {}).get("stops") or []}
    return ["Map data © OpenStreetMap contributors (ODbL)"] + [v for k, v in SOURCE_CREDITS.items()
                                                                if any(k in s_ for s_ in srcs)]


INSET_GAP_M = 60.0  # inset.json's gaps: neighbouring panoramas further apart than this along the route
INSET_LO_W = 1024


def inset_package(data: Path, slug: str) -> Path | None:
    """The dense street-level package for a tour's inset (2026-11-21): packages/<slug>-dense-streetview, if built."""
    d = data / "packages" / f"{slug}-dense-streetview"
    return d if (d / "package.json").exists() else None


def export_inset(rail: dict, dense_dir: Path, out: Path, log=print, version: str | None = None) -> dict:
    """The lower-left inset's street-level panoramas (worker1's player; agreed shape, 2026-11-21), versioned per
    publish (engine/insetfiles.py, 2026-11-24): inset-<v>/NNNN.jpg (PANO_W) and inset-lo-<v>/NNNN.jpg (INSET_LO_W,
    every entry), and the list inset-<v>.json = {spacingM, gaps: [{s0, s1}], panos}
    sorted by s, each {id, s, sBack (on a foot spur only: s0 + s1 - s, its place on the way back), lat, lon,
    heading (the road's forward bearing at s), centerHeading, date, provider, credit, contributor, license, offsetM,
    file, lo, headingTrusted (false where north is unknown)}. A separate list: manifest.panos, the steps and the stop
    holds stay as they are. Once the new version is whole, every other local version (and the unversioned inset/,
    inset-lo/, inset.json of before) is removed: republish --inset keeps them in its rollback set. Returns
    manifest.inset {file, count, spacingM}."""
    import shutil
    from . import insetfiles as IF
    dense = json.loads((dense_dir / "package.json").read_text(encoding="utf-8"))
    panos = sorted(dense["panos"], key=lambda p: p["s"])
    spurs = [(float(x["s0"]), float(x["s1"])) for x in rail.get("spurs") or []]
    heads = forward_headings(rail, [p["s"] for p in panos])
    d_hi, d_lo, list_name = IF.names(version or IF.version())
    for d in (d_hi, d_lo):
        if (out / d).is_dir():
            shutil.rmtree(out / d)
        (out / d).mkdir(parents=True)
    entries = []
    for i, p in enumerate(panos):
        src, dst, lo = dense_dir / p["file"], out / d_hi / f"{i:04d}.jpg", out / d_lo / f"{i:04d}.jpg"
        im = None
        if p.get("width") == PANO_W:
            shutil.copy2(src, dst)
        else:
            im = cv2.imread(str(src))
            cv2.imwrite(str(dst), cv2.resize(im, (PANO_W, PANO_W // 2), interpolation=cv2.INTER_AREA),
                        [cv2.IMWRITE_JPEG_QUALITY, 88])
        im = cv2.imread(str(dst)) if im is None else im
        cv2.imwrite(str(lo), cv2.resize(im, (INSET_LO_W, INSET_LO_W // 2), interpolation=cv2.INTER_AREA),
                    [cv2.IMWRITE_JPEG_QUALITY, 78])
        s_ = float(p["s"])
        spur = next(((a, b) for a, b in spurs if a - 1e-6 <= s_ <= b + 1e-6), None)
        contrib = bool(p.get("contributor"))
        entries.append({"id": p["id"], "s": round(s_, 1),
                        **({"sBack": round(spur[0] + spur[1] - s_, 1)} if spur else {}),
                        "lat": p["lat"], "lon": p["lon"], "heading": round(float(heads[i]), 1),
                        "centerHeading": float(p.get("centerHeading", 0.0)), "date": p.get("capturedAt"),
                        "provider": p.get("provider") or "streetview",
                        "credit": pano_author(p.get("credit")) if contrib or p.get("provider") == "mapillary" else None,
                        "contributor": contrib, "license": p.get("license"),
                        "offsetM": p.get("offsetM"), "file": f"{d_hi}/{i:04d}.jpg", "lo": f"{d_lo}/{i:04d}.jpg",
                        **({"headingTrusted": False} if contrib else {})})
        if i % 100 == 0:
            log(f"inset: {i + 1} of {len(panos)}")
    # The spurs' way back: entries in a spur sorted by their sBack too are found by the player's binary search on
    # either key; gaps over the route's s (the way out) are enough to say where nothing is near.
    ss = [e["s"] for e in entries]
    gaps = [{"s0": a, "s1": b} for a, b in zip(ss, ss[1:]) if b - a > INSET_GAP_M]
    import statistics
    spacing = round(statistics.median([b - a for a, b in zip(ss, ss[1:])]), 1) if len(ss) > 1 else None
    doc = {"spacingM": spacing, "gaps": gaps, "panos": entries}
    tmp = out / (list_name + ".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    tmp.replace(out / list_name)
    for old in IF.paths(out):
        if old.name not in (d_hi, d_lo, list_name):
            shutil.rmtree(old) if old.is_dir() else old.unlink()
    log(f"inset: {len(entries)} panoramas, {len(gaps)} gaps over {INSET_GAP_M:g} m ({list_name})")
    return {"file": list_name, "count": len(entries), "spacingM": spacing}


def pano_author(credit) -> str:
    """A contributor photosphere's photographer, from its Street View copyright (engine/stop_panos.author_of)."""
    from .stop_panos import author_of
    return author_of(credit)


def log(m: str) -> None:
    print(f"[webexport] {m}", flush=True)


def ffmpeg() -> str:
    from .bake360 import ffmpeg_exe
    return ffmpeg_exe()


def encode_frames(frames, out: Path, fps: int, crf: int = 20, gop: int = 8) -> None:
    """BGR frames (same size) to an H.264 mp4 for the web: yuv420p, faststart, short GOP for seeks."""
    h, w = frames[0].shape[:2]
    tmp = out.with_suffix(".tmp.mp4")
    p = subprocess.Popen([ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24",
                          "-s", f"{w}x{h}", "-r", str(fps), "-i", "-", "-c:v", "libx264", "-preset", "medium",
                          "-crf", str(crf), "-g", str(gop), "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                          "-threads", "2", str(tmp)], stdin=subprocess.PIPE)
    for f in frames:
        p.stdin.write(np.ascontiguousarray(f).tobytes())
    p.stdin.close()
    if p.wait() != 0:
        raise SystemExit(f"ffmpeg failed on {out.name}")
    tmp.replace(out)


def forward_headings(rail: dict, s_list: list[float]) -> list[float]:
    """The rail's smoothed forward heading at each s: the gate 19 clips' camera heading."""
    from . import timeline as TL
    idx = TL._RailIndex(rail["samples"])
    return [round(float(idx.at(s)["forward"]), 2) for s in s_list]


def view_centre_s(rows, rail: dict, window_m: float = 150.0, tie_m: float = 10.0) -> list[float]:
    """For each drone frame, the route position s where its centre ray meets the ground (AGL over the tangent of
    the pitch, along the heading), continuous: the ground point is projected onto the rail's polyline (the nearest
    point of the nearest segment, s interpolated), not snapped to the nearest sample (that stepped by the sample
    spacing, so the last metres into a stop came in one jump). Segments within window_m of the camera's own s are
    searched; where the route passes close to itself (legs within tie_m of the nearest), the leg whose s is nearest
    the camera's own s wins (Canton's turnaround jumped up to 75 m between legs).
    Then: never decreasing while the camera's own s does not decrease; through a stop's approach and dwell never
    past where the tour stands at that stop (the camera's s in the dwell, the stop's dwell pano), and equal to it
    through the dwell, so the player's walker and the film arrive together.
    rows: the camera CSV as columns (dronetrack.camera_columns; a 100 min ride is 360k frames), or its rows as dicts."""
    S = rail["samples"]
    c = rows if isinstance(rows, dict) else camera_columns(rows)
    ss = np.array([p["s"] for p in S], float)
    k = math.cos(math.radians(S[0]["lat"]))
    xy = np.array([[math.radians(p["lon"]) * 6371008.8 * k, math.radians(p["lat"]) * 6371008.8] for p in S])
    a, ab = xy[:-1], xy[1:] - xy[:-1]
    l2 = np.maximum((ab ** 2).sum(1), 1e-9)
    s0, s1 = ss[:-1], ss[1:]
    mono = bool(np.all(np.diff(ss) >= 0))  # then the segments within the window are one run, found by search
    s_l, p_l, g_l, h_l, lo_l, la_l = (c[x].tolist() for x in ("s", "pitch", "agl", "heading", "lon", "lat"))
    raw = []
    for n, s_cam in enumerate(s_l):
        if n % GUARD_EVERY == 0:
            _guard("drone track: the view centres")
        pitch, agl = p_l[n], g_l[n]
        d = agl / math.tan(math.radians(-pitch)) if pitch < -3 else 2000.0
        h = math.radians(h_l[n])
        cc = np.array([math.radians(lo_l[n]) * 6371008.8 * k + d * math.sin(h),
                       math.radians(la_l[n]) * 6371008.8 + d * math.cos(h)])
        if mono:
            j = np.arange(np.searchsorted(s1, s_cam - window_m, "left"), np.searchsorted(s0, s_cam + window_m, "right"))
        else:
            j = np.nonzero((s1 >= s_cam - window_m) & (s0 <= s_cam + window_m))[0]
        if not len(j):
            raw.append(s_cam)
            continue
        t = np.clip(((cc - a[j]) * ab[j]).sum(1) / l2[j], 0.0, 1.0)
        dist = np.hypot(*(cc - (a[j] + t[:, None] * ab[j])).T)
        sp = s0[j] + t * (s1[j] - s0[j])
        near = dist <= dist.min() + tie_m
        raw.append(float(sp[near][np.argmin(np.abs(sp[near] - s_cam))]))
    # Where the tour stands at each stop: the camera's own s through that stop's dwell.
    ph, st = c["phase"], c["stop"]
    dw = (ph == TRACK_PHASES["dwell"]) & (st >= 0)
    stand = {int(i): float(np.median(c["s"][dw & (st == i)])) for i in np.unique(st[dw])}
    out, prev, prev_cam = [], None, None
    ph_l, st_l = ph.tolist(), st.tolist()
    for n, v in enumerate(raw):
        s_cam = s_l[n]
        if prev is not None and s_cam >= prev_cam:
            v = max(v, prev)
        stp = st_l[n] if st_l[n] >= 0 else None
        if stp in stand and ph_l[n] in (TRACK_PHASES["approach"], TRACK_PHASES["dwell"]):
            v = stand[stp] if ph_l[n] == TRACK_PHASES["dwell"] else min(v, stand[stp])
        out.append(v)
        prev, prev_cam = v, s_cam
    return out


def refresh_sview(out: Path, jdir: Path, rail: dict, write: bool = True) -> tuple[dict, list[float], list[float]]:
    """Recompute only the sView column of an exported drone/track.json (view_centre_s from the film's own camera
    CSV, named in the track), leaving every other column, the route and the film untouched. Returns
    (the new track, its rows an array (dronetrack.read_track), old sView, new sView); writes it back unless write is
    False."""
    f = out / "drone" / "track.json"
    track = read_track(f)
    rows = track["rows"]
    cols = camera_columns(jdir / track["camera"])
    if len(cols["t"]) != len(rows) or (len(rows) and float(np.max(np.abs(cols["t"] - rows[:, 0]))) > 1e-6):
        raise SystemExit(f"{track['camera']} does not match {f} row for row")
    col = track["columns"].index("sView")
    old = rows[:, col].tolist()
    new = [round(v, 2) for v in view_centre_s(cols, rail)]
    rows[:, col] = new
    if write:
        names = ("t", "s", "lat", "lon", "altEll", "heading", "pitch", "roll")
        kept = {x: rows[:, track["columns"].index(x)] for x in names}
        kept["phase"] = rows[:, track["columns"].index("phase")].astype(np.int64)
        kept["stop"] = rows[:, track["columns"].index("stop")].astype(np.int64)
        head = {k: v for k, v in track.items() if k not in ("rows", "route")}
        write_track(f, head, kept, new, track["route"])
    return track, old, new


def drone_ground(rail: dict, source: str = "reearth") -> tuple[list[float], str]:
    """The ground's ellipsoid height at each rail sample for the drone panel's route (where the player
    stands the tourer in the film). "reearth": Re:Earth terrain (engine/terrain.py), which the flight
    sim's ground follows; the Rail's groundEllM (SRTM, a surface model) sits 8-28 m above Baltimore's
    streets, which put the tourer 100 px off its street in the chase film. A sample Re:Earth does not
    answer keeps groundEllM. "srtm": groundEllM throughout."""
    S = rail["samples"]
    srtm = [float(p.get("groundEllM", 0.0)) for p in S]
    if source == "srtm":
        return srtm, "the Rail's groundEllM (SRTM + geoid)"
    from . import terrain
    hs = terrain.heights([(p["lat"], p["lon"]) for p in S])
    out = [round(float(h["ellipsoid"]), 2) if h else g for h, g in zip(hs, srtm)]
    n = sum(1 for h in hs if h)
    return out, f"Re:Earth terrain, ellipsoid ({n} of {len(S)} samples; the rest the Rail's groundEllM)"


def drone_aside(data: Path, slug: str) -> tuple[Path, Path]:
    """(the progressive drone film, its source stamp): kept in data/web-aside/, outside the package."""
    return data / "web-aside" / f"{slug}-drone.mp4", data / "web-aside" / f"{slug}-drone.src"


def drone_gop(fps: float) -> int:
    """The drone film's keyframe interval in frames: DRONE_GOP_S at the film's own rate."""
    return max(1, int(round(float(fps) * DRONE_GOP_S)))


def drone_segments(out: Path) -> dict:
    """{"segments": ...} for the manifest's drone when drone/seg/ was cut (engine/fmp4seg.py), else {}."""
    f = out / "drone" / "seg" / "segments.json"
    if not f.exists():
        return {}
    from .fmp4seg import manifest_part
    return {"segments": manifest_part(json.loads(f.read_text(encoding="utf-8")))}


def flight_mps(jdir: Path) -> float | None:
    """The speed the drone film was flown at: the base clock's cruise (camera-msfs.json, which the chase follows)."""
    f = jdir / "camera-msfs.json"
    if not f.exists():
        return None
    v = (json.loads(f.read_text(encoding="utf-8")).get("camera") or {}).get("cruiseMps")
    return float(v) if v else None


def _kept(k: int, factor: float) -> bool:
    """Frame k of a moving stretch stays in a film `factor` times faster: ffmpeg's lt(mod(k, F), 1), computed the way
    its evaluator does (one frame in every F)."""
    return k - math.floor(k / factor) * factor < 1.0


def speed_keep(frames: int, dwells: list[tuple[int, int, int]], factor: float) -> dict:
    """The speed film's frames: every dwell whole (held at 1x), one frame in every `factor` elsewhere (title and end
    too). {"spans": [(kind, a, b, stop, kept)], "frames": kept in all, "select": ffmpeg's select expression}."""
    spans, at = [], 0
    for a, b, stop in sorted(dwells):
        if a > at:
            spans.append(("move", at, a, None))
        spans.append(("dwell", a, b, stop))
        at = b
    if at < frames:
        spans.append(("move", at, frames, None))
    out, terms, total = [], [], 0
    for kind, a, b, stop in spans:
        if kind == "dwell":
            k = b - a
            terms.append(f"between(n,{a},{b - 1})")
        else:
            k = sum(1 for j in range(b - a) if _kept(j, factor))
            terms.append(f"between(n,{a},{b - 1})*lt(mod(n-{a},{factor!r}),1)")
        out.append((kind, a, b, stop, k))
        total += k
    return {"spans": out, "frames": total, "select": "+".join(terms)}


def speed_time_map(keep: dict, fps: float) -> tuple[list, list]:
    """(timeMap, holds): [[tBase, tFilm], ...] from [0, 0] to the two films' ends, a knot at each dwell's start and
    end, strictly increasing in both; holds [[tFilm0, tFilm1, stop]] in the speed film's time."""
    tmap, holds, film = [[0.0, 0.0]], [], 0
    for kind, a, b, stop, k in keep["spans"]:
        f0 = film
        film += k
        tmap.append([round(b / fps, 6), round(film / fps, 6)])
        if kind == "dwell":
            holds.append([round(f0 / fps, 6), round(film / fps, 6), stop])
    return tmap, holds


def speed_films(data: Path, slug: str, out: Path, flight: float, log=print) -> dict:
    """The tour's speed films (the owner, 2026-11-22): for each speed above the flight speed (timeline.tour_speeds), the
    base film (data/web-aside/<slug>-drone.mp4) with frames dropped by the speed's factor and every stop's dwell held
    at 1x, at the same fps, encoded like the base film, then cut to fMP4 segments under drone/speed/<key>/ with its
    film.json (factor, fps, frames, durationS, timeMap, holds). The progressive films stay in data/web-aside/ beside
    the base one; a film already made from the same base film, factor and dwells is not made again. Runs under the
    caller's cpu.lock. {key: film.json} for the films made or kept."""
    from .fmp4seg import probe_frames, segment
    from .timeline import tour_speeds
    base, _ = drone_aside(data, slug)
    track = read_track(out / "drone" / "track.json")
    frames, fps = int(track["frames"]), float(track["fps"])
    n_base, fps_base = probe_frames(base)
    if n_base != frames or abs(fps_base - fps) > 1e-3:
        raise SystemExit(f"speed films: the base film has {n_base} frames at {fps_base:g} fps, its track {frames} at {fps:g}")
    dwells = dwell_runs(track["rows"])
    st = base.stat()
    films = {}
    for sp in tour_speeds(flight):
        if sp["film"] == "base":
            continue
        key, factor = sp["key"], float(sp["factor"])
        keep = speed_keep(frames, dwells, factor)
        aside = base.with_name(f"{slug}-speed-{key}.mp4")
        stamp_f = aside.with_suffix(".src")
        stamp = json.loads(json.dumps({"version": SPEED_FILM_VERSION, "base": base.name, "bytes": st.st_size,
                                       "mtime": round(st.st_mtime, 3), "factor": factor, "dwells": dwells,
                                       "frames": keep["frames"]}))
        made = aside.exists() and stamp_f.exists() and json.loads(stamp_f.read_text(encoding="utf-8")) == stamp
        t0 = time.time()
        if not made:
            tmpv = aside.with_suffix(".tmp.mp4")
            subprocess.run([ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(base), "-an",
                            "-vf", f"select='{keep['select']}',setpts=N/({fps:g}*TB)", "-r", f"{fps:g}",
                            "-c:v", "libx264", "-preset", "medium", "-crf", "24", "-g", str(drone_gop(fps)),
                            "-keyint_min", str(drone_gop(fps)), "-sc_threshold", "0", "-pix_fmt", "yuv420p",
                            "-movflags", "+faststart", "-threads", "3", str(tmpv)], check=True)
            n, _ = probe_frames(tmpv)
            if n != keep["frames"]:
                tmpv.unlink(missing_ok=True)
                raise SystemExit(f"speed film {key}: {n} frames, expected {keep['frames']}")
            tmpv.replace(aside)
            stamp_f.write_text(json.dumps(stamp), encoding="utf-8")
        seg_dir = out / "drone" / "speed" / key
        seg = segment(aside, seg_dir, rel=f"drone/speed/{key}")
        tmap, holds = speed_time_map(keep, fps)
        rec = {"key": key, "factor": factor, "fps": int(fps) if fps.is_integer() else fps, "frames": keep["frames"],
               "durationS": round(keep["frames"] / fps, 3), "timeMap": tmap, "holds": holds, "from": stamp}
        (seg_dir / "film.json").write_text(json.dumps(rec), encoding="utf-8")
        films[key] = rec
        log(f"speed film {key} (x{factor:g}): {keep['frames']} frames, {rec['durationS']:.0f} s, "
            f"{sum(f.stat().st_size for f in seg_dir.iterdir()) / 2**20:.0f} MB in {len(seg['files'])} segments"
            + ("" if made else f", made in {time.time() - t0:.0f}s"))
    return films


def speeds_manifest(out: Path, flight: float | None) -> tuple[list, dict]:
    """(manifest speeds, drone films) for the films under drone/speed/: each speed the tour offers
    (timeline.tour_speeds) whose film is there, default: true on the fastest one played from the base film (else the
    slowest), and each film's {factor, fps, frames, durationS, segments, timeMap, holds}."""
    if not flight:
        return [], {}
    from .fmp4seg import manifest_part
    from .timeline import tour_speeds
    speeds, films = [], {}
    for sp in tour_speeds(flight):
        if sp["film"] != "base":
            d = out / "drone" / "speed" / sp["key"]
            if not ((d / "film.json").exists() and (d / "segments.json").exists()):
                continue
            rec = json.loads((d / "film.json").read_text(encoding="utf-8"))
            if abs(float(rec["factor"]) - float(sp["factor"])) > 1e-9:
                continue  # a film made for another flight speed
            seg = json.loads((d / "segments.json").read_text(encoding="utf-8"))
            films[sp["key"]] = {"factor": rec["factor"], "fps": rec["fps"], "frames": rec["frames"],
                                "durationS": rec["durationS"], "segments": manifest_part(seg),
                                "timeMap": rec["timeMap"], "holds": rec["holds"]}
        speeds.append(dict(sp))
    if speeds:
        on_base = [s for s in speeds if s["film"] == "base"]
        (on_base[-1] if on_base else speeds[0])["default"] = True
    return speeds, films


def step_frames(sdir: Path):
    """Gate 19's frames for a step: anchor A, colour-matched 1..79, anchor B (gate19_build.seq)."""
    m = sdir / "out-matched"
    if not (m / f"{CLIP_N - 1:03d}.png").exists():
        return None
    return ([cv2.imread(str(sdir / "A.png"))] + [cv2.imread(str(m / f"{k:03d}.png")) for k in range(1, CLIP_N - 1)]
            + [cv2.imread(str(sdir / "B.png"))])


def excursion_stops(jdir: Path) -> dict[int, dict]:
    """{stop index: {distM, bearing, outS, holdS, backS, ...}}: the drone's excursions to sites off the road, as the
    camera clock recorded them (camera-msfs.json dwells[].excursion, engine/timeline.py); {} for a clock without any
    (every tour made before 2026-11-30, and a tour whose sites are all at the road)."""
    f = jdir / "camera-msfs.json"
    if not f.exists():
        return {}
    from .msfs import doc_head
    try:
        head = doc_head(f)
    except (OSError, ValueError):
        return {}
    return {int(d["stop"]): d["excursion"] for d in head.get("dwells") or [] if d.get("excursion") and d.get("stop") is not None}


PAD_MARK = ".pad-"


def pad_narration(narr: dict, exc: dict[int, dict], tmp: Path | None = None) -> dict:
    """Each excursion stop's narration with silence before it (the drone flying out) and after it (flying back), so the
    player, which holds a stop for its narration plus 1.5 s and plays the film's dwell second for second, stands there
    through the whole excursion and the speech begins as the drone arrives at the site (no change to the player).
    The original narration file is never touched: the padded one is written BESIDE it, named for the original and the
    seconds padded (`<name>.pad-<out>-<hold>-<back>.wav`), made once and found again by a rebuild; a file whose name
    already says it is padded is never padded again. `tmp` is where it goes if the original's folder cannot be written."""
    import wave

    import numpy as np
    from . import audio as AU
    from .timeline import NARRATION_PAD_S
    out = dict(narr)
    for i, e in exc.items():
        n = narr.get(i)
        if not n:
            continue
        src = Path(n["wav"])
        if PAD_MARK in src.stem:
            continue
        name = f"{src.stem}{PAD_MARK}{float(e['outS']):.2f}-{float(e['holdS']):.2f}-{float(e['backS']):.2f}{src.suffix}"
        dst = src.with_name(name)
        if not dst.exists():
            x = AU.read_wav(src)
            lead = int(round(float(e["outS"]) * AU.SR))
            # the player stands narrationS + 1.5 s and the film's dwell lasts out + hold + back: the file runs to the
            # dwell's end less that 1.5 s, so the player leaves as the drone is back at the road point
            end = int(round((float(e["outS"]) + float(e["holdS"]) + float(e["backS"]) - NARRATION_PAD_S) * AU.SR))
            y = np.concatenate([np.zeros(lead, np.float32), x, np.zeros(max(0, end - lead - len(x)), np.float32)])
            pcm = (np.clip(y, -1, 1) * 32767).astype(np.int16).tobytes()
            for d in (dst, (Path(tmp) / name) if tmp else None):
                if d is None:
                    raise OSError(f"cannot write {dst}")
                try:
                    d.parent.mkdir(parents=True, exist_ok=True)
                    part = d.with_name(d.name + ".tmp")
                    with wave.open(str(part), "wb") as w:
                        w.setnchannels(1)
                        w.setsampwidth(2)
                        w.setframerate(AU.SR)
                        w.writeframes(pcm)
                    part.replace(d)
                    dst = d
                    break
                except OSError:
                    continue
        with wave.open(str(dst)) as w:
            seconds = w.getnframes() / w.getframerate()
        out[i] = {**n, "wav": dst, "seconds": seconds, "padS": [float(e["outS"]), float(e["backS"])]}
    return out


def export(name: str, data: Path, gate19: Path | None, only: set[str], drone_film: str = "msfs-birdseye-flat.mp4",
           drone_csv: str = "camera-msfs.csv", drone_hfov: float = 60.0, drone_ground_src: str = "reearth",
           drone: bool = True, narration_wavs: list[str] | None = None, progress=None) -> Path:
    """gate19 None: no generated clips. drone False: no drone film. narration_wavs: one wav per stop (route
    order, None for a silent stop) made elsewhere (engine/tourd.py), used instead of narrating again.
    progress(part, done, total), if given, is called per panorama ("panos") and per clip ("clips")."""
    progress = progress or (lambda part, done, total: None)
    pdir = data / "packages" / name
    pkg = json.loads((pdir / "package.json").read_text(encoding="utf-8"))
    rail = pkg["rail"]
    slug = rail["slug"]
    jdir = data / "journeys" / slug
    out = data / "web" / slug
    out.mkdir(parents=True, exist_ok=True)
    panos = sorted(pkg["panos"], key=lambda p: p["s"])
    ids = [p["id"] for p in panos]
    heads = forward_headings(rail, [p["s"] for p in panos])
    t0 = time.time()

    if "panos" in only:
        (out / "panos").mkdir(exist_ok=True)
        for i, p in enumerate(panos):
            progress("panos", i + 1, len(panos))
            dst = out / "panos" / f"{i:03d}.jpg"
            if dst.exists():
                continue
            src = pdir / p["file"]
            if p.get("width") == PANO_W:
                shutil.copy2(src, dst)
            else:
                im = cv2.imread(str(src))
                cv2.imwrite(str(dst), cv2.resize(im, (PANO_W, PANO_W // 2), interpolation=cv2.INTER_AREA),
                            [cv2.IMWRITE_JPEG_QUALITY, 88])
        # The small ones (panos-lo/): what the player shows when a ride outruns the clips (a few dozen KB
        # each, so they keep up on a slow link where the full panos and the clips cannot).
        (out / "panos-lo").mkdir(exist_ok=True)
        for i in range(len(panos)):
            dst = out / "panos-lo" / f"{i:03d}.jpg"
            if dst.exists():
                continue
            im = cv2.imread(str(out / "panos" / f"{i:03d}.jpg"))
            cv2.imwrite(str(dst), cv2.resize(im, (PANO_LO_W, PANO_LO_W // 2), interpolation=cv2.INTER_AREA),
                        [cv2.IMWRITE_JPEG_QUALITY, 78])
        log(f"panos: {len(panos)} (and {PANO_LO_W} px ones) in {time.time() - t0:.0f}s")

    g19 = json.loads((gate19 / "steps.json").read_text(encoding="utf-8")) if gate19 else {"package": name, "steps": []}
    if gate19 is None:  # clipless: one step per pano pair, no clip
        g19["steps"] = [{"step": i, "key": f"{i:03d}_{a['s']:.1f}-{b['s']:.1f}", "s": [a["s"], b["s"]],
                         "gapM": round(b["s"] - a["s"], 2), "flags": []} for i, (a, b) in enumerate(zip(panos, panos[1:]))]
    if g19.get("package") != name:
        raise SystemExit(f"gate 19 steps are for {g19.get('package')}, not {name}")
    steps = []
    drone_led = pkg.get("layout") == "drone-led"
    # A step on a foot spur to a stop off the road (rail.spurs, engine/stopreach.py: walked, or ridden at walking pace).
    spans = [(float(x["s0"]), float(x["s1"]), x.get("stopId")) for x in rail.get("spurs") or []]

    def on_spur(st):
        a_, b_ = sorted(st["s"])
        hit = next((x for x in spans if x[0] - 1e-6 <= a_ and b_ <= x[1] + 1e-6), None)
        return {"spur": True, "spurStopId": hit[2]} if hit else {}
    for st in g19["steps"]:
        i = st["step"]
        far = drone_led and st["gapM"] > FAR_STEP_M  # only a drone-led tour: the others export as they always have
        if gate19 is None or far:
            steps.append({"i": i, "key": st["key"], "a": i, "b": i + 1, "s0": st["s"][0], "s1": st["s"][1], "gapM": st["gapM"],
                          "clip": None, "rev": None, "flags": st["flags"], **({"far": True} if far else {}), **on_spur(st)})
            continue
        sdir = gate19 / "steps" / st["key"]
        req = json.loads((sdir / "request.json").read_text(encoding="utf-8"))
        a, b = ids.index(req["panos"][0]), ids.index(req["panos"][1])
        if (a, b) != (i, i + 1):
            raise SystemExit(f"step {st['key']}: panos {a}->{b}, expected {i}->{i + 1}")
        has = (sdir / "out-matched" / f"{CLIP_N - 1:03d}.png").exists()
        steps.append({"i": i, "key": st["key"], "a": a, "b": b, "s0": st["s"][0], "s1": st["s"][1], "gapM": st["gapM"],
                      "clip": f"steps/{i:03d}.mp4" if has else None, "rev": f"steps/{i:03d}r.mp4" if has else None,
                      "flags": st["flags"], **on_spur(st)})
    if "steps" in only:
        (out / "steps").mkdir(exist_ok=True)
        t1, n = time.time(), 0
        with_clip = [st for st in steps if st["clip"]]
        for k, st in enumerate(with_clip):
            progress("clips", k + 1, len(with_clip))
            if (out / st["rev"]).exists():
                continue
            fr = step_frames(gate19 / "steps" / st["key"])
            encode_frames(fr, out / st["clip"], CLIP_FPS)
            encode_frames(fr[::-1], out / st["rev"], CLIP_FPS)
            n += 1
        log(f"steps: {n} clips (forward and reversed) in {time.time() - t1:.0f}s; "
            f"{sum(1 for s in steps if not s['clip'])} steps without a clip")

    track_f = out / "drone" / "track.json"
    if "drone" in only and drone:
        (out / "drone").mkdir(exist_ok=True)
        t1 = time.time()
        cols = camera_columns(jdir / drone_csv)  # a row at a time, as columns: a 100 min ride is 360k rows
        fps = 30.0
        cap = cv2.VideoCapture(str(jdir / drone_film))
        fps = cap.get(cv2.CAP_PROP_FPS) or fps
        nframes = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        cap.release()
        sview = view_centre_s(cols, rail)
        ground, ground_about = drone_ground(rail, drone_ground_src)
        head = {"format": "vtour-drone-track/1", "fps": fps, "frames": nframes, "hfovDeg": drone_hfov,
                "film": drone_film, "camera": drone_csv,
                "columns": list(TRACK_COLUMNS),
                "phases": list(TRACK_PHASES),
                "about": "s: the route position the camera follows (under it for the bird's-eye film, the tourer's "
                         "for a chase film); sView: the route position at the frame's centre, which the player syncs on; "
                         "route: [s, lat, lon, ground ellipsoid height]",
                "ground": ground_about}
        write_track(track_f, head, cols, sview,
                    [[round(p["s"], 1), p["lat"], p["lon"], g] for p, g in zip(rail["samples"], ground)])
        n_rows = len(cols["t"])
        del cols, sview
        # The delivery film and its segments (and the speed films) may have been made chunk by chunk while the film
        # rendered (engine/dronefinish.py, drone/finish.json): then there is nothing to encode or cut here.
        from . import dronefinish
        from .timeline import tour_speeds
        flight_ = flight_mps(jdir)
        want_ = [{"key": sp["key"], "factor": sp["factor"]} for sp in tour_speeds(flight_) if sp["film"] != "base"] if flight_ else []
        pre_ = dronefinish.prepared(out, nframes, fps, want_)
        if pre_:
            log(f"drone: {n_rows} poses, ground from {ground_about}; film, segments and speed films made while it rendered "
                f"({len(pre_['base']['files'])} segments), in {time.time() - t1:.0f}s")
        else:
            # The progressive film is only the source of the segments (the player streams drone/seg/ through MSE since
            # 821add1): it is kept beside the package, in data/web-aside/, never in it, so it is not uploaded (the
            # Kardamyli ride's 1.59 GB copy made its package 3 GB, 2026-11-19), and a recut needs no new encode.
            dst, src_stamp = drone_aside(data, slug)
            old, old_stamp = out / "drone" / "drone.mp4", out / "drone" / "drone.src"
            if old.exists():  # a package exported before: its copy moves aside
                dst.parent.mkdir(parents=True, exist_ok=True)
                if not dst.exists():
                    shutil.move(str(old), str(dst))
                    if old_stamp.exists():
                        shutil.move(str(old_stamp), str(src_stamp))
                else:
                    old.unlink()
                old_stamp.unlink(missing_ok=True)
            if src_stamp.exists() and src_stamp.read_text(encoding="utf-8") != drone_film:
                dst.unlink(missing_ok=True)  # another film (the chase film replacing the bird's-eye one)
            dst.parent.mkdir(parents=True, exist_ok=True)
            if not dst.exists():
                tmpv = dst.with_suffix(".tmp.mp4")
                subprocess.run([ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(jdir / drone_film),
                                "-an", "-vf", f"scale={DRONE_W}:{DRONE_H},setsar=1", "-c:v", "libx264", "-preset", "medium", "-crf", "24",
                                "-g", str(drone_gop(fps)), "-keyint_min", str(drone_gop(fps)), "-sc_threshold", "0", "-pix_fmt", "yuv420p",
                                "-movflags", "+faststart", "-threads", "3", str(tmpv)], check=True)
                tmpv.replace(dst)
                src_stamp.write_text(drone_film, encoding="utf-8")
            from .fmp4seg import segment  # drone/seg/: the film as ~4 s fMP4 segments for MSE (a remux, no re-encode)
            seg = segment(dst, out / "drone" / "seg")
            log(f"drone: {n_rows} poses, ground from {ground_about}, film ready in {time.time() - t1:.0f}s, "
                f"{len(seg['files'])} segments ({seg['mime']})")

    flight = flight_mps(jdir) if drone else None
    if "speeds" in only and drone and flight and track_f.exists() and drone_aside(data, slug)[0].exists():
        speed_films(data, slug, out, flight, log)

    from . import audio as AU
    stops_src = sorted(rail.get("stops", []), key=lambda x: x["s"])
    narr = AU.narrate_stops(rail) if ({"narration", "manifest"} & only) and narration_wavs is None else {}
    for i, w in enumerate(narration_wavs or []):
        if w and Path(w).exists():
            narr[i] = {"wav": Path(w), "seconds": len(AU.read_wav(Path(w))) / AU.SR}
    exc = excursion_stops(jdir) if drone else {}
    if exc and narr:
        import tempfile
        narr = pad_narration(narr, exc, Path(tempfile.gettempdir()) / "je-narr-padded")
    from . import stopvideos as SV
    vdoc = SV.load_videos(data, slug)  # data/videos/<slug>.json, the tourd `videos` stage's output
    stops = []
    from . import timeline as TL
    from .stop_panos import bearing as _bearing
    for i, st in enumerate(stops_src):
        dp = st.get("dwellPano") or {}
        # The tour stops at the stop's own s, always (the film's dwell is there too: timeline._make_stops). `pano` is
        # the panorama it is held in only when one lies within reach of that s (timeline.stop_pano, 30 m along the
        # route), else null; the stop's pick seen from further away is `viewPano`, at its own position, for the
        # inset (the Kardamyli ride held its stops 50-684 m from them, at their picks, 2026-11-19).
        k = TL.stop_pano(float(st["s"]), dp, [p["s"] for p in panos], ids)
        pick = k is not None and ids[k] == dp.get("panoId")
        view = {}
        if not pick and dp.get("panoId") in ids and dp.get("lineOfSight") is True:
            # The pick as a view only: its index (its own position is panos[viewPano]: s, lat, lon; a contributor's
            # photosphere says so there, with its credit) and the look from it at the place (worker1's player reads
            # viewPano as an index, webapp/src/tour/track.js).
            view = {"viewHeading": dp.get("heading"), "viewPitch": dp.get("pitch") or 0.0, "viewDistM": dp.get("distM"),
                    **({"viewHeadingTrusted": False} if dp.get("headingTrusted") is False else {})}
            view["viewPano"] = ids.index(dp["panoId"])
        here = panos[k] if k is not None else None
        n = narr.get(i)
        stops.append({"i": i, "id": st.get("id"), "title": st.get("title"), "s": st["s"], "lat": st["lat"], "lon": st["lon"],
                      "pano": k,
                      "heading": dp.get("heading") if pick else (round(_bearing(here["lat"], here["lon"], st["lat"], st["lon"]), 1)
                                                                  if here else None),
                      "pitch": (dp.get("pitch") or 0.0) if pick else 0.0,
                      "lineOfSight": dp.get("lineOfSight") if pick else None,
                      "viewPano": view.pop("viewPano", None), **view,
                      **({"contributor": True, "author": dp.get("author")} if pick and dp.get("contributor") else {}),
                      # a contributor's photosphere: its north (so `heading`) may be wrong (engine/stop_panos.py)
                      **({"headingTrusted": False} if pick and dp.get("headingTrusted") is False else {}), "caption": st.get("caption"), "source": st.get("source"),
                      "sourceUrl": st.get("sourceUrl"),
                      # the name in the viewer's language above; the place's own name and language beside it
                      **({"titleOriginal": st["titleOriginal"], "titleLang": st.get("titleLang")} if st.get("titleOriginal") else {}),
                      # how the route reaches the place (engine/stopreach.py): "road" | "spur" | "short" | "site"
                      **{k: st[k] for k in ("approach", "reachM", "spurM", "standLat", "standLon", "siteM", "excursionS") if k in st},
                      # the drone's visit to a site off the road (engine/timeline.py): the film's dwell holds out + hold + back
                      # seconds, the narration file is padded to match (narrationS above is the padded length)
                      **({"excursion": {k: round(v, 3) if isinstance(v, float) else v for k, v in exc[i].items()}} if i in exc else {}),
                      # Both points, always: lat/lon is the place (the drone's video window anchors on it); the standing
                      # point is where the route reaches it (a Rail from before engine/stopreach.py: the route at s).
                      **({} if "standLat" in st else stand_at(rail, st["s"])),
                      "narration": f"narration/{i}.m4a" if n else None, "narrationS": round(n["seconds"], 2) if n else None,
                      **SV.manifest_fields(vdoc, st, i, data, out if "manifest" in only else None)})
    if "narration" in only:
        (out / "narration").mkdir(exist_ok=True)
        for i, n in narr.items():
            dst = out / "narration" / f"{i}.m4a"
            subprocess.run([ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(n["wav"]), "-c:a", "aac",
                            "-b:a", "96k", str(dst)], check=True)
        log(f"narration: {len(narr)} stops")

    has_map = (jdir / "inlay.json").exists()
    if "minimap" in only and has_map:
        from . import inlay as IN
        ij = json.loads((jdir / "inlay.json").read_text(encoding="utf-8"))
        shutil.copy2(jdir / "inlay.json", out / "inlay.json")
        ctx = json.loads((jdir / "inlay-context.json").read_text(encoding="utf-8"))
        mf = IN.MapFrame(**ij["map"])
        pos = [{"lat": panos[0]["lat"], "lon": panos[0]["lon"], "s": 0.0, "fraction": 0.0, "phase": "title", "stop": None}]
        inl = IN.Inlay(rail, pos, 1920, 1080, ctx, mf=mf)
        cv2.imwrite(str(out / "minimap.png"), inl.base)
        log(f"minimap: base {inl.base.shape[1]}x{inl.base.shape[0]}")

    inset_info = None
    dense_dir = inset_package(data, slug)
    if "inset" in only and dense_dir is not None:
        inset_info = export_inset(rail, dense_dir, out, log)
    else:
        from . import insetfiles as IF
        cur = IF.current(out)
        if cur is not None:
            doc = json.loads(cur.read_text(encoding="utf-8"))
            inset_info = {"file": cur.name, "count": len(doc.get("panos") or []), "spacingM": doc.get("spacingM")}

    # The terrain grid (2026-11-22): Re:Earth ground round the route, int16 (engine/terraingrid.py).
    if "terrain" in only:
        from . import terraingrid as TGD
        TGD.export(data, slug, out, rail["samples"])
    terrain_f = out / "terrain" / "ground.json"
    terrain_info = json.loads(terrain_f.read_text(encoding="utf-8")) if terrain_f.exists() else None

    # MSFS's own ground along the route (2026-11-24, engine/simground.py): dz(s) from the bridge's ground probe, the
    # height the player adds to route-ground points on the film. Made only from the journey folder's *.probes.csv.
    from . import simground as SG
    ground_info = None
    if "ground" in only and track_f.exists():
        ground_info = SG.export(jdir, out, read_track(track_f, rows=False), rail, log)
    if ground_info is None and SG.current(out) is not None:
        gdoc = json.loads(SG.current(out).read_text(encoding="utf-8"))
        ground_info = {"file": SG.current(out).name, "count": len(gdoc.get("dzM") or []), "covered": gdoc.get("covered"),
                       "maxAbsDzM": gdoc.get("maxAbsDzM")}

    # The ambient place labels (2026-11-22): worker3's places (data/ambient/<slug>.json) copied in unchanged as
    # ambient.json, and where each is in view (engine/ambientview.py: ambient-view.json), made again when stale.
    amb_src = data / "ambient" / f"{slug}.json"
    if "ambient" in only and amb_src.exists() and track_f.exists() and drone:
        from . import ambientview as AV
        places_doc = json.loads(amb_src.read_text(encoding="utf-8"))
        if AV.stale(out, places_doc, [k for k, _, _ in AV.trusted(panos)]):
            AV.build(data, slug, places_doc, stop_panos=panos)
        shutil.copy2(amb_src, out / "ambient.json")
    has_ambient = (out / "ambient.json").exists() and (out / "ambient-view.json").exists()

    if "manifest" in only:
        tr = read_track(track_f, rows=False) if track_f.exists() and drone else None  # its head: fps, frames
        # The speeds the tour offers (the owner, 2026-11-22): the base film played slower, or a speed film of its own.
        speeds, films = speeds_manifest(out, flight) if tr else ([], {})
        # The contributors credited: the stops' photospheres and the inset's (its own list, manifest.inset.file).
        authors = {pano_author(p.get("credit")) for p in panos if p.get("contributor")}
        if inset_info and (out / inset_info["file"]).exists():
            authors |= {e["credit"] for e in json.loads((out / inset_info["file"]).read_text(encoding="utf-8"))["panos"]
                        if e.get("contributor") and e.get("credit")}
        man = {"format": "vtour-package/1", "slug": slug, "title": rail["title"], "package": name,
               "lengthM": rail.get("stats", {}).get("lengthM") or rail["samples"][-1]["s"],
               "createdAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "layout": pkg.get("layout") or "street",
               "panos": [{"i": i, "id": p["id"], "s": p["s"], "lat": p["lat"], "lon": p["lon"], "date": p.get("capturedAt"),
                          "heading": heads[i], "centerHeading": p.get("centerHeading", 0.0), "file": f"panos/{i:03d}.jpg",
                          "provider": p.get("provider") or "streetview",
                          **({"credit": p.get("credit"), "license": p.get("license") or "CC BY-SA 4.0"}
                             if p.get("provider") == "mapillary" else {}),
                          # A contributor's photosphere at a stop (engine/stop_panos.py): its photographer's name.
                          **({"contributor": True, "credit": pano_author(p.get("credit"))} if p.get("contributor") else {}),
                          **({"lo": f"panos-lo/{i:03d}.jpg"} if (out / "panos-lo" / f"{i:03d}.jpg").exists() else {})}
                         for i, p in enumerate(panos)],
               "steps": steps,
               "clip": {"frames": CLIP_N, "fps": CLIP_FPS, "w": CLIP_W, "h": CLIP_H, "hfovDeg": CLIP_HFOV, "pitchDeg": 0.0,
                        "heading": "the pano's forward heading (panos[i].heading at frame 0, panos[i+1].heading at the end)"},
               "stops": stops,
               "spurs": rail.get("spurs") or [],  # [{s0, s1, stopId, mode: "foot"}]: ridden at walking pace
               "drone": {"video": None, "track": "drone/track.json", "fps": tr["fps"] if tr else 30,
                         "durationS": round(tr["frames"] / tr["fps"], 3) if tr else None,
                         "hfovDeg": tr.get("hfovDeg", 60.0) if tr else 60.0, "film": tr.get("film") if tr else None,
                         "w": DRONE_W, "h": DRONE_H, **drone_segments(out),
                         **({"flightMps": flight} if flight else {}), **({"films": films} if films else {})}
                        if drone else None,
               **({"speeds": speeds} if speeds else {}),
               "minimap": {"base": "minimap.png", "inlay": "inlay.json", "supersample": 2} if has_map else None,
               # The inset's dense street-level panoramas (export_inset), a list of their own; absent without one.
               **({"inset": inset_info} if inset_info else {}),
               # The ambient place labels: worker3's places and where each is in view (engine/ambientview.py).
               **({"ambient": {"places": "ambient.json", "view": "ambient-view.json"}} if has_ambient else {}),
               # Re:Earth ground round the route (engine/terraingrid.py): the player's ground beam.
               **({"terrain": terrain_info} if terrain_info else {}),
               # MSFS's ground against ours along the route (engine/simground.py): the player's compass height.
               **({"ground": ground_info} if ground_info else {}),
               "hasClips": any(st["clip"] for st in steps), "hasDrone": bool(drone and tr),
               "attribution": ["Imagery: Google Street View (dates on screen)"]
                              + (["Imagery: Mapillary contributors, CC BY-SA 4.0 (creator and date on screen)"]
                                 if any(p.get("provider") == "mapillary" for p in panos) else [])
                              + (["Imagery: Street View contributors' photospheres: " + ", ".join(sorted(authors))]
                                 if authors else [])
                              + (["In-between motion: Wan 2.2 (gate 19)"] if gate19 else [])
                              + (["Drone's-eye: Microsoft Flight Simulator 2024"] if drone else [])
                              + tour_credits(pkg),
               "private": "Made from Google Street View imagery for the owner's personal, private use. Do not share."}
        files = [out / "manifest.json"]
        man["bytes"] = sum(f.stat().st_size for f in out.rglob("*") if f.is_file() and f not in files)
        (out / "manifest.json").write_text(json.dumps(man, indent=1, ensure_ascii=False), encoding="utf-8")
        log(f"manifest: {len(panos)} panos, {len(steps)} steps, {len(stops)} stops, {man['bytes'] / 2**20:.0f} MB")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package")
    ap.add_argument("--data", default=str(ROOT / "data"), help="the journey-engine data dir holding packages/ and journeys/")
    ap.add_argument("--gate19", default=None, help="gate 19 dir (default <data>/gate19, else worker2's worktree)")
    ap.add_argument("--only", default=",".join(PARTS))
    ap.add_argument("--drone-film", default="msfs-birdseye-flat.mp4",
                    help="the drone film in the journey folder (e.g. a chase-camera film flown from camera-msfs-chase.json)")
    ap.add_argument("--drone-csv", default="camera-msfs.csv", help="its camera track (e.g. camera-msfs-chase.csv)")
    ap.add_argument("--drone-hfov", type=float, default=60.0,
                    help="its horizontal field of view, degrees (MSFS's fov is vertical over the whole 16:9 view: 60 "
                         "there is 72.04 for the chase film's 1360x765 centred crop)")
    ap.add_argument("--drone-ground", choices=["reearth", "srtm"], default="reearth",
                    help="the ground heights the player stands the tourer on (see drone_ground)")
    ap.add_argument("--no-clips", action="store_true", help="no generated in-betweens (the player cross-fades panoramas)")
    ap.add_argument("--no-drone", action="store_true", help="no drone film (the player hides the drone panel)")
    a = ap.parse_args()
    data = Path(a.data)
    os.environ.setdefault("JE_SHARED_ROOT", str(data.parent))
    g = None if a.no_clips else Path(a.gate19) if a.gate19 else next((p for p in (data / "gate19", data.parent / ".claude" / "worktrees" / "worker2" / "data" / "gate19")
                                              if (p / "steps.json").exists()), None)
    if g is None and not a.no_clips:
        raise SystemExit("no gate 19 dir: pass --gate19 (or --no-clips)")
    print(export(a.package, data, g, set(a.only.split(",")), a.drone_film, a.drone_csv, a.drone_hfov, a.drone_ground,
                 drone=not a.no_drone))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
