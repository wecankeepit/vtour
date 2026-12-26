"""The monthly ledger for Google Photorealistic 3D Tiles root requests (sessions), and the session-window arithmetic.

Billing, read on Google's own pages 2026-11-30 (none of them shows a last-updated date):
- SKU: "Map Tiles API: Photorealistic 3D Tiles" (Enterprise). Billable event on the SKU page: "Request that returns a
  3D tile". https://developers.google.com/maps/billing-and-pricing/sku-details/maps.md.txt
  NOT STATED ON ANY OF THE PAGES: that the root tileset request is the event, or that child tile requests are free.
  The evidence that it is the root request (Cloud Monitoring, serviceruntime.googleapis.com/api/request_count, service
  tile.googleapis.com, project your-maps-project-id, 2026-11-01 to 2026-11-30): ThreeDTilesService.GetRootTileset 380
  (2xx) + 67 (3xx) + 54 (4xx), against ThreeDTilesService.GetFile 763,753 (2xx). Child tiles cannot be billed at
  $6 per 1,000 or the month would have cost thousands, so the root request is the billed event; the 288 events the
  console showed after the 281-launch Baltimore tour fit too. This ledger counts root requests and nothing else, and
  `sync` raises its month count to Google's own (2xx + 3xx, to be conservative).
- The Maps keys of the globe app and of this project are ONE Google project (your-maps-project-id), so Google's count
  already includes the globe app's photoreal map: after a sync the 900 stop is real, not an estimate.
- Session: "Timed session tokens allow for up to three hours of renderer tile requests from a single root tileset
  request" (usage page) and "at least three hours ... After reaching this limit, you must make another root tileset
  request" (3D Tiles page). https://developers.google.com/maps/documentation/tile/usage-and-billing and
  https://developers.google.com/maps/documentation/tile/3d-tiles . We renew after SESSION_RENEW_S (2.5 hours).
- Free amount: 1,000 a month for the SKU, then $6.00 per 1,000 up to 100,000.
  https://developers.google.com/maps/billing-and-pricing/pricing (section "Maps - 3D Tiles") and the overview page's
  "1,000 free calls / mo per SKU". The month resets "on the first day of each month, at midnight Pacific US time"
  (engine/quotaday.py).
- Per project or per billing account: the overview and pricing pages say Google "aggregates use for all projects linked
  to your billing account for the applicable month". So the free 1,000 is per BILLING ACCOUNT: the God's Eye View app's
  photoreal map (Cesium, same SKU) counts against the same allowance. This ledger cannot see that use, so its stop is
  90% (900), which leaves 100 for the app; it does not try to count the app's sessions.
  https://developers.google.com/maps/billing-and-pricing/overview
- The daily quota is separate and per project: root requests count against it ("Fee Threshold"), tile requests do not
  (usage page). 281 launches in a day or so is well under it.

The ledger: data/pools/tiles3d.json, {"months": {"YYYY-MM": n}, "log": [last entries]}, the Pacific month. A root request
is DEBITED BEFORE it is made (debit()) and refused, nothing loaded, when the month has no room under the stop. Every
caller goes through player/scripts/mesh_capture.mjs, which runs `python -m engine.tiles3d debit` before it opens the
page: one place, whatever started it (cesium_render, hybrid, splat_*). A debit counts even if the page then fails to
load (never under-counted). Several processes share the file through a lock file beside it.

    python -m engine.tiles3d status
    python -m engine.tiles3d debit --who cesium_render --purpose "chunks 1-40 of baltimore"   (exit 3 = refused)
    python -m engine.tiles3d add N --note "console count 2026-11-30"      (correct the month by N, may be negative)
    python -m engine.tiles3d sync       (month count := max(ours, Google's GetRootTileset 2xx+3xx); read-only; `debit` syncs
                                         first when the last sync is older than 15 minutes, a failed sync only warns)
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import quotaday

ROOT = Path(__file__).resolve().parents[1]
SHARED = Path(os.environ.get("JE_SHARED_ROOT") or ROOT)
POOLS_DIR = SHARED / "data" / "pools"
PATH = POOLS_DIR / "tiles3d.json"
FREE_PER_MONTH = 1000
STOP_PER_MONTH = 900            # 90% of the free amount, as svpools does; the rest is the app's share of the account
SESSION_GOOGLE_S = 3 * 3600     # what Google covers: "up to three hours" from the root request
SESSION_RENEW_S = 9000          # we renew after 2.5 hours: a 30 minute margin
LOG_KEEP = 60
PROJECT = os.environ.get("JE_TILES_PROJECT") or "your-maps-project-id"
# Projects whose root requests are OTHER callers' of the same free allowance: the cloud render workers' (engine/cloudrender.py)
# are meant to bill PROJECT (their relay names it as the quota project), but a worker that billed its own project would use a
# second billing account's free tier, which the owner ruled out, so sync adds this project's count too and the month's count
# can only rise by it.
EXTRA_PROJECTS = tuple(x for x in (os.environ.get("JE_TILES_EXTRA_PROJECTS") or "your-project-id").split(",") if x.strip())
MONITORING = "https://monitoring.googleapis.com/v3/projects"
SYNC_MAX_AGE_S = 900            # `debit` syncs first when the last sync is older than this
SYNC_CLASSES = ("2xx", "3xx")   # conservative: a redirect may be billed too
_lock = threading.Lock()


class Refused(RuntimeError):
    """The month has no room for another root request under our stop; nothing was requested."""


def _read(path: Path) -> dict:
    for k in range(40):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            return doc if isinstance(doc, dict) else {"months": {}, "log": []}
        except FileNotFoundError:
            return {"months": {}, "log": []}
        except (json.JSONDecodeError, PermissionError):   # a writer is swapping the file in
            time.sleep(0.05 * (k + 1))
    raise RuntimeError(f"{path} is unreadable")


def _write(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(doc, indent=1), encoding="utf-8")
    for k in range(40):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.05 * (k + 1))
    tmp.unlink(missing_ok=True)
    raise RuntimeError(f"{path} could not be replaced")


class _FileLock:
    """A lock file beside the ledger, so the CLI of two renderers never read-modify-write at once. An older one than
    STALE_S is a crashed holder's and is taken over."""
    STALE_S = 30.0

    def __init__(self, path: Path, wait_s: float = 20.0):
        self.path, self.wait_s = path.with_name(path.name + ".lock"), wait_s

    def __enter__(self):
        deadline = time.monotonic() + self.wait_s
        self.path.parent.mkdir(parents=True, exist_ok=True)
        while True:
            try:
                fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.close(fd)
                return self
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > self.STALE_S:
                        self.path.unlink(missing_ok=True)
                        continue
                except OSError:
                    pass
                if time.monotonic() > deadline:
                    raise RuntimeError(f"{self.path} stayed locked for {self.wait_s:g} s")
                time.sleep(0.05)

    def __exit__(self, *exc):
        self.path.unlink(missing_ok=True)


