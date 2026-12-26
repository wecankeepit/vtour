"""Per-panorama depth for the depth-warped transitions (phase 8 evaluation).

Depth Anything V2 Small (Apache-2.0, ONNX from onnx-community, in
data/models/depth-anything-v2-small/) runs on CPU with two threads on the
captured 90° views of a Street View pano (the four horizon views, the four
pitched down 45° and the nadir). The model gives affine-invariant inverse depth
per view, so each view is put in metres by fitting 1/z = a*D + b on its ground
pixels, whose true distance follows from the camera height (Street View car
camera about CAM_H_M above the road). The views are then stitched to a small
equirectangular range map (metres from the pano centre); directions above
FAR_ELEV_DEG, which no fitted view covers, are set to FAR_M.

    .venv\\Scripts\\python -m engine.depth <capture-dir> <pano-id> [...]
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
MODEL = ROOT / "data" / "models" / "depth-anything-v2-small" / "model.onnx"
if not MODEL.exists():  # a git worktree uses the main checkout's model (JE_SHARED_ROOT)
    import os
    MODEL = Path(os.environ.get("JE_SHARED_ROOT") or ROOT) / "data" / "models" / "depth-anything-v2-small" / "model.onnx"
CAM_H_M = 2.5
FAR_M = 60.0
NEAR_M = 0.8
FAR_ELEV_DEG = 40.0
DEPTH_W = 1024
INPUT = 518
VIEWS = [(0, 0), (90, 0), (180, 0), (270, 0), (45, -45), (135, -45), (225, -45), (315, -45), (0, -90)]
_session = None


def _sess():
    global _session
    if _session is None:
        import onnxruntime as ort
        so = ort.SessionOptions()
        so.intra_op_num_threads = int(os.environ.get("JE_DEPTH_THREADS", "2"))
        so.inter_op_num_threads = 1
        _session = ort.InferenceSession(str(MODEL), so, providers=["CPUExecutionProvider"])
    return _session


def _infer(img: Image.Image) -> np.ndarray:
    x = np.asarray(img.convert("RGB").resize((INPUT, INPUT), Image.BICUBIC), np.float32) / 255.0
    x = ((x - [0.485, 0.456, 0.406]) / [0.229, 0.224, 0.225]).transpose(2, 0, 1)[None].astype(np.float32)
    s = _sess()
    return s.run(None, {s.get_inputs()[0].name: x})[0][0]


def _rays(n: int, hdg: float, pitch: float):
    """Camera rays for an n x n 90° view: (cam x right, y up, z fwd), and world E, N, U unit vectors."""
    f = n / 2.0
    u, v = np.meshgrid(np.arange(n) + 0.5 - n / 2.0, n / 2.0 - (np.arange(n) + 0.5))
    x, y, z = u, v, np.full_like(u, f)
    norm = np.sqrt(x * x + y * y + z * z)
    th, tp = np.radians(hdg), np.radians(pitch)
    y2 = y * np.cos(tp) + z * np.sin(tp)
    z2 = -y * np.sin(tp) + z * np.cos(tp)
    e = x * np.cos(th) + z2 * np.sin(th)
    nn = -x * np.sin(th) + z2 * np.cos(th)
    return f / norm, np.stack([e, nn, y2], -1) / norm[..., None]


def _fit_metric(disp: np.ndarray, hdg: float, pitch: float) -> tuple[np.ndarray, dict]:
    """Range in metres for one view from the model's relative inverse depth."""
    n = disp.shape[0]
    cos_off, d = _rays(n, hdg, pitch)
    elev = np.degrees(np.arcsin(np.clip(d[..., 2], -1, 1)))
    g = (elev < -15) & (elev > -70)
    info = {"view": f"h{hdg}p{pitch}", "groundPx": int(g.sum())}
    if g.sum() < 500:
        return None, info
    r_true = CAM_H_M / np.sin(np.radians(-elev[g]))
    inv_z = 1.0 / (r_true * cos_off[g])
    D = disp[g]
    w = np.ones_like(D)
    for _ in range(6):  # robust line fit: cars, kerbs and walls are not road
        A = np.stack([D * w, w], 1)
        a, b = np.linalg.lstsq(A, inv_z * w, rcond=None)[0]
        res = np.abs(a * D + b - inv_z)
        mad = np.median(res) + 1e-6
        w = (res < 2.5 * mad).astype(np.float32)
    info |= {"a": float(a), "b": float(b), "inliers": float(w.mean())}
    inv = np.clip(a * disp + b, 1.0 / (FAR_M * 2), 1.0 / NEAR_M)
    return np.clip((1.0 / inv) / cos_off, NEAR_M, FAR_M), info


