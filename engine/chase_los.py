"""Line of sight for the chase camera: OSM building footprints with heights, from the local Overpass
clone, as prisms over Re:Earth terrain, and the test whether the camera sees the tourer.

    scene = Scene.for_rail(rail)            # buildings around the Rail (cached), Re:Earth ground
    scene.blocked(cam_xyz, tourer_xyz)      # the building ids the sightline passes through
    scene.inside(cam_xyz)                   # True when the camera would sit in (or within
                                            #   CAMERA_CLEARANCE_M of) a building

Coordinates are local metres (east, north) about the Rail's first sample, and heights are WGS84
ellipsoid metres (Re:Earth's, which the flight sim's ground follows; the Rail's SRTM groundM is a
surface model, 8-28 m high over Baltimore's streets).

Heights: OSM height (m, or ft), else building:levels x LEVEL_M (+ roof:height), else
DEFAULT_HEIGHT_M; min_height / building:min_level lift a part off the ground (skywalks, overhangs).
Building parts (building:part) are prisms too, so towers mapped as parts keep their heights. Where
OSM has neither, an Overture footprint's height fills in (tools/overture_buildings.mjs reads godseye's
local Overture buckets). Trees are not modelled: canopy cannot be tested this way.
"""
from __future__ import annotations

import json
import math
import os
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from shapely import STRtree
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import polygonize, unary_union

OVERPASS_URL = os.environ.get("OVERPASS_URL", "http://127.0.0.1:12345/api/interpreter")
R = 6371008.8
LEVEL_M = 3.2
DEFAULT_HEIGHT_M = 10.0
PAD_M = 450.0              # buildings this far around the Rail (the camera trails up to ~260 m)
CAMERA_CLEARANCE_M = 8.0   # the camera keeps this far off any wall or roof (the sim clips nearer)
TOURER_EYE_M = 1.0         # the sightline's end: a metre over the tourer's ground


def parse_height(v) -> float | None:
    """'12', '12 m', '12.5m', '40 ft', "40'" -> metres; None if unreadable."""
    if v is None:
        return None
    s = str(v).strip().lower().replace(",", ".")
    m = re.match(r"^([0-9]*\.?[0-9]+)\s*(m|metres|meters|ft|feet|')?$", s)
    if not m:
        return None
    x = float(m.group(1))
    return x * 0.3048 if m.group(2) in ("ft", "feet", "'") else x


def building_height(tags: dict) -> tuple[float, float, str]:
    """(base above ground, top above ground, source) for an OSM building or building part."""
    lv = parse_height(tags.get("building:levels"))
    h = parse_height(tags.get("height"))
    src = "height"
    if h is None and lv is not None:
        h = lv * LEVEL_M + (parse_height(tags.get("roof:height")) or 0.0)
        src = "levels"
    if h is None:
        h, src = DEFAULT_HEIGHT_M, "default"
    base = parse_height(tags.get("min_height"))
    if base is None:
        ml = parse_height(tags.get("building:min_level"))
        base = ml * LEVEL_M if ml is not None else 0.0
    return min(base, h), h, src


class Frame:
    """Local east/north metres about (lat0, lon0)."""

    def __init__(self, lat0: float, lon0: float):
        self.lat0, self.lon0 = lat0, lon0
        self.k = math.cos(math.radians(lat0))

    def xy(self, lat, lon):
        return (math.radians(lon - self.lon0) * R * self.k, math.radians(lat - self.lat0) * R)

    def latlon(self, x, y):
        return (self.lat0 + math.degrees(y / R), self.lon0 + math.degrees(x / (R * self.k)))


CHUNK_M = 400.0            # the building query goes along the Rail in corridor chunks this long...
SPARSE_ELEMENTS = 200      # ...and, while a query finds fewer elements than this (country: each query costs about
MAX_MERGE = 8              # 2.4 s whatever its size), the next takes twice as many chunks, up to MAX_MERGE (3.2 km)
TERRAIN_STEP_M = 20.0      # Scene.for_rail: Re:Earth heights this far apart along the Rail, linear between
QUERY_TIMEOUT_S = 25       # each chunk's Overpass [timeout] (the shared PC: no long, large queries)
QUERY_MAXSIZE = 256 << 20  # and its [maxsize], bytes