class Ledger:
    def __init__(self, path: Path | None = None, stop: int = STOP_PER_MONTH, clock=quotaday.month):
        self.path, self.stop, self.clock = Path(path or PATH), int(stop), clock

    def used(self) -> int:
        """Root requests this (Pacific) month."""
        return int(_read(self.path)["months"].get(self.clock(), 0))

    def left(self) -> int:
        """Root requests left under our stop this month."""
        return max(0, self.stop - self.used())

    def room(self, n: int = 1) -> bool:
        return int(n) <= self.left()

    def debit(self, n: int = 1, who: str = "", purpose: str = "", now: datetime | None = None) -> int:
        """Count n root requests BEFORE they are made; Refused (and nothing written) when they do not fit under the
        stop. Returns the month's total after."""
        n = int(n)
        if n < 1:
            raise ValueError("n must be at least 1")
        with _lock, _FileLock(self.path):
            doc = _read(self.path)
            month = self.clock()
            used = int(doc["months"].get(month, 0))
            if used + n > self.stop:
                raise Refused(f"Google 3D Tiles month {month}: {used} of {self.stop} root requests used "
                              f"(free amount {FREE_PER_MONTH}, our stop {self.stop}); {n} more would pass it. "
                              f"Nothing was requested. The month turns over at midnight Pacific on the 1st.")
            doc["months"][month] = used + n
            doc.setdefault("log", []).append({
                "at": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "n": n, "who": str(who)[:60], "purpose": str(purpose)[:160], "month": month, "total": used + n})
            doc["log"] = doc["log"][-LOG_KEEP:]
            _write(self.path, doc)
            return used + n

    def adjust(self, n: int, note: str = "") -> int:
        """Correct this month's count by n (negative lowers it), e.g. to the Cloud console's figure."""
        with _lock, _FileLock(self.path):
            doc = _read(self.path)
            month = self.clock()
            total = max(0, int(doc["months"].get(month, 0)) + int(n))
            doc["months"][month] = total
            doc.setdefault("log", []).append({"at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                              "n": int(n), "who": "adjust", "purpose": str(note)[:160],
                                              "month": month, "total": total})
            doc["log"] = doc["log"][-LOG_KEEP:]
            _write(self.path, doc)
            return total

    def status(self) -> dict:
        used = self.used()
        return {"month": self.clock(), "used": used, "stop": self.stop, "free": FREE_PER_MONTH,
                "left": max(0, self.stop - used)}


