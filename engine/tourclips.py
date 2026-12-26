"""Generated in-betweens for any captured tour: gate 19's recipe (qa/gate19_build.py) without its Mount Vernon
specifics, for engine/tourgen.py's clips stage.

    <root>/steps.json                      {package, panos, steps: [{step, key, s, gapM, dates, maxTurnDeg, flags}]}
    <root>/steps/<key>/{A,B}.png           anchors: the Rail's forward heading at the pano's s, pitch 0, 80 deg, 832x480
    <root>/steps/<key>/request.json        the Wan 2.2 i2v fast input (first and last frame)
    <root>/steps/<key>/out/, out-matched/  the clip's 81 frames, raw and colour-matched (what engine/webexport.py reads)
    <root>/ledger.json                     spend (engine/wan_fast_replicate.py, its cap)

A step under SHORT_GAP metres gets no clip (gate 19 skipped those four); the player cross-fades it.
Spending happens only in run(), which tourgen calls only when the request's approvals cover the estimate.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

W, H, N, FPS, HFOV, SEED = 832, 480, 81, 16, 80.0, 18018
TURN_FLAG, LONG_GAP, SHORT_GAP = 20.0, 20.0, 2.5
PROMPT = ("A camera moves slowly forward along the middle of a street, looking straight ahead. "
          "Buildings on both sides, pavements, trees and parked cars. Daytime.")
INPUT = {"seed": SEED, "num_frames": N, "resolution": "480p", "frames_per_second": FPS, "go_fast": True,
         "sample_shift": 12, "interpolate_output": False}


def write_json(path: Path, obj) -> None:
    """Atomic (engine/wan_fast_replicate.py's write_json): the clip threads and tourgen read these."""
    from .wan_fast_replicate import write_json as atomic
    atomic(path, obj)


def clip_steps(pano_s: list[float]) -> list[int]:
    """Indexes i of the steps (pano i -> i+1, in route order) that get a generated clip."""
    s = sorted(pano_s)
    return [i for i in range(len(s) - 1) if s[i + 1] - s[i] >= SHORT_GAP]


def _wrap(d: float) -> float:
    return (d + 180.0) % 360.0 - 180.0


def pano_view(eq, center_heading: float, heading: float, hfov: float = HFOV, w: int = W, h: int = H):
    """A pinhole view of an equirectangular pano (qa/gate11_compare.py's, which gate 19's anchors used)."""
    import cv2
    import numpy as np
    f = (w / 2) / math.tan(math.radians(hfov / 2))
    u, v = np.meshgrid(np.arange(w) + 0.5 - w / 2, h / 2 - (np.arange(h) + 0.5))
    lon = np.arctan2(u, f) + math.radians(heading - center_heading)
    lat = np.arctan2(v, np.hypot(u, f))
    hh, ww = eq.shape[:2]
    mx = ((lon / (2 * np.pi) + 0.5) % 1.0) * ww - 0.5
    my = (0.5 - lat / np.pi) * hh - 0.5
    return cv2.remap(eq, mx.astype(np.float32), my.astype(np.float32), cv2.INTER_LINEAR, borderMode=cv2.BORDER_WRAP)


def build(pdir: Path, root: Path) -> dict:
    """Anchors and requests for every clip step of the package in pdir. Existing anchors are kept (resume)."""
    import cv2
    import numpy as np
    from . import timeline as TL
    pkg = json.loads((pdir / "package.json").read_text(encoding="utf-8"))
    panos = sorted(pkg["panos"], key=lambda p: p["s"])
    idx = TL._RailIndex(pkg["rail"]["samples"])
    heads = [float(idx.at(p["s"])["forward"]) for p in panos]
    adir = root / "anchors"
    adir.mkdir(parents=True, exist_ok=True)
    todo = set(clip_steps([p["s"] for p in panos]))
    steps = []
    for i in range(len(panos) - 1):
        a, b = panos[i], panos[i + 1]
        sA, sB = a["s"], b["s"]
        key = f"{i:03d}_{sA:.1f}-{sB:.1f}"
        hs = [float(idx.at(s)["forward"]) for s in np.linspace(sA, sB, max(2, int(math.ceil(sB - sA)) + 1))]
        turn = max(abs(_wrap(x - hs[0])) for x in hs)
        flags = []
        if turn >= TURN_FLAG:
            flags.append(f"turn {turn:.0f} deg")
        if a.get("capturedAt") != b.get("capturedAt"):
            flags.append(f"dates {a.get('capturedAt')} -> {b.get('capturedAt')}")
        if sB - sA > LONG_GAP:
            flags.append(f"long gap {sB - sA:.1f} m")
        if sB - sA < SHORT_GAP:
            flags.append(f"short gap {sB - sA:.1f} m")
        steps.append({"step": i, "key": key, "s": [sA, sB], "gapM": round(sB - sA, 2),
                      "dates": [a.get("capturedAt"), b.get("capturedAt")], "maxTurnDeg": round(turn, 1), "flags": flags})
        if i not in todo:
            continue
        d = root / "steps" / key
        d.mkdir(parents=True, exist_ok=True)
        for e, k in (("A", i), ("B", i + 1)):
            f = adir / f"{k:03d}.png"
            if not f.exists():
                eq = cv2.imread(str(pdir / panos[k]["file"]))
                cv2.imwrite(str(f), pano_view(eq, panos[k].get("centerHeading", 0.0), heads[k]))
            if not (d / f"{e}.png").exists():
                cv2.imwrite(str(d / f"{e}.png"), cv2.imread(str(f)))
        req = {"step": i, "key": key, "s": [sA, sB], "gapM": round(sB - sA, 2), "panos": [a["id"], b["id"]],
               "dates": [a.get("capturedAt"), b.get("capturedAt")], "headings": [round(heads[i], 2), round(heads[i + 1], 2)],
               "maxTurnDeg": round(turn, 1), "flags": flags, "input": {"prompt": PROMPT, **INPUT}}
        write_json(d / "request.json", req)
    doc = {"package": pdir.name, "panos": len(panos), "steps": steps, "prompt": PROMPT,
           "cameraModel": "Rail forward at the pano's s, pitch 0, 80 deg HFOV, 832x480"}
    write_json(root / "steps.json", doc)
    return doc


def keys(root: Path) -> list[str]:
    d = root / "steps"
    return sorted(p.name for p in d.iterdir() if (p / "request.json").exists()) if d.exists() else []


def matched(root: Path, key: str) -> bool:
    return (root / "steps" / key / "out-matched" / f"{N - 1:03d}.png").exists()


def run(root: Path, budget_usd: float, jobs: int = 4, cancelled=None) -> dict:
    """Spends: one Replicate prediction per clip step not yet done, under the ledger cap budget_usd."""
    from . import wan_fast_replicate as WF
    WF.configure(root)
    todo = [k for k in keys(root) if not WF.done(k)]
    if todo:
        WF.run(todo, budget_usd, jobs, cancelled)
    colour(root)
    led = WF.ledger()
    return {"clips": sum(1 for k in keys(root) if matched(root, k)), "of": len(keys(root)), "usd": led["usd"]}


def _fit(x, ref):
    import numpy as np
    return [tuple(float(t) for t in np.polyfit(x[..., c].ravel(), ref[..., c].ravel(), 1)) for c in range(3)]


def _apply(x, gains):
    import numpy as np
    y = np.empty_like(x)
    for c, (a, b) in enumerate(gains):
        y[..., c] = a * x[..., c] + b
    return np.clip(np.rint(y), 0, 255).astype(np.uint8)


def colour(root: Path) -> int:
    """Gate 18b's match: frame 0 fitted to anchor A, frame 80 to anchor B, frame k the linear blend of the fits."""
    import cv2
    import numpy as np
    n = 0
    for key in keys(root):
        d = root / "steps" / key
        src, dst = d / "out", d / "out-matched"
        if not (src / f"{N - 1:03d}.png").exists() or matched(root, key):
            continue
        dst.mkdir(exist_ok=True)
        A = cv2.imread(str(d / "A.png")).astype(np.float64)
        B = cv2.imread(str(d / "B.png")).astype(np.float64)
        f0 = _fit(cv2.imread(str(src / "000.png")).astype(np.float64), A)
        f1 = _fit(cv2.imread(str(src / f"{N - 1:03d}.png")).astype(np.float64), B)
        for k in range(N):
            t = k / (N - 1)
            g = [((1 - t) * a0 + t * a1, (1 - t) * b0 + t * b1) for (a0, b0), (a1, b1) in zip(f0, f1)]
            cv2.imwrite(str(dst / f"{k:03d}.png"), _apply(cv2.imread(str(src / f"{k:03d}.png")).astype(np.float64), g))
        n += 1
    return n
