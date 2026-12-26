r"""Gate 19 runner: Replicate's fast Wan 2.2 image-to-video with a first and a last frame
(wan-video/wan-2.2-i2v-fast), one prediction per pano step.

Inputs come from qa/gate19_build.py: data/gate19/steps/<key>/{A.png, B.png, request.json}. Output: out.mp4 and
its frames out/NNN.png, the prediction record run.json, and one spend ledger data/gate19/ledger.json.

Price: Replicate's model page, read 2026-11-06: 480p, base variant, "$0.05 per output video" ("or 20 videos
for $1"); 720p $0.11; the "interpolate" variant (interpolate_output) $0.065 / $0.145. We send 480p and leave
interpolate_output at its default (false), so each prediction is booked at $0.05. predict_time is recorded too.

    .venv\Scripts\python -m engine.wan_fast_replicate dry-run [keys]        validates inputs, prints the cost; no network
    .venv\Scripts\python -m engine.wan_fast_replicate run [keys] --budget 6 --jobs 4
                                                                            uploads, creates, polls, downloads, splits;
                                                                            resumes pending ones; skips finished ones
    .venv\Scripts\python -m engine.wan_fast_replicate ledger
    .venv\Scripts\python -m engine.wan_fast_replicate cancel <key>

No keys means every step folder. The token is REPLICATE_API_TOKEN from the environment or journey-engine/.env
(gitignored); it is never printed. A step starts only when the ledger's spend, plus the steps already in flight,
plus this one stays within the budget. A refusal (402, billing, quota) deletes that step's uploads, stops every
further start and is not retried. The uploads (Street View crops) are deleted once a prediction ends.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2

from .bake360 import ffmpeg_exe
from .vace_replicate import token

ROOT = Path(__file__).resolve().parents[1]
G19 = ROOT / "data" / "gate19"
STEPS = G19 / "steps"
LEDGER = G19 / "ledger.json"
MODEL = "wan-video/wan-2.2-i2v-fast"
USD_PER_VIDEO = 0.05  # 480p, base variant (no interpolation), as published on the model page
W, H, N, FPS = 832, 480, 81, 16
FIXED = {"num_frames": N, "resolution": "480p", "frames_per_second": FPS, "go_fast": True, "sample_shift": 12,
         "interpolate_output": False}


def configure(root: Path) -> None:
    """Point the runner at another steps root (engine/tourclips.py: data/tourgen/<slug>/clips) with its own
    ledger. Gate 19's default is data/gate19."""
    global G19, STEPS, LEDGER
    G19, STEPS, LEDGER = Path(root), Path(root) / "steps", Path(root) / "ledger.json"


CREATE_TRIES = 3
BACKOFF_S = (5, 15, 45)   # between create attempts after a transient error
TRANSIENT_STATUS = {408, 409, 425, 429}  # plus every 5xx

_lock = threading.Lock()
_cancel_fn = None  # this run's "has the request been cancelled?" (tourgen: the job file's cancel), or None
_stop = threading.Event()
_inflight: set[str] = set()


def log(m):
    print(f"[wanfast {time.strftime('%H:%M:%S')}] {m}", flush=True)


def keys_all():
    return sorted(p.name for p in STEPS.iterdir() if (p / "request.json").exists()) if STEPS.exists() else []


READ_WAIT_S = 3.0    # a reader waits this long for a writer before it raises
WRITE_WAIT_S = 10.0  # a writer waits this long for readers to let go of the target before it raises


def _backoff(start: float, deadline: float, k: int) -> bool:
    """Sleep before retry k (20 ms doubling to 250 ms), never past the deadline; False once the deadline is gone."""
    left = deadline - time.monotonic()
    if left <= 0:
        return False
    time.sleep(min(0.02 * 2 ** min(k, 4), 0.25, left))
    return True