def month_start_utc(now: datetime | None = None) -> datetime:
    """The UTC instant the current Pacific month began: 08:00Z on the 1st, 07:00Z in daylight time."""
    p = quotaday.pacific(now)
    probe = datetime(p.year, p.month, 1, 8, tzinfo=timezone.utc)
    return datetime(p.year, p.month, 1, tzinfo=timezone.utc) - timedelta(hours=quotaday.offset_hours(probe))


def monitoring_query(now: datetime | None = None) -> dict:
    """Query parameters for the month's request_count of tile.googleapis.com, summed over the whole month and grouped by
    method and response class."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    start = month_start_utc(now)
    period = max(60, int((now - start).total_seconds()) + 60)
    return {
        "filter": 'metric.type="serviceruntime.googleapis.com/api/request_count" AND '
                  'resource.type="consumed_api" AND resource.labels.service="tile.googleapis.com"',
        "interval.startTime": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "interval.endTime": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "aggregation.alignmentPeriod": f"{period}s",
        "aggregation.perSeriesAligner": "ALIGN_SUM",
        "aggregation.crossSeriesReducer": "REDUCE_SUM",
        "aggregation.groupByFields": ["resource.labels.method", "metric.labels.response_code_class"],
    }


def root_count(response: dict) -> int:
    """GetRootTileset requests in a Monitoring timeSeries.list answer, response classes 2xx and 3xx (a series with no
    class label counts too: never under-counted)."""
    total = 0
    for ts in (response or {}).get("timeSeries") or []:
        method = str(((ts.get("resource") or {}).get("labels") or {}).get("method") or "")
        if not method.endswith("GetRootTileset"):
            continue
        cls = ((ts.get("metric") or {}).get("labels") or {}).get("response_code_class")
        if cls and cls not in SYNC_CLASSES:
            continue
        for pt in ts.get("points") or []:
            v = pt.get("value") or {}
            total += int(v.get("int64Value") or v.get("doubleValue") or 0)
    return total


def gcloud_token() -> str:
    """An access token from the gcloud CLI. Never printed or logged."""
    exe = shutil.which("gcloud.cmd") or shutil.which("gcloud")
    if not exe:
        raise RuntimeError("gcloud is not installed")
    r = subprocess.run([exe, "auth", "print-access-token"], capture_output=True, text=True, timeout=60)
    tok = (r.stdout or "").strip()
    if r.returncode != 0 or not tok:
        raise RuntimeError("gcloud could not give an access token")
    return tok


def fetch_monitoring(now: datetime | None = None, token_fn=gcloud_token, opener=urllib.request.urlopen,
                     project: str | None = None) -> dict:
    """Google's month-to-date request counts for tile.googleapis.com (a read-only Cloud Monitoring REST call)."""
    qs = urllib.parse.urlencode(monitoring_query(now), doseq=True)
    req = urllib.request.Request(f"{MONITORING}/{project or PROJECT}/timeSeries?{qs}",
                                 headers={"Authorization": f"Bearer {token_fn()}", "User-Agent": "journey-engine-tiles3d/1"})
    try:
        with opener(req, timeout=60) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:   # the message never carries the token
        raise RuntimeError(f"Cloud Monitoring answered HTTP {e.code}") from None


def _fetch_for(fetch, now, project):
    """fetch(now) or fetch(now, project): a stand-in that takes only the time answers for the main project alone."""
    import inspect
    try:
        takes_project = "project" in inspect.signature(fetch).parameters or len(inspect.signature(fetch).parameters) > 1
    except (TypeError, ValueError):
        takes_project = False
    if takes_project:
        return fetch(now, project)
    if project != PROJECT:
        raise LookupError("this fetch answers for one project")
    return fetch(now)


