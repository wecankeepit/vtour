"""The PC runner behind the v-tour web app's "generate a tour" flow (docs/VTOUR-GENERATE.md).

    .venv\\Scripts\\python -m engine.tourd [--once] [--dry-run] [--hold] [--no-spend] [--poll-seconds N] [--tourgen-root DIR]

It polls Firestore (project your-project-id) over REST with the gcloud CLI's own login
(`gcloud auth print-access-token`, refreshed every 30 min, as engine/webupload.py), takes the
requests whose next step the PC owns, and writes `runners/pc` every 15 s.

- candidates_requested: geocode From/To (engine/tourroute.py), route (local GraphHopper inside
  Maryland, else FOSSGIS OSRM), candidate stops within the corridor (engine/tourstops.py), ranked
  against the prompt (engine/tourrank.py) -> candidates_ready.
- go_requested: estimate and stages -> estimating -> rendering; the free stages here (route through
  the chosen stops, stops, rail, narration), then engine.tourgen as a subprocess
  (`python -m engine.tourgen <job.json> --status <status.jsonl>`, from JE_TOURGEN_ROOT, default
  the worker2 worktree), its status lines mirrored into `stages`. Missing tourgen: the later stages
  are `blocked` with the reason, and the request is resumed when the runner restarts.
- awaiting_approval: resumed when `approvals` cover the estimate.
- cancel: honoured at the next stage boundary (status cancelled, later stages skipped).

Taking a request is a field-mask PATCH of `runner` (and status) with the document's updateTime
as a precondition, so two runners can never both take it. Every later write carries the
updateTime of the runner's own last write; a conflict means the web app changed the request
(a new prompt, cancel), and the runner re-reads it.

Request text is data: capped, never on a command line, never in a path (work directories are
named by the validated document id). --once polls once and handles what it finds; --dry-run reads
and plans but writes nothing to Firestore.

Polling (an empty query still bills one read): every --poll-seconds (default 2) while a request
was seen in the last 10 minutes, else every IDLE_POLL_S (5); requests in rendering,
awaiting_approval or estimating are checked every 30 s.

--hold runs the free stages and stops before tourgen (no Street View capture); --no-spend lets tourgen
run but passes it --no-spend (no paid stage; Street View under engine/budget.py's guard still runs).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHARED = Path(os.environ.get("JE_SHARED_ROOT") or ROOT)
WORK = SHARED / "data" / "tourd"
VERSION = "tourd/1"
PROJECT = "your-project-id"
DOCS = f"https://firestore.googleapis.com/v1/projects/{PROJECT}/databases/(default)/documents"
DEFAULT_TOURGEN_ROOT = Path(Path(__file__).resolve().parents[1])
HEARTBEAT_S = 15
HB_DEADLINE_S = 20     # a heartbeat call still running after this is left behind; the next beat goes on
HB_MAX_HUNG = 3        # at most this many hung heartbeat calls at once
RELAY_S = 5.0
POLL_STATUS_S = 1.0    # how often the status file is read while tourgen runs          # tourgen's status lines reach the request at most once per this
KEEPALIVE_S = 60.0     # and the request's runner.at is refreshed at least this often while tourgen runs
IDLE_POLL_S = 5
HOT_S = 600
SLOW_POLL_S = 30
STALE_S = 90
PC_STATUSES = ("candidates_requested", "go_requested", "review_requested", "resume_requested")
STOP_WAIT_S = 30.0          # a stopped tourgen (and its children) must be gone within this
CANCEL_CHECK_S = 5.0        # how often a running tourgen's request is read for a cancel
REVIEW_TIMEOUT_S = 900.0    # worker2's review estimate (a free metadata walk) may take this long
SPARSE_SPACING_M = 20.0     # the review stub's "sparse" Street View option
WATCH_STATUSES = ("estimating", "rendering", "awaiting_approval")
CANCEL_ONLY_STATUSES = ("review_ready",)   # nothing runs there; read (slow polls) only for a cancel
FLIGHT_STATUSES = ("waiting_for_flight",)  # one Go: the flight is queued; read (slow polls) for the film or a hold
DRONE_STOP_FACTOR = 1.3     # The owner, 2026-11-23: a hard stop at 1.3x the drone estimate
VIDEOS_CAP_USD = 2.0        # the stop videos' judging, per tour (engine/stopvideos.py SpendLedger)
GRADING_CAP_USD = 0.25      # the stop grading, per request (engine/graderank.py)
STAGES = [("route", "Route"), ("stops", "Stops"), ("rail", "Rail"), ("narration", "Narration"), ("videos", "Stop videos"),
          ("streetview", "Street View"), ("places", "Place labels"), ("clips", "Generated clips"), ("drone", "Drone film"),
          ("package", "Package"), ("upload", "Upload"), ("library", "Library")]
OWN_STAGES = ("route", "stops", "rail", "narration", "videos")
STAGE_STATES = {"pending", "running", "done", "blocked", "skipped", "error"}
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
STOP_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
# tourd's own folders in its work dir, not requests (their names pass ID_RE): the flight queue (flights/<request>.json)
# and the inset queue (engine/insetq.py, insets/<request>.json). --check lists requests only.
NOT_REQUEST_DIRS = frozenset({"flights", "insets"})
MAX_PROMPT, MAX_TEXT = 2000, 300
# Estimate constants (rough; tourgen's own estimate replaces them when it gives one).
PANO_SPACING_M = 10.0
CLIP_USD = 0.05            # Replicate fast Wan 2.2 step (gate 19: 118 clips for $5.90)
DRONE_HOURS = 1.0
AIRGPU_USD_PER_HOUR = float(os.environ.get("JE_AIRGPU_USD_PER_HOUR") or 1.0)  # placeholder rate
CAPTURE_S_PER_PANO = 8.0   # rough
EXPORT_S_PER_PANO = 3.0
CLIP_S = 40.0
VIA_OFF_M = {"walk": 40.0, "ride": 120.0}


def log(m: str) -> None:
    print(f"[tourd {time.strftime('%H:%M:%S')}] {m}", flush=True)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_iso(s) -> float | None:
    if not isinstance(s, str) or not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def stage_list(stages) -> list[dict] | None:
    """A request's stages in today's STAGES order: entries kept by key, a stage added since (videos,
    2026-11-17) inserted as pending. None when the list is not one of ours (then it starts afresh)."""
    if not isinstance(stages, list) or not stages:
        return None
    have = {x.get("key"): x for x in stages if isinstance(x, dict)}
    if not set(have) <= {k for k, _ in STAGES}:
        return None
    return [dict(have[k]) if k in have else {"key": k, "label": lab, "state": "pending", "detail": ""} for k, lab in STAGES]


def slugify(text: str, n: int = 60) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:n].strip("-") or "tour"


# --- titles and slugs ---------------------------------------------------------------------------

TITLE_CAP = 80
SLUG_CAP = 60
_HOUSE_NO = re.compile(r"^\d+[A-Za-z]?(?:[-/]\d+[A-Za-z]?)?$")


def _parts(text: str) -> list[str]:
    return [p.strip() for p in (text or "").split(",") if p.strip()]


def end_name(text: str, extra: int = 0) -> str:
    """The first part of an end's text: the place name the geocoder gave ("Corner Gym"), else house number
    and street ("100 Example Street"; a lone "100" is joined to the street after it). `extra` adds that many
    further parts (to tell two ends apart)."""
    ps = _parts(text)
    if not ps:
        return ""
    i, head = 1, ps[0]
    if _HOUSE_NO.match(head) and len(ps) > 1:
        i, head = 2, f"{head} {ps[1]}"
    return ", ".join([head] + ps[i:i + extra])


def cut_words(text: str, cap: int) -> str:
    """text in at most cap characters, cut at a word boundary with an ellipsis: never mid-word."""
    text = " ".join((text or "").split())
    if len(text) <= cap:
        return text
    cut = text[:max(1, cap - 1)]
    if " " in cut and not text[len(cut)].isspace():
        cut = cut[:cut.rfind(" ")]
    return cut.rstrip(" ,;:-") + "…"


def tour_title(frm: str, to: str, cap: int = TITLE_CAP, lang: str = "en") -> str:
    """"100 Example Street to Corner Gym": each end's first part, city, state and country dropped; when both
    ends would then read the same, the next parts are added until they differ. An end not in the viewer's
    script is transliterated ("Καρδαμύλη" -> "Kardamyli")."""
    from .placenames import fallback_name, needs_translation
    if needs_translation(frm or "", lang):
        frm = fallback_name(frm, lang) or frm
    if needs_translation(to or "", lang):
        to = fallback_name(to, lang) or to
    a, b = end_name(frm), end_name(to)
    extra = 0
    while a and a.lower() == b.lower() and extra < 4:
        extra += 1
        a2, b2 = end_name(frm, extra), end_name(to, extra)
        if (a2, b2) == (a, b):
            break
        a, b = a2, b2
    a, b = a or "Start", b or "End"
    if len(a) + len(b) + 4 > cap:
        room = cap - 4
        a = cut_words(a, max(room // 2, room - len(b)))
        b = cut_words(b, room - len(a))
    return f"{a} to {b}"


def tour_slug(title: str, rid: str, cap: int = SLUG_CAP) -> str:
    """The title's slug, cut at a hyphen to at most cap characters, plus the request-id suffix."""
    base = slugify(title, 200)
    if len(base) > cap:
        base = base[:cap]
        base = base[:base.rfind("-")] if "-" in base else base
    return (base.strip("-") or "tour") + "-" + slugify(rid, 8)


# --- one tourgen per request: the lock, process liveness ----------------------------------------

LOCK_NAME = "tourgen.lock"


def proc_created(pid: int) -> int | None:
    """The process's creation time (Windows FILETIME) while it runs, else None. The creation time tells a
    live tourgen from a later process that got the same pid."""
    if not isinstance(pid, int) or pid <= 0:
        return None
    if os.name != "nt":
        from . import procs
        return procs.created(pid)
    import ctypes
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        code = ctypes.c_ulong()
        if not k32.GetExitCodeProcess(h, ctypes.byref(code)) or code.value != 259:  # STILL_ACTIVE
            return None
        c, e, k, u = (ctypes.c_ulonglong() for _ in range(4))
        if not k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)):
            return 0
        return int(c.value)
    finally:
        k32.CloseHandle(h)


def read_lock(d: Path) -> dict | None:
    try:
        v = json.loads((d / LOCK_NAME).read_text(encoding="utf-8"))
        return v if isinstance(v, dict) else None
    except (OSError, ValueError):
        return None


def live_lock(d: Path) -> dict | None:
    """The lock of a tourgen still running for this request, else None (a stale lock is ignored)."""
    lk = read_lock(d)
    if not lk:
        return None
    created = proc_created(int(lk.get("pid") or 0))
    if created is None or (lk.get("created") not in (None, 0) and created not in (0, lk.get("created"))):
        return None
    return lk


def write_lock(d: Path, info: dict) -> None:
    tmp = d / (LOCK_NAME + ".tmp")
    tmp.write_text(json.dumps(info), encoding="utf-8")
    tmp.replace(d / LOCK_NAME)


def drop_lock(d: Path, pid: int) -> None:
    lk = read_lock(d)
    if lk and lk.get("pid") == pid:
        try:
            (d / LOCK_NAME).unlink()
        except OSError:
            pass


def scan_tourgen(jobfile: Path) -> list[int]:
    """pids of python processes running `engine.tourgen <jobfile>`: a run started by a tourd from before
    the lock existed. Windows asks CIM (~2 s), Linux and macOS `ps`; [] on any failure."""
    if os.name != "nt":
        from . import procs
        return sorted(pid for pid, _, cmd in procs.table() if "engine.tourgen" in cmd and str(jobfile) in cmd)
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
          "Where-Object { $_.CommandLine -like '*engine.tourgen*' } | Select-Object ProcessId, CommandLine | ConvertTo-Json")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=60)
        rows = json.loads(r.stdout or "[]")
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return []
    rows = rows if isinstance(rows, list) else [rows]
    want = str(jobfile).lower().replace("/", "\\")
    return sorted(int(x["ProcessId"]) for x in rows if want in str(x.get("CommandLine") or "").lower().replace("/", "\\"))


