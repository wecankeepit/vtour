"""Accelerate a tour's drone film with Google Cloud Spot L4 workers, chosen tour by tour (the owner, 2026-11-30: rendering on this PC
is free, so show an estimated charge for accelerating, and leave the choice to him).

Default: nothing here runs. A tour is accelerated only when its request records the choice (options.accelerate = {workers,
capUsd}) AND approvals.accelerateUsd covers the cap (engine/tourgen.py). Then the film's chunks (900 frames, the encode and
resume unit of engine/cesium_render.py) are split between this PC and N Spot L4 workers in project your-project-id, us-east1;
a worker's finished chunk MP4 is downloaded into the same chunks folder and goes through the same per-chunk finisher
(engine/dronefinish.py), so nothing after the render changes.

THE ONE ALLOWANCE. Codex's probe fetched tiles with its own project as the quota project, which bills Map Tiles to a second billing
account's free 1,000 a month: ruled out. Here the worker's relay (engine/cloudworker/relay.py) names QUOTA_PROJECT
(your-maps-project-id, the project that owns the keys and the allowance) as the quota project of every tile request, using the VM's
attached service account's token. The account has roles/serviceusage.serviceUsageConsumer on that project for the job only
(an IAM condition expires it), and every worker session is DEBITED from engine/tiles3d.py's ledger BEFORE its VM exists; sync reads
the root-request counts of both projects and adds them. No key, .env or secret on a worker, ever.

THE SPLIT. A static interleave: from the estimate's cloud share c, chunk i goes to the cloud when floor(i*c) > floor((i-1)*c), the
cloud's chunks round-robin over the workers; the PC and each worker work their own list in ascending order, so finished chunks arrive
almost in order and the finisher (which takes them in order) stays level with the render. No leases: a chunk is done when its done
object exists in the job bucket (created once, first wins). When the PC has finished its own list it renders the HIGHEST chunk of
the cloud's lists that is not done (the one a worker would reach last), and marks it done; a dead worker's chunks are simply
not done. Worst case one chunk is rendered twice, never a corrupt one.

SPEND AND CLEANUP. Everything made carries the label vtour-job=<id> (instances, bucket) or the name vtour-w-<id> (service account
and its bindings). cleanup() finds leftovers by those and deletes them: it runs when the job ends (success, failure), on SIGTERM,
and as `python -m engine.cloudrender cleanup [--job ID | --older-than HOURS]` after a kill. Workers are Spot with
--max-run-duration and --instance-termination-action=DELETE, so even a dead PC stops the bill within MAX_RUN_S. The cap (estimate x
1.5 or the one the owner sets) is kept in code: spend is worked out from VM hours at the Spot price and the egress beyond the free
allowance; at the cap the workers are deleted and the PC finishes alone. data/pools/cloudspend.json is the ledger, per job.

Not measured when this was written (the estimate says so): setup time of a fresh VM, the second worker's scaling, the Spot price
(Codex's reference is the fallback until the Cloud Billing catalog is read). Quotas on 2026-11-30: 1 GPU globally (so one
worker), 2 Spot L4 in us-east1; never touch the requests.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import tiles3d

ROOT = Path(__file__).resolve().parents[1]
SHARED = Path(os.environ.get("JE_SHARED_ROOT") or ROOT)
POOLS = SHARED / "data" / "pools"
SPEND_PATH = POOLS / "cloudspend.json"
INFO_PATH = POOLS / "cloud-info.json"

PROJECT = "your-project-id"                 # where the VMs, the job bucket and the accounts live (beside the Firebase bucket)
QUOTA_PROJECT = tiles3d.PROJECT             # the project every worker's tile request bills: the one allowance
REGION, ZONE = "us-east1", "us-east1-b"
MACHINE, GPU = "g2-standard-4", "nvidia-l4"
IMAGE_PROJECT, IMAGE_FILTER = "deeplearning-platform-release", "family~^common-cu.*ubuntu-2204"
LABEL = "vtour-job"
SA_PREFIX = "vtour-w-"
BUCKET_PREFIX = "your-project-id-vtour-"

# --- the estimate's inputs (measured where marked) ---------------------------------------------------------------------
R_PC = 0.155          # s a frame on this PC: measured, Baltimore overnight 10.5 h for 252,078 frames; the four-chunk check 0.152
R_WORKER = 0.184      # s a frame on an L4: measured 0.175 (900 frames in 158 s, capture 113 + encode 45, crf 23) +5% for crf 20
STALL_CHUNKS = 3.0     # no chunk from a running worker for this many expected chunk times counts as gone
SETUP_S = 600.0       # a fresh VM before its first frame: NOT measured (Codex's timings start at the render); the live check measures it
SESSION_S = 2.4 * 3600   # a worker leaves before Google's 3 h session window (tiles3d.SESSION_RENEW_S is the PC's 2.5 h)
MAX_RUN_S = 2.5 * 3600   # the VM's own limit (Spot, DELETE): even a dead PC cannot be billed for longer
PRICE_FALLBACK = 0.402748
PRICE_SOURCE = "Codex's probe reference (2026-11-30), until the Cloud Billing catalog is read"
OVERHEAD = 1.10       # boot disk and address on top of the Spot machine and GPU
BYTES_PER_FRAME = 35_000   # a chunk MP4 at crf 20: Baltimore's 8.85 GB for 252,078 frames
EGRESS_FREE_GB = 100.0     # Cloud Storage's always-free outbound transfer from us-east1 a month (cloud.google.com/free/docs/free-cloud-features)
EGRESS_USD_PER_GB = 0.12   # beyond it: a placeholder, the price page did not render
CAP_FACTOR = 1.5
MIN_SPEEDUP = 1.15
MAX_WORKERS = 4
MIN_FRAMES_FACTOR = 1.5   # a film shorter than 1.5 setups of PC rendering is not worth a VM
JOB_ID_RE = re.compile(r"^t[0-9a-z]{6}[0-9a-z]{4}$")


class CloudRefused(RuntimeError):
    """The allowance has no room, the cap is not covered, or the quota gives no worker: nothing was created."""


# --- the estimate --------------------------------------------------------------------------------------------------------

def estimate(frames: int, workers: int, *, pc_s: float = R_PC, worker_s: float = R_WORKER, setup_s: float = SETUP_S,
             price: float = PRICE_FALLBACK, egress_used_gb: float = 0.0) -> dict | None:
    """Finish time and dollars of rendering `frames` with `workers` Spot L4 beside this PC. While the workers set up the PC renders
    alone (F0 = setup / pc_s frames); then the two share the rest at their rates. A worker leaves after SESSION_S and a new one
    sets up (a new root request): sessions = ceil(T / SESSION_S). None when the film is too short to be worth a VM."""
    frames, workers = int(frames), int(workers)
    if workers < 1 or frames <= 0:
        return None
    f0 = setup_s / pc_s
    if frames <= f0 * MIN_FRAMES_FACTOR:
        return None
    rate = 1.0 / pc_s + workers / worker_s
    t = setup_s + (frames - f0) / rate
    share = (workers / worker_s) / rate
    cloud_frames = (frames - f0) * share
    sessions = max(1, math.ceil(t / SESSION_S))
    worker_seconds = workers * (t + (sessions - 1) * setup_s)
    compute = worker_seconds / 3600.0 * price * OVERHEAD
    gb = cloud_frames * BYTES_PER_FRAME / 1e9
    billable = max(0.0, egress_used_gb + gb - EGRESS_FREE_GB) - max(0.0, egress_used_gb - EGRESS_FREE_GB)
    usd = compute + billable * EGRESS_USD_PER_GB
    local_s = frames * pc_s
    return {"workers": workers, "finishS": round(t), "finishMin": round(t / 60.0, 1), "finishText": hours_text(t),
            "localS": round(local_s), "localText": hours_text(local_s), "speedup": round(local_s / t, 2),
            "cloudShare": round(share, 3), "cloudSharePct": round(share * 100), "cloudFrames": round(cloud_frames),
            "sessions": sessions, "rootRequests": workers * sessions, "workerHours": round(worker_seconds / 3600.0, 2),
            "egressGb": round(gb, 1), "usd": round(usd, 2), "capUsd": round(usd * CAP_FACTOR, 2),
            "assumptions": [f"VM setup {int(setup_s // 60)} min a session is not measured yet",
                            f"price ${price:.4f} a worker hour ({PRICE_SOURCE if price == PRICE_FALLBACK else 'Cloud Billing catalog'})",
                            "PC and L4 frame rates are measured; a second worker's scaling is not"]}


def hours_text(seconds: float) -> str:
    m = int(round(seconds / 60.0))
    return f"{m // 60} h {m % 60:02d} min" if m >= 60 else f"{m} min"


def options(frames: int, *, gpus: int, root_left: int, price: float = PRICE_FALLBACK, egress_used_gb: float = 0.0,
            max_workers: int = MAX_WORKERS) -> list[dict]:
    """The accelerated choices the Review offers: 1..min(gpus, max_workers) workers that are worth it (a speed-up of at least
    MIN_SPEEDUP) and whose root requests the allowance has room for."""
    out = []
    for n in range(1, min(int(gpus), int(max_workers)) + 1):
        e = estimate(frames, n, price=price, egress_used_gb=egress_used_gb)
        if e and e["speedup"] >= MIN_SPEEDUP and e["rootRequests"] <= root_left:
            out.append({"key": f"w{n}", **e})
    return out


def review_fields(frames: int, info: dict | None = None, *, ledger: tiles3d.Ledger | None = None, spend: "SpendLedger | None" = None,
                  cloud_on: bool | None = None) -> dict:
    """review.drone.accelerate: what the Review shows beside the free local estimate (the screen is the webapp's). `info` is the cached
    quota and price (load_info); without it the choice is not offered, and says why."""
    on = cloud_enabled() if cloud_on is None else cloud_on
    lg = ledger or tiles3d.Ledger()
    st = lg.status()
    base = {"available": False, "local": {"finishMin": round(frames * R_PC / 60.0, 1), "finishText": hours_text(frames * R_PC)},
            "rootRequests": {"used": st["used"], "left": st["left"], "stop": st["stop"]}, "options": []}
    if not on:
        return {**base, "why": "cloud rendering is off"}
    if not info or not info.get("quota"):
        return {**base, "why": "the cloud quota and price have not been read yet"}
    gpus = int(info["quota"].get("gpus") or 0)
    price = float((info.get("price") or {}).get("usdPerHour") or PRICE_FALLBACK)
    gb = (spend or SpendLedger()).month_egress_gb()
    opts = options(frames, gpus=gpus, root_left=st["left"], price=price, egress_used_gb=gb)
    if not opts:
        why = ("no GPU quota" if gpus < 1 else "the allowance has no room" if st["left"] < 1 else "the film is too short to gain")
        return {**base, "quota": info["quota"], "why": why}
    return {**base, "available": True, "quota": info["quota"], "options": opts,
            "pricing": {"usdPerWorkerHour": price, "source": (info.get("price") or {}).get("source") or PRICE_SOURCE}}


def cloud_enabled() -> bool:
    return os.environ.get("JE_CLOUD_RENDER", "1") != "0"


# --- the split -----------------------------------------------------------------------------------------------------------

def schedule(n_chunks: int, cloud_share: float, workers: int) -> dict:
    """{"pc": [chunk numbers], "workers": [[...], ...]}: chunk i (1-based) is the cloud's when floor(i*c) > floor((i-1)*c), an even
    spread (never chunk 1 for c < 1, so the PC starts while the workers set up); the cloud's chunks go round-robin over the workers."""
    workers = max(1, int(workers))
    cloud = [i for i in range(1, int(n_chunks) + 1) if math.floor(i * cloud_share) > math.floor((i - 1) * cloud_share)]
    cloud_set = set(cloud)
    return {"pc": [i for i in range(1, int(n_chunks) + 1) if i not in cloud_set], "workers": [cloud[w::workers] for w in range(workers)]}


# --- the cloud spend ledger ----------------------------------------------------------------------------------------------

class SpendLedger:
    """data/pools/cloudspend.json: {"jobs": {id: {...}}, "months": {"YYYY-MM": {"usd", "egressGb"}}}, one record a job."""

    def __init__(self, path: Path | None = None, clock=time.time):
        self.path, self.clock = Path(path or SPEND_PATH), clock

    def _read(self) -> dict:
        doc = tiles3d._read(self.path)
        doc.setdefault("jobs", {})
        doc.setdefault("months", {})
        return doc

    def _update(self, fn) -> dict:
        with tiles3d._lock, tiles3d._FileLock(self.path):
            doc = self._read()
            fn(doc)
            doc.pop("log", None)
            tiles3d._write(self.path, doc)
            return doc

    def start(self, job: str, *, estimate: dict | None, cap_usd: float, workers: int, who: str = "") -> None:
        def f(doc):
            doc["jobs"][job] = {"startedAt": _iso(self.clock()), "estimateUsd": (estimate or {}).get("usd"), "capUsd": round(cap_usd, 2),
                                "workers": workers, "spentUsd": 0.0, "egressGb": 0.0, "sessions": 0, "rootRequests": 0,
                                "state": "running", "who": who}
        self._update(f)

    def note(self, job: str, key: str, item: dict) -> None:
        """Append an item to a per-tour list (stalled workers deleted, ...)."""
        def f(doc):
            doc["jobs"].setdefault(job, {}).setdefault(key, []).append(item)
        self._update(f)

    def update(self, job: str, **kw) -> None:
        def f(doc):
            doc["jobs"].setdefault(job, {}).update(kw)
        self._update(f)

    def spent(self, job: str, usd: float, egress_gb: float = 0.0) -> float:
        """Record this job's spend so far (a running total, not an increment); the month's totals follow the difference."""
        month = tiles3d.quotaday.month()
        out = {}

        def f(doc):
            rec = doc["jobs"].setdefault(job, {})
            d_usd, d_gb = usd - float(rec.get("spentUsd", 0)), egress_gb - float(rec.get("egressGb", 0))
            rec["spentUsd"], rec["egressGb"] = round(usd, 4), round(egress_gb, 3)
            m = doc["months"].setdefault(month, {"usd": 0.0, "egressGb": 0.0})
            m["usd"], m["egressGb"] = round(m["usd"] + d_usd, 4), round(m["egressGb"] + d_gb, 3)
            out["usd"] = rec["spentUsd"]
        self._update(f)
        return out["usd"]

    def job(self, job: str) -> dict:
        return dict(self._read()["jobs"].get(job) or {})

    def month_egress_gb(self) -> float:
        return float(self._read()["months"].get(tiles3d.quotaday.month(), {}).get("egressGb", 0.0))

    def month_usd(self) -> float:
        return float(self._read()["months"].get(tiles3d.quotaday.month(), {}).get("usd", 0.0))


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- gcloud ----------------------------------------------------------------------------------------------------------------

class GcloudError(RuntimeError):
    pass


def _sdk_python_cmd(exe: str) -> list[str] | None:
    """gcloud.cmd goes through cmd.exe, which mangles '<', '"' and '^' in an argument (the IAM condition, the filters): run the SDK's own
    bundled Python on lib/gcloud.py instead, as gcloud.cmd itself does."""
    root = Path(exe).resolve().parent.parent
    py, script = root / "platform" / "bundledpython" / "python.exe", root / "lib" / "gcloud.py"
    return [str(py), str(script)] if py.is_file() and script.is_file() else None


def default_run(cmd: list[str], timeout: float = 300.0) -> tuple[int, str, str]:
    env = None
    if cmd[0].lower().endswith(".cmd"):
        direct = _sdk_python_cmd(cmd[0])
        if direct:
            cmd = [*direct, *cmd[1:]]
            env = {**os.environ, "CLOUDSDK_PYTHON": direct[0], "CLOUDSDK_ROOT_DIR": str(Path(direct[1]).parent.parent)}
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL, env=env,
                       shell=cmd[0].lower().endswith(".cmd"))
    return r.returncode, r.stdout, r.stderr


