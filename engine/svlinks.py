"""Street View links for a route with no pass walk: the Map Tiles API's Street View metadata, which gives
each panorama's neighbours (`links`), so engine/runpick.py's runs are real linked chains, not guesses
from capture month and spacing.

Billing (Google's SKU details page, checked by the manager 2026-11-17): for "Map Tiles API: Street
View Tiles", "Session Token and Street View Metadata requests aren't billed"; tiles, thumbnails and
panoIds requests are. This module calls only createSession and streetview/metadata, never the others.
Quota: 6,000 session and metadata requests a minute together; the walk stays far below it.

    POST https://tile.googleapis.com/v1/createSession?key=K  {"mapType": "streetview", ...}
    GET  https://tile.googleapis.com/v1/streetview/metadata?session=S&key=K&lat=..&lng=..&radius=..
    GET  https://tile.googleapis.com/v1/streetview/metadata?session=S&key=K&panoId=..

The walk: a metadata request by position every SEED_STEP_M along the route (the nearest pano within
SEED_RADIUS_M), then breadth first over links by panoId, keeping and expanding only panoramas within
the corridor. Records come out in the pass walk's shape (graph-log.json), so engine/runpick.py
groups them the same way. Keys and session tokens never reach a log: errors are reported without
the URL's query.
"""
from __future__ import annotations

import json
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

TILE = "https://tile.googleapis.com/v1"
SEED_STEP_M = 10.0
SEED_RADIUS_M = 20
CORRIDOR_M = 20.0
WORKERS = 8
MAX_PANOS = 5000
MAX_RATE_PER_S = 40.0  # well under the 6,000 a minute quota


class LinksUnavailable(RuntimeError):
    """createSession failed (no Map Tiles on this key, network): callers fall back to the probes."""


class Tiles:
    """The two free Map Tiles calls. http(method, url, params, json_body, timeout) -> (status, body dict);
    the default uses requests with one session per thread."""

    def __init__(self, key: str, session_file: Path | None = None, http=None, sleeps=(1, 2, 4, 8)):
        self.key = key
        self.session_file = session_file
        self.http = http or _requests_http
        self.sleeps = sleeps
        self._session = None
        self._lock = threading.Lock()
        self.requests = {"createSession": 0, "metadata": 0}
        self._times: list[float] = []

    def _throttle(self):
        with self._lock:
            now = time.monotonic()
            self._times = [t for t in self._times if now - t < 1.0]
            if len(self._times) >= MAX_RATE_PER_S:
                time.sleep(max(0.0, 1.0 - (now - self._times[0])))
            self._times.append(time.monotonic())

    def session(self) -> str:
        with self._lock:
            if self._session:
                return self._session
            if self.session_file and self.session_file.exists():
                try:
                    d = json.loads(self.session_file.read_text(encoding="utf-8"))
                    if float(d.get("expiry", 0)) - time.time() > 86400:
                        self._session = d["session"]
                        return self._session
                except (OSError, ValueError, KeyError):
                    pass
            self.requests["createSession"] += 1
            st, body = self.http("POST", f"{TILE}/createSession", {"key": self.key},
                                 {"mapType": "streetview", "language": "en-US", "region": "US"}, 30)
            if st != 200 or not body.get("session"):
                msg = (body.get("error") or {}).get("message") if isinstance(body.get("error"), dict) else body.get("error")
                raise LinksUnavailable(f"createSession answered {st}: {str(msg or '')[:160]}")
            self._session = body["session"]
            if self.session_file:
                self.session_file.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.session_file.with_suffix(".tmp")
                tmp.write_text(json.dumps({"session": self._session, "expiry": float(body.get("expiry") or time.time() + 86400 * 7)}),
                               encoding="utf-8")
                tmp.replace(self.session_file)
            return self._session

    def meta(self, lat: float | None = None, lng: float | None = None, radius: int = SEED_RADIUS_M,
             pano: str | None = None) -> dict:
        """The metadata answer, or {} when there is no panorama there (404)."""
        params = {"session": self.session(), "key": self.key}
        if pano:
            params["panoId"] = pano
        else:
            params.update({"lat": f"{lat:.7f}", "lng": f"{lng:.7f}", "radius": int(radius)})
        for wait in (*self.sleeps, None):
            self._throttle()
            with self._lock:
                self.requests["metadata"] += 1
            st, body = self.http("GET", f"{TILE}/streetview/metadata", params, None, 20)
            if st == 200:
                return body
            if st == 404:
                return {}
            if st not in (429, 500, 502, 503, 504) or wait is None:
                raise RuntimeError(f"streetview/metadata answered {st}")  # no URL: it holds the key and the session
            time.sleep(wait)
        return {}