def kill_tree(pid: int) -> None:
    """Stop a process and every process it started, by its pid (never by a name pattern)."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True)
    else:
        from . import procs
        procs.kill_tree(pid)


def wait_gone(pid: int, created, wait_s: float = STOP_WAIT_S) -> bool:
    """True once that process (the one created at `created`) has exited."""
    end = time.monotonic() + wait_s
    while True:
        c = proc_created(pid)
        if c is None or (created not in (None, 0) and c not in (0, created)):
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(0.2)


def review_stub(route_m: float, n_stops: int, loads_month: int, stop_at: int, today=None) -> dict:
    """The review's numbers from tourd's own rough formulas, marked rough, until worker2's estimate (tourgen
    --review-only) answers. Shape: the review contract (docs/VTOUR-GENERATE.md)."""
    import datetime as dt
    today = today or dt.date.today()
    first_next = (today.replace(day=1) + dt.timedelta(days=32)).replace(day=1)
    free_left = max(0, stop_at - loads_month)

    def sv(key, spacing):
        panos = int(math.ceil(route_m / spacing)) + 1 + n_stops
        return {"key": key, "spacingM": spacing, "panos": panos, "newLoads": panos, "withinFree": panos <= free_left,
                "overUsd": 0.0}
    full, sparse = sv("full", PANO_SPACING_M), sv("sparse", SPARSE_SPACING_M)
    # Stops only, drone-led (the Ride default since 2026-11-21): about 5 panoramas a stop and the route's ends.
    stops_n = n_stops * 5 + 2
    stops = {"key": "stops", "spacingM": None, "panos": stops_n, "newLoads": stops_n, "withinFree": stops_n <= free_left,
             "overUsd": 0.0, "requiresDrone": True}
    clips = max(0, full["panos"] - 1)

    def minutes(panos, n_clips):
        return int(math.ceil((panos * (CAPTURE_S_PER_PANO + EXPORT_S_PER_PANO) + n_clips * CLIP_S) / 60))
    from . import cesium_render
    if cesium_render.drone_backend() == "cesium":
        drone_stub = {"flightMin": max(1, round(route_m / 15.0 / 60)), "usd": 0.0,
                      "ratePerHourUsd": 0.0, "backend": "cesium",
                      "note": "rough: local CesiumJS 3D Tiles render ($0 AirGPU)"}
    else:
        drone_stub = {"flightMin": max(1, round(route_m / 15.0 / 60)), "usd": round(DRONE_HOURS * AIRGPU_USD_PER_HOUR, 2),
                      "ratePerHourUsd": AIRGPU_USD_PER_HOUR, "note": "rough: a rented GPU hour, queued for the manager"}
    return {"routeM": round(route_m), "rough": True,
            "allowance": {"used": loads_month, "freeLeft": free_left, "stopAt": stop_at, "resetsOn": first_next.isoformat()},
            "streetview": [full, sparse, stops],
            "clips": {"count": clips, "usd": round(clips * CLIP_USD, 2), "onlyWith": "full"},
            "drone": drone_stub,
            "timeMin": {"full": minutes(full["panos"], 0), "sparse": minutes(sparse["panos"], 0), "stops": minutes(stops_n, 0),
                        "clips": int(math.ceil(clips * CLIP_S / 60))}}


class Adopted:
    """A tourgen this tourd did not start (an earlier tourd's child that outlived it): poll() like Popen."""

    def __init__(self, pid: int, created: int | None):
        self.pid, self.created, self.returncode = pid, created, None

    def poll(self):
        c = proc_created(self.pid)
        if c is not None and (not self.created or c in (0, self.created)):
            return None
        self.returncode = 0
        return 0


def status_lines(path: Path) -> list[dict]:
    out = []
    try:
        for ln in path.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(ln)
            except ValueError:
                continue
            if isinstance(rec, dict):
                out.append(rec)
    except OSError:
        pass
    return out


# --- Firestore values ---------------------------------------------------------------------------

class Timestamp(str):
    """An ISO 8601 UTC string sent as a Firestore timestampValue (onebrowser's expireAt, which its TTL policy reads)."""


def enc(v):
    if isinstance(v, Timestamp):
        return {"timestampValue": str(v)}
    if v is None:
        return {"nullValue": None}
    if isinstance(v, bool):
        return {"booleanValue": v}
    if isinstance(v, int):
        return {"integerValue": str(v)}
    if isinstance(v, float):
        if not math.isfinite(v):
            return {"nullValue": None}
        return {"doubleValue": v}
    if isinstance(v, str):
        return {"stringValue": v}
    if isinstance(v, dict):
        return {"mapValue": {"fields": {str(k): enc(x) for k, x in v.items()}}}
    if isinstance(v, (list, tuple)):
        if any(isinstance(x, (list, tuple)) for x in v):
            raise ValueError("Firestore arrays cannot hold arrays")
        return {"arrayValue": {"values": [enc(x) for x in v]}}
    raise TypeError(f"cannot store {type(v).__name__}")


def dec(v: dict):
    if "nullValue" in v:
        return None
    if "booleanValue" in v:
        return v["booleanValue"]
    if "integerValue" in v:
        return int(v["integerValue"])
    if "doubleValue" in v:
        return float(v["doubleValue"])
    if "stringValue" in v:
        return v["stringValue"]
    if "timestampValue" in v:
        return v["timestampValue"]
    if "mapValue" in v:
        return {k: dec(x) for k, x in (v["mapValue"].get("fields") or {}).items()}
    if "arrayValue" in v:
        return [dec(x) for x in (v["arrayValue"].get("values") or [])]
    if "geoPointValue" in v:
        return {"lat": v["geoPointValue"].get("latitude"), "lon": v["geoPointValue"].get("longitude")}
    return None


def from_doc(doc: dict) -> dict:
    """A Firestore REST document -> {id, updateTime, data}."""
    return {"id": doc["name"].rsplit("/", 1)[1], "name": doc["name"], "updateTime": doc.get("updateTime"),
            "data": {k: dec(v) for k, v in (doc.get("fields") or {}).items()}}


def gcloud_token(exe: str, timeout: float = 240) -> tuple[str, str, bool]:
    """`gcloud auth print-access-token` that cannot hang: gcloud is a .cmd that starts Python, and
    subprocess.run(shell=True) kills only cmd.exe on a timeout, then waits forever on the pipe the
    grandchild still holds. Here the whole tree is killed. Returns (token, error, ok)."""
    p = subprocess.Popen([exe, "auth", "print-access-token"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         shell=exe.lower().endswith(".cmd"),
                         creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
        else:
            p.kill()
        try:
            p.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        return "", f"timed out after {timeout:.0f} s (a loaded PC)", False
    out = (out or "").strip()
    return out, (err or "").strip()[:300], p.returncode == 0 and bool(out)


class Conflict(Exception):
    """The precondition failed: someone else wrote the document since we read it."""


class Firestore:
    """The few REST calls the runner needs, with the gcloud CLI's token."""

    def __init__(self, base: str = DOCS, timeout: float = 60):
        self.base = base
        self.timeout = timeout
        self._tok, self._at = None, 0.0
        self.reads = self.writes = 0

    def token(self) -> str:
        if not self._tok or time.time() - self._at > 1800:
            exe = shutil.which("gcloud") or shutil.which("gcloud.cmd") or "gcloud"
            out, err, ok = gcloud_token(exe)
            if ok:
                self._tok, self._at = out, time.time()
            elif self._tok and time.time() - self._at < 3300:  # gcloud tokens live 60 min: keep using it
                log(f"token refresh failed ({err}); the current one is still valid")
            else:
                raise RuntimeError(f"gcloud auth print-access-token failed: {err} (run: gcloud auth login)")
        return self._tok

    def _req(self, method: str, url: str, body=None, _retry: bool = True):
        data = json.dumps(body).encode() if body is not None else None
        rq = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": f"Bearer {self.token()}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(rq, timeout=self.timeout) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            text = e.read().decode("utf-8", "replace")
            if e.code in (400, 409, 412) and ("FAILED_PRECONDITION" in text or "ABORTED" in text):
                raise Conflict(text[:300]) from None
            if e.code == 401:
                # gcloud hands out its cached token until that expires, so the one fetched up to 30 min ago can
                # run out first (one failed poll an hour, 2026-11-12): fetch a new one and send the request again.
                self._tok = None
                if _retry:
                    return self._req(method, url, body, _retry=False)
            raise RuntimeError(f"Firestore {method} {e.code}: {text[:300]}") from None

    def get(self, path: str) -> dict | None:
        self.reads += 1
        try:
            return from_doc(self._req("GET", f"{self.base}/{path}"))
        except RuntimeError as e:
            if " 404:" in str(e):
                return None
            raise

    def patch(self, path: str, fields: dict, mask: list[str] | None = None, update_time: str | None = None,
              exists: bool | None = None) -> dict:
        """Write `fields` (plain values). mask: the top-level fields to replace (others untouched;
        a masked field absent from `fields` is deleted). update_time: precondition."""
        self.writes += 1
        q = [("updateMask.fieldPaths", m) for m in (mask or [])]
        if update_time:
            q.append(("currentDocument.updateTime", update_time))
        elif exists is not None:
            q.append(("currentDocument.exists", "true" if exists else "false"))
        url = f"{self.base}/{path}" + ("?" + urllib.parse.urlencode(q) if q else "")
        body = {"fields": {k: enc(v) for k, v in fields.items()}}
        return from_doc(self._req("PATCH", url, body))

    def batch_get(self, paths: list[str], fields: list[str]) -> dict[str, dict | None]:
        """Several documents in one call, only `fields` of each: {path: data, or None when there is none}."""
        if not paths:
            return {}
        root = self.base.split("/v1/", 1)[1]
        res = self._req("POST", f"{self.base}:batchGet",
                        {"documents": [f"{root}/{p}" for p in paths], "mask": {"fieldPaths": list(fields)}})
        self.reads += len(paths)
        out: dict[str, dict | None] = {p: None for p in paths}
        for r in res if isinstance(res, list) else []:
            if r.get("found"):
                d = from_doc(r["found"])
                out[d["name"].split("/documents/", 1)[1]] = d["data"]
        return out

    def query(self, collection: str, statuses: tuple[str, ...]) -> list[dict]:
        self.reads += 1
        parent, _, coll = (self.base + "/" + collection).rpartition("/")
        body = {"structuredQuery": {"from": [{"collectionId": coll}], "where": {"fieldFilter": {
            "field": {"fieldPath": "status"}, "op": "IN",
            "value": {"arrayValue": {"values": [{"stringValue": s} for s in statuses]}}}}, "limit": 50}}
        res = self._req("POST", f"{parent}:runQuery", body)
        out = [from_doc(r["document"]) for r in res if r.get("document")]
        self.reads += max(0, len(out) - 1)
        return out


# --- request validation -------------------------------------------------------------------------

class BadRequest(ValueError):
    pass


def _num(v, lo, hi, name):
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
        raise BadRequest(f"{name} must be a number from {lo} to {hi}")
    return float(v)


def _end(v, name) -> dict:
    if not isinstance(v, dict):
        raise BadRequest(f"{name} is missing")
    text = v.get("text") if isinstance(v.get("text"), str) else ""
    out = {"text": text[:MAX_TEXT], "lat": _num(v.get("lat"), -90, 90, f"{name}.lat"),
           "lon": _num(v.get("lon"), -180, 180, f"{name}.lon")}
    if (out["lat"] is None) != (out["lon"] is None):
        raise BadRequest(f"{name} needs both lat and lon")
    if not out["text"].strip() and out["lat"] is None:
        raise BadRequest(f"{name} needs a place name or a point")
    return out


LANG_RE = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{1,8}){0,3}$")


def clean(d: dict) -> dict:
    """The request's inputs, typed, capped and range-checked."""
    mode = d.get("mode")
    if mode not in ("walk", "ride"):
        raise BadRequest("mode must be walk or ride")
    sc = d.get("stopCount", 5)
    if isinstance(sc, float) and sc.is_integer():
        sc = int(sc)
    if isinstance(sc, bool) or not isinstance(sc, int) or not 0 <= sc <= 12:
        raise BadRequest("stopCount must be a whole number from 0 to 12")
    prompt = d.get("prompt") if isinstance(d.get("prompt"), str) else ""
    sel = d.get("selectedStopIds") or []
    if not isinstance(sel, list) or len(sel) > 50 or not all(isinstance(x, str) and STOP_ID_RE.match(x) for x in sel):
        raise BadRequest("selectedStopIds must be up to 50 candidate ids")
    ap = d.get("approvals") if isinstance(d.get("approvals"), dict) else {}
    approvals = {k: _num(ap.get(k), 0, 1000, f"approvals.{k}") for k in ("clipsUsd", "droneUsd", "accelerateUsd") if ap.get(k) is not None}
    skip = d.get("skipStages") or []
    if not isinstance(skip, list) or not all(x in ("clips", "drone") for x in skip):
        raise BadRequest("skipStages may only name clips and drone")
    approval = None
    raw_ap = d.get("approval")
    if raw_ap is not None:  # one Go approves the whole tour (the owner, 2026-11-23)
        if not isinstance(raw_ap, dict):
            raise BadRequest("approval must be an object")
        approval = {k: _num(raw_ap.get(k), 0, 1000, f"approval.{k}") or 0.0
                    for k in ("droneUsd", "droneStopUsd", "clipsUsd", "totalUsd")}
        if approval["droneStopUsd"] < approval["droneUsd"]:
            approval["droneStopUsd"] = round(approval["droneUsd"] * DRONE_STOP_FACTOR, 2)
        rem = raw_ap.get("removedStopIds") or []
        if not isinstance(rem, list) or not all(isinstance(x, str) and STOP_ID_RE.match(x) for x in rem):
            raise BadRequest("approval.removedStopIds must be candidate ids")
        approval["removedStopIds"] = rem
        approval["at"] = str(raw_ap.get("at") or "")[:40]
        sel = [x for x in sel if x not in rem]
        # What tourgen sees: the drone up to its hard stop (an estimate that moves within it never blocks), the
        # clips up to what he opted into.
        approvals = {**approvals, "droneUsd": max(float(approvals.get("droneUsd") or 0), approval["droneStopUsd"]),
                     "clipsUsd": max(float(approvals.get("clipsUsd") or 0), approval["clipsUsd"])}
    opts = d.get("options")
    options = None
    # No options: a request (or job) from before options existed, a full tour, as it was made. A Ride is drone-led by
    # default since 2026-11-21, but the app states that in the options of every new Go (the review screen's
    # preselection, and Go without a review), so an older Ride resumed or re-run keeps what it was rendered as.
    if opts is not None:  # chosen on the review screen
        if not isinstance(opts, dict):
            raise BadRequest("options must be an object")
        sv = opts.get("streetview", "full")
        if sv not in ("full", "sparse", "stops"):
            raise BadRequest("options.streetview must be full, sparse or stops")
        for k in ("clips", "drone"):
            if k in opts and not isinstance(opts[k], bool):
                raise BadRequest(f"options.{k} must be true or false")
        # "stops": panoramas only at the stops, the drone film carries the tour between them (drone-led).
        # Clips are an explicit opt-in under one Go: off unless the approval covers them.
        clips_default = sv == "full" and approval is None
        options = {"streetview": sv, "clips": opts.get("clips", clips_default), "drone": opts.get("drone", True)}
        if approval is not None and approval["clipsUsd"] <= 0:
            options["clips"] = False
        if sv == "stops" and options["drone"] is not True:
            raise BadRequest("A drone-led tour needs the drone film")
        if sv != "full" and options["clips"]:
            raise BadRequest("Clips need full Street View: turn clips off for a sparse or drone-led tour")
        if opts.get("droneCruiseMps") is not None:  # the drone film's cruise speed (engine/timeline.drone_clock)
            options["droneCruiseMps"] = _num(opts.get("droneCruiseMps"), 3, 25, "options.droneCruiseMps")
        acc = opts.get("accelerate")
        if acc is not None:   # his choice to rent Google Cloud Spot GPUs for this tour's film (engine/cloudrender.py); absent = local, free
            if not isinstance(acc, dict):
                raise BadRequest("options.accelerate must be an object")
            w = acc.get("workers")
            if isinstance(w, bool) or not isinstance(w, int) or not 1 <= w <= 4:
                raise BadRequest("options.accelerate.workers must be a whole number from 1 to 4")
            cap = _num(acc.get("capUsd"), 0.01, 100, "options.accelerate.capUsd")
            if cap is None:
                raise BadRequest("options.accelerate.capUsd is missing")
            options["accelerate"] = {"workers": w, "capUsd": round(cap, 2)}
    lang = d.get("lang")
    if lang is None or lang == "":
        lang = "en"  # the viewer's language; the app sends its setting, an older app sends none
    if not isinstance(lang, str) or not LANG_RE.match(lang):
        raise BadRequest("lang must be a BCP 47 language code such as en or en-US")
    # the area-first alternative the requester chose (docs/VTOUR-GENERATE.md): recorded only, never refused
    alt_key = d.get("selectedAlternative") if isinstance(d.get("selectedAlternative"), str) else None
    alt_key = alt_key if alt_key and STOP_ID_RE.match(alt_key) else None
    asked = d.get("ranker")
    asked = asked[:40] if isinstance(asked, str) else None
    ranker = asked if asked in REQUEST_RANKERS else None   # never "decisions" from a request
    return {"ranker": ranker, "rankerAsked": asked,
            "from": _end(d.get("from"), "from"), "to": _end(d.get("to"), "to"), "mode": mode,
            "prompt": prompt[:MAX_PROMPT], "stopCount": sc, "selectedStopIds": sel, "approvals": approvals,
            "skipStages": sorted(set(skip)), "cancel": d.get("cancel") is True, "options": options, "lang": lang,
            "approval": approval, "selectedAlternative": alt_key}


# --- estimate -----------------------------------------------------------------------------------

def estimate(length_m: float, n_stops: int, loads_month: int, stop_at: int) -> dict:
    panos = int(math.ceil(length_m / PANO_SPACING_M)) + 1 + n_stops
    clips = max(0, panos - 1)
    left = max(0, stop_at - loads_month)
    minutes = (panos * (CAPTURE_S_PER_PANO + EXPORT_S_PER_PANO) + clips * CLIP_S) / 60
    from . import cesium_render
    cesium_mode = cesium_render.drone_backend() == "cesium"
    drone_usd = 0.0 if cesium_mode else round(DRONE_HOURS * AIRGPU_USD_PER_HOUR, 2)
    drone_note = ("drone: local CesiumJS 3D Tiles render ($0 AirGPU)" if cesium_mode
                  else f"drone: about {DRONE_HOURS:g} h of AirGPU at ${AIRGPU_USD_PER_HOUR:.2f}/h (placeholder rate), flown by the manager")
    notes = [f"panoramas about one every {PANO_SPACING_M:.0f} m plus a dwell per stop; loads are an upper bound "
             "(panoramas already captured are free, the free metadata walk refines it)",
             f"clips at about ${CLIP_USD:.2f} each (Replicate)",
             drone_note]
    if panos > left:
        notes.append(f"Street View would need {panos} loads with {left} left this month: that stage will be blocked")
    return {"panos": panos, "streetViewLoads": panos, "loadsLeftThisMonth": left, "clips": clips,
            "clipsUsd": round(clips * CLIP_USD, 2), "droneUsd": drone_usd,
            "minutes": int(math.ceil(minutes)), "notes": notes}


def path_s(path: dict, lat: float, lon: float) -> float:
    """Metres along a route path to its vertex nearest the point."""
    from .geo import haversine_m
    cs = path["points"]["coordinates"]
    best, s, at = 1e18, 0.0, 0.0
    for i, c in enumerate(cs):
        if i:
            p0 = cs[i - 1]
            s += haversine_m(p0[1], p0[0], c[1], c[0])
        d = haversine_m(lat, lon, c[1], c[0])
        if d < best:
            best, at = d, s
    return at


def chosen_alternative(data: dict, req: dict) -> dict | None:
    """The area-first alternative the requester took unchanged: selectedAlternative names one of the document's
    alternatives and selectedStopIds is exactly its stops (docs/VTOUR-GENERATE.md, contract 1.1). None when the
    requester changed stops by hand, or the request has no alternatives (the corridor)."""
    key, ids = req.get("selectedAlternative"), req.get("selectedStopIds") or []
    if not key or not ids or len(set(ids)) != len(ids):
        return None
    alt = next((a for a in data.get("alternatives") or [] if isinstance(a, dict) and a.get("key") == key), None)
    stops = (alt or {}).get("stops")
    if not isinstance(stops, list) or len(stops) != len(ids) or set(stops) != set(ids):
        return None
    return alt


def chosen_order(data: dict, req: dict) -> bool:
    return chosen_alternative(data, req) is not None


def ordered_stops(data: dict, req: dict, cands: dict) -> list[dict]:
    """The ticked stops in visiting order: an alternative taken unchanged in its own order (the chooser's drive
    order, which the requester approved: the by-s order differs in every multi-stop case worker2 measured, by up to
    4 minutes); a hand-changed set by s along the direct route, as before."""
    alt = chosen_alternative(data, req)
    if alt is not None:
        return [cands[i] for i in alt["stops"]]
    return sorted((cands[i] for i in req["selectedStopIds"]), key=lambda c: float(c.get("s") or 0))


def review_stops(stops: list[dict], go: dict) -> list[dict]:
    """The review's stops list: what the wizard shows for each, with s along the built route (at the standing
    point when the route was built to reach it)."""
    from . import stopreach
    by = {x["id"]: x for x in go.get("stops") or []}
    out = []
    for c in stops:
        r = by.get(c["id"]) or {}
        la, lo = r.get("standLat", c.get("lat")), r.get("standLon", c.get("lon"))
        out.append({"id": c["id"], "title": c.get("title"),
                    **({"titleOriginal": c["titleOriginal"]} if c.get("titleOriginal") else {}),
                    "kind": c.get("kind"), "why": c.get("why"), "where": stopreach.where(r) if r else None,
                    "offRouteM": c.get("offRouteM"), "reachM": r.get("reachM"), "approach": r.get("approach"),
                    "s": round(path_s(go["path"], float(la), float(lo)), 1) if la is not None and go.get("path") else None})
    return out


def review_plan(review: dict, grading_spent: float, inset: dict | None = None) -> dict:
    """The review's plan: each paid step with its amount or cap, the drone's 1.3x hard stop, and the totals per
    Street View layout (drone + Street View over the free pools + the videos' cap + the grading already spent;
    fullWithClips adds the clips). inset: the dense Street View inset of a drone-led tour (insetq.plan: free pools
    only, so in no total)."""
    dr = review.get("drone") or {}
    drone_usd = round(float(dr.get("usd") or 0), 2)
    sv = [{k: x.get(k) for k in ("key", "newLoads", "withinFree", "overUsd")} for x in review.get("streetview") or []]
    clips = review.get("clips") or {}
    base = drone_usd + VIDEOS_CAP_USD + round(grading_spent, 4)
    full_loads = next((x.get("newLoads") for x in sv if x.get("key") == "full"), None)  # clips imply the full layout
    totals = {x["key"]: round(base + float(x.get("overUsd") or 0), 2) for x in sv if x.get("key")}
    if "full" in totals:
        totals["fullWithClips"] = round(totals["full"] + float(clips.get("usd") or 0), 2)
    return {"drone": {"usd": drone_usd, "stopUsd": round(drone_usd * DRONE_STOP_FACTOR, 2), "flightMin": dr.get("flightMin")},
            "streetview": sv, "videos": {"capUsd": VIDEOS_CAP_USD},
            "grading": {"spentUsd": round(grading_spent, 4), "capUsd": GRADING_CAP_USD},
            "clips": {"usd": clips.get("usd"), "count": clips.get("count"), "onlyWith": clips.get("onlyWith") or ["full"],
                      **({"note": f"needs full Street View along the route: {full_loads} loads"} if full_loads is not None else {})},
            **({"inset": {**inset, "onlyWith": ["stops"]}} if inset else {}),
            "totalUsd": totals}


def approvals_cover(est: dict, approvals: dict, stage: str, need: float | None = None) -> bool:
    """need: the stage's needUsd from tourgen (for clips the total the approval must cover: spent so far plus
    to go) when it gave one; else the estimate's amount."""
    key = {"clips": "clipsUsd", "drone": "droneUsd"}[stage]
    need = float(est.get(key) or 0) if need is None else float(need)
    return need <= 0 or float(approvals.get(key) or 0) >= need - 1e-9


def stage_need(stages, key: str) -> float | None:
    """A paid stage's needUsd (tourgen's amount for its approval), or None."""
    s = next((x for x in stages or [] if isinstance(x, dict) and x.get("key") == key), None)
    v = (s or {}).get("needUsd")
    return float(v) if isinstance(v, (int, float)) and math.isfinite(v) else None


def tourgen_estimate(recs: list[dict]) -> dict | None:
    """The newest estimate tourgen gave in a status file, or None. It replaces tourd's rough one entirely."""
    rec = next((r for r in reversed(recs) if r.get("key") == "estimate" and isinstance(r.get("estimate"), dict)), None)
    return {k: v for k, v in rec["estimate"].items() if k != "rough"} if rec else None


# --- the runner ---------------------------------------------------------------------------------

class Superseded(Exception):
    """The web app changed the request under us (new prompt, cancel): drop this pass."""
    abort = True   # tourstops.gather re-raises it instead of counting a source as failed


class Cancelled(Exception):
    abort = True


class StageError(RuntimeError):
    def __init__(self, stage: str, message: str):
        super().__init__(message)
        self.stage = stage


class Job:
    """One request being worked: tracks the updateTime of our own last write."""

    def __init__(self, runner: "Runner", doc: dict):
        self.r, self.id, self.ut, self.data = runner, doc["id"], doc["updateTime"], doc["data"]

    @property
    def path(self) -> str:
        return f"tourRequests/{self.id}"

    def write(self, fields: dict, keys_that_matter=()) -> None:
        """PATCH fields (plus runner) with our last updateTime. On a conflict, re-read: cancel ->
        Cancelled; a changed input in keys_that_matter -> Superseded; else retry once."""
        fields = {**fields, "runner": self.r.runner_field()}
        for attempt in range(3):
            if self.r.dry_run:
                self.data.update(fields)
                return
            try:
                doc = self.r.fs.patch(self.path, fields, mask=list(fields), update_time=self.ut)
                self.ut, self.data = doc["updateTime"], doc["data"]
                return
            except Conflict:
                cur = self.r.fs.get(self.path)
                if cur is None:
                    raise Superseded("the request was deleted") from None
                if cur["data"].get("cancel") is True and fields.get("status") != "cancelled":
                    self.ut, self.data = cur["updateTime"], cur["data"]
                    raise Cancelled() from None
                if any(cur["data"].get(k) != self.data.get(k) for k in keys_that_matter):
                    raise Superseded("the request changed") from None
                self.ut, self.data = cur["updateTime"], cur["data"]
        raise Superseded("kept conflicting")

    def check_cancel(self) -> None:
        if self.r.dry_run:
            return
        cur = self.r.fs.get(self.path)
        if cur is None:
            raise Superseded("the request was deleted")
        if cur["data"].get("cancel") is True:
            self.ut, self.data = cur["updateTime"], cur["data"]
            raise Cancelled()


CAND_KEYS = ("from", "to", "mode", "prompt", "stopCount", "ranker", "status")
REVIEW_KEYS = ("selectedStopIds", "status")
REQUEST_RANKERS = ("grades", "minilm")   # what a request may ask for; anything else means the runner's default
GO_KEYS = ("selectedStopIds", "status")


class Runner:
    def __init__(self, fs, host: str | None = None, dry_run: bool = False, tourgen_root: Path | None = None,
                 work: Path = WORK, sources=None, ranker=None, router=None, rail_fn=None, narr_fn=None,
                 budget_fn=None, clock=time.time, no_spend: bool = False, hold: bool = False, hb_fs=None,
                 shared: Path = SHARED, scan_fn=None, upload_fn=None, videos_fn=None, seed_mode: str | None = None):
        self.fs, self.dry_run = fs, dry_run
        self.seed_mode = seed_mode  # None: read seedrequest.seed_mode() ("area" default, JE_SEED_MODE=corridor fallback)
        self.hb_fs = hb_fs          # the heartbeat's own client: a slow request write never holds it up
        self.shared = Path(shared)  # rails/, data/packages, data/web (the retitle)
        self.scan_fn = scan_fn or scan_tourgen
        self.upload_fn = upload_fn
        self.videos_fn = videos_fn  # (stops, slug, no_spend=) -> (state, detail); default stopvideos.run_stage
        self.review_fn = None       # tests: (job, req, stops, go) -> review; default review_estimate (tourgen or stub)
        self.video_source_fn = None  # tests: () -> bool; default stopvideos.source_configured
        self.captions_fn = None  # tests: (ids, data, progress=, cancelled=) -> refresh result; default captions.refresh
        self.poll_failures = 0   # in a row; the loop backs off on them (poll_backoff)
        self.kill_fn = None         # tests: stop a pid's process tree; default kill_tree
        self.host = host or socket.gethostname()
        self.tourgen_root = Path(tourgen_root or os.environ.get("JE_TOURGEN_ROOT") or DEFAULT_TOURGEN_ROOT)
        self.work, self.sources, self.ranker = work, sources, ranker
        self.router = router            # (points, mode) -> (path, engine); default tourroute.route
        self.rail_fn = rail_fn          # (job_dir, inputs) -> rail path; default subprocess
        self.narr_fn = narr_fn          # (stops, dir) -> list of {stopId, wav, seconds}
        self.budget_fn = budget_fn
        self.clock = clock
        self.hold = hold              # run the free stages here, never start tourgen (no Street View capture)
        self.no_spend = no_spend      # passed to tourgen: never a paid stage (Street View under the budget guard still runs)
        self.busy: str | None = None
        self.attempted: set[str] = set()   # rendering requests resumed once this run
        self.last_seen = 0.0
        self.stats = {"graphhopper": False, "overpass": False}
        self.proc: subprocess.Popen | None = None
        self.places_fn = None      # tests: (slug, req) -> the ambient doc; default engine.ambient.build
        self.inset_job: dict | None = None   # the inset capture or republish running (engine/insetq.py)
        self.inset_next_try = 0.0
        self.inset_cmd_fn = None   # tests: (kind, entry, arg) -> argv; default python -m engine.insetcapture / republish
        self.pools_fn = None       # tests: () -> svpools.allowance()
        self.free_gb_fn = None     # tests: () -> free RAM in GB
        self.disk_free_fn = None   # tests: () -> free GB on the data drive (self.shared's)
        self.inset_disk_said = False
        self.cpu_busy_fn = None    # tests: () -> whether a live job holds data/locks/cpu.lock
        self.seed_fn = None        # tests: the area-first pipeline (seedstage.seed's signature); default the real one
        self.seed_choose_fn = None  # tests: (seed output) -> the chooser's output; default routechoose.choose_for_request
        self.seed_upload_fn = None  # tests: ({name: path}) -> {name: bucket object}; default the private bucket

    # -- heartbeat
    def runner_field(self) -> dict:
        return {"host": self.host, "version": VERSION, "at": now_iso()}

    PORTS_EVERY_S = 60.0  # a closed port costs its full 0.5 s connect timeout: not on every beat

    def heartbeat(self) -> None:
        from . import tourroute
        if self.clock() - getattr(self, "_ports_at", -1e9) >= self.PORTS_EVERY_S:
            self.stats = {"graphhopper": tourroute.port_open(8989), "overpass": tourroute.port_open(12345)}
            self._ports_at = self.clock()
        doc = {**self.runner_field(), **self.stats}
        if self.busy:
            doc["busyWith"] = self.busy
        self.beats = getattr(self, "beats", 0) + 1
        self.alive_file(doc)
        if not self.dry_run:
            (self.hb_fs or self.fs).patch("runners/pc", doc)

    def alive_file(self, doc: dict) -> None:
        """data/tourd/heartbeat.json, rewritten every beat whether Firestore answers or not: when the runner is
        found stopped, this says when it stopped (runners/pc is overwritten by the next runner)."""
        try:
            self.work.mkdir(parents=True, exist_ok=True)
            tmp = self.work / "heartbeat.json.tmp"
            tmp.write_text(json.dumps({"at": now_iso(), "pid": os.getpid(), "beats": self.beats,
                                       "pollFailures": getattr(self, "poll_failures", 0), "busyWith": doc.get("busyWith")}),
                           encoding="utf-8")
            tmp.replace(self.work / "heartbeat.json")
        except OSError:
            pass

    # -- polling
    def claimable(self, doc: dict) -> bool:
        if not ID_RE.match(doc["id"]):
            return False
        r = doc["data"].get("runner") or {}
        at = parse_iso(r.get("at"))
        if not r or r.get("host") == self.host or at is None:
            return True
        if self.clock() - at > STALE_S:
            return True
        upd = parse_iso(doc["data"].get("updatedAt"))
        return upd is not None and upd > at

    def take(self, doc: dict, status: str | None = None) -> Job | None:
        """The precondition PATCH that claims a request. None if someone else got there first."""
        job = Job(self, doc)
        fields = {"runner": self.runner_field()}
        if status:
            fields["status"] = status
        if self.dry_run:
            return job
        try:
            new = self.fs.patch(job.path, fields, mask=list(fields), update_time=doc["updateTime"])
        except Conflict:
            log(f"{doc['id']}: another writer got there first")
            return None
        job.ut, job.data = new["updateTime"], new["data"]
        return job

    def poll_once(self, slow: bool = True) -> int:
        n = 0
        docs = self.fs.query("tourRequests", PC_STATUSES)
        if slow:
            docs += self.fs.query("tourRequests", WATCH_STATUSES)
            docs += [x for x in self.fs.query("tourRequests", CANCEL_ONLY_STATUSES) if x["data"].get("cancel") is True]
            docs += self.fs.query("tourRequests", FLIGHT_STATUSES)
        for doc in sorted(docs, key=lambda d: d["data"].get("updatedAt") or ""):
            st = doc["data"].get("status")
            if st in PC_STATUSES or st in WATCH_STATUSES:
                self.last_seen = self.clock()
            if not ID_RE.match(doc["id"]):
                continue
            try:
                n += self.handle(doc)
            except Exception as e:  # one bad request (or a network hiccup) must not stop the runner
                log(f"{doc['id']}: {type(e).__name__}: {e}")
        return n

    def handle(self, doc: dict) -> int:
        d = doc["data"]
        st = d.get("status")
        if d.get("cancel") is True and st not in ("done", "error", "cancelled", "draft", "candidates_ready",
                                                   "resume_requested"):
            job = self.take(doc)
            if job:
                self._cancel(job)
            return 1
        if st == "candidates_requested" and self.claimable(doc):
            job = self.take(doc)
            if job:
                self.run_candidates(job)
                return 1
        elif st == "go_requested" and self.claimable(doc):
            job = self.take(doc, "estimating")
            if job:
                self.run_go(job)
                return 1
        elif st == "review_requested" and self.claimable(doc):
            job = self.take(doc)
            if job:
                self.run_review(job)
                return 1
        elif st == "resume_requested" and self.claimable(doc):
            job = self.take(doc)
            if job:
                self.run_resume(job)
                return 1
        elif st == "awaiting_approval":
            est = d.get("estimate") or {}
            try:
                cd = clean(d)
                ap, skip = cd["approvals"], cd["skipStages"]
                if (cd.get("options") or {}).get("streetview") == "stops":
                    skip = [k for k in skip if k != "drone"]  # a drone-led tour cannot go without its film
            except BadRequest:
                return 0
            waiting = [s["key"] for s in d.get("stages") or [] if s.get("key") in ("clips", "drone")
                       and s.get("state") in ("pending", "blocked") and s.get("detail", "").startswith("waiting for approval")]
            # "Continue without" (skipStages) answers a paid stage as much as Approve does.
            if waiting and all(k in skip or approvals_cover(est, ap, k, stage_need(d.get("stages"), k)) for k in waiting):
                job = self.take(doc, "rendering")
                if job:
                    self.run_go(job, resume=True)
                    return 1
        elif st == "waiting_for_flight":
            return self.check_flight(doc)
        elif st in ("rendering", "estimating") and doc["id"] not in self.attempted:
            r = d.get("runner") or {}
            at = parse_iso(r.get("at"))
            if r.get("host") in (None, self.host) or at is None or self.clock() - at > STALE_S:
                self.attempted.add(doc["id"])
                job = self.take(doc, "rendering")
                if job:
                    self.run_go(job, resume=True)
                    return 1
        return 0

    def check_flight(self, doc: dict) -> int:
        """A queued flight: the film in the journey folder (tour-drone.json, the manager's handoff) finishes the
        tour with no one in the loop (package, upload, library); the manager's hold in the flight file holds it."""
        rid = doc["id"]
        try:
            fl = json.loads(self.flight_path(rid).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            fl = {}
        if fl.get("state") == "held":
            reason = str(fl.get("reason") or "the drone flight is held")[:300]
            job = self.take(doc)
            if job:
                job.write({"status": "held", "held": {"reason": reason}})
                log(f"{rid}: held by the flight queue: {reason}")
            return 1
        slug = fl.get("slug") or self.known_slug(rid)
        if slug and (self.shared / "data" / "journeys" / slug / "tour-drone.json").exists():
            job = self.take(doc, "rendering")
            if job:
                log(f"{rid}: the drone film is in; finishing the tour")
                self.run_go(job, resume=True)
            return 1
        return 0

    def _error(self, doc: dict, stage: str, message: str) -> None:
        if self.dry_run:
            return
        try:
            self.fs.patch(f"tourRequests/{doc['id']}", {"status": "error", "error": {"stage": stage, "message": message[:500]},
                                                       "runner": self.runner_field()}, mask=["status", "error", "runner"])
        except Exception as e:
            log(f"could not write the error: {e}")

    def stop_tourgen(self, rid: str) -> dict | None:
        """Stop a tourgen running for this request, and its children: by the pid in its lock (or, for a run from
        before the lock, the pid found running its job file), never by a name pattern. Waits until it has gone,
        then removes the lock. Returns the lock it stopped, None when none ran; raises when it would not stop.
        A clip step it was in leaves its prediction recorded (wan_fast_replicate writes run.json at creation), so a
        resume adopts it rather than buying it again."""
        lk = self.running_tourgen(rid)
        if not lk:
            return None
        pid = int(lk["pid"])
        (self.kill_fn or kill_tree)(pid)
        if not wait_gone(pid, lk.get("created"), STOP_WAIT_S):
            raise RuntimeError(f"tourgen pid {pid} did not stop within {STOP_WAIT_S:.0f} s")
        drop_lock(self.work / rid, pid)
        log(f"{rid}: stopped tourgen pid {pid}")
        return lk

    def _cancel(self, job: Job) -> None:
        try:
            self.stop_tourgen(job.id)   # first: never "cancelled" while its tourgen still runs
        except Exception as e:
            log(f"{job.id}: cancel waits: {e}")  # the cancel flag stays; the next poll tries again
            return
        stages = job.data.get("stages") or []
        for s in stages:
            if s.get("state") in ("pending", "running", "blocked"):
                s.update(state="skipped", detail="cancelled")
        fields = {"status": "cancelled"}
        if stages:
            fields["stages"] = stages
        try:
            job.write(fields)
        except Cancelled:
            job.write(fields)
        log(f"{job.id}: cancelled")

    # -- candidates
    def run_candidates(self, job: Job) -> None:
        from . import tourroute, tourstops
        t0 = self.clock()
        self.busy = job.id
        try:
            req = clean(job.data)
        except BadRequest as e:
            job.write({"status": "error", "error": {"stage": "candidates", "message": str(e)}})
            self.busy = None
            return
        log(f"{job.id}: candidates ({req['mode']}, prompt {len(req['prompt'])} chars)")
        timing = {}
        try:
            a, b = tourroute.resolve(req["from"], req["to"])
            timing["geocodeS"] = round(self.clock() - t0, 1)
            t1 = self.clock()
            path, engine = (self.router or tourroute.route)([a, b], req["mode"])
            timing["routeS"] = round(self.clock() - t1, 1)
            full = [(c[1], c[0]) for c in path["points"]["coordinates"]]
            self._save(job.id, "route-full.json", {"path": path, "engine": engine, "from": a, "to": b})
            line = tourstops.simplify_latlon(full, 400)
            lats, lons = [p[0] for p in line], [p[1] for p in line]
            route = {"lengthM": round(float(path["distance"]), 1), "durationS": round(float(path.get("time", 0)) / 1000, 1),
                     "engine": engine, "line": [{"lat": round(la, 6), "lon": round(lo, 6)} for la, lo in line],
                     "bbox": [min(lons), min(lats), max(lons), max(lats)]}
            job.write({"fromResolved": a, "toResolved": b, "route": route}, CAND_KEYS)
            t2 = self.clock()
            from . import seedrequest
            fell_back = None
            if (self.seed_mode or seedrequest.seed_mode()) == "area":   # area-first seeding (docs/VTOUR-GENERATE.md); corridor below
                try:
                    self.area_candidates(job, req, a, b, path, full, timing, t0, t2)
                    return
                except (Superseded, Cancelled):
                    raise
                except Exception as e:  # noqa: BLE001  the corridor is the fallback: the request still gets stops
                    fell_back = f"area-first seeding failed ({type(e).__name__}: {str(e)[:200]}); corridor stops instead"
                    log(f"{job.id}: {fell_back}")
                    t2 = self.clock()
            ranker, spend = self.pick_ranker(job.id, req)
            res = tourstops.build(full, req["mode"], req["prompt"], req["stopCount"], self.sources, ranker,
                                  no_spend=self.no_spend, progress=self.progress_writer(job), lang=req.get("lang") or "en")
            ranker_info = self.ranker_info(job.id, req, res, spend)
            timing["candidatesS"] = round(self.clock() - t2, 1)
            timing["totalS"] = round(self.clock() - t0, 1)
            self._save(job.id, "candidates.json", {"candidates": res["candidates"], "note": res["note"],
                                                   "timing": {**timing, **res["timing"]}, "raw": res["rawCount"],
                                                   "merged": res["mergedCount"]})
            note = (f"{fell_back}. " if fell_back else "") + res["note"] + f" (took {timing['totalS']:.0f} s)"
            job.write({"candidates": res["candidates"], "candidatesNote": note[:1500], "rankerInfo": ranker_info,
                       **({"seed": {"mode": "corridor", "warnings": [fell_back]}} if fell_back else {}),
                       "status": "candidates_ready", "error": None, "progress": None}, CAND_KEYS)
            log(f"{job.id}: {len(res['candidates'])} candidates, {sum(c['selected'] for c in res['candidates'])} selected, "
                f"{timing['totalS']} s")
        except (Superseded, Cancelled) as e:
            if isinstance(e, Cancelled):
                self._cancel(job)
            else:
                log(f"{job.id}: {e}; it will be picked up again")
        except Exception as e:
            log(f"{job.id}: candidates failed: {type(e).__name__}: {e}")
            try:
                job.write({"status": "error", "progress": None,
                           "error": {"stage": "candidates", "message": f"{type(e).__name__}: {str(e)[:400]}"}})
            except Exception:
                pass
        finally:
            self.busy = None

    def area_candidates(self, job: Job, req: dict, a: dict, b: dict, path: dict, full: list, timing: dict,
                        t0: float, t2: float) -> None:
        """JE_SEED_MODE=area: the area-first candidates, the route chooser's alternatives and defaultKey, the full
        files in the request's folder (and the private bucket). Gemini runs under the request's grades Spend (the
        request cap counts earlier asks); a request that asked for the free ranker, or a no-spend runner, gets no
        Gemini call (the prompt scored as written, nothing graded). Every skipped or failed stage is a warning."""
        from . import graderank, seedrequest
        free = req.get("ranker") == "minilm" or self.no_spend
        prev = float((self._load(job.id, "ranker-spend.json") or {}).get("usd") or 0.0)
        spend = self.grades_spend(prev) if getattr(self, "grades_spend", None) else graderank.Spend(start_usd=prev)
        cb = self.progress_writer(job)
        uploader = self.seed_upload_fn or ((lambda ps: {}) if self.dry_run else None)
        fields = seedrequest.run_area(rid=job.id, req=req, a=a, b=b, path=path, full=full, data=self.shared / "data",
                                      workdir=self.jobdir(job.id), spend=spend, progress=cb, chooser=self.seed_choose_fn,
                                      uploader=uploader, seeder=self.seed_fn, grade=not free)
        usd = round(spend.usd, 6)
        if not free:
            self._save(job.id, "ranker-spend.json", {"usd": usd, "at": self.clock()})
        fields["rankerInfo"] = {"used": "minilm" if free else "grades", "asked": req.get("rankerAsked"), "usd": usd,
                                "fallback": None, "model": None if free else spend.model, "seed": "area"}
        timing["candidatesS"] = round(self.clock() - t2, 1)
        timing["totalS"] = round(self.clock() - t0, 1)
        self._save(job.id, "candidates.json", {"candidates": fields["candidates"], "note": fields["candidatesNote"],
                                               "timing": timing, "seed": "area"})
        job.write(fields, CAND_KEYS)
        log(f"{job.id}: area-first, {len(fields['candidates'])} candidates, {len(fields['alternatives'])} routes, "
            f"{len(fields['seed']['warnings'])} warnings, {timing['totalS']} s")

    PROGRESS_EVERY_S = 5.0

    def progress_writer(self, job: Job):
        """progress(stage, done, total, note) -> request.progress {stage, done, total, note}, at most every 5 s
        (a stage's first note and its last always go out). A changed or cancelled request raises from the write,
        and the gather stops."""
        last = {"t": -1e9, "stage": None}

        def cb(stage: str, done: int, total: int, note: str) -> None:
            now = self.clock()
            first = stage != last["stage"]
            if not first and now - last["t"] < self.PROGRESS_EVERY_S and done < total:
                return
            last.update(t=now, stage=stage)
            job.write({"progress": {"stage": stage, "done": int(done), "total": int(total), "note": str(note)[:120]}},
                      CAND_KEYS)
        return cb

    # -- the request's ranker
    def default_ranker(self):
        """The runner's own default: the grades ranker (the owner, 2026-11-18: "Make Graded the default ranker? yes").
        JE_STOP_RANKER overrides it: embed / minilm (free), keyword, decisions; an unknown value is the free ranker,
        never a surprise spend. A ranker handed to the Runner (tests, tools) wins over both. Returns a ranker tuple,
        or None for grades."""
        from . import tourrank
        if self.ranker is not None:
            return self.ranker
        env = (os.environ.get("JE_STOP_RANKER") or "").strip().lower()
        if env in ("", "grades"):
            return None
        if env in ("embed", "minilm", "keyword", "decisions"):
            return tourrank.get_ranker(env)
        log(f"JE_STOP_RANKER={env[:20]!r} is not a ranker; MiniLM ranks")
        return tourrank.get_ranker("embed")

    def pick_ranker(self, rid: str, req: dict):
        """(ranker for tourstops, the request's Spend or None). A request may ask for "minilm" (the free ranker)
        or "grades"; anything else (or nothing) is the runner's default, which is grades unless JE_STOP_RANKER
        says otherwise. Under grades the request cap counts what this request document already spent on earlier
        asks (ranker-spend.json in its folder)."""
        from . import graderank, tourrank
        if req.get("ranker") == "minilm":
            return tourrank.get_ranker("embed"), None
        if req.get("ranker") != "grades":
            default = self.default_ranker()
            if default is not None:
                return default, None
        prev = float((self._load(rid, "ranker-spend.json") or {}).get("usd") or 0.0)
        spend = self.grades_spend(prev) if getattr(self, "grades_spend", None) else graderank.Spend(start_usd=prev)
        api = self.grades_api() if getattr(self, "grades_api", None) else None   # tests: a fake API
        texts = getattr(self, "grades_texts", None)                                 # tests: no Wikipedia

        def fn(topic, cands, no_spend=False):
            return graderank.relevance(topic, cands, no_spend=no_spend, spend=spend, api=api, texts=texts)
        return ("grades", fn, f"letter grades with reasons from {spend.model} on each place's own text"), spend

    def ranker_info(self, rid: str, req: dict, res: dict, spend) -> dict:
        """rankerInfo for the request document, and this request's running spend saved beside its other files."""
        ri = res.get("rankInfo") or {}
        used = ri.get("used") or ("grades" if res.get("grades") else "minilm")
        used = "grades" if used == "grades" else "decisions" if used == "decisions" else "minilm"
        usd = 0.0
        if spend is not None:
            usd = round(spend.usd, 6)
            self._save(rid, "ranker-spend.json", {"usd": usd, "at": self.clock()})
        return {"used": used, "asked": req.get("rankerAsked"), "usd": usd, "fallback": ri.get("fallback"),
                "model": spend.model if spend is not None else None}

    # -- go
    def jobdir(self, rid: str) -> Path:
        if not ID_RE.match(rid):
            raise BadRequest("bad request id")
        d = self.work / rid
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _save(self, rid: str, name: str, obj) -> Path:
        p = self.jobdir(rid) / name
        p.write_text(json.dumps(obj, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
        return p

    def _load(self, rid: str, name: str):
        p = self.work / rid / name
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None

    def run_go(self, job: Job, resume: bool = False) -> None:
        self.busy = job.id
        self.attempted.add(job.id)
        stages = stage_list(job.data.get("stages")) if resume else None
        if not stages:
            stages = [{"key": k, "label": lab, "state": "pending", "detail": ""} for k, lab in STAGES]
        self.stages = stages

        def put(key, **kw):
            s = next(x for x in self.stages if x["key"] == key)
            if kw.get("state") == "running" and not s.get("startedAt"):
                kw["startedAt"] = now_iso()
            if kw.get("state") in ("done", "error", "skipped") and not s.get("finishedAt"):
                kw["finishedAt"] = now_iso()
            if "state" in kw and "needUsd" not in kw:
                s.pop("needUsd", None)  # only a paid stage waiting for approval carries one
            s.update(kw)

        try:
            try:
                req = clean(job.data)
            except BadRequest as e:
                job.write({"status": "error", "error": {"stage": "go", "message": str(e)}})
                return
            cands = {c["id"]: c for c in job.data.get("candidates") or [] if isinstance(c, dict) and "id" in c}
            missing = [i for i in req["selectedStopIds"] if i not in cands]
            if missing:
                job.write({"status": "error", "error": {"stage": "stops", "message": f"unknown stop ids: {missing[:5]}"}})
                return
            stops = ordered_stops(job.data, req, cands)
            if req.get("approval") and not resume and self.check_approval(job, req, stops):
                return
            title = tour_title(req["from"]["text"], req["to"]["text"], lang=req.get("lang") or "en")
            slug = self.pick_slug(job.id, title, req["selectedStopIds"])  # a slug once given stays, unless (below)
            if not resume:
                # A Go after a resume (or after an error) keeps every stage already done for the same stops.
                prev = stage_list(job.data.get("stages"))
                if prev and self.same_stops(job.id, req["selectedStopIds"]) and any(s.get("state") == "done" for s in prev):
                    stages = [dict(s) for s in prev]
                    self.stages = stages
            self.reopen_stale_skips(stages)
            drone_led = (req.get("options") or {}).get("streetview") == "stops"
            if req.get("options"):
                # Chosen on the review screen: no clips or no drone is a stage not waited for, and no --drone run.
                off = [k for k in ("clips", "drone") if not req["options"][k]]
                req["skipStages"] = sorted(set(req["skipStages"]) | set(off))
            if drone_led:
                # A drone-led tour: the film carries it between the stops, so the drone is never skipped and the
                # app hides "Continue without the drone" (droneRequired).
                req["skipStages"] = [k for k in req["skipStages"] if k != "drone"]
            if drone_led or job.data.get("droneRequired"):
                job.write({"droneRequired": drone_led}, GO_KEYS)
            route = job.data.get("route") or {}
            from .budget import STOP_AT, month_to_date
            mtd = (self.budget_fn or month_to_date)()["loads"]
            # A resume (Approve, an adoption after a restart) keeps tourgen's own estimate, the newest in the
            # status file, else the document's. A fresh Go shows the rough one, marked rough, until tourgen's arrives.
            prior = tourgen_estimate(status_lines(self.run_dir(job.id) / "status.jsonl")) if resume else None
            est = prior or (job.data.get("estimate") if resume and job.data.get("estimate") else
                            {**estimate(float(route.get("lengthM") or 0), len(stops), mtd, STOP_AT), "rough": True})
            rid = job.id
            job.write({"estimate": est, "stages": stages, "status": "rendering", "error": None}, GO_KEYS)

            # route: through the chosen stops that sit off the line
            if not self._done(stages, "route"):
                put("route", state="running", detail="routing through the chosen stops")
                job.write({"stages": stages}, GO_KEYS)
                go = self.route_through(rid, req, stops, keep_order=chosen_order(job.data, req))
                self.note_reach(job, go, GO_KEYS)
                ap = [s.get("approach") for s in go.get("stops") or []]
                put("route", state="done", detail=f"{go['path']['distance'] / 1000:.2f} km by {go['engine']}" +
                    (f", to {len(ap)} stop(s): {ap.count('road')} on the road, {ap.count('site')} off it (the drone visits), "
                     f"{ap.count('spur')} by a walk, {ap.count('short')} short" if ap else f", via {go['vias']} stop(s)" if go["vias"] else ""))
                job.write({"stages": stages}, GO_KEYS)
            job.check_cancel()

            stops = with_reach(stops, self._load(rid, "route-go.json"))
            if not self._done(stages, "stops") or not self.same_stops(rid, req["selectedStopIds"]):
                self._save(rid, "stops.json", stops)
                put("stops", state="done", detail=f"{len(stops)} stop(s)")
                job.write({"stages": stages}, GO_KEYS)

            if not self._done(stages, "rail") or not self.rail_current(rid):
                put("rail", state="running", detail="writing the Rail")
                job.write({"stages": stages}, GO_KEYS)
                rail_path = (self.rail_fn or self._rail_subprocess)(self.jobdir(rid), {
                    "slug": slug, "title": title, "mode": req["mode"], "stops": stops, "request": {
                        "from": req["from"], "to": req["to"], "mode": req["mode"], "prompt": req["prompt"], "requestId": rid,
                        "lang": req.get("lang") or "en"}})
                put("rail", state="done", detail=f"rail {Path(rail_path).name}")
                job.write({"stages": stages}, GO_KEYS)
            job.check_cancel()

            if not self._done(stages, "narration"):
                put("narration", state="running", detail=f"speaking {len(stops)} stop(s)")
                job.write({"stages": stages}, GO_KEYS)
                lang = req.get("lang") or "en"
                narr = (self.narr_fn or (lambda st, out: narrate(st, out, lang)))(stops, self.jobdir(rid) / "narration")
                self._save(rid, "narration.json", narr)
                put("narration", state="done", detail=f"{len(narr)} clip(s), {sum(n['seconds'] for n in narr):.0f} s")
                job.write({"stages": stages}, GO_KEYS)
            job.check_cancel()

            # videos: only now, with the stops fixed (routing and stop choice never see video data)
            if not self._done(stages, "videos"):
                put("videos", state="running", detail=f"looking for videos of {len(stops)} stop(s)")
                job.write({"stages": stages}, GO_KEYS)
                from . import stopvideos as SV
                try:
                    names = [(job.data.get(k) or {}).get("displayName") or (job.data.get(k[:-8]) or {}).get("text") or ""
                             for k in ("fromResolved", "toResolved")]
                    said = [0.0]

                    def vprogress(text):  # a long wait for a search slot shows in the stage, at most every 5 s
                        if self.clock() - said[0] >= RELAY_S:
                            said[0] = self.clock()
                            put("videos", detail=str(text)[:300])
                            job.write({"stages": stages}, GO_KEYS)
                    vstate, vdetail = (self.videos_fn or SV.run_stage)(stops, slug, no_spend=self.no_spend, display_names=names,
                                                                         progress=vprogress, lang=req.get("lang") or "en",
                                                                         ends=SV.ends_of([job.data.get("fromResolved"),
                                                                                          job.data.get("toResolved")]))
                except Exception as e:  # a tour without videos is still a tour
                    vstate, vdetail = "error", f"{type(e).__name__}: {str(e)[:200]}"
                put("videos", state=vstate if vstate in STAGE_STATES else "error", detail=str(vdetail)[:300])
                job.write({"stages": stages}, GO_KEYS)
            job.check_cancel()
            if {s["key"]: s for s in stages}.get("videos", {}).get("state") == "done":
                self.captions_step(job, stages, put, slug, req)

            self.handoff(job, stages, put, req, est, slug, title)
        except Cancelled:
            self._cancel(job)
        except Superseded as e:
            log(f"{job.id}: {e}")
        except Exception as e:
            log(f"{job.id}: go failed: {type(e).__name__}: {e}")
            running = e.stage if isinstance(e, StageError) else next((s["key"] for s in stages if s.get("state") == "running"), "go")
            if running != "go":
                put(running, state="error", detail=str(e)[:300])
            try:
                job.write({"status": "error", "stages": stages, "error": {"stage": running, "message": f"{type(e).__name__}: {str(e)[:400]}"}})
            except Exception:
                pass
        finally:
            self.busy = None
            self.proc = None

    # -- review: what the tour will cost and take, before anything runs
    def same_stops(self, rid: str, ids: list[str]) -> bool:
        saved = self._load(rid, "stops.json") if ID_RE.match(rid) else None
        return isinstance(saved, list) and sorted(str(s.get("id")) for s in saved if isinstance(s, dict)) == sorted(ids)

    def route_through(self, rid: str, req: dict, stops: list[dict], keep_order: bool = False) -> dict:
        """The route through the chosen stops (free): route-go.json, reused when it was made for the same stops in
        the same way. keep_order: an area-first alternative taken unchanged, visited in its own order (stops as
        given; docs/VTOUR-GENERATE.md, contract 1.1); else stopreach's order (by s, clear swaps), as before."""
        ids = sorted(s["id"] for s in stops)
        given = [s["id"] for s in stops] if keep_order else None
        prev = self._load(rid, "route-go.json")
        if (isinstance(prev, dict) and prev.get("stopIds") == ids and prev.get("path")
                and prev.get("keptOrder") == given):
            return prev
        full = self._load(rid, "route-full.json")
        if not full:
            raise RuntimeError("route-full.json is missing: ask for candidates again")
        if stops:
            # Each stop's place itself, or as near as a router gets: its leg in the tour's mode, a foot spur out and
            # back where the road ends more than 25 m short (engine/stopreach.py). Never a stop dropped.
            from . import stopreach
            try:
                res = stopreach.build(full["from"], full["to"], stops, req["mode"], router=self.router,
                                      direct_m=float(full["path"]["distance"]), keep_order=keep_order)
                go = {"path": res["path"], "engine": res["engine"], "from": full["from"], "to": full["to"],
                      "vias": len(stops), "stopIds": ids, "reach": 1, "stops": res["stops"], "order": res["order"],
                      "orderNote": ("in the order of the chosen route (" + str(req.get("selectedAlternative")) + ")"
                                    if keep_order else res["orderNote"]),
                      "directM": res["directM"], "addedM": res["addedM"], "keptOrder": given}
                self._save(rid, "route-go.json", go)
                return go
            except Exception as e:
                log(f"{rid}: the route to each stop failed ({type(e).__name__}: {e}); routing through them as vias")
        # Through every chosen stop in route order: routing through only the far ones moved the line
        # off the near ones (Nov 12 live run: Battle Monument went from 19 m to 233 m off).
        vias = stops if any(float(s.get("offRouteM") or 0) > VIA_OFF_M[req["mode"]] for s in stops) else []
        path, engine = full["path"], full["engine"]
        if vias:
            from . import tourroute
            try:
                pts = [full["from"]] + [{"lat": s["lat"], "lon": s["lon"]} for s in vias] + [full["to"]]
                path, engine = (self.router or tourroute.route)(pts, req["mode"])  # never a ticked stop dropped
            except Exception as e:
                log(f"{rid}: via route failed ({e}); keeping the direct route")
        go = {"path": path, "engine": engine, "from": full["from"], "to": full["to"], "vias": len(vias), "stopIds": ids,
              "keptOrder": given}
        self._save(rid, "route-go.json", go)
        return go

    def captions_step(self, job: Job, stages: list, put, slug: str, req: dict) -> None:
        """vid2lang's captions for the kept videos (engine/captions.py): submitted, then polled within the
        tour's budget; what is not ready stays pending for a later Go or `stopvideos captions`. Never fails the
        tour: the outcome is a note on the videos stage."""
        from . import captions as CP
        from . import stopvideos as SV
        from .placenames import norm_lang
        data = self.shared / "data"
        ids = SV.video_ids(SV.load_videos(data, slug))
        if not ids:
            return
        base = str(next((s.get("detail") for s in stages if s["key"] == "videos"), "") or "").split("; captions")[0]
        said = [0.0]

        def show(text, force=False):
            if force or self.clock() - said[0] >= RELAY_S:
                said[0] = self.clock()
                put("videos", detail=(base + "; " + str(text))[:300])
                job.write({"stages": stages}, GO_KEYS)
        if norm_lang(req.get("lang") or "en") not in CP.LANGS:
            show("captions: vid2lang translates into English only", True)
            return
        try:
            res = (self.captions_fn or CP.refresh)(ids, data, progress=show, cancelled=lambda: job.check_cancel() or False)
            show(CP.summary(res), True)
        except Cancelled:
            raise
        except Exception as e:  # noqa: BLE001 — a tour without captions is still a tour
            show(f"captions: {type(e).__name__}: {str(e)[:120]}", True)

    def note_reach(self, job: Job, go: dict, keys) -> None:
        """After the route is built: each chosen candidate's "N m off the route" becomes what is true ("on the
        route", "a 140 m walk from the road, included", "the tour stops 60 m short: no path closer"), with its
        `reach`; the request gets `routeBuilt` (length, the direct length, what the stops add)."""
        if not go.get("reach"):
            return
        from . import stopreach
        by = {s["id"]: s for s in go.get("stops") or []}
        cands = [dict(c) for c in job.data.get("candidates") or [] if isinstance(c, dict)]
        changed = False
        for c in cands:
            r = by.get(c.get("id"))
            if not r:
                continue
            c["reach"] = {k: r[k] for k in REACH_KEYS if k in r}
            c["where"] = stopreach.where(r)
            if isinstance(c.get("why"), str):
                c["why"] = re.sub(r"\b\d+ m off the route\b|\bon the route\b", c["where"], c["why"], count=1)
            changed = True
        fields = {"routeBuilt": route_built(go)}
        if changed:
            fields["candidates"] = cands
        job.write(fields, keys)

    def full_review(self, job: Job, req: dict, stops: list[dict], go: dict) -> dict:
        """The review the wizard shows before the one Go: the estimate, the built route, the stops and the plan."""
        review = self.review_estimate(job, req, stops, go)
        if go.get("reach"):
            review = {**review, "routeBuilt": route_built(go)}
        spent = float((self._load(job.id, "ranker-spend.json") or {}).get("usd") or 0.0)
        inset = None
        try:  # the dense inset's line (free pools only): how many, which pools, how many days
            from . import insetq, svpools
            inset = insetq.plan(float(go["path"]["distance"]), (self.pools_fn or svpools.allowance)())
        except Exception as e:  # noqa: BLE001  the review stands without it
            log(f"{job.id}: the inset's plan could not be made: {type(e).__name__}: {e}")
        return {**review, "stops": review_stops(stops, go), "plan": review_plan(review, spent, inset)}

    def check_approval(self, job: Job, req: dict, stops: list[dict]) -> bool:
        """A Go with an approval whose stops differ from the reviewed ones (removed in the review, or changed):
        re-route and re-estimate (free); past the approved total, back to review_ready with approvalExceeded
        (returns True: the Go stops here); within it, the new review is kept and the Go goes on."""
        reviewed = {x.get("id") for x in (job.data.get("review") or {}).get("stops") or []}
        if not reviewed or reviewed == {x["id"] for x in stops}:
            return False
        go = self.route_through(job.id, req, stops, keep_order=chosen_order(job.data, req))
        review = self.full_review(job, req, stops, go)
        layout = (req.get("options") or {}).get("streetview") or "stops"
        totals = review["plan"]["totalUsd"]
        new = totals.get("fullWithClips" if layout == "full" and req["approval"]["clipsUsd"] > 0 else layout)
        new = float(new if new is not None else totals.get("stops") or 0)
        if new > req["approval"]["totalUsd"] + 0.005:
            job.write({"review": review, "status": "review_ready", "progress": None,
                       "approvalExceeded": {"approvedUsd": req["approval"]["totalUsd"], "newUsd": round(new, 2)}}, GO_KEYS)
            log(f"{job.id}: the changed stops cost ${new:.2f}, past the approved ${req['approval']['totalUsd']:.2f}: "
                f"back to the review")
            return True
        job.write({"review": review, "approvalExceeded": None}, GO_KEYS)
        return False

    def review_estimate(self, job: Job, req: dict, stops: list[dict], go: dict) -> dict:
        """The one call for the review's numbers: worker2's estimate (tourgen <job> --review-only, writing
        review.json in the request's folder; a free metadata walk, lock-tracked like any tourgen so a cancel stops
        it) once tourgen has it, else tourd's rough stub."""
        rid = job.id
        if self.review_fn:
            return self.review_fn(job, req, stops, go)
        from .budget import STOP_AT, month_to_date
        mtd = (self.budget_fn or month_to_date)()["loads"]
        stub = review_stub(float(go["path"]["distance"]), len(stops), mtd, STOP_AT)
        if not self.hold and (self.tourgen_root / "engine" / "tourreview.py").exists():
            # worker2's estimate is a function (engine/tourreview.py, instant arithmetic on the route's length, the
            # stops and this month's loads): no subprocess is needed for it. The stub stands in if it fails.
            try:
                from . import tourreview
                spur_m, n_spurs = tourreview.spurs_of(stops=go.get("stops"))  # foot spurs (engine/stopreach.py)
                exc_s, n_exc = tourreview.excursions_of(go.get("stops"))      # the drone's flights to sites off the road
                return tourreview.review(float(go["path"]["distance"]), len(stops), req.get("mode") or "walk",
                                         used=mtd, stop_at=STOP_AT,
                                         drone_cruise=(req.get("options") or {}).get("droneCruiseMps"),
                                         spur_m=spur_m, n_spurs=n_spurs, exc_s=exc_s, n_exc=n_exc)
            except Exception as e:
                print(f"[tourd] {rid}: tourreview failed ({type(e).__name__}: {e}); the rough stub stands in", flush=True)
                return stub
        mod = self.tourgen_root / "engine" / "tourgen.py"
        try:
            has = mod.exists() and "--review-only" in mod.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            has = False
        if not has or self.hold:
            return stub
        d = self.jobdir(rid)
        jobfile, out = d / "review-job.json", d / "review.json"
        out.unlink(missing_ok=True)
        jobfile.write_text(json.dumps({**job.data, "id": rid, "workDir": str(d), "stops": stops, "routeGo": go,
                                       "slug": self.known_slug(rid) or tour_slug(tour_title(req["from"]["text"], req["to"]["text"]), rid)},
                                      ensure_ascii=False, default=str), encoding="utf-8")
        env = {**os.environ, "JE_SHARED_ROOT": str(SHARED), "PYTHONIOENCODING": "utf-8"}
        with open(d / "review.log", "ab") as logf:
            proc = subprocess.Popen([sys.executable, "-m", "engine.tourgen", str(jobfile), "--status", str(d / "review-status.jsonl"),
                                     "--review-only", str(out)], cwd=self.tourgen_root, env=env, stdout=logf, stderr=subprocess.STDOUT)
        write_lock(d, {"pid": proc.pid, "created": proc_created(proc.pid), "offset": 0, "started": now_iso(),
                       "owner": {"host": self.host, "pid": os.getpid()}, "job": str(jobfile), "review": True})
        t0 = last = self.clock()
        try:
            while proc.poll() is None:
                if self.clock() - t0 > REVIEW_TIMEOUT_S:
                    raise RuntimeError(f"the review estimate took over {REVIEW_TIMEOUT_S:.0f} s")
                if self.clock() - last >= CANCEL_CHECK_S:
                    last = self.clock()
                    job.check_cancel()
                time.sleep(POLL_STATUS_S)
        except BaseException:
            (self.kill_fn or kill_tree)(proc.pid)
            wait_gone(proc.pid, None, STOP_WAIT_S)
            drop_lock(d, proc.pid)
            raise
        drop_lock(d, proc.pid)
        try:
            got = json.loads(out.read_text(encoding="utf-8"))
            return got if isinstance(got, dict) and got.get("streetview") else {**stub, "note": "tourgen's review was empty"}
        except (OSError, ValueError):
            return {**stub, "note": f"tourgen's review failed (exit {proc.returncode}); rough numbers"}

    def run_review(self, job: Job) -> None:
        """review_requested -> review_ready: the route through the ticked stops (free) and the estimate; nothing
        else runs (no Rail, no narration, no capture)."""
        self.busy = job.id
        try:
            try:
                req = clean(job.data)
            except BadRequest as e:
                job.write({"status": "error", "error": {"stage": "review", "message": str(e)}})
                return
            cands = {c["id"]: c for c in job.data.get("candidates") or [] if isinstance(c, dict) and "id" in c}
            missing = [i for i in req["selectedStopIds"] if i not in cands]
            if missing or not req["selectedStopIds"]:
                job.write({"status": "error", "error": {"stage": "review",
                                                        "message": f"unknown stop ids: {missing[:5]}" if missing else "no stops ticked"}})
                return
            stops = ordered_stops(job.data, req, cands)
            job.write({"progress": {"stage": "review", "done": 0, "total": 1, "note": "working out cost and time"}},
                      REVIEW_KEYS)
            go = self.route_through(job.id, req, stops, keep_order=chosen_order(job.data, req))
            self.note_reach(job, go, REVIEW_KEYS)
            review = self.full_review(job, req, stops, go)
            job.write({"review": review, "status": "review_ready", "error": None, "progress": None,
                       "approvalExceeded": None}, REVIEW_KEYS)
            log(f"{job.id}: review ready ({review.get('routeM')} m{', rough' if review.get('rough') else ''})")
        except Cancelled:
            self._cancel(job)
        except Superseded as e:
            log(f"{job.id}: {e}")
        except Exception as e:
            log(f"{job.id}: review failed: {type(e).__name__}: {e}")
            try:
                job.write({"status": "error", "progress": None,
                           "error": {"stage": "review", "message": f"{type(e).__name__}: {str(e)[:400]}"}})
            except Exception:
                pass
        finally:
            self.busy = None

    # -- resume after a cancel
    def run_resume(self, job: Job) -> None:
        """resume_requested on a cancelled request: no tourgen may still run for it (stopped first, by pid); the
        cancel flag is cleared (the app may have done so); every stage done stays done, the stages the cancel
        skipped go back to pending (in tourgen's own state.json too, so it runs them again and adopts what it
        finished: captured panoramas, clips, recorded predictions). With stops ticked: review_requested (cost
        and time before anything runs). Before the stops: candidates_ready with its candidates, or
        candidates_requested when there were none yet."""
        rid = job.id
        self.busy = rid
        try:
            self.stop_tourgen(rid)
            stages = [dict(s) for s in stage_list(job.data.get("stages")) or []]
            for s in stages:
                if s.get("state") == "skipped" and s.get("detail") == "cancelled":
                    s.update(state="pending", detail="")
                    for k in ("startedAt", "finishedAt", "progress", "needUsd"):
                        s.pop(k, None)
            self.reopen_stale_skips(stages)
            self._reopen_tourgen_state(rid)
            fields = {"cancel": False, "error": None, "progress": None}
            if stages:
                fields["stages"] = stages
            if job.data.get("selectedStopIds"):
                job.write({**fields, "status": "review_requested"})
                log(f"{rid}: resumed: back to review")
                self.run_review(job)
            elif job.data.get("candidates"):
                job.write({**fields, "status": "candidates_ready"})
                log(f"{rid}: resumed: back to its candidates")
            else:
                job.write({**fields, "status": "candidates_requested"})
                log(f"{rid}: resumed: candidates asked for again")
        except Exception as e:
            log(f"{rid}: resume failed: {type(e).__name__}: {e}")
            try:
                job.write({"status": "error", "error": {"stage": "resume", "message": f"{type(e).__name__}: {str(e)[:400]}"}})
            except Exception:
                pass
        finally:
            self.busy = None

    def reopen_stale_skips(self, stages: list[dict]) -> list[str]:
        """Stages skipped for want of something that is there now go back to pending, so the next Go runs them:
        `videos` skipped as "no video source" once a discovery source is configured (onebrowser was switched on
        after the request was first run, 2026-11-18). Any other skip ("not chosen", "continued without it", a
        cancel) is kept. Returns the keys reopened."""
        from . import stopvideos as SV
        reopened = []
        for s in stages:
            if s.get("key") == "videos" and s.get("state") == "skipped" and s.get("detail") == "no video source" \
                    and (self.video_source_fn or SV.source_configured)():
                s.update(state="pending", detail="")
                for k in ("startedAt", "finishedAt", "progress"):
                    s.pop(k, None)
                reopened.append("videos")
        return reopened

    def _reopen_tourgen_state(self, rid: str) -> None:
        """tourgen's state.json: the stages its cancel marked skipped are forgotten, so the next run does them."""
        p = self.run_dir(rid) / "state.json"
        try:
            st = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        stg = st.get("stages") if isinstance(st, dict) else None
        if not isinstance(stg, dict):
            return
        gone = [k for k, v in stg.items() if isinstance(v, dict) and v.get("state") == "skipped" and v.get("detail") == "cancelled"]
        if not gone:
            return
        for k in gone:
            stg.pop(k)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)

    @staticmethod
    def _done(stages, key) -> bool:
        return next(s for s in stages if s["key"] == key).get("state") in ("done", "skipped")

    @staticmethod
    def fill_from_file(stages, recs: list[dict], keys) -> list[str]:
        """Stages still pending after a run that an earlier run of the same request finished: the status file's last
        line for each, when that says done or skipped. A Go that rebuilds the stage list, then a tourgen that only
        redoes drone to library, left streetview and clips "pending" on a done request (DYcMPaPmss5JMBrux9DA,
        2026-11-17). A stage waiting for approval (needUsd) is left as it is. Returns the keys filled."""
        last = {r["key"]: r for r in recs if r.get("key") in keys and r.get("state") in STAGE_STATES}
        filled = []
        for x in stages:
            r = last.get(x["key"])
            if not r or x.get("state") != "pending" or x.get("needUsd") is not None or r["state"] not in ("done", "skipped"):
                continue
            x.update(state=r["state"], detail=str(r.get("detail") or "")[:300])
            if r.get("at"):
                x["finishedAt"] = r["at"]
            filled.append(x["key"])
        return filled

    def rail_current(self, rid: str) -> bool:
        """The request's rail.json was made by today's stop placement (engine/rail.py SNAP_RULE): one made before
        (no snapRule, or an older one) is made again on a resume rather than kept as done (the Kardamyli ride's stops,
        up to 85 m short, 2026-11-19). A test's rail_fn, with no rail.json, counts as current."""
        f = self.jobdir(rid) / "rail.json"
        if self.rail_fn is not None and not f.exists():
            return True
        try:
            from .rail import SNAP_RULE
            return json.loads(f.read_text(encoding="utf-8")).get("snapRule", 1) >= SNAP_RULE
        except (OSError, json.JSONDecodeError):
            return False

    def _rail_subprocess(self, d: Path, inputs: dict) -> str:
        (d / "rail-in.json").write_text(json.dumps(inputs, ensure_ascii=False), encoding="utf-8")
        go = json.loads((d / "route-go.json").read_text(encoding="utf-8"))
        c = go["path"]["points"]["coordinates"]
        mid = c[len(c) // 2]
        zone = int((mid[0] + 180) // 6) + 1
        crs = f"EPSG:{326 if mid[1] >= 0 else 327}{zone:02d}"
        env = {**os.environ, "JE_METRIC_CRS": crs, "JE_SHARED_ROOT": str(SHARED)}
        r = subprocess.run([sys.executable, "-m", "engine.tourd", "--rail-stage", str(d)], cwd=ROOT, env=env,
                           capture_output=True, text=True, timeout=1800)
        (d / "rail-stage.log").write_text(r.stdout + r.stderr, encoding="utf-8")
        if r.returncode != 0:
            raise RuntimeError(f"rail stage failed: {(r.stderr or r.stdout).strip().splitlines()[-1:]}")
        return str(d / "rail.json")

    def handoff(self, job: Job, stages, put, req, est, slug, title) -> None:
        """tourgen for streetview .. library, its status lines mirrored into stages."""
        rid = job.id
        d = self.jobdir(rid)
        later = [k for k, _ in STAGES if k not in OWN_STAGES]
        mod = self.tourgen_root / "engine" / "tourgen.py"
        if self.hold:
            for k in later:
                if not self._done(stages, k):
                    put(k, state="blocked", detail="held: the runner was started with --hold; resumed when it runs without it")
            job.write({"stages": stages}, GO_KEYS)
            log(f"{rid}: --hold: later stages held")
            return
        if not mod.exists():
            for k in later:
                if not self._done(stages, k):
                    put(k, state="blocked", detail=f"tourgen is not available yet (no engine/tourgen.py in {self.tourgen_root.name}); "
                                                   "resumed when the runner restarts")
            job.write({"stages": stages}, GO_KEYS)
            log(f"{rid}: tourgen missing at {mod}; later stages blocked")
            return
        narr = self._load(rid, "narration.json") or []
        rd = self.run_dir(rid)
        rd.mkdir(parents=True, exist_ok=True)
        jobfile = rd / "job.json"
        status = rd / "status.jsonl"
        running = self.running_tourgen(rid)
        if running and running.get("review"):
            # A review estimate left by a runner that restarted mid-review: only an estimate, never adopted as
            # the run. Stopped, then the run starts as usual.
            self.stop_tourgen(rid)
            running = None
        adopted = running is not None
        if adopted:
            # One tourgen per request: an earlier tourd's child is still at it (the runner was restarted
            # mid-run). Relay its lines and wait for it; never start a second one.
            self.proc = Adopted(running["pid"], running.get("created"))
            seen = int(running.get("offset") or 0)
            log(f"{rid}: adopting tourgen pid {running['pid']} (started {running.get('started', '?')})")
        else:
            jobfile.write_text(json.dumps({**job.data, "id": rid, "slug": slug, "title": title, "workDir": str(rd),
                                           "railPath": str(d / "rail.json"),
                                           "narration": narration_in_rail_order(narr, d / "rail.json"), "estimate": est,
                                           "options": req.get("options"), "approvals": req["approvals"], "cancel": False},
                                          ensure_ascii=False, default=str), encoding="utf-8")
            seen = len(status_lines(status)) if status.exists() else 0
            env = {**os.environ, "JE_SHARED_ROOT": str(SHARED), "PYTHONIOENCODING": "utf-8"}
            with open(rd / "tourgen.log", "ab") as out:
                self.proc = subprocess.Popen([sys.executable, "-m", "engine.tourgen", str(jobfile), "--status", str(status)]
                                             + (["--no-spend"] if self.no_spend else [])
                                             + (["--no-drone"] if "drone" in req["skipStages"] else []),
                                             cwd=self.tourgen_root, env=env, stdout=out, stderr=subprocess.STDOUT)
            write_lock(d, {"pid": self.proc.pid, "created": proc_created(self.proc.pid), "offset": seen,
                           "started": now_iso(), "owner": {"host": self.host, "pid": os.getpid()}, "job": str(jobfile)})
        result, last_err = None, None
        last_check = self.clock()
        dirty, last_write = False, self.clock()
        try:
            self._relay(job, stages, put, status, seen, later, est, slug, title, result, last_err, last_check,
                        dirty, last_write)
        except Cancelled:
            # Whatever raised it (the cancel check, or a write that found the request cancelled): stop the run now,
            # its children too, and wait for them; never leave it running behind a "cancelled" request.
            try:
                data = json.loads(jobfile.read_text(encoding="utf-8"))
                jobfile.write_text(json.dumps({**data, "cancel": True}, ensure_ascii=False, default=str), encoding="utf-8")
            except (OSError, ValueError):
                pass
            pid = self.proc.pid
            created = getattr(self.proc, "created", None) or proc_created(pid)
            (self.kill_fn or kill_tree)(pid)
            if not wait_gone(pid, created, STOP_WAIT_S):
                log(f"{rid}: tourgen pid {pid} did not stop; the next cancel pass tries again")
                raise
            drop_lock(d, pid)
            log(f"{rid}: cancelled: tourgen pid {pid} stopped")
            raise
        result, last_err = self._relay_result
        rc = self.proc.returncode
        if adopted:  # not our child: no exit code; the run's own lines tell
            rc = 0 if result or not last_err or last_err[0] == "drone" else 1
        drop_lock(d, self.proc.pid)
        if rc != 0:
            stage, detail = last_err or ("go", "")
            if stage in later:
                put(stage, state="error", detail=detail)
            raise StageError(stage if stage in later else "go",
                             f"tourgen exited {rc}" + (f" at {stage}: {detail}" if detail else
                                                       f" (see {rd.relative_to(self.work)}/tourgen.log)"))
        filled = self.fill_from_file(stages, status_lines(status), later)
        if filled:
            log(f"{rid}: {', '.join(filled)} done in an earlier run (status file)")
        self._finish_go(job, stages, put, req, est, slug, title, result, rid)

    def _relay(self, job, stages, put, status, seen, later, est, slug, title, result, last_err, last_check,
               dirty, last_write) -> None:
        """tourgen's status lines into the request until it exits; reads the request for a cancel every
        CANCEL_CHECK_S (Cancelled raised from here stops the run)."""
        while True:
            alive = self.proc.poll() is None
            lines = status_lines(status) if status.exists() else []
            for rec in lines[seen:]:
                if rec.get("state") == "error":
                    last_err = (str(rec.get("key")), str(rec.get("detail") or "")[:300])
                if rec.get("key") == "result":
                    result = {"slug": str(rec.get("slug") or slug)[:120], "title": str(rec.get("title") or title)[:200]}
                    continue
                if rec.get("key") == "estimate" and isinstance(rec.get("estimate"), dict):
                    est.clear()  # tourgen's replaces tourd's entirely (and with it "rough")
                    est.update(tourgen_estimate([rec]))
                    job.write({"estimate": est}, GO_KEYS)
                    continue
                if rec.get("key") in later and rec.get("state") in STAGE_STATES:
                    kw = {"state": rec["state"], "detail": str(rec.get("detail") or "")[:300]}
                    if isinstance(rec.get("needUsd"), (int, float)) and math.isfinite(rec["needUsd"]):
                        kw["needUsd"] = round(float(rec["needUsd"]), 2)
                    if isinstance(rec.get("progress"), (int, float)) and math.isfinite(rec["progress"]):
                        kw["progress"] = round(max(0.0, min(1.0, float(rec["progress"]))), 4)
                    put(rec["key"], **kw)
                    dirty = True
            seen = len(lines)
            now = self.clock()
            # One write per RELAY_S at most (progress lines can come every few seconds), and a keep-alive
            # every KEEPALIVE_S so the request's runner.at stays fresh through an hour-long capture.
            if (dirty and now - last_write >= RELAY_S) or (not alive and dirty) or now - last_write >= KEEPALIVE_S:
                job.write({"stages": stages}, GO_KEYS)
                dirty, last_write = False, now
            if not alive:
                break
            if self.clock() - last_check >= CANCEL_CHECK_S:
                last_check = self.clock()
                job.check_cancel()
            time.sleep(POLL_STATUS_S)
        self._relay_result = (result, last_err)

    def _finish_go(self, job, stages, put, req, est, slug, title, result, rid) -> None:
        if not req.get("approval"):
            self.extras(job, stages, put, req, slug, title)  # the one Go's finish does it itself
        if req.get("approval"):
            return self._finish_approved(job, stages, put, req, est, slug, title, result, rid)
        return self._finish_go_old(job, stages, put, req, est, slug, title, result, rid)

    def _finish_approved(self, job, stages, put, req, est, slug, title, result, rid) -> None:
        """One Go approved the tour: nothing waits for approval again. A paid step past its cap is skipped with a
        note (on the request and its library entry); the approved drone flight is queued (waiting_for_flight);
        only a drone amount past the approved stop, or a hold the manager writes in the flight file, holds it."""
        ap = req["approval"]
        from . import insetq as Q
        self.extras(job, stages, put, req, slug, title)
        st = {x["key"]: x for x in stages}
        notes = [n for n in job.data.get("notes") or [] if not str(n).startswith(Q.NOTE_PREFIXES)]

        def note(text):
            if text not in notes:
                notes.append(text)
        inset = Q.read(self.work, rid)
        pkg_at = str(st.get("package", {}).get("startedAt") or "")
        if inset and inset.get("state") == "complete" and self._done(stages, "package") and pkg_at \
                and str(inset.get("completedAt") or "") <= pkg_at:
            inset = {**inset, "state": "republished", "republishedAt": now_iso(), "reason": "packaged with the tour"}
            Q.write(self.work, rid, inset)
        if Q.note_for(inset):
            note(Q.note_for(inset))
        if "not judged: spend cap" in str(st.get("videos", {}).get("detail") or ""):
            note("videos not judged: spend cap")
        opts = req.get("options") or {}
        if opts.get("clips") and not self._done(stages, "clips") and \
                not approvals_cover(est, req["approvals"], "clips", stage_need(stages, "clips")):
            put("clips", state="skipped", detail=f"clips not made: past the approved ${ap['clipsUsd']:.2f}")
            note(f"clips not made: past the approved ${ap['clipsUsd']:.2f}")
        fields = {"stages": stages, "notes": notes}
        drone = st.get("drone") or {}
        if opts.get("drone", True) and not self._done(stages, "drone") and drone.get("state") != "skipped":
            need = stage_need(stages, "drone")
            if need is not None and need > ap["droneStopUsd"] + 1e-9:
                reason = f"drone estimate ${need:.2f} is past the approved stop ${ap['droneStopUsd']:.2f}"
                put("drone", state="blocked", detail=reason)
                # The numbers for "Go again" (worker1): a new approval of this drone amount, its 1.3x stop, this total.
                total = round(ap["totalUsd"] + (need - ap["droneUsd"]), 2)
                job.write({**fields, "status": "held",
                           "held": {"reason": reason, "droneUsd": round(need, 2), "totalUsd": total}}, GO_KEYS)
                log(f"{rid}: held: {reason}")
                return
            if drone.get("state") == "error":
                reason = f"the drone's camera path failed: {str(drone.get('detail') or '')[:200]}"
                job.write({**fields, "status": "held", "held": {"reason": reason}}, GO_KEYS)
                log(f"{rid}: held: {reason}")
                return
            if drone.get("state") == "blocked" and "chase path written" in str(drone.get("detail") or ""):
                # the camera path (the chase export) is written before the flight is queued
                fl = self.queue_flight(rid, req, slug, title)
                put("drone", state="blocked", detail=f"queued for the flight: ${ap['droneUsd']:.2f} approved, "
                                                     f"hard stop at ${ap['droneStopUsd']:.2f}")
                if self._done(stages, "library"):
                    fields["result"] = result or {"slug": slug, "title": title}
                job.write({**fields, "status": "waiting_for_flight", "held": None}, GO_KEYS)
                log(f"{rid}: waiting for the flight ({fl})")
                return
        if self._done(stages, "library"):
            fields["result"] = result or {"slug": slug, "title": title}
            if notes:
                self.library_notes(slug, notes)
            job.write({**fields, "status": "done", "held": None}, GO_KEYS)
            log(f"{rid}: done ({fields['result']['slug']})" + (f"; notes: {notes}" if notes else ""))
        else:
            job.write(fields, GO_KEYS)
            log(f"{rid}: tourgen stopped short of the library; stages left as it reported them")

    # -- the place labels and the dense inset of a drone-led tour (2026-11-23: part of every tour, no one in the loop)
    def extras(self, job, stages, put, req, slug, title) -> None:
        """After tourgen's Street View stage (its package holds the Rail and the stops): the place labels gathered
        (engine/ambient.py, the places stage) and the dense inset queued (engine/insetq.py, captured by inset_tick).
        Only a drone-led tour: the labels' view needs the drone film, the inset rides beside it."""
        if self.hold or self.dry_run:
            return
        if (req.get("options") or {}).get("streetview") != "stops":
            if not self._done(stages, "places") and next(s for s in stages if s["key"] == "places").get("state") != "skipped":
                put("places", state="skipped", detail="only for a drone-led tour")
            return
        length = self.package_length(slug) if self._done(stages, "streetview") else None
        if not length:
            return  # no Street View package yet (its Rail and stops): on the next pass
        from . import insetq as Q
        Q.queue(self.work, job.id, slug, title, length)
        if not self._done(stages, "places"):
            self.places_step(job, stages, put, slug, req)

    def package_length(self, slug: str) -> float | None:
        f = self.shared / "data" / "packages" / f"{slug}-streetview" / "package.json"
        try:
            rail = json.loads(f.read_text(encoding="utf-8"))["rail"]
            return float((rail.get("stats") or {}).get("lengthM") or rail["samples"][-1]["s"])
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            return None

    def places_step(self, job, stages, put, slug, req) -> None:
        """data/ambient/<slug>.json (worker3's places; the package's ambient part makes worker2's view from it and
        the film). One already there is kept. A failure leaves the tour without labels, never stops it."""
        out = self.shared / "data" / "ambient" / f"{slug}.json"
        if out.exists():
            try:
                n = len(json.loads(out.read_text(encoding="utf-8")).get("places") or [])
                put("places", state="done", detail=f"{n} places (already gathered)")
                return
            except (OSError, ValueError):
                pass
        put("places", state="running", detail="gathering the place labels along the route")
        job.write({"stages": stages}, GO_KEYS)
        try:
            if self.places_fn:
                doc = self.places_fn(slug, req)
            else:
                from . import ambient as AM
                doc = AM.build(slug, self.shared / "data", job.id, req.get("lang") or "en", no_spend=self.no_spend)
            out.parent.mkdir(parents=True, exist_ok=True)
            tmp = out.with_suffix(".tmp")
            tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(out)
            put("places", state="done", detail=f"{len(doc.get('places') or [])} places")
            log(f"{job.id}: place labels: {len(doc.get('places') or [])} places")
        except (Cancelled, Superseded):
            raise
        except Exception as e:  # noqa: BLE001  a tour without labels is still a tour
            put("places", state="skipped", detail=f"no place labels: {type(e).__name__}: {str(e)[:200]}")
            log(f"{job.id}: place labels failed: {type(e).__name__}: {e}")
        job.write({"stages": stages}, GO_KEYS)

    INSET_TRY_S = 120.0  # between capture runs: a job polling cpu.lock (every 30 s) gets in first

    def inset_tick(self) -> None:
        """One step of the inset queue, from the idle loop: a finished run is read back; else a complete inset of a
        tour in the library is republished (inset, then the labels' view); else the oldest queued inset gets a
        capture run when the pools have room, the CPU lock is free and RAM allows a headless browser."""
        from . import insetq as Q
        if self.dry_run or self.hold:
            return
        ij = self.inset_job
        if ij:
            code = ij["proc"].poll()
            if code is None:
                return
            self.inset_job = None
            self.inset_next_try = self.clock() + self.INSET_TRY_S  # the lock's waiters first
            (self.inset_captured if ij["kind"] == "capture" else self.inset_republished)(ij, code)
            return
        if self.busy or self.clock() < self.inset_next_try:
            return
        self.inset_next_try = self.clock() + self.INSET_TRY_S
        if (self.cpu_busy_fn or cpu_busy)():
            return  # a heavy job (a package, an export, a capture) has the CPU
        for e in Q.entries(self.work):
            if e.get("state") == "complete" and (e.get("waitUntil") or "") <= now_iso() and \
                    self.request_status(e["request"]) == "done":
                self.start_inset(e, "republish", ["--inset"] + (["--ambient"] if (self.shared / "data" / "ambient" /
                                                                                f"{e['slug']}.json").exists() else []))
                return
        e = Q.pick(self.work, now_iso())
        if not e:
            return
        free = (self.free_gb_fn or (lambda: __import__("engine.memguard", fromlist=["status"]).status()[0]))()
        if free < Q.MIN_FREE_GB:
            return
        disk = (self.disk_free_fn or (lambda: shutil.disk_usage(self.shared).free / 2**30))()
        if disk < Q.MIN_FREE_DISK_GB:  # the data drive: the run's raw views and panoramas land there
            if not self.inset_disk_said:
                log(f"inset capture waits: {disk:.1f} GB free on the data drive (under {Q.MIN_FREE_DISK_GB:g})")
                self.inset_disk_said = True
            return
        self.inset_disk_said = False
        from . import svpools
        n = Q.next_batch((self.pools_fn or svpools.allowance)())
        if n <= 0:
            Q.write(self.work, e["request"], {**e, "waitUntil": Q.next_day()})
            return
        self.start_inset(e, "capture", [n])

    def inset_argv(self, kind: str, e: dict, arg) -> list[str]:
        if self.inset_cmd_fn:
            return self.inset_cmd_fn(kind, e, arg)
        if kind == "capture":
            return [sys.executable, "-m", "engine.insetcapture", e["slug"], "--batch", str(arg)]
        return [sys.executable, "-m", "engine.republish", e["slug"], "--request", e["request"], arg]

    def start_inset(self, e: dict, kind: str, steps: list) -> None:
        from . import insetq as Q
        rid = e["request"]
        out = Q.inset_dir(self.work) / f"{rid}-run.log"
        out.parent.mkdir(parents=True, exist_ok=True)
        fh = open(out, "w", encoding="utf-8")
        env = {**os.environ, "JE_SHARED_ROOT": str(self.shared), "PYTHONIOENCODING": "utf-8"}
        proc = subprocess.Popen(self.inset_argv(kind, e, steps[0]), cwd=ROOT, env=env, stdout=fh, stderr=subprocess.STDOUT)
        self.inset_job = {"kind": kind, "request": rid, "proc": proc, "fh": fh, "log": out, "arg": steps[0],
                          "rest": steps[1:]}
        if kind == "capture":
            Q.write(self.work, rid, {**e, "state": "capturing"})
        log(f"{rid}: inset {kind} {steps[0]} started (pid {proc.pid})")

    def _inset_output(self, ij: dict) -> str:
        try:
            ij["fh"].close()
        except Exception:  # noqa: BLE001
            pass
        try:
            text = ij["log"].read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        from . import insetq as Q
        with open(Q.inset_dir(self.work) / f"{ij['request']}.log", "a", encoding="utf-8") as fh:  # the whole history
            fh.write(f"--- {now_iso()} {ij['kind']} {ij['arg']}\n{text}")
        return text

    def inset_captured(self, ij: dict, code: int) -> None:
        from . import insetq as Q, svpools
        text = self._inset_output(ij)
        result = next((json.loads(x) for x in reversed(text.splitlines()) if x.startswith("{") and x.endswith("}")), None) \
            or {"error": f"the capture ended (exit {code}) without a result"}
        e = Q.read(self.work, ij["request"]) or {}
        if e.get("state") == "held":
            return  # the manager's hold stands
        e = Q.after_run(e, result, int(ij["arg"]), Q.next_batch((self.pools_fn or svpools.allowance)()))
        Q.write(self.work, ij["request"], e)
        log(f"{ij['request']}: inset run: {result.get('new', 0)} new, {e.get('panos')} of about {e.get('estPanos')}"
            f" ({e['state']}" + (f", waits until {e['waitUntil']}" if e.get("waitUntil") else "") + ")")
        self.inset_notes(e)

    def inset_republished(self, ij: dict, code: int) -> None:
        from . import insetq as Q
        self._inset_output(ij)
        e = Q.read(self.work, ij["request"]) or {}
        if code != 0:
            Q.write(self.work, ij["request"], {**e, "waitUntil": Q.next_day(),
                                               "reason": f"republish {ij['arg']} failed (exit {code}); again tomorrow"})
            log(f"{ij['request']}: inset republish {ij['arg']} failed (exit {code})")
            return
        if ij["rest"]:
            self.start_inset(e, "republish", ij["rest"])
            return
        e = {**e, "state": "republished", "republishedAt": now_iso()}
        e.pop("reason", None)
        Q.write(self.work, ij["request"], e)
        log(f"{ij['request']}: the tour is republished with its inset ({e.get('panos')} panoramas)")
        self.inset_notes(e)

    def request_status(self, rid: str) -> str | None:
        try:
            doc = self.fs.get(f"tourRequests/{rid}")
            return (doc or {}).get("data", {}).get("status")
        except Exception:  # noqa: BLE001
            return None

    def inset_notes(self, e: dict) -> None:
        """The request's and its library entry's inset note: replaced, or removed once the inset is in."""
        from . import insetq as Q
        try:
            doc = self.fs.get(f"tourRequests/{e['request']}")
            if not doc:
                return
            old = list(doc["data"].get("notes") or [])
            notes = [n for n in old if not str(n).startswith(Q.NOTE_PREFIXES)]
            if Q.note_for(e):
                notes.append(Q.note_for(e))
            if notes != old:
                self.fs.patch(f"tourRequests/{e['request']}", {"notes": notes}, mask=["notes"], update_time=doc["updateTime"])
            if doc["data"].get("status") == "done":
                self.library_notes(e["slug"], notes)
        except Exception as ex:  # noqa: BLE001  the note is a courtesy
            log(f"{e.get('request')}: the inset note could not be written ({type(ex).__name__}: {ex})")

    def flight_path(self, rid: str) -> Path:
        return self.work / "flights" / f"{rid}.json"

    def queue_flight(self, rid: str, req: dict, slug: str, title: str) -> str:
        """data/tourd/flights/<id>.json, the manager's queue: written once (a later pass never overwrites the
        manager's state, attempts or reason). Returns its path."""
        p = self.flight_path(rid)
        old = None
        try:
            old = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        if old and old.get("state") not in (None, "queued"):
            return str(p)
        jdir = self.shared / "data" / "journeys" / slug
        files = sorted(x.name for x in jdir.glob("camera-*")) if jdir.exists() else []
        ap = req["approval"]
        rec = {"request": rid, "slug": slug, "title": title, "mode": req.get("mode"),
               "droneUsd": ap["droneUsd"], "stopUsd": ap["droneStopUsd"],
               "cruiseMps": (req.get("options") or {}).get("droneCruiseMps"),
               "path": {"dir": str(jdir), "files": files},
               # The bridge's ground-probe readings, written beside the path file on the AirGPU machine: brought back
               # with the recording (engine/chasefilm.py --probes), they put the compass on the film's road.
               "bringBack": [f"{Path(x).stem}.probes.csv" for x in files if x.endswith(".bridge.json")],
               "queuedAt": (old or {}).get("queuedAt") or now_iso(),
               "state": "queued", "attempts": int((old or {}).get("attempts") or 0)}
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)
        return str(p)

    def flights(self, states=("queued", "flying", "failed", "held")) -> list[str]:
        """One line per flight in the queue (data/tourd/flights) in these states, oldest first: for the manager's
        heartbeat."""
        rows = []
        for f in sorted((self.work / "flights").glob("*.json")):
            try:
                fl = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                rows.append((None, f"{f.stem}  unreadable"))
                continue
            if fl.get("state") not in states:
                continue
            line = (f"{fl.get('request', f.stem)}  {fl.get('state')}  {fl.get('slug')}  ${float(fl.get('droneUsd') or 0):.2f} "
                    f"(stop ${float(fl.get('stopUsd') or 0):.2f})  queued {fl.get('queuedAt')}  attempts {int(fl.get('attempts') or 0)}"
                    + (f"  {fl['reason']}" if fl.get("reason") else ""))
            rows.append((fl.get("queuedAt") or "", line))
        return [line for _, line in sorted(rows, key=lambda r: r[0] or "")]

    def library_notes(self, slug: str, notes: list[str]) -> None:
        """The request's notes on its library entry (tours/<slug>.notes), so the library card carries them."""
        try:
            tour = self.fs.get(f"tours/{slug}")
            if tour is not None and tour["data"].get("notes") != notes:
                self.fs.patch(f"tours/{slug}", {"notes": notes}, mask=["notes"], update_time=tour["updateTime"])
        except Exception as e:  # noqa: BLE001 — the tour is in the library either way
            log(f"tours/{slug}: the notes could not be written ({type(e).__name__}: {e})")

    def _finish_go_old(self, job, stages, put, req, est, slug, title, result, rid) -> None:
        # A paid stage tourgen left undone that the approvals don't cover: wait for Approve, even when the tour
        # is already packaged without it (tourgen then upgrades the package, upload and library on the rerun).
        for k in req["skipStages"]:  # declined in the web app ("Continue without"): not waited for
            if not self._done(stages, k):
                put(k, state="skipped", detail="continued without it")
        unpaid = [k for k in ("clips", "drone") if not self._done(stages, k)
                  and not approvals_cover(est, req["approvals"], k, stage_need(stages, k))]
        fields = {"stages": stages}
        drone_led = (req.get("options") or {}).get("streetview") == "stops"
        if drone_led and next(s for s in stages if s["key"] == "drone").get("state") != "done":
            # The drone film carries a drone-led tour between its stops: it cannot finish without it.
            if "drone" in unpaid:
                need = stage_need(stages, "drone")
                need = float(est.get("droneUsd") or 0) if need is None else need
                put("drone", state="pending", needUsd=round(need, 2),
                    detail=f"waiting for approval of ${need:.2f}: the tour cannot finish without the drone film")
                for k in unpaid:
                    if k != "drone":
                        n2 = stage_need(stages, k)
                        n2 = float(est.get(k + "Usd") or 0) if n2 is None else n2
                        put(k, state="pending", detail=f"waiting for approval of ${n2:.2f}", needUsd=round(n2, 2))
                job.write({"stages": stages, "status": "awaiting_approval"}, GO_KEYS)
                log(f"{rid}: drone-led: awaiting approval of the drone flight")
            else:
                put("drone", state="blocked", detail="waiting for the drone flight: the tour cannot finish without it")
                job.write({"stages": stages, "status": "waiting_for_drone"}, GO_KEYS)
                log(f"{rid}: drone-led: waiting for the drone flight")
            return
        if self._done(stages, "library"):
            fields["result"] = result or {"slug": slug, "title": title}
        if unpaid:
            for k in unpaid:
                need = stage_need(stages, k)
                need = float(est.get(k + "Usd") or 0) if need is None else need
                put(k, state="pending", detail=f"waiting for approval of ${need:.2f}", needUsd=round(need, 2))
            job.write({**fields, "status": "awaiting_approval"}, GO_KEYS)
            log(f"{rid}: awaiting approval" + (" (the tour is in the library without it)" if "result" in fields else ""))
        elif self._done(stages, "library"):
            job.write({**fields, "status": "done"}, GO_KEYS)
            log(f"{rid}: done ({fields['result']['slug']})")
        else:
            job.write({"stages": stages}, GO_KEYS)
            log(f"{rid}: tourgen stopped short of the library; stages left as it reported them")

    def slug_record(self, rid: str) -> dict:
        rec = self._load(rid, "slug.json") if ID_RE.match(rid) else None
        return rec if isinstance(rec, dict) else {}

    def run_dir(self, rid: str) -> Path:
        """Where tourgen's job, status and state for the request's current slug live: the request's folder for its
        first slug, runs/<slug> under it for a later one (the stops changed after a capture)."""
        d = self.work / rid
        sub = self.slug_record(rid).get("dir")
        return d / sub if isinstance(sub, str) and sub and ".." not in sub else d

    def has_tour_work(self, rid: str, slug: str) -> bool:
        """Whether a capture, clips or a package already exist for this slug: its Rail placed (rails/<slug>.json),
        or tourgen's state showing the capture, the clips or the package begun."""
        if (self.shared / "rails" / f"{slug}.json").exists():
            return True
        try:
            st = json.loads((self.run_dir(rid) / "state.json").read_text(encoding="utf-8")).get("stages") or {}
        except (OSError, ValueError, AttributeError):
            st = {}
        return any((st.get(k) or {}).get("state") in ("done", "running", "blocked", "error")
                   for k in ("streetview", "clips", "package"))

    def pick_slug(self, rid: str, title: str, ids: list[str]) -> str:
        """The tour's slug for this Go. The one it has stays (the Rail, the package and the Storage paths are named
        by it), unless the ticked stops differ from those its capture, clips or package were made for: then a
        fresh slug (the same title, a suffix from the stops) with its own run folder, tourgen's stages from pending
        there, and the old slug's folder, Rail and captures left untouched (panoramas with the same ids come from
        the capture's own cache)."""
        ids = sorted(ids)
        rec = self.slug_record(rid)
        cur = rec.get("slug") or self.known_slug(rid) or tour_slug(title, rid)
        saved = self._load(rid, "stops.json")
        old = sorted(str(s.get("id")) for s in saved if isinstance(s, dict)) if isinstance(saved, list) else None
        if old is not None and old != ids and self.has_tour_work(rid, cur):
            import hashlib
            new = f"{tour_slug(title, rid)}-{hashlib.sha1('|'.join(ids).encode()).hexdigest()[:5]}"
            if new == cur:
                return cur
            self._save(rid, "slug.json", {"slug": new, "stopIds": ids, "dir": f"runs/{new}",
                                          "previous": [*rec.get("previous", []), {"slug": cur, "stopIds": old,
                                                                                 "dir": rec.get("dir") or ""}]})
            (self.jobdir(rid) / "runs" / new).mkdir(parents=True, exist_ok=True)
            log(f"{rid}: the stops changed after {cur}'s capture: a new slug {new}; {cur} is left as it is")
            return new
        if rec.get("slug") != cur or rec.get("stopIds") != ids:
            self._save(rid, "slug.json", {**rec, "slug": cur, "stopIds": ids, "dir": rec.get("dir") or ""})
        return cur

    def known_slug(self, rid: str) -> str | None:
        """The slug an earlier Go of this request gave its tour (slug.json, else job.json, else rail-in.json): kept,
        since the Rail, the package and the Storage paths are named by it."""
        rec = self.slug_record(rid)
        if isinstance(rec.get("slug"), str) and rec["slug"]:
            return slugify(rec["slug"], 200)
        for name in ("job.json", "rail-in.json"):
            v = self._load(rid, name) if ID_RE.match(rid) else None
            if isinstance(v, dict) and isinstance(v.get("slug"), str) and v["slug"]:
                return slugify(v["slug"], 200)
        return None

    def running_tourgen(self, rid: str) -> dict | None:
        """A tourgen running for this request: its live lock, else (a run from before the lock) a python process
        running engine.tourgen on this request's job file. None when none runs (a stale lock is ignored and
        overwritten by the next start)."""
        d = self.work / rid
        lk = live_lock(d)
        if lk:
            return lk
        jobfile = self.run_dir(rid) / "job.json"
        pids = self.scan_fn(jobfile) if jobfile.exists() else []
        for pid in pids:
            created = proc_created(pid)
            if created is None:
                continue
            # Unknown start line: the run's first line is its estimate, so relay from the last estimate line.
            recs = status_lines(jobfile.parent / "status.jsonl")
            offset = max((i for i, r in enumerate(recs) if r.get("key") == "estimate"), default=0)
            lk = {"pid": pid, "created": created, "offset": offset, "started": "before the lock", "job": str(jobfile)}
            write_lock(d, lk)
            return lk
        return None

    def reconcile(self) -> int:
        """At start: bring requests left in error, rendering or estimating to their true state.
        - a tourgen still running for one: back to rendering and adopted (the poll's resume relays it);
        - its status.jsonl ends with the library done and a result: stages from the file (last line per stage),
          status done, or awaiting_approval when a paid stage is undone and not approved;
        - anything else is left as it is. Never starts a tourgen. Returns how many it changed."""
        n = 0
        for doc in self.fs.query("tourRequests", ("error", "rendering", "estimating")):
            try:
                n += self.reconcile_doc(doc)
            except Exception as e:  # one request must not stop the runner
                log(f"{doc['id']}: reconcile failed: {type(e).__name__}: {e}")
        return n

    def reconcile_doc(self, doc: dict) -> int:
        rid, data = doc["id"], doc["data"]
        if not ID_RE.match(rid):
            return 0
        d = self.work / rid
        if self.running_tourgen(rid):
            if data.get("status") == "error":
                job = self.take(doc, "rendering")
                if job:
                    job.write({"error": None}, GO_KEYS)
                    log(f"{rid}: a tourgen is still running for it: back to rendering, to be adopted")
                    return 1
            return 0
        recs = status_lines(self.run_dir(rid) / "status.jsonl")
        later = [k for k, _ in STAGES if k not in OWN_STAGES]
        last = {r["key"]: r for r in recs if r.get("key") in later and r.get("state") in STAGE_STATES}
        result = next((r for r in reversed(recs) if r.get("key") == "result" and r.get("slug")), None)
        if not result or (last.get("library") or {}).get("state") != "done":
            return 0
        stages = stage_list(data.get("stages"))
        if not stages:
            stages = [{"key": k, "label": lab, "state": "done" if k in OWN_STAGES else "pending", "detail": ""} for k, lab in STAGES]
        stages = [dict(x) for x in stages]
        for x in stages:
            r = last.get(x["key"])
            if r:
                x.update(state=r["state"], detail=str(r.get("detail") or "")[:300])
                if isinstance(r.get("progress"), (int, float)):
                    x["progress"] = round(max(0.0, min(1.0, float(r["progress"]))), 4)
                if r["state"] in ("done", "error", "skipped") and r.get("at"):
                    x["finishedAt"] = r["at"]
        try:
            ap = clean(data)["approvals"]
        except BadRequest:
            ap = {}
        est = tourgen_estimate(recs) or data.get("estimate") or {}
        for x in stages:  # needUsd: from tourgen's last line for the stage, only while it waits for approval
            r = last.get(x["key"])
            if r and isinstance(r.get("needUsd"), (int, float)) and r["state"] in ("blocked", "pending"):
                x["needUsd"] = round(float(r["needUsd"]), 2)
            elif r:
                x.pop("needUsd", None)
        st_of = {x["key"]: x["state"] for x in stages}
        unpaid = [k for k in ("clips", "drone") if st_of[k] not in ("done", "skipped", "error")
                  and not approvals_cover(est, ap, k, stage_need(stages, k))]
        for x in stages:
            if x["key"] in unpaid:
                need = stage_need(stages, x["key"])
                need = float(est.get(x["key"] + "Usd") or 0) if need is None else need
                x.update(state="pending", detail=f"waiting for approval of ${need:.2f}", needUsd=round(need, 2))
        status = "awaiting_approval" if unpaid else "done"
        res = {"slug": str(result["slug"])[:120], "title": str(result.get("title") or (data.get("result") or {}).get("title") or "")[:200]}
        new_est = est if est and est != data.get("estimate") else None  # tourgen's, in place of a rough or stale one
        if data.get("status") == status and data.get("stages") == stages and data.get("result") == res \
                and not data.get("error") and new_est is None:
            return 0
        job = self.take(doc)
        if not job:
            return 0
        job.write({"stages": stages, "status": status, "result": res, "error": None,
                   **({"estimate": new_est} if new_est else {})}, GO_KEYS)
        self.attempted.add(rid)  # reconciled: not resumed by this runner
        log(f"{rid}: reconciled from status.jsonl: {data.get('status')} -> {status}")
        return 1

    def check(self) -> tuple[bool, list[str]]:
        """Whether anything is mid-run, for "is it safe to restart the runner?". Local only: tourgen locks
        and processes, and runners/pc's busyWith (one read). Returns (idle, lines)."""
        lines, busy = [], False
        for d in sorted(p for p in self.work.iterdir() if p.is_dir()) if self.work.exists() else []:
            lk = live_lock(d)
            rd = self.run_dir(d.name) if ID_RE.match(d.name) else d
            pids = [] if lk else [p for p in self.scan_fn(rd / "job.json") if proc_created(p) is not None] \
                if (rd / "job.json").exists() else []
            if lk or pids:
                busy = True
                pid = lk["pid"] if lk else pids[0]
                recs = status_lines(rd / "status.jsonl")
                cur = next((r for r in reversed(recs) if r.get("key") in [k for k, _ in STAGES]), {})
                if lk and lk.get("review"):
                    lines.append(f"{d.name}: tourgen pid {pid} working out a review estimate (free). A restart is "
                                 "safe: the next Go stops it and runs the tour.")
                else:
                    lines.append(f"{d.name}: tourgen pid {pid} running ({cur.get('key', '?')} {cur.get('state', '')}: "
                                 f"{str(cur.get('detail') or '')[:80]}). A restart is safe: the new runner adopts it.")
        try:
            pc = (self.fs.get("runners/pc") or {}).get("data") or {}
        except Exception as e:
            pc = {}
            lines.append(f"runners/pc could not be read ({type(e).__name__})")
        at = parse_iso(pc.get("at"))
        if pc.get("busyWith") and at and self.clock() - at < STALE_S and not any(ln.startswith(str(pc["busyWith"])) for ln in lines):
            busy = True
            lines.append(f"{pc['busyWith']}: the runner is in its own stages (geocode, route, stops, rail or narration). "
                         "A restart redoes that stage: free, about a minute.")
        if not busy:
            lines.append("nothing is mid-run: safe to restart")
        lines += self.request_lines(running=[ln.split(":", 1)[0] for ln in lines])
        return not busy, lines

    def request_lines(self, running: list[str]) -> list[str]:
        """Each local request's status as Firestore has it (one batched read), for --check: job.json in a request's
        folder is the request as handed to tourgen at Go time and keeps "rendering" for good (2026-11-24). A request
        in rendering or estimating with nothing running for it is marked stale."""
        ids = sorted(p.name for p in self.work.iterdir()
                     if p.is_dir() and ID_RE.match(p.name) and p.name not in NOT_REQUEST_DIRS) if self.work.exists() else []
        if not ids:
            return []
        try:
            docs = self.fs.batch_get([f"tourRequests/{i}" for i in ids], ["status", "updatedAt", "result"])
        except Exception as e:
            return [f"request statuses could not be read ({type(e).__name__})"]
        out = ["requests, as Firestore has them:"]
        for i in ids:
            d = docs.get(f"tourRequests/{i}")
            if d is None:
                out.append(f"  {i}: no request in Firestore (a local test or a deleted request)")
                continue
            st = str(d.get("status") or "?")
            slug = (d.get("result") or {}).get("slug") if isinstance(d.get("result"), dict) else None
            note = " (nothing runs for it: stale; --reconcile settles one whose run finished)" \
                if st in ("rendering", "estimating") and i not in running else ""
            out.append(f"  {i}: {st}, updated {d.get('updatedAt') or '?'}" + (f", {slug}" if slug else "") + note)
        return out

    def retitle(self, rid: str, title: str | None = None, dry_run: bool = False) -> dict:
        """Give an existing tour the short title (tour_title of its request's From and To) everywhere it shows,
        keeping its slug: the Rail (tourd's and rails/<slug>.json, kept identical), the package's embedded Rail,
        the web manifest (uploaded again, manifest.json only), tourgen's state, tours/<slug> and the request's
        result.title. Returns what it changed."""
        if not ID_RE.match(rid):
            raise BadRequest("bad request id")
        doc = self.fs.get(f"tourRequests/{rid}")
        if doc is None:
            raise BadRequest(f"no request {rid}")
        data = doc["data"]
        req = clean(data)
        title = title or tour_title(req["from"]["text"], req["to"]["text"], lang=req.get("lang") or "en")
        slug = (data.get("result") or {}).get("slug") or self.known_slug(rid)
        if not slug:
            raise BadRequest("the request has no tour yet")
        slug = slugify(slug, 200)
        w = self.work / rid
        files = [(w / "rail.json", ["title"]), (w / "rail-in.json", ["title"]), (w / "job.json", ["title"]),
                 (self.shared / "rails" / f"{slug}.json", ["title"]),
                 (self.shared / "data" / "packages" / f"{slug}-streetview" / "package.json", ["rail", "title"]),
                 (self.shared / "data" / "web" / slug / "manifest.json", ["title"]),
                 (w / "tourgen" / "state.json", ["manifest", "title"]), (w / "tourgen" / "state.json", ["result", "title"])]
        changed = []
        for f, keypath in files:
            if not f.exists():
                continue
            raw = f.read_text(encoding="utf-8")
            obj = json.loads(raw)
            node = obj
            for k in keypath[:-1]:
                node = node.get(k) if isinstance(node, dict) else None
            if not isinstance(node, dict) or keypath[-1] not in node or node[keypath[-1]] == title:
                continue
            old = node[keypath[-1]]
            node[keypath[-1]] = title
            changed.append({"file": str(f), "key": ".".join(keypath), "from": old})
            if not dry_run:
                indent = 1 if raw.startswith("{\n") else None
                tmp = f.with_name(f.name + ".retitle.tmp")
                tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=indent), encoding="utf-8")
                tmp.replace(f)
        out = {"request": rid, "slug": slug, "title": title, "files": changed, "uploaded": None, "firestore": []}
        if dry_run:
            return out
        if (self.shared / "data" / "web" / slug / "manifest.json").exists():
            if self.upload_fn:
                out["uploaded"] = self.upload_fn(slug)
            else:
                cmd = [sys.executable, "-m", "engine.webupload", slug, "--data", str(self.shared / "data"), "--only", "manifest.json"]
                r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=600)
                out["uploaded"] = {"cmd": " ".join(cmd), "rc": r.returncode, "log": (r.stdout + r.stderr).strip()[-400:]}
        tour = self.fs.get(f"tours/{slug}")
        if tour is not None and tour["data"].get("title") != title:
            self.fs.patch(f"tours/{slug}", {"title": title}, mask=["title"], update_time=tour["updateTime"])
            out["firestore"].append(f"tours/{slug}.title")
        res = dict(data.get("result") or {"slug": slug})
        if res.get("title") != title:
            res["title"] = title
            self.fs.patch(f"tourRequests/{rid}", {"result": res}, mask=["result"], update_time=doc["updateTime"])
            out["firestore"].append(f"tourRequests/{rid}.result.title")
        return out

    def relang(self, rid: str, lang: str = "en", dry_run: bool = False, tags_fn=None, model_fn=None, encode_fn=None) -> dict:
        """Give a packaged tour's stops and videos their names in the viewer's language, in place (engine/relang.py):
        the stops, the Rail copies, the package's Rail, the web manifest, the videos file, the local request copy
        and the request's candidates; narration spoken again where its text changed. Uploads manifest.json and
        narration/ only. A dry run asks no model (the fallback names) and writes nothing. Returns what it did."""
        from . import relang as RL
        from . import stopvideos as SV
        if not ID_RE.match(rid):
            raise BadRequest("bad request id")
        if not isinstance(lang, str) or not LANG_RE.match(lang):
            raise BadRequest("lang must be a BCP 47 language code such as en")
        doc = self.fs.get(f"tourRequests/{rid}")
        if doc is None:
            raise BadRequest(f"no request {rid}")
        data = doc["data"]
        slug = (data.get("result") or {}).get("slug") or self.known_slug(rid)
        if not slug:
            raise BadRequest("the request has no tour yet")
        slug = slugify(slug, 200)
        w = self.work / rid
        stops = json.loads((w / "stops.json").read_text(encoding="utf-8"))
        vpath = SV.videos_path(self.shared / "data", slug)
        vdoc = json.loads(vpath.read_text(encoding="utf-8")) if vpath.exists() else None
        if model_fn is None and not dry_run:
            model_fn = lambda places, vids, lg: RL.model_names(places, vids, lg)  # noqa: E731
        p = RL.plan(stops, vdoc, lang, tags_fn, None if dry_run else model_fn)
        before = {s["id"]: RL.narration_text(s) for s in stops}
        web = self.shared / "data" / "web" / slug
        files = [w / "stops.json", w / "rail-in.json", w / "rail.json", w / "job.json", self.shared / "rails" / f"{slug}.json",
                 self.shared / "data" / "packages" / f"{slug}-streetview" / "package.json", web / "manifest.json", vpath,
                 # the minimap's labels: the journey's inlay.json and the package's copy of it
                 self.shared / "data" / "journeys" / slug / "inlay.json", web / "inlay.json"]
        out = {"request": rid, "slug": slug, "lang": lang, "names": [], "videos": p["videos"], "model": p["model"],
               "files": [], "narration": [], "uploaded": None, "firestore": []}
        for orig, e in p["stops"].items():
            if e["by"] != "kept":
                out["names"].append({"before": orig, "after": e["title"], "by": e["by"]})

        def save(f: Path, obj, raw: str) -> None:
            tmp = f.with_name(f.name + ".relang.tmp")
            tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1 if raw.startswith("{\n") or raw.startswith("[\n") else None),
                           encoding="utf-8")
            tmp.replace(f)

        objs = {}
        for f in files:
            if not f.exists():
                continue
            raw = f.read_text(encoding="utf-8")
            obj = json.loads(raw)
            n = RL.apply(obj, p)
            objs[f] = (obj, raw)
            if n:
                out["files"].append({"file": str(f), "changed": n})
                if not dry_run:
                    save(f, obj, raw)
        if dry_run:
            return out
        stops = objs[w / "stops.json"][0]
        changed = [s["id"] for s in stops if RL.narration_text(s) != before.get(s["id"])]
        if changed:
            narr = (self.narr_fn or (lambda st, o: narrate(st, o, lang)))(stops, w / "narration")
            self._save(rid, "narration.json", narr)
            mf = web / "manifest.json"
            if mf.exists():
                man = json.loads(mf.read_text(encoding="utf-8"))
                by_title = {s["title"]: k for k, s in enumerate(stops)}
                for ms in man.get("stops") or []:
                    k = by_title.get(ms.get("title"))
                    if k is None or stops[k]["id"] not in changed or not ms.get("narration"):
                        continue
                    wav = Path(narr[k]["wav"])
                    dst = web / ms["narration"]
                    if encode_fn:
                        encode_fn(wav, dst)
                    else:
                        from .webexport import ffmpeg
                        subprocess.run([ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(wav), "-c:a", "aac",
                                        "-b:a", "96k", str(dst)], check=True)
                    ms["narrationS"] = round(float(narr[k]["seconds"]), 2)
                    out["narration"].append({"stop": ms.get("i"), "text": narr[k]["text"], "seconds": ms["narrationS"]})
                save(mf, man, mf.read_text(encoding="utf-8"))
        if (web / "manifest.json").exists():
            if self.upload_fn:
                out["uploaded"] = self.upload_fn(slug)
            else:
                cmd = [sys.executable, "-m", "engine.webupload", slug, "--data", str(self.shared / "data"), "--only",
                       "manifest.json,narration/,inlay.json"]
                r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=600)
                out["uploaded"] = {"cmd": " ".join(cmd), "rc": r.returncode, "log": (r.stdout + r.stderr).strip()[-400:]}
        cands = data.get("candidates")
        if isinstance(cands, list) and RL.apply(cands, p):
            self.fs.patch(f"tourRequests/{rid}", {"candidates": cands}, mask=["candidates"], update_time=doc["updateTime"])
            out["firestore"].append(f"tourRequests/{rid}.candidates")
        return out

    def _kill(self) -> None:
        if self.proc and self.proc.poll() is None:
            if os.name == "nt":
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.proc.pid)], capture_output=True)
            else:
                kill_tree(self.proc.pid)

    # -- loop
    def start_heartbeat(self, interval: float = HEARTBEAT_S, deadline: float = HB_DEADLINE_S) -> threading.Event:
        """runners/pc every `interval` seconds on its own thread, whatever the main thread is doing
        (tourgen can run for an hour). Each beat runs in a worker thread joined for at most `deadline`:
        a call that hangs (DNS, TLS, gcloud) is left behind and the next beat goes on, up to HB_MAX_HUNG
        hung at once. Returns the event that stops it."""
        stop = threading.Event()
        hung: list[threading.Thread] = []

        def one():
            try:
                self.heartbeat()
            except Exception as e:
                log(f"heartbeat failed: {type(e).__name__}: {e}")

        def beat():
            while not stop.is_set():
                hung[:] = [t for t in hung if t.is_alive()]
                if len(hung) >= HB_MAX_HUNG:
                    log(f"heartbeat: {len(hung)} calls still hung; skipping a beat")
                else:
                    t = threading.Thread(target=one, daemon=True, name="tourd-heartbeat-call")
                    t.start()
                    t.join(deadline)
                    if t.is_alive():
                        hung.append(t)
                        log(f"heartbeat call still running after {deadline:g} s; the next beat goes on")
                stop.wait(interval)

        threading.Thread(target=beat, daemon=True, name="tourd-heartbeat").start()
        return stop

    def loop(self, poll_s: float = 2.0) -> None:
        stop = self.start_heartbeat()
        try:
            self.reconcile()
        except Exception as e:
            log(f"reconcile failed: {type(e).__name__}: {e}")
        last_slow = 0.0
        log(f"running as {self.host} ({VERSION}); polling every {poll_s:g} s when active, {IDLE_POLL_S} s idle")
        try:
            while True:
                slow = self.clock() - last_slow >= SLOW_POLL_S
                try:
                    self.poll_once(slow=slow)
                    if slow:
                        last_slow = self.clock()
                    try:
                        self.inset_tick()
                    except Exception as e:  # noqa: BLE001  the inset never stops the runner
                        log(f"inset: {type(e).__name__}: {e}")
                    if self.poll_failures:
                        log(f"polling again after {self.poll_failures} failure(s) in a row")
                        self.poll_failures = 0
                except Exception as e:
                    # Firestore or the Google login down (2026-11-20: "Authentication backend unavailable"): keep
                    # polling, backing off from 10 s to 5 min; the 1st, 2nd, 3rd and every 10th failure logged.
                    self.poll_failures += 1
                    wait = poll_backoff(self.poll_failures)
                    if self.poll_failures <= 3 or self.poll_failures % 10 == 0:
                        log(f"poll failed ({self.poll_failures} in a row; next try in {wait:.0f} s): "
                            f"{type(e).__name__}: {str(e)[:300]}")
                    time.sleep(wait)
                hot = self.clock() - self.last_seen < HOT_S
                time.sleep(poll_s if hot else max(poll_s, IDLE_POLL_S))
        finally:
            stop.set()


