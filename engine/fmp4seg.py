"""The drone film as short fragmented-MP4 segments for Media Source Extensions (webexport's drone part).

Why: Chrome's media loader keeps several unread range responses of a long drone.mp4 open on the one HTTP/2
connection to Firebase Storage; three of them exhaust the connection's flow-control window and every other
request (panos, clips) hangs. The player fetches whole segments instead and appends them to a SourceBuffer.

    drone/seg/init.mp4        ftyp + moov (no edit list)
    drone/seg/NNNN.m4s        styp + sidx + moof + mdat, about SEG_S seconds each, each opening on an IDR frame
    drone/seg/segments.json   the manifest's drone.segments plus what it was cut from

The cut is a remux (-c copy, no re-encode): webexport's drone.mp4 is libx264 with a closed GOP and an IDR every
DRONE_GOP_S (webexport.drone_gop: 15 frames at 30 fps, 30 at 60), so ffmpeg's HLS fMP4 muxer cuts it at the first IDR after each SEG_S. Composition offsets
are written signed (trun version 1, movflags negative_cts_offsets) and without an edit list (use_editlist=0),
so a frame's presentation time is exactly tfdt + its offset, the way MSE reads it: the IDR that opens a
segment has offset 0 and the segments tile the film's own timeline (frame k at k / fps).

starts[] and durationS are measured from the written boxes (tfdt, trun), never assumed. verify() also checks
that each segment's first sample holds an IDR NAL and is the earliest presented frame of its segment, that
the segments are contiguous to the tick, that the frame count matches the source, and reads the codecs
string from the init's avcC (avc1.PPCCLL).

    .venv\\Scripts\\python -m engine.fmp4seg <data/web/<slug>> [--seg-s 4]   cut drone/drone.mp4 and add
                                                                             drone.segments to manifest.json
"""
from __future__ import annotations

import argparse
import json
import shutil
import struct
import subprocess
import time
from pathlib import Path

SEG_S = 4.0
CONTAINER = (b"moov", b"trak", b"mdia", b"minf", b"stbl", b"moof", b"traf", b"edts", b"mvex")


class SegmentError(RuntimeError):
    pass


# --- ISO BMFF boxes ----------------------------------------------------------------------------------------------

def _boxes(b: bytes, off: int = 0, end: int | None = None):
    end = len(b) if end is None else end
    while off + 8 <= end:
        size, typ = struct.unpack(">I4s", b[off:off + 8])
        hdr = 8
        if size == 1:
            size = struct.unpack(">Q", b[off + 8:off + 16])[0]
            hdr = 16
        elif size == 0:
            size = end - off
        if size < hdr or off + size > end:
            raise SegmentError(f"bad box {typ!r} at {off}")
        yield typ, off + hdr, off + size
        off += size


def _find(b: bytes, path: list[bytes], off: int = 0, end: int | None = None):
    """Payload spans (start, end) of every box at path."""
    head, *rest = path
    for typ, d, e in _boxes(b, off, end):
        if typ != head:
            continue
        if not rest:
            yield d, e
        else:
            skip = {b"stsd": 8, b"avc1": 78}.get(typ, 0)
            yield from _find(b, rest, d + skip, e)


def _one(b: bytes, path: list[bytes]) -> tuple[int, int]:
    found = list(_find(b, path))
    if len(found) != 1:
        raise SegmentError(f"expected one {'/'.join(p.decode() for p in path)}, found {len(found)}")
    return found[0]


