"""Extract scenic features from the local Maryland PBF (no Overpass needed).

Writes data/osm/baltimore-scenic.geojson with one feature per park, water body,
waterfront edge, named promenade or trail, scenic point of interest, and OSM
route relation (route=foot|hiking|walking|bicycle) inside a bounding box.
Each feature carries `kind`, `sim` (scenic relevance in [0, 1], used by the
heat map like scenic-routing-mcp's similarity), `name` and `osm` (type/id).

This is the local stand-in for the Overpass queries in docs/PLAN.md: the same
tags, read from the same Geofabrik extract GraphHopper routes on. Run once:

    .venv/Scripts/python -m engine extract-osm
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import osmium
from osmium import geom
from osmium.filter import KeyFilter

ROOT = Path(__file__).resolve().parents[1]
PBF = ROOT / "router" / "data" / "maryland-latest.osm.pbf"
OUT = ROOT / "data" / "osm" / "baltimore-scenic.geojson"

# Baltimore City plus a margin: every corridor inside the city reuses this cache.
BALTIMORE_BBOX = (-76.73, 39.19, -76.51, 39.38)  # w, s, e, n

WATER_NATURAL = {"water", "bay", "coastline", "strait"}
PARK_LEISURE = {"park", "garden", "nature_reserve", "recreation_ground", "common", "dog_park"}
POI_TOURISM = {"viewpoint", "attraction", "museum", "artwork", "picnic_site"}
ROUTE_KINDS = {"foot", "hiking", "walking", "bicycle"}
PATH_HIGHWAYS = {"footway", "path", "pedestrian", "cycleway", "steps", "track", "bridleway"}
KEEP_TAGS = ("leisure", "natural", "waterway", "highway", "tourism", "historic",
             "landuse", "man_made", "boundary", "water")


def classify(tags) -> tuple[str, float] | None:
    """Map OSM tags to a scenic kind and a relevance weight, or None."""
    get = tags.get
    natural, waterway, leisure, landuse = get("natural"), get("waterway"), get("leisure"), get("landuse")
    if get("water") == "wastewater":
        return None
    if natural in WATER_NATURAL or waterway in {"riverbank", "river", "dock"} or landuse in {"reservoir", "basin"}:
        return ("water", 0.95)
    if waterway in {"stream", "canal"}:
        return ("stream", 0.75)
    if (leisure in PARK_LEISURE or landuse in {"recreation_ground", "village_green", "forest", "meadow"}
            or natural in {"wood", "scrub", "beach"} or get("boundary") in {"national_park", "protected_area"}):
        return ("park", 0.8)
    if get("highway") in PATH_HIGHWAYS and (get("name") or get("footway") == "promenade"):
        return ("named_path", 0.85)
    if get("man_made") in {"pier", "breakwater"} or leisure in {"marina", "slipway"}:
        return ("pier", 0.85)
    if get("tourism") in POI_TOURISM or get("historic") or get("memorial") or get("heritage"):
        return ("poi", 0.7)
    return None


def _in_bbox(lon, lat, bbox):
    w, s, e, n = bbox
    return w <= lon <= e and s <= lat <= n


def _feature(geometry, kind_sim, tags, src):
    return {
        "type": "Feature",
        "geometry": geometry,
        "properties": {
            "kind": kind_sim[0], "sim": kind_sim[1], "name": tags.get("name", ""), "osm": src,
            "tags": {k: tags.get(k) for k in KEEP_TAGS if tags.get(k)},
        },
    }


def extract(bbox=BALTIMORE_BBOX, out: Path = OUT) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    fab = geom.GeoJSONFactory()
    features = []

    # Pass 1: route relations and their member way ids. Relations come last in
    # a PBF, so they are read on their own before the way pass.
    routes: dict[int, dict] = {}
    way_to_routes: dict[int, list[int]] = {}
    for rel in osmium.FileProcessor(str(PBF), osmium.osm.RELATION).with_filter(KeyFilter("route")):
        if rel.tags.get("route") not in ROUTE_KINDS:
            continue
        routes[rel.id] = {
            "name": rel.tags.get("name") or rel.tags.get("ref") or f"route {rel.id}",
            "route": rel.tags.get("route"), "network": rel.tags.get("network", ""), "lines": [],
        }
        for m in rel.members:
            if m.type == "w":
                way_to_routes.setdefault(m.ref, []).append(rel.id)
    print(f"pass1: {len(routes)} route relations, {len(way_to_routes)} member ways", file=sys.stderr)

    # Pass 2: tagged nodes, ways and assembled areas inside the bbox.
    for obj in osmium.FileProcessor(str(PBF)).with_locations().with_areas():
        try:
            if obj.is_node():
                if not obj.tags or not obj.location.valid():
                    continue
                if not _in_bbox(obj.location.lon, obj.location.lat, bbox):
                    continue
                c = classify(obj.tags)
                if c and c[0] == "poi":
                    features.append(_feature(json.loads(fab.create_point(obj)), c, obj.tags, f"node/{obj.id}"))
            elif obj.is_way():
                if len(obj.nodes) < 2:
                    continue
                a, b = obj.nodes[0].location, obj.nodes[-1].location
                if not (_in_bbox(a.lon, a.lat, bbox) or _in_bbox(b.lon, b.lat, bbox)):
                    continue
                rids = way_to_routes.get(obj.id)
                if rids:
                    coords = json.loads(fab.create_linestring(obj))["coordinates"]
                    for rid in rids:
                        routes[rid]["lines"].append(coords)
                if not obj.tags:
                    continue
                c = classify(obj.tags)
                if not c or c[0] == "poi":
                    continue  # POI polygons come back as areas
                if obj.is_closed() and c[0] in {"water", "park", "pier"} and not obj.tags.get("highway") \
                        and obj.tags.get("natural") != "coastline":
                    continue  # comes back as an area
                features.append(_feature(json.loads(fab.create_linestring(obj)), c, obj.tags, f"way/{obj.id}"))
            elif obj.is_area():
                if not obj.tags:
                    continue
                c = classify(obj.tags)
                if not c:
                    continue
                g = json.loads(fab.create_multipolygon(obj))
                if not any(_in_bbox(x, y, bbox) for poly in g["coordinates"] for ring in poly for x, y in ring[::10]):
                    continue
                src = f"{'way' if obj.from_way() else 'relation'}/{obj.orig_id()}"
                features.append(_feature(g, c, obj.tags, src))
        except (osmium.InvalidLocationError, RuntimeError):
            continue

    for rid, r in routes.items():
        if not r["lines"]:
            continue
        features.append({
            "type": "Feature",
            "geometry": {"type": "MultiLineString", "coordinates": r["lines"]},
            "properties": {"kind": "route_relation", "sim": 0.9, "name": r["name"], "route": r["route"],
                           "network": r["network"], "osm": f"relation/{rid}", "tags": {}},
        })
    fc = {"type": "FeatureCollection", "bbox": list(bbox),
          "source": "OpenStreetMap contributors (ODbL), Geofabrik Maryland extract",
          "features": features}
    out.write_text(json.dumps(fc))
    kinds: dict[str, int] = {}
    for f in features:
        kinds[f["properties"]["kind"]] = kinds.get(f["properties"]["kind"], 0) + 1
    print(f"wrote {out} with {len(features)} features {kinds} in {time.time() - t0:.0f}s", file=sys.stderr)
    return out


if __name__ == "__main__":
    extract()