def cpu_busy() -> bool:
    """Whether a live process holds data/locks/cpu.lock (engine/locks.py)."""
    from . import locks
    try:
        h = json.loads(locks.CPU_LOCK.read_text(encoding="utf-8"))
        return locks._alive(int(h.get("pid", -1)))
    except (OSError, ValueError, TypeError):
        return False


def poll_backoff(failures: int) -> float:
    """Seconds to wait after this many poll failures in a row: 10, 20, 40, ... up to 300."""
    return float(min(300, 10 * 2 ** max(0, failures - 1)))


REACH_KEYS = ("standLat", "standLon", "reachM", "approach", "spurM", "addedM", "adds", "siteM", "excursionS")


def narration_in_rail_order(narr: list, rail_path: Path) -> list:
    """The narration records in the Rail's stop order (by s on the BUILT route): the package pairs the i-th wav with
    the i-th stop by s (engine/webexport.py), while tourd narrates its stops list in visiting order as it ticked them
    (an alternative's own order, or by s along the direct route with stopreach's swaps applied only on the road).
    Matched on stopId; records without one, or a missing Rail, keep the order they came in."""
    try:
        rail = json.loads(Path(rail_path).read_text(encoding="utf-8"))
        ids = [st.get("id") for st in sorted(rail.get("stops") or [], key=lambda x: float(x.get("s") or 0))]
    except (OSError, ValueError, TypeError):
        return narr
    pos = {i: k for k, i in enumerate(ids)}
    if not isinstance(narr, list) or not all(isinstance(n, dict) and n.get("stopId") in pos for n in narr):
        return narr
    return sorted(narr, key=lambda n: pos[n["stopId"]])


