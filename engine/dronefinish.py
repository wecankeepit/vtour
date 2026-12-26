"""Finish the drone film's delivery assets chunk by chunk while later chunks still render.

The old order was: render every chunk, join them, re-encode the whole film for delivery (webexport), cut it to fMP4
segments, decode the whole film again for each speed film, then upload ~17 GB. For Baltimore (2 h 20 min of film) that is
hours of work after the last frame (Codex's night: 2 h 56 min; the normal pipeline would need more). Now each finished
base chunk (engine/cesium_render.py chunk MP4, 900 frames) is handled as it appears, in a background thread:

    base chunk (crf 20)  ->  delivery encode (what webexport did to the whole film: scale, crf 24, IDR every
                             webexport.drone_gop frames)  ->  fMP4 cut with global segment numbers and times
    delivery chunk       ->  each speed film's frames (webexport.speed_keep's rule on the GLOBAL frame number, dwells
                             whole) -> encode -> fMP4 cut  (a speed film's unit is a group of chunks of at least
                             MIN_UNIT_FRAMES frames, so a x25 film does not get a 1 s segment per chunk)
    each cut unit        ->  uploaded to Storage right away (StorageUploader), never the manifest

Why the pixels are the same as the old route: the chunk is 900 frames and a keyframe falls every 15, so the keyframes sit
where the whole-film encode puts them; x264 at a constant quality sees the same frames in the same GOP structure. The
speed films pick the same frames (the same ffmpeg expression with the chunk's offset added to the frame number). What
differs is only the segment boundaries (a segment ends at each unit's end) and the bytes: the viewer's frames, frame
rate, speeds and camera path are untouched.

Times: ffmpeg's HLS muxer starts every cut at 0, so each unit's tfdt and sidx are shifted by the frames before it
(shift_times), and verify() (engine/fmp4seg.py) then checks the assembled film end to end: contiguous to the tick, the
frame count, an IDR at every segment.

finish() writes drone/finish.json (frames, per film segments.json and film.json under drone/seg and drone/speed/<key>/,
the same records the old route wrote). webexport sees it and skips the re-encode, the cut and the speed films. Nothing
here touches manifest.json: the manifest is written by webexport and uploaded last by webupload.

Failures never stop the render: a failed unit stops the finisher (failed says why), no finish.json is written, and
webexport does the work the old way. Resumable: state.json in the work folder records each unit with its source's
size and mtime; a rerun skips the units that are still valid.
"""
from __future__ import annotations

import hashlib
import json
import math
import queue
import shutil
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import fmp4seg

VERSION = 1
MIN_UNIT_FRAMES = 120     # a speed film's unit holds at least this many frames (4 s at 30 fps)
CRF = 24
MEM_WAIT_S = 900.0        # how long a step waits for free RAM before the finisher gives up (the old route then runs)
BELOW_NORMAL = 0x00004000


# --- times in an fMP4 segment ---------------------------------------------------------------------------------

def shift_times(b: bytes, ticks: int) -> bytes:
    """The segment with its tfdt (baseMediaDecodeTime) and its sidx (earliest presentation time) moved later by ticks."""
    if not ticks:
        return b
    buf = bytearray(b)
    for d, _e in fmp4seg._find(b, [b"sidx"]):
        ver = buf[d]
        p = d + 12  # version+flags, reference_ID, timescale
        if ver == 0:
            (v,) = struct.unpack_from(">I", buf, p)
            if v + ticks >= 2 ** 32:
                raise fmp4seg.SegmentError("sidx time overflows 32 bits")
            struct.pack_into(">I", buf, p, v + ticks)
        else:
            (v,) = struct.unpack_from(">Q", buf, p)
            struct.pack_into(">Q", buf, p, v + ticks)
    found = list(fmp4seg._find(b, [b"moof", b"traf", b"tfdt"]))
    if len(found) != 1:
        raise fmp4seg.SegmentError(f"expected one tfdt, found {len(found)}")
    d, _e = found[0]
    if buf[d] == 1:
        (v,) = struct.unpack_from(">Q", buf, d + 4)
        struct.pack_into(">Q", buf, d + 4, v + ticks)
    else:
        (v,) = struct.unpack_from(">I", buf, d + 4)
        if v + ticks >= 2 ** 32:
            raise fmp4seg.SegmentError("tfdt overflows 32 bits")
        struct.pack_into(">I", buf, d + 4, v + ticks)
    return bytes(buf)