def _bbox(lat: list[float], lon: list[float], pad_m: float) -> tuple[float, float, float, float]:
    dlat = math.degrees(pad_m / R)
    dlon = math.degrees(pad_m / (R * math.cos(math.radians(sum(lat) / len(lat)))))
    return (min(lat) - dlat, min(lon) - dlon, max(lat) + dlat, max(lon) + dlon)


def corridor_chunks(lat: list[float], lon: list[float], chunk_m: float = CHUNK_M) -> list[tuple[int, int]]:
    """Index ranges [i0, i1] of consecutive samples, each about chunk_m of route (sharing their end sample)."""
    out, i0, acc = [], 0, 0.0
    for i in range(1, len(lat)):
        k = math.cos(math.radians(lat[i]))
        acc += math.hypot(math.radians(lat[i] - lat[i - 1]) * R, math.radians(lon[i] - lon[i - 1]) * R * k)
        if acc >= chunk_m:
            out.append((i0, i))
            i0, acc = i, 0.0
    if i0 < len(lat) - 1 or not out:
        out.append((i0, len(lat) - 1))
    return out


def _query(bbox: tuple[float, float, float, float]) -> list[dict]:
    b = ",".join(f"{x:.7f}" for x in bbox)
    q = (f'[out:json][timeout:{QUERY_TIMEOUT_S}][maxsize:{QUERY_MAXSIZE}];(way["building"]({b});relation["building"]({b});'
         f'way["building:part"]({b});relation["building:part"]({b}););out geom;')
    req = urllib.request.Request(OVERPASS_URL, data=urllib.parse.urlencode({"data": q}).encode(),
                                 headers={"User-Agent": "journey-engine/chase-los"})
    with urllib.request.urlopen(req, timeout=QUERY_TIMEOUT_S + 15) as r:
        doc = json.loads(r.read().decode("utf-8"))
    if "remark" in doc and "error" in doc["remark"].lower():
        raise RuntimeError(f"Overpass: {doc['remark'][:200]}")
    return doc["elements"]


def rail_ground(S: list[dict], heights_fn, step_m: float = TERRAIN_STEP_M) -> tuple[list[float], list[float]]:
    """(ellipsoid, MSL) ground at each Rail sample: Re:Earth heights every step_m of s (and the last sample), linear
    between; a point Re:Earth does not answer falls back to the Rail's own ground there. A tenth of the requests of
    asking at every 5 m sample (the service is paced at 0.5 s a request: 4.5 s a km before, 2026-11-18)."""
    s = np.array([float(p["s"]) for p in S])
    picks, nxt = [], -1e18
    for i, x in enumerate(s):
        if x >= nxt - 1e-9:
            picks.append(i)
            nxt = x + step_m
    if picks[-1] != len(S) - 1:
        picks.append(len(S) - 1)
    hs = heights_fn([(S[i]["lat"], S[i]["lon"]) for i in picks])
    e = [h["ellipsoid"] if h else S[i].get("groundEllM", 0.0) for h, i in zip(hs, picks)]
    m = [h["elevation"] if h else S[i].get("groundM", 0.0) for h, i in zip(hs, picks)]
    xs = s[picks]
    return np.interp(s, xs, e).tolist(), np.interp(s, xs, m).tolist()