class Gcloud:
    """The gcloud commands the job needs, each one a list handed to `run` (a fake in the tests); never prints a token."""

    def __init__(self, run=None, exe: str | None = None, project: str = PROJECT):
        self.run, self.project = run or default_run, project
        self.exe = exe or shutil.which("gcloud.cmd") or shutil.which("gcloud") or "gcloud"

    def call(self, *args: str, check: bool = True, json_out: bool = False, timeout: float = 300.0):
        cmd = [self.exe, *args] + (["--format=json"] if json_out else [])
        rc, out, err = self.run(cmd, timeout)
        if rc != 0 and check:
            raise GcloudError(f"gcloud {' '.join(args[:4])} failed ({rc}): {(err or out).strip()[-300:]}")
        if json_out:
            try:
                return json.loads(out) if out.strip() else []
            except ValueError:
                if check:
                    raise GcloudError(f"gcloud {' '.join(args[:4])} gave no JSON")
                return []
        return out

    # accounts and the bucket
    def sa_email(self, sa_id: str) -> str:
        return f"{sa_id}@{self.project}.iam.gserviceaccount.com"

    def sa_create(self, sa_id: str, job: str) -> str:
        self.call("iam", "service-accounts", "create", sa_id, f"--project={self.project}", f"--display-name=vtour render worker {job}")
        return self.sa_email(sa_id)

    def sa_delete(self, email: str) -> None:
        self.call("iam", "service-accounts", "delete", email, f"--project={self.project}", "--quiet", check=False)

    def sa_list(self) -> list[dict]:
        return self.call("iam", "service-accounts", "list", f"--project={self.project}", f"--filter=email~^{SA_PREFIX}", json_out=True)

    def bucket_create(self, name: str, job: str) -> None:
        self.call("storage", "buckets", "create", f"gs://{name}", f"--project={self.project}", f"--location={REGION}",
                  "--uniform-bucket-level-access")
        self.call("storage", "buckets", "update", f"gs://{name}", f"--update-labels={LABEL}={job}")

    def bucket_grant(self, name: str, email: str, role: str = "roles/storage.objectUser") -> None:
        self.call("storage", "buckets", "add-iam-policy-binding", f"gs://{name}", f"--member=serviceAccount:{email}", f"--role={role}")

    def bucket_delete(self, name: str) -> None:
        self.call("storage", "rm", "--recursive", f"gs://{name}", "--quiet", check=False)
        self.call("storage", "buckets", "delete", f"gs://{name}", "--quiet", check=False)

    def buckets(self) -> list[dict]:
        return self.call("storage", "buckets", "list", f"--project={self.project}", f"--filter=labels.{LABEL}:*", json_out=True)

    def project_grant(self, project: str, email: str, role: str, expires: datetime, job: str) -> None:
        """roles/serviceusage.serviceUsageConsumer on the allowance's project, expiring by itself (an IAM condition)."""
        import tempfile
        cond = {"expression": f'request.time < timestamp("{expires.strftime("%Y-%m-%dT%H:%M:%SZ")}")', "title": f"vtour-{job}-expires"}
        with tempfile.TemporaryDirectory() as t:   # from a file: no shell quoting of the expression, on any platform
            f = Path(t) / "condition.json"
            f.write_text(json.dumps(cond), encoding="utf-8")
            self.call("projects", "add-iam-policy-binding", project, f"--member=serviceAccount:{email}", f"--role={role}",
                      f"--condition-from-file={f}")

    def project_revoke(self, project: str, email: str, role: str) -> None:
        self.call("projects", "remove-iam-policy-binding", project, f"--member=serviceAccount:{email}", f"--role={role}", "--all", check=False)

    def project_members(self, project: str) -> list[str]:
        doc = self.call("projects", "get-iam-policy", project, json_out=True, check=False) or {}
        return sorted({m for b in (doc.get("bindings") or []) for m in b.get("members", []) if f"/{SA_PREFIX}" in m or f":{SA_PREFIX}" in m})

    # the VMs
    def resolve_image(self) -> dict:
        got = self.call("compute", "images", "list", f"--project={IMAGE_PROJECT}", "--no-standard-images", f"--filter={IMAGE_FILTER}",
                        "--sort-by=~creationTimestamp", "--limit=1", json_out=True)
        if not got:
            raise GcloudError("no Deep Learning VM image found")
        return {"project": IMAGE_PROJECT, "name": got[0]["name"]}

    def instance_create(self, name: str, *, email: str, job: str, startup: Path, bucket: str, max_run_s: int, image: dict) -> None:
        self.call("compute", "instances", "create", name, f"--project={self.project}", f"--zone={ZONE}", f"--machine-type={MACHINE}",
                  f"--accelerator=type={GPU},count=1", "--provisioning-model=SPOT", "--instance-termination-action=DELETE",
                  f"--max-run-duration={int(max_run_s)}s", "--maintenance-policy=TERMINATE", "--no-restart-on-failure",
                  f"--image={image['name']}", f"--image-project={image['project']}", "--boot-disk-size=60GB", "--boot-disk-type=pd-balanced",
                  f"--service-account={email}", "--scopes=cloud-platform", f"--labels={LABEL}={job}",
                  f"--metadata=vtour-bucket={bucket},vtour-job={job}", f"--metadata-from-file=startup-script={startup}")

    def instance_delete(self, name: str) -> None:
        self.call("compute", "instances", "delete", name, f"--project={self.project}", f"--zone={ZONE}", "--quiet", check=False)

    def instances(self, job: str | None = None) -> list[dict]:
        flt = f"labels.{LABEL}={job}" if job else f"labels.{LABEL}:*"
        return self.call("compute", "instances", "list", f"--project={self.project}", f"--filter={flt}", json_out=True)

    # the numbers the Review needs
    def quota(self) -> dict:
        """{"gpus": how many Spot L4 can run now, "spotL4": {limit, usage}, "global": {limit, usage}}."""
        reg = self.call("compute", "regions", "describe", REGION, f"--project={self.project}", json_out=True)
        prj = self.call("compute", "project-info", "describe", f"--project={self.project}", json_out=True)
        q = {x["metric"]: x for x in (reg.get("quotas") or [])}
        g = {x["metric"]: x for x in (prj.get("quotas") or [])}
        spot, glob = q.get("PREEMPTIBLE_NVIDIA_L4_GPUS", {}), g.get("GPUS_ALL_REGIONS", {})
        room = lambda x: max(0, int(x.get("limit", 0)) - int(x.get("usage", 0)))  # noqa: E731
        return {"gpus": min(room(spot), room(glob)), "spotL4": {"limit": spot.get("limit"), "usage": spot.get("usage")},
                "global": {"limit": glob.get("limit"), "usage": glob.get("usage")}}