def same_codec(init_a: bytes, init_b: bytes) -> bool:
    """Two init segments that decode the same: the same timescale and avcC (SPS/PPS); the btrt bitrate hint differs
    between cuts of different length and does not matter."""
    ia, ib = fmp4seg.read_init(init_a), fmp4seg.read_init(init_b)
    if ia["timescale"] != ib["timescale"] or ia["codecs"] != ib["codecs"]:
        return False
    path = [b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stsd", b"avc1", b"avcC"]
    (a0, a1), (b0, b1) = fmp4seg._one(init_a, path), fmp4seg._one(init_b, path)
    return init_a[a0:a1] == init_b[b0:b1]


# --- the speed films' frames -----------------------------------------------------------------------------------

def kept(k: float, factor: float) -> bool:
    """webexport._kept: frame k of a moving stretch stays in a film `factor` times faster."""
    return k - math.floor(k / factor) * factor < 1.0


def spans_of(frames: int, dwells: list[tuple[int, int, int]]) -> list[tuple[str, int, int]]:
    """[(kind, a, b)] move and dwell spans over the whole film, as webexport.speed_keep makes them."""
    spans, at = [], 0
    for a, b, _stop in sorted(dwells):
        if a > at:
            spans.append(("move", at, a))
        spans.append(("dwell", a, b))
        at = b
    if at < frames:
        spans.append(("move", at, frames))
    return spans


def kept_in(spans, factor: float, f0: int, f1: int) -> int:
    """How many frames of [f0, f1) a film `factor` times faster keeps."""
    n = 0
    for kind, a, b in spans:
        lo, hi = max(a, f0), min(b, f1)
        if lo >= hi:
            continue
        n += (hi - lo) if kind == "dwell" else sum(1 for g in range(lo, hi) if kept(g - a, factor))
    return n


def select_expr(spans, factor: float, f0: int, f1: int) -> str:
    """ffmpeg's select expression for [f0, f1) cut out of the film: the same terms as webexport.speed_keep, with the
    frame number n counted from f0 (n + f0 is the film's own)."""
    terms = []
    for kind, a, b in spans:
        lo, hi = max(a, f0), min(b, f1)
        if lo >= hi:
            continue
        x, y = lo - f0, hi - f0 - 1
        terms.append(f"between(n,{x},{y})" if kind == "dwell"
                     else f"between(n,{x},{y})*lt(mod(n{f0 - a:+d},{factor!r}),1)")
    return "+".join(terms)


# --- storage ----------------------------------------------------------------------------------------------------------

class StorageUploader:
    """Sends finished files to tours/<slug>/ in the bucket with webupload's own checks (an object that is already there
    with the same size and md5 is skipped). 3 files at a time. A failure is kept in `failed`, never raised: the upload
    stage of the pipeline sends whatever is missing afterwards."""

    def __init__(self, slug: str, out: Path, gcs=None, bucket: str = "your-project-id.firebasestorage.app", workers: int = 3,
                 log=print):
        self.slug, self.out, self.log, self.failed, self.sent, self.skipped = slug, Path(out), log, [], 0, 0
        self._gcs, self._bucket = gcs, bucket
        self._q: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._threads = [threading.Thread(target=self._run, daemon=True, name=f"finish-upload-{i}") for i in range(workers)]
        for t in self._threads:
            t.start()

    @property
    def gcs(self):
        if self._gcs is None:
            from .webupload import Gcs
            self._gcs = Gcs(self._bucket)
        return self._gcs

    def put(self, path: Path) -> None:
        self._q.put(Path(path))

    def _send(self, p: Path) -> None:
        from .webupload import TYPES, cache_control, md5_b64
        name = f"tours/{self.slug}/{p.relative_to(self.out).as_posix()}"
        g = self.gcs
        m = g.meta(name)
        if m and int(m.get("size", -1)) == p.stat().st_size and m.get("md5Hash") == md5_b64(p) \
                and (m.get("metadata") or {}).get("firebaseStorageDownloadTokens"):
            with self._lock:
                self.skipped += 1
            return
        g.upload(p, name, TYPES.get(p.suffix.lower(), "application/octet-stream"))
        with self._lock:
            self.sent += 1

    def _run(self) -> None:
        while True:
            p = self._q.get()
            try:
                if p is None:
                    return
                for attempt in range(3):
                    try:
                        self._send(p)
                        break
                    except Exception as e:  # noqa: BLE001 - a token that ran out or a dropped connection: try again
                        if attempt == 2:
                            with self._lock:
                                self.failed.append(f"{p.name}: {type(e).__name__}: {str(e)[:120]}")
                        else:
                            time.sleep(5 * (attempt + 1))
            finally:
                self._q.task_done()

    def drain(self) -> dict:
        self._q.join()
        return {"sent": self.sent, "skipped": self.skipped, "failed": list(self.failed)}

    def close(self) -> dict:
        r = self.drain()
        for _ in self._threads:
            self._q.put(None)
        return r


# --- the finisher -----------------------------------------------------------------------------------------------------

class Failed(RuntimeError):
    pass


def _src_stamp(p: Path) -> list:
    st = p.stat()
    return [st.st_size, round(st.st_mtime, 3)]


class Finisher:
    """add_chunk() each base chunk MP4 in order; finish() after the last one. See the module docstring."""

    def __init__(self, *, out: Path, work: Path, slug: str, fps: float, frames: int, chunk_frames: int, n_chunks: int,
                 dwells: list[tuple[int, int, int]], speeds: list[dict], gop: int, w: int = 1280, h: int = 720,
                 seg_s: float = fmp4seg.SEG_S, min_unit: int = MIN_UNIT_FRAMES, threads: int = 2, uploader=None,
                 ffmpeg_path: str | None = None, memcheck=None, background: bool = True, log=print):
        """speeds: [{"key", "factor"}] the films to make (timeline.tour_speeds' non-base entries). out: data/web/<slug>;
        work: scratch for delivery chunks and state; uploader: StorageUploader or anything with put(path) and drain();
        memcheck: called before each ffmpeg run (memguard.check); background False does each chunk inside add_chunk."""
        self.out, self.work, self.slug, self.fps, self.frames = Path(out), Path(work), slug, float(fps), int(frames)
        self.chunk_frames, self.n_chunks, self.dwells = int(chunk_frames), int(n_chunks), [tuple(d) for d in dwells]
        self.speeds = [{"key": s["key"], "factor": float(s["factor"])} for s in speeds]
        self.gop, self.w, self.h, self.seg_s, self.min_unit, self.threads = int(gop), int(w), int(h), float(seg_s), int(min_unit), int(threads)
        self.uploader, self.memcheck, self.log, self.background = uploader, memcheck, log, background
        self.ffmpeg_path = ffmpeg_path
        self.spans = spans_of(self.frames, self.dwells)
        self.failed: str | None = None
        self.work.mkdir(parents=True, exist_ok=True)
        self.config = {"version": VERSION, "fps": self.fps, "frames": self.frames, "chunkFrames": self.chunk_frames,
                       "chunks": self.n_chunks, "gop": self.gop, "w": self.w, "h": self.h, "crf": CRF, "segS": self.seg_s,
                       "minUnit": self.min_unit, "speeds": self.speeds,
                       "dwells": hashlib.sha1(json.dumps(self.dwells).encode()).hexdigest()}
        self.state = self._load_state()
        self._delivery: dict[int, Path] = {}     # chunk -> delivery MP4 still needed by a speed group
        self._pending = {s["key"]: [] for s in self.speeds}  # key -> [chunk index] not yet in a unit
        self._added = 0
        self._chunk_src: dict[int, Path] = {}
        self._chunk_first: dict[int, int] = {}
        self._chunk_n: dict[int, int] = {}
        self._q: queue.Queue = queue.Queue()
        self._thread = None
        if background:
            self._thread = threading.Thread(target=self._loop, daemon=True, name="drone-finisher")
            self._thread.start()

    # -- state ---------------------------------------------------------------------------------------------------------
    def _state_f(self) -> Path:
        return self.work / "state.json"

    def _load_state(self) -> dict:
        try:
            st = json.loads(self._state_f().read_text(encoding="utf-8"))
            if st.get("config") == self.config:
                return st
        except (OSError, ValueError):
            pass
        # another film, rule or chunking: what an earlier finisher made no longer fits
        shutil.rmtree(self.work, ignore_errors=True)
        for d in (self.out / "drone" / "seg", self.out / "drone" / "speed"):
            shutil.rmtree(d, ignore_errors=True)
        (self.out / "drone" / "finish.json").unlink(missing_ok=True)
        self.work.mkdir(parents=True, exist_ok=True)
        return {"config": self.config, "base": [], "speed": {s["key"]: [] for s in self.speeds}}

    def _save(self) -> None:
        tmp = self._state_f().with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state), encoding="utf-8")
        tmp.replace(self._state_f())

    # -- ffmpeg --------------------------------------------------------------------------------------------------------
    def _ffmpeg(self) -> str:
        return self.ffmpeg_path or fmp4seg.ffmpeg()

    def _run(self, cmd: list[str], what: str) -> None:
        if self.memcheck:
            waited = 0.0
            while True:   # a dip in free RAM (the render's own peak) waits, up to MEM_WAIT_S, rather than ending the finishing
                try:
                    self.memcheck(what)
                    break
                except RuntimeError as e:
                    if waited >= MEM_WAIT_S:
                        raise Failed(f"{what}: {e}") from None
                    time.sleep(15.0)
                    waited += 15.0
        kw = {"creationflags": BELOW_NORMAL} if sys.platform == "win32" else {}
        r = subprocess.run(cmd, capture_output=True, text=True, **kw)
        if r.returncode:
            raise Failed(f"{what}: ffmpeg exit {r.returncode}: {(r.stderr or '').strip()[-300:]}")

    def _encode(self, src: Path, dst: Path, vf: str, what: str, concat: bool = False) -> None:
        tmp = dst.with_suffix(".tmp.mp4")
        self._run([self._ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", *(["-f", "concat", "-safe", "0"] if concat else []),
                   "-i", str(src), "-an", "-vf", vf,
                   "-r", f"{self.fps:g}", "-c:v", "libx264", "-preset", "medium", "-crf", str(CRF), "-g", str(self.gop),
                   "-keyint_min", str(self.gop), "-sc_threshold", "0", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                   "-threads", str(self.threads), str(tmp)], what)
        tmp.replace(dst)

    def _frames_of(self, mp4: Path) -> int:
        return fmp4seg.probe_frames(mp4)[0]

    # -- one unit: cut an MP4 into numbered, time-shifted segments inside the final folder -------------------------------
    def _cut_unit(self, rel: str, mp4: Path, frames_before: int, number: int, first_unit: bool, frames: int) -> dict:
        """Cut mp4 (frames frames) into out/<rel>/NNNN.m4s from segment `number` on, its times moved by frames_before
        frames; returns the unit's record. The first unit also puts init.mp4 there."""
        dst = self.out / rel
        dst.mkdir(parents=True, exist_ok=True)
        tmp = self.work / "cut" / f"{rel.replace('/', '_')}-{number:05d}"
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        cmd = [self._ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(mp4.resolve()), "-map", "0:v:0", "-c", "copy",
               "-an", "-f", "hls", "-hls_time", f"{self.seg_s:g}", "-hls_playlist_type", "vod", "-hls_segment_type", "fmp4",
               "-hls_flags", "independent_segments", "-hls_segment_options", "movflags=+negative_cts_offsets:use_editlist=0",
               "-start_number", str(number), "-hls_fmp4_init_filename", "init.mp4", "-hls_segment_filename", "%04d.m4s",
               "index.m3u8"]
        r = subprocess.run(cmd, capture_output=True, text=True, cwd=tmp)
        if r.returncode:
            raise Failed(f"cut {rel} from segment {number}: {(r.stderr or '').strip()[-300:]}")
        init_b = (tmp / "init.mp4").read_bytes()
        init = fmp4seg.read_init(init_b)
        per = init["timescale"] / self.fps
        if abs(per - round(per)) > 1e-9:
            raise Failed(f"timescale {init['timescale']} is not a whole number of ticks per frame at {self.fps:g} fps")
        ticks = int(round(per)) * frames_before
        final_init = dst / "init.mp4"
        if first_unit:
            shutil.copyfile(tmp / "init.mp4", final_init)
        elif not same_codec(final_init.read_bytes(), init_b):
            raise Failed(f"{rel}: this cut's init differs from the first one's (codec parameters)")
        files = sorted(tmp.glob("*.m4s"))
        if not files or files[0].name != f"{number:04d}.m4s":
            raise Failed(f"{rel}: expected segments from {number:04d}.m4s, found {[f.name for f in files][:3]}")
        names, sizes = [], []
        for f in files:
            data = shift_times(f.read_bytes(), ticks)
            part = dst / (f.name + ".tmp")
            part.write_bytes(data)
            part.replace(dst / f.name)   # atomic: a finished file is whole
            names.append(f.name)
            sizes.append(len(data))
        shutil.rmtree(tmp, ignore_errors=True)
        if self.uploader:
            if first_unit:
                self.uploader.put(final_init)
            for n_ in names:
                self.uploader.put(dst / n_)
        return {"src": _src_stamp(mp4), "frames": frames, "files": names, "sizes": sizes, "number": number,
                "framesBefore": frames_before}

    # -- the chunk's work ----------------------------------------------------------------------------------------------
    def _next_number(self, units: list[dict]) -> int:
        return sum(len(u["files"]) for u in units)

    def _frames_before(self, units: list[dict]) -> int:
        return sum(u["frames"] for u in units)

    def _unit_valid(self, rel: str, u: dict) -> bool:
        d = self.out / rel
        return all((d / f).is_file() and (d / f).stat().st_size == s for f, s in zip(u["files"], u["sizes"]))

    def _deliv(self, c: int) -> Path:
        """Chunk c's delivery MP4 (what webexport did to the whole film), encoded now unless it is still there whole."""
        p = self.work / "base" / f"chunk-{c:04d}.mp4"
        if p.is_file() and p.stat().st_size > 0:
            return p
        p.parent.mkdir(parents=True, exist_ok=True)
        self._encode(self._chunk_src[c], p, f"scale={self.w}:{self.h},setsar=1", f"delivery chunk {c}")
        n = self._chunk_n[c]
        got = self._frames_of(p)
        if got != n:
            p.unlink(missing_ok=True)
            raise Failed(f"delivery chunk {c}: {got} frames, expected {n}")
        return p

    def process_chunk(self, index: int, start_frame: int, n_frames: int, mp4: Path) -> None:
        """Everything one finished base chunk allows (runs in the finisher's thread, or inline)."""
        stamp = _src_stamp(mp4)
        units = self.state["base"]
        unit = units[index - 1] if index - 1 < len(units) else None
        if unit and unit.get("chunkSrc") == stamp and self._unit_valid("drone/seg", unit):
            if self.uploader:
                for n_ in unit["files"]:
                    self.uploader.put(self.out / "drone" / "seg" / n_)
        else:
            del units[index - 1:]   # a changed chunk: everything after it was cut from a different film
            for k in self.state["speed"]:
                self.state["speed"][k] = [u for u in self.state["speed"][k] if u["lastChunk"] < index]
            u = self._cut_unit("drone/seg", self._deliv(index), self._frames_before(units), self._next_number(units),
                               not units, n_frames)
            u["chunkSrc"] = stamp
            units.append(u)
            self._save()
        self._speeds_for(index, start_frame, n_frames)
        self._cleanup(index)

    def _speeds_for(self, index: int, start_frame: int, n_frames: int) -> None:
        last = index == self.n_chunks
        for sp in self.speeds:
            key, factor = sp["key"], sp["factor"]
            pend = self._pending[key]
            pend.append(index)
            f0 = self._chunk_first[pend[0]]
            f1 = start_frame + n_frames
            n_kept = kept_in(self.spans, factor, f0, f1)
            if n_kept < self.min_unit and not last:
                continue
            units = self.state["speed"][key]
            rel = f"drone/speed/{key}"
            srcs = [_src_stamp(self._chunk_src[c]) for c in pend]
            unit = next((u for u in units if u["firstChunk"] == pend[0] and u["lastChunk"] == index), None)
            if unit and unit.get("srcs") == srcs and self._unit_valid(rel, unit):
                if self.uploader:
                    for n_ in unit["files"]:
                        self.uploader.put(self.out / rel / n_)
            else:
                units[:] = [u for u in units if u["lastChunk"] < pend[0]]
                mp4 = self.work / "speed" / f"{key}-{pend[0]:04d}-{index:04d}.mp4"
                mp4.parent.mkdir(parents=True, exist_ok=True)
                files = [self._deliv(c) for c in pend]
                vf = f"select='{select_expr(self.spans, factor, f0, f1)}',setpts=N/({self.fps:g}*TB)"
                if len(files) == 1:
                    self._encode(files[0], mp4, vf, f"speed {key} chunk {index}")
                else:
                    lst = mp4.with_suffix(".txt")
                    lst.write_text("".join("file '" + f.resolve().as_posix().replace("'", "'\\''") + "'\n" for f in files),
                                   encoding="utf-8")
                    self._encode(lst, mp4, vf, f"speed {key} chunks {pend[0]}-{index}", concat=True)
                got = self._frames_of(mp4)
                if got != n_kept:
                    mp4.unlink(missing_ok=True)
                    raise Failed(f"speed {key} chunks {pend[0]}-{index}: {got} frames, expected {n_kept}")
                u = self._cut_unit(rel, mp4, self._frames_before(units), self._next_number(units), not units, n_kept)
                u.update({"firstChunk": pend[0], "lastChunk": index, "srcs": srcs})
                units.append(u)
                self._save()
                mp4.unlink(missing_ok=True)
            self._pending[key] = []

    def _cleanup(self, index: int) -> None:
        """Delivery chunks no speed group still waits for are dropped (they can be encoded again if a rerun needs them)."""
        waiting = {c for p in self._pending.values() for c in p}
        for c in range(1, index + 1):
            if c not in waiting:
                (self.work / "base" / f"chunk-{c:04d}.mp4").unlink(missing_ok=True)

    # -- the thread ----------------------------------------------------------------------------------------------------
    def add_chunk(self, index: int, start_frame: int, n_frames: int, mp4: Path) -> None:
        """A finished base chunk (1-based index, in order). Returns at once when background."""
        self._chunk_src[index] = Path(mp4)
        self._chunk_first[index] = int(start_frame)
        self._chunk_n[index] = int(n_frames)
        self._added += 1
        if self.background:
            self._q.put((index, start_frame, n_frames, Path(mp4)))
        else:
            self._guarded(index, start_frame, n_frames, Path(mp4))

    def _guarded(self, index, start_frame, n_frames, mp4) -> None:
        if self.failed:
            return
        try:
            self.process_chunk(index, start_frame, n_frames, mp4)
        except Exception as e:  # noqa: BLE001 - never stops the render
            self.failed = f"chunk {index}: {type(e).__name__}: {str(e)[:300]}"
            self.log(f"[finisher] stopped: {self.failed}; the package stage will do the work the old way")

    def _loop(self) -> None:
        while True:
            item = self._q.get()
            try:
                if item is None:
                    return
                self._guarded(*item)
            finally:
                self._q.task_done()

    def wait(self) -> None:
        """Every chunk added so far is handled (or the finisher failed)."""
        if self.background:
            self._q.join()

    # -- the end -------------------------------------------------------------------------------------------------------
    def finish(self) -> dict | None:
        """After the last chunk: assemble segments.json and film.json, verify each film end to end, write finish.json.
        None when anything failed (the old route then runs); the uploads are drained either way."""
        self.wait()
        if self.background and self._thread:
            self._q.put(None)
        up = self.uploader.drain() if self.uploader else {}
        if self.failed:
            return None
        try:
            return self._assemble(up)
        except Exception as e:  # noqa: BLE001
            self.failed = f"assemble: {type(e).__name__}: {str(e)[:300]}"
            self.log(f"[finisher] stopped: {self.failed}")
            return None

    def _record(self, rel: str, units: list[dict], frames: int, extra: dict) -> dict:
        d = self.out / rel
        listed = {f for u in units for f in u["files"]}
        for f in d.glob("*.m4s"):
            if f.name not in listed:
                f.unlink()   # left by a unit that was cut again
        v = fmp4seg.verify(d, frames, self.fps)
        rec = {"format": "fmp4", "mime": f'video/mp4; codecs="{v["codecs"]}"', "init": f"{rel}/init.mp4",
               "files": [f"{rel}/{f}" for f in v["files"]], "starts": v["starts"], "durationS": v["durationS"],
               "durations": v["durations"], "frames": v["frames"], "fps": self.fps, "sizes": v["sizes"],
               "initBytes": (d / "init.mp4").stat().st_size,
               "from": {"finisher": VERSION, "units": len(units)},
               "how": "cut chunk by chunk while the film rendered (engine/dronefinish.py)", **extra}
        (d / "segments.json").write_text(json.dumps(rec, indent=1), encoding="utf-8")
        return rec

    def _assemble(self, up: dict) -> dict:
        from .webexport import speed_keep, speed_time_map
        base = self.state["base"]
        if len(base) != self.n_chunks or sum(u["frames"] for u in base) != self.frames:
            raise Failed(f"{len(base)} base units and {sum(u['frames'] for u in base)} frames, expected "
                         f"{self.n_chunks} and {self.frames}")
        out = {"version": VERSION, "frames": self.frames, "fps": self.fps, "config": self.config,
               "base": self._record("drone/seg", base, self.frames, {}), "speeds": {}, "upload": up}
        for sp in self.speeds:
            key, factor = sp["key"], sp["factor"]
            units = self.state["speed"][key]
            keep = speed_keep(self.frames, self.dwells, factor)
            if sum(u["frames"] for u in units) != keep["frames"]:
                raise Failed(f"speed {key}: {sum(u['frames'] for u in units)} frames, expected {keep['frames']}")
            rel = f"drone/speed/{key}"
            self._record(rel, units, keep["frames"], {})
            tmap, holds = speed_time_map(keep, self.fps)
            rec = {"key": key, "factor": factor, "fps": int(self.fps) if float(self.fps).is_integer() else self.fps,
                   "frames": keep["frames"], "durationS": round(keep["frames"] / self.fps, 3), "timeMap": tmap, "holds": holds,
                   "from": {"finisher": VERSION}}
            (self.out / rel / "film.json").write_text(json.dumps(rec), encoding="utf-8")
            out["speeds"][key] = rec
        (self.out / "drone").mkdir(parents=True, exist_ok=True)
        tmp = self.out / "drone" / "finish.json.tmp"
        tmp.write_text(json.dumps(out), encoding="utf-8")
        tmp.replace(self.out / "drone" / "finish.json")
        shutil.rmtree(self.work / "base", ignore_errors=True)
        return out