def fetch_osm_buildings(rail: dict, cache: Path, pad_m: float = PAD_M, refresh: bool = False) -> dict:
    """Buildings and building parts around the Rail from the local Overpass, cached at `cache`.

    The corridor is queried in chunks of about CHUNK_M of route (each padded by pad_m), one query at a
    time with a QUERY_TIMEOUT_S timeout and a QUERY_MAXSIZE cap; a chunk that fails is split in two
    (down to about 50 m of route). One large bbox query once pushed the shared PC's Docker VM to 8 GB.
    Where the country is empty (a query under SPARSE_ELEMENTS) the next query takes twice the chunks, up to
    MAX_MERGE (3.2 km), and drops back to one as soon as a query finds more: the Peloponnese ride took a query
    every 400 m, 2.4 s each, 6 s a km (2026-11-18).
    """
    if cache.exists() and not refresh:
        return load_buildings(cache)
    from . import memguard
    lat = [p["lat"] for p in rail["samples"]]
    lon = [p["lon"] for p in rail["samples"]]
    seen: dict[str, dict] = {}  # compact records only: a chunk's raw elements are dropped as soon as it is read

    def fetch(i0: int, i1: int, depth: int = 0) -> None:
        try:
            els = _query(_bbox(lat[i0:i1 + 1], lon[i0:i1 + 1], pad_m))
        except Exception:
            if depth >= 3 or i1 - i0 < 2:
                raise
            mid = (i0 + i1) // 2
            fetch(i0, mid, depth + 1)
            fetch(mid, i1, depth + 1)
            return
        for e in els:
            key = f"{e['type'][0]}{e['id']}"
            if key not in seen:
                b = _compact(key, e)
                if b is not None:
                    seen[key] = b
        del els

    chunks = corridor_chunks(lat, lon)
    j, k = 0, 1
    while j < len(chunks):
        memguard.check(f"OSM buildings, chunk {j + 1} of {len(chunks)} ({len(seen)} so far)")
        n0 = len(seen)
        i0, i1 = chunks[j][0], chunks[min(len(chunks), j + k) - 1][1]
        fetch(i0, i1)
        j += k
        k = min(MAX_MERGE, k * 2) if len(seen) - n0 < SPARSE_ELEMENTS else 1
    bbox = ",".join(str(x) for x in _bbox(lat, lon, pad_m))  # the whole corridor's
    doc = {"source": "OpenStreetMap via local Overpass (ODbL)", "bbox": bbox,
           "query": f"buildings and building:part, {len(chunks)} corridor chunks of ~{CHUNK_M:.0f} m padded {pad_m:.0f} m, "
                    f"[timeout:{QUERY_TIMEOUT_S}][maxsize:{QUERY_MAXSIZE}]", "buildings": list(seen.values())}
    write_buildings(cache, doc)
    return doc


def _compact(key: str, e: dict) -> dict | None:
    """An Overpass element (out geom) as a buildings-file record: its kept tags and rings, coordinates to 7 places."""
    tags = e.get("tags", {})
    if e["type"] == "way" and e.get("geometry"):
        rings = {"outer": [[[round(g["lat"], 7), round(g["lon"], 7)] for g in e["geometry"]]], "inner": []}
    elif e["type"] == "relation":
        rings = {"outer": [], "inner": []}
        for m in e.get("members", []):
            if m.get("type") == "way" and m.get("geometry"):
                rings["inner" if m.get("role") == "inner" else "outer"].append(
                    [[round(g["lat"], 7), round(g["lon"], 7)] for g in m["geometry"]])
        if not rings["outer"]:
            return None
    else:
        return None
    return {"id": key, "tags": {k: v for k, v in tags.items() if k.startswith(
        ("building", "height", "min_height", "roof:height", "name"))}, **rings}


