"""Render a chase-camera CSV (`camera-msfs-chase-v2.csv`) locally via headless CesiumJS + Google Photorealistic 3D Tiles.

Personal exploratory comparator against MSFS 2024 (AirGPU) and Google Earth Studio Cloud Render.
Reuses `player/mesh.html` and `player/scripts/mesh_capture.mjs` (fixed noon lighting, deterministic tile
selection, waits for `tileset.tilesLoaded` on every frame, resumable per-frame JPEG capture, Google credits
burned into the output MP4).

    .venv\\Scripts\\python.exe -m engine.cesium_render <slug_or_csv>
        [--start-s 40] [--seconds 15] [--fps 30] [--w 1280] [--h 720] [--sse 8]
        [--player-url http://localhost:4174] [--swiftshader] [--dry-run]
        [--compare <other.mp4> --compare-label "Earth Studio"]
        [--publish]
"""
from __future__ import annotations

import argparse
import contextlib
import threading
import csv
import json
import math
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import chasefilm, esp_export, esp_ingest, fonts, memguard, tiles3d
from .bake360 import ffmpeg_exe
from . import procs
from .locks import cpu, gpu

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
DRIVER = ROOT / "player" / "scripts" / "mesh_capture.mjs"
DEFAULT_PLAYER_URL = "http://localhost:4174"
DEFAULT_W, DEFAULT_H = 1280, 720
DEFAULT_SSE = 8
DEFAULT_FPS = 30
DEFAULT_CHUNK_FRAMES = 900  # 30 s @ 30 fps per chunk: the unit of resume and of encoding (one chunk = one MP4)
EST_MS_PER_FRAME = 200.0    # measured 181.4 ms/frame @ 1280x720 SSE 8 on this PC (2026-11-26)
CHUNK_OVERHEAD_S = 45.0     # per chunk beyond rendering: the encode, the cache trim and the first view's pre-warm
FREE_SESSIONS_PER_MONTH = tiles3d.FREE_PER_MONTH  # free 3D Tiles root requests a month, per billing account
BELOW_NORMAL = 0x00004000


def drone_backend() -> str:
    """Active drone-film renderer: 'cesium' (local headless CesiumJS 3D Tiles, the default) or 'airgpu' (a flight simulator on a
    rented machine, only when JE_DRONE_BACKEND names it)."""
    v = (os.environ.get("JE_DRONE_BACKEND") or "cesium").strip().lower()
    return "airgpu" if v == "airgpu" else "cesium"


def env_config() -> dict:
    """CesiumJS render defaults, overridable via JE_CESIUM_* env vars or data/cesium-override.json."""
    def _int(key: str, default: int) -> int:
        raw = os.environ.get(key)
        return int(raw) if raw and raw.strip() else default
    raw_hfov = os.environ.get("JE_CESIUM_HFOV")
    hfov = float(raw_hfov) if raw_hfov and raw_hfov.strip() else None
    raw_sec = os.environ.get("JE_CESIUM_MAX_SECONDS")
    max_sec = float(raw_sec) if raw_sec and raw_sec.strip() else None
    cfg = {
        "fps": _int("JE_CESIUM_FPS", DEFAULT_FPS),
        "w": _int("JE_CESIUM_W", DEFAULT_W),
        "h": _int("JE_CESIUM_H", DEFAULT_H),
        "sse": _int("JE_CESIUM_SSE", DEFAULT_SSE),
        "hfov": hfov,
        "maxSeconds": max_sec,
        "chunkFrames": _int("JE_CESIUM_CHUNK_FRAMES", DEFAULT_CHUNK_FRAMES),
        "playerUrl": os.environ.get("JE_PLAYER_URL") or DEFAULT_PLAYER_URL,
        "swiftshader": (os.environ.get("JE_CESIUM_SWIFTSHADER") or "").strip().lower() in ("1", "true", "yes"),
    }
    ov_path = DATA / "cesium-override.json"
    if ov_path.is_file():
        try:
            ov = json.loads(ov_path.read_text(encoding="utf-8"))
            if isinstance(ov, dict):
                for k in ("fps", "w", "h", "sse", "chunkFrames"):
                    if ov.get(k) is not None:
                        cfg[k] = int(ov[k])
                for k in ("hfov", "maxSeconds"):
                    if k in ov:
                        cfg[k] = float(ov[k]) if ov[k] is not None else None
                if "swiftshader" in ov:
                    cfg["swiftshader"] = bool(ov["swiftshader"])
        except (OSError, ValueError, TypeError):
            pass
    return cfg


