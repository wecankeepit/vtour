"""Export a chase-camera CSV (`camera-msfs-chase-v2.csv`) to Google Earth Studio `.esp` project file(s).

Each `.esp` is a plain JSON project (`modelVersion: 18`) ready for `File -> Import -> Earth Studio Project`
and free Cloud Render (`Video (.mp4)`). All six camera channels are calibrated against Earth Studio's own UI
and `qa/fixtures/earth-studio-mtvernon-harbor.{esp,json}` (verified 2026-11-25):

  - Longitude: `(lon + 180) / 360`
  - Latitude:  `(lat + 89.9999) / 179.9998`
  - Altitude:  `((altMslM - (-500)) / (65117481 - (-500))) ** (1 / 15)` (logarithmic MSL meters)
  - Pan (`rotationX`): unwrapped compass heading / 360 (continuous across 0/360)
  - Tilt (`rotationY`): `clamp(90 + pitchDeg, 0, 180) / 180` (0 deg = nadir, 90 deg = horizon)
  - Field of View (`fov`): `(clamp(vfovDeg, 1, 179) - 1) / 178` (vertical FOV in degrees)

Earth Studio Cloud Render caps output at 18,000 frames/day (10 minutes at 30 fps). Longer paths are split
automatically into contiguous chunks (`<name>-part01.esp`, `<name>-part02.esp`, ...) with an `esp-manifest.json`
recording exact frame ranges and FOV so the rendered MP4 parts can be concatenated frame-accurately.

    .venv\\Scripts\\python.exe -m engine.esp_export <slug_or_csv> [--fps 30] [--step 5] [--max-frames 18000]
"""
from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path

from . import chasefilm

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"

MIN_ALT_M = -500.0
MAX_ALT_M = 65117481.0
ALT_EXP = 15.0
CLOUD_MAX_FRAMES = 18000
DEFAULT_WIDTH = 1920
DEFAULT_HEIGHT = 1080


def default_vfov_deg(width: int = DEFAULT_WIDTH, height: int = DEFAULT_HEIGHT,
                     crop: str = "1360:765:280:157") -> float:
    """Vertical FOV (degrees) matching chasefilm's cropped horizontal FOV on the output aspect ratio."""
    hfov = chasefilm.crop_hfov(crop)
    return math.degrees(2.0 * math.atan(math.tan(math.radians(hfov) / 2.0) * (height / width)))


def hfov_from_vfov(vfov_deg: float, width: int = DEFAULT_WIDTH, height: int = DEFAULT_HEIGHT) -> float:
    return math.degrees(2.0 * math.atan(math.tan(math.radians(vfov_deg) / 2.0) * (width / height)))


def encode_lon(lon: float) -> float:
    return (float(lon) + 180.0) / 360.0


def decode_lon(rel: float) -> float:
    return float(rel) * 360.0 - 180.0


def encode_lat(lat: float) -> float:
    return (float(lat) + 89.9999) / 179.9998


def decode_lat(rel: float) -> float:
    return float(rel) * 179.9998 - 89.9999


def encode_alt(alt_msl_m: float) -> float:
    clamped = max(MIN_ALT_M + 1.0, min(MAX_ALT_M, float(alt_msl_m)))
    return ((clamped - MIN_ALT_M) / (MAX_ALT_M - MIN_ALT_M)) ** (1.0 / ALT_EXP)


def decode_alt(rel: float) -> float:
    return MIN_ALT_M + (MAX_ALT_M - MIN_ALT_M) * (float(rel) ** ALT_EXP)


def encode_tilt(pitch_deg: float) -> float:
    """Convert chase pitchDeg (-90 = down, 0 = horizon) to Earth Studio Tilt relative (0 = nadir, 180 = zenith)."""
    tilt = max(0.0, min(180.0, 90.0 + float(pitch_deg)))
    return tilt / 180.0


def decode_tilt(rel: float) -> float:
    return float(rel) * 180.0


def encode_fov(vfov_deg: float) -> float:
    clamped = max(1.0, min(179.0, float(vfov_deg)))
    return (clamped - 1.0) / 178.0


def decode_fov(rel: float) -> float:
    return 1.0 + float(rel) * 178.0


def load_rows(csv_path: Path) -> tuple[list[dict], int]:
    """Read chase-v2 CSV rows and detect source FPS."""
    with Path(csv_path).open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        raise ValueError(f"{csv_path}: CSV has no rows")
    ts = [float(r["t"]) for r in rows]
    src_fps = chasefilm.path_fps(ts)
    return rows, src_fps


