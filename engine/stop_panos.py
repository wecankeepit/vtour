"""Dwell panorama per stop: the Street View pano a render holds at each stop,
chosen deliberately instead of "whichever pano is nearest the stop's s".

The panorama is chosen for seeing the place, not for being nearest where the tour stands (2026-11-19: the
Kardamyli ride's first stop showed a 2012 lane 286 m from the Mourtzinos tower, with no sight of it).

Candidates are the package's panos within WINDOW_M of the stop along the Rail, plus official panos the free
metadata endpoint finds around the Rail point at the stop, plus (place_panos) the panoramas around the place itself,
up to PLACE_REACH_M from it: official ones, and contributor photospheres from the outdoor search (never indoor
ones). In the street layout the walk stands in the dwell pano, so a candidate off the route (more than NEAR_M from
it) is left out; in the drone-led layout the drone carries the ride and the panorama is an inset at the stop, so
any panorama within reach of the place may serve. Each candidate gets its distance and bearing to the place (the
stop's coordinates) and a line-of-sight test: the segment from the pano to the place must not cross an OSM
building other than the one the place stands in (footprints from the local Overpass clone, around every
candidate), nor pass under the terrain (Re:Earth heights along it, the eye EYE_M over the pano's ground, the place
TARGET_UP_M over its own ground, or half way up its building), nor run more than CANOPY_MAX_M under a mapped canopy
(canopy_metres: OSM woods, scrub, olive groves, tree rows and trees, each at a nominal height, CANOPY_M; the Kardamyli
ride's Fermor pick showed a wall of trees, 24 m of wood under its sightline, and Leuktron's an olive grove). The
choice:

1. Google's own indoor panos (engine/indoor_panos.json) first, while contributor indoor photospheres there are
   left to live play;
2. an official Google pano with a clear line of sight: among those within SLACK_M of the one nearest the place,
   the newest capture date, then one already in the package (no extra capture), then the nearest;
3. where no official pano sees the place, a contributor photosphere within CONTRIB_NEAR_M of the place that sees
   it, the nearest (marked contributor, with its author for the attribution line);
4. otherwise the official panos as in 2, those whose sight was not checked first, then those without sight.
A stop with no pano within WINDOW_M along the Rail also takes the package's panos closest to the target (up to
FAR_M), e.g. where coverage ends short.

The result is written into the package's rail.stops[i].dwellPano:
{panoId, s, heading (true bearing to the place), pitch (to the place), distM, date, lineOfSight, inPackage,
contributor, author, why}.

    .venv\\Scripts\\python -m engine.stop_panos <package-name> [--write]
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import requests
from shapely.geometry import LineString, Point, Polygon

from .geo import haversine_m, to_metric
from .imagery import env
from .package import NEAR_M, PACKAGES, _rail_line, nearby_official, rail_s

WINDOW_M = 60.0
FAR_M = 400.0
SLACK_M = 25.0
EYE_M = 2.5  # Street View camera height above the ground
PLACE_REACH_M = 150.0  # place_panos: panoramas this near the place itself
PLACE_RINGS = ((0.0, 1), (25.0, 6), (60.0, 8), (100.0, 10), (150.0, 12))  # (radius m, probes) round the place
PLACE_PROBE_M = 30  # each probe's search radius, whole metres (the endpoint refuses "30.0")
CONTRIB_NEAR_M = 60.0  # a contributor photosphere only this near the place
TARGET_UP_M = 8.0  # the sightline's end over the place's ground when it is not a building mapped with a height: a
#   tower's or castle wall's upper part counts as seeing it (Leuktron Castle's hill hides its foot from the road)
TERRAIN_STEP_M = 15.0  # Re:Earth heights this far apart along a sightline
OWN_NEAR_M = 8.0  # a place's point this near a building's footprint stands in it
TERRAIN_MARGIN_M = 1.0
# Mapped vegetation across a sightline (2026-11-19). OSM gives these areas no height: each kind's nominal canopy (m).
CANOPY_M = {"wood": 12.0, "forest": 12.0, "tree_row": 8.0, "tree": 7.0, "orchard": 5.0, "scrub": 3.0, "heath": 0.5}
CANOPY_MAX_M = 5.0     # a sightline more than this long under a canopy does not see the place
CANOPY_STEP_M = 3.0    # the sightline is walked this often (Re:Earth's ground under each point)
CANOPY_NEAR_END_M = 8.0  # the last metres, at the place itself, are not counted (its own garden trees)
TREE_CROWN_M = 4.0     # a mapped single tree, and a tree row's half width  # the ground must rise this far over the sightline to block it
# The local Overpass by its IPv4 address, not "localhost": Windows resolves that to ::1 first, which Docker's port
# refuses after about 2 s before 127.0.0.1 answers (LA's 1,135 place queries, 2026-11-23: half of each query's time).
OVERPASS = "http://127.0.0.1:12345/api/interpreter"
INDOOR = Path(__file__).with_name("indoor_panos.json")


def bearing(lat1, lon1, lat2, lon2):
    p1, p2, dl = math.radians(lat1), math.radians(lat2), math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def buildings(lat, lon, radius=200):
    """OSM building footprints around a point, in metric coordinates, with a height guess."""
    q = f'[out:json][timeout:30];(way["building"](around:{radius},{lat},{lon}););out tags geom;'
    try:
        r = requests.post(OVERPASS, data={"data": q}, timeout=60)
        r.raise_for_status()
    except requests.RequestException:
        return None  # Overpass down: line of sight unknown
    out = []
    for w in r.json().get("elements", []):
        g = w.get("geometry") or []
        if len(g) < 4:
            continue
        x, y = to_metric([p["lon"] for p in g], [p["lat"] for p in g])
        poly = Polygon(zip(x, y)).buffer(0)
        t = w.get("tags", {})
        try:
            h = float(str(t["height"]).split()[0])
        except (KeyError, IndexError, ValueError):
            h = float(t.get("building:levels", 0) or 0) * 3.2 or 9.0
        out.append({"id": w["id"], "poly": poly, "heightM": h, "name": t.get("name")})
    return out


def author_of(copyright: str | None) -> str:
    """A contributor's name from Street View's copyright field: the metadata endpoint's (a copyright sign, then the
    name) or Map Tiles' ("From the Owner, Photo by: <name>")."""
    s = (copyright or "").replace("\u00a9", "").strip()
    for lead in ("From the Owner, Photo by:", "Photo by:"):
        if s.startswith(lead):
            s = s[len(lead):].strip()
    return s


