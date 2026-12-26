"""Polite HTTP: one identifying User-Agent, per-host spacing, and a disk cache."""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from urllib.parse import urlparse

import requests

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
# Stop-candidate caches live under the main checkout (JE_SHARED_ROOT) so a worktree's fetches serve the runner
# and the runner's serve the worktrees; every other kind stays in this checkout.
SHARED_CACHE = Path(os.environ.get("JE_SHARED_ROOT") or ROOT) / "data" / "cache"
SHARED_KINDS = {"tour-wiki", "tour-wiki-full", "tour-wiki-text", "tour-wikidata", "heritage", "seed-names"}
USER_AGENT = "vtour/0.1 (personal non-commercial route planner)"

import threading
from collections import deque

# Wikimedia's operators get a User-Agent in their policy's form with a contact, the owner's site (his choice,
# 2026-11-18, for Wikipedia's operators only; no name, no email). It moves us from the 10-a-minute tier of an
# unidentified client to the 200-a-minute tier (mediawiki.org/wiki/Wikimedia_APIs/Rate_limits). Every other host
# keeps the User-Agent it had.
WIKIMEDIA_SUFFIXES = (".wikipedia.org", ".wikidata.org", ".wikimedia.org")
WIKIMEDIA_UA = f"vtour-stop-finder/1.0 (https://wecankeepit.org) python-requests/{requests.__version__}"
# Paced well inside that tier: at most 150 in any 60 s across Wikimedia's sites (plus the 1 s per host below).
WIKIMEDIA_WINDOW = (60.0, 150)


def is_wikimedia(host: str) -> bool:
    host = (host or "").lower().split(":")[0]
    return any(host.endswith(sfx) or host == sfx[1:] for sfx in WIKIMEDIA_SUFFIXES)

_wm_times: deque = deque()
_wm_lock = threading.Lock()


def _wikimedia_pace(sleep=time.sleep, clock=time.monotonic) -> None:
    window, most = WIKIMEDIA_WINDOW
    with _wm_lock:
        now = clock()
        while _wm_times and now - _wm_times[0] >= window:
            _wm_times.popleft()
        if len(_wm_times) >= most:
            sleep(max(0.0, _wm_times[0] + window - now))
            now = clock()
            while _wm_times and now - _wm_times[0] >= window:
                _wm_times.popleft()
        _wm_times.append(now)


_session = requests.Session()
_session.headers["User-Agent"] = USER_AGENT
_last_call: dict[str, float] = {}
# Seconds between calls per host; Nominatim's policy is at most one a second,
# and the OSM trackpoints endpoint is part of the editing API.
MIN_SPACING = {"nominatim.openstreetmap.org": 1.1, "api.openstreetmap.org": 2.0,
               "explore.baltimoreheritage.org": 0.5, "terrain.reearth.land": 0.5,
               "en.wikipedia.org": 1.0, "www.wikidata.org": 1.0}  # Wikimedia: in series, about one a second


def get(url: str, *, params=None, timeout=30, **kw) -> requests.Response:
    host = urlparse(url).netloc
    if is_wikimedia(host):
        _wikimedia_pace()
        kw["headers"] = {**(kw.get("headers") or {}), "User-Agent": WIKIMEDIA_UA}
    wait = MIN_SPACING.get(host, 0.2) - (time.monotonic() - _last_call.get(host, 0.0))
    if wait > 0:
        time.sleep(wait)
    try:
        return _session.get(url, params=params, timeout=timeout, **kw)
    finally:
        _last_call[host] = time.monotonic()


def cache_path(kind: str, key: str, ext: str = "json") -> Path:
    digest = hashlib.sha1(key.encode()).hexdigest()[:16]
    p = (SHARED_CACHE if kind in SHARED_KINDS else DATA / "cache") / kind / f"{digest}.{ext}"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def cached_text(kind: str, url: str, params=None, timeout=30, max_age_days: float = 30,
                ext: str = "txt") -> str:
    """GET through a disk cache under data/cache/<kind>/."""
    key = url + "?" + json.dumps(params or {}, sort_keys=True)
    p = cache_path(kind, key, ext)
    if p.exists() and time.time() - p.stat().st_mtime < max_age_days * 86400:
        return p.read_text(encoding="utf-8")
    r = get(url, params=params, timeout=timeout)
    r.raise_for_status()
    write_atomic(p, r.text)
    return r.text


def write_atomic(p: Path, text: str) -> None:
    """A shared cache file is read by other processes: write beside it, then rename over it."""
    import threading
    tmp = p.with_name(f"{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    for attempt in range(5):
        try:
            tmp.replace(p)
            return
        except PermissionError:  # a reader holds it for a moment (Windows)
            if attempt == 4:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.05 * (attempt + 1))


def cached_json(kind: str, url: str, params=None, timeout=30, max_age_days: float = 30):
    return json.loads(cached_text(kind, url, params, timeout, max_age_days, ext="json"))