def estimate_cesium_render(flight_s: float, *, fps: int | None = None,
                           ms_per_frame: float = EST_MS_PER_FRAME,
                           chunk_frames: int | None = None, ledger=None) -> dict:
    """Rough local CesiumJS render time and Map Tiles root session count for a flight duration."""
    cfg = env_config()
    f = int(cfg["fps"] if fps is None else fps)
    ch = max(1, int(cfg["chunkFrames"] if chunk_frames is None else chunk_frames))
    frames = max(2, int(round(max(flight_s, 0.0) * f)) + 1)
    chunks = max(1, int(math.ceil(frames / ch)))
    # One 3D Tiles root request (a billed session) serves many consecutive chunks: a session is renewed after 2.5 h
    # (tiles3d.SESSION_RENEW_S), a chunk being its render time plus the encode and trim between chunks.
    chunk_s = min(frames, ch) * ms_per_frame / 1000.0 + CHUNK_OVERHEAD_S
    plan = tiles3d.session_plan(chunk_s, chunks)
    sessions = plan["sessions"]
    render_min = round(frames * ms_per_frame / 1000.0 / 60.0, 1)
    try:
        month_left = (ledger or tiles3d.Ledger()).left()
    except Exception:  # noqa: BLE001 - an unreadable ledger must not break the Review
        month_left = None
    return {
        "fps": f,
        "frames": frames,
        "chunks": chunks,
        "sessions": sessions,
        "chunksPerSession": plan["chunksPerSession"],
        "monthLeft": month_left,
        "withinFreeSessions": sessions <= (tiles3d.STOP_PER_MONTH if month_left is None else month_left),
        "renderMin": render_min,
        "usd": 0.0,
    }


def write_rows_csv(rows: list[dict], dst: Path) -> Path:
    """Write resampled/sliced camera rows to CSV preserving exact column order for webexport."""
    if not rows:
        raise ValueError("cannot write empty camera CSV")
    dst.parent.mkdir(parents=True, exist_ok=True)
    fields = list(rows[0].keys())
    with dst.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    return dst


def publish_to_journey(manifest: dict, jdir: Path) -> dict:
    """Copy rendered CesiumJS MP4 (and resampled CSV if any) into jdir and write tour-drone.json.

    When the rendered MP4 sits inside `jdir/cesium-3d` backed by another drive (e.g. an NTFS junction to E:),
    keep it in place and record the relative path (`cesium-3d/<file>`) so multi-GB films are never duplicated on C:.
    """
    jdir = Path(jdir)
    film_src = Path(manifest["film"])
    try:
        rel_in_jdir = film_src.relative_to(jdir).as_posix()
    except ValueError:
        rel_in_jdir = None
    cross_drive = bool(film_src.resolve().drive and jdir.resolve().drive
                       and film_src.resolve().drive.upper() != jdir.resolve().drive.upper())
    if rel_in_jdir and cross_drive:
        film_ref = rel_in_jdir
    else:
        dst = jdir / manifest.get("filmName", "cesium-chase-v2.mp4")
        if film_src.resolve() != dst.resolve():
            shutil.copy2(film_src, dst)
        film_ref = dst.name
    csv_name = manifest["csv"]
    csv_src = Path(manifest["csvPath"]) if manifest.get("csvPath") else None
    if csv_src and csv_src.is_file():
        csv_dst = jdir / csv_name
        if csv_src.resolve() != csv_dst.resolve():
            shutil.copy2(csv_src, csv_dst)
    source = manifest.get("source", "cesium-3d-tiles")   # engine/esrender.py's manifest says "earth-studio" and names its film
    esp_ingest.write_tour_drone(jdir, film_ref, csv_name, manifest["hfovDeg"], source=source)
    return {"film": film_ref, "csv": csv_name, "hfovDeg": manifest["hfovDeg"], "source": source}


def row_to_view(row: dict, idx: int, *, hfov_deg: float, near: float = 1.0) -> dict:
    """Convert one `camera-msfs-chase-v2.csv` row into a `mesh_capture.mjs` view dict."""
    alt_str = row.get("altEllipsoidM")
    h = float(alt_str) if alt_str not in (None, "") else float(row["altMslM"])
    return {
        "name": f"{idx:06d}",
        "lon": round(float(row["lon"]), 7),
        "lat": round(float(row["lat"]), 7),
        "h": round(h, 3),
        "heading": round(float(row["headingDeg"]), 3),
        "pitch": round(float(row["pitchDeg"]), 3),
        "roll": round(float(row.get("rollDeg") or 0.0), 3),
        "fov": round(float(hfov_deg), 3),
        "near": float(near),
    }


