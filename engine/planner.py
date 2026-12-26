"""Plan a journey: geocode, gather seeds in the corridor, route on the heat map, write the Rail.

Deterministic throughout: the same request and the same cached seed data give
the same Rail.
"""
from __future__ import annotations

import math
import sys
import time

import numpy as np
import shapely
from shapely.geometry import LineString, Point

from . import geocode, heat, rail, router
from .geo import haversine_m, to_lonlat, to_metric
from .seeds import heritage, osm_features, traces

PROFILES = {"foot": "foot", "bike": "bike"}
DEFAULT_MODEL = {"foot": "scenic-walk", "bike": "scenic-ride"}
DEFAULT_DETOUR_PCT = {"scenic-walk": 60, "easy-walk": 25, "scenic-ride": 40}
MIN_HEAT_SCORE = 0.4
SCENIC_KINDS = {"park", "water", "pier", "named_path", "route_relation", "stream"}


def log(msg: str):
    print(f"[plan] {msg}", file=sys.stderr, flush=True)


def corridor(a: dict, b: dict, detour_pct: float):
    """Buffered A-B segment in metres: wide enough for the detour budget, and at
    least 800 m so short trips still see the parks one block over."""
    ax, ay = to_metric(a["lon"], a["lat"])
    bx, by = to_metric(b["lon"], b["lat"])
    d = math.hypot(bx - ax, by - ay)
    # A detour of p percent over a straight line of length d can bulge
    # sqrt(((1+p)d/2)^2 - (d/2)^2) to the side.
    bulge = math.sqrt(max(0.0, ((1 + detour_pct / 100) * d / 2) ** 2 - (d / 2) ** 2))
    width = max(800.0, min(bulge, 0.5 * d))
    return LineString([(ax, ay), (bx, by)]).buffer(width), d


def lonlat_bbox(geom_m, pad_m=0.0):
    minx, miny, maxx, maxy = geom_m.buffer(pad_m).bounds
    lons, lats = to_lonlat([minx, maxx, minx, maxx], [miny, miny, maxy, maxy])
    return (min(lons), min(lats), max(lons), max(lats))


def route_line_m(path) -> LineString:
    c = np.array(path["points"]["coordinates"])
    x, y = to_metric(c[:, 0], c[:, 1])
    return LineString(np.column_stack([x, y]))


def scenic_share(line_m: LineString, scenic_union) -> float:
    if scenic_union is None or line_m.length == 0:
        return 0.0
    return float(line_m.intersection(scenic_union).length / line_m.length)


