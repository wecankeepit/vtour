"""Cut a flown MSFS chase recording into the journey's chase film: the path's own 30 fps clock, the
centred crop (the tourer at the sim view's centre stays at the film's centre), 1280x720.

    .venv\\Scripts\\python -m engine.chasefilm <raw.mp4> <journey slug> --offset 1.009
        [--crop 1360:765:280:157] [--csv camera-msfs-chase.csv] [--out msfs-chase-h90-p30.mp4]

The recording may also be a folder of segments made on the AirGPU machine (tools/airgpu-shrink.ps1: the sim view's
crop, HEVC, a manifest with each segment's SHA-256): they are checked, joined in order and cut with crop 0,0.

--offset: seconds into the recording of path frame 0 (the bridge's "flying" log time minus its "OBS
recording" time); path frame k is at offset + k/fps s, fps the path's own (its t column: 30 for a walk, 60 for a
ride's drone clock, engine/timeline.drone_clock; the film is cut at it). The crop is w:h:x:y in the recording's pixels,
centred on the sim view's centre so the tourer stays centred, and clear of the dev menu bar, the
compass rose and the bottom instrument strip. The film gets exactly the path's frame count, so the
v-tour player (engine/webexport.py --drone-film/--drone-csv/--drone-hfov) syncs it on the path's rows;
its hfov is crop_hfov (MSFS's fov is vertical: 60 over 1080 rows is 72.04 over the 1360-wide crop).

The chosen recording frame for path frame k is the first 60 fps frame at or after offset, then every
second one: at most one 60 fps frame (17 ms) after the path frame's time.
"""
from __future__ import annotations

import argparse
import csv
import math
import subprocess
import sys
import time
from pathlib import Path

from .bake360 import ffmpeg_exe

ROOT = Path(__file__).resolve().parents[1]
W, H = 1280, 720


def crop_hfov(crop: str, *, sim_vfov: float = 60.0, sim_h: int = 1080) -> float:
    """The crop's horizontal field of view, degrees. MSFS's camera fov is vertical over the whole view
    (the bridge's fov_deg 60 over 1080 rows; checked on the h90/p30 film: the Washington Monument and
    the route's turns line up at this value, not at 44.5, which a horizontal 60 would give)."""
    w = int(crop.split(":")[0])
    return math.degrees(2 * math.atan(math.tan(math.radians(sim_vfov) / 2) * w / sim_h))


def path_fps(ts: list[float]) -> int:
    """The path's frame rate from its t column over its whole span (each t is rounded to 3 decimals in the CSV, so
    one step reads 0.016 or 0.017 at 60 fps): 30 or 60."""
    if len(ts) < 2 or ts[-1] <= ts[0]:
        return 30
    return int(round((len(ts) - 1) / (ts[-1] - ts[0])))


def recording_input(raw: Path, crop: str) -> tuple[list[str], str]:
    """(ffmpeg input arguments, crop) for a recording: a file as it is, with the given crop; or a folder of segments
    made on the AirGPU machine by tools/airgpu-shrink.ps1 (the folder, or its manifest.json): every segment present
    with its bytes and SHA-256, joined in order through an ffconcat list beside the manifest, already cropped to the
    sim view, so the cut's crop is that size at 0,0 (the hfov is the same: crop_hfov reads its width)."""
    import hashlib
    import json
    mf = raw / "manifest.json" if raw.is_dir() else raw if raw.name == "manifest.json" else None
    if mf is not None and raw.is_dir() and not mf.exists():
        # OBS's split files with no manifest yet: joined in name order, unchecked, with the given crop.
        files = sorted(raw.glob("gev_*.mp4"))
        if not files:
            raise SystemExit(f"{raw}: no manifest.json and no gev_*.mp4")
        lst = raw / "segments.ffconcat"
        lst.write_text("ffconcat version 1.0\n" + "".join(f"file '{f.name}'\n" for f in files), encoding="utf-8")
        return ["-f", "concat", "-safe", "0", "-i", str(lst)], crop
    if mf is None:
        return ["-i", str(raw)], crop
    doc = json.loads(mf.read_text(encoding="utf-8-sig"))  # (Windows PowerShell writes a byte-order mark)
    bad = []
    for seg in doc["segments"]:
        f = mf.parent / seg["file"]
        if not f.exists() or f.stat().st_size != int(seg["bytes"]):
            bad.append(f"{seg['file']} (missing or {f.stat().st_size if f.exists() else 0} of {seg['bytes']} bytes)")
            continue
        h = hashlib.sha256()
        with f.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        if h.hexdigest() != str(seg["sha256"]).lower():
            bad.append(f"{seg['file']} (SHA-256 differs)")
    if bad:
        raise SystemExit(f"{mf}: {len(bad)} of {len(doc['segments'])} segments not usable: " + "; ".join(bad[:5]))
    lst = mf.parent / "segments.ffconcat"
    lst.write_text("ffconcat version 1.0\n" + "".join(f"file '{seg['file']}'\n" for seg in doc["segments"]), encoding="utf-8")
    w, h = str(doc.get("crop") or crop).split(":")[:2]
    return ["-f", "concat", "-safe", "0", "-i", str(lst)], (f"{w}:{h}:0:0" if doc.get("cropped") else crop)