def prepared(out: Path, frames: int, fps: float, speeds: list[dict]) -> dict | None:
    """drone/finish.json when the finisher made this film: the same frame count and fps, every speed film asked for with
    its factor, and every file the records name present. Else None (webexport does the work itself)."""
    f = Path(out) / "drone" / "finish.json"
    try:
        rec = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if rec.get("version") != VERSION or int(rec.get("frames", -1)) != int(frames) or abs(float(rec.get("fps", 0)) - float(fps)) > 1e-3:
        return None
    for s in speeds:
        r = (rec.get("speeds") or {}).get(s["key"])
        if not r or abs(float(r["factor"]) - float(s["factor"])) > 1e-9:
            return None
    names = [rec["base"]["init"], *rec["base"]["files"]]
    for s in speeds:
        d = Path(out) / "drone" / "speed" / s["key"]
        sj = json.loads((d / "segments.json").read_text(encoding="utf-8")) if (d / "segments.json").is_file() else None
        if not sj:
            return None
        names += [sj["init"], *sj["files"]]
    return rec if all((Path(out) / n).is_file() for n in names) else None


def tourgen_factory(*, data: Path, slug: str, jdir: Path, upload: bool = True, background: bool = True, log=print):
    """The finisher_factory cesium_render.render_csv takes, for one tour (engine/tourgen.py): the speed films the tour's
    flight speed asks for (timeline.tour_speeds), the dwells from the camera rows the film follows, out = data/web/<slug>
    (where webexport expects drone/seg and drone/speed), scratch in data/web-aside/<slug>-finish. Returns None when the tour's
    flight speed is unknown (camera-msfs.json missing): the package stage then does everything the old way."""
    from . import memguard
    from .timeline import tour_speeds
    from .webexport import DRONE_H, DRONE_W, drone_gop, flight_mps

    def factory(rows, fps, chunk_frames, n_chunks):
        flight = flight_mps(jdir)
        if not flight:
            return None
        speeds = [{"key": sp["key"], "factor": sp["factor"]} for sp in tour_speeds(flight) if sp["film"] != "base"]
        runs: list[list[int]] = []
        for n, r in enumerate(rows):
            if r.get("phase") == "dwell":
                stop = int(r["stop"]) if r.get("stop") not in ("", None) else -1
                if runs and runs[-1][1] == n and runs[-1][2] == stop:
                    runs[-1][1] = n + 1
                else:
                    runs.append([n, n + 1, stop])
        out = Path(data) / "web" / slug
        up = StorageUploader(slug, out, log=log) if upload else None
        return Finisher(out=out, work=Path(data) / "web-aside" / f"{slug}-finish", slug=slug, fps=float(fps), frames=len(rows),
                        chunk_frames=chunk_frames, n_chunks=n_chunks, dwells=[tuple(x) for x in runs], speeds=speeds,
                        gop=drone_gop(fps), w=DRONE_W, h=DRONE_H, uploader=up, memcheck=memguard.check,
                        background=background, log=log)
    return factory
