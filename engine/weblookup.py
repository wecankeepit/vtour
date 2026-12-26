"""Web lookups for stop seeding through Parallel (parallel.ai), for what open map data cannot judge ("cheap",
"independent"). Off unless JE_PARALLEL=1 and PARALLEL_API_KEY is set. Every answer has a spend cap a run and a day,
and is kept for the day it was asked, no longer (their terms). A query that holds a street address or anything that
looks like an email address or a phone number is refused before it is sent.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from . import net

PERSONAL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+|\+?\d[\d\s().-]{8,}\d")



def site_of(result: dict) -> str:
    """A result's site: its URL's host, else its displayedUrl breadcrumb's first part ("www.eater.com › la")."""
    from urllib.parse import urlparse
    u = result.get("url")
    h = urlparse(u).netloc.lower() if u else str(result.get("displayedUrl") or "").split("›")[0].strip().lower()
    h = re.sub(r"^https?://", "", h).split("/")[0]
    return h[4:] if h.startswith("www.") else h


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load(p: Path, default):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _save(p: Path, obj) -> None:
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    net.write_atomic(p, json.dumps(obj, ensure_ascii=False))


PARALLEL_SWITCH = "JE_PARALLEL"
PARALLEL_API = "https://api.parallel.ai"
PARALLEL_KEY_NAME = "PARALLEL_API_KEY"
# Published prices (docs.parallel.ai/getting-started/pricing, read 2026-11-25), USD a request (extract: a URL).
PARALLEL_PRICES = {"places:fast": 0.001, "places:advanced": 0.005, "search:turbo": 0.001, "search:fast": 0.001,
                   "search:basic": 0.005, "search:advanced": 0.005, "search:extra_result": 0.001,
                   "extract:url": 0.001, "decisions": 0.001}
PARALLEL_RUN_CAP_USD = float(os.environ.get("JE_PARALLEL_RUN_CAP") or 0.25)   # a tour (one run's lookups); a
                                 # rerun may set a lower cap of its own (JE_PARALLEL_RUN_CAP), never a higher one
PARALLEL_RUN_CAP_USD = min(PARALLEL_RUN_CAP_USD, 0.25)
PARALLEL_DAY_CAP_USD = 1.00      # a day across runs (UTC days)
# Parallel's Customer Terms (2(b)(i), 2(c)(xi), 4(b)): an output is for the user who asked, and outputs of previous
# queries are not to be made available for future uses. Results are kept for the day they were asked (a run and its
# reruns that day), not 30/90 days.
PARALLEL_CACHE_DAYS = 1
STREET_RE = re.compile(r"\b\d{1,6}\s+(?:[NSEW]\.?\s+)?[A-Za-z][\w'-]*(?:\s+[A-Za-z][\w'-]*){0,3}\s+"
                       r"(?:st|street|ave|avenue|blvd|boulevard|rd|road|dr|drive|way|ln|lane|ct|court|pl|place|pkwy|"
                       r"parkway|hwy|highway|ter|terrace|cir|circle)\b", re.I)


def read_key(name: str, env_file: Path | None = None) -> str | None:
    """A secret by name: the environment, else the shared checkout's .env. Never printed or logged; None when absent."""
    v = os.environ.get(name)
    if v:
        return v.strip()
    p = env_file or Path(os.environ.get("JE_SHARED_ROOT") or Path(__file__).resolve().parents[1]) / ".env"
    try:
        for line in Path(p).read_text(encoding="utf-8").splitlines():
            k, sep, val = line.partition("=")
            if sep and k.strip() == name:
                return val.strip().strip('"').strip("'") or None
    except OSError:
        return None
    return None


def parallel_keepable(env: dict) -> dict:
    """What of a Parallel answer we keep at all (the manager, 2026-11-25, on their terms): the facts, never their
    text. A place's description is dropped; a Decisions citation keeps its URL and title, not its excerpts. This is
    what the same-day cache holds and what callers see."""
    env = dict(env)
    if isinstance(env.get("results"), list) and env["results"] and isinstance(env["results"][0], dict) and \
            ("latitude" in env["results"][0] or "opening_hours" in env["results"][0] or "name" in env["results"][0]):
        env["results"] = [{k: v for k, v in r.items() if k != "description"} for r in env["results"]]
    if isinstance(env.get("citations"), list):
        env["citations"] = [{k: v for k, v in c.items() if k in ("url", "title")} for c in env["citations"]
                            if isinstance(c, dict)]
    return env


def _parallel_post(url: str, body: dict, key: str, timeout: float = 60):
    """(status, json) for one POST; the key only in the x-api-key header, never in a URL, a log or an error."""
    import requests
    try:
        r = requests.post(url, json=body, timeout=timeout,
                          headers={"x-api-key": key, "Content-Type": "application/json",
                                   "User-Agent": "journey-engine/0.1 (personal non-commercial tour planner)"})
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, {"error": {"message": r.text[:200]}}
    except requests.RequestException as e:
        return 599, {"error": {"message": type(e).__name__}}


