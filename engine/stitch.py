"""Stitch the square 90° Street View views of one pano into an equirectangular image.

The capture driver (player/scripts/sv_capture.mjs) saves h<heading>p<pitch>.png
views, all zoom 1 (90° across, measured), rectilinear, roll 0. Google's logo
and copyright are drawn along the bottom edge of every view, so the bottom
MASK_PX rows are ignored; every direction is still seen unmasked by another
view (the pitch -45° and +45° fillers overlap the strips). Each output pixel takes
the unmasked view whose axis is closest to it, sampled bilinearly. The
equirectangular centre is compass heading 0 (north), heading increasing to the
right, top = straight up.

    .venv\\Scripts\\python -m engine.stitch <pano-dir> <out.jpg> [--width 4096]
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import numpy as np
from PIL import Image

FOV_DEG = 90.0
MASK_PX = 40
CHUNK = 128


def _bilinear(img, u, v):
    h, w, _ = img.shape
    u = np.clip(u, 0, w - 1.001)
    v = np.clip(v, 0, h - 1.001)
    u0 = u.astype(np.int32)
    v0 = v.astype(np.int32)
    a = (u - u0)[:, None]
    b = (v - v0)[:, None]
    return (img[v0, u0] * (1 - a) * (1 - b) + img[v0, u0 + 1] * a * (1 - b)
            + img[v0 + 1, u0] * (1 - a) * b + img[v0 + 1, u0 + 1] * a * b)


def _views(pdir: Path):
    out = []
    for f in sorted(pdir.glob("h*p*.png")):
        m = re.fullmatch(r"h(-?\d+(?:\.\d+)?)p(-?\d+(?:\.\d+)?)", f.stem)
        if m:
            out.append((float(m.group(1)), float(m.group(2)), f))
    return out


_MAPS: dict = {}


def _map(views, size, width):
    """Per output pixel: which view, and where in it. Same for every pano with the same views."""
    key = (width, size, tuple((h, p) for h, p, _ in views))
    if key in _MAPS:
        return _MAPS[key]
    height = width // 2
    w, h = size
    f = (w / 2) / np.tan(np.radians(FOV_DEG / 2))
    sel = [[] for _ in views]
    uvs = [[] for _ in views]
    holes = 0
    lon1 = (np.arange(width, dtype=np.float32) + 0.5) / width * 2 * np.pi - np.pi
    for r0 in range(0, height, CHUNK):
        rows = np.arange(r0, min(height, r0 + CHUNK), dtype=np.float32)
        lon, lat = np.meshgrid(lon1, np.pi / 2 - (rows + 0.5) / height * np.pi)
        # World direction: E, N, U.
        e = (np.cos(lat) * np.sin(lon)).ravel()
        n = (np.cos(lat) * np.cos(lon)).ravel()
        up = np.sin(lat).ravel()
        best = np.full(e.shape, -2.0, dtype=np.float32)
        pick = np.full(e.shape, -1, dtype=np.int16)
        uv = np.zeros((len(views), 2, e.size), dtype=np.float32)
        for k, (hdg, pitch, _) in enumerate(views):
            th, tp = np.radians(hdg), np.radians(pitch)
            # Undo heading (about up), then pitch (about camera right).
            x = e * np.cos(th) - n * np.sin(th)
            z1 = e * np.sin(th) + n * np.cos(th)
            y = up * np.cos(tp) - z1 * np.sin(tp)
            z = up * np.sin(tp) + z1 * np.cos(tp)
            # Pixel indices (pixel i is centred on i + 0.5 in image coordinates).
            with np.errstate(divide="ignore", invalid="ignore"):
                u = w / 2 + f * x / z - 0.5
                v = h / 2 - f * y / z - 0.5
            ok = (z > 1e-6) & (u >= -0.5) & (u <= w - 0.5) & (v >= -0.5) & (v <= h - 0.5 - MASK_PX)
            better = ok & (z > best)
            best[better] = z[better]
            pick[better] = k
            uv[k, 0], uv[k, 1] = u, v
        base = r0 * width
        for k in range(len(views)):
            m = np.nonzero(pick == k)[0]
            sel[k].append(m + base)
            uvs[k].append(uv[k][:, m])
        holes += int((pick < 0).sum())
    out = ([np.concatenate(x) for x in sel], [np.concatenate(x, axis=1) for x in uvs], holes)
    _MAPS.clear()
    _MAPS[key] = out
    return out


def stitch(pdir: Path, width: int = 4096) -> tuple[Image.Image, dict]:
    views = _views(pdir)
    if len(views) < 6:
        raise ValueError(f"{pdir}: {len(views)} views, need at least 6")
    imgs = [np.asarray(Image.open(f).convert("RGB"), dtype=np.float32) for _, _, f in views]
    size = (imgs[0].shape[1], imgs[0].shape[0])
    sel, uvs, holes = _map(views, size, width)
    height = width // 2
    out = np.zeros((height * width, 3), dtype=np.uint8)
    for k, img in enumerate(imgs):
        if sel[k].size:
            out[sel[k]] = np.clip(_bilinear(img, uvs[k][0], uvs[k][1]), 0, 255).astype(np.uint8)
    return Image.fromarray(out.reshape(height, width, 3)), {
        "views": len(views), "width": width, "height": height, "holePx": holes,
        "viewShare": {f"h{views[k][0]:g}p{views[k][1]:g}": round(sel[k].size / (width * height), 4) for k in range(len(views))}}


def main(argv):
    pdir, out = Path(argv[0]), Path(argv[1])
    width = int(argv[argv.index("--width") + 1]) if "--width" in argv else 4096
    im, info = stitch(pdir, width)
    im.save(out, quality=90)
    print(info)


if __name__ == "__main__":
    main(sys.argv[1:])