def load_info(max_age_s: float = 24 * 3600, path: Path | None = None, clock=time.time) -> dict | None:
    """data/pools/cloud-info.json: the quota and price read by `refresh_info`, when not older than max_age_s."""
    doc = tiles3d._read(Path(path or INFO_PATH))
    if not doc.get("quota") or clock() - float(doc.get("atEpoch", 0)) > max_age_s:
        return None
    return doc


def refresh_info(gcloud: Gcloud | None = None, path: Path | None = None, clock=time.time, price_fn=None) -> dict:
    """Read the GPU quota (and the price, read only) and keep them for the Review: the Review never calls Google itself."""
    g = gcloud or Gcloud()
    doc = {"atEpoch": clock(), "at": _iso(clock()), "quota": g.quota(), "price": {"usdPerHour": PRICE_FALLBACK, "source": PRICE_SOURCE}}
    try:
        p = (price_fn or catalog_price)()
        if p:
            doc["price"] = p
    except Exception as e:  # noqa: BLE001 - the fallback stands
        doc["price"]["note"] = f"catalog not read: {type(e).__name__}"
    dst = Path(path or INFO_PATH)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, indent=1), encoding="utf-8")
    tmp.replace(dst)
    return doc


def catalog_price(fetch=None) -> dict | None:
    """The Spot price of one worker hour from the Cloud Billing catalog (read only): the L4 GPU and the g2-standard-4's cores and
    memory in us-east1, plus the boot disk's hour. None when the SKUs cannot be found (the caller keeps the fallback)."""
    skus = (fetch or _catalog_fetch)()
    def pick(*words):
        for s in skus:
            d = (s.get("description") or "").lower()
            if all(w in d for w in words) and REGION in (s.get("serviceRegions") or []) and "commitment" not in d and "reserved" not in d:
                exprs = (s.get("pricingInfo") or [{}])[0].get("pricingExpression", {}).get("tieredRates") or []
                if exprs:
                    r = exprs[-1]["unitPrice"]
                    return float(r.get("units", 0) or 0) + float(r.get("nanos", 0)) / 1e9
        return None
    gpu = pick("nvidia l4 gpu attached to spot")        # read live 2026-12-02: "Nvidia L4 GPU attached to Spot Preemptible VMs running in Americas"
    core = pick("spot preemptible g2 instance core")
    ram = pick("spot preemptible g2 instance ram")
    if None in (gpu, core, ram):
        return None
    usd = gpu + 4 * core + 16 * ram
    return {"usdPerHour": round(usd, 6), "source": "Cloud Billing catalog: Spot L4 + 4 G2 cores + 16 GB, us-east1",
            "parts": {"gpu": gpu, "corePerHour": core, "gbPerHour": ram}}