def with_reach(stops: list[dict], go: dict | None) -> list[dict]:
    """The stops with where the built route stands for each (engine/stopreach.py), when it was built so."""
    by = {s["id"]: s for s in (go or {}).get("stops") or []}
    return [{**s, **{k: by[s["id"]][k] for k in REACH_KEYS if k in by.get(s["id"], {})}} for s in stops]


def _route_line(path: dict | None, max_pts: int = 500) -> list[dict]:
    """Simplified [{lat, lon}, ...] polyline of a GraphHopper/OSRM path for the Firestore request document."""
    coords = ((path or {}).get("points") or {}).get("coordinates") or []
    if not coords:
        return []
    from . import tourstops
    pts = tourstops.simplify_latlon([(float(c[1]), float(c[0])) for c in coords], max_pts)
    return [{"lat": round(la, 6), "lon": round(lo, 6)} for la, lo in pts]


def route_built(go: dict) -> dict:
    """The request's `routeBuilt`: the route through the stops as built (including its simplified polyline)."""
    from . import stopreach
    return {"lengthM": round(float(go["path"]["distance"]), 1), "directM": go.get("directM"), "addedM": go.get("addedM"),
            "engine": go.get("engine"), "orderNote": go.get("orderNote"),
            "line": _route_line(go.get("path"), 500),
            "stops": [{"id": s["id"], "where": stopreach.where(s), **{k: s[k] for k in REACH_KEYS if k in s}}
                      for s in go.get("stops") or []]}