def sync(ledger: "Ledger | None" = None, fetch=None, now: datetime | None = None, projects: tuple[str, ...] | None = None) -> dict:
    """Raise this month's count to Google's own (the larger of ours and theirs) and record when. Google's count is the sum of
    GetRootTileset over PROJECT and EXTRA_PROJECTS (the cloud workers' project), so a root request that landed on the wrong
    project still counts against the one allowance. Never raises: a failed sync of PROJECT (offline, no gcloud, not allowed)
    leaves the local count and says so in "warning"; an extra project that cannot be read is a warning and counts 0."""
    lg = ledger or Ledger()
    fetch = fetch or (lambda n, project=None: fetch_monitoring(n, project=project))
    names = [PROJECT, *[x for x in (EXTRA_PROJECTS if projects is None else projects) if x != PROJECT]]
    by_project: dict[str, int] = {}
    warnings: list[str] = []
    for i, name in enumerate(names):
        try:
            by_project[name] = root_count(_fetch_for(fetch, now, name))
        except LookupError:
            continue   # a stand-in fetch for one project: the others are not asked
        except Exception as e:  # noqa: BLE001 - any failure falls back to the local count
            if i == 0:
                return {"ok": False, "warning": f"3D Tiles ledger sync failed ({type(e).__name__}: {str(e)[:120]}); using the local count",
                        **lg.status()}
            warnings.append(f"{name}: {type(e).__name__}: {str(e)[:80]}")
    theirs = sum(by_project.values())
    with _lock, _FileLock(lg.path):
        doc = _read(lg.path)
        month = lg.clock()
        ours = int(doc["months"].get(month, 0))
        doc["months"][month] = max(ours, theirs)
        doc.setdefault("sync", {})[month] = {"at": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                             "google": theirs, "local": ours, "byProject": by_project}
        _write(lg.path, doc)
    return {"ok": True, "google": theirs, "local": ours, "byProject": by_project, **({"warnings": warnings} if warnings else {}),
            **lg.status()}


def last_sync_age_s(ledger: "Ledger", now: datetime | None = None) -> float | None:
    rec = (_read(ledger.path).get("sync") or {}).get(ledger.clock())
    if not rec:
        return None
    try:
        t = datetime.strptime(rec["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (KeyError, ValueError):
        return None
    return ((now or datetime.now(timezone.utc)) - t).total_seconds()


def session_plan(chunk_s: float, n_chunks: int, renew_s: float = SESSION_RENEW_S) -> dict:
    """How many consecutive chunks fit one session, and how many sessions n_chunks need, when one chunk takes about
    chunk_s seconds of wall time (render plus encode). A session is renewed before a chunk that would not finish
    inside renew_s, so a session holds at least one chunk."""
    per = max(1, int(renew_s // max(float(chunk_s), 1.0)))
    return {"chunksPerSession": per, "sessions": max(1, math.ceil(max(0, int(n_chunks)) / per)) if n_chunks else 0}


def group_chunks(indexes: list[int], chunk_s: float, renew_s: float = SESSION_RENEW_S) -> list[list[int]]:
    """Consecutive chunk indexes split into session groups by the same rule."""
    per = session_plan(chunk_s, len(indexes), renew_s)["chunksPerSession"]
    return [indexes[i:i + per] for i in range(0, len(indexes), per)]


def needs_renewal(age_s: float, chunk_s: float, renew_s: float = SESSION_RENEW_S) -> bool:
    """True when a session aged age_s should not start a chunk that takes chunk_s (with a 1.5x allowance)."""
    return age_s + 1.5 * float(chunk_s) > renew_s


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    d = sub.add_parser("debit")
    d.add_argument("--n", type=int, default=1)
    d.add_argument("--who", default="")
    d.add_argument("--purpose", default="")
    sub.add_parser("sync")
    a_ = sub.add_parser("add")
    a_.add_argument("n", type=int)
    a_.add_argument("--note", default="")
    a = ap.parse_args(argv)
    lg = Ledger()
    if a.cmd == "status":
        print(json.dumps(lg.status()))
        return 0
    if a.cmd == "add":
        print(json.dumps({**lg.status(), "used": lg.adjust(a.n, a.note)}))
        return 0
    if a.cmd == "sync":
        r = sync(lg)
        print(json.dumps(r))
        return 0 if r["ok"] else 4
    age = last_sync_age_s(lg)
    if age is None or age > SYNC_MAX_AGE_S:      # every caller goes through here, so each one gets Google's own count
        r = sync(lg)
        if not r["ok"]:
            print(f"WARNING: {r['warning']}")
    try:
        total = lg.debit(a.n, a.who, a.purpose)
    except Refused as e:
        print(f"REFUSED: {e}")
        return 3
    print(json.dumps({**lg.status(), "used": total}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
