"""Phase 8 bake: render a pano package along its timeline into a 360 MP4 and a flat 16:9 director's cut.

One pass over the timeline (engine/timeline.py) writes both videos: for every
output frame the traveller's position s picks the panoramas on either side
(A behind, B ahead) and a transition mode turns them into the view from s:

- fade:  each panorama as captured, crossfaded around the midpoint (the gate 7
         bake, with a shorter blend).
- proxy: both panoramas reprojected to the traveller's position through a
         simple proxy scene (road plane CAM_H_M below the camera, everything
         else on a sphere PROXY_R_M away), then blended over the middle 30%
         of the spacing. No model; the road and nearby facades move with the
         traveller instead of popping.
- depth: as proxy, with per-pixel metric depth from engine/depth.py
         (Depth Anything V2 Small on CPU, scaled by the road plane).

Warps are computed as per-pixel lookup maps on a coarse grid (MAP_W) and
upsampled, then applied with OpenCV remap at full size. The 360 frame keeps
the gaze at its centre column; the flat cut is a rectilinear 1920x1080 view
along the gaze. Titles, stop names, the end card and each panorama's
"© Google · Street View YYYY-MM" are composited per frame. Audio (narration
and bed, engine/audio.py) is muxed afterwards; the 360 file then gets
Spherical Video V1 metadata with spatial-media.

    .venv\\Scripts\\python -m engine render <package> [--transition fade|proxy|depth] [--cruise 3]
        [--dwell 8] [--t0 S --t1 S] [--no-flat] [--no-360] [--name NAME]
"""
from __future__ import annotations

import bisect
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from . import storycard
from . import timeline as TL
from .bake360 import ffmpeg_exe
from .package import PACKAGES, SHARED

ROOT = Path(__file__).resolve().parents[1]
RENDERS = ROOT / "data" / "renders"
CAM_H_M = 2.5
PROXY_R_M = 14.0
BLEND_FRAC = 0.3          # warped modes blend over the middle 30% of the spacing (gate 8: 40% ghosted)
FADE_M = 4.0              # fade mode: blend width in metres (gate 7 used 6 m)
END_CARD_TAU_S = 3.0      # under the credits the final story card's Ken Burns runs on, settling over this
CHUNK_S = 60              # rendered in resumable 60 s chunks, joined without re-encoding
MAP_W = 1024              # 360 lookup maps are computed at 1024 x 512 and upsampled
FLAT_W, FLAT_H, FLAT_HFOV = 1920, 1080, 80.0
FLAT_MAP_W = 480
DEPTH_ITERS = 3
DWELL_BLEND_S = 0.6       # blend from the arrival pano into the stop's dwell pano
NADIR_FADE = (-75.0, -50.0)  # warp fades out below -50° elevation: the fold under the camera is all blur
R_EARTH = 6371008.8
# 4K x264 is the slowest stage; veryfast measured 2.2x medium at a slightly smaller file (CRF 20, 4096x2048).
X264 = {"360": ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-threads", "6"],
        "flat": ["-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p", "-threads", "4"]}


def log(msg):
    print(f"[render] {msg}", file=sys.stderr, flush=True)


def _smooth(x):
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3 - 2 * x)


class Panos:
    """A package's panoramas: positions (local metres), images and depth, loaded on demand."""

    def __init__(self, pkg: dict, pdir: Path, capture_dir: Path | None):
        self.pkg, self.pdir, self.capture_dir = pkg, pdir, capture_dir
        self.p = sorted(pkg["panos"], key=lambda x: x["s"])
        self.s = [x["s"] for x in self.p]
        self.ids = [x["id"] for x in self.p]
        lat0, lon0 = self.p[0]["lat"], self.p[0]["lon"]
        k = math.cos(math.radians(lat0))
        self.pos = np.array([[math.radians(x["lon"] - lon0) * R_EARTH * k, math.radians(x["lat"] - lat0) * R_EARTH, 0.0]
                             for x in self.p])
        self._img: dict[int, np.ndarray] = {}
        self._dep: dict[int, np.ndarray] = {}

    def img(self, i):
        if i not in self._img:
            if len(self._img) >= 4:
                self._img.pop(next(iter(self._img)))
            im = cv2.imread(str(self.pdir / self.p[i]["file"]), cv2.IMREAD_COLOR)
            self._img[i] = im
        return self._img[i]

    def depth(self, i):
        if i not in self._dep:
            from .depth import ensure, ensure_package
            if len(self._dep) >= 4:
                self._dep.pop(next(iter(self._dep)))
            from .capdir import capture_dir
            cap = capture_dir(self.capture_dir, self.p[i]["id"]) if self.capture_dir else None
            if cap is not None and ((cap / "depth.npy").exists() or (cap / "h0p0.png").exists()):
                self._dep[i] = ensure(self.capture_dir, self.p[i]["id"]).astype(np.float32)
            else:
                # The raw capture views are gone (recycled 2026-11-04): depth from the package's own equirect.
                self._dep[i] = ensure_package(self.pdir, self.p[i]).astype(np.float32)
        return self._dep[i]

    def pair(self, s):
        k = bisect.bisect_right(self.s, s) - 1
        if k < 0:
            return 0, 0, 0.0
        if k >= len(self.s) - 1:
            return len(self.s) - 1, len(self.s) - 1, 0.0
        a, b = k, k + 1
        return a, b, (s - self.s[a]) / max(1e-6, self.s[b] - self.s[a])


def _grid_equirect(w):
    h = w // 2
    lon = (np.arange(w, dtype=np.float32) + 0.5) / w * 2 * np.pi - np.pi
    lat = np.pi / 2 - (np.arange(h, dtype=np.float32) + 0.5) / h * np.pi
    lon, lat = np.meshgrid(lon, lat)
    return lon, lat


def _grid_flat(w, h, hfov):
    f = (w / 2) / math.tan(math.radians(hfov / 2))
    u, v = np.meshgrid((np.arange(w, dtype=np.float32) + 0.5) - w / 2, h / 2 - (np.arange(h, dtype=np.float32) + 0.5))
    return u, v, f


