"""OSM scenic features and route relations for the corridor.

Everything is read from the local Geofabrik extract via engine/osm_extract.py,
which writes data/osm/baltimore-scenic.geojson once: the same tags Overpass
would return, offline and deterministic.
"""
from __future__ import annotations

import json
from pathlib import Path

import requests
from shapely.geometry import box, shape

from ..osm_extract import OUT as LOCAL_EXTRACT, classify
from ..net import USER_AGENT

OVERPASS = ["https://overpass-api.de/api/interpreter", "https://overpass.kumi.systems/api/interpreter"]
LICENSE = "OpenStreetMap contributors, ODbL"


def overpass_routes(bbox) -> list[dict] | None:
    """Route relations via Overpass, or None when no instance answers."""
    w, s, e, n = bbox
    q = (f"[out:json][timeout:25];relation[route~\"^(foot|hiking|walking|bicycle)$\"]"
         f"({s},{w},{n},{e});out tags geom;")
    for url in OVERPASS:
        try:
            r = requests.post(url, data={"data": q}, timeout=8, headers={"User-Agent": USER_AGENT})
            if r.status_code == 200:
                out = []
                for rel in r.json().get("elements", []):
                    lines = [[[p["lon"], p["lat"]] for p in m["geometry"]]
                             for m in rel.get("members", []) if m.get("type") == "way" and m.get("geometry")]
                    if lines:
                        tags = rel.get("tags", {})
                        out.append({"type": "Feature",
                                    "geometry": {"type": "MultiLineString", "coordinates": lines},
                                    "properties": {"kind": "route_relation", "sim": 0.9,
                                                   "name": tags.get("name") or tags.get("ref") or "",
                                                   "route": tags.get("route"), "osm": f"relation/{rel['id']}"}})
                return out
        except requests.RequestException:
            continue
    return None


def corridor_features(bbox) -> tuple[list[dict], dict]:
    """Scenic features intersecting bbox (west, south, east, north), with a source note."""
    if not LOCAL_EXTRACT.exists():
        from ..osm_extract import extract
        extract()
    fc = json.loads(Path(LOCAL_EXTRACT).read_text())
    clip = box(*bbox)
    feats = []
    for f in fc["features"]:
        g = shape(f["geometry"])
        if g.intersects(clip):
            feats.append({"geom": g, **f["properties"]})
    # Route relations come from the same local extract. Overpass (overpass_routes)
    # stays available but is not called: on 2026-10-14 it was unreachable, then
    # answered with 0 relations where the extract has 77, and the same request
    # must give the same Rail.
    note = {"features": len(feats), "extract": str(LOCAL_EXTRACT.name),
            "routeRelations": f"{sum(f['kind'] == 'route_relation' for f in feats)} from the local PBF extract"}
    return feats, note


__all__ = ["corridor_features", "classify", "LICENSE"]