def build_chunks(rows: list[dict], *, hfov_deg: float, w: int = DEFAULT_W, h: int = DEFAULT_H,
                 sse: int = DEFAULT_SSE, quality: int = 92, max_settle_ms: int = 20000,
                 chunk_frames: int = DEFAULT_CHUNK_FRAMES) -> list[dict]:
    """Split rows into resumable `mesh_capture.mjs` job dicts."""
    if chunk_frames < 1:
        raise ValueError("chunk_frames must be >= 1")
    views = [row_to_view(r, i, hfov_deg=hfov_deg) for i, r in enumerate(rows)]
    chunks = []
    for a in range(0, len(views), chunk_frames):
        part = views[a:a + chunk_frames]
        chunks.append({
            "index": len(chunks) + 1,
            "startFrame": a,
            "endFrame": a + len(part) - 1,
            "job": {
                "w": int(w),
                "h": int(h),
                "sse": int(sse),
                "quality": int(quality),
                "maxSettleMs": int(max_settle_ms),
                "views": part,
            },
        })
    return chunks


def best_credit_line(capture_logs: list[dict]) -> str:
    """Choose the most frequent attribution string reported by Cesium's credit display."""
    counts: dict[str, int] = {}
    for lg in capture_logs:
        for text, n in (lg.get("credits") or {}).items():
            t = " ".join(str(text or "").split())
            if t:
                counts[t] = counts.get(t, 0) + int(n or 1)
    if not counts:
        return "Google"
    top = max(counts.items(), key=lambda kv: kv[1])[0]
    if "google" not in top.lower():
        top = f"Google · {top}"
    return top[:140]


def _esc_drawtext(text: str) -> str:
    return text.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\u2019")  # no escape for ' inside quotes: the text vanished


def _font_opt() -> str:
    p = Path("C:/Windows/Fonts/segoeui.ttf")
    if not p.is_file():
        p = Path("C:/Windows/Fonts/arial.ttf")
    if not p.is_file():
        p = Path(fonts.path() or p)
    return f"fontfile='{str(p).replace(chr(92), '/').replace(':', chr(92) + ':')}':" if p.is_file() else ""


_DRAWTEXT: dict[str, bool] = {}


def has_drawtext(ff: str | None) -> bool:
    """Whether this ffmpeg can write text itself (Homebrew's plain ffmpeg can't); asked once, True when it cannot say."""
    if ff not in _DRAWTEXT:
        try:
            out = subprocess.run([str(ff), "-hide_banner", "-filters"], capture_output=True, text=True, timeout=30).stdout
        except (OSError, subprocess.SubprocessError):
            out = ""
        _DRAWTEXT[ff] = " drawtext " in out or " overlay " not in out
    return _DRAWTEXT[ff]


def credit_png(frames_dir: Path, credit: str) -> Path:
    """The credit as a picture, for an ffmpeg without drawtext: the same small line on the same dark bar."""
    from PIL import Image, ImageDraw
    font = fonts.load(13)
    x0, _, x1, _ = font.getbbox(credit)
    w = min(1264, max(520, int(x1 - x0) + 14))
    im = Image.new("RGBA", (w, 22), (0, 0, 0, 122))
    ImageDraw.Draw(im).text((w - 6 - x1, 3), credit, font=font, fill=(255, 255, 255, 235))
    f = Path(frames_dir) / "credit.png"
    im.save(f)
    return f


def encode_cmd(frames_dir: Path, out: Path, *, fps: int, credit: str = "Google",
               crf: int = 20, preset: str = "medium", threads: int = 3,
               start_number: int | None = None, frames: int | None = None) -> list[str]:
    """Encode sequential `%06d.jpg` frames into an H.264 yuv420p MP4 with Google attribution bottom-right."""
    ff = ffmpeg_exe()
    drawn = has_drawtext(ff)
    cr = _esc_drawtext(credit)
    vf = (
        "setsar=1,"
        "drawbox=x=iw-min(iw-16\\,520)-10:y=ih-30:w=min(iw-16\\,520):h=22:color=black@0.48:t=fill,"
        f"drawtext={_font_opt()}text='{cr}':x=w-tw-16:y=h-25:fontsize=13:fontcolor=white@0.92"
    )
    cmd = [ff, "-y", "-hide_banner", "-loglevel", "error", "-framerate", str(int(fps))]
    if start_number is not None:
        cmd += ["-start_number", str(int(start_number))]
    cmd += ["-i", str(Path(frames_dir) / "%06d.jpg")]
    if not drawn:
        cmd += ["-i", str(credit_png(frames_dir, credit))]
    if frames is not None:
        cmd += ["-frames:v", str(int(frames))]
    cmd += [
        "-an", *(["-vf", vf] if drawn else ["-filter_complex", "[0:v]setsar=1[v];[v][1:v]overlay=W-w-10:H-30"]),
        "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
        "-pix_fmt", "yuv420p", "-video_track_timescale", "90000", "-movflags", "+faststart",
        "-threads", str(threads), str(out),
    ]
    return cmd