def write_buildings(path: Path, doc: dict, buildings=None) -> int:
    """A buildings file: the header's fields, then "buildings" one record a line (valid JSON, and load_buildings reads
    it a line at a time). buildings: an iterable of records (default doc["buildings"]); written atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    n = 0
    with tmp.open("w", encoding="utf-8") as f:
        head = {k: v for k, v in doc.items() if k != "buildings"}
        f.write(json.dumps(head)[:-1] + (', ' if head else '') + '"buildings": [\n')
        for b in (doc.get("buildings", []) if buildings is None else buildings):
            f.write((",\n" if n else "") + json.dumps(b, separators=(",", ":")))
            n += 1
        f.write("\n]}\n")
    tmp.replace(path)
    return n


def iter_buildings(path: Path):
    """(header, records): a buildings file's records one at a time when it is written a line each (write_buildings),
    else (an older file on one line) all of it parsed at once."""
    with path.open(encoding="utf-8") as f:
        first = f.readline()
        if not first.rstrip().endswith('"buildings": ['):
            doc = json.loads(first + f.read())
            return {k: v for k, v in doc.items() if k != "buildings"}, iter(doc.get("buildings", []))
    head = json.loads(first.rstrip()[: -len('"buildings": [')].rstrip().rstrip(",") + "}")

    def gen():
        with path.open(encoding="utf-8") as g:
            g.readline()
            for line in g:
                line = line.strip().rstrip(",")
                if line.startswith("{"):
                    yield json.loads(line)
    return head, gen()


def load_buildings(path: Path) -> dict:
    head, recs = iter_buildings(path)
    return {**head, "buildings": list(recs)}


# --- Overture, along the corridor only ------------------------------------------------------------------------------
TILE_ZOOM, WORLD_BITS = 14, 28  # godseye's Overture blocks (server/providers/overture/buildingsFile.js)
MAX_LAT = 85.05112877980659


def overture_tile(lat: float, lon: float) -> tuple[int, int]:
    """The z14 block (tx, ty) holding a point, as buildingsFile.js numbers it (web mercator)."""
    units = 2 ** WORLD_BITS
    ux = min(units - 1, max(0, math.floor((lon + 180.0) / 360.0 * units)))
    phi = math.radians(max(-MAX_LAT, min(MAX_LAT, lat)))
    uy = min(units - 1, max(0, math.floor((0.5 - math.log(math.tan(math.pi / 4 + phi / 2)) / (2 * math.pi)) * units)))
    sh = WORLD_BITS - TILE_ZOOM
    return ux >> sh, uy >> sh


def overture_tiles(lat: list[float], lon: list[float], pad_m: float = PAD_M) -> list[list[int]]:
    """The z14 blocks a route's corridor (pad_m round it) touches: each corridor chunk's padded box's blocks."""
    tiles = set()
    for i0, i1 in corridor_chunks(lat, lon, CHUNK_M):
        s0, w0, n0, e0 = _bbox(lat[i0:i1 + 1], lon[i0:i1 + 1], pad_m)
        x0, y1 = overture_tile(s0, w0)
        x1, y0 = overture_tile(n0, e0)
        tiles.update((x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1))
    return [list(t) for t in sorted(tiles)]


