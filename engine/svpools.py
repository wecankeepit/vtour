"""Google's three free Street View pools for a tour's panoramas, in the owner's order (2026-11-18): Dynamic Street View
(today's browser capture), then Map Tiles API Street View tiles, then the Street View Static API. Each has its own
counter and a stop below Google's free cap; none is ever passed. After them comes the drone-led tour (a later task).

Billing, read on Google's pages 2026-11-18 (pricing list and Maps SKU details):
- Dynamic Street View: 5,000 free a month, then $14.00 per 1,000; event "a panorama load". Our stop: budget.STOP_AT
  (4,000), counted from the capture logs (engine/budget.py).
- Map Tiles API: Street View Tiles: 100,000 free a month, then $2.00 per 1,000. Billable event: "Successful request
  for street view tiles", one per tile; "Session Token and Street View Metadata requests aren't billed". Quota: 15,000
  tile/thumbnail/panoId requests a project a day, 6,000 a minute. Our stops: 90,000 a month, 13,500 a day.
  A pano at zoom 3 is 8 x 4 tiles of 512 (4096 x 2048) when the full image is 16384 wide: 32 requests; a smaller
  full image needs fewer (cols x rows at zoom 3, never more than 32).
- Street View Static API: 10,000 free a month, then $7.00 per 1,000; event "Panorama load", one per image (640 x 640
  at most). Our stop: 9,000. A pano is six faces: 6 images.
Every request made counts against our ledger (a failed one too: never under-counted). A pano is fetched whole or not
at all: it is started only when the ledger has room for all its requests, today and this month.

Ledgers: data/pools/<pool>.json, {"days": {"YYYY-MM-DD": n}, "panos": [...]}, written atomically.
Keys: GOOGLE_MAPS_SERVER_API_KEY from journey-engine/.env (Map Tiles and Street View Static are enabled on it); never
the browser key, never a hand-set Referer; keys and session tokens never reach a log.
"""
from __future__ import annotations

import math
import os
import threading
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SHARED = Path(os.environ.get("JE_SHARED_ROOT") or ROOT)
POOLS_DIR = SHARED / "data" / "pools"
ORDER = ("dynamic", "tiles", "static")
FREE = {"dynamic": 5000, "tiles": 100_000, "static": 10_000}
USD_PER_1000 = {"dynamic": 14.00, "tiles": 2.00, "static": 7.00}
STOPS = {"tiles": {"month": 90_000, "day": 13_500}, "static": {"month": 9_000, "day": None}}
PER_PANO = {"dynamic": 1, "tiles": 32, "static": 6}
TILE_ZOOM, TILE_PX = 3, 512
TILE_WORKERS = 8               # parallel tile requests (quota: 6,000 a minute)
STATIC_PX, STATIC_FOV, STATIC_MASK_PX = 640, 100.0, 36
FACES = ((0.0, 0.0), (90.0, 0.0), (180.0, 0.0), (270.0, 0.0), (0.0, 90.0), (0.0, -90.0))  # (heading, pitch)
STATIC_URL = "https://maps.googleapis.com/maps/api/streetview"
TILE = "https://tile.googleapis.com/v1"
_lock = threading.Lock()


def today() -> str:
    """The ledgers' day: Google's quota day, in US Pacific time (engine/quotaday.py), so the day and month stops turn
    over when Google's do (2026-11-24: a local-day ledger let the Map Tiles pool past Google's 15,000 a day)."""
    from .quotaday import today as pacific_today
    return pacific_today()


class Ledger:
    """One pool's request counter: month and day totals, stops, and the panos fetched."""

    def __init__(self, pool: str, path: Path | None = None, clock=today):
        self.pool, self.path, self.clock = pool, path or POOLS_DIR / f"{pool}.json", clock
        self.stops = STOPS[pool]

    def _read(self) -> dict:
        from .wan_fast_replicate import read_json
        return read_json(self.path, None) or {"days": {}, "panos": []}

    def used(self) -> tuple[int, int]:
        """(this month, today)."""
        d, day = self._read()["days"], self.clock()
        return sum(n for k, n in d.items() if k[:7] == day[:7]), int(d.get(day, 0))

    def left(self) -> tuple[int, int | None]:
        """Requests left under our stops: (this month, today or None when there is no day stop)."""
        m, t = self.used()
        return max(0, self.stops["month"] - m), (None if self.stops["day"] is None else max(0, self.stops["day"] - t))

    def room(self, n: int) -> bool:
        m, t = self.left()
        return n <= m and (t is None or n <= t)

    def record(self, n: int, pano: str | None = None) -> None:
        from .wan_fast_replicate import write_json
        with _lock:
            doc = self._read()
            day = self.clock()
            doc["days"][day] = int(doc["days"].get(day, 0)) + int(n)
            if pano:
                doc["panos"].append({"pano": pano, "day": day, "requests": int(n)})
            write_json(self.path, doc)


