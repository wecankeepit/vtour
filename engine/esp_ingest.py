"""Ingest Google Earth Studio Cloud Render MP4 part(s) into a journey folder as a v-tour drone film.

Reads `esp-manifest.json` written by `engine/esp_export.py`, locates each part's downloaded `.mp4`
(checking `<dir>/renders/` then `<dir>/`), concatenates and scales to `1280x720` H.264 `yuv420p` at the
manifest's exact frame rate and total frame count (keeping Earth Studio's built-in Google attribution
overlay intact), and writes `tour-drone.json` (`{film, csv, hfovDeg}`) so `engine/tourgen.py` and
`engine/webexport.py` package it identically to an MSFS chase film.

Also includes `side_by_side()` to generate a synced comparison video (e.g. Earth Studio vs MSFS or
CesiumJS 3D Tiles) with top-corner labels.

    .venv\\Scripts\\python.exe -m engine.esp_ingest <earth_studio_dir> <journey_slug>
        [--out earthstudio-chase-v2.mp4] [--no-tour-drone]
    .venv\\Scripts\\python.exe -m engine.esp_ingest --compare <left.mp4> <right.mp4>
        --compare-out <out.mp4> [--left-label "Earth Studio"] [--right-label "Cesium 3D Tiles"]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from .bake360 import ffmpeg_exe
from .locks import cpu

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
W, H = 1280, 720
BELOW_NORMAL = 0x00004000


def _ffprobe_exe() -> str:
    ff = Path(ffmpeg_exe())
    cand = ff.with_name("ffprobe.exe" if ff.suffix.lower() == ".exe" else "ffprobe")
    return str(cand) if cand.exists() else "ffprobe"


def probe_video(path: Path) -> dict | None:
    """Return {frames, fps, width, height, durationS} via ffprobe, or None if unavailable."""
    try:
        r = subprocess.run(
            [_ffprobe_exe(), "-v", "error", "-select_streams", "v:0",
             "-count_packets", "-show_entries", "stream=width,height,r_frame_rate,nb_read_packets,duration",
             "-of", "json", str(path)],
            capture_output=True, text=True, timeout=30,
        )
        if r.returncode != 0:
            return None
        streams = json.loads(r.stdout).get("streams") or []
        if not streams:
            return None
        s = streams[0]
        num, _, den = str(s.get("r_frame_rate") or "30/1").partition("/")
        fps = float(num) / float(den or 1) if float(den or 1) else 30.0
        return {
            "width": int(s.get("width") or 0),
            "height": int(s.get("height") or 0),
            "fps": round(fps, 3),
            "frames": int(s.get("nb_read_packets") or 0),
            "durationS": round(float(s.get("duration") or 0.0), 3),
        }
    except Exception:  # noqa: BLE001
        return None


def find_part_mp4(esp_dir: Path, esp_file: str) -> Path | None:
    """Locate the downloaded Cloud Render MP4 for `<stem>.esp` under `<esp_dir>/renders/` or `<esp_dir>/`."""
    stem = Path(esp_file).stem
    for folder in (esp_dir / "renders", esp_dir):
        if not folder.is_dir():
            continue
        exact = folder / f"{stem}.mp4"
        if exact.is_file() and exact.stat().st_size > 0:
            return exact
        # Earth Studio Cloud Render sometimes appends a timestamp/index suffix: `<stem>*.mp4`.
        matches = sorted(
            (p for p in folder.glob(f"{stem}*.mp4") if p.is_file() and p.stat().st_size > 0),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if matches:
            return matches[0]
    return None


def resolve_parts(esp_dir: Path) -> tuple[dict, list[Path]]:
    """Load `esp-manifest.json` and return `(manifest, [mp4_path_per_part])`. Raises FileNotFoundError if any missing."""
    esp_dir = Path(esp_dir)
    mf_path = esp_dir / "esp-manifest.json"
    if not mf_path.is_file():
        raise FileNotFoundError(f"missing {mf_path}")
    manifest = json.loads(mf_path.read_text(encoding="utf-8"))
    parts = manifest.get("parts") or []
    if not parts:
        raise ValueError(f"{mf_path}: no parts listed")
    found, missing = [], []
    for p in parts:
        mp4 = find_part_mp4(esp_dir, p["file"])
        if mp4 is None:
            missing.append(Path(p["file"]).stem + ".mp4")
        else:
            found.append(mp4)
    if missing:
        raise FileNotFoundError(f"missing Earth Studio render(s) in {esp_dir}: {', '.join(missing)}")
    return manifest, found


def concat_cmd(mp4s: list[Path], out: Path, *, fps: int, total_frames: int,
               w: int = W, h: int = H, crf: int = 18, preset: str = "medium",
               threads: int = 3, concat_list: Path | None = None) -> list[str]:
    """Build ffmpeg command joining `mp4s` into a clean H.264 `w x h` yuv420p MP4 at `fps`."""
    if len(mp4s) == 1:
        inp = ["-i", str(mp4s[0])]
    else:
        if concat_list is None:
            raise ValueError("concat_list is required when joining multiple MP4 parts")
        inp = ["-f", "concat", "-safe", "0", "-i", str(concat_list)]
    vf = f"fps={fps}:round=near,scale={w}:{h}:flags=lanczos,setsar=1"
    return [
        ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error",
        *inp, "-an", "-vf", vf,
        "-frames:v", str(total_frames),
        "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
        "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        "-threads", str(threads), str(out),
    ]


def write_concat_list(mp4s: list[Path], dst: Path) -> Path:
    lines = ["ffconcat version 1.0"]
    for p in mp4s:
        safe = str(p.resolve()).replace("'", "'\\''")
        lines.append(f"file '{safe}'")
    dst.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return dst


def write_tour_drone(jdir: Path, film: str, csv_name: str, hfov_deg: float, *, source: str = "earth-studio") -> Path:
    """Write `tour-drone.json` in `jdir` so `tourgen` / `webexport` picks up this drone film."""
    jdir.mkdir(parents=True, exist_ok=True)
    f = jdir / "tour-drone.json"
    tmp = f.with_suffix(".tmp")
    tmp.write_text(
        json.dumps({"film": film, "csv": csv_name, "hfovDeg": round(float(hfov_deg), 2), "source": source}, indent=1),
        encoding="utf-8",
    )
    tmp.replace(f)
    return f


def ingest(esp_dir: Path, slug: str, *, data_dir: Path = DATA, out_name: str = "earthstudio-chase-v2.mp4",
           w: int = W, h: int = H, crf: int = 18, preset: str = "medium", threads: int = 3,
           write_handoff: bool = True, runner=None) -> dict:
    """Join Earth Studio MP4 part(s) for `slug`, write to `data/journeys/<slug>/<out_name>`, and optionally write `tour-drone.json`."""
    manifest, mp4s = resolve_parts(esp_dir)
    jdir = Path(data_dir) / "journeys" / slug
    jdir.mkdir(parents=True, exist_ok=True)
    out = jdir / out_name
    tmp = out.with_suffix(".tmp.mp4")

    concat_list = None
    if len(mp4s) > 1:
        concat_list = Path(esp_dir) / "esp-concat.ffconcat"
        write_concat_list(mp4s, concat_list)

    cmd = concat_cmd(
        mp4s, tmp, fps=int(manifest["fps"]), total_frames=int(manifest["totalFrames"]),
        w=w, h=h, crf=crf, preset=preset, threads=threads, concat_list=concat_list,
    )
    if runner is not None:
        runner(cmd)
    else:
        with cpu("esp_ingest", f"encoding {out.name}"):
            kw = {"creationflags": BELOW_NORMAL} if sys.platform == "win32" else {}
            r = subprocess.run(cmd, **kw)
            if r.returncode != 0:
                raise SystemExit(f"ffmpeg failed ({r.returncode}) writing {out}")
    if tmp.exists():
        tmp.replace(out)

    handoff = None
    if write_handoff:
        handoff = write_tour_drone(jdir, out_name, manifest["csv"], float(manifest["hfovDeg"]), source="earth-studio")
    return {
        "film": str(out),
        "parts": [str(p) for p in mp4s],
        "frames": int(manifest["totalFrames"]),
        "fps": int(manifest["fps"]),
        "hfovDeg": float(manifest["hfovDeg"]),
        "tourDrone": str(handoff) if handoff else None,
    }


def _esc_drawtext(text: str) -> str:
    return text.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def _font_opt() -> str:
    p = Path("C:/Windows/Fonts/segoeui.ttf")
    if not p.is_file():
        p = Path("C:/Windows/Fonts/arial.ttf")
    return f"fontfile='{str(p).replace(chr(92), '/').replace(':', chr(92) + ':')}':" if p.is_file() else ""


def compare_cmd(left: Path, right: Path, out: Path, *, left_label: str = "Earth Studio",
                right_label: str = "Cesium 3D Tiles", pane_w: int = 960, pane_h: int = 540,
                fps: int = 30, crf: int = 20, threads: int = 3) -> list[str]:
    """Build ffmpeg command for a labelled side-by-side comparison MP4."""
    ll = _esc_drawtext(left_label)
    rl = _esc_drawtext(right_label)
    fo = _font_opt()
    fc = (
        f"[0:v]fps={fps},scale={pane_w}:{pane_h}:flags=lanczos,setsar=1,"
        f"drawbox=x=12:y=12:w=260:h=34:color=black@0.55:t=fill,"
        f"drawtext={fo}text='{ll}':x=22:y=20:fontsize=20:fontcolor=white[l];"
        f"[1:v]fps={fps},scale={pane_w}:{pane_h}:flags=lanczos,setsar=1,"
        f"drawbox=x=12:y=12:w=260:h=34:color=black@0.55:t=fill,"
        f"drawtext={fo}text='{rl}':x=22:y=20:fontsize=20:fontcolor=white[r];"
        f"[l][r]hstack=inputs=2:shortest=1[v]"
    )
    return [
        ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(left), "-i", str(right),
        "-filter_complex", fc, "-map", "[v]", "-an",
        "-c:v", "libx264", "-preset", "medium", "-crf", str(crf),
        "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        "-threads", str(threads), str(out),
    ]


def side_by_side(left: Path, right: Path, out: Path, *, left_label: str = "Earth Studio",
                 right_label: str = "Cesium 3D Tiles", pane_w: int = 960, pane_h: int = 540,
                 fps: int = 30, crf: int = 20, threads: int = 3, runner=None) -> Path:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp.mp4")
    cmd = compare_cmd(left, right, tmp, left_label=left_label, right_label=right_label,
                      pane_w=pane_w, pane_h=pane_h, fps=fps, crf=crf, threads=threads)
    if runner is not None:
        runner(cmd)
    else:
        with cpu("esp_ingest", f"compare {out.name}"):
            kw = {"creationflags": BELOW_NORMAL} if sys.platform == "win32" else {}
            r = subprocess.run(cmd, **kw)
            if r.returncode != 0:
                raise SystemExit(f"ffmpeg compare failed ({r.returncode})")
    if tmp.exists():
        tmp.replace(out)
    return out


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("esp_dir", nargs="?", type=Path, help="Folder containing esp-manifest.json and downloaded MP4 part(s)")
    ap.add_argument("slug", nargs="?", help="Journey slug under data/journeys/<slug>")
    ap.add_argument("--out", default="earthstudio-chase-v2.mp4", help="Output filename inside the journey folder")
    ap.add_argument("--data", type=Path, default=DATA)
    ap.add_argument("--crf", type=int, default=18)
    ap.add_argument("--preset", default="medium")
    ap.add_argument("--threads", type=int, default=3)
    ap.add_argument("--no-tour-drone", action="store_true", help="Do not write tour-drone.json")
    ap.add_argument("--compare", nargs=2, metavar=("LEFT_MP4", "RIGHT_MP4"), type=Path,
                    help="Build a labelled side-by-side comparison MP4 from two videos")
    ap.add_argument("--compare-out", type=Path, default=None, help="Output MP4 path for --compare")
    ap.add_argument("--left-label", default="Earth Studio")
    ap.add_argument("--right-label", default="Cesium 3D Tiles")
    a = ap.parse_args(argv)

    if a.compare:
        if not a.compare_out:
            ap.error("--compare requires --compare-out")
        res = side_by_side(a.compare[0], a.compare[1], a.compare_out,
                           left_label=a.left_label, right_label=a.right_label, threads=a.threads)
        print(f"[esp_ingest] comparison video written: {res}")
        return

    if not a.esp_dir or not a.slug:
        ap.error("esp_dir and slug are required unless --compare is used")
    res = ingest(a.esp_dir, a.slug, data_dir=a.data, out_name=a.out, crf=a.crf, preset=a.preset,
                 threads=a.threads, write_handoff=not a.no_tour_drone)
    print(f"[esp_ingest] {res['film']} ({res['frames']} frames @ {res['fps']} fps, hfov={res['hfovDeg']} deg)")
    if res["tourDrone"]:
        print(f"[esp_ingest] handoff written: {res['tourDrone']}")


if __name__ == "__main__":
    main()