def place_panos(key, lat, lon, reach=PLACE_REACH_M, meta=None) -> tuple[dict, int]:
    """({panoId: info}, probes): the panoramas around a place, from free metadata probes on rings round it
    (PLACE_RINGS, each probe searching PLACE_PROBE_M): official Google panos from the outdoor and default searches,
    contributor photospheres from the outdoor search only (the default one also answers indoor ones, which are left
    to live play). Each: panoId, lat, lon, date, copyright, official, distM (to the place); only those within reach.
    The default search runs only where the outdoor one found no official pano."""
    from .package import _offset
    from .imagery import _sv_meta
    meta = meta or _sv_meta
    pts = [_offset(lat, lon, r, k * 360.0 / n) if r else (lat, lon) for r, n in PLACE_RINGS for k in range(n)]
    found, probes = {}, 0
    for la, lo in pts:
        official = False
        for src in ("outdoor", "default"):
            if src == "default" and official:
                continue
            d = meta(key, la, lo, PLACE_PROBE_M, src)
            probes += 1
            if d.get("status") != "OK":
                continue
            off = "Google" in (d.get("copyright") or "")
            official = official or off
            if not off and src != "outdoor":
                continue
            loc = d.get("location") or {}
            if loc.get("lat") is None:
                continue
            dist = haversine_m(lat, lon, loc["lat"], loc["lng"])
            if dist <= reach and d["pano_id"] not in found:
                found[d["pano_id"]] = {"panoId": d["pano_id"], "lat": loc["lat"], "lon": loc["lng"], "date": d.get("date"),
                                       "copyright": d.get("copyright"), "official": off, "distM": round(dist, 1)}
    return found, probes


