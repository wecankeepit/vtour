"""Mapillary sequences as a routing seed: where street-level imagery exists.

Reads the public coverage vector tiles (mly1_public, `sequence` layer) at zoom
13, about 170 KB a tile, rather than paging the images endpoint over the whole
corridor. Only sequence ids, capture times and line geometry are used, and
the raw tiles are cached under data/cache/mapillary-vt. The planner buffers
the lines into a GraphHopper area so `--prefer-imagery` can trade some scenery
for playable street-level imagery.
"""
from __future__ import annotations

import math
import time

import mapbox_vector_tile
from shapely.geometry import LineString, MultiLineString, box

from .. import net
from ..imagery import env

TILE_URL = "https://tiles.mapillary.com/maps/vtp/mly1_public/2/{z}/{x}/{y}"
ZOOM = 13
LICENSE = "Mapillary coverage, CC BY-SA 4.0 (geometry and ids only)"
MAX_AGE_YEARS = 12


def _tile_xy(lon, lat, z):
    n = 2 ** z
    return int((lon + 180) / 360 * n), int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)


def _to_lonlat(tx, ty, px, py, extent, z):
    n = 2 ** z
    lon = (tx + px / extent) / n * 360 - 180
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (ty + py / extent) / n))))
    return lon, lat


def _tile(token, z, x, y) -> bytes:
    key = f"{TILE_URL.format(z=z, x=x, y=y)}"
    p = net.cache_path("mapillary-vt", key, "pbf")
    if p.exists() and time.time() - p.stat().st_mtime < 30 * 86400:
        return p.read_bytes()
    r = net.get(key, params={"access_token": token}, timeout=60)
    r.raise_for_status()
    p.write_bytes(r.content)
    return r.content


def sequences(corridor_lonlat) -> tuple[list[dict], dict]:
    """Sequence lines (lon/lat) intersecting a lon/lat polygon."""
    token = env("MAPILLARY_CLIENT_TOKEN")
    w, s, e, n = corridor_lonlat.bounds
    x0, y1 = _tile_xy(w, s, ZOOM)
    x1, y0 = _tile_xy(e, n, ZOOM)
    cutoff_ms = (time.time() - MAX_AGE_YEARS * 3.156e7) * 1000
    by_id: dict[str, dict] = {}
    tiles = 0
    for x in range(x0, x1 + 1):
        for y in range(y0, y1 + 1):
            data = mapbox_vector_tile.decode(_tile(token, ZOOM, x, y), default_options={"y_coord_down": True})
            tiles += 1
            layer = data.get("sequence", {})
            extent = layer.get("extent", 4096)
            for f in layer.get("features", []):
                props = f.get("properties", {})
                if (props.get("captured_at") or 0) < cutoff_ms:
                    continue
                g = f["geometry"]
                parts = [g["coordinates"]] if g["type"] == "LineString" else g["coordinates"] if g["type"] == "MultiLineString" else []
                for part in parts:
                    line = [_to_lonlat(x, y, px, py, extent, ZOOM) for px, py in part]
                    if len(line) < 2:
                        continue
                    sid = str(props.get("id"))
                    rec = by_id.setdefault(sid, {"id": sid, "capturedAt": props.get("captured_at"),
                                                 "pano": bool(props.get("is_pano")), "lines": []})
                    rec["lines"].append(line)
    out = []
    clip = corridor_lonlat
    for rec in by_id.values():
        geom = MultiLineString(rec["lines"]) if len(rec["lines"]) > 1 else LineString(rec["lines"][0])
        if geom.intersects(clip):
            out.append({**rec, "geom": geom})
    return out, {"tiles": tiles, "zoom": ZOOM, "sequences": len(out), "maxAgeYears": MAX_AGE_YEARS}


__all__ = ["sequences", "LICENSE", "box"]