class Warper:
    """Lookup maps from an output view (gaze-relative directions) into one source panorama.

    The output grids are fixed in the gaze frame, so their directions are
    computed once and only rotated by the gaze each frame. An unwarped 360
    frame is a horizontal roll of the panorama; resize and remap run through
    OpenCV's OpenCL path (the GPU) when it is available."""

    def __init__(self, panos: Panos, mode: str):
        self.panos, self.mode = panos, mode
        self._grids: dict = {}
        # JOURNEY_NO_GPU=1 keeps remaps on the CPU (when the GPU belongs to another job).
        self.gpu = cv2.ocl.haveOpenCL() and not os.environ.get("JOURNEY_NO_GPU")
        cv2.ocl.setUseOpenCL(self.gpu)
        self._umat: dict = {}

    def grid(self, kind, pitch_deg, hfov=None):
        hfov = FLAT_HFOV if hfov is None else hfov
        key = (kind, round(pitch_deg, 2)) if kind == "360" else (kind, round(pitch_deg, 2), round(hfov, 2))
        if key not in self._grids:
            if len(self._grids) >= 48:  # per-frame fields of view (the connector's ease into a stop)
                self._grids.pop(next(iter(self._grids)))
            if kind == "360":
                lon, lat = _grid_equirect(MAP_W)
                e0, n0, up = np.cos(lat) * np.sin(lon), np.cos(lat) * np.cos(lon), np.sin(lat)
                rel = lon
            else:
                u, v, f = _grid_flat(FLAT_MAP_W, FLAT_MAP_W * FLAT_H // FLAT_W, hfov)
                norm = np.sqrt(u * u + v * v + f * f)
                x, y, z = u / norm, v / norm, f / norm
                tp = math.radians(pitch_deg)
                up = y * math.cos(tp) + z * math.sin(tp)
                n0 = -y * math.sin(tp) + z * math.cos(tp)
                e0 = x
                rel = np.arctan2(e0, n0)
                lat = np.arcsin(np.clip(up, -1, 1))
            k = _smooth((np.degrees(lat) - NADIR_FADE[0]) / (NADIR_FADE[1] - NADIR_FADE[0])).astype(np.float32)
            self._grids[key] = (e0.astype(np.float32), n0.astype(np.float32), up.astype(np.float32), rel.astype(np.float32),
                                lat.astype(np.float32), k)
        return self._grids[key]

    def _src(self, i):
        img = self.panos.img(i)
        if not self.gpu:
            return img
        if i not in self._umat:
            if len(self._umat) >= 3:
                self._umat.pop(next(iter(self._umat)))
            self._umat[i] = cv2.UMat(img)
        return self._umat[i]

    def maps(self, kind, i, P, gaze_deg, pitch_deg, out_w, out_h, hfov=None):
        p = self.panos.p[i]
        img = self.panos.img(i)
        H, W = img.shape[:2]
        c = math.radians(p["centerHeading"])
        g = math.radians(gaze_deg)
        delta = P - self.panos.pos[i]
        warp = self.mode != "fade" and bool(delta.any())
        if kind == "360" and not warp:
            # The gaze at the centre column: a pure roll of the panorama.
            out = np.roll(img, -int(round((g - c) / (2 * np.pi) * W)), axis=1)
            return out if (out_w, out_h) == (W, H) else cv2.resize(out, (out_w, out_h), interpolation=cv2.INTER_AREA)
        e0, n0, up, rel, lat, kfade = self.grid(kind, pitch_deg, hfov)
        lon_w = rel + g
        if not warp:
            mx = ((lon_w - c) / (2 * np.pi) + 0.5) * W - 0.5
            my = (0.5 - lat / np.pi) * H - 0.5
        else:
            cg, sg = math.cos(g), math.sin(g)
            e = e0 * cg + n0 * sg
            n = -e0 * sg + n0 * cg
            with np.errstate(divide="ignore", invalid="ignore"):
                r = np.where(up < -1e-3, CAM_H_M / -up, np.inf)
            r = np.minimum(r, PROXY_R_M).astype(np.float32)
            dx, dy, dz = (float(v) for v in delta)
            X = [r * e + dx, r * n + dy, r * up + dz]
            if self.mode == "depth":
                D = self.panos.depth(i)
                dh, dw = D.shape
                for _ in range(DEPTH_ITERS):
                    norm = np.sqrt(X[0] ** 2 + X[1] ** 2 + X[2] ** 2) + 1e-6
                    ds = [X[0] / norm, X[1] / norm, X[2] / norm]
                    lon_s = np.arctan2(ds[0], ds[1]) - c
                    lat_s = np.arcsin(np.clip(ds[2], -1, 1))
                    mxd = ((lon_s / (2 * np.pi) + 0.5) % 1.0) * dw - 0.5
                    myd = (0.5 - lat_s / np.pi) * dh - 0.5
                    rs = cv2.remap(D, mxd.astype(np.float32), myd.astype(np.float32), cv2.INTER_LINEAR, borderMode=cv2.BORDER_WRAP)
                    # Project the source's surface point back onto the output ray.
                    r = np.maximum(0.5, (rs * ds[0] - dx) * e + (rs * ds[1] - dy) * n + (rs * ds[2] - dz) * up)
                    X = [r * e + dx, r * n + dy, r * up + dz]
            norm = np.sqrt(X[0] ** 2 + X[1] ** 2 + X[2] ** 2) + 1e-6
            se, sn, su = X[0] / norm, X[1] / norm, X[2] / norm
            # Fade the warp out toward the nadir, where it folds.
            se, sn, su = e + kfade * (se - e), n + kfade * (sn - n), up + kfade * (su - up)
            lon_s = np.arctan2(se, sn)
            lat_s = np.arctan2(su, np.sqrt(se * se + sn * sn))
            # Unwrapped source x: the output ray's own longitude plus the (small) warp offset.
            dlon = (lon_s - lon_w + np.pi) % (2 * np.pi) - np.pi
            mx = ((lon_w - c) / (2 * np.pi) + 0.5) * W + dlon / (2 * np.pi) * W - 0.5
            my = (0.5 - lat_s / np.pi) * H - 0.5
        mx, my = mx.astype(np.float32), my.astype(np.float32)
        if self.gpu:
            mx = cv2.resize(cv2.UMat(mx), (out_w, out_h), interpolation=cv2.INTER_LINEAR)
            my = cv2.resize(cv2.UMat(my), (out_w, out_h), interpolation=cv2.INTER_LINEAR)
            return cv2.remap(self._src(i), mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_WRAP).get()
        mx = cv2.resize(mx, (out_w, out_h), interpolation=cv2.INTER_LINEAR)
        my = cv2.resize(my, (out_w, out_h), interpolation=cv2.INTER_LINEAR)
        return cv2.remap(img, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_WRAP)


def blend_weight(mode, spacing, f):
    if mode == "fade" or spacing > TL.GAP_M:
        k = min(0.6, FADE_M / max(spacing, 1e-6)) if spacing <= TL.GAP_M else 0.5
    else:
        k = BLEND_FRAC
    return float(_smooth((f - (0.5 - k / 2)) / k))


# --- overlays ---------------------------------------------------------------

_FONTS: dict = {}


def _font(size, bold=False):
    key = (size, bold)
    if key not in _FONTS:
        for name in (("arialbd.ttf" if bold else "arial.ttf"), "DejaVuSans.ttf"):
            try:
                _FONTS[key] = ImageFont.truetype(name, size)
                break
            except OSError:
                continue
        else:
            _FONTS[key] = ImageFont.load_default()
    return _FONTS[key]


_PANELS: dict = {}


def panel(lines, size, *, bold_first=False, pad=None, bg=170, width=None):
    """RGBA panel (numpy, BGR + alpha) with one or more text lines; cached."""
    key = (tuple(lines), size, bold_first, bg, width)
    if key in _PANELS:
        return _PANELS[key]
    pad = pad or size // 2
    fonts = [_font(int(size * 1.35) if (bold_first and i == 0) else size, bold_first and i == 0) for i in range(len(lines))]
    dummy = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    boxes = [dummy.textbbox((0, 0), t, font=f) for t, f in zip(lines, fonts)]
    tw = max(b[2] for b in boxes)
    if width:
        tw = max(tw, width - 2 * pad)
    gap = size // 3
    th = sum(b[3] for b in boxes) + gap * (len(lines) - 1)
    im = Image.new("RGBA", (tw + 2 * pad, th + 2 * pad), (0, 0, 0, bg))
    d = ImageDraw.Draw(im)
    y = pad
    for (t, f, b) in zip(lines, fonts, boxes):
        d.text(((im.width - b[2]) // 2, y), t, font=f, fill=(255, 255, 255, 255))
        y += b[3] + gap
    a = np.asarray(im)
    out = np.dstack([a[..., 2], a[..., 1], a[..., 0], a[..., 3]])
    _PANELS[key] = out
    return out


def paste(frame, pnl, cx, cy, alpha=1.0, wrap=False):
    if alpha <= 0.001:
        return
    h, w = pnl.shape[:2]
    H, W = frame.shape[:2]
    x0, y0 = int(cx - w / 2), int(cy - h / 2)
    y1, y2 = max(0, y0), min(H, y0 + h)
    if y1 >= y2:
        return
    cols = np.arange(x0, x0 + w)
    if wrap:
        cols = cols % W
        keep = np.ones(w, bool)
    else:
        keep = (cols >= 0) & (cols < W)
    cols = cols[keep]
    src = pnl[y1 - y0:y2 - y0][:, keep]
    a = (src[..., 3:4].astype(np.float32) / 255.0) * alpha
    region = frame[y1:y2][:, cols].astype(np.float32)
    frame[y1:y2, cols] = (region * (1 - a) + src[..., :3].astype(np.float32) * a).astype(np.uint8)


def _clear(card: float) -> float:
    """Overlays a story card replaces (stop name, panorama credit) are gone by a third of the way into its fade."""
    return max(0.0, 1.0 - 3.0 * card)


def wrap_credit(text: str, width: int) -> list[str]:
    """A credit as lines of at most `width` characters, broken at its " · " separators."""
    lines, cur = [], ""
    for part in text.split(" · "):
        nxt = f"{cur} · {part}" if cur else part
        if cur and len(nxt) > width:
            lines.append(cur)
            cur = part
        else:
            cur = nxt
    return lines + [cur] if cur else lines


def _fade(t, t0, t1, ramp=1.0):
    if t < t0 or t > t1:
        return 0.0
    return float(min(1.0, (t - t0) / ramp, (t1 - t) / ramp))


def pano_caption(p):
    if p.get("provider") == "streetview":
        return f"{p.get('credit') or '© Google'} · Street View {p.get('capturedAt') or ''}".strip()
    return f"Mapillary @{p.get('credit') or ''} · CC BY-SA 4.0"


CREDITS = ["Imagery: Google Street View (© Google, dates on screen)", "Map data © OpenStreetMap contributors (ODbL)",
           "Routing: GraphHopper", "Stories: Explore Baltimore Heritage", "Personal, non-commercial journey"]
CREDITS_MESH = ["Imagery: Google Photorealistic 3D Tiles and Street View (© Google, dates on screen)", *CREDITS[1:]]


class Overlay:
    def __init__(self, tl: TL.Timeline, rail: dict, credits: list[str] = CREDITS):
        self.tl, self.rail, self.credit_lines = tl, rail, credits
        self.stops = {e["stop"]: e for e in tl.events if e["type"] == "stop"}
        self.title = next(e for e in tl.events if e["type"] == "title")
        self.credits = next(e for e in tl.events if e["type"] == "credits")
        self.approach_s = 4.0

    def stop_alpha(self, fr: TL.Frame):
        best = (0.0, None)
        for i, e in self.stops.items():
            a = _fade(fr.t, e["t0"] - self.approach_s, e["t1"] + 1.0)
            if a > best[0]:
                best = (a, i)
        return best

    def draw360(self, img, fr, caption, card: float = 0.0):
        H, W = img.shape[:2]
        cx = W // 2
        s = max(14, H // 48)
        cap = panel(wrap_credit(caption, 44), s, bg=200)  # 44 characters stay inside each quarter of the sphere
        # Ahead, both sides and behind: the credit is on screen wherever the viewer looks.
        for x in (cx, cx - W // 4, cx + W // 4, cx + W // 2):
            paste(img, cap, x, int(H * 0.68), _clear(card), wrap=True)
        a = _fade(fr.t, self.title["t0"], self.title["t1"])
        if a:
            st = self.rail.get("stats", {})
            sub = f"{st.get('lengthM', self.rail['samples'][-1]['s']) / 1000:.1f} km · {len(self.rail.get('stops', []))} stops"
            paste(img, panel([self.rail["title"], sub], H // 30, bold_first=True), cx, int(H * 0.42), a)
        a, i = self.stop_alpha(fr)
        if a and i is not None:
            paste(img, panel([self.rail["stops"][i]["title"]], H // 40, bold_first=True), cx, int(H * 0.58), a * _clear(card))
        a = _fade(fr.t, self.credits["t0"], self.credits["t1"] + 2, 1.5)
        if a:
            img[:] = (img.astype(np.float32) * (1 - 0.6 * a)).astype(np.uint8)
            card = panel([self.rail["title"], *self.credit_lines], H // 44, bold_first=True)
            paste(img, card, cx, H // 2, a)
            paste(img, card, cx + W // 2, H // 2, a, wrap=True)

    avoid: tuple[int, int, int, int] | None = None   # (x0, y0, w, h) the centred panels keep clear of (the inlay)

    @staticmethod
    def _fit(lines, size: int, W: int, **kw):
        """panel(lines, size) with the font stepped down until it fits the frame width less margins."""
        pnl = panel(lines, size, **kw)
        while pnl.shape[1] > W - W // 40 and size > 12:
            size -= 1
            pnl = panel(lines, size, **kw)
        return pnl

    def _stop_panel(self, title: str, W: int, H: int):
        """The stop's name, bottom left; with an inlay in the bottom-right rows its font steps down
        until the panel ends left of the inlay (Penn's and Key Highway's "Jim Rouse Center of the
        American Visionary Art Museum" ran 148 px over it)."""
        size = H // 26
        pnl = panel([title], size, bold_first=True)
        if self.avoid is None:
            return pnl
        x0, y0, w, h = self.avoid
        room = x0 - H // 60 - W // 20
        while pnl.shape[1] > room and int(H * 0.8) + pnl.shape[0] / 2 > y0 and size > 12:
            size -= 1
            pnl = panel([title], size, bold_first=True)
        return pnl

    def _clear_y(self, pnl, cx: float, cy: float, H: int) -> float:
        """cy for a centred panel, moved up just enough to clear `avoid` when it would overlap it."""
        if self.avoid is None:
            return cy
        x0, y0, w, h = self.avoid
        ph, pw = pnl.shape[:2]
        m = H // 60
        if cx + pw / 2 + m <= x0 or cx - pw / 2 - m >= x0 + w or cy + ph / 2 + m <= y0 or cy - ph / 2 - m >= y0 + h:
            return cy
        return max(ph / 2 + H // 30, y0 - m - ph / 2)

    def draw_flat(self, img, fr, caption, card: float = 0.0):
        H, W = img.shape[:2]
        cap = panel(wrap_credit(caption, 60), H // 45, bg=150)
        # Right-aligned inside the frame: a long 3D Tiles credit no longer runs off the edge.
        paste(img, cap, W - W // 60 - cap.shape[1] // 2, H - H // 60 - cap.shape[0] // 2, _clear(card))
        a = _fade(fr.t, self.title["t0"], self.title["t1"])
        if a:
            st = self.rail.get("stats", {})
            sub = f"{st.get('lengthM', self.rail['samples'][-1]['s']) / 1000:.1f} km · {len(self.rail.get('stops', []))} stops"
            pnl = self._fit([self.rail["title"], sub], H // 22, W, bold_first=True)
            paste(img, pnl, W // 2, self._clear_y(pnl, W // 2, int(H * 0.4), H), a)
        a, i = self.stop_alpha(fr)
        if a and i is not None:
            pnl = self._stop_panel(self.rail["stops"][i]["title"], W, H)
            paste(img, pnl, W // 20 + pnl.shape[1] // 2, int(H * 0.8), a * _clear(card))
        a = _fade(fr.t, self.credits["t0"], self.credits["t1"] + 2, 1.5)
        if a:
            img[:] = (img.astype(np.float32) * (1 - 0.6 * a)).astype(np.uint8)
            pnl = self._fit([self.rail["title"], *self.credit_lines], H // 30, W, bold_first=True)
            paste(img, pnl, W // 2, self._clear_y(pnl, W // 2, H // 2, H), a)


# --- render -----------------------------------------------------------------

NVENC = {k: ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "21", "-b:v", "0", "-pix_fmt", "yuv420p"]
         for k in ("360", "flat")}
_nvenc_ok: bool | None = None


def nvenc_ok() -> bool:
    """h264_nvenc opens at 4096x2048 (needs a recent NVIDIA driver); probed once."""
    global _nvenc_ok
    if _nvenc_ok is None:
        r = subprocess.run([ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=4096x2048:r=30",
                            "-t", "0.5", *NVENC["360"], "-f", "null", "-"], capture_output=True)
        _nvenc_ok = r.returncode == 0
        log(f"encoder: {'h264_nvenc' if _nvenc_ok else 'libx264 (h264_nvenc unavailable)'}")
    return _nvenc_ok


def _encoder(path: Path, w: int, h: int, fps: int, kind: str):
    codec = NVENC[kind] if nvenc_ok() else X264[kind]
    return subprocess.Popen([ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24",
                             "-s", f"{w}x{h}", "-r", str(fps), "-i", "-", *codec, str(path)], stdin=subprocess.PIPE)


MODE_ALIASES = {"hybrid": "street-follow"}  # the old name of street-follow, still accepted


def connector_timeline(pdir, panos, rail, narr, *, fps: int = 30, rate: float | None = None, dwell: float = TL.DWELL_S):
    """The connector film's timeline, as render() builds it: (timeline, links, link heading stats)."""
    from . import connector as CN
    links = CN.load_links(pdir)
    if links is None:
        log("no links.json in the package: each pano faces the 3-pano travel bearing (engine/connector.py fetch_links)")
    heads, lstats = CN.link_headings(panos.p, links)
    tl = TL.build_connector(rail, panos.s, heads, fps=fps, rate=rate or TL.CONNECTOR_RATE, dwell=dwell,
                            narration_s={i: n["seconds"] for i, n in narr.items()}, pano_ids=[x["id"] for x in panos.p])
    return tl, links, lstats


def inlay_for(name: str, *, fps: int = 30, rate: float | None = None, dwell: float = TL.DWELL_S, voice: str | None = None,
              opts: dict | None = None, write: bool = True):
    """The connector film's inlay map (engine/inlay.py) without rendering: (Inlay, timeline). Writes
    data/journeys/<slug>/inlay.json (per-frame positions for the player) unless write is False."""
    from . import audio as AU
    pdir = PACKAGES / name
    pkg = json.loads((pdir / "package.json").read_text(encoding="utf-8"))
    rail = pkg["rail"]
    panos = Panos(pkg, pdir, None)
    narr = AU.narrate_stops(rail, voice=voice)
    tl, _, _ = connector_timeline(pdir, panos, rail, narr, fps=fps, rate=rate, dwell=dwell)
    opts = {**INLAY_DEFAULTS, **(opts or {})}
    cards = _story_cards(name, pdir, rail, tl, 1536, 768, text_right=_inlay_reserve(opts))
    return _make_inlay(rail, tl, panos, cards, _end_card(tl, cards, fps), opts, fps, write), tl


def _inlay_defaults() -> dict:
    from .inlay import STYLE
    return {"width": STYLE["width"], "corner": STYLE["corner"], "context": True}


INLAY_DEFAULTS = _inlay_defaults()   # from engine/inlay_style.json


def _inlay_reserve(opts: dict | None) -> int:
    """Pixels at the right of a flat frame a story card's caption keeps clear of (the inlay's column)."""
    if not opts or opts.get("corner", "br")[1] != "r":
        return 0
    return int(round(FLAT_W * opts.get("width", 0.2))) + FLAT_W // 40 + FLAT_W // 60


def _make_inlay(rail, tl, panos, cards, end_card, opts, fps, write=True):
    from . import inlay as IN
    pos = IN.positions(tl, panos, rail, card_stops=set(cards), end_card=end_card["stop"] if end_card else None,
                       card_fade_s=storycard.FADE_S)
    jdir = IN.JOURNEYS / rail["slug"]
    arrivals = IN.stop_arrivals(tl)
    probe = IN.Inlay(rail, pos, FLAT_W, FLAT_H, None, width=opts["width"], corner=opts["corner"])
    ctx = IN.context(probe.mf.bbox_latlon(), jdir / "inlay-context.json") if opts.get("context") else None
    inl = IN.Inlay(rail, pos, FLAT_W, FLAT_H, ctx, width=opts["width"], corner=opts["corner"], mf=probe.mf,
                   arrivals=arrivals, fps=fps)
    if write:
        jdir.mkdir(parents=True, exist_ok=True)
        tmp = jdir / "inlay.json.tmp"
        tmp.write_text(json.dumps(IN.positions_json(pos, inl.mf, rail, fps, {"options": opts}, arrivals)), encoding="utf-8")
        tmp.replace(jdir / "inlay.json")
    return inl


def render(name: str, *, mode: str = "street", transition: str = "proxy", cruise: float | None = None, dwell: float = TL.DWELL_S,
           fps: int = 30, t0: float | None = None, t1: float | None = None, do_360: bool = True, do_flat: bool = True,
           out_name: str | None = None, size360: int = 4096, audio: bool = True, voice: str | None = None,
           height: float | None = None, clear: bool = True, hyperlapse: float | None = None,
           connector: bool = False, rate: float | None = None, blur: float | None = None, inlay: dict | None = None) -> dict:
    """mode: street (panoramas only; the default), street-follow (experimental: the 3D Tiles mesh
    moves between stops, the stop's panorama through each dwell; "hybrid" is its old name) or air
    (mesh only, for tests).

    Street mode, hyperlapse=K: cruise at K x walking speed (3 m/s), slow in and out of stops over
    3 s, gaze locked on a look-at target (engine/timeline.py) instead of forward. The dash-cam
    journey was street mode with hyperlapse=10 until Nov 4, 2026.

    Street mode, connector=True: the dash-cam journey since Nov 4, 2026 (engine/connector.py): hard
    cuts from pano to pano at `rate` panos a second (12 by default, easing to 5 into and out of each
    stop), each facing the road's own direction (Street View links), with a depth motion blur of
    `blur` (0.05) of the gap to the next pano; dwells as before."""
    mode = MODE_ALIASES.get(mode, mode)
    if mode in ("street-follow", "air"):
        from .hybrid import CRUISE_H_M
        return render_mesh(name, mode=mode, cruise=cruise or TL.CRUISE_MPS, dwell=dwell, fps=fps, t0=t0, t1=t1,
                           do_360=do_360, do_flat=do_flat, out_name=out_name, size360=size360, audio=audio, voice=voice,
                           height=height or CRUISE_H_M, clear=clear)
    cruise = cruise or TL.CRUISE_MPS
    from . import audio as AU
    pdir = PACKAGES / name
    pkg = json.loads((pdir / "package.json").read_text(encoding="utf-8"))
    rail = pkg["rail"]
    cap_dir = SHARED / "data" / "captures" / rail["slug"]
    panos = Panos(pkg, pdir, cap_dir if cap_dir.exists() else None)
    if transition == "depth" and panos.capture_dir is None:
        raise SystemExit("depth transitions need the raw capture views (data/captures/<slug>)")
    narr = AU.narrate_stops(rail, voice=voice) if audio else {}
    hl = dict(cruise=TL.CRUISE_MPS * hyperlapse, accel=TL.CRUISE_MPS * hyperlapse / 3.0, gaze="lookat", gaze_tau=1.0)         if hyperlapse else dict(cruise=cruise)
    cn_info, cwarp = None, None
    if connector:
        from . import connector as CN
        rate = rate or TL.CONNECTOR_RATE
        blur = CN.BLUR if blur is None else blur
        tl, links, lstats = connector_timeline(pdir, panos, rail, narr, fps=fps, rate=rate, dwell=dwell)
        cwarp = Warper(CN.BlurredPanos(panos, list(range(len(panos.p))), tl.pano_ease, blur), "fade")
        cn_info = {"ratePanosPerS": rate, "minRate": min(TL.CONNECTOR_MIN_RATE, rate), "easeM": TL.CONNECTOR_EASE_M,
                   "blurOfGap": blur, "blurSamples": CN.BLUR_SAMPLES, "hfov": TL.CONNECTOR_HFOV, "heading": lstats,
                   "linksSha1": __import__("hashlib").sha1((pdir / "links.json").read_bytes()).hexdigest() if links else None}
    else:
        tl = TL.build(rail, panos.s, fps=fps, dwell=dwell, narration_s={i: n["seconds"] for i, n in narr.items()},
                      pano_ids=[x["id"] for x in panos.p], **hl)
    cruise = hl["cruise"]
    frames = tl.frames
    k0 = int((t0 or 0) * fps)
    k1 = int(t1 * fps) if t1 is not None else len(frames)
    frames = frames[k0:k1]
    out_dir = RENDERS / name
    out_dir.mkdir(parents=True, exist_ok=True)
    tag = out_name or f"{transition}-c{cruise:g}"
    W360, H360 = size360, size360 // 2
    warper = Warper(panos, transition)
    ov = Overlay(tl, rail)
    if inlay is not None:
        inlay = {**INLAY_DEFAULTS, **inlay}
    cards = _story_cards(name, pdir, rail, tl, W360, H360, text_right=_inlay_reserve(inlay))
    end_card = _end_card(tl, cards, fps)
    # The inlay map over the flat cut (engine/inlay.py): built from the whole timeline, so a segment
    # render (t0/t1) shows the same map as the full film.
    inl = _make_inlay(rail, tl, panos, cards, end_card, inlay, fps) if inlay is not None and do_flat else None
    if inl is not None:
        ov.avoid = inl.reserved()
    seg_dir = out_dir / f"{tag}.chunks"
    # Chunks only resume against the same package and settings; a rebuilt package starts over.
    import hashlib
    import shutil
    stamp = hashlib.sha1((pdir / "package.json").read_bytes() + json.dumps(
        [transition, cruise, dwell, fps, t0, t1, do_360, do_flat, size360, hyperlapse]
        + ([cn_info] if cn_info else []) + ([inlay] if inlay else [])).encode()).hexdigest()
    if seg_dir.exists() and (seg_dir / "stamp").exists() and (seg_dir / "stamp").read_text() != stamp:
        log("package or settings changed since the last attempt; starting this render over")
        shutil.rmtree(seg_dir)
    seg_dir.mkdir(exist_ok=True)
    (seg_dir / "stamp").write_text(stamp)
    kinds = [k for k, on in (("360", do_360), ("flat", do_flat)) if on]
    step = CHUNK_S * fps
    render_s = 0.0
    for c0 in range(0, len(frames), step):
        ci = c0 // step
        done = seg_dir / f"{ci:04d}.json"
        if done.exists():
            render_s += json.loads(done.read_text(encoding="utf-8"))["renderS"]
            continue
        t_start = time.time()
        tmp = {k: seg_dir / f"{ci:04d}-{k}.tmp.mp4" for k in kinds}
        enc = {"360": _encoder(tmp["360"], W360, H360, fps, "360") if do_360 else None,
               "flat": _encoder(tmp["flat"], FLAT_W, FLAT_H, fps, "flat") if do_flat else None}
        last_key, last = None, None
        chunk = frames[c0:c0 + step]
        for n, fr in enumerate(chunk):
            a, b, f = panos.pair(fr.s)
            if a == b and fr.s < panos.s[0]:
                f = 0.0
            if cwarp is not None:
                a = b = fr.pano   # connector: exactly this pano, a hard cut
                f = 0.0
            spacing = panos.s[b] - panos.s[a] if b != a else 0.0
            w = blend_weight(transition, spacing, f) if b != a else 0.0
            P = panos.pos[a] + f * (panos.pos[b] - panos.pos[a]) if b != a else panos.pos[a]
            st = tl.stops[fr.stop] if fr.stop is not None else None
            if fr.phase == "dwell" and st and st.dwell_pano_id in panos.ids:
                # Hold exactly the stop's dwell pano, blending in from the arrival pano.
                d = panos.ids.index(st.dwell_pano_id)
                src = a if f < 0.5 else b
                a, b = src, d
                w = 1.0 if src == d else float(_smooth(fr.dwell_t / DWELL_BLEND_S))
                P = panos.pos[d]
                spacing = float(np.linalg.norm(panos.pos[d] - panos.pos[src]))
            key = (a, b, round(f, 4), round(fr.gaze_yaw, 2), round(fr.gaze_pitch, 2), fr.phase == "dwell",
                   round(fr.hfov or 0.0, 2))
            if key == last_key:
                out360, outf = last
            elif cwarp is not None and fr.phase != "dwell":
                # Connector: the pano's blurred equirect, viewed at this frame's gaze and field of view.
                out360 = cwarp.maps("360", a, panos.pos[a], fr.gaze_yaw, 0.0, W360, H360) if "360" in kinds else None
                outf = cwarp.maps("flat", a, panos.pos[a], fr.gaze_yaw, fr.gaze_pitch, FLAT_W, FLAT_H, fr.hfov)                     if "flat" in kinds else None
                last_key, last = key, (out360, outf)
            else:
                warper.mode = "fade" if spacing > TL.GAP_M else transition
                outs = []
                for kind, ow, oh in (("360", W360, H360), ("flat", FLAT_W, FLAT_H)):
                    if kind not in kinds:
                        outs.append(None)
                        continue
                    pitch = fr.gaze_pitch if kind == "flat" else 0.0
                    hf = fr.hfov if kind == "flat" else None
                    ia = warper.maps(kind, a, P, fr.gaze_yaw, pitch, ow, oh, hf) if w < 0.999 else None
                    ib = warper.maps(kind, b, P, fr.gaze_yaw, pitch, ow, oh, hf) if w > 0.001 else None
                    outs.append(ia if ib is None else ib if ia is None else cv2.addWeighted(ia, 1 - w, ib, w, 0))
                out360, outf = outs
                last_key, last = key, (out360, outf)
            caption = pano_caption(panos.p[b if w >= 0.5 else a])
            cw, cr = 0.0, None
            if fr.phase == "dwell" and st is not None and st.i in cards:
                # Story-card dwell: cross into the card, Ken Burns through the dwell, cross back out (not
                # when the credits follow straight on and hold the card, see _end_card).
                cr = cards[st.i]
                held = end_card is not None and end_card["joined"] and st.i == end_card["stop"]
                left = math.inf if held else st.dwell_s - fr.dwell_t
                cw = float(_smooth(min(fr.dwell_t, left) / storycard.FADE_S))
                u = min(1.0, fr.dwell_t / max(st.dwell_s, 1e-6))
            elif fr.phase == "end" and end_card is not None:
                # The final stop's story card under the credits; its Ken Burns runs on and settles.
                cr = cards[end_card["stop"]]
                x = max(0.0, fr.t - end_card["c0"])
                cw = 1.0 if end_card["joined"] else float(_smooth(x / storycard.FADE_S))
                u = 1.0 + END_CARD_TAU_S / max(end_card["dwellS"], 1e-6) * (1.0 - math.exp(-x / END_CARD_TAU_S))
            if enc["360"]:
                img = out360.copy()
                if cw > 0:
                    _card_into_360(img, cr["360"].frame(u), cw)
                ov.draw360(img, fr, caption, cw)
                enc["360"].stdin.write(img.tobytes())
            if enc["flat"]:
                img = outf.copy()
                if cw > 0:
                    img = cv2.addWeighted(img, 1.0 - cw, cr["flat"].frame(u), cw, 0)
                if inl is not None:
                    inl.paint(img, k0 + c0 + n)
                ov.draw_flat(img, fr, caption, cw)
                enc["flat"].stdin.write(img.tobytes())
            if (c0 + n) % (fps * 10) == 0:
                log(f"{c0 + n}/{len(frames)} frames, t={fr.t:.1f}s s={fr.s:.0f}m {fr.phase}, chunk {ci}")
        for k, e in enc.items():
            if e:
                e.stdin.close()
                if e.wait() != 0:
                    raise SystemExit(f"encoder for {k} failed on chunk {ci}")
                tmp[k].replace(seg_dir / f"{ci:04d}-{k}.mp4")  # atomic: a killed chunk is redone
        dt = time.time() - t_start
        render_s += dt
        done.write_text(json.dumps({"frames": len(chunk), "renderS": round(dt, 1)}), encoding="utf-8")
        log(f"chunk {ci} done: {len(chunk)} frames in {dt:.0f}s ({len(chunk) / max(dt, 1e-6):.1f} fps)")
    result = {"package": name, "mode": "street", "transition": "connector" if connector else transition,
              "hyperlapse": hyperlapse, "connector": cn_info, "cruiseMps": None if connector else cruise,
              "dwellS": dwell, "fps": fps, "timelineS": round(tl.duration_s, 1), "segment": [k0 / fps, k1 / fps],
              "frames": len(frames), "renderS": round(render_s, 1), "stops": _stops_summary(tl), "events": tl.events,
              "endCard": tl.stops[end_card["stop"]].title if end_card else None, "inlay": inlay,
              "packageSha1": hashlib.sha1((pdir / "package.json").read_bytes()).hexdigest(),
              "encoder": "h264_nvenc" if nvenc_ok() else "libx264", "captionsWrapped": True, "outputs": {}}
    for row, st in zip(result["stops"], tl.stops):
        c = cards.get(st.i)
        row["dwellSource"] = "story-card" if c else "street-view"
        if c:
            row["card"] = {k: c["meta"].get(k) for k in ("kind", "credit", "sourceUrl", "imageUrl")}
    st_ev = [e for e in tl.events if e["type"] == "stop"]
    if len(st_ev) >= 2:
        result["moving"] = [round(st_ev[0]["t1"], 2), round(st_ev[1]["t0"], 2)]  # first stretch between two stops
    return _finish(result, out_dir, seg_dir, tag, kinds, len(frames), step, tl, narr, rail, audio, k0, k1, fps)


def _story_cards(name, pdir, rail, tl, w360, h360, text_right: int = 0) -> dict:
    """Card renderers for the unfilmed stops (fetched into the package once, engine/storycard.py)."""
    unfilmed = [st for st in tl.stops if st.unfilmed]
    if not unfilmed:
        return {}
    meta = storycard.ensure(name)
    src = sorted(rail.get("stops", []), key=lambda x: x["s"])
    out = {}
    for st in unfilmed:
        stop = src[st.i]
        c = meta.get(str(stop.get("id") or st.i))
        if not c:
            continue
        out[st.i] = {"meta": c, "flat": storycard.CardRenderer(pdir, c, stop, FLAT_W, FLAT_H, text_right=text_right),
                     "360": storycard.CardRenderer(pdir, c, stop, w360 // 3, w360 // 3 * 9 // 16)}
    return out


def _end_card(tl, cards, fps) -> dict | None:
    """The credits hold the final stop's story card when that stop has no Street View sight of its subject
    (unfilmed: its dwell pano has no line of sight, or no pano is within reach, so its dwell already shows
    the card), instead of the last pano (Penn Station to Fort McHenry ended on a parking lot 330 m short of
    the fort). joined: the credits start as that dwell ends, so the card stays up with no cross out and in;
    otherwise the route runs on past the stop and the card crosses back in as the credits start."""
    st_ev = [e for e in tl.events if e["type"] == "stop"]
    cred = next((e for e in tl.events if e["type"] == "credits"), None)
    if not st_ev or cred is None or st_ev[-1]["stop"] not in cards:
        return None
    st = tl.stops[st_ev[-1]["stop"]]
    return {"stop": st.i, "dwellS": st.dwell_s, "c0": cred["t0"],
            "joined": abs(cred["t0"] - st_ev[-1]["t1"]) < 1.5 / fps}


def _card_into_360(img, card, a):
    """A story card as a screen straight ahead in the 360 frame (the gaze is the centre column)."""
    H, W = img.shape[:2]
    h, w = card.shape[:2]
    x0, y0 = (W - w) // 2, (H - h) // 2
    region = img[y0:y0 + h, x0:x0 + w]
    img[y0:y0 + h, x0:x0 + w] = cv2.addWeighted(region, 1.0 - a, card, a, 0)
    if a > 0.5:  # dim the surroundings so the card reads as the subject
        k = 1.0 - 0.5 * (a - 0.5) * 2
        mask = np.ones(img.shape[:2], bool)
        mask[y0:y0 + h, x0:x0 + w] = False
        img[mask] = (img[mask] * k).astype(np.uint8)


def _stops_summary(tl) -> list[dict]:
    return [{"title": s.title, "s": s.s, "dwellS": round(s.dwell_s, 1), "narrationS": round(s.narration_s, 1),
             "dwellPano": s.dwell_pano_id, "dwellHeading": s.dwell_heading, "dwellPitch": s.dwell_pitch,
             "unfilmed": s.unfilmed} for s in tl.stops]


def _finish(result, out_dir, seg_dir, tag, kinds, n_frames, step, tl, narr, rail, audio, k0, k1, fps):
    """Join the chunks, mix and mux the audio, tag the 360 file as spherical, and write the summary."""
    from . import audio as AU
    for k in kinds:
        n_chunks = (n_frames + step - 1) // step
        lst = seg_dir / f"{k}.txt"
        names = [(seg_dir / f"{i:04d}-{k}.mp4").as_posix() for i in range(n_chunks)]
        lst.write_text("".join(f"file '{x}'\n" for x in names), encoding="utf-8")
        subprocess.run([ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
                        "-c", "copy", str(out_dir / f"{tag}-{k}.video.mp4")], check=True)
    wav = None
    if audio:
        wav = out_dir / f"{tag}.wav"
        AU.mix(tl, narr, wav, t0=k0 / fps, t1=k1 / fps)
    for kind in kinds:
        video = out_dir / f"{tag}-{kind}.video.mp4"
        final = out_dir / f"{tag}-{kind}.mp4"
        muxed = out_dir / f"{tag}-{kind}.muxed.mp4" if kind == "360" else final
        if wav:
            subprocess.run([ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(video), "-i", str(wav),
                            "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-shortest",
                            "-metadata", f"title={rail['title']}", "-metadata", "comment=" + "; ".join(result.get("credits", CREDITS)), str(muxed)], check=True)
            video.unlink()
        else:
            video.replace(muxed)
        if kind == "360":
            subprocess.run([sys.executable, "-m", "spatialmedia", "-i", str(muxed), str(final)], check=True,
                           stdout=subprocess.DEVNULL)
            muxed.unlink()
        result["outputs"][kind] = {"file": final.as_posix(), "bytes": final.stat().st_size}
    shutil.rmtree(seg_dir, ignore_errors=True)
    (out_dir / f"{tag}.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    log(json.dumps(result["outputs"]))
    return result


def render_mesh(name: str, *, mode: str = "street-follow", cruise: float = TL.CRUISE_MPS, dwell: float = TL.DWELL_S, fps: int = 30,
                t0: float | None = None, t1: float | None = None, do_360: bool = True, do_flat: bool = True,
                out_name: str | None = None, size360: int = 4096, audio: bool = True, voice: str | None = None,
                height: float = 10.0, pitch: float | None = None, clear: bool = True) -> dict:
    """Street-follow (formerly hybrid) and air bakes (engine/hybrid.py): mesh frames between stops, the stop's
    panorama through each dwell."""
    mode = MODE_ALIASES.get(mode, mode)
    import shutil
    from . import audio as AU
    from . import hybrid as HY
    pdir = PACKAGES / name
    pkg = json.loads((pdir / "package.json").read_text(encoding="utf-8"))
    rail = pkg["rail"]
    panos = Panos(pkg, pdir, None)
    narr = AU.narrate_stops(rail, voice=voice) if audio else {}
    length = rail["samples"][-1]["s"]
    # No pano gaps on the mesh: the whole Rail is continuous, so the timeline never rushes a stretch. The
    # package's panoramas are in the list too, so a stop's dwellPano pick places it (engine/timeline.py).
    # A stop no Street View sees stays at its own s and is filmed from the mesh (street mode moves it to the
    # Rail's last pano instead), so its dwellPano is dropped for the timeline.
    grid = list(np.arange(0.0, length + 10.0, 10.0))
    import copy
    rail_tl = copy.deepcopy(rail)
    mesh_stops = set()
    for i, st in enumerate(sorted(rail_tl.get("stops", []), key=lambda x: x["s"])):
        if (st.get("dwellPano") or {}).get("lineOfSight") is False:
            st.pop("dwellPano")
            mesh_stops.add(i)
    # The gaze aims at the Rail HY.LOOKAHEAD_M ahead (a drone turns into a corner before it reaches it, instead of
    # staring at the facade across a T-junction); stops still pull it round over the last seconds of the approach.
    tl = TL.build(rail_tl, grid + panos.s, fps=fps, cruise=cruise, dwell=dwell, gaze="lookat", lookahead=HY.LOOKAHEAD_M,
                  look_stop=0.0, gaze_tau=1.0,
                  narration_s={i: n["seconds"] for i, n in narr.items()},
                  pano_ids=[None] * len(grid) + [x["id"] for x in panos.p])
    path = HY.RailPath(rail, HY.ground_profile(rail), HY.top_profile(rail) if clear else None)
    if clear:
        path.sides = HY.side_profile(rail, path)
        path.snap_roads(HY.roads(rail))
    shots = HY.plan_shots(tl, path, panos, height=height, pitch=HY.CRUISE_PITCH if pitch is None else pitch,
                          stops=mode == "street-follow", mesh_stops=frozenset(mesh_stops))
    k0 = int((t0 or 0) * fps)
    k1 = int(t1 * fps) if t1 is not None else len(tl.frames)
    frames = list(range(k0, min(k1, len(tl.frames))))
    out_dir = RENDERS / name
    out_dir.mkdir(parents=True, exist_ok=True)
    tag = out_name or f"{mode}-h{height:g}-c{cruise:g}"
    W360, H360 = size360, size360 // 2
    warper = Warper(panos, "fade")
    ov = Overlay(tl, rail, CREDITS_MESH)
    seg_dir = out_dir / f"{tag}.chunks"
    # Chunks only resume against the same package, settings and camera code (as the street path does).
    import hashlib
    stamp = hashlib.sha1((pdir / "package.json").read_bytes() + Path(HY.__file__).read_bytes() + json.dumps(
        [mode, cruise, dwell, fps, t0, t1, do_360, do_flat, size360, height, pitch, clear]).encode()).hexdigest()
    if seg_dir.exists() and (seg_dir / "stamp").exists() and (seg_dir / "stamp").read_text() != stamp:
        log("package, settings or camera code changed since the last attempt; starting this render over")
        shutil.rmtree(seg_dir)
    seg_dir.mkdir(exist_ok=True)
    (seg_dir / "stamp").write_text(stamp)
    kinds = [k for k, on in (("360", do_360), ("flat", do_flat)) if on]
    step = CHUNK_S * fps
    render_s, capture_s = 0.0, 0.0
    credit = "© Google · 3D Tiles"
    for c0 in range(0, len(frames), step):
        ci = c0 // step
        done = seg_dir / f"{ci:04d}.json"
        if done.exists():
            d = json.loads(done.read_text(encoding="utf-8"))
            render_s += d["renderS"]
            capture_s += d.get("captureS", 0.0)
            credit = d.get("credit", credit)
            continue
        t_start = time.time()
        chunk = frames[c0:c0 + step]
        mesh_dirs, names = {}, {}
        for kind in kinds:
            mesh_dirs[kind] = seg_dir / f"{ci:04d}-mesh-{kind}"
            names[kind] = HY.capture(shots, chunk, kind, mesh_dirs[kind], seg_dir / "capture.log")
        if any(names.values()):
            credit = HY.mesh_credit(next(mesh_dirs[k] for k in kinds if names[k]))
        cap_dt = time.time() - t_start
        tmp = {k: seg_dir / f"{ci:04d}-{k}.tmp.mp4" for k in kinds}
        enc = {k: _encoder(tmp[k], *((W360, H360) if k == "360" else (FLAT_W, FLAT_H)), fps, k) for k in kinds}
        cache = {k: (None, None) for k in kinds}
        for n, k in enumerate(chunk):
            sh, fr = shots[k], tl.frames[k]
            for kind in kinds:
                ow, oh = (W360, H360) if kind == "360" else (FLAT_W, FLAT_H)
                key = (names[kind].get(k), sh.pano, round(sh.w_pano, 3), round(sh.heading, 2), round(sh.pitch, 2))
                if cache[kind][0] == key:
                    img = cache[kind][1]
                else:
                    mesh = HY.load_mesh(mesh_dirs[kind], names[kind][k], kind, ow) if sh.w_pano < 0.999 else None
                    pano = None
                    if sh.pano is not None and sh.w_pano > 0.001:
                        pano = warper.maps(kind, sh.pano, panos.pos[sh.pano], sh.heading, sh.pitch if kind == "flat" else 0.0, ow, oh)
                    if mesh is not None and mesh.shape[:2] != (oh, ow):
                        mesh = cv2.resize(mesh, (ow, oh), interpolation=cv2.INTER_AREA)
                    img = mesh if pano is None else pano if mesh is None else cv2.addWeighted(mesh, 1 - sh.w_pano, pano, sh.w_pano, 0)
                    cache[kind] = (key, img)
                caption = pano_caption(panos.p[sh.pano]) if sh.pano is not None and sh.w_pano >= 0.5 else credit
                out = img.copy()
                (ov.draw360 if kind == "360" else ov.draw_flat)(out, fr, caption)
                enc[kind].stdin.write(out.tobytes())
            if (c0 + n) % (fps * 10) == 0:
                log(f"{c0 + n}/{len(frames)} frames, t={fr.t:.1f}s s={fr.s:.0f}m {fr.phase} w_pano={sh.w_pano:.2f}, chunk {ci}")
        for k, e in enc.items():
            e.stdin.close()
            if e.wait() != 0:
                raise SystemExit(f"encoder for {k} failed on chunk {ci}")
            tmp[k].replace(seg_dir / f"{ci:04d}-{k}.mp4")
        for d in mesh_dirs.values():
            shutil.rmtree(d, ignore_errors=True)  # the mesh frames are intermediate: never kept
        dt = time.time() - t_start
        render_s += dt
        capture_s += cap_dt
        done.write_text(json.dumps({"frames": len(chunk), "renderS": round(dt, 1), "captureS": round(cap_dt, 1), "credit": credit}),
                        encoding="utf-8")
        log(f"chunk {ci} done: {len(chunk)} frames in {dt:.0f}s (capture {cap_dt:.0f}s)")
    # What the camera does, so a journey folder can tell renders made with different rules apart.
    camera = {"rules": HY.CAMERA_RULES if clear else ["mesh ground only"], "cornerLift": clear and HY.CORNER_TURN_DEG is not None}
    result = {"package": name, "mode": mode, "heightM": height, "canopyClearance": clear, "camera": camera, "cruiseMps": cruise, "dwellS": dwell, "fps": fps,
              "timelineS": round(tl.duration_s, 1), "segment": [k0 / fps, k1 / fps], "frames": len(frames),
              "renderS": round(render_s, 1), "captureS": round(capture_s, 1), "meshCredit": credit, "credits": CREDITS_MESH,
              "stops": _stops_summary(tl), "events": tl.events,
              "packageSha1": hashlib.sha1((pdir / "package.json").read_bytes()).hexdigest(),
              "encoder": "h264_nvenc" if nvenc_ok() else "libx264", "captionsWrapped": True, "outputs": {}}
    return _finish(result, out_dir, seg_dir, tag, kinds, len(frames), step, tl, narr, rail, audio, k0, k1, fps)