def plan(origin: str, destination: str, mode: str = "foot", model_name: str | None = None,
         theme: str | None = None, n_stops: int = 5, max_detour_pct: float | None = None,
         slug: str | None = None, prefer_imagery: float = 0.0) -> dict:
    t0 = time.time()
    profile = PROFILES[mode]
    model_name = model_name or DEFAULT_MODEL[mode]
    detour = max_detour_pct if max_detour_pct is not None else DEFAULT_DETOUR_PCT.get(model_name, 40)
    request = {"origin": {"query": origin}, "destination": {"query": destination}, "mode": mode,
               "model": model_name, "theme": theme, "stops": {"count": n_stops},
               "constraints": {"maxDetourPct": detour}, "preferImagery": prefer_imagery}
    seeds: list[dict] = []

    # 1. Geocode (Nominatim, one cached request per endpoint).
    a, b = geocode.geocode(origin), geocode.geocode(destination)
    log(f"origin {a['lat']:.5f},{a['lon']:.5f} ({a['displayName'][:60]})")
    log(f"destination {b['lat']:.5f},{b['lon']:.5f} ({b['displayName'][:60]})")
    corr, straight = corridor(a, b, detour)
    bbox = lonlat_bbox(corr, heat.CUTOFF_M)

    # 2. Seeds: OSM scenic features and route relations.
    feats, osm_note = osm_features.corridor_features(bbox)
    log(f"osm: {osm_note}")
    for f in feats:
        f["geom_m"] = heat._project(f["geom"])
        if theme == "historic" and f["kind"] == "poi" and f.get("tags", {}).get("historic"):
            f["sim"] = 0.85
        if theme == "waterfront" and f["kind"] in {"water", "pier"}:
            f["sim"] = min(1.0, f["sim"] + 0.05)
    routes_used = [f for f in feats if f["kind"] == "route_relation" and f["geom_m"].intersects(corr)]

    # 3. Seeds: Explore Baltimore Heritage sites inside the corridor.
    tours = heritage.tours()
    tours_by_item: dict[int, list[str]] = {}
    for t in tours:
        for iid in t["itemIds"]:
            tours_by_item.setdefault(iid, []).append(t["title"])
    sites = []
    for s in heritage.items():
        x, y = to_metric(s["lon"], s["lat"])
        if corr.contains(Point(x, y)):
            s["xy"] = (x, y)
            s["tours"] = tours_by_item.get(s["id"], [])
            s["theme"] = heritage.theme_score(s, theme, s["tours"])
            sites.append(s)
    log(f"heritage: {len(sites)} sites in corridor")

    # 4. Seeds: OSM GPS trackpoint density.
    # Traces only matter near where the route can go: a tighter band than the corridor.
    ax_, ay_ = to_metric(a["lon"], a["lat"])
    bx_, by_ = to_metric(b["lon"], b["lat"])
    band = heat._unproject(LineString([(ax_, ay_), (bx_, by_)]).buffer(1200.0))
    pts, tnote = traces.trackpoints(band)
    tbox = band.bounds
    log(f"traces: {tnote}")

    # 5. Heat map and areas.
    grid = heat.HeatGrid.for_bbox(bbox)
    for f in feats:
        grid.add_feature(f["geom_m"], f["sim"])
    site_sim = 0.8 if theme in (None, "historic") else 0.65
    for s in sites:
        grid.add_feature(Point(s["xy"]), site_sim * (0.85 + 0.15 * s["theme"]))
    grid.add_density(pts)
    areas = grid.areas()

    # 5b. Optional: prefer edges where Mapillary sequences exist (playable street level).
    seq_note = None
    if prefer_imagery > 0:
        from .seeds import mapillary_seq
        seqs, seq_note = mapillary_seq.sequences(heat._unproject(corr))
        if seqs:
            lines_m = [heat._project(q["geom"]) for q in seqs]
            cover = shapely.union_all([g.buffer(12) for g in lines_m]).intersection(corr).simplify(6).buffer(0)
            parts = [g for g in getattr(cover, "geoms", [cover]) if g.area > 400]
            if parts:
                cover = shapely.MultiPolygon(parts) if len(parts) > 1 else parts[0]
                areas.append({"id": "imagery", "multiply_by": round(1 + 3 * prefer_imagery, 3), "threshold": None,
                              "geometry": shapely.geometry.mapping(heat._unproject(cover))})
        log(f"mapillary sequences: {seq_note}")
    log(f"heat grid {grid.nx}x{grid.ny}, gini {grid.gini():.2f}, areas {[x['id'] for x in areas]}")

    # 6. Route: baseline, then scenic with areas inside the detour budget.
    base = router.route([(a["lat"], a["lon"]), (b["lat"], b["lon"])], profile)
    budget = base["distance"] * (1 + detour / 100)
    base_model = router.load_model(model_name)
    di = base_model.get("distance_influence", 70)
    for attempt in range(5):
        cm = router.with_areas(base_model, areas, distance_influence=di)
        scenic = router.route([(a["lat"], a["lon"]), (b["lat"], b["lon"])], profile, cm)
        if scenic["distance"] <= budget:
            break
        log(f"scenic {scenic['distance']:.0f} m over budget {budget:.0f} m; distance_influence {di} -> {di * 2}")
        di *= 2
    score = grid.score_route(scenic["points"]["coordinates"])
    log(f"baseline {base['distance']:.0f} m, scenic {scenic['distance']:.0f} m, heat score {score:.2f}")

    # 7. Peaks fallback (scenic-routing-mcp section 4) when heat alone missed the hot zones.
    vias: list[dict] = []
    peaks_used: list[tuple] = []
    if score < MIN_HEAT_SCORE:
        peaks = [p for p in grid.peaks() if corr.contains(Point(*to_metric(p[1], p[0])))]
        log(f"heat score under {MIN_HEAT_SCORE}: {len(peaks)} peaks")
        for n in (3, 6, 10):
            subset = heat.best_peak_subset((a["lat"], a["lon"]), (b["lat"], b["lon"]), peaks[:n], budget)
            if not subset:
                continue
            pts_ = [(a["lat"], a["lon"])] + [(p[0], p[1]) for p in subset] + [(b["lat"], b["lon"])]
            cand = router.route(pts_, profile, cm)
            sc = grid.score_route(cand["points"]["coordinates"])
            if cand["distance"] <= budget * 1.1 and sc > score:
                scenic, score, peaks_used = cand, sc, subset
                if sc >= MIN_HEAT_SCORE:
                    break
        vias += [{"lat": p[0], "lon": p[1], "kind": "peak", "heat": round(p[2], 3)} for p in peaks_used]

    # 8. Stops: rank heritage sites by theme match, detour and spread; far ones become via-points.
    line = route_line_m(scenic)
    for s in sites:
        s["distM"] = line.distance(Point(s["xy"]))
        s["along"] = line.project(Point(s["xy"]))
        detour_km = 2 * s["distM"] / 1000
        s["score"] = s["theme"] / (1 + 4 * detour_km)
    pool = sorted((s for s in sites if s["distM"] <= 300), key=lambda s: -s["score"])
    chosen: list[dict] = []
    for s in pool:
        if len(chosen) >= n_stops:
            break
        if all(abs(s["along"] - c["along"]) >= 350 for c in chosen):
            chosen.append(s)
    chosen.sort(key=lambda s: s["along"])
    stop_vias = [s for s in chosen if s["distM"] > 60]
    if stop_vias or peaks_used:
        ordered = sorted(
            [{"lat": s["lat"], "lon": s["lon"], "kind": "stop", "id": s["id"], "along": s["along"]} for s in stop_vias]
            + [{**v, "along": line.project(Point(*to_metric(v["lon"], v["lat"])))} for v in vias],
            key=lambda v: v["along"])
        while ordered:
            pts_ = [(a["lat"], a["lon"])] + [(v["lat"], v["lon"]) for v in ordered] + [(b["lat"], b["lon"])]
            cand = router.route(pts_, profile, cm)
            if cand["distance"] <= budget * 1.15:
                scenic = cand
                break
            # Over budget: drop the stop via that costs the most detour, keep it as an off-rail stop.
            stop_only = [v for v in ordered if v["kind"] == "stop"]
            if not stop_only:
                break
            worst = max(stop_only, key=lambda v: next(s["distM"] for s in chosen if s["id"] == v["id"]))
            ordered.remove(worst)
            log(f"via for stop {worst['id']} dropped: route over budget")
        vias = [{k: v[k] for k in v if k != "along"} for v in ordered]
        score = grid.score_route(scenic["points"]["coordinates"])

    # 9. Stories for the chosen stops (short excerpt plus link).
    stops = []
    for s in chosen:
        st = heritage.story(s["id"])
        stops.append({"id": f"ebh-{s['id']}", "title": s["title"], "subtitle": s["subtitle"],
                      "lat": s["lat"], "lon": s["lon"], "caption": st["caption"], "story": st["text"], "sourceUrl": st["url"],
                      "imageUrl": s["image"], "source": "Explore Baltimore Heritage", "tours": s["tours"],
                      "themeScore": round(s["theme"], 3), "rankScore": round(s["score"], 3)})
        seeds.append({"source": "explore.baltimoreheritage.org", "id": s["id"], "name": s["title"],
                      "role": "story", "url": st["url"], "license": heritage.LICENSE})
    for t in {t for s in chosen for t in s["tours"]}:
        tid = next(x["id"] for x in tours if x["title"] == t)
        seeds.append({"source": "explore.baltimoreheritage.org", "id": f"tour-{tid}", "name": t, "role": "story",
                      "url": f"{heritage.BASE}/tours/show/{tid}", "license": heritage.LICENSE})

    # 10. Provenance for the heat-map seeds.
    final_line = route_line_m(scenic)
    for f in routes_used:
        overlap = final_line.intersection(f["geom_m"].buffer(25)).length / max(final_line.length, 1)
        if overlap < 0.01:
            continue  # in the heat map, but the Rail does not follow it
        seeds.append({"source": "openstreetmap", "id": f["osm"], "name": f["name"], "role": "heat",
                      "overlapPct": round(100 * overlap, 1), "license": osm_features.LICENSE})
    seeds.append({"source": "openstreetmap", "id": "scenic-features", "name": "parks, water, piers, named paths",
                  "role": "heat", "count": len(feats), "note": osm_note, "license": osm_features.LICENSE})
    if seq_note:
        seeds.append({"source": "mapillary", "id": f"sequences-z{seq_note['zoom']}", "name": "Mapillary sequence coverage",
                      "role": "heat", **seq_note, "weight": prefer_imagery, "license": "Mapillary, CC BY-SA 4.0 (geometry and ids only)"})
    seeds.append({"source": "api.openstreetmap.org/trackpoints", "id": "bbox:" + ",".join(f"{v:.4f}" for v in tbox),
                  "name": "OSM public GPS trackpoints (density)", "role": "heat", **tnote, "license": traces.LICENSE})
    seeds += [{"source": "heat-peak", "id": f"peak-{i}", "name": f"heat peak {v['lat']:.5f},{v['lon']:.5f}",
               "role": "via", "license": "derived"} for i, v in enumerate(vias) if v["kind"] == "peak"]

    # 11. Evidence stats: scenic share and road classes, baseline against the chosen route.
    sc_geoms = [f["geom_m"] for f in feats if f["kind"] in SCENIC_KINDS]
    scenic_union = shapely.union_all([g.buffer(40) for g in sc_geoms]) if sc_geoms else None
    base_line = route_line_m(base)
    stats = {
        "straightLineM": round(straight, 1),
        "baselineLengthM": round(base["distance"], 1),
        "detourPct": round(100 * (scenic["distance"] / base["distance"] - 1), 1),
        "heatScore": round(score, 3),
        "baselineHeatScore": round(grid.score_route(base["points"]["coordinates"]), 3),
        "scenicSharePct": round(100 * scenic_share(final_line, scenic_union), 1),
        "baselineScenicSharePct": round(100 * scenic_share(base_line, scenic_union), 1),
        "roadClassShare": router.detail_shares(scenic, "road_class"),
        "baselineRoadClassShare": router.detail_shares(base, "road_class"),
    }
    stats["why"] = why_this_route(scenic, seeds, profile, model_name, areas, a, b, stats)
    log(f"why: {stats['why']}")
    router_meta = {"engine": "GraphHopper 11.1 (local)", "profile": profile, "model": model_name,
                   "distanceInfluence": di, "areas": [{k: x[k] for k in ("id", "multiply_by", "threshold")} for x in areas],
                   "viaPoints": vias, "detourBudgetM": round(budget, 1)}
    endpoints = {"origin": a, "destination": b}
    slug = slug or slugify(f"{origin} to {destination} {model_name}" + (" imagery" if prefer_imagery > 0 else ""))
    out = rail.write(request, endpoints, scenic, router_meta, stops, seeds, stats, slug)
    out["_debug"] = {"heatAreas": areas, "baseline": base["points"]["coordinates"],
                     "corridor": shapely.geometry.mapping(heat._unproject(corr)),
                     "scenicFeatures": [{"kind": f["kind"], "name": f.get("name", ""), "geom": shapely.geometry.mapping(f["geom"])}
                                        for f in feats if f["kind"] in {"park", "water", "pier"}]}
    log(f"done in {time.time() - t0:.1f}s")
    return out