def allowance(dynamic_used: int | None = None, dynamic_stop: int | None = None, ledgers: dict | None = None) -> dict:
    """Per pool: used (month), freeLeft (requests under our stop), stopAt, perPano, freePanos (panos that fit this
    month), and for tiles usedToday/freeLeftToday/dayStop/freePanosToday."""
    if dynamic_used is None or dynamic_stop is None:
        from .budget import STOP_AT, month_to_date
        dynamic_used = month_to_date()["loads"] if dynamic_used is None else dynamic_used
        dynamic_stop = STOP_AT if dynamic_stop is None else dynamic_stop
    ledgers = ledgers or {p: Ledger(p) for p in ("tiles", "static")}
    left = max(0, dynamic_stop - dynamic_used)
    out = {"dynamic": {"used": int(dynamic_used), "freeLeft": left, "stopAt": int(dynamic_stop), "perPano": 1,
                       "freePanos": left, "free": FREE["dynamic"], "usdPer1000": USD_PER_1000["dynamic"]}}
    for p in ("tiles", "static"):
        lg = ledgers[p]
        m, t = lg.used()
        ml, tl = lg.left()
        e = {"used": m, "freeLeft": ml, "stopAt": lg.stops["month"], "perPano": PER_PANO[p],
             "freePanos": ml // PER_PANO[p], "free": FREE[p], "usdPer1000": USD_PER_1000[p]}
        if lg.stops["day"] is not None:
            e.update(usedToday=t, freeLeftToday=tl, dayStop=lg.stops["day"], freePanosToday=tl // PER_PANO[p])
        out[p] = e
    return out


def plan(n: int, pools: dict, today_only: bool = False) -> tuple[list[dict], int]:
    """Share n new panos across the pools in ORDER: ([{pool, panos}] for pools that take any, panos left over).
    today_only: tiles limited to what fits today (a capture run); else the month (the review)."""
    out, left = [], int(n)
    for p in ORDER:
        if left <= 0:
            break
        cap = pools[p]["freePanos"]
        if today_only and "freePanosToday" in pools[p]:
            cap = min(cap, pools[p]["freePanosToday"])
        k = min(left, max(0, int(cap)))
        if k:
            out.append({"pool": p, "panos": k})
            left -= k
    return out, left


# --- equirect from views ---------------------------------------------------------------------------------------

def _basis(heading: float, pitch: float):
    """Camera forward, right and up in E, N, U for a view at (heading, pitch), roll 0."""
    h, p = math.radians(heading), math.radians(pitch)
    fwd = np.array([math.cos(p) * math.sin(h), math.cos(p) * math.cos(h), math.sin(p)])
    right = np.array([math.cos(h), -math.sin(h), 0.0])
    up = np.cross(right, fwd)
    return fwd, right, up


def views_to_equirect(views: list[tuple[float, float, np.ndarray]], width: int, fov: float, mask_px: int) -> np.ndarray:
    """An equirect (centre = heading 0, north; heading increasing to the right; top = up) from square pinhole views
    [(heading, pitch, BGR image)] of fov degrees. Each output pixel takes the view whose axis is nearest among those
    that see it outside their bottom mask_px rows (Google's logo and copyright), sampled bilinearly."""
    import cv2
    height = width // 2
    lon = (np.arange(width) + 0.5) / width * 2 * np.pi - np.pi
    lat = np.pi / 2 - (np.arange(height) + 0.5) / height * np.pi
    lon, lat = np.meshgrid(lon, lat)
    d = np.stack([np.cos(lat) * np.sin(lon), np.cos(lat) * np.cos(lon), np.sin(lat)], -1).astype(np.float32)
    best = np.full((height, width), -2.0, np.float32)
    out = np.zeros((height, width, 3), np.uint8)
    for heading, pitch, img in views:
        size = img.shape[1]
        f = (size / 2) / math.tan(math.radians(fov / 2))
        fwd, right, up = _basis(heading, pitch)
        z = d @ fwd.astype(np.float32)
        u = (d @ right.astype(np.float32)) / np.maximum(z, 1e-6) * f + size / 2
        v = -(d @ up.astype(np.float32)) / np.maximum(z, 1e-6) * f + size / 2
        ok = (z > 0) & (u >= 0) & (u < size - 1) & (v >= 0) & (v < size - 1 - mask_px) & (z > best)
        if not ok.any():
            continue
        sample = cv2.remap(img, u.astype(np.float32), v.astype(np.float32), cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        out[ok] = sample[ok]
        best[ok] = z[ok]
    return out


def level(raw: np.ndarray, heading: float, tilt: float, roll: float, width: int) -> np.ndarray:
    """A Street View tiles mosaic as the package stores panos: levelled and north-centred (centerHeading 0).
    The mosaic's centre column faces the metadata `heading`; its camera is pitched by tilt - 90 (tilt 90 = level)
    and rolled clockwise by `roll` about its forward axis. Fitted on a pano held both ways (Mount Vernon
    uUXV2RzBTpYUM4XDB0X0zQ, 2026-11-18): this convention matched the browser capture at 0.95 correlation, the
    unlevelled mosaic at 0.04 and the other sign combinations at about 0."""
    import cv2
    h = width // 2
    lon = (np.arange(width) + 0.5) / width * 2 * np.pi - np.pi
    lat = np.pi / 2 - (np.arange(h) + 0.5) / h * np.pi
    lon, lat = np.meshgrid(lon, lat)
    d = np.stack([np.cos(lat) * np.sin(lon), np.cos(lat) * np.cos(lon), np.sin(lat)], -1).astype(np.float32)
    H, p, r = math.radians(heading), math.radians(tilt - 90.0), math.radians(roll)
    f = np.array([math.cos(p) * math.sin(H), math.cos(p) * math.cos(H), math.sin(p)])
    rt = np.array([math.cos(H), -math.sin(H), 0.0])
    u = np.cross(rt, f)
    rt2, u2 = rt * math.cos(r) - u * math.sin(r), u * math.cos(r) + rt * math.sin(r)
    x, y, z = d @ rt2.astype(np.float32), d @ u2.astype(np.float32), d @ f.astype(np.float32)
    lon_r, lat_r = np.arctan2(x, z), np.arcsin(np.clip(y, -1, 1))
    RH, RW = raw.shape[:2]
    mx = ((lon_r / (2 * np.pi) + 0.5) % 1.0) * RW - 0.5
    my = (0.5 - lat_r / np.pi) * RH - 0.5
    return cv2.remap(raw, mx.astype(np.float32), my.astype(np.float32), cv2.INTER_LINEAR, borderMode=cv2.BORDER_WRAP)


# --- providers -----------------------------------------------------------------------------------------------

def _get(url: str, params: dict, timeout: float = 30) -> tuple[int, bytes]:
    import requests
    try:
        r = requests.get(url, params=params, timeout=timeout)
        return r.status_code, r.content
    except requests.RequestException as e:
        return 599, type(e).__name__.encode()  # never the exception text: the URL holds the key


class PoolClosed(RuntimeError):
    """The pool has no room for a whole pano today or this month."""


class PoolsExhausted(RuntimeError):
    """Panos no pool can take today; a rerun (tomorrow for the tiles' daily stop, next month for the rest) resumes."""

    def __init__(self, n: int, ids: list[str] | None = None):
        super().__init__(f"{n} panos left: no free pool has room for them today; a rerun resumes")
        self.n, self.ids = n, ids or []


def max_zoom(meta: dict) -> int:
    """The zoom of a pano's full image (imageWidth): the level whose tile row first covers it. 5 for Google's own
    (16384 = 512 x 2^5; 13312 too), 4 for a contributor's 7070-wide photosphere: taken as 5, its zoom-3 tiles were
    its top-left quarter (the Mourtzinos tower's capture, 2026-11-19)."""
    tw = int(meta.get("tileWidth") or TILE_PX)
    return max(0, math.ceil(math.log2(max(float(meta["imageWidth"]) / tw, 1.0)) - 1e-9))


def tile_grid(meta: dict, zoom: int = TILE_ZOOM) -> tuple[int, int, int, int]:
    """(cols, rows, width, height) of a pano at zoom: the full image (max_zoom) halved per level below it."""
    top = max_zoom(meta)
    w = int(round(float(meta["imageWidth"]) / 2 ** (top - zoom)))
    h = int(round(float(meta["imageHeight"]) / 2 ** (top - zoom)))
    tw, th = int(meta.get("tileWidth") or TILE_PX), int(meta.get("tileHeight") or TILE_PX)
    return math.ceil(w / tw), math.ceil(h / th), w, h


def tile_zoom(meta: dict) -> int:
    """The highest zoom, up to the full image's, whose grid stays within PER_PANO["tiles"] requests: 3 for Google's
    own 16384-wide panos (32 tiles); 3 for a contributor's 7070-wide photosphere too, whose full image is its zoom 4
    (98 tiles), so zoom 3 is 3535 x 1768 in 28."""
    for z in range(max_zoom(meta), -1, -1):
        cols, rows, _, _ = tile_grid(meta, z)
        if cols * rows <= PER_PANO["tiles"]:
            return z
    return 0


def fetch_tiles(pano_id: str, key: str, ledger: Ledger, session=None, get=_get, meta: dict | None = None, near=None,
                out_w: int = 4096) -> tuple[np.ndarray, dict]:
    """A pano from Street View tiles at zoom 3, stitched, levelled and north-centred at out_w x out_w/2 (BGR), as
    the package stores every pano (centerHeading 0). Returns (image, info) with the request count and the pano id
    the tiles came from. Many ids the selection holds are not known to Map Tiles (re-published: 13 of 21 Mount
    Vernon ids on 2026-11-18); then the nearest Map Tiles pano within 10 m of `near` (lat, lon) is used, by the free
    metadata call. Raises PoolClosed before any tile when the ledger has no room."""
    import cv2
    from .svlinks import Tiles
    tiles = session or Tiles(key)
    m = meta or tiles.meta(pano=pano_id)  # free
    if not m and near:
        m = tiles.meta(lat=near[0], lng=near[1], radius=10)  # free: the same place under its Map Tiles id
    if not m or not m.get("imageWidth"):
        raise RuntimeError(f"{pano_id}: no tile metadata")
    pano_id = m.get("panoId") or pano_id
    zoom = tile_zoom(m)
    cols, rows, w, h = tile_grid(m, zoom)
    n = cols * rows
    if not ledger.room(n):
        raise PoolClosed(f"tiles: no room for {n} requests ({ledger.left()} left)")
    mosaic = np.zeros((rows * TILE_PX, cols * TILE_PX, 3), np.uint8)
    session_token = tiles.session()  # free
    made, refused, errors = [0], [0], []

    def one(xy):
        x, y = xy
        with _lock:
            made[0] += 1
        st, body = get(f"{TILE}/streetview/tiles/{zoom}/{x}/{y}", {"session": session_token, "key": key, "panoId": pano_id})
        if st == 429:  # refused by Google's quota: not served, not billed, not counted
            with _lock:
                refused[0] += 1
        tile = cv2.imdecode(np.frombuffer(body, np.uint8), cv2.IMREAD_COLOR) if st == 200 else None
        if tile is None:
            errors.append(f"tile {x},{y} answered {st}")
            return
        mosaic[y * TILE_PX:y * TILE_PX + tile.shape[0], x * TILE_PX:x * TILE_PX + tile.shape[1]] = tile
    try:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=TILE_WORKERS) as ex:
            list(ex.map(one, [(x, y) for y in range(rows) for x in range(cols)]))
        if errors:
            raise RuntimeError(f"{pano_id}: {errors[0]} ({len(errors)} of {n} failed)")
    finally:
        ledger.record(made[0] - refused[0], pano_id if made[0] == n and not errors else None)
    made = made[0]
    raw = cv2.resize(mosaic[:h, :w], (out_w, out_w // 2), interpolation=cv2.INTER_AREA)
    img = level(raw, float(m.get("heading") or 0.0), float(m.get("tilt") or 90.0), float(m.get("roll") or 0.0), out_w)
    return img, {"provider": "streetview-tiles", "centerHeading": 0.0, "panoId": m.get("panoId") or pano_id,
                 "metaHeading": m.get("heading"), "tilt": m.get("tilt"), "roll": m.get("roll"), "requests": made,
                 "grid": [cols, rows], "zoom": zoom, "size": [w, h], "date": m.get("date"), "copyright": m.get("copyright"),
                 "lat": m.get("lat"), "lon": m.get("lng")}


def fetch_static(pano_id: str, key: str, ledger: Ledger, get=_get, out_w: int = 2560) -> tuple[np.ndarray, dict]:
    """A pano from six Street View Static images (640 px, fov 100 so each face's logo strip is covered by its
    neighbour), stitched to out_w x out_w/2, north at the centre (centerHeading 0). Raises PoolClosed before any
    image when the ledger has no room for all six."""
    import cv2
    n = len(FACES)
    if not ledger.room(n):
        raise PoolClosed(f"static: no room for {n} images ({ledger.left()} left)")
    made, errors, got = [0], [], {}

    def one(face):
        heading, pitch = face
        with _lock:
            made[0] += 1
        st, body = get(STATIC_URL, {"size": f"{STATIC_PX}x{STATIC_PX}", "pano": pano_id, "heading": f"{heading:g}",
                                    "pitch": f"{pitch:g}", "fov": f"{STATIC_FOV:g}", "return_error_code": "true", "key": key})
        img = cv2.imdecode(np.frombuffer(body, np.uint8), cv2.IMREAD_COLOR) if st == 200 else None
        if img is None:
            errors.append(f"static h{heading:g} p{pitch:g} answered {st}")
        else:
            got[face] = img
    try:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=len(FACES)) as ex:
            list(ex.map(one, FACES))
        if errors:
            raise RuntimeError(f"{pano_id}: {errors[0]} ({len(errors)} of {n} failed)")
    finally:
        ledger.record(made[0], pano_id if made[0] == n and not errors else None)
    views = [(h, p, got[(h, p)]) for h, p in FACES]
    made = made[0]
    return views_to_equirect(views, out_w, STATIC_FOV, STATIC_MASK_PX), {
        "provider": "streetview-static", "centerHeading": 0.0, "requests": made}


def save_jpg(img: np.ndarray, path: Path) -> None:
    import cv2
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part.jpg")
    cv2.imwrite(str(tmp), img, [cv2.IMWRITE_JPEG_QUALITY, 88])
    tmp.replace(path)


# --- a capture run across the pools (engine/package.py build_streetview(pools=True)) -----------------------------

def assign(missing: list[dict], pools: dict) -> dict:
    """The missing panos (route order) shared out: {"dynamic": [...], "tiles": [...], "static": [...], "left": [...]}
    by today's room in each pool, in ORDER."""
    steps, _ = plan(len(missing), pools, today_only=True)
    out, i = {p: [] for p in ORDER}, 0
    for st in steps:
        out[st["pool"]] = missing[i:i + st["panos"]]
        i += st["panos"]
    out["left"] = missing[i:]
    return out


def read_sources(path: Path) -> dict:
    from .wan_fast_replicate import read_json
    return read_json(path, None) or {}


def fetch_into(cands: list[dict], pool: str, panos_dir: Path, sources_file: Path, key: str, ledgers: dict | None = None,
               fetch=None, log=print) -> tuple[list[dict], list[dict]]:
    """Fetch each cand from `pool` ("tiles" or "static") into panos_dir/<panoId>.jpg and record its source in
    sources_file. A pano tiles cannot give (no Map Tiles pano near it, a failed tile) falls to static when static has
    room. A pool that has no room left (PoolClosed) is skipped for the rest of the run. Returns (fetched, not fetched)."""
    from .wan_fast_replicate import write_json
    ledgers = ledgers or {p: Ledger(p) for p in ("tiles", "static")}
    fetch = fetch or {"tiles": fetch_tiles, "static": fetch_static}
    sources = read_sources(sources_file)
    done, left, closed = [], [], set()
    session = None
    for c in cands:
        pid, got = c["panoId"], False
        for pl in [pool] + (["static"] if pool == "tiles" else []):
            if pl in closed:
                continue
            try:
                if pl == "tiles":
                    if session is None:
                        from .svlinks import Tiles
                        session = Tiles(key)
                    near = (c["lat"], c["lon"]) if c.get("lat") is not None and c.get("lon") is not None else None
                    img, info = fetch["tiles"](pid, key, ledgers["tiles"], session=session, near=near)
                else:
                    img, info = fetch["static"](pid, key, ledgers["static"])
            except PoolClosed as e:  # no room for a whole pano: this pool is done for this run
                log(f"pools: {pl} closed ({e})")
                closed.add(pl)
                continue
            except Exception as e:  # noqa: BLE001  this pano's failure: the next pool, else left for a rerun
                log(f"pools: {pid} by {pl} failed: {str(e)[:160]}")
                continue
            save_jpg(img, panos_dir / f"{pid}.jpg")
            sources[pid] = {"provider": info["provider"], "centerHeading": info["centerHeading"],
                            "width": int(img.shape[1]), "height": int(img.shape[0]), "requests": info["requests"],
                            **({"sourcePanoId": info["panoId"]} if info.get("panoId") and info["panoId"] != pid else {}),
                            **({k2: info[k2] for k2 in ("date", "lat", "lon") if info.get(k2) is not None})}
            write_json(sources_file, sources)
            done.append(c)
            got = True
            break
        if not got:
            left.append(c)
    write_json(sources_file, sources)
    return done, left
