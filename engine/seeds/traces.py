"""OSM public GPS traces as evidence of use: trackpoint density over the corridor.

api/0.6/trackpoints returns at most 5,000 points a page. Points from
non-trackable traces come back shuffled, so the engine uses them as density
only, never as ordered paths. It is an editing API, so requests stay light:
the corridor is covered by small tiles (a 0.09 degree box answered 429 on
2026-10-14 while 0.03 degree boxes answered 200), one page each, spaced two
seconds apart, cached under data/cache/traces for 90 days.
"""
from __future__ import annotations

import math
import re
import time

from .. import net

URL = "https://api.openstreetmap.org/api/0.6/trackpoints"
LICENSE = "OSM public GPS traces, uploader licences; density use only"
TILE_DEG = 0.03
MAX_TILES = 16
_PT = re.compile(r'<trkpt\s+lat="([-\d.]+)"\s+lon="([-\d.]+)"')


def tiles_for(corridor_lonlat, tile_deg: float = TILE_DEG):
    """Grid-aligned tiles (west, south, east, north) that intersect a lon/lat polygon."""
    from shapely.geometry import box
    w, s, e, n = corridor_lonlat.bounds
    out = []
    for i in range(math.floor(w / tile_deg), math.ceil(e / tile_deg)):
        for j in range(math.floor(s / tile_deg), math.ceil(n / tile_deg)):
            t = (i * tile_deg, j * tile_deg, (i + 1) * tile_deg, (j + 1) * tile_deg)
            if box(*t).intersects(corridor_lonlat):
                out.append(t)
    return out


def _fetch(tile, page):
    w, s, e, n = tile
    params = {"bbox": f"{w:.5f},{s:.5f},{e:.5f},{n:.5f}", "page": page}
    try:
        return net.cached_text("traces", URL, params, timeout=60, max_age_days=90, ext="gpx")
    except Exception as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status != 429:
            raise
        retry = getattr(exc.response, "headers", {}).get("Retry-After")
        time.sleep(min(30.0, float(retry)) if retry and retry.isdigit() else 8.0)
        return net.cached_text("traces", URL, params, timeout=60, max_age_days=90, ext="gpx")


def trackpoints(corridor_lonlat, pages_per_tile: int = 1) -> tuple[list[tuple[float, float]], dict]:
    """Returns [(lat, lon)] over the corridor and a fetch note."""
    tiles = tiles_for(corridor_lonlat)[:MAX_TILES]
    pts: list[tuple[float, float]] = []
    ok, failed = 0, []
    for t in tiles:
        for page in range(pages_per_tile):
            try:
                gpx = _fetch(t, page)
            except Exception as exc:
                failed.append(f"{t[0]:.2f},{t[1]:.2f}: {type(exc).__name__}")
                break
            found = [(float(a), float(b)) for a, b in _PT.findall(gpx)]
            pts.extend(found)
            ok += 1
            if len(found) < 5000:
                break
    note = {"tiles": len(tiles), "pagesFetched": ok, "points": len(pts), "tileDeg": TILE_DEG}
    if failed:
        note["failed"] = failed
    return pts, note