def pano_depth(pdir: Path) -> tuple[np.ndarray, list]:
    """Equirectangular range map (DEPTH_W x DEPTH_W/2, float32 metres), north at the centre."""
    from .stitch import MASK_PX
    infos, views = [], []
    for hdg, pitch in VIEWS:
        f = pdir / f"h{hdg}p{pitch}.png"
        if not f.exists():
            continue
        r, info = _fit_metric(_infer(Image.open(f)), hdg, pitch)
        infos.append(info)
        if r is not None:
            # Drop the masked overlay strip, as the colour stitch does.
            cut = int(round(MASK_PX * r.shape[0] / 1024))
            views.append((hdg, pitch, r, cut))
    return _stitch(views), infos


def _view(eq: np.ndarray, center_heading: float, n: int, hdg: float, pitch: float) -> Image.Image:
    """An n x n 90 deg perspective view (VIEWS convention) cut from an equirect whose centre column faces center_heading."""
    import cv2
    _, d = _rays(n, hdg, pitch)
    lon = np.arctan2(d[..., 0], d[..., 1]) - np.radians(center_heading)
    lat = np.arcsin(np.clip(d[..., 2], -1, 1))
    H, W = eq.shape[:2]
    mx = (((lon / (2 * np.pi) + 0.5) % 1.0) * W - 0.5).astype(np.float32)
    my = ((0.5 - lat / np.pi) * H - 0.5).astype(np.float32)
    out = cv2.remap(eq, mx, my, cv2.INTER_AREA if W > 4 * n else cv2.INTER_LINEAR, borderMode=cv2.BORDER_WRAP)
    return Image.fromarray(out[..., ::-1])


def equirect_depth(eq_bgr: np.ndarray, center_heading: float = 0.0, n: int = 768) -> tuple[np.ndarray, list]:
    """The range map from a stitched package equirect (BGR) instead of the raw capture views: the same
    nine 90 deg views are cut from it, run through the model, put in metres and stitched back."""
    infos, views = [], []
    for hdg, pitch in VIEWS:
        r, info = _fit_metric(_infer(_view(eq_bgr, center_heading, n, hdg, pitch)), hdg, pitch)
        infos.append(info)
        if r is not None:
            views.append((hdg, pitch, r, 0))
    return _stitch(views), infos