def read_json(path: Path, default=None, wait_s: float | None = None):
    """A JSON file another thread or process may be replacing (the ledger, run.json, state.json). The promise: a
    read never raises because a write is in progress. Windows refuses an open while os.replace swaps the file in
    (PermissionError), and a file written in place by an older writer can be torn (JSONDecodeError); either is
    retried, waiting up to wait_s (READ_WAIT_S) in all. Only a file still locked or torn after that raises."""
    deadline = time.monotonic() + (READ_WAIT_S if wait_s is None else wait_s)
    k = 0
    while True:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return default
        except (json.JSONDecodeError, PermissionError):
            if not _backoff(time.monotonic(), deadline, k):
                raise
            k += 1


def write_json(path: Path, obj, wait_s: float | None = None) -> None:
    """Atomic: a temporary file beside it, then os.replace, retried while Windows has the target open for a read,
    for up to wait_s (WRITE_WAIT_S). A reader sees the old file or the new one, never a part of either."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(obj, indent=1, default=str), encoding="utf-8")
    deadline = time.monotonic() + (WRITE_WAIT_S if wait_s is None else wait_s)
    k = 0
    while True:
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if not _backoff(time.monotonic(), deadline, k):
                tmp.unlink(missing_ok=True)
                raise
            k += 1


def ledger():
    return read_json(LEDGER, {"runs": [], "usd": 0.0})


def book(key, pred):
    """Ledger entry for a prediction that ended (any status: a failed run may still be billed, so it counts)."""
    with _lock:
        led = ledger()
        if pred.id in [x["id"] for x in led["runs"]]:
            return led
        pt = (pred.metrics or {}).get("predict_time")
        led["runs"].append({"step": key, "id": pred.id, "status": pred.status, "predictS": pt, "usd": USD_PER_VIDEO})
        led["usd"] = round(sum(x["usd"] for x in led["runs"]), 3)
        write_json(LEDGER, led)
        return led


def validate(key):
    d = STEPS / key
    req = json.loads((d / "request.json").read_text(encoding="utf-8"))
    problems = []
    for e in "AB":
        im = cv2.imread(str(d / f"{e}.png"))
        if im is None:
            problems.append(f"missing {e}.png")
        elif im.shape[:2] != (H, W):
            problems.append(f"{e}.png is {im.shape[1]}x{im.shape[0]}, not {W}x{H}")
    inp = req["input"]
    for k, v in FIXED.items():
        if inp.get(k) != v:
            problems.append(f"input {k}={inp.get(k)!r}, expected {v!r}")
    if not inp.get("prompt"):
        problems.append("no prompt")
    for k in ("lora_weights_transformer", "lora_weights_transformer_2", "disable_safety_checker"):
        if k in inp:
            problems.append(f"{k} must be left out")
    return req, problems


def dry_run(keys, budget):
    bad = 0
    for k in keys:
        _, p = validate(k)
        if p:
            bad += 1
            print(k, p)
    led = ledger()
    todo = [k for k in keys if not done(k)]
    print(json.dumps({"steps": len(keys), "toRun": len(todo), "estimateUsd": round(len(todo) * USD_PER_VIDEO, 2),
                      "spentUsd": led["usd"], "budgetUsd": budget, "token": "present" if token() else "MISSING",
                      "problems": bad}, indent=1))
    return bad == 0


def client():
    tok = token()
    if not tok:
        raise SystemExit("REPLICATE_API_TOKEN missing (environment or journey-engine/.env)")
    import replicate
    return replicate.Client(api_token=tok)


def record(key, pred, extra=None):
    f = STEPS / key / "run.json"
    try:
        rec = read_json(f, {}) or {}
    except json.JSONDecodeError:
        rec = {}  # torn by an older, non-atomic writer: replaced by this record
    out = pred.output
    rec.update({"id": pred.id, "status": pred.status, "metrics": getattr(pred, "metrics", None),
                "error": getattr(pred, "error", None),
                "output": out if isinstance(out, (str, list, type(None))) else str(out)})
    rec.update(extra or {})
    write_json(f, rec)
    return rec


def done(key):
    d = STEPS / key
    return (d / "out" / f"{N - 1:03d}.png").exists()


def drop_uploads(c, key, ids):
    for i in ids:
        try:
            c.files.delete(i)
        except Exception as e:  # noqa: BLE001
            log(f"{key}: could not delete upload {i}: {e}")


def transient(e: BaseException) -> bool:
    """A failure worth retrying: a 5xx or 408/409/425/429 from the API, a timeout, a dropped connection.
    Anything else (401, 402, 403, 404, 422, ...) is a refusal."""
    status = getattr(e, "status", None)
    if status is not None:
        return status >= 500 or status in TRANSIENT_STATUS
    try:
        import httpx
        if isinstance(e, (httpx.TransportError, httpx.TimeoutException)):
            return True
    except ImportError:
        pass
    return isinstance(e, (TimeoutError, ConnectionError, OSError))


def find_created(c, version, image_url, pages=3):
    """A prediction of ours created by a create call that failed on the way back: the newest predictions whose
    input names this attempt's own upload (each attempt's file URL is unique). None if there is none; raises
    if the list cannot be read (then we cannot tell, so the caller must not create again)."""
    page = c.predictions.list()
    for _ in range(pages):
        for p in page.results:
            if (p.version == version or not p.version) and (p.input or {}).get("image") == image_url:
                return p
        if not page.next:
            break
        page = c.predictions.list(page.next)
    return None


def create(c, version, key, inp, sleep=None):
    """Create the prediction, retrying a transient failure (BACKOFF_S) up to CREATE_TRIES times. Before each
    retry it looks the prediction up (find_created), so a create that reached Replicate is adopted, never made
    twice. Returns (prediction or None, outcome): "created", "adopted", "refused" (not transient: stop all) or
    "failed" (still failing, or the lookup itself failed: skip this step, the others go on)."""
    for attempt in range(1, CREATE_TRIES + 1):
        try:
            return c.predictions.create(version=version, input=inp), "created"
        except Exception as e:  # noqa: BLE001
            if not transient(e):
                log(f"{key}: create refused ({_why(e)})")
                return None, "refused"
            log(f"{key}: create attempt {attempt} failed ({_why(e)})")
        try:
            found = find_created(c, version, inp["image"])
        except Exception as e:  # noqa: BLE001
            log(f"{key}: cannot tell whether the failed create reached Replicate ({_why(e)}); not creating again")
            return None, "failed"
        if found:
            log(f"{key}: the failed create did reach Replicate: adopting {found.id}")
            return found, "adopted"
        if attempt < CREATE_TRIES:
            (sleep or time.sleep)(BACKOFF_S[attempt - 1])
    return None, "failed"


def _why(e: BaseException) -> str:
    status = getattr(e, "status", None)
    detail = getattr(e, "detail", None)
    return f"{type(e).__name__}{f' {status}' if status else ''}: {detail or str(e)}".replace("\n", " ")[:200]


def cancelled() -> bool:
    """True once this run's request is cancelled (_cancel_fn answers True): no further prediction is created, and
    the other threads stop at their next start. An unreadable answer is not a cancel."""
    fn = _cancel_fn
    if fn is None:
        return False
    try:
        yes = bool(fn())
    except Exception as e:  # noqa: BLE001
        log(f"cancel check failed ({type(e).__name__}); going on")
        return False
    if yes and not _stop.is_set():
        _stop.set()
        log("cancelled: no further predictions")
    return yes


def run_one(c, version, key, budget, poll_s=5, timeout_s=1800):
    if _stop.is_set():
        return "stopped"
    d = STEPS / key
    if done(key):
        return "done"
    req, problems = validate(key)
    if problems:
        log(f"{key}: inputs fail validation: {problems}")
        return "invalid"
    rf = d / "run.json"
    try:
        rec = read_json(rf, {}) or {}
    except json.JSONDecodeError:
        rec = {}  # torn by an older, non-atomic writer: the prediction record is lost, the clip is not done
        log(f"{key}: run.json unreadable; starting the step afresh")
    pred = None
    if rec.get("status") == "creating" and rec.get("image"):
        # The run before was stopped between its create call and the record of what it made (a kill on Cancel):
        # find the prediction by this attempt's own upload, never create it again.
        try:
            pred = find_created(c, version, rec["image"])
        except Exception as e:  # noqa: BLE001  cannot tell: do not create (it may exist)
            log(f"{key}: cannot tell whether the stopped create reached Replicate ({_why(e)}); not creating")
            return "failed"
        if pred is not None:
            uploads = rec.get("uploads", [])
            record(key, pred, {"step": key, "model": MODEL, "versionId": version, "created": time.time(),
                               "input": req["input"], "uploads": uploads, "adopted": True})
            log(f"{key}: the stopped create had reached Replicate: adopting {pred.id}")
        else:
            drop_uploads(c, key, rec.get("uploads", []))
            rec = {}
    if pred is not None:
        pass
    elif rec.get("id") and rec.get("status") in ("starting", "processing", "succeeded"):
        pred = c.predictions.get(rec["id"])
        uploads = rec.get("uploads", [])
        log(f"{key}: resuming {pred.id} ({pred.status})")
    else:
        if cancelled():
            return "cancelled"
        with _lock:
            led = ledger()
            if led["usd"] + (len(_inflight) + 1) * USD_PER_VIDEO > budget + 1e-9:
                log(f"{key}: spent ${led['usd']:.2f} + {len(_inflight)} in flight + this one passes ${budget:.2f}; not started")
                _stop.set()
                return "budget"
            _inflight.add(key)
        files, outcome, err = [], None, None
        for attempt in range(1, CREATE_TRIES + 1):  # the uploads: retried like the create (they cost nothing)
            try:
                files = [c.files.create(d / f"{e}.png") for e in "AB"]
                break
            except Exception as e:  # noqa: BLE001
                drop_uploads(c, key, [f.id for f in files])
                files, err = [], e
                if not transient(e):
                    outcome = "refused"
                    break
                if attempt < CREATE_TRIES:
                    time.sleep(BACKOFF_S[attempt - 1])
                else:
                    outcome = "failed"
        pred = None
        if files and cancelled():  # cancelled while uploading: nothing created, the uploads go
            drop_uploads(c, key, [f.id for f in files])
            with _lock:
                _inflight.discard(key)
            return "cancelled"
        if files:
            inp = {**req["input"], "image": files[0].urls["get"], "last_image": files[1].urls["get"]}
            # Before the create: a record that one may be under way, with this attempt's upload (how a later run
            # finds it if this one is stopped before the next record).
            write_json(rf, {"step": key, "status": "creating", "image": inp["image"], "uploads": [f.id for f in files],
                            "at": time.time()})
            pred, outcome = create(c, version, key, inp)
        if pred is None:
            drop_uploads(c, key, [f.id for f in files])
            write_json(rf, {"step": key, "status": outcome, "error": _why(err) if err else None, "at": time.time(),
                            "uploadsDeleted": [f.id for f in files]})
            with _lock:
                _inflight.discard(key)
            if outcome == "refused":
                _stop.set()
                log(f"{key}: REFUSED, uploads deleted, no further starts")
            else:
                log(f"{key}: SKIPPED after {CREATE_TRIES} tries, uploads deleted; the other steps go on")
            return outcome
        uploads = [f.id for f in files]
        record(key, pred, {"step": key, "model": MODEL, "versionId": version, "created": time.time(),
                           "input": req["input"], "uploads": uploads})
        log(f"{key}: {pred.id} created")
    try:
        t0 = time.time()
        while pred.status in ("starting", "processing"):
            if time.time() - t0 > timeout_s:
                record(key, pred)
                log(f"{key}: still {pred.status} after {timeout_s} s; rerun to resume")
                return "timeout"
            time.sleep(poll_s)
            try:
                pred.reload()
            except Exception as e:  # noqa: BLE001  a dropped poll is not the prediction failing
                log(f"{key}: poll failed ({type(e).__name__}); still waiting")
        record(key, pred)
        led = book(key, pred)
        drop_uploads(c, key, uploads)
        record(key, pred, {"uploadsDeleted": uploads})
        if pred.status != "succeeded":
            log(f"{key}: {pred.status}: {pred.error}")
            return pred.status
        out = pred.output[0] if isinstance(pred.output, list) else pred.output
        url = out if isinstance(out, str) else getattr(out, "url", str(out))
        for attempt in range(4):
            try:
                with urllib.request.urlopen(url, timeout=120) as resp:
                    (d / "out.mp4").write_bytes(resp.read())
                break
            except Exception as e:  # noqa: BLE001
                log(f"{key}: download failed ({e}); retry {attempt + 1}")
                time.sleep(5)
        split(key)
        pt = (pred.metrics or {}).get("predict_time")
        log(f"{key}: done, predict {pt} s; ledger ${led['usd']:.2f}")
        return "succeeded"
    finally:
        with _lock:
            _inflight.discard(key)


def split(key):
    d = STEPS / key
    o = d / "out"
    o.mkdir(exist_ok=True)
    for f in o.glob("*.png"):
        f.unlink()
    r = subprocess.run([ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(d / "out.mp4"),
                        "-start_number", "0", str(o / "%03d.png")])
    if r.returncode:
        raise SystemExit(f"split failed on {d / 'out.mp4'}")
    n = len(list(o.glob("*.png")))
    if n != N:
        log(f"{key}: WARNING {n} frames, expected {N}")


class Busy(RuntimeError):
    """Another live process is already running clips for this steps root."""


def run_lock(owner: str = "wanfast"):
    """data/.../run.lock (O_EXCL; owner, pid, started): one runner per steps root across processes, so two
    tourgens on one request never create the same step twice. Stale when its pid is dead."""
    from .locks import _alive
    f = G19 / "run.lock"
    G19.mkdir(parents=True, exist_ok=True)
    h = read_json(f, None) if f.exists() else None
    if h and int(h.get("pid", 0)) != os.getpid() and _alive(int(h.get("pid", 0))):
        raise Busy(f"clips under {G19} are being made by pid {h.get('pid')} ({h.get('owner')}, since {h.get('started')})")
    f.unlink(missing_ok=True)
    try:
        fd = os.open(f, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise Busy(f"clips under {G19}: run.lock taken meanwhile") from None
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"owner": owner, "pid": os.getpid(), "started": time.strftime("%Y-%m-%dT%H:%M:%S")}, fh)
    return f


def run(keys, budget, jobs, cancelled_fn=None):
    """cancelled_fn: called before each prediction is created; once it answers True no further one is created."""
    global _cancel_fn
    lock = run_lock()
    _cancel_fn = cancelled_fn
    try:
        return _run(keys, budget, jobs)
    finally:
        _cancel_fn = None
        lock.unlink(missing_ok=True)


def _run(keys, budget, jobs, c=None):
    _stop.clear()  # a refusal stops this run's starts, not the next run's
    c = c or client()
    version = c.models.get(MODEL).latest_version.id
    log(f"{len(keys)} steps, model version {version[:12]}, budget ${budget:.2f}, {jobs} at a time")
    with ThreadPoolExecutor(max_workers=jobs) as ex:
        res = list(ex.map(lambda k: (k, run_one(c, version, k, budget)), keys))
    summary = {}
    for k, r in res:
        summary.setdefault(r, []).append(k)
    log("summary " + json.dumps({r: len(v) for r, v in summary.items()}) + f"; ledger ${ledger()['usd']:.2f}")
    for r, v in summary.items():
        if r not in ("succeeded", "done"):
            log(f"{r}: {v}")
    return summary


def cancel(key):
    rec = json.loads((STEPS / key / "run.json").read_text(encoding="utf-8"))
    c = client()
    p = c.predictions.get(rec["id"])
    p.cancel()
    p.reload()
    record(key, p)
    log(f"{key}: {p.id} {p.status}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["dry-run", "run", "cancel", "ledger", "split"])
    ap.add_argument("keys", nargs="*")
    ap.add_argument("--budget", type=float, default=6.0)
    ap.add_argument("--jobs", type=int, default=4)
    a = ap.parse_args()
    keys = a.keys or keys_all()
    if a.what == "dry-run":
        sys.exit(0 if dry_run(keys, a.budget) else 1)
    if a.what == "ledger":
        print(json.dumps(ledger(), indent=1))
    elif a.what == "run":
        run(keys, a.budget, a.jobs)
    elif a.what == "cancel":
        cancel(keys[0])
    else:
        for k in keys:
            split(k)


if __name__ == "__main__":
    main()