def terrain_clear(eye, target, ground_fn, step_m=TERRAIN_STEP_M) -> tuple[bool | None, float, float]:
    """(clear, eye ground, target ground): does the sightline from eye (lat, lon, metres over its ground) to
    target (lat, lon, metres over its ground) keep over the terrain? Re:Earth heights every step_m along it (the
    ends included; the points within step_m of either end only give the ends' ground). None when the ground is
    unknown at either end. ground_fn(points) -> [ellipsoid m or None]."""
    (la0, lo0, up0), (la1, lo1, up1) = eye, target
    d = haversine_m(la0, lo0, la1, lo1)
    n = max(1, int(d // step_m))
    pts = [(la0 + (la1 - la0) * k / n, lo0 + (lo1 - lo0) * k / n) for k in range(n + 1)]
    g = ground_fn(pts)
    if g[0] is None or g[-1] is None:
        return None, g[0] or 0.0, g[-1] or 0.0
    z0, z1 = g[0] + up0, g[-1] + up1
    for k in range(1, n):
        if g[k] is None:
            continue
        f = k / n
        if f * d < step_m or (1 - f) * d < step_m:
            continue
        if g[k] > z0 + (z1 - z0) * f + TERRAIN_MARGIN_M:
            return False, g[0], g[-1]
    return True, g[0], g[-1]


def vegetation(lat, lon, radius=200):
    """OSM vegetation around a point, in metric coordinates: [(kind, polygon)]: natural=wood|scrub|heath and
    landuse=forest|orchard areas, natural=tree_row lines and natural=tree nodes widened by TREE_CROWN_M. From the local
    Overpass, cached on disk (net.cache_path "vegetation"); None when Overpass does not answer."""
    from . import net
    q = (f'[out:json][timeout:30];(way["natural"~"^(wood|scrub|heath|tree_row)$"](around:{radius},{lat:.6f},{lon:.6f});'
         f'way["landuse"~"^(forest|orchard)$"](around:{radius},{lat:.6f},{lon:.6f});'
         f'node["natural"="tree"](around:{radius},{lat:.6f},{lon:.6f}););out tags geom;')
    cp = net.cache_path("vegetation", q)
    if cp.exists():
        doc = json.loads(cp.read_text(encoding="utf-8"))
    else:
        try:
            r = requests.post(OVERPASS, data={"data": q}, timeout=60)
            r.raise_for_status()
            doc = r.json()
        except (requests.RequestException, ValueError):
            return None
        cp.write_text(json.dumps(doc), encoding="utf-8")
    out = []
    for e in doc.get("elements", []):
        t = e.get("tags", {})
        kind = t.get("natural") or t.get("landuse")
        if e["type"] == "node":
            out.append((kind, Point(*to_metric(e["lon"], e["lat"])).buffer(TREE_CROWN_M)))
            continue
        g = e.get("geometry") or []
        pts = [to_metric(q_["lon"], q_["lat"]) for q_ in g]
        if kind == "tree_row" and len(pts) >= 2:
            out.append((kind, LineString(pts).buffer(TREE_CROWN_M)))
        elif len(pts) >= 4:
            poly = Polygon(pts).buffer(0)
            if not poly.is_empty:
                out.append((kind, poly))
    return out


def canopy_metres(eye, target, veg, ground_fn, step_m=CANOPY_STEP_M) -> dict | None:
    """{kind: metres}: how much of the sightline from eye (lat, lon, metres over its ground) to target (the same) runs
    below a mapped canopy (CANOPY_M over Re:Earth's ground), walked every step_m, the last CANOPY_NEAR_END_M left out.
    None when the ground is not known along it."""
    (la0, lo0, up0), (la1, lo1, up1) = eye, target
    d = haversine_m(la0, lo0, la1, lo1)
    if not veg or d <= CANOPY_NEAR_END_M + step_m:
        return {}
    n = int((d - CANOPY_NEAR_END_M) // step_m)
    fs = [k * step_m / d for k in range(n + 1)]
    pts = [(la0 + (la1 - la0) * f, lo0 + (lo1 - lo0) * f) for f in fs]
    g = ground_fn(pts + [(la1, lo1)])
    if any(v is None for v in g):
        return None
    z0, z1 = g[0] + up0, g[-1] + up1
    by = {}
    for f, (la, lo), gk in zip(fs, pts, g):
        pt = Point(*to_metric(lo, la))
        z = z0 + (z1 - z0) * f - gk  # the sightline's height over the ground here
        for kind, poly in veg:
            if z < CANOPY_M.get(kind, 5.0) and poly.contains(pt):
                by[kind] = round(by.get(kind, 0.0) + step_m, 1)
                break
    return by


def reearth_ground(points):
    """Re:Earth ellipsoid ground heights for (lat, lon) points (engine/terrain.py: cached, free)."""
    from . import terrain
    return [h["ellipsoid"] if h else None for h in terrain.heights(points)]


def own_building(target_xy, blds):
    """The building the place stands in: the one containing its point, else the nearest within OWN_NEAR_M (a
    mapped tower's node often sits just outside its own footprint: the Christea tower's, 4 m)."""
    tp = Point(target_xy)
    own = next((b for b in blds if b["poly"].contains(tp)), None)
    if own is None:
        near = [(b["poly"].distance(tp), i) for i, b in enumerate(blds)]
        d, i = min(near, default=(math.inf, -1))
        own = blds[i] if d <= OWN_NEAR_M else None
    return own


def line_of_sight(pano_xy, target_xy, blds):
    """(clear, blocking building ids, the target's own building or None)."""
    own = own_building(target_xy, blds)
    seg = LineString([pano_xy, target_xy])
    if own is not None:
        # Stop at the venue's wall: the view is of its facade.
        cut = seg.difference(own["poly"])
        if cut.is_empty:
            return True, [], own
        seg = cut if cut.geom_type == "LineString" else min(getattr(cut, "geoms", [seg]), key=lambda g: g.distance(Point(pano_xy)))
    blockers = [b["id"] for b in blds if b is not own and seg.length > 0 and seg.crosses(b["poly"])]
    return not blockers, blockers, own


def _indoor():
    if not INDOOR.exists():
        return {}
    return json.loads(INDOOR.read_text(encoding="utf-8")).get("stops", {})


def _pick(rows: list[dict]) -> tuple[dict, list[str]]:
    """Among rows, those within SLACK_M of the one nearest the place: the newest, then in the package, then nearest."""
    dmin = min(r["distM"] for r in rows)
    near = [r for r in rows if r["distM"] <= dmin + SLACK_M]
    best = max(near, key=lambda r: ((r["date"] or ""), r["inPackage"], -r["distM"]))
    return best, [f"newest of {len(near)} within {SLACK_M:.0f} m of the nearest" if len(near) > 1 else "nearest"]


def choose(package: dict, key: str | None, package_only: bool = False, layout: str | None = None,
           meta=None, ground_fn=None, buildings_fn=None, vegetation_fn=None) -> list[dict]:
    """Each stop's dwell pick (see the module's doc). layout: the package's ("drone-led" lets a panorama off the route
    serve; default the package's own, else "street"). meta, ground_fn, buildings_fn and vegetation_fn stand in for
    the metadata endpoint, Re:Earth and Overpass (tests)."""
    rail = package["rail"]
    layout = layout or package.get("layout") or "street"
    off_route = layout == "drone-led"
    ground_fn = ground_fn or reearth_ground
    buildings_fn = buildings_fn or buildings
    vegetation_fn = vegetation_fn or vegetation
    line, to_s = _rail_line(rail), rail_s(rail)
    S = rail["samples"]
    panos = package["panos"]
    indoor = _indoor()
    out = []
    for st in sorted(rail["stops"], key=lambda x: x["s"]):
        tx, ty = to_metric(st["lon"], st["lat"])
        k = min(range(len(S)), key=lambda j: abs(S[j]["s"] - st["s"]))

        def row(p, official, in_package):
            return {"panoId": p["id"], "lat": p["lat"], "lon": p["lon"], "s": p["s"], "date": p.get("capturedAt"),
                    "credit": p.get("credit"), "official": official, "inPackage": in_package}

        cands = {p["id"]: row(p, "Google" in (p.get("credit") or "Google"), True)
                 for p in panos if abs(p["s"] - st["s"]) <= WINDOW_M}
        if off_route or not cands:
            # The package's panos nearest the place (up to FAR_M): where coverage ends short of the stop, and in a
            # drone-led tour always (the walk does not stand in them).
            near = sorted((haversine_m(p["lat"], p["lon"], st["lat"], st["lon"]), p["id"]) for p in panos)
            keep = {i for d, i in near[:6] if d <= FAR_M}
            for p in panos:
                if p["id"] in keep and p["id"] not in cands:
                    cands[p["id"]] = row(p, "Google" in (p.get("credit") or "Google"), True)
        found = {}
        if not package_only:
            found = dict(nearby_official(key, S[k]["lat"], S[k]["lon"], near=WINDOW_M / 2, meta=meta)[0])
            for a in place_panos(key, st["lat"], st["lon"], meta=meta)[0].values():
                found.setdefault(a["panoId"], a)
        for a in found.values():
            pt = Point(*to_metric(a["lon"], a["lat"]))
            if a["panoId"] in cands or (not off_route and line.distance(pt) > NEAR_M):
                continue
            cands[a["panoId"]] = {"panoId": a["panoId"], "lat": a["lat"], "lon": a["lon"], "s": round(to_s(line.project(pt)), 1),
                                  "date": a["date"], "credit": a["copyright"], "official": a.get("official", True),
                                  "inPackage": False}
        reach = max([haversine_m(c["lat"], c["lon"], st["lat"], st["lon"]) for c in cands.values()] or [0.0])
        blds = buildings_fn(st["lat"], st["lon"], radius=int(min(max(200.0, reach + 30.0), 600.0)))
        own_place = own_building((tx, ty), blds) if blds is not None else None
        up = (own_place["heightM"] / 2) if own_place else TARGET_UP_M
        veg = vegetation_fn(st["lat"], st["lon"], radius=int(min(max(200.0, reach + 30.0), 600.0)))
        rows = []
        for c in cands.values():
            d = haversine_m(c["lat"], c["lon"], st["lat"], st["lon"])
            if not c["official"] and d > CONTRIB_NEAR_M:
                continue
            xy = to_metric(c["lon"], c["lat"])
            clear, blockers, own = line_of_sight(xy, (tx, ty), blds) if blds is not None else (None, [], None)
            ground, g0, g1 = terrain_clear((c["lat"], c["lon"], EYE_M), (st["lat"], st["lon"], up), ground_fn)
            if ground is False:
                clear = False
            canopy = canopy_metres((c["lat"], c["lon"], EYE_M), (st["lat"], st["lon"], up), veg, ground_fn) \
                if clear is not False and veg else ({} if veg is not None else None)
            under = round(sum((canopy or {}).values()), 1)
            if under > CANOPY_MAX_M:
                clear = False
            if ground is None:
                h = (own or {}).get("heightM", 0.0)
                pitch = math.degrees(math.atan2(max(0.0, h / 2 - EYE_M), max(d, 1.0))) if own else 0.0
            else:
                pitch = math.degrees(math.atan2((g1 + up) - (g0 + EYE_M), max(d, 1.0)))
            rows.append({**c, "distM": round(d, 1), "heading": round(bearing(c["lat"], c["lon"], st["lat"], st["lon"]), 1),
                         "pitch": round(max(-30.0, min(pitch, 30.0)), 1), "lineOfSight": clear, "blockedBy": blockers[:5],
                         "terrain": {True: "clear", False: "blocks", None: "unknown"}[ground],
                         "underCanopyM": under if canopy is not None else None, "canopy": canopy or {},
                         "target": (own or {}).get("name") or ("building" if own else "point")})
        # Contributor indoor photospheres play live only (docs/PLAN.md, Oct 21, 2026): never a dwell pano.
        curated = [c for c in indoor.get(st.get("id")) or [] if "Google" in (c.get("copyright") or "Google")]
        official = [r for r in rows if r["official"]]
        contrib = [r for r in rows if not r["official"] and r["lineOfSight"] is True]
        if curated:
            c = curated[0]
            pick = {"panoId": c["panoId"], "heading": c.get("heading", 0), "pitch": c.get("pitch", 0), "indoor": True,
                    "venue": c.get("venue"), "why": "curated indoor pano (engine/indoor_panos.json)"}
        elif not official and not contrib:
            pick = None
        else:
            seen = [r for r in official if r["lineOfSight"] is True]
            if seen:
                best, why = _pick(seen)
                why = ["clear line of sight"] + why
            elif contrib:
                best = min(contrib, key=lambda r: r["distM"])
                why = [f"no official panorama sees the place: a contributor photosphere that does, the nearest "
                       f"of {len(contrib)} within {CONTRIB_NEAR_M:.0f} m"]
            else:
                unk = [r for r in official if r["lineOfSight"] is None]
                best, why = _pick(unk or official)
                why = (["line of sight not checked (Overpass or Re:Earth unavailable)"] if unk
                       else ["no candidate has a clear line of sight"]) + why
            why.append("in the package" if best["inPackage"] else "needs a capture")
            pick = {k2: best[k2] for k2 in ("panoId", "s", "lat", "lon", "heading", "pitch", "distM", "date", "credit",
                                            "lineOfSight", "inPackage", "target")}
            if not best["official"]:
                # Its own north is not to be trusted: Map Tiles gave the Mourtzinos tower's heading 0, and its sun and
                # sea put north some 90-110 deg away (the tower at 358 deg in it, 59.5 by the positions, 2026-11-19).
                pick.update(contributor=True, author=author_of(best["credit"]), headingTrusted=False)
            pick["why"] = "; ".join(why)
        out.append({"stop": st.get("id"), "title": st.get("title"), "stopS": st["s"], "dwellPano": pick,
                    "candidates": sorted(rows, key=lambda r: r["distM"])})
    return out


def main(argv):
    name = argv[0]
    path = PACKAGES / name / "package.json"
    package = json.loads(path.read_text(encoding="utf-8"))
    res = choose(package, env("GOOGLE_MAPS_SERVER_API_KEY"))
    if "--write" in argv:
        by_id = {r["stop"]: r["dwellPano"] for r in res}
        for st in package["rail"]["stops"]:
            if by_id.get(st.get("id")):
                st["dwellPano"] = by_id[st["id"]]
        tmp = path.with_suffix(".part.json")
        tmp.write_text(json.dumps(package, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    print(json.dumps(res, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1:])