def read_init(b: bytes) -> dict:
    d, _ = _one(b, [b"moov", b"trak", b"mdia", b"mdhd"])
    ts = struct.unpack(">I", b[d + 12:d + 16] if b[d] == 0 else b[d + 20:d + 24])[0]
    a, _ = _one(b, [b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stsd", b"avc1", b"avcC"])
    codecs = "avc1.%02x%02x%02x" % tuple(b[a + 1:a + 4])
    nal_len = (b[a + 4] & 3) + 1
    trex = list(_find(b, [b"moov", b"mvex", b"trex"]))
    dflt = {}
    if trex:
        t, _ = trex[0]
        dflt = dict(zip(("track", "desc", "dur", "size", "flags"), struct.unpack(">IIIII", b[t + 4:t + 24])))
    return {"timescale": ts, "codecs": codecs, "nalLength": nal_len, "editList": bool(list(_find(b, [b"moov", b"trak", b"edts"]))),
            "trex": dflt}


def read_segment(b: bytes, init: dict) -> dict:
    """Samples of a one-fragment segment: decode and presentation times (timescale ticks), sync flags, and
    whether the first sample holds an IDR (NAL type 5)."""
    moofs = [(d, e) for t, d, e in _boxes(b) if t == b"moof"]
    if len(moofs) != 1:
        raise SegmentError(f"expected one moof, found {len(moofs)}")
    moof_start = moofs[0][0] - 8
    d, e = _one(b, [b"moof", b"traf", b"tfhd"])
    fl = int.from_bytes(b[d + 1:d + 4], "big")
    p = d + 8
    base = None
    if fl & 0x1:
        base = struct.unpack(">Q", b[p:p + 8])[0]
        p += 8
    if fl & 0x2:
        p += 4
    tr = init["trex"]
    dur0, size0, flags0 = tr.get("dur", 0), tr.get("size", 0), tr.get("flags", 0)
    if fl & 0x8:
        dur0 = struct.unpack(">I", b[p:p + 4])[0]
        p += 4
    if fl & 0x10:
        size0 = struct.unpack(">I", b[p:p + 4])[0]
        p += 4
    if fl & 0x20:
        flags0 = struct.unpack(">I", b[p:p + 4])[0]
        p += 4
    if base is None:
        base = moof_start if fl & 0x20000 else moof_start  # default-base-is-moof (and the moof as the fallback)
    d, _ = _one(b, [b"moof", b"traf", b"tfdt"])
    tfdt = struct.unpack(">Q", b[d + 4:d + 12])[0] if b[d] == 1 else struct.unpack(">I", b[d + 4:d + 8])[0]
    d, _ = _one(b, [b"moof", b"traf", b"trun"])
    ver, tf = b[d], int.from_bytes(b[d + 1:d + 4], "big")
    n = struct.unpack(">I", b[d + 4:d + 8])[0]
    p = d + 8
    data_off = 0
    if tf & 0x1:
        data_off = struct.unpack(">i", b[p:p + 4])[0]
        p += 4
    first_flags = None
    if tf & 0x4:
        first_flags = struct.unpack(">I", b[p:p + 4])[0]
        p += 4
    dts, samples, pos = tfdt, [], base + data_off
    for k in range(n):
        dur, size, flags, cto = dur0, size0, flags0, 0
        if tf & 0x100:
            dur = struct.unpack(">I", b[p:p + 4])[0]
            p += 4
        if tf & 0x200:
            size = struct.unpack(">I", b[p:p + 4])[0]
            p += 4
        if tf & 0x400:
            flags = struct.unpack(">I", b[p:p + 4])[0]
            p += 4
        if tf & 0x800:
            cto = struct.unpack(">i" if ver == 1 else ">I", b[p:p + 4])[0]
            p += 4
        if k == 0 and first_flags is not None:
            flags = first_flags
        samples.append({"dts": dts, "pts": dts + cto, "dur": dur, "size": size, "pos": pos,
                        "sync": not (flags >> 16) & 1})
        dts += dur
        pos += size
    s0 = samples[0]
    nals, q, end = [], s0["pos"], s0["pos"] + s0["size"]
    L = init["nalLength"]
    while q + L <= end:
        ln = int.from_bytes(b[q:q + L], "big")
        nals.append(b[q + L] & 0x1F)
        q += L + ln
    return {"tfdt": tfdt, "samples": samples, "firstNals": nals, "idr": 5 in nals}


# --- cut and verify ------------------------------------------------------------------------------------------------

def ffmpeg() -> str:
    from .bake360 import ffmpeg_exe
    return ffmpeg_exe()


def cut(src: Path, out_dir: Path, seg_s: float = SEG_S) -> list[Path]:
    """Remux src's video into out_dir/init.mp4 and NNNN.m4s (into a temporary folder, moved in when verified)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(src.resolve()), "-map", "0:v:0", "-c", "copy", "-an",
           "-f", "hls", "-hls_time", f"{seg_s:g}", "-hls_playlist_type", "vod", "-hls_segment_type", "fmp4",
           "-hls_flags", "independent_segments", "-hls_segment_options", "movflags=+negative_cts_offsets:use_editlist=0",
           "-hls_fmp4_init_filename", "init.mp4", "-hls_segment_filename", "%04d.m4s", "index.m3u8"]
    # Relative names in the output folder: the muxer writes init.mp4 relative to the working directory.
    r = subprocess.run(cmd, capture_output=True, text=True, cwd=out_dir)
    if r.returncode:
        raise SegmentError(f"ffmpeg segmenting failed: {r.stderr.strip()[-400:]}")
    (out_dir / "index.m3u8").unlink(missing_ok=True)
    return sorted(out_dir.glob("*.m4s"))


def probe_frames(src: Path) -> tuple[int, float]:
    """(video frames, fps) of src, from ffprobe beside the engine's ffmpeg."""
    fp = Path(ffmpeg()).with_name("ffprobe.exe")
    if not fp.exists():
        fp = Path(ffmpeg()).with_name("ffprobe")
    r = subprocess.run([str(fp), "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries",
                        "stream=nb_read_packets,r_frame_rate", "-of", "json", str(src)], capture_output=True, text=True)
    s = json.loads(r.stdout)["streams"][0]
    num, den = (int(x) for x in s["r_frame_rate"].split("/"))
    return int(s["nb_read_packets"]), num / den


def verify(seg_dir: Path, frames: int | None = None, fps: float | None = None) -> dict:
    init_b = (seg_dir / "init.mp4").read_bytes()
    init = read_init(init_b)
    if init["editList"]:
        raise SegmentError("init.mp4 has an edit list: presentation times would not be tfdt + offset")
    ts = init["timescale"]
    files = sorted(seg_dir.glob("*.m4s"))
    if not files:
        raise SegmentError("no segments")
    starts, durs, sizes, n = [], [], [], 0
    prev_end = None
    for f in files:
        s = read_segment(f.read_bytes(), init)
        sm = s["samples"]
        first = sm[0]
        if not (first["sync"] and s["idr"]):
            raise SegmentError(f"{f.name} does not open on an IDR frame (NAL types {s['firstNals']})")
        lo = min(x["pts"] for x in sm)
        if first["pts"] != lo:
            raise SegmentError(f"{f.name}: a frame is presented before the opening IDR (open GOP)")
        hi = max(x["pts"] + x["dur"] for x in sm)
        if prev_end is not None and lo != prev_end:
            raise SegmentError(f"{f.name} starts at tick {lo}, the previous segment ends at {prev_end}")
        if s["tfdt"] != lo:
            raise SegmentError(f"{f.name}: decode start {s['tfdt']} is not its presentation start {lo}")
        prev_end = hi
        starts.append(lo / ts)
        durs.append((hi - lo) / ts)
        sizes.append(f.stat().st_size)
        n += len(sm)
    if starts[0] != 0:
        raise SegmentError(f"the first segment starts at {starts[0]} s, not 0")
    total = prev_end / ts
    if frames is not None and n != frames:
        raise SegmentError(f"{n} frames in the segments, {frames} in the source")
    if frames is not None and fps and abs(total - frames / fps) > 1 / fps:
        raise SegmentError(f"segments last {total:.4f} s, the source {frames / fps:.4f} s")
    return {"timescale": ts, "codecs": init["codecs"], "starts": [round(x, 6) for x in starts],
            "durations": [round(x, 6) for x in durs], "durationS": round(total, 6), "frames": n, "sizes": sizes,
            "files": [f.name for f in files]}


def segment(src: Path, seg_dir: Path, rel: str = "drone/seg", seg_s: float = SEG_S) -> dict:
    """Cut src into seg_dir and return the manifest's drone.segments (also written to seg_dir/segments.json).
    Skipped when segments.json already records this src (same size and mtime)."""
    st = src.stat()
    stamp = {"src": src.name, "bytes": st.st_size, "mtime": round(st.st_mtime, 3), "segS": seg_s}
    rec_f = seg_dir / "segments.json"
    if rec_f.exists():
        rec = json.loads(rec_f.read_text(encoding="utf-8"))
        if rec.get("from") == stamp and all((seg_dir / Path(f).name).exists() for f in rec["files"] + [rec["init"]]):
            return manifest_part(rec)
    t0 = time.time()
    tmp = seg_dir.with_name(seg_dir.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    cut(src, tmp, seg_s)
    frames, fps = probe_frames(src)
    v = verify(tmp, frames, fps)
    rec = {"format": "fmp4", "mime": f'video/mp4; codecs="{v["codecs"]}"', "init": f"{rel}/init.mp4",
           "files": [f"{rel}/{f}" for f in v["files"]], "starts": v["starts"], "durationS": v["durationS"],
           "durations": v["durations"], "frames": v["frames"], "fps": fps, "sizes": v["sizes"],
           "initBytes": (tmp / "init.mp4").stat().st_size, "from": stamp, "cutS": round(time.time() - t0, 1),
           "how": "remux (-c copy) of drone.mp4: HLS fMP4 muxer, negative_cts_offsets, no edit list"}
    (tmp / "segments.json").write_text(json.dumps(rec, indent=1), encoding="utf-8")
    shutil.rmtree(seg_dir, ignore_errors=True)
    tmp.replace(seg_dir)
    return manifest_part(rec)


def manifest_part(rec: dict) -> dict:
    return {k: rec[k] for k in ("format", "mime", "init", "files", "starts", "durationS")}


def add_to_manifest(web: Path, seg_s: float = SEG_S) -> dict:
    """Cut web/drone/drone.mp4 and set manifest.json's drone.segments, leaving every other field as it is."""
    man_f = web / "manifest.json"
    man = json.loads(man_f.read_text(encoding="utf-8"))
    if not man.get("drone"):
        raise SegmentError(f"{man_f} has no drone")
    part = segment(web / "drone" / "drone.mp4", web / "drone" / "seg", seg_s=seg_s)
    man["drone"]["segments"] = part
    tmp = man_f.with_suffix(".tmp")
    tmp.write_text(json.dumps(man, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(man_f)
    return part


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("web", help="a web package folder, data/web/<slug>")
    ap.add_argument("--seg-s", type=float, default=SEG_S)
    a = ap.parse_args(argv)
    part = add_to_manifest(Path(a.web), a.seg_s)
    rec = json.loads((Path(a.web) / "drone" / "seg" / "segments.json").read_text(encoding="utf-8"))
    print(json.dumps({"segments": len(part["files"]), "mime": part["mime"], "durationS": part["durationS"],
                      "frames": rec["frames"], "bytes": sum(rec["sizes"]) + rec["initBytes"],
                      "minBytes": min(rec["sizes"]), "maxBytes": max(rec["sizes"]), "cutS": rec["cutS"]}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