def concat_cmd(list_file: Path, out: Path) -> list[str]:
    """Lossless stream-copy concatenation of identically encoded chunk MP4s."""
    return [
        ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error",
        "-f", "concat", "-safe", "0", "-i", str(list_file),
        "-c", "copy", "-movflags", "+faststart", str(out),
    ]


def _run_ffmpeg(cmd: list[str], label: str, ffmpeg_fn=None) -> None:
    if ffmpeg_fn is not None:
        ffmpeg_fn(cmd)
        return
    with cpu("cesium_render", label):
        kw = {"creationflags": BELOW_NORMAL} if sys.platform == "win32" else {}
        r = subprocess.run(cmd, **kw)
        if r.returncode != 0:
            raise SystemExit(f"ffmpeg failed ({r.returncode}) while {label}")



class OrderedFeed:
    """Hands finished chunk MP4s to a sink (the finisher's add_chunk) strictly in chunk order, whoever made them: the PC's own
    chunks and the cloud workers' arrive in any order, the finisher's segment numbers and times run on from the chunk before. A
    chunk offered twice (the PC's cached path and the cloud's download both see it) is taken once."""

    def __init__(self, sink, spans: dict[int, tuple[int, int]]):
        self.sink, self.spans, self._lock = sink, spans, threading.Lock()
        self._have: dict[int, Path] = {}
        self._next = min(spans) if spans else 1

    def offer(self, index: int, mp4: Path) -> None:
        with self._lock:
            if index < self._next or index in self._have:
                return
            self._have[index] = Path(mp4)
            while self._next in self._have:
                start, n = self.spans[self._next]
                self.sink(self._next, start, n, self._have.pop(self._next))
                self._next += 1


class CaptureSession:
    """One headless Edge with ONE loaded Google 3D Tiles tileset (one billed root request, debited from
    engine/tiles3d.py by the driver before it launches) for many consecutive chunks:
    `node mesh_capture.mjs serve`, fed one job path per line, answering one "@@{json}" line per job. A fresh Edge per
    chunk (the old way) asked Google for a new root, a billed session, 900 frames at a time; a session lasts up to three
    hours, so we renew after tiles3d.SESSION_RENEW_S (2.5 h) and the cost is a few sessions per tour."""

    def __init__(self, *, w: int, h: int, sse: int, out_dir: Path, frames_dir: Path, player_url: str,
                 swiftshader: bool = False, tag: str = "session", popen=subprocess.Popen, clock=time.monotonic):
        self.w, self.h, self.sse = int(w), int(h), int(sse)
        self.out_dir, self.frames_dir, self.player_url = Path(out_dir), Path(frames_dir), player_url
        self.swiftshader, self.tag, self._popen, self._clock = swiftshader, tag, popen, clock
        self.proc = None
        self.t_open = None
        self.log_path = self.out_dir / f"{tag}.log"
        self._log = None
        self.jobs = 0

    def age_s(self) -> float:
        return 0.0 if self.t_open is None else self._clock() - self.t_open

    def _reply(self) -> dict:
        """Read driver output until its next "@@{json}" line; everything else goes to the log file."""
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise SystemExit(f"mesh_capture.mjs serve ended without answering; see {self.log_path}")
            if line.startswith("@@"):
                self._log.write(line)    # the per-chunk answers (timings, Edge memory) belong in the session log too
                self._log.flush()
                return json.loads(line[2:])
            self._log.write(line)
            self._log.flush()

    def open(self) -> dict:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.frames_dir.mkdir(parents=True, exist_ok=True)
        spec = self.out_dir / f"{self.tag}.json"
        spec.write_text(json.dumps({"w": self.w, "h": self.h, "sse": self.sse}), encoding="utf-8")
        env = {**os.environ, "JE_PLAYER_URL": self.player_url, "JE_PYTHON": sys.executable,
               "JE_TILES_WHO": "cesium_render"}
        if self.swiftshader:
            env["JE_ANGLE"] = "swiftshader"
        kw = {"creationflags": BELOW_NORMAL} if sys.platform == "win32" else {}
        self._log = self.log_path.open("a", encoding="utf-8")
        self.t_open = self._clock()
        self.proc = self._popen(["node", str(DRIVER), "serve", str(spec), str(self.frames_dir)], env=env,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", bufsize=1, cwd=str(ROOT), **kw)
        r = self._reply()
        if not r.get("ready"):
            self.close()
            raise SystemExit(f"mesh_capture.mjs serve did not become ready; see {self.log_path}")
        return r

    def run(self, job_path: Path) -> dict:
        """One chunk's job in the open session; raises SystemExit when the driver fails (the run resumes from disk)."""
        self.proc.stdin.write(f"{job_path}" + chr(10))
        self.proc.stdin.flush()
        r = self._reply()
        self.jobs += 1
        if not r.get("ok"):
            raise SystemExit(f"mesh_capture.mjs serve failed on {Path(job_path).name}"
                             f"{' (session too old, renew)' if r.get('renew') else ''}: {r.get('error', '')[:200]}; see {self.log_path}")
        return r

    def close(self) -> None:
        p, self.proc = self.proc, None
        if p is not None:
            try:
                p.stdin.write("quit" + chr(10))
                p.stdin.flush()
            except (OSError, ValueError):
                pass
            try:
                p.wait(timeout=60)
            except subprocess.TimeoutExpired:
                if sys.platform == "win32":
                    subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True)
                else:
                    procs.kill_tree(p.pid)
        if self._log is not None:
            self._log.close()
            self._log = None