def resample_rows(rows: list[dict], src_fps: int, target_fps: int) -> list[dict]:
    """Resample rows to target_fps by nearest source frame (no-op when src_fps == target_fps)."""
    if target_fps <= 0:
        raise ValueError("target_fps must be positive")
    if src_fps == target_fps or len(rows) <= 1:
        return list(rows)
    t0 = float(rows[0]["t"])
    t1 = float(rows[-1]["t"])
    duration_s = max(0.0, t1 - t0)
    n_out = max(2, int(round(duration_s * target_fps)) + 1)
    out = []
    for k in range(n_out):
        src_i = int(round(k * (len(rows) - 1) / max(1, n_out - 1)))
        out.append(rows[min(len(rows) - 1, max(0, src_i))])
    return out


def slice_rows(rows: list[dict], fps: int, start_s: float = 0.0, seconds: float | None = None) -> list[dict]:
    """Slice rows by [start_s, start_s + seconds] relative to row 0."""
    i0 = max(0, int(round(max(0.0, start_s) * fps)))
    if i0 >= len(rows):
        raise ValueError(f"start_s={start_s} is past end of CSV ({len(rows) / fps:.1f} s)")
    if seconds is None:
        return rows[i0:]
    if seconds <= 0:
        raise ValueError("seconds must be positive")
    n_frames = max(1, int(round(seconds * fps)))
    i1 = min(len(rows), i0 + n_frames + 1)
    return rows[i0:i1]


def keyframe_indices(seg: list[dict], step: int = 5) -> list[int]:
    """Select keyframe indices across seg: every `step` frames, plus phase boundaries and exact endpoints."""
    n = len(seg)
    if n <= 1:
        return [0]
    step = max(1, int(step))
    last = n - 1
    picks = set(range(0, n, step))
    picks.add(last)
    # Preserve exact phase boundaries (e.g. title -> dwell -> cruise) so holds stay crisp.
    for i in range(1, n):
        if seg[i].get("phase") != seg[i - 1].get("phase"):
            picks.add(i - 1)
            picks.add(i)
    return sorted(picks)


