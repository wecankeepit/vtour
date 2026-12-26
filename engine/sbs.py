"""Side-by-side film of two views of one journey, synced by position on the route.

The master film keeps its own clock and audio (narration); the follower is retimed onto it frame by
frame. Sync rule, applied to any pair of films that carry a per-frame track (s along the route,
phase, stop):
  - each stop's dwell is matched frame for frame (both films dwell for the narration's length),
  - between dwells the follower is placed where it has covered the same fraction of the distance
    between the two stops as the master has (so both reach every corner together),
  - stretches where a film stands still (title, after the last arrival, credits) are matched
    linearly in time.

Tracks: a journey's inlay.json (the connector/dash-cam film) and camera-msfs.csv (the MSFS
bird's-eye film, same clock as the 1x film).

  python -m engine.sbs <slug> [--master trailer10-flat.mp4] [--follower msfs-birdseye-flat.mp4]
"""
from __future__ import annotations

import argparse
import csv
import json
import subprocess
from pathlib import Path

import cv2
import numpy as np

from .bake360 import ffmpeg_exe

JOURNEYS = Path(__file__).resolve().parent.parent / "data" / "journeys"


def track_inlay(path: Path) -> tuple[np.ndarray, list]:
    d = json.loads(path.read_text(encoding="utf-8"))
    fr = d["frames"]
    s = np.array([f[2] for f in fr], float)
    key = [(f[4], f[5]) for f in fr]
    return s, key


def track_msfs_csv(path: Path) -> tuple[np.ndarray, list]:
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    s = np.array([float(r["s"]) for r in rows], float)
    key = [(r["phase"], int(r["stop"]) if r["stop"] != "" else None) for r in rows]
    return s, key


def dwells(key: list) -> list[tuple[int, int, int]]:
    """(stop, first frame, end frame exclusive) of each stop's dwell, in order."""
    out, i, n = [], 0, len(key)
    while i < n:
        ph, st = key[i]
        if ph == "dwell":
            j = i
            while j < n and key[j] == (ph, st):
                j += 1
            out.append((st, i, j))
            i = j
        else:
            i += 1
    return out


def _moving(s: np.ndarray, a: int, b: int) -> tuple[int, int]:
    """First frame in [a, b) where s leaves its start value, first frame reaching its end value."""
    seg = s[a:b]
    lo, hi = seg[0], seg[-1]
    m0 = a + int(np.argmax(seg > lo + 0.05)) if hi - lo > 0.05 else a
    m1 = a + int(np.argmax(seg >= hi - 0.05)) if hi - lo > 0.05 else b
    return m0, max(m1, m0)


def _linear(k0, k1, j0, j1, out):
    n = k1 - k0
    if n <= 0:
        return
    out[k0:k1] = np.round(j0 + (np.arange(n) / n) * (j1 - j0)).astype(int)


def _by_distance(sm, sf, k0, k1, j0, j1, out):
    """Master frames [k0, k1) onto follower frames [j0, j1) by fraction of distance covered."""
    if k1 <= k0:
        return
    a_m, b_m = sm[k0], sm[k1 - 1]
    a_f, b_f = sf[j0], sf[max(j1 - 1, j0)]
    if b_m - a_m < 0.05 or b_f - a_f < 0.05:
        return _linear(k0, k1, j0, j1, out)
    frac_m = np.clip((sm[k0:k1] - a_m) / (b_m - a_m), 0, 1)
    frac_f = np.maximum.accumulate(np.clip((sf[j0:j1] - a_f) / (b_f - a_f), 0, 1))
    out[k0:k1] = j0 + np.minimum(np.searchsorted(frac_f, frac_m, side="left"), j1 - j0 - 1)


def _span(sm, sf, k0, k1, j0, j1, out):
    """A stretch between anchors: still parts linear in time, the moving part by distance."""
    km0, km1 = _moving(sm, k0, k1)
    jm0, jm1 = _moving(sf, j0, j1)
    _linear(k0, km0, j0, jm0, out)
    _by_distance(sm, sf, km0, km1 + 1, jm0, jm1 + 1, out)
    _linear(km1 + 1, k1, jm1 + 1, j1, out)


def frame_map(sm, km, sf, kf) -> np.ndarray:
    """For each master frame, the follower frame showing the same place."""
    dm, df = dwells(km), dwells(kf)
    if [d[0] for d in dm] != [d[0] for d in df]:
        raise SystemExit(f"stops differ: master dwells {dm}, follower dwells {df}")
    out = np.zeros(len(sm), int)
    pk, pj = 0, 0
    for (_, a, b), (_, c, d) in zip(dm, df):
        _span(sm, sf, pk, a, pj, c, out)
        n = min(b - a, d - c)               # dwells run for the narration: frame for frame
        out[a:a + n] = np.arange(c, c + n)
        _linear(a + n, b, c + n, d, out)
        pk, pj = b, d
    _span(sm, sf, pk, len(sm), pj, len(sf), out)
    return np.maximum.accumulate(np.clip(out, 0, len(sf) - 1))


def _label(img, text):
    cv2.putText(img, text, (18, 38), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 0), 4, cv2.LINE_AA)
    cv2.putText(img, text, (18, 38), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 1, cv2.LINE_AA)


def compose(slug: str, master: str, follower: str, out_name: str, half_w: int = 1280,
            labels=("Street level", "Drone's-eye, 120 m up")) -> Path:
    jdir = JOURNEYS / slug
    sm, km = track_inlay(jdir / "inlay.json")
    sf, kf = track_msfs_csv(jdir / "camera-msfs.csv")
    fmap = frame_map(sm, km, sf, kf)
    half_h = half_w * 9 // 16
    out = jdir / out_name
    tmp = out.with_suffix(".video.mp4")
    enc = subprocess.Popen([ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error", "-f", "rawvideo",
                            "-pix_fmt", "bgr24", "-s", f"{2 * half_w}x{half_h}", "-r", "30", "-i", "-",
                            "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p", str(tmp)],
                           stdin=subprocess.PIPE)
    cm, cf = cv2.VideoCapture(str(jdir / master)), cv2.VideoCapture(str(jdir / follower))
    jpos, fimg = -1, None
    for k in range(len(fmap)):
        ok, mimg = cm.read()
        if not ok:
            break
        want = int(fmap[k])
        while jpos < want:
            if jpos + 1 < want:
                ok = cf.grab()
            else:
                ok, fimg = cf.read()
            if not ok:
                break
            jpos += 1
        left = cv2.resize(mimg, (half_w, half_h), interpolation=cv2.INTER_AREA)
        right = cv2.resize(fimg, (half_w, half_h), interpolation=cv2.INTER_AREA)
        _label(left, labels[0])
        _label(right, labels[1])
        enc.stdin.write(np.hstack([left, right]).tobytes())
        if k % 600 == 0:
            print(f"  frame {k}/{len(fmap)}  follower {want}", flush=True)
    enc.stdin.close()
    enc.wait()
    subprocess.run([ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(tmp), "-i", str(jdir / master),
                    "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "copy", "-shortest", str(out)], check=True)
    tmp.unlink()
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("slug")
    ap.add_argument("--master", default="trailer10-flat.mp4")
    ap.add_argument("--follower", default="msfs-birdseye-flat.mp4")
    ap.add_argument("--out", default="sbs-dashcam-drone.mp4")
    a = ap.parse_args()
    print(compose(a.slug, a.master, a.follower, a.out))


if __name__ == "__main__":
    main()
