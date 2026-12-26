"""Google Earth Studio as the drone-film fallback for when the Google 3D Tiles allowance (engine/tiles3d.py) says stop.

Off unless JE_DRONE_FALLBACK=earthstudio: nothing else changes. With it on and JE_DRONE_BACKEND=cesium, engine/tourgen.py's
drone stage asks decide() once per tour, at the stage's start, which look the whole film gets: Google 3D Tiles while the month
has room for the tour's sessions, Earth Studio when it has not. The choice is written to <journey>/earth-studio/choice.json
(Earth Studio only), so a tour that began on Earth Studio stays on it over the days it needs, and no film mixes the two looks.

The same outputs as engine/cesium_render.render_csv: the camera CSV (resampled the same way), 900-frame chunk MP4s named
chunk-NNNN.mp4 fed in order to the same finisher (engine/dronefinish.py), the film, and tour-drone.json (written by
cesium_render.publish_to_journey, source "earth-studio"). The way there:

  chase CSV --esp_export--> <journey>/earth-studio/<slug>-partNN.esp (at most 18,000 frames each, esp-manifest.json)
  tools/earthstudio-cdp.mjs: submit the parts to Earth Studio's Cloud Render in his signed-in browser profile (his sign-in,
    never typed), poll, download <slug>-partNN.mp4 into renders/
  each downloaded part --> scaled to 1280x720 (scale only: Earth Studio's attribution stays in frame), cut into chunk MP4s
    on 900-frame boundaries, fed to the finisher; when every part is in, the chunks are joined into the film.

The hard limit is Google's: 18,000 frames of Cloud Render a day (10 minutes of film at 30 fps), counted by frames submitted per
UTC day (data/cache/earthstudio-quota.json, kept by the worker). A tour of more is spread over days: this raises
EarthStudioBlocked (tourgen: the stage is blocked, with what is left and when) and the next run goes on from esp-jobs.json
and the chunks on disk. Not signed in, a failed render and a low-memory start are EarthStudioBlocked too.

Rules kept here: one automated browser at a time (the worker runs behind data/locks/cpu.lock; its Chrome is closed when it
ends unless it waits for his sign-in); free RAM of at least MIN_FREE_GB before it starts; nothing typed into a sign-in page;
the quota file and the profile folder are the worker's, passed explicitly (JE_ES_QUOTA_FILE / JE_ES_PROFILE_DIR move them).
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import cesium_render, esp_export, esp_ingest, memguard
from .bake360 import ffmpeg_exe
from .locks import cpu

ROOT = Path(__file__).resolve().parents[1]
SHARED = Path(os.environ.get("JE_SHARED_ROOT") or ROOT)
WORKER = ROOT / "tools" / "earthstudio-cdp.mjs"
SWITCH = "JE_DRONE_FALLBACK"
DAILY_FRAMES = esp_export.CLOUD_MAX_FRAMES      # Cloud Render's daily limit: 18,000 frames = 10 minutes at 30 fps
FILM_MIN_PER_DAY = 10
LONG_WAIT_DAYS = 3                              # over this the Review says "long wait"
FINISH_MIN_FRAMES = 1800                        # the finisher runs only for a film of more frames (as cesium_render)
MIN_FREE_GB = 4.5                               # free RAM before the worker's Chrome starts
W, H = esp_ingest.W, esp_ingest.H
BELOW_NORMAL = 0x00004000
CREDIT = "Google Earth Studio (attribution rendered into every frame by Earth Studio)"


class EarthStudioBlocked(RuntimeError):
    """The Earth Studio stage cannot go on now. kind: auth (his sign-in), quota (the daily limit), rendering (parts still in
    Google's queue), failed (a part's render failed), memory, worker (the worker stopped). tourgen turns it into Blocked."""

    def __init__(self, kind: str, why: str):
        super().__init__(why)
        self.kind = kind


# --- the switch, the paths, the day's quota ------------------------------------------------------------------------------

def enabled() -> bool:
    return (os.environ.get(SWITCH) or "").strip().lower() == "earthstudio"


def quota_file() -> Path:
    return Path(os.environ.get("JE_ES_QUOTA_FILE") or SHARED / "data" / "cache" / "earthstudio-quota.json")


def profile_dir() -> Path:
    return Path(os.environ.get("JE_ES_PROFILE_DIR") or SHARED / "data" / "earthstudio-profile")


def used_today(path: Path | None = None, now: datetime | None = None) -> int:
    """Frames submitted so far this UTC day, from the worker's ledger ({"YYYY-MM-DD": {"frames", "jobs"}}); 0 when unreadable."""
    day = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d")
    try:
        led = json.loads(Path(path or quota_file()).read_text(encoding="utf-8"))
        return int((led.get(day) or {}).get("frames") or 0)
    except (OSError, ValueError, TypeError, AttributeError):
        return 0