def build_esp(seg: list[dict], *, name: str, fps: int = 30, step: int = 5,
              vfov_deg: float | None = None, width: int = DEFAULT_WIDTH,
              height: int = DEFAULT_HEIGHT) -> dict:
    """Build an Earth Studio `.esp` dict for a contiguous frame segment `seg` (duration = len(seg) - 1 frames)."""
    if len(seg) < 2:
        raise ValueError("need at least 2 rows to build an .esp timeline")
    dur = len(seg) - 1
    vfov = default_vfov_deg(width, height) if vfov_deg is None else float(vfov_deg)
    k_indices = keyframe_indices(seg, step=step)

    lons, lats, alts, pans, tilts = [], [], [], [], []
    prev_hdg: float | None = None
    for idx in k_indices:
        r = seg[idx]
        t_norm = idx / dur
        lon = float(r["lon"])
        lat = float(r["lat"])
        alt = float(r["altMslM"])
        hdg = float(r["headingDeg"])
        if prev_hdg is not None:
            while hdg - prev_hdg > 180.0:
                hdg -= 360.0
            while hdg - prev_hdg < -180.0:
                hdg += 360.0
        prev_hdg = hdg
        pitch = float(r["pitchDeg"])
        lons.append({"time": t_norm, "value": encode_lon(lon)})
        lats.append({"time": t_norm, "value": encode_lat(lat)})
        alts.append({"time": t_norm, "value": encode_alt(alt)})
        pans.append({"time": t_norm, "value": hdg / 360.0})
        tilts.append({"time": t_norm, "value": encode_tilt(pitch)})

    fov_rel = encode_fov(vfov)
    return {
        "type": "quickstart",
        "modelVersion": 18,
        "settings": {
            "name": name,
            "frameRate": int(fps),
            "dimensions": {"width": int(width), "height": int(height)},
            "duration": dur,
            "timeFormat": "frames",
        },
        "scenes": [
            {
                "animationModel": {"roving": False, "logarithmic": True, "groupedPosition": True},
                "duration": dur,
                "attributes": [
                    {
                        "type": "cameraGroup",
                        "inTimeline": True,
                        "attributes": [
                            {
                                "type": "cameraPositionGroup",
                                "inTimeline": True,
                                "attributes": [
                                    {
                                        "type": "position",
                                        "inTimeline": True,
                                        "attributes": [
                                            {"type": "longitude", "value": {"relative": lons[0]["value"]}, "keyframes": lons, "inTimeline": True},
                                            {"type": "latitude", "value": {"relative": lats[0]["value"]}, "keyframes": lats, "inTimeline": True},
                                            {
                                                "type": "altitude",
                                                "value": {
                                                    "maxValueRange": int(MAX_ALT_M),
                                                    "minValueRange": int(MIN_ALT_M),
                                                    "relative": alts[0]["value"],
                                                    "logarithmic": True,
                                                },
                                                "keyframes": alts,
                                                "inTimeline": True,
                                            },
                                        ],
                                    }
                                ],
                            },
                            {
                                "type": "cameraRotationGroup",
                                "inTimeline": True,
                                "attributes": [
                                    {"type": "rotationX", "value": {"relative": pans[0]["value"]}, "keyframes": pans, "inTimeline": True},
                                    {"type": "rotationY", "value": {"relative": tilts[0]["value"]}, "keyframes": tilts, "inTimeline": True},
                                    {"type": "rotationZ", "value": {}},
                                ],
                            },
                            {
                                "type": "cameraLensGroup",
                                "attributes": [
                                    {"type": "fov", "value": {"relative": fov_rel}, "inTimeline": True},
                                    {"type": "exposure", "value": {}},
                                    {"type": "aperture", "value": {}},
                                    {"type": "minFocusLength", "value": {}},
                                ],
                            },
                        ],
                    },
                    {
                        "type": "environmentGroup",
                        "attributes": [
                            {"type": "sunGroup", "attributes": [{"type": "sunVisibility", "value": {}}, {"type": "worldTime", "value": {"maxValueRange": 1792241496690, "minValueRange": 1792068696690, "relative": 0.5}}]},
                            {"type": "cloudGroup", "attributes": [{"type": "cloudVisibility", "value": {}}, {"type": "cloudopacity", "value": {}}, {"type": "cloudheight", "value": {}}, {"type": "clouddate", "value": {"maxValueRange": 1792144800000, "minValueRange": 1775588040000, "relative": 0.00023917723032767282}}]},
                            {"type": "starsPlanetsGroup", "attributes": [{"type": "starsEnabled", "value": {}}]},
                            {"type": "seawaterGroup", "attributes": [{"type": "seawater", "value": {}}, {"type": "influence", "value": {"relative": 1}}]},
                            {"type": "buildingsEnabled", "value": {}},
                        ],
                    },
                ],
                "cameraExport": {"logarithmic": True, "modelVersion": 2},
            }
        ],
        "has_started": True,
        "has_finished": True,
        "playbackManager": {"range": {"start": 0, "end": dur}},
    }