BELOW_NORMAL = 0x00004000  # Windows' BELOW_NORMAL_PRIORITY_CLASS: the cut never takes the PC from the others
# The film cut here is an intermediate: engine/webexport.py encodes it again (CRF 24) for the player. On 10 s of the
# Kardamyli recording (2026-11-19) the player's film came out at 36.64 dB PSNR from a medium CRF 17 cut (16.0 s),
# 36.46 from veryfast CRF 14 (5.2 s, 1.2x the file) and 36.61 from superfast CRF 13 (4.1 s, 1.75x the file).
PRESETS = {"medium": 17, "veryfast": 14, "superfast": 13}


def cut_cmd(src: list[str], tmp: Path, *, offset: float, frames: int, fps: int, crop: str, preset: str = "medium",
            crf: int | None = None, threads: int = 3) -> list[str]:
    """The ffmpeg command for a cut: the path's own fps, the centred crop, 1280x720, x264 at preset (its CRF from
    PRESETS unless given)."""
    vf = f"trim=start={offset},setpts=PTS-STARTPTS,fps={fps}:round=near,crop={crop},scale={W}:{H}:flags=lanczos,setsar=1"
    crf = PRESETS.get(preset, 17) if crf is None else crf
    return [ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error", *src, "-an", "-vf", vf,
            "-frames:v", str(frames), "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p",
            "-threads", str(threads), str(tmp)]


def cut(raw: Path, out: Path, *, offset: float, frames: int, fps: int = 30, crop: str = "1360:765:280:157",
        preset: str = "medium", crf: int | None = None, threads: int = 3) -> Path:
    """Under data/locks/cpu.lock, ffmpeg at below-normal priority (the CPU rules for a heavy job on the shared PC)."""
    from .locks import cpu
    tmp = out.with_suffix(".tmp.mp4")
    src, crop = recording_input(raw, crop)
    cmd = cut_cmd(src, tmp, offset=offset, frames=frames, fps=fps, crop=crop, preset=preset, crf=crf, threads=threads)
    with cpu("chasefilm", f"cutting {out.name}"):
        subprocess.run(cmd, check=True, **({"creationflags": BELOW_NORMAL} if sys.platform == "win32" else {}))
    tmp.replace(out)
    return out


def bring_probes(jdir: Path, csv_name: str, given: Path | None, raw: Path) -> Path | None:
    """The bridge's ground-probe readings (godseye bridge, 2026-11-24: <bridge stem>.probes.csv beside the path file on
    the AirGPU machine) into the journey folder as <csv stem>.bridge.probes.csv, before tour-drone.json is written, so
    the drone stage's package makes MSFS's ground along the route (engine/simground.py, webexport part "ground") with
    no one in the loop. given: --probes; else the one *.probes.csv beside the recording (or in it, a segment folder).
    A file without s and simGroundM columns, or without a reading, is refused. Returns the copy, or None."""
    import shutil
    if given is None:
        near = sorted((raw if raw.is_dir() else raw.parent).glob("*.probes.csv"))
        if len(near) > 1:
            raise SystemExit(f"{len(near)} probe files beside the recording ({', '.join(p.name for p in near)}): name one with --probes")
        given = near[0] if near else None
    if given is None:
        return None
    with open(given, encoding="utf-8", newline="") as f:
        rd = csv.DictReader(f)
        if not {"s", "simGroundM"} <= set(rd.fieldnames or []):
            raise SystemExit(f"{given}: not the bridge's probe readings (no s and simGroundM columns)")
        if next(rd, None) is None:
            raise SystemExit(f"{given}: no readings")
    dst = jdir / (Path(csv_name).stem + ".bridge.probes.csv")
    if given.resolve() != dst.resolve():
        shutil.copy2(given, dst)
    return dst


def write_tour_drone(jdir: Path, film: str, csv_name: str, crop: str) -> Path:
    """tour-drone.json in the journey folder: {film, csv, hfovDeg}, what engine/tourgen.py's drone stage reads to
    package the film (written by hand for Canton and Kardamyli before 2026-11-19)."""
    import json
    f = jdir / "tour-drone.json"
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps({"film": film, "csv": csv_name, "hfovDeg": round(crop_hfov(crop), 2)}, indent=1),
                   encoding="utf-8")
    tmp.replace(f)
    return f


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("raw")
    ap.add_argument("slug")
    ap.add_argument("--offset", type=float, required=True, help="seconds into the recording of path frame 0")
    ap.add_argument("--crop", default="1360:765:280:157", help="w:h:x:y in the recording's pixels")
    ap.add_argument("--csv", default="camera-msfs-chase.csv", help="the flown path, in the journey folder")
    ap.add_argument("--out", default="msfs-chase.mp4", help="the film's name in the journey folder")
    ap.add_argument("--data", default=str(ROOT / "data"))
    ap.add_argument("--preset", default="medium", choices=sorted(PRESETS),
                    help="x264 preset: medium (as before), veryfast (about 3x faster) or superfast (about 4x); the film "
                         "is an intermediate (webexport encodes it again), each with its own CRF (PRESETS)")
    ap.add_argument("--crf", type=int, default=None, help="x264 CRF (default: the preset's in PRESETS)")
    ap.add_argument("--threads", type=int, default=3)
    ap.add_argument("--probes", default=None,
                    help="the bridge's ground-probe readings (<bridge stem>.probes.csv from the AirGPU machine): copied into "
                         "the journey folder so the package carries MSFS's ground (default: the one *.probes.csv beside the "
                         "recording, if there is one)")
    ap.add_argument("--no-tour-drone", action="store_true",
                    help="do not write tour-drone.json (the film, its camera CSV and hfov, which tourgen's drone stage reads)")
    a = ap.parse_args()
    jdir = Path(a.data) / "journeys" / a.slug
    with (jdir / a.csv).open(encoding="utf-8") as f:
        ts = [float(r["t"]) for r in csv.DictReader(f)]
    n, fps = len(ts), path_fps(ts)
    t0 = time.time()
    out = cut(Path(a.raw), jdir / a.out, offset=a.offset, frames=n, fps=fps, crop=a.crop, preset=a.preset, crf=a.crf,
              threads=a.threads)
    print(f"[chasefilm] {out} ({n} frames at {fps} fps) in {time.time() - t0:.0f}s; its hfov: {crop_hfov(a.crop):.2f} deg "
          "(engine.webexport --drone-hfov)")
    pf = bring_probes(jdir, a.csv, Path(a.probes) if a.probes else None, Path(a.raw))
    print(f"[chasefilm] {pf}: MSFS's ground along the route goes into the package" if pf else
          "[chasefilm] no ground-probe readings (--probes, or a *.probes.csv beside the recording): the compass stays on "
          "our ground")
    if not a.no_tour_drone:
        f = write_tour_drone(jdir, a.out, a.csv, a.crop)
        print(f"[chasefilm] {f}: the drone stage takes this film on the next Go")


if __name__ == "__main__":
    main()