_tls = threading.local()


def _requests_http(method, url, params, body, timeout):
    import requests
    if getattr(_tls, "s", None) is None:
        _tls.s = requests.Session()
    try:
        r = _tls.s.request(method, url, params=params, json=body, timeout=timeout)
    except requests.RequestException as e:
        return 599, {"error": type(e).__name__}  # the exception text holds the URL (key, session): not passed on
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, {}


def record(m: dict) -> dict | None:
    """A Map Tiles metadata answer in the pass walk's record shape."""
    if not m or not m.get("panoId") or m.get("lat") is None:
        return None
    return {"status": "OK", "panoId": m["panoId"], "lat": float(m["lat"]), "lon": float(m["lng"]),
            "date": m.get("date"), "copyright": m.get("copyright") or "", "heading": m.get("heading"),
            "links": [{"pano": ln["panoId"], "heading": ln.get("heading")} for ln in m.get("links") or [] if ln.get("panoId")],
            "source": "maptiles"}


def walk(frame, to_lonlat, to_xy, tiles: Tiles, step: float = SEED_STEP_M, corridor: float = CORRIDOR_M,
         workers: int = WORKERS, max_panos: int = MAX_PANOS) -> tuple[dict, dict]:
    """Seed every `step` metres by position, then breadth first over links by panoId, within the corridor.
    frame: engine/runpick.RouteFrame; to_lonlat(x, y) -> (lon, lat) and to_xy(lon, lat) -> (x, y) in the
    frame's projection. Returns (records {panoId: record}, info)."""

    t0 = time.time()
    tiles.session()  # LinksUnavailable here: nothing else is asked
    L = frame.line.length
    pts = []
    for k in range(int(L // step) + 1):
        q = frame.line.interpolate(k * step)
        lon, lat = to_lonlat(q.x, q.y)
        pts.append((float(lat), float(lon)))

    def official(rec):
        # Contributor photospheres ("Photo by: <a business>") link to each other densely (577 of 806 on the
        # Pacific Street Rail): the run rule never picks them, so the walk neither keeps nor expands them.
        return "Google" in (rec.get("copyright") or "")

    def inside(rec):
        x, y = to_xy(rec["lon"], rec["lat"])
        return abs(frame.place(float(x), float(y))[1]) <= corridor

    records: dict = {}
    outside: set = set()
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        seeds = list(ex.map(lambda p: record(tiles.meta(p[0], p[1])), pts))
        level = []
        for r in seeds:
            if r and r["panoId"] not in records and r["panoId"] not in outside:
                if official(r) and inside(r):
                    records[r["panoId"]] = r
                    level.append(r)
                else:
                    outside.add(r["panoId"])
        rounds = 0
        while level and len(records) < max_panos:
            rounds += 1
            want = sorted({ln["pano"] for r in level for ln in r["links"]} - set(records) - outside)
            got = list(ex.map(lambda pid: record(tiles.meta(pano=pid)), want))
            level = []
            for pid, r in zip(want, got):
                if r is None:
                    outside.add(pid)
                elif official(r) and inside(r):
                    records[r["panoId"]] = r
                    level.append(r)
                else:
                    outside.add(r["panoId"])
    info = {"source": "Map Tiles Street View metadata (links)", "seeds": len(pts), "panos": len(records),
            "skipped": len(outside), "rounds": rounds, "requests": dict(tiles.requests),
            "seconds": round(time.time() - t0, 1)}
    return records, info