def export_csv(csv_path: Path, out_dir: Path, *, name: str | None = None, fps: int = 30,
               step: int = 5, max_frames: int = CLOUD_MAX_FRAMES, start_s: float = 0.0,
               seconds: float | None = None, vfov_deg: float | None = None,
               width: int = DEFAULT_WIDTH, height: int = DEFAULT_HEIGHT) -> dict:
    """Export chase-v2 CSV to one or more `.esp` files + `esp-manifest.json` in `out_dir`."""
    if max_frames < 2:
        raise ValueError("max_frames must be at least 2")
    csv_path = Path(csv_path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    rows, src_fps = load_rows(csv_path)
    rows = resample_rows(rows, src_fps, fps)
    rows = slice_rows(rows, fps, start_s=start_s, seconds=seconds)
    if len(rows) < 2:
        raise ValueError("selected slice has fewer than 2 frames")

    stem = name or csv_path.parent.name or csv_path.stem
    vfov = round(default_vfov_deg(width, height) if vfov_deg is None else float(vfov_deg), 3)
    hfov = round(hfov_from_vfov(vfov, width, height), 2)

    # Split into contiguous non-overlapping chunks of at most `max_frames` frames.
    # Earth Studio renders frames 0..duration inclusive = (duration + 1) output frames.
    # Chunk k covers rows [i0 .. i0 + chunk_rows - 1]; next chunk starts at i0 + chunk_rows.
    parts = []
    total_rows = len(rows)
    i = 0
    while i < total_rows:
        rem = total_rows - i
        if rem == 1:
            # Avoid a 1-frame tail by folding into the previous chunk if possible.
            break
        take = min(max_frames, rem)
        # Don't leave a 1-row remainder for the next chunk.
        if total_rows - (i + take) == 1 and take > 2:
            take -= 1
        parts.append((i, i + take))
        i += take

    manifest_parts = []
    single = len(parts) == 1
    for p_idx, (a, b) in enumerate(parts, start=1):
        seg = rows[a:b]
        part_name = stem if single else f"{stem}-part{p_idx:02d}"
        esp = build_esp(seg, name=part_name, fps=fps, step=step, vfov_deg=vfov, width=width, height=height)
        fname = f"{part_name}.esp"
        (out_dir / fname).write_text(json.dumps(esp, separators=(",", ":")), encoding="utf-8")
        manifest_parts.append({
            "file": fname,
            "part": p_idx,
            "startFrame": a,
            "endFrame": b - 1,
            "frames": len(seg),
            "durationFrames": len(seg) - 1,
            "startT": float(seg[0]["t"]),
            "endT": float(seg[-1]["t"]),
            "startS": float(seg[0]["s"]),
            "endS": float(seg[-1]["s"]),
            "durationS": round((len(seg) - 1) / fps, 3),
        })

    manifest = {
        "format": "vtour-esp-export/1",
        "name": stem,
        "csv": str(csv_path.name),
        "srcFps": src_fps,
        "fps": int(fps),
        "step": int(step),
        "maxFrames": int(max_frames),
        "width": int(width),
        "height": int(height),
        "vfovDeg": vfov,
        "hfovDeg": hfov,
        "totalFrames": sum(p["frames"] for p in manifest_parts),
        "totalDurationS": round((sum(p["frames"] for p in manifest_parts) - 1) / fps, 3),
        "parts": manifest_parts,
    }
    (out_dir / "esp-manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def resolve_csv(target: str, data_dir: Path = DATA) -> tuple[Path, Path, str]:
    """Resolve a tour slug or direct CSV path into (csv_path, default_out_dir, project_name)."""
    p = Path(target)
    if p.is_file():
        return p, p.parent / "earth-studio", p.parent.name or p.stem
    jdir = Path(data_dir) / "journeys" / target
    csv_path = jdir / "camera-msfs-chase-v2.csv"
    if not csv_path.is_file():
        raise FileNotFoundError(f"no chase CSV found at {csv_path}")
    return csv_path, jdir / "earth-studio", target


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("target", help="Tour slug under data/journeys/<slug> or path to camera-msfs-chase-v2.csv")
    ap.add_argument("--out-dir", type=Path, default=None, help="Output folder (default: <journey>/earth-studio)")
    ap.add_argument("--name", default=None, help="Project name stem inside the .esp")
    ap.add_argument("--fps", type=int, default=30, help="Output frame rate (default: 30)")
    ap.add_argument("--step", type=int, default=5, help="Keyframe stride in frames (default: 5)")
    ap.add_argument("--max-frames", type=int, default=CLOUD_MAX_FRAMES,
                    help=f"Max frames per .esp chunk (default: {CLOUD_MAX_FRAMES}, Cloud Render daily limit)")
    ap.add_argument("--start-s", type=float, default=0.0, help="Start offset in seconds from row 0")
    ap.add_argument("--seconds", type=float, default=None, help="Optional clip length in seconds")
    ap.add_argument("--vfov", type=float, default=None,
                    help="Vertical FOV in degrees (default: matches chase_v2 72.04 deg hfov -> ~44.6 deg)")
    ap.add_argument("--data", type=Path, default=DATA, help="Data root directory")
    a = ap.parse_args(argv)

    csv_path, default_out, default_name = resolve_csv(a.target, data_dir=a.data)
    out_dir = a.out_dir or default_out
    manifest = export_csv(
        csv_path, out_dir, name=a.name or default_name, fps=a.fps, step=a.step,
        max_frames=a.max_frames, start_s=a.start_s, seconds=a.seconds, vfov_deg=a.vfov,
    )
    print(f"[esp_export] {len(manifest['parts'])} part(s), {manifest['totalFrames']} frames "
          f"({manifest['totalDurationS']:.1f}s @ {manifest['fps']} fps, vfov={manifest['vfovDeg']} deg / "
          f"hfov={manifest['hfovDeg']} deg) -> {out_dir}")
    for p in manifest["parts"]:
        print(f"  {p['file']}: frames {p['startFrame']}..{p['endFrame']} ({p['frames']} frames, {p['durationS']:.1f}s)")


if __name__ == "__main__":
    main()