MAIN_ROADS = ("primary", "secondary", "trunk")
PATH_CLASSES = ("footway", "path", "pedestrian", "steps", "cycleway", "living_street")


def why_this_route(path, seeds, profile, model_name, areas, a, b, stats) -> str:
    """One line: the dominant seed routes followed, and any trade the mode forced."""
    followed = sorted((s for s in seeds if s.get("role") == "heat" and s.get("overlapPct", 0) >= 5),
                      key=lambda s: -s["overlapPct"])[:2]
    named = [f"{s['name']} ({s['overlapPct']:.0f}%)" for s in followed if not s["name"].startswith("route ")]
    head = ("Follows " + " and ".join(named)) if named else (
        f"Keeps {stats['scenicSharePct']:.0f}% within 40 m of parks, water and named paths")
    main = sum(stats["roadClassShare"].get(k, 0) for k in MAIN_ROADS)
    if main < 0.10:
        return f"{head}; {100 * main:.0f}% on main roads."
    # Name the main roads used, longest first.
    classes, names = router.segment_values(path, "road_class"), router.segment_values(path, "street_name")
    coords = path["points"]["coordinates"]
    from .geo import haversine_m
    length: dict[str, float] = {}
    for i, (c, n) in enumerate(zip(classes, names)):
        if c in MAIN_ROADS and n:
            length[n] = length.get(n, 0) + haversine_m(coords[i][1], coords[i][0], coords[i + 1][1], coords[i + 1][0])
    streets = ", ".join(sorted(length, key=lambda k: -length[k])[:2]) or "unnamed main roads"
    reason = ""
    if profile == "bike":
        # Would a walker take quieter paths here? Then the paths are closed to bikes.
        foot = router.route([(a["lat"], a["lon"]), (b["lat"], b["lon"])], "foot",
                            router.with_areas(router.load_model("scenic-walk"), areas))
        fshare = router.detail_shares(foot, "road_class")
        fmain = sum(fshare.get(k, 0) for k in MAIN_ROADS)
        fpath = sum(fshare.get(k, 0) for k in ("footway", "pedestrian", "path", "steps"))
        if fmain < main - 0.10 and fpath > 0.3:
            reason = (f" because the footways and pedestrian promenade a walker would take here "
                      f"({100 * fpath:.0f}% of the walking route) are closed to bikes")
    elif model_name == "easy-walk":
        reason = " to avoid steps and steep or unpaved paths"
    return f"{head}; {100 * main:.0f}% on main roads ({streets}){reason}."


def slugify(text: str) -> str:
    import re
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:80]
