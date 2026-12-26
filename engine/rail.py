"""Rail writer: the route as a dense polyline parameterised by distance s.

Each sample carries lat, lon, s (cumulative metres), heading (bearing to the
next sample, low-passed over 15 m), groundM (GraphHopper SRTM height above
the EGM96 geoid) and groundEllM (WGS84 ellipsoid height for Cesium). Stops
are snapped to the nearest sample. Both players read only this file.
"""
from __future__ import annotations

import statistics
from datetime import datetime, timezone

import numpy as np
from shapely.geometry import LineString, Point

from . import terrain
from .geo import bearing_deg, headings, resample, to_metric
from .router import detail_ranges

RAIL_VERSION = 1
# How the stops were placed on the Rail, recorded as rail.json's snapRule: a request's rail stage made by an older
# rule is not kept as done on a resume (engine/tourd.py rail_current). 2 (2026-11-19): a stop's s through the samples'
# chord lengths (snap_stops); 1 (absent): the length along the chord line taken as an s, 0.37% short on the Mani.
SNAP_RULE = 2
SPACING_M = 5.0
HEADING_WINDOW_M = 15.0
CROSS_CHECK_SAMPLES = 10


def build_samples(coords) -> dict:
    r = resample(coords, SPACING_M)
    r["heading"] = headings(r["x"], r["y"], r["s"], HEADING_WINDOW_M)
    return r


def cross_check(r: dict) -> dict:
    """Compare GraphHopper heights with Re:Earth at a few samples; learn the geoid."""
    n = len(r["s"])
    idx = sorted(set(np.linspace(0, n - 1, CROSS_CHECK_SAMPLES).astype(int).tolist()))
    res = terrain.heights([(float(r["lat"][i]), float(r["lon"][i])) for i in idx])
    rows, geoids, diffs = [], [], []
    for i, h in zip(idx, res):
        row = {"s": round(float(r["s"][i]), 1), "graphhopperM": round(float(r["ele"][i]), 2)}
        if h:
            row.update({"reearthElevationM": round(h["elevation"], 2), "reearthGeoidM": round(h["geoid"], 2),
                        "reearthEllipsoidM": round(h["ellipsoid"], 2)})
            row["diffM"] = round(h["elevation"] - float(r["ele"][i]), 2)
            geoids.append(h["geoid"])
            diffs.append(row["diffM"])
        rows.append(row)
    geoid = statistics.median(geoids) if geoids else terrain.FALLBACK_GEOID_M
    return {
        "source": "Re:Earth terrain heights (terrain.reearth.land), keyless",
        "samples": rows,
        "answered": len(geoids),
        "meanAbsDiffM": round(statistics.fmean(abs(d) for d in diffs), 2) if diffs else None,
        "maxAbsDiffM": round(max(abs(d) for d in diffs), 2) if diffs else None,
        "geoidOffsetM": round(geoid, 2),
        "geoidSource": "Re:Earth median" if geoids else "fallback constant (Re:Earth unreachable)",
    }


def snap_stops(r: dict, stops: list[dict]) -> list[dict]:
    """Each stop's s: where its standing point (standLat/standLon, else the place) lies on the line. The line through
    the samples cuts the route's corners (its 5 m chords), so a length along it is shorter than the route's s by
    as much as the road winds; it is turned into s through the samples' own chord lengths. Taken as an s directly it
    put the Kardamyli ride's stops 0.37% of their s short: Fermor 17 m before its spur's end, Leuktron 45 m
    (2026-11-19)."""
    line = LineString(np.column_stack([r["x"], r["y"]]))
    chord = np.concatenate([[0.0], np.cumsum(np.hypot(np.diff(r["x"]), np.diff(r["y"])))])
    out = []
    for st in stops:
        # Where the tour stands for it when the route was built to reach it (engine/stopreach.py): the standing
        # point's own place on the line, not wherever else the line passes near the place.
        sx, sy = to_metric(st.get("standLon", st["lon"]), st.get("standLat", st["lat"]))
        x, y = to_metric(st["lon"], st["lat"])
        d_along = float(np.interp(line.project(Point(sx, sy)), chord, r["s"]))
        i = int(np.argmin(np.abs(np.asarray(r["s"]) - d_along)))
        lat_i, lon_i = float(r["lat"][i]), float(r["lon"][i])
        out.append({**st, "s": round(float(r["s"][i]), 1),
                    "offsetM": round(float(line.distance(Point(x, y))), 1),
                    "bearingFromRail": round(bearing_deg(lat_i, lon_i, st["lat"], st["lon"]), 1)})
    out.sort(key=lambda s: s["s"])
    return out


def write(request: dict, endpoints: dict, path: dict, router_meta: dict, stops: list[dict],
          seeds: list[dict], stats: dict, slug: str, attribution: list[str] | None = None) -> dict:
    """attribution: the provenance lines (default: the Baltimore planner's OSM, GraphHopper, SRTM and
    Explore Baltimore Heritage); engine/tourd.py passes its own for generated tours anywhere."""
    coords = path["points"]["coordinates"]
    r = build_samples(coords)
    xc = cross_check(r)
    geoid = xc["geoidOffsetM"]
    samples = [
        {"s": round(float(s), 1), "lat": round(float(la), 7), "lon": round(float(lo), 7),
         "heading": round(float(h), 2), "groundM": round(float(g), 2), "groundEllM": round(float(g) + geoid, 2)}
        for s, la, lo, h, g in zip(r["s"], r["lat"], r["lon"], r["heading"], r["ele"])
    ]
    snapped = snap_stops(r, stops)
    return {
        "version": RAIL_VERSION,
        "snapRule": SNAP_RULE,
        "slug": slug,
        "title": f"{endpoints['origin']['query']} to {endpoints['destination']['query']}",
        "createdAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "request": request,
        "endpoints": endpoints,
        "router": router_meta,
        "stats": {**stats, "lengthM": round(float(r["s"][-1]), 1), "sampleCount": len(samples),
                  "spacingM": SPACING_M, "headingWindowM": HEADING_WINDOW_M,
                  "ascendM": round(path.get("ascend", 0.0), 1), "descendM": round(path.get("descend", 0.0), 1)},
        "heightDatum": {
            "groundM": "GraphHopper SRTM 3 arc-second height, metres above the EGM96 geoid (about MSL)",
            "groundEllM": "groundM + geoidOffsetM: WGS84 ellipsoid height, what Cesium and Google 3D Tiles use",
            "geoidOffsetM": geoid,
            "crossCheck": xc,
        },
        "samples": samples,
        # Street names along the Rail, for the players' ticker (OSM `name` via GraphHopper).
        "streets": [{"s0": x["s0"], "s1": x["s1"], "name": x["value"]}
                    for x in detail_ranges(path, "street_name", float(r["s"][-1])) if x["value"]],
        "stops": snapped,
        # The foot spurs to stops off the road, out and back, in metres along the Rail (engine/stopreach.py).
        "spurs": [{"s0": x["s0"], "s1": x["s1"], "stopId": x["value"], "mode": "foot"}
                  for x in detail_ranges(path, "spur", float(r["s"][-1]))],
        "provenance": {
            "seeds": seeds,
            "attribution": attribution or [
                "Route and map data © OpenStreetMap contributors (ODbL)",
                "Routing: GraphHopper (Apache 2.0); elevation: SRTM (public domain)",
                "Stories: Explore Baltimore Heritage, linked per stop",
            ],
        },
    }