def fetch_overture_corridor(rail: dict, dst: Path, pad_m: float = PAD_M, log=print, timeout_s: float = 900.0) -> dict | None:
    """buildings-overture.json for a Rail: tools/overture_buildings.mjs over the blocks its corridor touches, streamed
    (NDJSON), and only the footprints with a vertex within pad_m of the route kept, written a line each. Memory stays
    small whatever the route's length or density (a 56 km LA route's box held 292k footprints, 2026-11-23). None when the
    tool cannot run (no Overture: OSM heights alone)."""
    import subprocess
    import tempfile
    from shapely import prepared
    from . import memguard
    S = rail["samples"]
    lat = [p["lat"] for p in S]
    lon = [p["lon"] for p in S]
    frame = Frame(lat[0], lon[0])
    corridor = prepared.prep(LineString([frame.xy(a, o) for a, o in zip(lat, lon)]).buffer(pad_m))
    tool = Path(__file__).resolve().parents[1] / "tools" / "overture_buildings.mjs"
    with tempfile.TemporaryDirectory() as td:
        tf, nd = Path(td) / "tiles.json", Path(td) / "buildings.ndjson"
        tiles = overture_tiles(lat, lon, pad_m)
        tf.write_text(json.dumps(tiles), encoding="utf-8")
        try:
            r = subprocess.run(["node", str(tool), "--tiles", str(tf), "--ndjson", str(nd)], capture_output=True, text=True,
                               timeout=timeout_s)
        except (OSError, subprocess.TimeoutExpired) as e:
            log(f"[overture] not read ({e}); OSM heights only")
            return None
        if r.returncode != 0 or not nd.exists():
            log(f"[overture] not read ({r.stderr.strip()[:200]}); OSM heights only")
            return None
        info = json.loads(r.stdout.strip().splitlines()[-1])
        kept = [0, 0]

        def within():
            with nd.open(encoding="utf-8") as f:
                for line in f:
                    kept[1] += 1
                    if kept[1] % 20000 == 0:
                        memguard.check(f"Overture footprints, {kept[1]} read")
                    b = json.loads(line)
                    ring = b["outer"][0] if b.get("outer") else []
                    if any(corridor.contains(Point(frame.xy(a, o))) for a, o in ring[:: max(1, len(ring) // 4)]):
                        kept[0] += 1
                        yield b
        doc = {"source": info.get("source") or f"Overture Maps buildings {info.get('release')}",
               "bbox": ",".join(str(x) for x in _bbox(lat, lon, pad_m)), "corridorM": pad_m,
               "query": f"{len(tiles)} z14 blocks along the corridor, footprints within {pad_m:.0f} m kept"}
        write_buildings(dst, doc, within())
    log(f"[overture] {kept[0]} of {kept[1]} footprints in {len(tiles)} blocks lie within {pad_m:.0f} m of the route")
    return {"buildings": kept[0], "read": kept[1], "tiles": len(tiles)}


def _polygon(frame: Frame, b: dict):
    outers = [LineString([frame.xy(a, o) for a, o in ring]) for ring in b["outer"] if len(ring) >= 2]
    inners = [LineString([frame.xy(a, o) for a, o in ring]) for ring in b["inner"] if len(ring) >= 2]
    if len(b["outer"]) == 1 and len(b["outer"][0]) >= 4 and not inners:
        p = Polygon(outers[0].coords)
    else:
        p = unary_union(list(polygonize(unary_union(outers))))
        if inners:
            p = p.difference(unary_union(list(polygonize(unary_union(inners)))))
    if not p.is_valid:
        p = p.buffer(0)
    return p if (not p.is_empty and p.area > 1.0) else None


@dataclass
class Prism:
    id: str
    poly: object
    base: float   # ellipsoid m
    top: float    # ellipsoid m
    src: str
    area: float = 0.0


@dataclass
class Scene:
    frame: Frame
    prisms: list
    rail_s: np.ndarray
    rail_xy: np.ndarray
    ground: np.ndarray        # ellipsoid m at each rail sample (Re:Earth)
    ground_msl: np.ndarray    # the same above the geoid (what the sim's altitudes are)
    source: str = ""
    coverage: dict = field(default_factory=dict)

    def __post_init__(self):
        self.tree = STRtree([p.poly for p in self.prisms])
        self.cam_tree = STRtree([p.poly.buffer(CAMERA_CLEARANCE_M) for p in self.prisms])

    # --- construction --------------------------------------------------------------------------
    @classmethod
    def build(cls, rail: dict, buildings: dict, ground_ell: list[float], ground_msl: list[float],
              heights: dict | None = None, corridor_m: float = 60.0):
        """Prisms from `buildings` (OSM). `heights` (Overture, the same format) fills in: an OSM
        building with no height or levels takes the height of an Overture footprint covering more than
        half of it, and an Overture footprint with a height that no OSM building overlaps (by a fifth)
        is added."""
        S = rail["samples"]
        frame = Frame(S[0]["lat"], S[0]["lon"])
        rail_xy = np.array([frame.xy(p["lat"], p["lon"]) for p in S])
        rail_s = np.array([p["s"] for p in S])
        g = np.array(ground_ell, float)

        from scipy.spatial import cKDTree

        from . import memguard
        near_sample = cKDTree(rail_xy)

        def ground_under(poly):  # the nearest Rail sample's ground (a KD-tree: an argmin over every sample was slow)
            c = poly.representative_point()
            return g[int(near_sample.query((c.x, c.y))[1])]

        prisms = []
        for n, b in enumerate(buildings["buildings"]):
            if n % 5000 == 0:
                memguard.check(f"building prisms, {n} made")
            poly = _polygon(frame, b)
            if poly is None:
                continue
            base, top, src = building_height(b["tags"])
            g0 = ground_under(poly)
            prisms.append(Prism(b["id"], poly, g0 + base, g0 + top, src, poly.area))
        source = buildings.get("source", "")
        if heights:
            extra = []
            for n, b in enumerate(heights["buildings"]):
                if n % 5000 == 0:
                    memguard.check(f"Overture heights, {n} read")
                h = parse_height(b["tags"].get("height"))
                if not h:
                    continue
                poly = _polygon(frame, b)
                if poly is not None:
                    extra.append((poly, h, b["id"]))
            etree = STRtree([e[0] for e in extra])
            ptree = STRtree([p.poly for p in prisms])
            filled = added = 0
            for p in prisms:
                if p.src != "default":
                    continue
                for j in etree.query(p.poly, predicate="intersects"):
                    poly, h, _ = extra[int(j)]
                    if poly.intersection(p.poly).area > 0.5 * p.area:
                        g0 = p.base
                        p.top, p.src = g0 + h, "overture"
                        filled += 1
                        break
            for poly, h, bid in extra:
                if not any(prisms[int(j)].poly.intersection(poly).area > 0.2 * poly.area
                           for j in ptree.query(poly, predicate="intersects")):
                    g0 = ground_under(poly)
                    prisms.append(Prism(bid, poly, g0, g0 + h, "overture", poly.area))
                    added += 1
            source += f"; heights filled from {heights.get('source', 'Overture')} ({filled} filled, {added} added)"
        sc = cls(frame, prisms, rail_s, rail_xy, g, np.array(ground_msl, float), source)
        sc.coverage = sc._coverage(corridor_m)
        return sc

    @classmethod
    def for_rail(cls, rail: dict, cache: Path, overture: Path | None = None, refresh: bool = False):
        """OSM buildings around the Rail (cached at `cache`), heights filled from an Overture export
        (tools/overture_buildings.mjs over the same box) when `overture` exists, on Re:Earth ground."""
        from . import terrain
        S = rail["samples"]
        ell, msl = rail_ground(S, terrain.heights)
        osm = fetch_osm_buildings(rail, cache, refresh=refresh)
        ov = None
        if overture and overture.exists():  # a line at a time (write_buildings): never the whole file in memory
            head, recs = iter_buildings(overture)
            ov = {**head, "buildings": recs}
        return cls.build(rail, osm, ell, msl, heights=ov)

    def _coverage(self, corridor_m: float) -> dict:
        route = LineString(self.rail_xy).buffer(corridor_m)
        near = [p for p in self.prisms if p.poly.intersects(route)]
        tot = sum(p.area for p in near) or 1.0
        by = {k: [p for p in near if p.src == k] for k in ("height", "levels", "overture", "default")}
        return {"withinM": corridor_m, "buildings": len(near), "all": len(self.prisms),
                **{f"{k}N": len(v) for k, v in by.items()},
                **{f"{k}AreaPct": round(100 * sum(p.area for p in v) / tot, 1) for k, v in by.items()}}

    # --- queries -----------------------------------------------------------------------------------
    def at(self, s: float) -> tuple[float, float, float, float]:
        """(x, y, ground ellipsoid, ground MSL) on the Rail at s."""
        x = float(np.interp(s, self.rail_s, self.rail_xy[:, 0]))
        y = float(np.interp(s, self.rail_s, self.rail_xy[:, 1]))
        return x, y, float(np.interp(s, self.rail_s, self.ground)), float(np.interp(s, self.rail_s, self.ground_msl))

    def blocked(self, cam, tgt, exclude=None) -> list[str]:
        """Ids of the prisms the segment cam -> tgt (x, y, z) passes through. Prisms whose footprint
        holds the tourer's own point are skipped (the route under an arcade, or a footprint drawn over
        the sidewalk)."""
        seg = LineString([cam[:2], tgt[:2]])
        L = seg.length
        if L < 1e-6:
            return []
        hits = []
        tp = Point(tgt[:2])
        for j in self.tree.query(seg, predicate="intersects"):
            p = self.prisms[int(j)]
            if exclude and p.id in exclude:
                continue
            if p.poly.contains(tp):
                continue
            inter = p.poly.intersection(seg)
            for piece in getattr(inter, "geoms", [inter]):
                if piece.is_empty or piece.geom_type not in ("LineString", "LinearRing", "Point"):
                    continue
                ts = [seg.project(Point(c)) / L for c in piece.coords]
                z = [cam[2] + (tgt[2] - cam[2]) * t for t in ts]
                if min(z) < p.top and max(z) > p.base:
                    hits.append(p.id)
                    break
        return hits

    def first_hit(self, tgt, bearing_deg: float, pitch_deg: float, rmax: float) -> float:
        """Along the sightline from the tourer point `tgt` back towards a camera at compass bearing
        `bearing_deg` (from the tourer), rising at -pitch_deg: the horizontal distance at which it first
        enters a building (inf if none within rmax). A camera nearer than this sees the tourer, one
        beyond it does not: at a given pitch the line is the same whatever the camera's height, so
        height never clears a blocked sightline."""
        b = math.radians(bearing_deg)
        far = (tgt[0] + rmax * math.sin(b), tgt[1] + rmax * math.cos(b))
        seg = LineString([tgt[:2], far])
        k = math.tan(math.radians(-pitch_deg))
        tp = Point(tgt[:2])
        best = math.inf
        for j in self.tree.query(seg, predicate="intersects"):
            p = self.prisms[int(j)]
            if p.poly.contains(tp):
                continue
            inter = p.poly.intersection(seg)
            for piece in getattr(inter, "geoms", [inter]):
                if piece.is_empty or piece.geom_type not in ("LineString", "LinearRing", "Point"):
                    continue
                rs = [seg.project(Point(c)) for c in piece.coords]
                ra, rb = min(rs), max(rs)
                lo = max(ra, (p.base - tgt[2]) / k)
                hi = min(rb, (p.top - tgt[2]) / k)
                if lo <= hi:
                    best = min(best, lo)
        return best

    def inside_many(self, cams: np.ndarray, margin: float = 0.0) -> np.ndarray:
        """inside() for an (n, 3) array of camera points, with `margin` m more clearance."""
        from shapely import points as _points
        out = np.zeros(len(cams), bool)
        if not len(cams):
            return out
        pts = _points(cams[:, :2])
        if margin > 0:
            qi, ti = self.cam_tree.query(pts, predicate="dwithin", distance=margin)
        else:
            qi, ti = self.cam_tree.query(pts, predicate="intersects")
        base = np.array([p.base for p in self.prisms])
        top = np.array([p.top for p in self.prisms])
        z = cams[qi, 2]
        c = CAMERA_CLEARANCE_M + margin
        hit = (z > base[ti] - c) & (z < top[ti] + c)
        out[qi[hit]] = True
        return out

    def inside(self, cam) -> bool:
        """The camera within CAMERA_CLEARANCE_M of a building (beside it below its roof, or over it
        closer than the clearance)."""
        pt = Point(cam[:2])
        for j in self.cam_tree.query(pt, predicate="intersects"):
            p = self.prisms[int(j)]
            if p.base - CAMERA_CLEARANCE_M < cam[2] < p.top + CAMERA_CLEARANCE_M:
                return True
        return False