def _stitch(views) -> np.ndarray:
    from .stitch import FOV_DEG
    W, H = DEPTH_W, DEPTH_W // 2
    lon = (np.arange(W) + 0.5) / W * 2 * np.pi - np.pi
    lat = np.pi / 2 - (np.arange(H) + 0.5) / H * np.pi
    lon, lat = np.meshgrid(lon, lat)
    e, n, up = np.cos(lat) * np.sin(lon), np.cos(lat) * np.cos(lon), np.sin(lat)
    out = np.full((H, W), FAR_M, np.float32)
    best = np.full((H, W), -2.0)
    for hdg, pitch, r, cut in views:
        m = r.shape[0]
        f = (m / 2) / np.tan(np.radians(FOV_DEG / 2))
        th, tp = np.radians(hdg), np.radians(pitch)
        x = e * np.cos(th) - n * np.sin(th)
        z1 = e * np.sin(th) + n * np.cos(th)
        y = up * np.cos(tp) - z1 * np.sin(tp)
        z = up * np.sin(tp) + z1 * np.cos(tp)
        with np.errstate(divide="ignore", invalid="ignore"):
            u = m / 2 + f * x / z - 0.5
            v = m / 2 - f * y / z - 0.5
        ok = (z > 1e-6) & (u >= 0) & (u <= m - 1) & (v >= 0) & (v <= m - 1 - cut) & (z > best)
        best[ok] = z[ok]
        out[ok] = r[np.round(v[ok]).astype(int), np.round(u[ok]).astype(int)]
    out[np.degrees(lat) > FAR_ELEV_DEG] = FAR_M
    return out


def ensure_package(pdir: Path, pano: dict) -> np.ndarray:
    """Cached range map for one package pano from its stitched equirect (data/depth/<package>/<id>.npy)."""
    import cv2
    f = ROOT / "data" / "depth" / pdir.name / f"{pano['id']}.npy"
    if f.exists():
        return np.load(f)
    d, _ = equirect_depth(cv2.imread(str(pdir / pano["file"]), cv2.IMREAD_COLOR), float(pano.get("centerHeading") or 0.0))
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp.npy")
    np.save(tmp, d.astype(np.float16))
    tmp.replace(f)
    return d


def ensure(capture_dir: Path, pano_id: str) -> np.ndarray:
    """Cached range map for one pano (capture_dir/<id>/depth.npy)."""
    from .capdir import capture_dir as cdir
    f = cdir(capture_dir, pano_id) / "depth.npy"
    if f.exists():
        return np.load(f)
    d, _ = pano_depth(cdir(capture_dir, pano_id))
    np.save(f, d.astype(np.float16))
    return d


def _one(job):
    pdir, pano = job
    ensure_package(Path(pdir), pano)
    return pano["id"]


def warm_packages(names: list[str], jobs: int = 4) -> dict:
    """Fill data/depth/<package>/ for every pano of these packages, `jobs` processes at a time
    (two ONNX threads each)."""
    import json
    from concurrent.futures import ProcessPoolExecutor
    todo = []
    for name in names:
        pdir = ROOT / "data" / "packages" / name
        for pano in json.loads((pdir / "package.json").read_text(encoding="utf-8"))["panos"]:
            if not (ROOT / "data" / "depth" / name / f"{pano['id']}.npy").exists():
                todo.append((str(pdir), pano))
    done = 0
    with ProcessPoolExecutor(max_workers=jobs) as ex:
        for _ in ex.map(_one, todo):
            done += 1
            if done % 10 == 0 or done == len(todo):
                print(f"depth {done}/{len(todo)}", flush=True)
    return {"computed": done}


if __name__ == "__main__":
    if sys.argv[1] == "--packages":
        # .venv\\Scripts\\python -m engine.depth --packages <name> [<name> ...] [--jobs 4]
        args = sys.argv[2:]
        jobs = 4
        if "--jobs" in args:
            k = args.index("--jobs")
            jobs = int(args[k + 1])
            args = args[:k] + args[k + 2:]
        print(warm_packages(args, jobs))
        sys.exit(0)
    cap = Path(sys.argv[1])
    for pid in sys.argv[2:]:
        from .capdir import capture_dir
        d, infos = pano_depth(capture_dir(cap, pid))
        np.save(capture_dir(cap, pid) / "depth.npy", d.astype(np.float16))
        v = np.clip(np.log(d / NEAR_M) / np.log(FAR_M / NEAR_M), 0, 1)
        Image.fromarray((255 * (1 - v)).astype(np.uint8)).save(capture_dir(cap, pid) / "depth-preview.png")
        print(pid, [(i["view"], round(i.get("inliers", 0), 2)) for i in infos])