def next_reset(now: datetime | None = None) -> datetime:
    n = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return datetime(n.year, n.month, n.day, tzinfo=timezone.utc) + timedelta(days=1)


# --- how many days a film of N frames takes -------------------------------------------------------------------------------

def fit_frames(n: int) -> int:
    """The frame count Earth Studio is given: a film of 18,000 k + 1 frames loses its last frame (a part of one frame cannot
    be rendered, and esp_export would otherwise cut its parts off the 900-frame chunk grid)."""
    n = int(n)
    return n - 1 if n > 2 and n % DAILY_FRAMES == 1 else n


def part_frames(n_frames: int) -> list[int]:
    """Frames of each part esp_export makes of a film of n_frames (after fit_frames)."""
    n = fit_frames(n_frames)
    out = [DAILY_FRAMES] * (n // DAILY_FRAMES)
    if n % DAILY_FRAMES:
        out.append(n % DAILY_FRAMES)
    return out or [n]


def schedule(frames: list[int], used: int = 0, limit: int | None = None) -> list[int]:
    """The day (0 = today) each part is submitted on, as the worker plans it: a part goes in when it fits what is left of
    the day, otherwise it waits; the next day starts with the whole limit."""
    limit = DAILY_FRAMES if limit is None else int(limit)
    day_of = [-1] * len(frames)
    day, rem = 0, max(0, limit - int(used))
    while any(d < 0 for d in day_of):
        placed = False
        for i, n in enumerate(frames):
            if day_of[i] < 0 and n <= rem:
                day_of[i], rem, placed = day, rem - n, True
        if not placed and rem == limit:
            raise ValueError(f"a part of {max(frames)} frames can never fit the limit of {limit}")
        if any(d < 0 for d in day_of):
            day, rem = day + 1, limit
    return day_of


def plan_days(n_frames: int, used: int | None = None) -> dict:
    """{frames, parts, days, longWait, dailyFrames, filmMinPerDay, note}: what a film of n_frames asks of Earth Studio."""
    parts = part_frames(n_frames)
    days = max(schedule(parts, used_today() if used is None else used)) + 1
    long_wait = days > LONG_WAIT_DAYS
    note = (f"Earth Studio: about {days} day{'' if days == 1 else 's'} ({FILM_MIN_PER_DAY} minutes of film a day"
            f"{', counted per UTC day' if days > 1 else ''}){', long wait: a shorter tour would be quicker' if long_wait else ''}")
    return {"frames": fit_frames(n_frames), "parts": len(parts), "days": days, "longWait": long_wait,
            "dailyFrames": DAILY_FRAMES, "filmMinPerDay": FILM_MIN_PER_DAY, "note": note}


# --- which look: once per tour, at the stage's start ---------------------------------------------------------------------

def preview(flight_s: float, ce: dict | None = None, ledger=None) -> dict | None:
    """What the Review and the estimate say: None while Earth Studio is off or the 3D Tiles month has room for the tour;
    else plan_days(...) with "why" (the 3D Tiles figures)."""
    if not enabled():
        return None
    ce = ce or cesium_render.estimate_cesium_render(flight_s, ledger=ledger)
    left = ce.get("monthLeft")
    if (left is None or left > 0) and ce.get("withinFreeSessions"):
        return None
    why = (f"Google 3D Tiles has {left} root request{'' if left == 1 else 's'} left this month for the {ce['sessions']} "
           f"this tour needs" if left is not None else "Google 3D Tiles' month could not be read")
    return {**plan_days(ce["frames"]), "why": why}


def choice_path(jdir: Path) -> Path:
    return Path(jdir) / "earth-studio" / "choice.json"


def decide(jdir: Path, flight_s: float, *, ce: dict | None = None, ledger=None, now: datetime | None = None) -> dict:
    """{"backend": "cesium" | "earthstudio", "why"}. Earth Studio only with the switch on and the 3D Tiles month unable to
    carry this tour; once chosen it is written beside the tour and kept (a month turning over does not change the film's look
    half way). Writes nothing for cesium."""
    if not enabled():
        return {"backend": "cesium", "why": f"{SWITCH} is not earthstudio"}
    try:
        rec = json.loads(choice_path(jdir).read_text(encoding="utf-8"))
        if rec.get("backend") == "earthstudio":
            return {**rec, "kept": True}
    except (OSError, ValueError):
        pass
    pv = preview(flight_s, ce, ledger)
    if pv is None:
        return {"backend": "cesium", "why": "Google 3D Tiles has room this month"}
    rec = {"backend": "earthstudio", "why": pv["why"], "frames": pv["frames"], "days": pv["days"],
           "at": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")}
    p = choice_path(jdir)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(rec, indent=1), encoding="utf-8")
    tmp.replace(p)
    return rec


# --- the worker (tools/earthstudio-cdp.mjs) ---------------------------------------------------------------------------

def worker_args(mode: str, target: Path, *, profile: Path | None = None, quota: Path | None = None, close: bool = True) -> list[str]:
    """The worker's command line: always the profile and quota file named explicitly (never its own defaults)."""
    a = [mode, str(target), "--launch", "--profile", str(profile or profile_dir()), "--quota-file", str(quota or quota_file())]
    return a + (["--close"] if close else [])


def run_worker(args: list[str], *, log_path: Path | None = None, timeout_s: float = 1800.0) -> int:
    """Run the worker once behind data/locks/cpu.lock (one automated browser at a time), after the RAM check. The exit code:
    0 done, 10 not signed in (the browser is left open for it), anything else a failure."""
    free, _ = memguard.status()
    if free < MIN_FREE_GB:
        raise EarthStudioBlocked("memory", f"Earth Studio needs {MIN_FREE_GB:g} GB of free RAM before its browser starts; "
                                           f"{free:.1f} GB is free (it goes on by itself when there is room)")
    kw = {"creationflags": BELOW_NORMAL} if sys.platform == "win32" else {}
    out = open(log_path, "a", encoding="utf-8") if log_path else subprocess.DEVNULL
    try:
        with cpu("esrender", f"Earth Studio worker {args[0]}"):
            r = subprocess.run(["node", str(WORKER), *args], cwd=str(ROOT), stdout=out, stderr=subprocess.STDOUT,
                               timeout=timeout_s, **kw)
        return r.returncode
    except subprocess.TimeoutExpired:
        return 124
    finally:
        if log_path:
            out.close()


def load_jobs(es_dir: Path) -> dict:
    try:
        return (json.loads((Path(es_dir) / "esp-jobs.json").read_text(encoding="utf-8")).get("jobs")) or {}
    except (OSError, ValueError, AttributeError):
        return {}


def part_states(es_dir: Path, manifest: dict) -> list[dict]:
    """[{part, name, file, frames, mp4, job}]: mp4 is the downloaded render (found on disk, whatever the jobs file says)."""
    jobs = load_jobs(es_dir)
    out = []
    for p in manifest["parts"]:
        name = Path(p["file"]).stem
        out.append({"part": p["part"], "name": name, "file": p["file"], "frames": int(p["frames"]),
                    "startFrame": int(p["startFrame"]), "mp4": esp_ingest.find_part_mp4(Path(es_dir), p["file"]),
                    "job": (jobs.get(name) or {}).get("state")})
    return out


def drive(es_dir: Path, manifest: dict, *, runner=None, wait_min: float | None = None, poll_s: float = 300.0,
          sleep=time.sleep, clock=time.monotonic, progress=None) -> list[dict]:
    """Submit what the day's limit takes, then poll for up to wait_min minutes (JE_ES_WAIT_MIN, default 20) for the renders,
    downloading each. Returns part_states(). Raises EarthStudioBlocked for a missing sign-in or a worker that failed."""
    es_dir = Path(es_dir)
    log = es_dir / "worker.log"
    runner = runner or (lambda a: run_worker(a, log_path=log))
    wait_min = float(os.environ.get("JE_ES_WAIT_MIN") or 20) if wait_min is None else float(wait_min)

    def call(mode: str) -> None:
        rc = runner(worker_args(mode, es_dir))
        if rc == 10:
            raise EarthStudioBlocked("auth", "Earth Studio needs his Google sign-in: sign in in the Earth Studio browser window "
                                             "(its own profile); this stage goes on by itself afterwards")
        if rc != 0:
            raise EarthStudioBlocked("worker", f"the Earth Studio worker stopped (exit {rc}); its log is {log.name} in the tour's "
                                               "earth-studio folder")

    states = part_states(es_dir, manifest)
    if any(s["mp4"] is None and s["job"] != "failed" for s in states):
        call("submit")
    deadline = clock() + wait_min * 60.0
    while True:
        states = part_states(es_dir, manifest)
        waiting = [s for s in states if s["mp4"] is None and s["job"] in ("submitted", "unconfirmed", "submitting")]
        if not waiting:
            break
        if progress:
            progress(f"Earth Studio: {len(waiting)} part(s) in Google's queue")
        call("poll")
        states = part_states(es_dir, manifest)
        if all(s["mp4"] is not None or s["job"] not in ("submitted", "unconfirmed", "submitting") for s in states):
            break
        if clock() >= deadline:
            break
        sleep(poll_s)
    return part_states(es_dir, manifest)


def blocked_for(states: list[dict], now: datetime | None = None) -> EarthStudioBlocked | None:
    """None when every part is in; else what the stage is waiting for."""
    left = [s for s in states if s["mp4"] is None]
    if not left:
        return None
    got = len(states) - len(left)
    head = f"{got} of {len(states)} Earth Studio part(s) are in"
    failed = [s for s in left if s["job"] == "failed"]
    if failed:
        return EarthStudioBlocked("failed", f"{head}; Cloud Render failed {failed[0]['name']} (resubmitting spends the day's "
                                            "frames again: his word first)")
    queued = [s for s in left if s["job"] in ("submitted", "unconfirmed", "submitting")]
    deferred = [s for s in left if s["job"] is None]
    if queued and not deferred:
        return EarthStudioBlocked("rendering", f"{head}; {len(queued)} still rendering in Google's queue")
    reset = next_reset(now)
    hrs = max(0.0, (reset - (now or datetime.now(timezone.utc))).total_seconds() / 3600.0)
    return EarthStudioBlocked("quota", f"{head}; {len(deferred)} wait for the daily limit ({FILM_MIN_PER_DAY} minutes of film a "
                                       f"day, counted per UTC day): the next ones go in after {reset:%H:%M} UTC, in {hrs:.0f} h"
                                       + (f"; {len(queued)} more are rendering" if queued else ""))


# --- from a downloaded part to chunk MP4s ---------------------------------------------------------------------------------

def cut_cmd(mp4: Path, pattern: str, *, frames: int, fps: int, chunk_frames: int, start_number: int, w: int = W, h: int = H,
            crf: int = 18, preset: str = "medium", threads: int = 3) -> list[str]:
    """One pass: the part scaled to w x h (scale only, no crop: Earth Studio's attribution corner stays whole), exactly
    `frames` frames, a keyframe every chunk_frames, cut into chunk MP4s numbered from start_number (pattern has one %04d)."""
    n_chunks = max(1, math.ceil(frames / chunk_frames))
    vf = f"fps={int(fps)}:round=near,scale={w}:{h}:flags=lanczos,setsar=1"
    cmd = [ffmpeg_exe() or "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(mp4), "-an", "-vf", vf,
           "-frames:v", str(int(frames)), "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p",
           "-g", str(chunk_frames), "-keyint_min", str(chunk_frames), "-sc_threshold", "0",
           "-video_track_timescale", "90000", "-threads", str(threads), "-movflags", "+faststart"]
    if n_chunks == 1:
        return cmd + [pattern % start_number]
    cuts = ",".join(str(k * chunk_frames) for k in range(1, n_chunks))
    return cmd + ["-f", "segment", "-segment_frames", cuts, "-reset_timestamps", "1", "-segment_start_number", str(start_number),
                  "-segment_format_options", "movflags=+faststart", pattern]


def cut_part(state: dict, chunks_dir: Path, *, chunk_frames: int, fps: int, total_frames: int, crf: int = 18,
             preset: str = "medium", threads: int = 3, ffmpeg_fn=None, probe=esp_ingest.probe_video) -> list[Path]:
    """Cut one downloaded part into its chunk MP4s (global chunk numbers, 1-based) unless they are all on disk already;
    each is checked for its frame count before it takes its place. Returns the part's chunk paths."""
    if state["startFrame"] % chunk_frames:
        raise RuntimeError(f"part {state['name']} starts at frame {state['startFrame']}, off the {chunk_frames}-frame chunk grid")
    first = state["startFrame"] // chunk_frames + 1
    n = math.ceil(state["frames"] / chunk_frames)
    want = [chunks_dir / f"chunk-{first + k:04d}.mp4" for k in range(n)]
    if all(p.is_file() and p.stat().st_size > 0 for p in want):
        return want
    work = chunks_dir / f"_cut-{state['name']}"
    if work.exists():
        for f in work.iterdir():
            f.unlink()
    work.mkdir(parents=True, exist_ok=True)
    cmd = cut_cmd(state["mp4"], str(work / "chunk-%04d.mp4"), frames=state["frames"], fps=fps, chunk_frames=chunk_frames,
                  start_number=first, crf=crf, preset=preset, threads=threads)
    cesium_render._run_ffmpeg(cmd, f"cutting {state['name']} into {n} chunk(s)", ffmpeg_fn=ffmpeg_fn)
    for k, p in enumerate(want):
        src = work / p.name
        expect = min(chunk_frames, state["frames"] - k * chunk_frames)
        if not src.is_file() or src.stat().st_size == 0:
            raise RuntimeError(f"{state['name']}: chunk {p.name} was not made; the render has fewer than {state['frames']} frames?")
        pr = probe(src) if probe else None
        if pr and pr["frames"] and pr["frames"] != expect:
            raise RuntimeError(f"{state['name']}: {p.name} has {pr['frames']} frames, expected {expect} (the render is short or "
                               "its frame rate differs)")
    for p in want:
        (work / p.name).replace(p)
    for f in work.iterdir():
        f.unlink()
    work.rmdir()
    return want


# --- the whole tour ---------------------------------------------------------------------------------------------------

def render_csv(csv_path: Path, out_dir: Path, *, name: str | None = None, fps: int = 30, start_s: float = 0.0,
               seconds: float | None = None, chunk_frames: int = cesium_render.DEFAULT_CHUNK_FRAMES, step: int = 5,
               crf: int = 18, preset: str = "medium", threads: int = 3, dry_run: bool = False, progress=None,
               finisher_factory=None, runner=None, ffmpeg_fn=None, probe=esp_ingest.probe_video, wait_min: float | None = None,
               poll_s: float = 300.0, sleep=time.sleep, clock=time.monotonic) -> dict:
    """The Earth Studio twin of cesium_render.render_csv: same rows, same camera CSV, same chunk MP4s, same returned keys (plus
    source, filmName). Raises EarthStudioBlocked while parts are missing (sign-in, daily limit, Google's queue); the call
    after it goes on where it stopped."""
    csv_path, out_dir = Path(csv_path), Path(out_dir)
    orig_rows, src_fps = esp_export.load_rows(csv_path)
    rows = esp_export.slice_rows(esp_export.resample_rows(orig_rows, src_fps, fps), fps, start_s=start_s, seconds=seconds)
    if len(rows) < 2:
        raise ValueError("selected slice has fewer than 2 frames")
    rows = rows[:fit_frames(len(rows))]
    resampled = (len(rows) != len(orig_rows)) or start_s > 0.0 or seconds is not None
    out_csv_name = "camera-earthstudio-chase-v2.csv" if resampled else csv_path.name
    out_csv_path = (out_dir / out_csv_name) if resampled else csv_path
    stem = name or csv_path.parent.name or csv_path.stem
    n = len(rows)
    chunk_spans = {k + 1: (k * chunk_frames, min(chunk_frames, n - k * chunk_frames)) for k in range(math.ceil(n / chunk_frames))}
    plan = plan_days(n)
    summary = {"format": "vtour-earthstudio-render/1", "name": stem, "csv": out_csv_name, "csvPath": str(out_csv_path),
               "srcCsv": csv_path.name, "srcFps": src_fps, "fps": int(fps), "width": W, "height": H, "frames": n,
               "startS": float(start_s), "durationS": round((n - 1) / fps, 3), "chunks": len(chunk_spans),
               "chunkFrames": int(chunk_frames), "parts": plan["parts"], "days": plan["days"], "longWait": plan["longWait"],
               "source": "earth-studio", "filmName": "earthstudio-chase-v2.mp4", "credit": CREDIT,
               "film": str(out_dir / f"{stem}-earthstudio.mp4")}
    if dry_run:
        return {**summary, "dryRun": True, "note": plan["note"]}

    out_dir.mkdir(parents=True, exist_ok=True)
    chunks_dir = out_dir / "chunks"
    chunks_dir.mkdir(parents=True, exist_ok=True)
    if resampled:
        cesium_render.write_rows_csv(rows, out_csv_path)
    t0 = time.time()
    em = esp_export.export_csv(csv_path, out_dir, name=stem, fps=fps, step=step, max_frames=DAILY_FRAMES, start_s=start_s,
                               seconds=(n - 1) / fps)
    if em["totalFrames"] != n:
        raise RuntimeError(f"the export has {em['totalFrames']} frames, the film {n}")
    summary["hfovDeg"] = em["hfovDeg"]
    chunk_encode = n > FINISH_MIN_FRAMES and len(chunk_spans) > 1
    finisher = (finisher_factory(rows=rows, fps=fps, chunk_frames=chunk_frames, n_chunks=len(chunk_spans))
                if finisher_factory and chunk_encode else None)
    feed = cesium_render.OrderedFeed(finisher.add_chunk, chunk_spans) if finisher else None

    states = drive(out_dir, em, runner=runner, wait_min=wait_min, poll_s=poll_s, sleep=sleep, clock=clock,
                   progress=(lambda m: progress(0, n, m)) if progress else None)
    done = 0
    for st in states:       # every part that is in is cut now, in order; the finisher gets each chunk as it is made
        if st["mp4"] is None:
            continue
        for p in cut_part(st, chunks_dir, chunk_frames=chunk_frames, fps=fps, total_frames=n, crf=crf, preset=preset,
                          threads=threads, ffmpeg_fn=ffmpeg_fn, probe=probe):
            if feed:
                feed.offer(int(p.stem.split("-")[1]), p)
        done += st["frames"]
        if progress:
            progress(done, n, f"Earth Studio: {done}/{n} frames cut into chunks")
    blocked = blocked_for(states)
    if blocked:
        if finisher:
            finisher.wait()
        raise blocked

    chunk_mp4s = [chunks_dir / f"chunk-{k:04d}.mp4" for k in sorted(chunk_spans)]
    list_file = chunks_dir / "concat.txt"
    list_file.write_text("\n".join("file '" + p.resolve().as_posix().replace("'", "'\\''") + "'" for p in chunk_mp4s) + "\n",
                         encoding="utf-8")
    film = Path(summary["film"])
    tmp = film.with_suffix(".tmp.mp4")
    cesium_render._run_ffmpeg(cesium_render.concat_cmd(list_file, tmp), f"joining {film.name}", ffmpeg_fn=ffmpeg_fn)
    if tmp.exists():
        tmp.replace(film)
    fin = None
    if finisher:
        t_fin = time.time()
        rec = finisher.finish()
        fin = {"ok": rec is not None, "waitS": round(time.time() - t_fin, 1), "failed": finisher.failed,
               "upload": (rec or {}).get("upload")}
    wall = round(time.time() - t0, 1)
    manifest = {**summary, "renderWallS": wall, "msPerFrame": round(wall * 1000.0 / n, 1), "unloadedFrames": 0,
                "tiles3dSessions": 0, **({"finisher": fin} if fin else {})}
    (out_dir / "earthstudio-manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest
