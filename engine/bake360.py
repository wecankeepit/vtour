"""Bake a pano package into a 360 MP4 (equirectangular) whose playback rate is trip speed.

Design (ffmpeg, found on PATH or at %LOCALAPPDATA%/Programs/ffmpeg/bin; nothing
renders without --run):
- Each panorama is held for (distance to the next panorama) / speed seconds;
  gaps between captured stretches are capped at GAP_HOLD_S so a 300 m hole is
  not 100 s of one still.
- Each image is turned so the direction of travel (the Rail heading at that
  panorama) sits at the frame centre. A yaw-only turn of an equirectangular
  image is an exact horizontal roll, so write_plan rolls each image once
  (bake/frames/NNN.jpg) instead of running v360 on every frame; the sign
  matches ffmpeg `v360=e:e:yaw=<heading - centre>` (checked: yaw 90 equals a
  roll by -W/4).
- Neighbours crossfade over min(FADE_M / speed, 60% of the shorter hold) with
  `xfade=transition=fade`; offsets are the cumulative holds.
- Long routes render in batches of BATCH panoramas (the filter graph grows with
  every input) that join with the concat demuxer, the same trade-off as
  route-streetview-video's assembler: one hard cut per batch seam, no re-encode.
- Output: H.264 yuv420p, CRF 20, 30 fps, at the panoramas' own width up to
  4096x2048 (Street View packages are 4096, Mapillary thumbnails 2048).
- 360 metadata: ffmpeg cannot write the spherical boxes from the command line,
  so a final step injects Spherical Video V1 metadata (the GSpherical XMP uuid
  box that VLC and YouTube read) with Google's spatial-media tool
  (github.com/google/spatial-media, installed in the venv:
  `python -m spatialmedia -i in.mp4 out.mp4`).
- Attribution: each frame image carries its panorama's credit and capture
  date (e.g. "© 2026 Google · Street View 2026-09") burned in below the
  horizon ahead and to both sides, so it stays visible while looking around;
  the package attribution also goes into the MP4's title/comment metadata.

    .venv\\Scripts\\python -m engine bake360 <package-name> [--speed 3] [--fps 30] [--size 2048x1024] [--run]
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from .package import PACKAGES

FADE_M = 6.0
GAP_HOLD_S = 3.0
GAP_M = 40.0
BATCH = 40


def ffmpeg_exe() -> str | None:
    local = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "ffmpeg" / "bin" / "ffmpeg.exe"
    return shutil.which("ffmpeg") or (str(local) if local.exists() else None)


def _date(v):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(v / 1000, timezone.utc).strftime("%Y-%m") if isinstance(v, (int, float)) else (v or "")


def _frame(sg: dict, W: int, H: int, out: Path) -> None:
    """Roll the panorama so travel is at the centre, scale, and burn in its credit."""
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont

    im = Image.open(sg["source"]).convert("RGB")
    if im.size != (W, H):
        im = im.resize((W, H), Image.LANCZOS)
    a = np.roll(np.asarray(im), -round(sg["yawDeg"] / 360 * W), axis=1)
    im = Image.fromarray(a)
    d = ImageDraw.Draw(im)
    try:
        font = ImageFont.truetype("arial.ttf", max(14, H // 48))
    except OSError:
        font = ImageFont.load_default()
    text = sg["caption"]
    tw, th = d.textbbox((0, 0), text, font=font)[2:]
    y = int(H * 0.68)  # about 32° below the horizon
    for cx in (W // 2, W // 4, 3 * W // 4):  # ahead, left, right
        x = cx - tw // 2
        d.rectangle((x - 10, y - 6, x + tw + 10, y + th + 8), fill=(0, 0, 0))
        d.text((x, y), text, font=font, fill=(255, 255, 255))
    im.save(out, quality=92)


def _heading_at(samples, s):
    best = min(samples, key=lambda p: abs(p["s"] - s))
    return best["heading"]


def plan(name: str, speed: float = 3.0, fps: int = 30, size: str | None = None) -> dict:
    pdir = PACKAGES / name
    pkg = json.loads((pdir / "package.json").read_text(encoding="utf-8"))
    panos = sorted(pkg["panos"], key=lambda p: p["s"])
    if not panos:
        raise SystemExit("package has no panoramas")
    if not size:
        w = min(4096, max(p.get("width") or 0 for p in panos) or 2048)
        size = f"{w}x{w // 2}"
    W, H = (int(v) for v in size.split("x"))
    segs = []
    for i, p in enumerate(panos):
        nxt = panos[i + 1]["s"] if i + 1 < len(panos) else p["s"] + 10.0
        spacing = max(0.5, nxt - p["s"])
        gap = spacing > GAP_M
        hold = min(GAP_HOLD_S, spacing / speed) if gap else spacing / speed
        yaw = (_heading_at(pkg["rail"]["samples"], p["s"]) - p["centerHeading"] + 540) % 360 - 180
        segs.append({"i": i, "id": p["id"], "file": p["file"], "s": p["s"], "spacingM": round(spacing, 1), "holdS": round(hold, 3),
                     "gapCapped": gap, "yawDeg": round(yaw, 2), "credit": p.get("credit"), "capturedAt": p.get("capturedAt")})
    for i, sg in enumerate(segs[:-1]):
        sg["fadeS"] = round(min(FADE_M / speed, 0.6 * min(sg["holdS"], segs[i + 1]["holdS"])), 3)
    segs[-1]["fadeS"] = 0.0
    batches = [segs[k:k + BATCH] for k in range(0, len(segs), BATCH)]
    out_dir = pdir / "bake"
    for sg in segs:
        sg["source"] = str(pdir / sg["file"])
        provider = next(p.get("provider") for p in panos if p["id"] == sg["id"])
        sg["caption"] = (f"{sg['credit'] or '© Google'} · Street View {sg['capturedAt'] or ''}" if provider == "streetview"
                         else f"Mapillary @{sg['credit'] or ''} · CC BY-SA 4.0 · {_date(sg['capturedAt'])}")
    commands = []
    parts = []
    for b, batch in enumerate(batches):
        inputs, chains = [], []
        for j, sg in enumerate(batch):
            dur = sg["holdS"] + sg["fadeS"]
            inputs += ["-loop", "1", "-framerate", str(fps), "-t", f"{dur:.3f}", "-i", str(out_dir / "frames" / f"{sg['i']:03d}.jpg")]
            chains.append(f"[{j}:v]setsar=1,format=yuv420p[v{j}]")
        last = "v0"
        offset = 0.0
        for j in range(1, len(batch)):
            offset += batch[j - 1]["holdS"]
            label = f"x{j}"
            chains.append(f"[{last}][v{j}]xfade=transition=fade:duration={batch[j - 1]['fadeS']:.3f}:offset={offset:.3f}[{label}]")
            last = label
        script = out_dir / f"batch{b:03d}.ffgraph"
        part = out_dir / f"part{b:03d}.mp4"
        parts.append(part)
        commands.append({"script": str(script), "graph": ";\n".join(chains), "argv": ["ffmpeg", "-y", *inputs,
                         "-/filter_complex", str(script), "-map", f"[{last}]", "-r", str(fps), "-c:v", "libx264",
                         "-crf", "20", "-preset", "veryfast", "-threads", "6", "-pix_fmt", "yuv420p", str(part)]})
    concat_list = out_dir / "parts.txt"
    flat = out_dir / f"{name}-{speed:g}mps-flat.mp4"
    final = out_dir / f"{name}-{speed:g}mps-360.mp4"
    credits = "; ".join(pkg["attribution"])
    commands.append({"argv": ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_list), "-c", "copy",
                              "-metadata", f"title={pkg['rail']['title']} ({speed:g} m/s)", "-metadata", f"comment={credits}", str(flat)]})
    commands.append({"argv": [sys.executable, "-m", "spatialmedia", "-i", str(flat), str(final)],
                     "note": "Inject Spherical Video V1 metadata (google/spatial-media) so VLC offers look-around"})
    total = sum(sg["holdS"] for sg in segs)
    return {"package": name, "speedMps": speed, "fps": fps, "size": f"{W}x{H}", "panos": len(segs), "batches": len(batches),
            "durationS": round(total, 1), "gapCapped": sum(sg["gapCapped"] for sg in segs),
            "outDir": str(out_dir), "concatList": str(concat_list), "parts": [str(p) for p in parts], "final": str(final),
            "attribution": pkg["attribution"], "segments": segs, "commands": commands}


def write_plan(p: dict) -> Path:
    out = Path(p["outDir"])
    (out / "frames").mkdir(parents=True, exist_ok=True)
    W, H = (int(v) for v in p["size"].split("x"))
    for sg in p["segments"]:
        f = out / "frames" / f"{sg['i']:03d}.jpg"
        _frame(sg, W, H, f)
    for c in p["commands"]:
        if "script" in c:
            Path(c["script"]).write_text(c["graph"], encoding="utf-8")
    Path(p["concatList"]).write_text("".join(f"file '{Path(x).as_posix()}'\n" for x in p["parts"]), encoding="utf-8")
    (out / "plan.json").write_text(json.dumps(p, indent=1), encoding="utf-8")
    return out / "plan.json"


def run(p: dict) -> None:
    exe = ffmpeg_exe()
    if not exe:
        raise SystemExit("ffmpeg is not installed; the plan is written, run it once ffmpeg is available")
    parts = set(p["parts"])
    for c in p["commands"]:
        argv = [exe, *c["argv"][1:]] if c["argv"][0] == "ffmpeg" else c["argv"]
        out = Path(argv[-1])
        if str(out) in parts:
            # Resumable: finished parts are kept; each is written to a temp name and renamed.
            if out.exists():
                continue
            tmp = out.with_name(out.stem + ".tmp.mp4")
            subprocess.run([*argv[:-1], str(tmp)], check=True)
            tmp.replace(out)
            continue
        subprocess.run(argv, check=True)
    # Only the 360 file is kept: the parts and the untagged copy are intermediates.
    if Path(p["final"]).exists():
        for x in p["parts"]:
            Path(x).unlink(missing_ok=True)
        Path(p["final"].replace("-360.mp4", "-flat.mp4")).unlink(missing_ok=True)