def _catalog_fetch() -> list[dict]:
    """All Compute Engine SKUs, read only (services/6F81-5844-456A/skus), with the PC's gcloud token."""
    import urllib.request
    token = tiles3d.gcloud_token()
    out, url = [], "https://cloudbilling.googleapis.com/v1/services/6F81-5844-456A/skus?pageSize=5000"
    while url:
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "User-Agent": "journey-engine-cloudrender/1"})
        with urllib.request.urlopen(req, timeout=60) as r:
            doc = json.loads(r.read().decode("utf-8"))
        out += doc.get("skus") or []
        tok = doc.get("nextPageToken")
        url = f"https://cloudbilling.googleapis.com/v1/services/6F81-5844-456A/skus?pageSize=5000&pageToken={tok}" if tok else None
    return out


# --- the job ---------------------------------------------------------------------------------------------------------------

def new_job_id(clock=time.time) -> str:
    """t + the minute in base 36 (6 characters: the age is read back from it) + 4 random: 11 characters, a valid account id suffix."""
    b36 = "0123456789abcdefghijklmnopqrstuvwxyz"
    m, s = int(clock() // 60), ""
    for _ in range(6):
        m, r = divmod(m, 36)
        s = b36[r] + s
    return "t" + s + "".join(secrets.choice(b36) for _ in range(4))


def job_age_s(job: str, clock=time.time) -> float | None:
    if not JOB_ID_RE.match(job or ""):
        return None
    return clock() - int(job[1:7], 36) * 60.0


def bundle_files(repo: Path = ROOT) -> dict[str, Path]:
    """object name -> local file: what a worker needs, none of it secret (no .env, no keys): the page, the driver, the relay."""
    p = Path(repo)
    files = {"bundle/player/mesh.html": p / "player" / "mesh.html", "bundle/player/package.json": p / "player" / "package.json",
             "bundle/player/package-lock.json": p / "player" / "package-lock.json",
             "bundle/player/vite.worker.config.js": p / "player" / "vite.worker.config.js",
             "bundle/player/scripts/mesh_capture.mjs": p / "player" / "scripts" / "mesh_capture.mjs",
             "bundle/player/scripts/browser.mjs": p / "player" / "scripts" / "browser.mjs",
             "bundle/player/src/mesh.js": p / "player" / "src" / "mesh.js", "bundle/player/src/google3d.js": p / "player" / "src" / "google3d.js"}
    for f in ("worker.py", "relay.py", "startup.sh"):
        files[f"bundle/{f}"] = p / "engine" / "cloudworker" / f
    return files


class CloudJob:
    """One tour's cloud rendering. start() makes everything (debiting the allowance first), poll() brings finished chunks home and
    watches the workers and the cap, close() deletes it all; every method is safe to call twice."""

    def __init__(self, job_id: str, workers: int, cap_usd: float, chunk_jobs: dict[int, dict], chunks_dir: Path, *,
                 n_chunks: int, cloud_share: float, estimate_: dict | None = None, gcloud: Gcloud | None = None, gcs=None,
                 ledger: tiles3d.Ledger | None = None,
                 spend: SpendLedger | None = None, price: float = PRICE_FALLBACK, repo: Path = ROOT, on_chunk=None,
                 clock=time.time, log=print, startup_text: str | None = None, workdir: Path | None = None, sync_fn=None):
        self.id, self.workers, self.cap, self.estimate = job_id, int(workers), float(cap_usd), estimate_ or {}
        self.chunk_jobs, self.chunks_dir = chunk_jobs, Path(chunks_dir)
        self.g, self.ledger, self.spend, self.price, self.repo = gcloud or Gcloud(), ledger or tiles3d.Ledger(), spend or SpendLedger(), price, repo
        self._gcs, self.on_chunk, self.clock, self.log = gcs, on_chunk, clock, log
        self.workdir = Path(workdir or (self.chunks_dir.parent / "cloud"))
        self.n_chunks = int(n_chunks)
        self.lists = schedule(self.n_chunks, float(cloud_share), self.workers)
        self._bytes = 0
        self.bucket = f"{BUCKET_PREFIX}{job_id}"
        self.sa_id, self.email = f"{SA_PREFIX}{job_id}", self.g.sa_email(f"{SA_PREFIX}{job_id}")
        self.started_at = None
        self.vms: dict[str, dict] = {}       # name -> {worker, created, alive}
        self.stolen: set[int] = set()
        self.last_done: dict[int, float] = {}   # worker -> when its latest chunk came home
        self.created = {"sa": False, "bucket": False, "bucketGrant": False, "projectGrant": False}
        self.capped = False
        self.closed = False
        self.sessions = 0
        self._lock = threading.Lock()
        self._startup_text = startup_text
        self._sync = sync_fn or tiles3d.sync

    # -- names and the bucket ------------------------------------------------------------------------------------------
    @property
    def gcs(self):
        if self._gcs is None:
            from .webupload import Gcs
            self._gcs = Gcs(self.bucket)
        return self._gcs

    def vm_name(self, worker: int, attempt: int = 0) -> str:
        return f"vtour-w-{self.id}-{worker}" + (f"r{attempt}" if attempt else "")

    def cloud_chunks(self) -> list[int]:
        return sorted(i for lst in self.lists["workers"] for i in lst)

    def mine(self, index: int) -> bool:
        """Is chunk `index` the PC's own (not in a worker's list)."""
        return index not in set(self.cloud_chunks())

    def mp4(self, index: int) -> Path:
        return self.chunks_dir / f"chunk-{index:04d}.mp4"

    def present(self, index: int) -> bool:
        p = self.mp4(index)
        return p.is_file() and p.stat().st_size > 0

    def all_present(self) -> bool:
        return all(self.present(i) for i in range(1, self.n_chunks + 1))

    # -- start -----------------------------------------------------------------------------------------------------------
    def max_run_s(self) -> int:
        """The VM's own limit: MAX_RUN_S, shortened so the whole fleet cannot pass the cap even if the PC never looks again."""
        per_h = max(self.workers, 1) * self.price * OVERHEAD
        return int(max(1200, min(MAX_RUN_S, self.cap / per_h * 3600.0))) if per_h > 0 else int(MAX_RUN_S)

    def start(self) -> None:
        """Debit the allowance, make the account, bucket and grants, put the bundle in, start the VMs. Raises CloudRefused (with
        nothing left behind) when the ledger has no room; any other failure cleans up and raises."""
        if self.workers < 1 or not self.cloud_chunks():
            raise CloudRefused("no cloud chunks in this job")
        try:
            self._sync(self.ledger)                       # Google's own count first (best effort): the stop is real
            self.ledger.debit(self.workers, "cloudrender", f"job {self.id}: {self.workers} worker session(s), {len(self.cloud_chunks())} chunks")
        except tiles3d.Refused as e:
            raise CloudRefused(str(e)) from None
        self.sessions = self.workers
        self.started_at = self.clock()
        self.spend.start(self.id, estimate=self.estimate, cap_usd=self.cap, workers=self.workers, who="cloudrender")
        self.spend.update(self.id, sessions=self.sessions, rootRequests=self.sessions)
        try:
            self.g.sa_create(self.sa_id, self.id)
            self.created["sa"] = True
            self.g.bucket_create(self.bucket, self.id)
            self.created["bucket"] = True
            self.g.bucket_grant(self.bucket, self.email)
            self.created["bucketGrant"] = True
            expires = datetime.fromtimestamp(self.clock(), timezone.utc) + timedelta(seconds=MAX_RUN_S + 3600)
            self.g.project_grant(QUOTA_PROJECT, self.email, "roles/serviceusage.serviceUsageConsumer", expires, self.id)
            self.created["projectGrant"] = True
            self._put_bundle()
            image = self.g.resolve_image()
            startup = self._startup_file()
            for w in range(self.workers):
                self._create_vm(w, 0, startup, image)
        except Exception:
            self.close(reason="start failed")
            raise

    def _config(self) -> dict:
        return {"id": self.id, "bucket": self.bucket, "quotaProject": QUOTA_PROJECT, "lists": self.lists["workers"],
                "sessionS": SESSION_S, "crf": 20, "fps": 30, "debitedBy": f"cloudrender:{self.id}"}

    def _put_bundle(self) -> None:
        g = self.gcs
        for name, path in bundle_files(self.repo).items():
            g.upload(Path(path), f"{name}", "application/octet-stream")
        g.create_if_absent("job.json", json.dumps(self._config()).encode(), "application/json")
        for i in self.cloud_chunks():
            g.create_if_absent(f"chunk-jobs/{i:04d}.json", json.dumps(self.chunk_jobs[i]).encode(), "application/json")

    def _startup_file(self) -> Path:
        self.workdir.mkdir(parents=True, exist_ok=True)
        text = self._startup_text
        if text is None:
            text = (Path(self.repo) / "engine" / "cloudworker" / "startup.sh").read_text(encoding="utf-8")
        f = self.workdir / f"startup-{self.id}.sh"
        f.write_text(text.replace("@BUCKET@", self.bucket).replace("@JOB@", self.id), encoding="utf-8", newline="\n")
        return f

    def _create_vm(self, worker: int, attempt: int, startup: Path | None = None, image: dict | None = None) -> str:
        name = self.vm_name(worker, attempt)
        self.g.instance_create(name, email=self.email, job=self.id, startup=startup or self._startup_file(), bucket=self.bucket,
                               max_run_s=self.max_run_s(), image=image or self.g.resolve_image())
        self.vms[name] = {"worker": worker, "attempt": attempt, "created": self.clock(), "alive": True, "billedS": 0.0}
        return name

    # -- while the PC renders --------------------------------------------------------------------------------------------
    def done_indices(self) -> dict[int, dict]:
        out = {}
        for name in self.gcs.list("done/"):
            m = re.match(r"done/(\d{4})\.json$", name)
            if m:
                try:
                    out[int(m.group(1))] = json.loads(self.gcs.get(name))
                except (ValueError, OSError):
                    pass
        return out

    def fetch_done(self) -> list[int]:
        """Download every chunk a worker finished and the PC has not got (md5 checked, renamed whole), call on_chunk for each."""
        got = []
        for i, rec in sorted(self.done_indices().items()):
            if self.present(i) or rec.get("by") == "pc":
                continue
            data = self.gcs.get(f"chunks/{i:04d}.mp4")
            if rec.get("md5") and hashlib.md5(data).hexdigest() != rec["md5"]:
                self.log(f"[cloud] chunk {i}: md5 differs from its done object; left for the PC")
                continue
            self.chunks_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.mp4(i).with_suffix(".cloud.tmp")
            tmp.write_bytes(data)
            tmp.replace(self.mp4(i))
            self.spend.spent(self.id, self.spent_usd(), self._egress_gb(add=len(data)))
            got.append(i)
            m = re.match(r"worker-(\d+)$", str(rec.get("by") or ""))
            if m:
                self.last_done[int(m.group(1))] = self.clock()
            if self.on_chunk:
                self.on_chunk(i, self.mp4(i))
        return got

    def _egress_gb(self, add: int = 0) -> float:
        with self._lock:
            self._bytes += add
            return self._bytes / 1e9

    def spent_usd(self) -> float:
        """VM hours so far at the Spot price x OVERHEAD, plus the egress beyond the month's free allowance."""
        now = self.clock()
        secs = sum(((v.get("diedAt") or now) - v["created"]) for v in self.vms.values())
        used = self.spend.month_egress_gb()
        gb = self._bytes / 1e9
        billable = max(0.0, used + gb - EGRESS_FREE_GB) - max(0.0, used - EGRESS_FREE_GB)
        return secs / 3600.0 * self.price * OVERHEAD + billable * EGRESS_USD_PER_GB

    def poll(self) -> dict:
        """One look: bring chunks home, see which VMs are alive, hold the cap. Returns the status for the progress line."""
        got = self.fetch_done() if not self.closed else []
        alive = {x.get("name"): x.get("status") for x in self.g.instances(self.id)} if not self.closed else {}
        dead = []
        for name, v in self.vms.items():
            if not v["alive"] or self.closed:
                continue
            if name not in alive or alive[name] in ("TERMINATED", "STOPPING", "SUSPENDED"):   # a preempted Spot VM is deleted
                v["alive"], v["diedAt"] = False, self.clock()
                dead.append(name)
        if not self.closed and not self.capped:
            dead += self.delete_stalled()
        spent = self.spent_usd()
        self.spend.spent(self.id, spent, self._egress_gb())
        if not self.capped and spent >= self.cap * 0.95:
            self.capped = True
            self.log(f"[cloud] spent ${spent:.2f} of the ${self.cap:.2f} cap: the workers are deleted, the PC finishes alone")
            self.stop_workers()
        status = {"cloudDone": sum(1 for i in self.cloud_chunks() if self.present(i)), "cloudTotal": len(self.cloud_chunks()),
                  "spentUsd": round(spent, 2), "capUsd": self.cap, "workersAlive": sum(1 for v in self.vms.values() if v["alive"]),
                  "newlyDead": dead, "capped": self.capped, "fetched": got}
        return status

    def replace_dead(self) -> list[str]:
        """One replacement a worker, if the cap and the allowance allow: a new VM (a new root request, debited first) that carries on
        from the dead one's lowest chunk that is not done (the worker skips every chunk with a done object)."""
        out = []
        if self.capped or self.closed:
            return out
        for name, v in list(self.vms.items()):
            if v["alive"] or v.get("replaced") or v["attempt"] >= 1:
                continue
            todo = [i for i in self.lists["workers"][v["worker"]] if not self.present(i)]
            if not todo or self.spent_usd() + self.price * OVERHEAD > self.cap:
                continue
            try:
                self.ledger.debit(1, "cloudrender", f"job {self.id}: replacement for {name}")
            except tiles3d.Refused:
                continue
            self.sessions += 1
            self.spend.update(self.id, sessions=self.sessions, rootRequests=self.sessions)
            v["replaced"] = True
            out.append(self._create_vm(v["worker"], v["attempt"] + 1))
        return out

    def chunk_s(self) -> float:
        """The expected time of one chunk on a worker (frames x its rate), the yardstick for 'no news from this worker'."""
        n = max(1, len(self.chunk_jobs))
        frames = sum(len(j.get("views") or ()) for j in self.chunk_jobs.values()) / n
        return frames * R_WORKER

    def stalled_workers(self) -> set[int]:
        """Workers with a VM running that has produced nothing for STALL_CHUNKS x the expected chunk time (counted from its setup, or from
        the worker's latest chunk)."""
        now, out = self.clock(), set()
        for w in range(self.workers):
            live = [v for v in self.vms.values() if v["worker"] == w and v["alive"]]
            if live:
                ref = max(max(v["created"] for v in live) + SETUP_S, self.last_done.get(w, 0.0))
                if now - ref > STALL_CHUNKS * self.chunk_s():
                    out.add(w)
        return out

    def gone_workers(self) -> set[int]:
        """Workers the PC should not wait for: none of its VMs is running (preempted, deleted at the cap, no replacement), or it is stalled."""
        out = self.stalled_workers()
        for w in range(self.workers):
            if not any(v["worker"] == w and v["alive"] for v in self.vms.values()):
                out.add(w)
        return out

    def delete_stalled(self) -> list[str]:
        """A stalled machine spends money for nothing: delete its VMs now, log why and record it in the spend ledger. A replacement
        follows only under the same rules as for a preemption (replace_dead: the cap, the allowance, one a worker)."""
        out = []
        for w in sorted(self.stalled_workers()):
            for name, v in self.vms.items():
                if v["worker"] != w or not v["alive"]:
                    continue
                idle_s = round(self.clock() - max(v["created"] + SETUP_S, self.last_done.get(w, 0.0)))
                why = f"stalled: no chunk for {idle_s} s (limit {round(STALL_CHUNKS * self.chunk_s())} s past setup)"
                try:
                    self.g.instance_delete(name)
                except Exception as e:  # noqa: BLE001 - it is still counted as gone; the cap and the VM's own limit bound it
                    self.log(f"[cloud] could not delete stalled {name}: {type(e).__name__}")
                v["alive"], v["diedAt"], v["stalled"] = False, self.clock(), True
                self.log(f"[cloud] {name} deleted, {why}")
                self.spend.note(self.id, "stalled", {"vm": name, "worker": w, "at": _iso(self.clock()), "idleS": idle_s})
                out.append(name)
        return out

    def peek_gone(self) -> int | None:
        """The LOWEST chunk, not done and not taken, of the lists of workers that are gone: the PC takes these in step with its own list so
        the finisher (which needs chunks in order) does not stall behind the first missing one."""
        gone = self.gone_workers()
        todo = [i for w in gone for i in self.lists["workers"][w] if not self.present(i) and i not in self.stolen]
        return min(todo) if todo else None

    def claim(self, index: int) -> None:
        self.stolen.add(index)

    def next_steal(self) -> int | None:
        """The chunk the PC takes once its own list is done: a gone worker's LOWEST missing chunk first, else the HIGHEST chunk of the
        live workers' lists that is not done (a live worker reaches it last, so the two meet in the middle)."""
        i = self.peek_gone()
        if i is None:
            todo = [c for c in self.cloud_chunks() if not self.present(c) and c not in self.stolen]
            i = max(todo) if todo else None
        if i is not None:
            self.stolen.add(i)
        return i

    def mark_done_by_pc(self, index: int) -> None:
        """The PC rendered this chunk itself: a done object says so, so a worker that has it later in its list skips it."""
        try:
            self.gcs.create_if_absent(f"done/{index:04d}.json", json.dumps({"by": "pc", "index": index}).encode())
        except Exception as e:  # noqa: BLE001 - at worst a worker renders it twice
            self.log(f"[cloud] could not mark chunk {index} done: {type(e).__name__}")

    # -- the end ---------------------------------------------------------------------------------------------------------
    def stop_workers(self) -> None:
        for name, v in self.vms.items():
            if v["alive"]:
                self.g.instance_delete(name)
                v["alive"], v["diedAt"] = False, self.clock()

    def close(self, reason: str = "done") -> dict:
        """Delete everything this job made (idempotent): VMs, bucket, bindings, account. Records the final spend."""
        if self.closed:
            return self.spend.job(self.id)
        self.closed = True
        errors = []
        for name in list(self.vms):
            try:
                self.g.instance_delete(name)
            except Exception as e:  # noqa: BLE001
                errors.append(f"vm {name}: {e}")
            self.vms[name]["alive"] = False
            self.vms[name].setdefault("diedAt", self.clock())
        for ok, fn, what in ((self.created["projectGrant"], lambda: self.g.project_revoke(QUOTA_PROJECT, self.email, "roles/serviceusage.serviceUsageConsumer"), "grant"),
                             (self.created["bucket"], lambda: self.g.bucket_delete(self.bucket), "bucket"),
                             (self.created["sa"], lambda: self.g.sa_delete(self.email), "account")):
            if ok:
                try:
                    fn()
                except Exception as e:  # noqa: BLE001
                    errors.append(f"{what}: {e}")
        spent = self.spent_usd() if self.started_at else 0.0
        self.spend.spent(self.id, spent, self._egress_gb())
        self.spend.update(self.id, state="closed", closedAt=_iso(self.clock()), closeReason=reason, **({"cleanupErrors": errors} if errors else {}))
        if errors:
            self.log(f"[cloud] cleanup problems (the sweep will retry): {errors}")
        return self.spend.job(self.id)


# --- the sweep: leftovers by label -----------------------------------------------------------------------------------------

def cleanup(gcloud: Gcloud | None = None, *, job: str | None = None, older_than_s: float | None = None, clock=time.time,
            log=print, dry_run: bool = False, spend: "SpendLedger | None" = None) -> list[str]:
    """Find what any job left behind (instances and buckets by the label vtour-job, accounts by the name vtour-w-, and their
    grants on the allowance's project) and delete it: one job, or every job older than older_than_s. Returns what it deleted."""
    g = gcloud or Gcloud()
    found: list[str] = []

    def wanted(jid: str, created: float | None) -> bool:
        if job and jid != job:
            return False
        if older_than_s is not None:
            age = job_age_s(jid, clock) if created is None else clock() - created
            return age is not None and age >= older_than_s
        return bool(job)

    def parse(ts: str | None) -> float | None:
        try:
            return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
        except (TypeError, ValueError):
            return None
    for vm in g.instances(job):
        jid = (vm.get("labels") or {}).get(LABEL, "")
        if wanted(jid, parse(vm.get("creationTimestamp"))):
            found.append(f"vm {vm['name']}")
            if not dry_run:
                g.instance_delete(vm["name"])
    for b in g.buckets():
        jid = (b.get("labels") or {}).get(LABEL, "")
        if wanted(jid, parse(b.get("creation_time") or b.get("timeCreated"))):
            found.append(f"bucket {b.get('name')}")
            if not dry_run:
                g.bucket_delete(b["name"])
    for sa in g.sa_list():
        jid = str(sa.get("email", "")).split("@")[0][len(SA_PREFIX):]
        if wanted(jid, None):
            found.append(f"account {sa['email']}")
            if not dry_run:
                g.project_revoke(QUOTA_PROJECT, sa["email"], "roles/serviceusage.serviceUsageConsumer")
                g.sa_delete(sa["email"])
    for m in g.project_members(QUOTA_PROJECT):   # a grant whose account is already gone (a deleted account leaves its member behind)
        email = m.split(":", 1)[-1]
        jid = email.split("@")[0][len(SA_PREFIX):]
        if wanted(jid, None) and not any(f.endswith(email) for f in found):
            found.append(f"grant {email}")
            if not dry_run:
                g.project_revoke(QUOTA_PROJECT, email, "roles/serviceusage.serviceUsageConsumer")
    for f in found:
        log(f"[cloud cleanup] {'would delete' if dry_run else 'deleted'} {f}")
    if not dry_run and (job or older_than_s is not None):
        # a job whose process was killed never closed its ledger record: once the sweep has removed what it made (nothing of it is
        # left now), the record is closed, its spend staying at the last figure written
        sp = spend or SpendLedger()
        for jid, rec in list((sp._read().get("jobs") or {}).items()):
            if rec.get("state") == "running" and wanted(jid, None):
                sp.update(jid, state="closed", closedAt=_iso(clock()), closeReason="swept (the run ended without closing)")
                log(f"[cloud cleanup] closed the ledger record of {jid}")
    return found


def factory_for(choice: dict | None, approved_usd: float, *, info: dict | None = None, log=print, make=None,
                clock=time.time, **job_kw):
    """The `cloud_factory` for cesium_render.render_csv, or (None, why) when this tour renders on the PC alone: nothing cloud unless the
    request records his choice (options.accelerate {workers, capUsd}) AND approvals.accelerateUsd covers the cap. The factory starts
    the job (debiting the allowance first); a refusal or a failed start leaves nothing behind and the render goes on locally."""
    if not isinstance(choice, dict) or not choice.get("workers"):
        return None, "not chosen"
    if not cloud_enabled():
        return None, "cloud rendering is off (JE_CLOUD_RENDER=0)"
    cap = float(choice.get("capUsd") or 0)
    if cap <= 0 or float(approved_usd or 0) + 1e-9 < cap:
        return None, f"the approval (${float(approved_usd or 0):.2f}) does not cover the cap (${cap:.2f})"
    info = info if info is not None else load_info()
    if not info or not info.get("quota"):
        return None, "the cloud quota and price have not been read"
    workers = min(int(choice["workers"]), int((info["quota"] or {}).get("gpus") or 0))
    price = float((info.get("price") or {}).get("usdPerHour") or PRICE_FALLBACK)
    if workers < 1:
        return None, "no GPU quota"

    def factory(*, chunk_jobs, chunks_dir, n_chunks, on_chunk=None):
        frames = sum(len(j["views"]) for j in chunk_jobs.values())
        est = estimate(frames, workers, price=price)
        if not est:
            log("cloud: no worker would gain on this film; the PC renders alone")
            return None
        job_id = new_job_id(clock)
        job = (make or CloudJob)(job_id, workers, cap, chunk_jobs, chunks_dir, n_chunks=n_chunks, cloud_share=est["cloudShare"],
                                 estimate_=est, price=price, on_chunk=on_chunk, clock=clock, log=log, **job_kw)
        try:
            job.start()
        except CloudRefused as e:
            log(f"cloud: refused, the PC renders alone ({e})")
            return None
        except Exception as e:  # noqa: BLE001 - start() has cleaned up; the film does not depend on the cloud
            log(f"cloud: could not start, the PC renders alone ({type(e).__name__}: {str(e)[:160]})")
            return None
        log(f"cloud: job {job_id}, {workers} worker(s), cap ${cap:.2f}, estimated ${est['usd']:.2f}, {len(job.cloud_chunks())} of {n_chunks} chunks")
        return job
    return factory, "chosen"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("estimate")
    e.add_argument("--frames", type=int, required=True)
    sub.add_parser("info").add_argument("--refresh", action="store_true")
    c = sub.add_parser("cleanup")
    c.add_argument("--job")
    c.add_argument("--older-than", type=float, help="hours")
    c.add_argument("--dry-run", action="store_true")
    sub.add_parser("status")
    a = ap.parse_args(argv)
    if a.cmd == "estimate":
        info = load_info() or {"quota": {"gpus": 1}, "price": {"usdPerHour": PRICE_FALLBACK, "source": PRICE_SOURCE}}
        print(json.dumps(review_fields(a.frames, info, cloud_on=True), indent=1))
    elif a.cmd == "info":
        print(json.dumps(refresh_info() if a.refresh else load_info(max_age_s=1e12) or {}, indent=1))
    elif a.cmd == "cleanup":
        if not a.job and a.older_than is None:
            ap.error("give --job or --older-than HOURS")
        found = cleanup(job=a.job, older_than_s=(a.older_than * 3600 if a.older_than is not None else None), dry_run=a.dry_run)
        print(json.dumps(found))
    else:
        doc = SpendLedger()._read()
        print(json.dumps({"jobs": doc["jobs"], "months": doc["months"]}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
