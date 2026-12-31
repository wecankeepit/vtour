"""onebrowser's `search`, `fetch` and `resolve` routes for stop seeding: a few Google searches and page reads through
the browser of your own onebrowser (https://github.com/wecankeepit/onebrowser), on a queue in your own Firebase project.
The README says how to connect the two, and what Google and Atlas Obscura say about it.

The transport is the videos client's too (engine/stopvideos.py, OneBrowserDiscover): project JE_ONEBROWSER_PROJECT, database
JE_ONEBROWSER_DB ("onebrowser" here), collection onebrowser/v1/requests; one new document a request
({route, body, requestId, status "pending", createdAt, deadlineAt, expireAt}), read back by its id only.

- Off unless JE_WEBLOOKUP=1 (its own switch; JE_ONEBROWSER is the videos one). Off, nothing is sent and every
  call answers {"ok": False, "error": {"code": "off"}}: "not available".
- Pacing (LIMITS, the one place the numbers live): search a 5 to 12 s gap, 240 an
  hour, 1,500 a day; all of google.com together 2 s, 300 an hour,
  2,000 a day across search and resolve; resolve's own 40 an hour, 200 a day; fetch 3 s apart, 120 an hour, 600 a
  day, of them settle "scroll" 20 an hour and 200 a day.
  onebrowser paces on its own as well, and pauses a profile after a challenge. Counted in a
  ledger on disk (data/cache/weblookup-pace.json), so a restart forgets nothing. A slot further off than the
  caller's max_wait is not waited for: the call answers "paced" and sends nothing.
- Cached on disk by query and by URL (data/cache/weblookup/): 30 days for a search, 90 for a page; a hit sends
  nothing and takes no slot. Only whole answers are cached.
- The first `challenge` or `auth_required` in a run stops every lookup of that run (`stoppedBy`), never retried
  around. `incomplete` is an error: a page's partial text is never taken as the whole.
- fetch reads on the `anonymous` profile only and captures text and title. Queries carry place names and the
  shaping text only: one that looks like an email address or a phone number is refused before anything is sent.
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

SWITCH = "JE_WEBLOOKUP"
PROJECT = os.environ.get("JE_ONEBROWSER_PROJECT") or "your-project-id"
DATABASE = os.environ.get("JE_ONEBROWSER_DB") or "onebrowser"
COLLECTION = "onebrowser/v1/requests"
# A ceiling, not a target: a caller that does not need them should not send them.
LIMITS = {
    # the `google` recipe: a gap drawn uniformly from 5 to 12 s (mean 8.5), 240 an hour, 1,500 a day
    "search": {"gapS": 5.0, "gapMaxS": 12.0, "perHour": 240, "perDay": 1500},
    # fetch: 3 s apart, 120 an hour, 600 a day; scroll 20 an hour, 200 a day
    "fetch": {"gapS": 3.0, "perHour": 120, "perDay": 600, "scrollPerHour": 20, "scrollPerDay": 200},
    # every Google route together (google.com's per-domain lever): search and resolve each take a slot here too
    "google.com": {"gapS": 2.0, "perHour": 300, "perDay": 2000},
}
GOOGLE_ROUTES = ("search", "resolve")
# deadlineAt after the write: the route's budget in onebrowser plus the margin for the claim and
# the two writes.
BUDGET_S = {"search": 6.0, "fetch:load": 10.0, "fetch:idle": 20.0, "fetch:scroll": 45.0}
MARGIN_S = 4.0
CACHE_DAYS = {"search": 30, "fetch": 90}
STOP_CODES = ("challenge", "auth_required")
PERSONAL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+|\+?\d[\d\s().-]{8,}\d")


# The routes this client sends; list the same ones for the queue in onebrowser's settings.
# A route not listed here is built and refuses without sending ("not_live").
ROUTES_LIVE = {"health", "search", "fetch", "resolve"}
RESOLVE_MAX = 3                  # tokens a request 
LIMITS["resolve"] = {"gapS": 2.0, "perHour": 40, "perDay": 200}   # 4.9's own cap, unchanged by the 15:18Z box


def enabled() -> bool:
    return os.environ.get(SWITCH) == "1"


def search_body(q: str) -> dict:
    """Every search with accept_unlinked (onebrowser's examples/v1): since September Google gives the signed-out
    profile no destination links, and without the option such a page fails as parse_failed. With it a result has
    url null, its displayedUrl breadcrumb and a resolveToken."""
    return {"q": q, "page": 1, "gl": "us", "hl": "en", "raw": False, "params": {"accept_unlinked": True}}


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


class Lookup:
    """One run's lookups (a tour, a dry-run case). `stoppedBy` is set at the first challenge or auth_required and
    every later call answers "stopped". `log` lists what was sent: requestId, route, status, code, seconds."""

    def __init__(self, data: Path, fs=None, on: bool | None = None, clock=time.time, sleep=time.sleep,
                 max_wait_s: float = 120.0, poll_s: float = 0.5, cache_only: bool | None = None, rand=None):
        self.data = Path(data)
        # cache only (JE_WEBLOOKUP_CACHE_ONLY=1): answers come from our cache; anything not there is "held", never
        # sent (a rerun while onebrowser is not running)
        self.cache_only = os.environ.get("JE_WEBLOOKUP_CACHE_ONLY") == "1" if cache_only is None else cache_only
        self.fs = fs
        self.on = enabled() if on is None else on
        self.clock, self.sleep = clock, sleep
        import random
        self.rand = rand or random.Random()
        self.max_wait_s, self.poll_s = max_wait_s, poll_s
        self.pace_file = self.data / "cache" / "weblookup-pace.json"
        self.cache_dir = self.data / "cache" / "weblookup"
        self.stoppedBy: str | None = None
        self.log: list[dict] = []
        self.counts = {"searches": 0, "fetches": 0, "cached": 0, "paced": 0, "errors": 0, "held": 0}

    # --- the queue ---------------------------------------------------------------------------------------------

    def _fs(self):
        if self.fs is None:
            from .tourd import Firestore
            self.fs = Firestore(f"https://firestore.googleapis.com/v1/projects/{PROJECT}/databases/{DATABASE}/documents")
        return self.fs

    def _send(self, route: str, body: dict, budget_s: float) -> dict:
        """One document written, then read by its id until done or error, or the deadline (plus a little)."""
        from .tourd import Timestamp
        now = self.clock()
        rid = f"vtour_{int(now * 1000):x}{hashlib.sha1(f'{route}|{json.dumps(body, sort_keys=True)}|{now}'.encode()).hexdigest()[:10]}"
        deadline = budget_s + MARGIN_S
        doc = {"route": route, "body": body, "requestId": rid, "status": "pending", "createdAt": _iso(now),
               "deadlineAt": _iso(now + deadline), "expireAt": Timestamp(_iso(now + 86400))}
        path = f"{COLLECTION}/{rid}"
        fs = self._fs()
        fs.patch(path, doc, exists=False)
        cur: dict = {}
        while self.clock() - now < deadline + 3:
            self.sleep(self.poll_s)
            cur = (fs.get(path) or {}).get("data") or {}
            if cur.get("response") and cur.get("status") in ("done", "error"):
                break
        else:
            cur = {"status": "timeout", "response": {"ok": False, "error": {"code": "timeout",
                                                                             "message": "no response by the deadline"}}}
        env = cur.get("response") or {}
        self.log.append({"requestId": rid, "route": route, "status": cur.get("status"),
                         "code": None if env.get("ok") else (env.get("error") or {}).get("code"),
                         "seconds": round(self.clock() - now, 1), "claimedAt": cur.get("claimedAt"),
                         "finishedAt": cur.get("finishedAt")})
        return env

    # --- pacing ------------------------------------------------------------------------------------------------

    def _wait_for(self, kind: str, scroll: bool = False) -> float:
        """Seconds until our next slot for `kind` (0 when free now), from the ledger on disk."""
        now = self.clock()
        led = _load(self.pace_file, {})
        lim = LIMITS[kind]
        day = [e for e in led.get(kind, []) if now - e[0] < 86400]
        at = [e for e in day if now - e[0] < 3600]
        wait = 0.0
        if at:
            # the gap after the last request: drawn when it was taken (a jittered recipe) and kept with it
            gap = at[-1][2] if len(at[-1]) > 2 else lim["gapS"]
            wait = max(wait, gap - (now - at[-1][0]))
        if len(at) >= lim["perHour"]:
            wait = max(wait, 3600 - (now - at[-lim["perHour"]][0]) + 1)
        if "perDay" in lim and len(day) >= lim["perDay"]:
            wait = max(wait, 86400 - (now - day[-lim["perDay"]][0]) + 1)
        if scroll and "scrollPerHour" in lim:
            sc = [e for e in at if e[1] == "scroll"]
            if len(sc) >= lim["scrollPerHour"]:
                wait = max(wait, 3600 - (now - sc[-lim["scrollPerHour"]][0]) + 1)
            scd = [e for e in day if e[1] == "scroll"]
            if "scrollPerDay" in lim and len(scd) >= lim["scrollPerDay"]:
                wait = max(wait, 86400 - (now - scd[-lim["scrollPerDay"]][0]) + 1)
        return wait

    def _take(self, kind: str, settle: str | None = None) -> None:
        now = self.clock()
        led = _load(self.pace_file, {})
        lim = LIMITS[kind]
        keep = 86400 if "perDay" in lim else 3600
        entry = [now, settle or ""]
        if "gapMaxS" in lim:   # a uniform gap (5 to 12 s for Google): the next request waits this one's draw
            entry.append(round(self.rand.uniform(lim["gapS"], lim["gapMaxS"]), 2))
        led[kind] = [e for e in led.get(kind, []) if now - e[0] < keep] + [entry]
        _save(self.pace_file, led)

    def _levers(self, kind: str) -> tuple[str, ...]:
        """The pacing levers a request of `kind` takes: its route's, and google.com's for a Google route."""
        return (kind, "google.com") if kind in GOOGLE_ROUTES else (kind,)

    def _slot(self, kind: str, scroll: bool = False) -> bool:
        """Wait for a slot on every lever when it is within max_wait_s and take them; False (nothing sent) when
        further off."""
        levers = self._levers(kind)
        wait = lambda: max(self._wait_for(k, scroll and k == kind) for k in levers)  # noqa: E731
        w = wait()
        if w > self.max_wait_s:
            return False
        while w > 0.01:   # a few ms left over from float arithmetic is no wait (a clock near 1.8e9 would not move)
            self.sleep(w)
            w = wait()
            if w > self.max_wait_s:
                return False
        for k in levers:
            self._take(k, "scroll" if scroll and k == kind else None)
        return True

    def slots_left(self, kind: str, scroll: bool = False) -> int:
        """How many more of `kind` the rolling hour allows now (for a caller sizing its plan)."""
        now = self.clock()
        at = [e for e in _load(self.pace_file, {}).get(kind, []) if now - e[0] < 3600]
        n = LIMITS[kind]["perHour"] - len(at)
        if scroll:
            n = min(n, LIMITS[kind]["scrollPerHour"] - sum(1 for e in at if e[1] == "scroll"))
        return max(0, n)

    # --- the cache ---------------------------------------------------------------------------------------------

    def _cache_path(self, kind: str, key: str) -> Path:
        return self.cache_dir / kind / f"{hashlib.sha256(key.encode('utf-8')).hexdigest()[:32]}.json"

    def _cached(self, kind: str, key: str) -> dict | None:
        p = self._cache_path(kind, key)
        got = _load(p, None)
        if got and self.clock() - float(got.get("at") or 0) < CACHE_DAYS[kind] * 86400:
            return got.get("env")
        return None

    def _store(self, kind: str, key: str, env: dict) -> None:
        _save(self._cache_path(kind, key), {"at": self.clock(), "key": key, "env": env})

    # --- the routes --------------------------------------------------------------------------------------------

    def _gate(self) -> dict | None:
        if not self.on:
            return {"ok": False, "error": {"code": "off", "message": f"web lookups are not switched on ({SWITCH}=1)"}}
        if self.stoppedBy:
            return {"ok": False, "error": {"code": "stopped", "message": f"lookups stopped for this run ({self.stoppedBy})"}}
        return None

    def _hold(self) -> dict | None:
        if self.cache_only:
            self.counts["held"] += 1
            return {"ok": False, "error": {"code": "held", "message": "cache only: not in our cache, not sent"}}
        return None

    def _after(self, env: dict) -> dict:
        if not env.get("ok"):
            self.counts["errors"] += 1
            code = (env.get("error") or {}).get("code")
            if code in STOP_CODES:
                self.stoppedBy = code
        return env

    def health(self) -> dict:
        """The queue's health (touches no browser; not paced, not cached)."""
        g = self._gate() or self._hold()
        if g:
            return g
        return self._send("health", {}, BUDGET_S["search"])

    def search(self, q: str) -> dict:
        """Google web results for q: onebrowser's envelope ({ok, results: [{position, url, title, snippet, ...}]})."""
        g = self._gate()
        if g:
            return g
        q = " ".join(str(q or "").split())[:300]
        if not q or PERSONAL_RE.search(q):
            return {"ok": False, "error": {"code": "refused", "message": "an empty query, or one that looks personal"}}
        hit = self._cached("search", q)
        if hit is not None:
            self.counts["cached"] += 1
            return {**hit, "fromCache": True}
        held = self._hold()
        if held:
            return held
        if not self._slot("search"):
            self.counts["paced"] += 1
            return {"ok": False, "error": {"code": "paced", "message": "no search slot within the wait allowed"}}
        self.counts["searches"] += 1
        env = self._send("search", search_body(q), BUDGET_S["search"])
        if (env.get("error") or {}).get("code") == "rate_limited" and \
                float((env.get("error") or {}).get("retryAfterSec") or 0) <= self.max_wait_s:
            self.sleep(float(env["error"].get("retryAfterSec") or 5))
            if self._slot("search"):
                self.counts["searches"] += 1
                env = self._send("search", search_body(q), BUDGET_S["search"])
        env = self._after(env)
        if env.get("ok"):
            self._store("search", q, env)
        return env

    def fetch(self, url: str, settle: str = "idle", require: list[str] | None = None,
              capture: tuple[str, ...] = ("text", "title")) -> dict:
        """One page, read whole on the anonymous profile: the envelope with finalUrl, status, title and text (and
        html when asked: a listing page's links are only in its markup). `incomplete` (a required marker missing
        after settling) is an error, never partial text."""
        g = self._gate()
        if g:
            return g
        if not re.match(r"^https?://", str(url or "")) or settle not in ("load", "idle", "scroll") or \
                not set(capture) <= {"text", "title", "html"}:
            return {"ok": False, "error": {"code": "refused", "message": "not an http(s) URL, or an unknown settle"}}
        key = f"{settle}|{url}|{'|'.join(require or [])}" + ("|html" if "html" in capture else "")
        hit = self._cached("fetch", key)
        if hit is not None:
            self.counts["cached"] += 1
            return {**hit, "fromCache": True}
        held = self._hold()
        if held:
            return held
        if not self._slot("fetch", scroll=settle == "scroll"):
            self.counts["paced"] += 1
            return {"ok": False, "error": {"code": "paced", "message": "no fetch slot within the wait allowed"}}
        self.counts["fetches"] += 1
        body = {"url": url, "profile": "anonymous", "settle": settle, "capture": list(capture),
                "requireMarkers": list(require or []), "maxBytes": 524288}
        env = self._send("fetch", body, BUDGET_S[f"fetch:{settle}"])
        err = env.get("error") or {}
        # rate_limited is onebrowser's own slot (another consumer's navigation in flight): once more after its
        # retryAfterSec when that is within the wait allowed, on a new document and a new slot of ours
        if err.get("code") == "rate_limited" and float(err.get("retryAfterSec") or 0) <= self.max_wait_s:
            self.sleep(float(err.get("retryAfterSec") or 5))
            if self._slot("fetch", scroll=settle == "scroll"):
                self.counts["fetches"] += 1
                env = self._send("fetch", body, BUDGET_S[f"fetch:{settle}"])
        env = self._after(env)
        if env.get("ok") or (env.get("error") or {}).get("code") == "not_found":   # a missing page is a result too
            self._store("fetch", key, env)
        return env

    def resolve(self, tokens: list[str], q: str | None = None) -> dict:
        """The destinations behind up to RESOLVE_MAX linkless results: {ok, results: [{token,
        url}]}. Not sent while `resolve` is not in ROUTES_LIVE. Tokens live 24 h with their search, so the
        destinations are written into our cached search (`q`), which outlives them."""
        g = self._gate()
        if g:
            return g
        held = self._hold()
        if held:
            return held
        if "resolve" not in ROUTES_LIVE:
            return {"ok": False, "error": {"code": "not_live", "message": "resolve is not switched on"}}
        toks = list(dict.fromkeys(t for t in tokens if isinstance(t, str) and t))[:RESOLVE_MAX]
        if not toks:
            return {"ok": False, "error": {"code": "refused", "message": "no tokens"}}
        if not self._slot("resolve"):
            self.counts["paced"] += 1
            return {"ok": False, "error": {"code": "paced", "message": "no resolve slot within the wait allowed"}}
        self.counts["resolves"] = self.counts.get("resolves", 0) + 1
        env = self._after(self._send("resolve", {"tokens": toks}, BUDGET_S["search"]))
        if env.get("ok"):
            dest = {r.get("token"): r.get("url") for r in env.get("results") or [] if r.get("url")}
            if dest:
                self.keep_destinations(dest, q)
        return env

    def keep_destinations(self, dest: dict, q: str | None = None) -> int:
        """Write resolved destinations into our cached searches (`q`'s, or every cached search holding one of the
        tokens): our cache outlives the tokens (24 h). Returns how many results gained a url."""
        paths = [self._cache_path("search", " ".join(str(q).split())[:300])] if q else \
            sorted((self.cache_dir / "search").glob("*.json"))
        n = 0
        for p in paths:
            hit = _load(p, None)
            if not hit:
                continue
            changed = False
            for r in (hit.get("env") or {}).get("results") or []:
                if r.get("resolveToken") in dest and not r.get("url"):
                    r["url"], r["resolvedAt"] = dest[r["resolveToken"]], _iso(self.clock())
                    changed = True
                    n += 1
            if changed:
                _save(p, hit)
        return n

    def token_of(self, q: str, title: str) -> str | None:
        """The resolveToken of the cached result of search `q` titled `title` (a linkless result), if any."""
        hit = self._cached("search", " ".join(str(q).split())[:300]) or {}
        for r in hit.get("results") or []:
            if r.get("title") == title and r.get("resolveToken") and not r.get("url"):
                return r["resolveToken"]
        return None

    def summary(self) -> dict:
        return {**self.counts, "stoppedBy": self.stoppedBy, "sent": self.log}


# --- the providers ---------------------------------------------------------------------------------------------
#
# Two lookup sources, chosen per request by config: onebrowser (above: a browser on a computer of your own,
# through a Firestore queue) and Parallel (parallel.ai, a paid service). Each has its own switch (JE_WEBLOOKUP, JE_PARALLEL),
# its own ledger and its own cache.

PROVIDERS = ("onebrowser", "parallel")


def provider(name: str | None = None, data: Path | None = None, **kw):
    """The lookup client for `name` (else JE_LOOKUP_PROVIDER, else onebrowser)."""
    name = name or os.environ.get("JE_LOOKUP_PROVIDER") or "onebrowser"
    if name not in PROVIDERS:
        raise ValueError(f"unknown lookup provider {name!r}")
    data = Path(data) if data else Path(os.environ.get("JE_SHARED_ROOT") or Path(__file__).resolve().parents[1]) / "data"
    return Lookup(data, **kw) if name == "onebrowser" else ParallelLookup(data, **kw)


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
    """What of a Parallel answer we keep at all (their terms): the facts, never their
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