def render_csv(csv_path: Path, out_dir: Path, *, name: str | None = None, fps: int = 30,
               start_s: float = 0.0, seconds: float | None = None,
               w: int = DEFAULT_W, h: int = DEFAULT_H, sse: int = DEFAULT_SSE,
               hfov_deg: float | None = None, quality: int = 92,
               chunk_frames: int = DEFAULT_CHUNK_FRAMES, player_url: str = DEFAULT_PLAYER_URL,
               swiftshader: bool = False, crf: int = 20, preset: str = "medium",
               threads: int = 3, min_free_gb: float = 1.5, dry_run: bool = False,
               chunk_encode: bool | None = None,
               progress=None, driver_fn=None, ffmpeg_fn=None, session_factory=None, finisher_factory=None, cloud_factory=None) -> dict:
    """Capture Google Photorealistic 3D Tiles frames in headless CesiumJS and encode to MP4."""
    csv_path = Path(csv_path)
    out_dir = Path(out_dir)
    orig_rows, src_fps = esp_export.load_rows(csv_path)
    rows = esp_export.resample_rows(orig_rows, src_fps, fps)
    rows = esp_export.slice_rows(rows, fps, start_s=start_s, seconds=seconds)
    if len(rows) < 2:
        raise ValueError("selected slice has fewer than 2 frames")
    resampled = (len(rows) != len(orig_rows)) or (start_s > 0.0) or (seconds is not None)
    out_csv_name = "camera-cesium-chase-v2.csv" if resampled else csv_path.name
    out_csv_path = (out_dir / out_csv_name) if resampled else csv_path

    hfov = round(chasefilm.crop_hfov("1360:765:280:157") if hfov_deg is None else float(hfov_deg), 2)
    chunks = build_chunks(rows, hfov_deg=hfov, w=w, h=h, sse=sse, quality=quality, chunk_frames=chunk_frames)
    # Chunk-encode long renders (>60 s) so raw JPEGs never pile up to tens of GB on C:.
    if chunk_encode is None:
        env_ce = (os.environ.get("JE_CESIUM_CHUNK_ENCODE") or "").strip().lower()
        chunk_encode = (env_ce in ("1", "true", "yes")) or (len(rows) > 1800 and len(chunks) > 1)
    stem = name or csv_path.parent.name or csv_path.stem
    # The delivery film, segments, speed films and their upload are made chunk by chunk while later chunks render
    # (engine/dronefinish.py), only for a film that is chunk-encoded: a short one is finished after the render as before.
    finisher = finisher_factory(rows=rows, fps=fps, chunk_frames=chunk_frames, n_chunks=len(chunks))         if (finisher_factory and chunk_encode and not dry_run) else None
    frames_dir = out_dir / "frames"
    chunks_dir = out_dir / "chunks"
    film_path = out_dir / f"{stem}-cesium.mp4"

    summary = {
        "format": "vtour-cesium-render/1",
        "name": stem,
        "csv": out_csv_name,
        "csvPath": str(out_csv_path),
        "srcCsv": csv_path.name,
        "srcFps": src_fps,
        "fps": int(fps),
        "width": int(w),
        "height": int(h),
        "sse": int(sse),
        "hfovDeg": hfov,
        "frames": len(rows),
        "startS": float(start_s),
        "durationS": round((len(rows) - 1) / fps, 3),
        "chunks": len(chunks),
        "chunkFrames": int(chunk_frames),
        "chunkEncode": bool(chunk_encode),
        "playerUrl": player_url,
        "swiftshader": bool(swiftshader),
        "film": str(film_path),
    }
    if dry_run:
        return {**summary, "dryRun": True}

    out_dir.mkdir(parents=True, exist_ok=True)
    frames_dir.mkdir(parents=True, exist_ok=True)
    if chunk_encode:
        chunks_dir.mkdir(parents=True, exist_ok=True)
    if resampled:
        write_rows_csv(rows, out_csv_path)

    # Check free RAM before launching headless Edge unless a test stub driver is passed.
    if driver_fn is None:
        free, _ = memguard.status()
        if free < min_free_gb:
            raise memguard.MemoryGuard(
                f"cesium_render start: free RAM {free:.2f} GB under {min_free_gb:g} GB; refusing to launch headless Edge"
            )

    # Accelerated tour (engine/cloudrender.py): the cloud's chunks are downloaded by a poller thread into chunks_dir and go to the
    # finisher in chunk order beside the PC's own; the PC renders its own list, then the cloud's chunks that are not done.
    feed = OrderedFeed(finisher.add_chunk, {c["index"]: (c["startFrame"], len(c["job"]["views"])) for c in chunks}) if finisher else None
    cloud = None
    if cloud_factory and chunk_encode:
        cloud = cloud_factory(chunk_jobs={c["index"]: c["job"] for c in chunks}, chunks_dir=chunks_dir, n_chunks=len(chunks),
                              on_chunk=(lambda i, mp4: feed.offer(i, mp4)) if feed else None)
    poll_stop = threading.Event()
    poller = None
    if cloud is not None:
        def poll_loop():
            while not poll_stop.wait(20.0):
                try:
                    st = cloud.poll()
                    cloud.replace_dead()
                    if progress:
                        progress(sum(len(c["job"]["views"]) for c in chunks if cloud.present(c["index"])), len(rows),
                                 f"Cesium 3D: cloud {st['cloudDone']} of {st['cloudTotal']} chunks, ${st['spentUsd']:.2f} of ${st['capUsd']:.2f}"
                                 + (", capped" if st["capped"] else ""))
                except Exception as e:  # noqa: BLE001 - the PC carries on alone whatever the cloud does
                    if progress:
                        progress(0, len(rows), f"Cesium 3D: cloud poll failed ({type(e).__name__}: {str(e)[:80]}); the PC carries on")
        poller = threading.Thread(target=poll_loop, daemon=True, name="cloud-poller")
        poller.start()

    def feed_chunk(ch, mp4):
        if feed:
            feed.offer(ch["index"], mp4)
        elif finisher:
            finisher.add_chunk(ch["index"], ch["startFrame"], len(ch["job"]["views"]), mp4)

    def chunk_order():
        """The chunks in the order the PC works them. Alone: all of them. With a cloud job: its own list, but a gone worker's lowest missing
        chunk is taken in step with it (whichever index is lower goes first, so the finisher keeps moving); when its own list is done,
        a gone worker's lowest missing chunk, else the HIGHEST chunk of the live workers' lists that is not done, until every chunk is here."""
        if cloud is None:
            yield from chunks
            return
        by = {c["index"]: c for c in chunks}
        own = [c["index"] for c in chunks if cloud.mine(c["index"])]
        while own:
            g = cloud.peek_gone()
            if g is not None and g < own[0]:
                cloud.claim(g)
                yield by[g]
                cloud.mark_done_by_pc(g)
            else:
                yield by[own.pop(0)]
        while True:
            i = cloud.next_steal()
            if i is None:
                if cloud.all_present():
                    return
                time.sleep(5.0)          # a chunk is on its way from a worker
                continue
            yield by[i]
            cloud.mark_done_by_pc(i)

    t0 = time.time()
    capture_logs = []
    done_frames = 0
    chunk_mp4s: list[Path] = []
    # One Edge and one 3D Tiles root request serve many consecutive chunks (CaptureSession), renewed before Google's
    # three hours end; a stub driver_fn (tests) is called per chunk as before.
    sess = None
    gpu_hold = contextlib.ExitStack()
    sessions_opened = 0
    last_chunk_s = len(chunks[0]["job"]["views"]) * EST_MS_PER_FRAME / 1000.0 + CHUNK_OVERHEAD_S
    factory = session_factory or (lambda **kw: CaptureSession(**kw))
    try:
        for ch in chunk_order():
            ch_mp4 = chunks_dir / f"chunk-{ch['index']:04d}.mp4"
            if chunk_encode and ch_mp4.is_file() and ch_mp4.stat().st_size > 0:
                chunk_mp4s.append(ch_mp4)
                done_frames += len(ch["job"]["views"])
                feed_chunk(ch, ch_mp4)
                if progress:
                    progress(done_frames, len(rows),
                             f"Cesium 3D: {done_frames}/{len(rows)} frames (chunk {ch['index']}/{len(chunks)} mp4 cached)")
                continue
            # Skip headless capture if every frame JPEG of this chunk is already present (resumable).
            have_jpegs = all((frames_dir / f"{v['name']}.jpg").is_file() for v in ch["job"]["views"])
            ch_logs: list[dict] = []
            if not have_jpegs:
                if driver_fn is None:
                    memguard.check(f"cesium_render chunk {ch['index']}/{len(chunks)}")
                if progress:
                    progress(done_frames, len(rows),
                             f"Cesium 3D: rendering chunk {ch['index']}/{len(chunks)} ({done_frames}/{len(rows)} frames)")
                job_path = out_dir / f"chunk-{ch['index']:02d}.job.json"
                job_path.write_text(json.dumps(ch["job"]), encoding="utf-8")
                if driver_fn is not None:
                    lg = driver_fn(ch["job"], frames_dir)
                    if isinstance(lg, dict):
                        capture_logs.append(lg)
                        ch_logs.append(lg)
                else:
                    # Renew the session (a new root request) only when this chunk would not end inside its window.
                    if sess is not None and tiles3d.needs_renewal(sess.age_s(), last_chunk_s):
                        sess.close()
                        sess = None
                        gpu_hold.close()      # no Edge of ours is alive now; the next session takes the lock again
                    # The gpu lock is held for the whole session, not per chunk: the Edge that stays open between
                    # chunks would look to the lock like a foreign GPU job (engine.locks.other_gpu_jobs). The cpu lock
                    # stays per chunk (the encode between chunks takes it too and it is not reentrant).
                    with cpu("cesium_render", f"chunk {ch['index']}/{len(chunks)} of {stem}"):
                        t_chunk = time.time()
                        if sess is None:
                            if not swiftshader:
                                gpu_hold.enter_context(gpu("cesium_render", f"session of {stem} from chunk {ch['index']}"))
                            sessions_opened += 1
                            sess = factory(w=w, h=h, sse=sse, out_dir=out_dir, frames_dir=frames_dir, player_url=player_url,
                                           swiftshader=swiftshader, tag=f"session-{sessions_opened:02d}")
                            sess.open()
                        sess.run(job_path)
                        last_chunk_s = time.time() - t_chunk + CHUNK_OVERHEAD_S
                    cl = frames_dir / "capture-log.json"
                    if cl.is_file():
                        try:
                            lg = json.loads(cl.read_text(encoding="utf-8"))
                            capture_logs.append(lg)
                            ch_logs.append(lg)
                        except ValueError:
                            pass
            if chunk_encode:
                missing_ch = [v["name"] for v in ch["job"]["views"] if not (frames_dir / f"{v['name']}.jpg").is_file()]
                if missing_ch:
                    raise RuntimeError(f"chunk {ch['index']}: missing {len(missing_ch)} frame(s), first={missing_ch[0]}.jpg")
                ch_credit = best_credit_line(ch_logs or capture_logs)
                ch_tmp = ch_mp4.with_suffix(".tmp.mp4")
                cmd = encode_cmd(
                    frames_dir, ch_tmp, fps=fps, credit=ch_credit, crf=crf, preset=preset, threads=threads,
                    start_number=ch["startFrame"], frames=len(ch["job"]["views"]),
                )
                _run_ffmpeg(cmd, f"encoding {ch_mp4.name}", ffmpeg_fn=ffmpeg_fn)
                if ch_tmp.exists():
                    ch_tmp.replace(ch_mp4)
                # Prune this chunk's JPEGs immediately once its MP4 is safely on disk.
                for v in ch["job"]["views"]:
                    (frames_dir / f"{v['name']}.jpg").unlink(missing_ok=True)
                chunk_mp4s.append(ch_mp4)
                feed_chunk(ch, ch_mp4)   # (the finisher's thread of its own: the next chunk renders while this one is finished)
            done_frames += len(ch["job"]["views"])
            if progress:
                progress(done_frames, len(rows),
                         f"Cesium 3D: {done_frames}/{len(rows)} frames (chunk {ch['index']}/{len(chunks)})")
    finally:
        poll_stop.set()
        if poller is not None:
            poller.join(timeout=30)
        if sess is not None:
            sess.close()
        gpu_hold.close()
        cloud_rec = cloud.close("render ended") if cloud is not None else None
    if cloud is not None:   # every chunk is on disk now (the PC's and the workers'): all to the finisher, in order, once each
        chunk_mp4s = [chunks_dir / f"chunk-{c['index']:04d}.mp4" for c in chunks]
        for c in chunks:
            feed_chunk(c, chunks_dir / f"chunk-{c['index']:04d}.mp4")
    chunk_mp4s = sorted(set(chunk_mp4s))

    credit = best_credit_line(capture_logs)
    tmp = film_path.with_suffix(".tmp.mp4")
    if chunk_encode:
        if progress:
            progress(len(rows), len(rows), f"Cesium 3D: concatenating {len(chunk_mp4s)} chunk MP4s")
        list_file = chunks_dir / "concat.txt"
        lines = ["file '" + p.resolve().as_posix().replace("'", "'\\''") + "'" for p in chunk_mp4s]
        list_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        _run_ffmpeg(concat_cmd(list_file, tmp), f"concatenating {film_path.name}", ffmpeg_fn=ffmpeg_fn)
    else:
        missing = [i for i in range(len(rows)) if not (frames_dir / f"{i:06d}.jpg").is_file()]
        if missing:
            raise RuntimeError(f"missing {len(missing)} captured frame(s), first={missing[0]:06d}.jpg")
        if progress:
            progress(len(rows), len(rows), f"Cesium 3D: encoding {len(rows)} frames to MP4")
        cmd = encode_cmd(frames_dir, tmp, fps=fps, credit=credit, crf=crf, preset=preset, threads=threads)
        _run_ffmpeg(cmd, f"encoding {film_path.name}", ffmpeg_fn=ffmpeg_fn)
    if tmp.exists():
        tmp.replace(film_path)
    fin = None
    if finisher:
        t_fin = time.time()
        rec = finisher.finish()   # waits for the last chunk's delivery cut and uploads; None: the package stage does it
        fin = {"ok": rec is not None, "waitS": round(time.time() - t_fin, 1), "failed": finisher.failed,
               "upload": (rec or {}).get("upload")}
        if progress:
            progress(len(rows), len(rows), "Cesium 3D: segments and speed films " + ("ready" if rec else "left to the package stage"))

    wall_s = round(time.time() - t0, 1)
    unloaded = sum(len(lg.get("unloaded") or []) for lg in capture_logs)
    manifest = {
        **summary,
        "credit": credit,
        "renderWallS": wall_s,
        "msPerFrame": round(wall_s * 1000.0 / len(rows), 1),
        "unloadedFrames": unloaded,
        "tiles3dSessions": sessions_opened,   # root requests this run made (each debited from engine/tiles3d.py)
        **({"finisher": fin} if fin else {}),
        **({"cloud": cloud_rec} if cloud_rec else {}),
    }
    (out_dir / "cesium-manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("target", help="Tour slug under data/journeys/<slug> or path to camera-msfs-chase-v2.csv")
    ap.add_argument("--out-dir", type=Path, default=None, help="Output dir (default: <journey>/cesium-3d)")
    ap.add_argument("--name", default=None)
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--start-s", type=float, default=0.0)
    ap.add_argument("--seconds", type=float, default=None)
    ap.add_argument("--w", type=int, default=DEFAULT_W)
    ap.add_argument("--h", type=int, default=DEFAULT_H)
    ap.add_argument("--sse", type=int, default=DEFAULT_SSE, help="Maximum screen-space error (8=sharp, 16=faster)")
    ap.add_argument("--hfov", type=float, default=None, help="Horizontal FOV in degrees (default: 72.04)")
    ap.add_argument("--chunk-frames", type=int, default=DEFAULT_CHUNK_FRAMES)
    ap.add_argument("--player-url", default=os.environ.get("JE_PLAYER_URL", DEFAULT_PLAYER_URL))
    ap.add_argument("--swiftshader", action="store_true", help="Software WebGL on CPU (leaves GPU free)")
    ap.add_argument("--crf", type=int, default=20)
    ap.add_argument("--threads", type=int, default=3)
    ap.add_argument("--data", type=Path, default=DATA)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--publish", action="store_true", help="Copy into journey folder and write tour-drone.json")
    ap.add_argument("--compare", type=Path, default=None, help="Optional second MP4 to place beside the Cesium render")
    ap.add_argument("--compare-label", default="Earth Studio", help="Label for --compare video")
    ap.add_argument("--compare-out", type=Path, default=None)
    a = ap.parse_args(argv)

    csv_path, default_es, default_name = esp_export.resolve_csv(a.target, data_dir=a.data)
    out_dir = a.out_dir or (default_es.parent / "cesium-3d")
    res = render_csv(
        csv_path, out_dir, name=a.name or default_name, fps=a.fps, start_s=a.start_s, seconds=a.seconds,
        w=a.w, h=a.h, sse=a.sse, hfov_deg=a.hfov, chunk_frames=a.chunk_frames,
        player_url=a.player_url, swiftshader=a.swiftshader, crf=a.crf, threads=a.threads, dry_run=a.dry_run,
    )
    print(json.dumps(res, indent=2))
    if a.dry_run:
        return

    if a.publish:
        pub = publish_to_journey(res, csv_path.parent)
        print(f"[cesium_render] published {pub['film']} ({pub['csv']}) + tour-drone.json")

    if a.compare:
        comp_out = a.compare_out or (out_dir / f"{res['name']}-compare.mp4")
        esp_ingest.side_by_side(
            Path(res["film"]), a.compare, comp_out,
            left_label=f"Cesium 3D (SSE {a.sse})", right_label=a.compare_label, fps=a.fps, threads=a.threads,
        )
        print(f"[cesium_render] side-by-side comparator written: {comp_out}")


if __name__ == "__main__":
    main()