def narrate(stops: list[dict], out: Path, lang: str = "en") -> list[dict]:
    """Narration from the stops' names (in the viewer's language) and blurbs: SAPI (engine/audio.py), one wav per
    stop, in a voice of that language when one is installed (else the default English voice, noted per clip)."""
    from . import audio
    out.mkdir(parents=True, exist_ok=True)
    try:
        voice, own = audio.voice_for(lang)
    except audio.NoVoice as e:  # the stops keep their words on the screen, and time to read them
        log(f"stories without sound: {e}")
        voice, own = None, True
    res = []
    for i, s in enumerate(stops):
        text = ". ".join(x.strip().rstrip(".") for x in (s.get("title") or "", s.get("blurb") or "") if x.strip()) + "."
        dst = out / f"{i:02d}.wav"
        if voice:
            shutil.copyfile(audio.tts(text, voice), dst)
        else:
            audio.silence(dst, len(text) / 15)
        res.append({"stopId": s["id"], "text": text, "wav": str(dst), "seconds": round(len(audio.read_wav(dst)) / audio.SR, 2),
                    "lang": lang, "voice": voice or "none", **({} if own else {"voiceNote": f"no {lang} voice installed"})})
    return res


def rail_stage(d: Path) -> int:
    """Inside the subprocess (JE_METRIC_CRS set for the route's UTM zone): write rail.json."""
    from . import rail as R
    from .tourroute import fill_elevation
    inp = json.loads((d / "rail-in.json").read_text(encoding="utf-8"))
    go = json.loads((d / "route-go.json").read_text(encoding="utf-8"))
    path = go["path"]
    ele_src = fill_elevation(path)
    stops = [{"id": s["id"], "title": s["title"], "lat": s["lat"], "lon": s["lon"], "caption": s.get("blurb") or "",
              "story": "", "spoken": {"text": ". ".join(x for x in (s["title"], s.get("blurb") or "") if x)},
              "source": s.get("source"), "sourceUrl": s.get("sourceUrl"), "kind": s.get("kind"),
              **({"titleOriginal": s["titleOriginal"], "titleLang": s.get("titleLang")} if s.get("titleOriginal") else {}),
              **{k: s[k] for k in REACH_KEYS if k in s}}
             for s in inp["stops"]]
    endpoints = {"origin": {**go["from"], "query": inp["request"]["from"]["text"] or go["from"].get("displayName", "")},
                 "destination": {**go["to"], "query": inp["request"]["to"]["text"] or go["to"].get("displayName", "")}}
    srcs = sorted({s.get("source") for s in inp["stops"] if s.get("source")})
    attribution = ["Route and map data © OpenStreetMap contributors (ODbL)", f"Routing: {go['engine']}",
                   f"Elevation: {'SRTM via GraphHopper' if ele_src == 'router' else 'Re:Earth terrain heights'}"]
    if "Wikipedia" in srcs:
        attribution.append("Stop texts: Wikipedia (CC BY-SA 4.0), linked per stop")
    if "Explore Baltimore Heritage" in srcs:
        attribution.append("Stories: Explore Baltimore Heritage, linked per stop")
    if "OpenStreetMap" in srcs:
        attribution.append("Stop features: OpenStreetMap contributors (ODbL)")
    seeds = [{"source": s.get("source"), "id": s["id"], "name": s["title"], "role": "stop", "url": s.get("sourceUrl")}
             for s in inp["stops"]]
    router_meta = {"engine": go["engine"], "profile": inp["mode"], "viaStops": go.get("vias", 0), "elevation": ele_src}
    stats = {"why": f"Generated tour ({inp['mode']}); stops proposed from the prompt and chosen in the web app."}
    out = R.write(inp["request"], endpoints, path, router_meta, stops, seeds, stats, inp["slug"], attribution=attribution)
    out["title"] = inp["title"]
    out["metricCrs"] = os.environ.get("JE_METRIC_CRS")
    (d / "rail.json").write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"rail": str(d / "rail.json"), "samples": len(out["samples"]), "stops": len(out["stops"])}))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--once", action="store_true", help="poll once, handle what is there, write one heartbeat, exit")
    ap.add_argument("--dry-run", action="store_true", help="read and plan, write nothing to Firestore")
    ap.add_argument("--poll-seconds", type=float, default=2.0)
    ap.add_argument("--tourgen-root")
    ap.add_argument("--hold", action="store_true", help="run route, stops, rail and narration, then hold: never start tourgen")
    ap.add_argument("--no-spend", action="store_true", help="pass --no-spend to tourgen: no paid stage whatever the approvals")
    ap.add_argument("--check", action="store_true",
                    help="say whether anything is mid-run (is it safe to restart the runner?); exit 0 idle, 1 busy")
    ap.add_argument("--reconcile", action="store_true", help="bring error/rendering requests to their true state, then exit")
    ap.add_argument("--retitle", metavar="REQUEST_ID", help="give an existing tour the short title everywhere (slug kept)")
    ap.add_argument("--title", help="with --retitle: this title instead of the computed one")
    ap.add_argument("--relang", metavar="REQUEST_ID",
                    help="give a packaged tour's stops and videos their names in --lang (originals kept beside them); "
                         "uploads manifest.json and narration/ only")
    ap.add_argument("--lang", default="en", help="with --relang: the viewer's language (BCP 47, default en)")
    ap.add_argument("--flights", action="store_true",
                    help="list the drone flight queue (data/tourd/flights): queued, flying, failed and held, one line each")
    ap.add_argument("--insets", action="store_true",
                    help="list the dense inset queue (data/tourd/insets): each tour's capture, one line each")
    ap.add_argument("--rail-stage", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    if a.rail_stage:
        return rail_stage(Path(a.rail_stage))
    if a.insets:  # no Firestore: the queue is files
        from . import insetq
        es = insetq.entries(WORK)
        print("\n".join(insetq.line(e) for e in es) if es else "no insets queued")
        return 0
    if a.flights:  # no Firestore: the queue is files
        lines = Runner.flights(type("Q", (), {"work": WORK})())
        print("\n".join(lines) if lines else "no flights queued, flying or held")
        return 0
    r = Runner(Firestore(), hb_fs=Firestore(timeout=15), dry_run=a.dry_run, tourgen_root=Path(a.tourgen_root) if a.tourgen_root else None,
               no_spend=a.no_spend, hold=a.hold)
    if a.check:
        idle, lines = r.check()
        print("\n".join(lines))
        return 0 if idle else 1
    if a.reconcile:
        log(f"reconciled {r.reconcile()} request(s)")
        return 0
    if a.retitle:
        print(json.dumps(r.retitle(a.retitle, a.title, dry_run=a.dry_run), indent=1, ensure_ascii=False))
        return 0
    if a.relang:
        print(json.dumps(r.relang(a.relang, a.lang, dry_run=a.dry_run), indent=1, ensure_ascii=False))
        return 0
    if a.once:
        r.reconcile()
        r.heartbeat()
        n = r.poll_once(slow=True)
        log(f"handled {n} request(s); {r.fs.reads} reads, {r.fs.writes} writes")
        return 0
    r.loop(max(1.0, a.poll_seconds))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
