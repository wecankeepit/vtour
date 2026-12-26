r"""Gate 18a runner: Wan 2.1 VACE 14B on Replicate (prunaai/vace-14b, H100), one prediction per variant.

Inputs come from qa/gate18a_build.py: data/splat/mv-1100-1200-gs/gate18a/variants/<V>/{src_video.mp4,
src_mask.mp4, ref_*.png, request.json}. Output: variants/<V>/out.mp4 and its frames out/NNN.png, the prediction
record runs/<V>.json and a spend ledger runs/ledger.json (H100 seconds from Replicate's metrics x the rate).

    .venv\Scripts\python -m engine.vace_replicate dry-run [A B C D]   validates every input, prints the planned
                                                                      requests and the cost; no network, no token use
    .venv\Scripts\python -m engine.vace_replicate run B               uploads, creates the prediction, polls,
                                                                      downloads, splits; resumes a pending one
    .venv\Scripts\python -m engine.vace_replicate cancel B
    .venv\Scripts\python -m engine.vace_replicate ledger
    ... --root data/splat/mv-1100-1200-gs/gate18b/s1159.8-1169.7 run A --budget 8   (gate 18b: one step folder)

The token is REPLICATE_API_TOKEN from the environment or journey-engine/.env (gitignored); it is never printed.
`run` refuses to start when the ledger's spend plus the run's estimate would pass the budget (--budget, $5).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import numpy as np

from .bake360 import ffmpeg_exe

ROOT = Path(__file__).resolve().parents[1]
SHARED = Path(os.environ.get("JE_SHARED_ROOT", Path(__file__).resolve().parents[1]))
G18 = ROOT / "data" / "splat" / "mv-1100-1200-gs" / "gate18a"
RUNS = G18 / "runs"
LEDGER = G18 / "runs" / "ledger.json"  # one ledger for all of gate 18 (18b's step folders run with --root)
MODEL = "prunaai/vace-14b"
H100_PER_S = 0.001525  # Replicate's H100 price, $/s (billed on predict time)
# Replicate's model page: "approximately $0.66 per run", "typically complete within 8 minutes" (defaults; the
# page does not say at which size or frame count). Taken as an 81-frame 832*480 run at the model's default steps.
EST_480_S = 481.0  # measured: gate 18a variant A, 81 frames 832*480, defaults: 480.7 s ($0.73); the page's $0.66 is 433 s
# 1280*720 is 75,600 tokens against 32,760 (2.31x): linear parts 2.31x, attention 5.3x; half and half -> 3.8x.
SCALE_720 = 3.8
REF_SCALE = 1.12  # each reference image adds one latent frame to the 21 (2 refs: 23/21 tokens, a bit more attention)
SIZES = {"832*480": (832, 480), "1280*720": (1280, 720)}
VACE_FPS = 16


def log(m):
    print(f"[vace] {m}", flush=True)


def token():
    t = os.environ.get("REPLICATE_API_TOKEN")
    if t:
        return t
    env = SHARED / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            k, _, v = line.partition("=")
            if k.strip() == "REPLICATE_API_TOKEN" and v.strip():
                return v.strip().strip('"').strip("'")
    return None


def estimate(req) -> dict:
    s = EST_480_S * (SCALE_720 if req["input"]["size"] == "1280*720" else 1.0)
    if req["files"]["src_ref_images"]:
        s *= REF_SCALE
    steps = req["input"].get("sample_steps")
    if steps:  # the default is not published; 50 is Wan's own default
        s *= steps / 50
    return {"h100S": round(s), "usd": round(s * H100_PER_S, 2)}


# --- validation ----------------------------------------------------------------------------------------------

def probe(mp4: Path, w: int, h: int):
    """Decode every frame (ffmpeg -> raw rgb24) and read the container's fps from ffmpeg's stream line."""
    r = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", str(mp4), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                       capture_output=True)
    info = r.stderr.decode(errors="replace")
    m = re.search(r"Video: .*?, (\d+)x(\d+).*?, ([\d.]+) fps", info)
    if r.returncode or not m:
        raise SystemExit(f"cannot decode {mp4}: {info[-400:]}")
    vw, vh, fps = int(m.group(1)), int(m.group(2)), float(m.group(3))
    frames = np.frombuffer(r.stdout, np.uint8)
    n = frames.size // (vw * vh * 3)
    return frames.reshape(n, vh, vw, 3), (vw, vh, fps)


def vace_frame_ids(n: int, fps: float, w: int, h: int):
    """Which source frames VACE reads, in order: Wan 2.1 VaceVideoProcessor._get_frameid_bbox_adjust_last
    (WanVace builds it with keep_last=True, downsample (4,16,16), seq_len 32760 at 832*480 or 75600 at 1280*720),
    with decord's frame timestamps taken as [k/fps, (k+1)/fps]. The span is the whole clip (target_duration =
    the last frame's mid time), so fps does not change the choice; the frame count and the token budget do."""
    seq_len = 75600 if w * h == 1280 * 720 else 32760
    ts = np.array([[k / fps, (k + 1) / fps] for k in range(n)], np.float32)
    duration = ts[-1].mean()
    area_z = min(seq_len, (w * h) / 256, (h // 16) * (w // 16))
    of = min((len(ts) - 1) // 4 + 1, int(seq_len / area_z))
    of = (of - 1) * 4 + 1
    t = np.linspace(0.0, duration, of)
    return np.argmax((t[:, None] >= ts[None, :, 0]) & (t[:, None] <= ts[None, :, 1]), axis=1).tolist()


def psnr(a, b):
    mse = float(np.mean((a.astype(np.float64) - b.astype(np.float64)) ** 2))
    return 10 * np.log10(255 ** 2 / max(mse, 1e-9))


def validate(v: str) -> dict:
    import cv2
    d = G18 / "variants" / v
    req = json.loads((d / "request.json").read_text(encoding="utf-8"))
    inp, ex = req["input"], req["expect"]
    problems = []
    if inp["size"] not in SIZES:
        problems.append(f"size {inp['size']} is neither 832*480 nor 1280*720 (VACE raises NotImplementedError)")
    w, h = SIZES.get(inp["size"], (ex["w"], ex["h"]))
    if (w, h) != (ex["w"], ex["h"]):
        problems.append("size string and frames disagree")
    if w % 16 or h % 16:
        problems.append(f"{w}x{h} not divisible by 16")
    n = inp["frame_num"]
    if (n - 1) % 4:
        problems.append(f"frame_num {n} is not 4n+1")
    vid, (vw, vh, vfps) = probe(d / req["files"]["src_video"], w, h)
    msk, (mw, mh, mfps) = probe(d / req["files"]["src_mask"], w, h)
    for name, arr, (aw, ah, afps) in (("src_video", vid, (vw, vh, vfps)), ("src_mask", msk, (mw, mh, mfps))):
        if len(arr) != n:
            problems.append(f"{name}: {len(arr)} frames, frame_num {n}")
        if (aw, ah) != (w, h):
            problems.append(f"{name}: {aw}x{ah}, size {w}x{h}")
        if abs(afps - VACE_FPS) > 1e-3:
            problems.append(f"{name}: {afps} fps, not 16 (VACE's sample_fps; the frame choice ignores it, the wrapper may not)")
    ids = vace_frame_ids(len(vid), vfps, w, h)
    if ids != list(range(n)):
        problems.append(f"VACE would read source frames {ids[:5]}..{ids[-5:]} ({len(ids)}), not 0..{n - 1}")
    mm = msk[..., 0].reshape(len(msk), -1).mean(1)
    keep = [k for k in range(len(mm)) if mm[k] < 8]
    gen = [k for k in range(len(mm)) if mm[k] > 247]
    if keep != ex["maskKeep"] or len(gen) != n - len(ex["maskKeep"]):
        problems.append(f"mask: keep frames {keep}, generate {len(gen)}; expected keep {ex['maskKeep']}")
    mask_bin = float(np.mean((msk[..., 0] > 8) & (msk[..., 0] < 247)))
    if mask_bin > 1e-4:
        problems.append(f"mask: {mask_bin:.2%} of pixels between 8 and 247 (VACE binarises at 0.5; edges blur)")
    real = G18 / "real" / ("720" if w == 1280 else "480")
    ends = {}
    for e, k in (("A", 0), ("B", n - 1)):
        ref = cv2.cvtColor(cv2.imread(str(real / f"{e}.png")), cv2.COLOR_BGR2RGB)
        ends[e] = round(psnr(vid[k], ref), 1)
        if ends[e] < 38:
            problems.append(f"src_video frame {k} is not the real view {e} ({ends[e]} dB)")
    mid = vid[1:-1].reshape(n - 2, -1)
    kind = req["what"]
    refs = []
    for r in req["files"]["src_ref_images"]:
        im = cv2.imread(str(d / r))
        if im is None:
            problems.append(f"missing ref {r}")
            continue
        refs.append(f"{r} {im.shape[1]}x{im.shape[0]}")
        if im.shape[:2] != (h, w):
            problems.append(f"ref {r} {im.shape[1]}x{im.shape[0]} differs from the video (VACE letterboxes it on white)")
    res = {"variant": v, "what": kind, "planned": req["planned"], "frames": len(vid), "size": f"{vw}x{vh}", "fps": vfps,
           "maskFrames": len(msk), "maskKeep": keep, "endsPsnrDb": ends, "midMeanGrey": round(float(mid.mean()), 1),
           "midStd": round(float(mid.std()), 1), "refs": refs, "vaceFrameIds": "0..80 in order" if ids == list(range(n)) else ids,
           "estimate": estimate(req), "problems": problems,
           "request": {"model": MODEL, "input": {**inp, "src_video": str(d / req["files"]["src_video"]),
                                                 "src_mask": str(d / req["files"]["src_mask"]),
                                                 "src_ref_images": [str(d / r) for r in req["files"]["src_ref_images"]]}}}
    return res


def ledger():
    f = LEDGER
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {"runs": [], "usd": 0.0}


def dry_run(vs, budget):
    out, total = [], 0.0
    for v in vs:
        r = validate(v)
        out.append(r)
        total += r["estimate"]["usd"]
    led = ledger()
    tok = token()
    print(json.dumps({"variants": out}, indent=1, ensure_ascii=False))
    print(json.dumps({"estimateUsd": round(total, 2), "spentUsd": led["usd"], "budgetUsd": budget,
                      "token": "present" if tok else "MISSING (REPLICATE_API_TOKEN not in the environment or .env)",
                      "problems": sum(len(r["problems"]) for r in out)}, indent=1))
    return all(not r["problems"] for r in out)


# --- run -----------------------------------------------------------------------------------------------------

def client():
    tok = token()
    if not tok:
        raise SystemExit("REPLICATE_API_TOKEN missing (environment or journey-engine/.env)")
    import replicate
    return replicate.Client(api_token=tok)


def record(v, pred, extra=None):
    RUNS.mkdir(parents=True, exist_ok=True)
    f = RUNS / f"{v}.json"
    rec = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    rec.update({"id": pred.id, "status": pred.status, "version": getattr(pred, "version", None),
                "metrics": getattr(pred, "metrics", None), "error": getattr(pred, "error", None),
                "output": pred.output if isinstance(pred.output, (str, list, type(None))) else str(pred.output)})
    rec.update(extra or {})
    f.write_text(json.dumps(rec, indent=1, default=str), encoding="utf-8")
    return rec


def run(v, budget, poll_s=15, timeout_s=3600):
    r = validate(v)
    if r["problems"]:
        raise SystemExit(f"{v}: inputs fail validation: {r['problems']}")
    c = client()
    rf = RUNS / f"{v}.json"
    rec = json.loads(rf.read_text(encoding="utf-8")) if rf.exists() else {}
    if rec.get("id") and rec.get("status") in ("starting", "processing"):
        log(f"{v}: resuming prediction {rec['id']}")
        pred = c.predictions.get(rec["id"])
    elif rec.get("status") == "succeeded":
        log(f"{v}: already succeeded ({rec['id']}); fetching its output")
        pred = c.predictions.get(rec["id"])
    else:
        led = ledger()
        est = r["estimate"]["usd"]
        if led["usd"] + est > budget:
            raise SystemExit(f"{v}: spent ${led['usd']:.2f} + estimate ${est:.2f} passes the ${budget:.2f} budget")
        d = G18 / "variants" / v
        req = json.loads((d / "request.json").read_text(encoding="utf-8"))
        files = [c.files.create(d / req["files"][k]) for k in ("src_video", "src_mask")]
        files += [c.files.create(d / x) for x in req["files"]["src_ref_images"]]
        inp = {**req["input"], "src_video": files[0].urls["get"], "src_mask": files[1].urls["get"]}
        if len(files) > 2:
            inp["src_ref_images"] = [f.urls["get"] for f in files[2:]]
        try:
            version = c.models.get(MODEL).latest_version.id
            pred = c.predictions.create(version=version, input=inp)
        except Exception as e:
            # Refused (gate 18a's first try: 402 Insufficient credit): take the uploads (Street View cuts) back down.
            for f in files:
                c.files.delete(f.id)
            RUNS.mkdir(parents=True, exist_ok=True)
            rf.write_text(json.dumps({"variant": v, "status": "refused", "error": str(e), "at": time.time(),
                                      "uploadsDeleted": [f.id for f in files]}, indent=1), encoding="utf-8")
            raise SystemExit(f"{v}: prediction refused, uploads deleted: {e}")
        record(v, pred, {"variant": v, "model": MODEL, "versionId": version, "created": time.time(),
                         "input": {**req["input"], "files": req["files"]}})
        log(f"{v}: prediction {pred.id} created (version {version[:12]})")
    t0 = time.time()
    while pred.status in ("starting", "processing"):
        if time.time() - t0 > timeout_s:
            record(v, pred)
            raise SystemExit(f"{v}: still {pred.status} after {timeout_s} s; rerun `run {v}` to resume, or `cancel {v}`")
        time.sleep(poll_s)
        try:
            pred.reload()
        except Exception as e:  # a dropped poll (gate 18a A: TLS handshake timeout) is not the prediction failing
            log(f"{v}: poll failed ({type(e).__name__}: {e}); still waiting")
            continue
        log(f"{v}: {pred.status} {time.time() - t0:.0f} s")
    rec = record(v, pred)
    pt = (pred.metrics or {}).get("predict_time")
    led = ledger()
    if pt and pred.id not in [x["id"] for x in led["runs"]]:
        led["runs"].append({"variant": v, "root": G18.name, "id": pred.id, "predictS": pt, "usd": round(pt * H100_PER_S, 3), "status": pred.status})
        led["usd"] = round(sum(x["usd"] for x in led["runs"]), 3)
        LEDGER.parent.mkdir(parents=True, exist_ok=True)
        LEDGER.write_text(json.dumps(led, indent=1), encoding="utf-8")
    if pred.status != "succeeded":
        raise SystemExit(f"{v}: {pred.status}: {pred.error}")
    out = pred.output[0] if isinstance(pred.output, list) else pred.output
    url = out if isinstance(out, str) else getattr(out, "url", str(out))
    d = G18 / "variants" / v
    with urllib.request.urlopen(url) as resp:
        (d / "out.mp4").write_bytes(resp.read())
    split(v)
    log(f"{v}: done, {pt} s predict time (${(pt or 0) * H100_PER_S:.2f}); spent ${led['usd']:.2f} in all")


def split(v):
    d = G18 / "variants" / v
    o = d / "out"
    o.mkdir(exist_ok=True)
    for f in o.glob("*.png"):
        f.unlink()
    r = subprocess.run([ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(d / "out.mp4"),
                        "-start_number", "0", str(o / "%03d.png")])
    if r.returncode:
        raise SystemExit(f"split failed on {d / 'out.mp4'}")
    log(f"{v}: {len(list(o.glob('*.png')))} frames -> {o}")


def cancel(v):
    rec = json.loads((RUNS / f"{v}.json").read_text(encoding="utf-8"))
    c = client()
    p = c.predictions.get(rec["id"])
    p.cancel()
    p.reload()
    record(v, p)
    log(f"{v}: {p.id} {p.status}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["dry-run", "run", "cancel", "ledger", "split"])
    ap.add_argument("variants", nargs="*")
    ap.add_argument("--budget", type=float, default=5.0)
    ap.add_argument("--root", default=None, help="a gate folder laid out like gate18a (variants/, real/); the ledger stays gate18a's")
    a = ap.parse_args()
    if a.root:
        global G18, RUNS
        G18 = Path(a.root).resolve()
        RUNS = G18 / "runs"
    vs = a.variants or ["A", "B", "C", "D"]
    if a.what == "dry-run":
        sys.exit(0 if dry_run(vs, a.budget) else 1)
    if a.what == "ledger":
        print(json.dumps(ledger(), indent=1))
        return
    for v in vs:
        {"run": lambda x: run(x, a.budget), "cancel": cancel, "split": split}[a.what](v)


if __name__ == "__main__":
    main()