class ParallelLookup:
    """Parallel's Places, Search, Extract and Decisions for one run (a tour or a dry-run case). Off unless
    JE_PARALLEL=1; without PARALLEL_API_KEY every call answers "not available" (code no_key) and nothing is sent.
    Spend is priced before each request from the published rates and kept in data/cache/parallel-spend.json: a
    request that would pass the run's $0.25 or the day's $1.00 is not sent ("capped"). Queries carry kinds of place,
    town names and the shaping text only: one that looks like a street address, an email or a phone number, or names
    a string in `forbid` (the tour's A and B), is refused; coordinates within FORBID_M of a point in `forbid_points`
    (the endpoints) likewise."""

    FORBID_M = 500.0

    def __init__(self, data: Path, http=None, on: bool | None = None, clock=time.time, run_id: str | None = None,
                 forbid: list[str] | None = None, forbid_points: list[tuple[float, float]] | None = None,
                 key: str | None = None, cache_only: bool | None = None, **_):
        self.data = Path(data)
        self.http = http or _parallel_post
        self.on = os.environ.get(PARALLEL_SWITCH) == "1" if on is None else on
        self.clock = clock
        self.run_id = run_id or f"run-{int(clock())}"
        self.forbid = [f.lower() for f in (forbid or []) if f and len(f) >= 4]
        self.forbid_points = list(forbid_points or [])
        self._key = key
        self.cache_only = os.environ.get("JE_WEBLOOKUP_CACHE_ONLY") == "1" if cache_only is None else cache_only
        self.ledger_file = self.data / "cache" / "parallel-spend.json"
        self.cache_dir = self.data / "cache" / "parallel"
        self.log: list[dict] = []
        self.counts = {"sent": 0, "cached": 0, "capped": 0, "refused": 0, "errors": 0, "held": 0}
        self.usd = 0.0
        self.stoppedBy: str | None = None

    # --- gates ---------------------------------------------------------------------------------------------------

    def key(self) -> str | None:
        if self._key is None:
            self._key = read_key(PARALLEL_KEY_NAME) or ""
        return self._key or None

    def _gate(self) -> dict | None:
        if not self.on:
            return {"ok": False, "error": {"code": "off", "message": f"Parallel lookups are not switched on ({PARALLEL_SWITCH}=1)"}}
        if self.stoppedBy:
            return {"ok": False, "error": {"code": "stopped", "message": f"Parallel lookups stopped for this run ({self.stoppedBy})"}}
        if not self.key():
            return {"ok": False, "error": {"code": "no_key", "message": f"not available: {PARALLEL_KEY_NAME} is not set"}}
        return None

    def _private(self, *texts: str, points: list = ()) -> str | None:
        """Why a request would carry something personal (None when it does not)."""
        for t in texts:
            t = str(t or "")
            if PERSONAL_RE.search(t) or STREET_RE.search(t):
                return "looks like an address, an email or a phone number"
            low = t.lower()
            if any(f in low for f in self.forbid):
                return "names the tour's start or end"
        from .seedarea import haversine
        for p in points:
            if any(haversine(p, q) <= self.FORBID_M for q in self.forbid_points):
                return "centres on the tour's start or end"
        return None

    # --- the ledger and the cache --------------------------------------------------------------------------------

    def _day(self) -> str:
        return time.strftime("%Y-%m-%d", time.gmtime(self.clock()))

    def spent(self) -> dict:
        led = _load(self.ledger_file, {})
        return {"day": float(((led.get("days") or {}).get(self._day()) or {}).get("usd") or 0.0),
                "run": float((led.get("runs") or {}).get(self.run_id) or 0.0)}

    def _cap_reason(self, usd: float) -> str | None:
        s = self.spent()
        if s["run"] + usd > PARALLEL_RUN_CAP_USD + 1e-9:
            return f"this run's Parallel spend would pass ${PARALLEL_RUN_CAP_USD:.2f} (${s['run']:.3f} so far)"
        if s["day"] + usd > PARALLEL_DAY_CAP_USD + 1e-9:
            return f"today's Parallel spend would pass ${PARALLEL_DAY_CAP_USD:.2f} (${s['day']:.3f} so far)"
        return None

    def _add(self, usd: float) -> None:
        led = _load(self.ledger_file, {})
        d = led.setdefault("days", {}).setdefault(self._day(), {"usd": 0.0, "calls": 0})
        d["usd"] = round(d["usd"] + usd, 6)
        d["calls"] += 1
        runs = led.setdefault("runs", {})
        runs[self.run_id] = round(float(runs.get(self.run_id) or 0.0) + usd, 6)
        _save(self.ledger_file, led)
        self.usd = round(self.usd + usd, 6)

    def _cache_path(self, kind: str, body: dict) -> Path:
        key = json.dumps(body, sort_keys=True)
        return self.cache_dir / kind / f"{hashlib.sha256(key.encode('utf-8')).hexdigest()[:32]}.json"

    def _cached(self, kind: str, body: dict) -> dict | None:
        got = _load(self._cache_path(kind, body), None)
        if got and self.clock() - float(got.get("at") or 0) < PARALLEL_CACHE_DAYS * 86400:
            return got.get("env")
        return None

    # --- one request ---------------------------------------------------------------------------------------------

    def _call(self, kind: str, path: str, body: dict, usd: float, texts=(), points=()) -> dict:
        g = self._gate()
        if g:
            return g
        why = self._private(*texts, points=list(points))
        if why:
            self.counts["refused"] += 1
            return {"ok": False, "error": {"code": "refused", "message": f"not sent: the request {why}"}}
        hit = self._cached(kind, body)
        if hit is not None:
            self.counts["cached"] += 1
            return {**hit, "fromCache": True}
        if self.cache_only:
            self.counts["held"] += 1
            return {"ok": False, "error": {"code": "held", "message": "cache only: not in our cache, not sent"}}
        cap = self._cap_reason(usd)
        if cap:
            self.counts["capped"] += 1
            return {"ok": False, "error": {"code": "capped", "message": f"not sent: {cap}"}}
        t0 = self.clock()
        status, resp = self.http(f"{PARALLEL_API}{path}", body, self.key())
        self.counts["sent"] += 1
        ok = 200 <= int(status) < 300
        if ok:
            self._add(usd)
        self.log.append({"kind": kind, "status": status, "usd": usd if ok else 0.0, "seconds": round(self.clock() - t0, 2),
                         "id": (resp or {}).get("search_id") or (resp or {}).get("extract_id")
                         or (resp or {}).get("decision_id") or (resp or {}).get("session_id")})
        if not ok:
            self.counts["errors"] += 1
            err = (resp or {}).get("error")
            msg = str((err.get("message") if isinstance(err, dict) else err) or (resp or {}).get("detail") or "")[:200]
            code = {401: "unauthorized", 402: "no_credit", 403: "forbidden", 422: "bad_request", 429: "rate_limited"}.get(
                int(status), "upstream" if int(status) >= 500 else "error")
            if code in ("unauthorized", "no_credit", "forbidden"):
                self.stoppedBy = code   # the account itself: nothing more this run
            return {"ok": False, "error": {"code": code, "status": status, "message": msg}}
        env = parallel_keepable({"ok": True, **(resp or {})})
        _save(self._cache_path(kind, body), {"at": self.clock(), "kind": kind, "env": env})
        return env

    # --- the routes ----------------------------------------------------------------------------------------------

    def places(self, query: str, location: str | None = None, lat: float | None = None, lon: float | None = None,
               max_distance_km: float | None = None, mode: str = "advanced", max_results: int = 20) -> dict:
        """POST /v1/places/search: what in `query` (a kind of place), where in `location` (a town) and/or the
        coordinates of an area tile."""
        body = {"query": str(query)[:200], "mode": mode,
                "advanced_settings": {"max_results": int(max(1, min(20, max_results)))}}
        if location:
            body["location"] = str(location)[:200]
        if lat is not None and lon is not None:
            body["latitude"], body["longitude"] = round(float(lat), 5), round(float(lon), 5)
        if max_distance_km:
            body["max_distance_km"] = float(max_distance_km)
        pts = [(lat, lon)] if lat is not None and lon is not None else []
        return self._call("places", "/v1/places/search", body, PARALLEL_PRICES[f"places:{mode}"],
                          texts=(query, location or ""), points=pts)

    def search(self, objective: str, queries: list[str], mode: str = "fast", max_results: int = 10) -> dict:
        body = {"objective": str(objective)[:1000], "search_queries": [str(q)[:200] for q in queries][:5], "mode": mode,
                "advanced_settings": {"max_results": int(max_results)}}
        usd = PARALLEL_PRICES[f"search:{mode}"] + PARALLEL_PRICES["search:extra_result"] * max(0, int(max_results) - 10)
        return self._call("search", "/v1/search", body, usd, texts=(objective, *queries))

    def extract(self, urls: list[str], objective: str | None = None) -> dict:
        urls = [u for u in urls if re.match(r"^https?://", str(u or ""))]
        body = {"urls": urls, **({"objective": objective} if objective else {})}
        return self._call("extract", "/v1/extract", body, PARALLEL_PRICES["extract:url"] * max(1, len(urls)),
                          texts=(objective or "",))

    def decisions(self, state: dict, questions: dict) -> dict:
        # excerpts are not asked for at all: we keep a citation's URL and title only
        body = {"state": state, "questions": questions, "advanced_settings": {"include_excerpts": False}}
        return self._call("decisions", "/v1/decisions", body, PARALLEL_PRICES["decisions"],
                          texts=(json.dumps(state, ensure_ascii=False),))

    def summary(self) -> dict:
        return {**self.counts, "usd": self.usd, "spent": self.spent(), "stoppedBy": self.stoppedBy, "sent": self.log}
