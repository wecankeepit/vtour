"""Area-first stop candidates, a seeding dry run (the owner, 2026-11-24, via the manager; nothing in tourd, the wizard
or a live tour uses this yet).

Today a tour picks its route from A to B first and looks for stops near that path. Here the stops come first: every
candidate in an area that holds whatever a detour budget can reach, scored for the person's prompt, so a route
chooser (worker2) can then pick a path through the most interesting of them, each stop bringing the viewer closer
to B.

1. The area (search_area): an ellipse with A and B as foci. A place P is reachable inside the budget when the
   road trip A -> P -> B takes at most BUDGET (1.4) times the direct trip. With detour roads ROAD_FACTOR (1.2)
   times longer than the straight line and driven at the direct trip's average speed, that is
   |AP| + |PB| <= 1.4 x direct road distance / 1.2: the ellipse's major axis. Its half-width is at least
   MIN_HALF_WIDTH_M (ride 2 km, walk 300 m), for a short or nearly straight trip.
2. The candidates come from the whole area, not a corridor: Wikidata (one boxed query per tile gives the
   coordinates, the sitelink count, the Atlas Obscura place ID P7772, heritage designation P1435, instance-of and
   the English article's title), the English Wikipedia's opening paragraph where there is an article (the region's
   own Wikipedia where English has none), and OSM from the local Overpass (tourism, historic and the visitor
   amenities, as tourstops). Items with no article in any language, no Atlas Obscura ID and no heritage
   designation are left out: they have only a label to read. That is the one cut, and it is not notability: a
   place with one article in one language stays. No Overture source is at hand locally.
3. The plan (default_plan, plan_from_prompt, parse_plan): what the prompt asks for as weights. With no prompt, the
   default: notable and varied. With one, ONE small grader-model call reads it into fame (for / against /
   neutral), kinds of place to favour and avoid, the extra signals to use (atlasObscura, heritage) and a
   description for MiniLM to score against.
4. Free scoring of every candidate (score_all): MiniLM relevance to the plan's description, notability from the
   sitelink count weighted by the plan (never a cut), the plan's signals, the favoured kinds; one score in [0, 1]
   with its parts. The free order (freeRank) lets the same kind repeat less when the plan asks for variety.
5. The letter grader (graderank, the stop ranker's caps: $0.25 a request, $1 a day, the plan call inside) on the
   free top GRADE_TOP; the free ranking stays beside the graded one in the file.
"""
from __future__ import annotations

import json
import math
import os
import re
import time
from pathlib import Path

import requests

from . import net
from . import tourstops as TS

net.SHARED_KINDS.update({"seed-overpass", "seed-plans", "seed-fields"})   # the area's Overpass tiles and the prompts' plans: one cache for the worktrees and the runner

BUDGET = 1.4                 # the detour budget: the slider's "most interesting" end, 1.4x the direct trip's time
ROAD_FACTOR = 1.2            # a detour's road length over its straight line (LA's direct route measured 1.15,
                             # Kardamyli's 1.33; 1.2 is a usual road-network figure)
MIN_HALF_WIDTH_M = {"ride": 2000.0, "walk": 300.0}
OUTLINE_POINTS = 72
EARTH_R = 6371008.8
SPARQL = "https://query.wikidata.org/sparql"
WD_TILE_DEG = 0.1            # a Wikidata box query's tile; a tile that times out is split in four, twice at most
OSM_TILE_M = 8000.0          # a local Overpass read's tile: short reads (the Docker VM's cache)
OSM_MIN_FREE_GB = 1.5        # free RAM before each Overpass read; under it the read waits
OSM_CACHE_DAYS = 30
NOTABLE_SITELINKS = 64       # sitelinks at which notability is 1 (log scale: 1 link 0.17, 8 links 0.53)
GRADE_TOP = 80              # two binders, as the live ranker's round 1 (the manager, 2026-11-25)
TEXT_WEIGHT = 0.1           # the text part: a place with a paragraph to read ahead of a bare name and tag of
                            # equal relevance (a weight, never a cut)
FAME = ("for", "against", "neutral")
SIGNALS = ("atlasObscura", "heritage", "oneOfAKind")
# What the data we hold can answer, for the plan's criteria (judgedBy): anything else asked for is judged by
# nothing (null), and the plan says so.
DATA_FIELDS = ("Wikipedia text", "Wikidata sitelink count", "Atlas Obscura flag", "heritage listing",
               "OSM kind of place", "OSM cuisine tag", "OSM brand tag", "name repeated elsewhere in the area",
               "OSM start_date tag", "OSM opening_hours tag", "OSM description tag", "OSM website tag")
# OSM keys a plan may ask the gathering to follow (kindsNeeded); values are plain tag values.
OSM_KEYS = ("amenity", "shop", "tourism", "historic", "leisure", "craft", "man_made", "natural", "building")
MAX_STOPS = 12
VARIETY_STEP = 0.04          # freeRank: each earlier place of the same kind lowers a place's ranking score by this
VARIETY_MAX = 0.16
AVOID_FACTOR = 0.3


def log(m: str) -> None:
    print(f"[seedarea] {m}", flush=True)


# --- 1. the area ---------------------------------------------------------------------------------------------

def _proj(lat0: float, lon0: float):
    """Local equirectangular metres about (lat0, lon0) and back: plenty for areas tens of km across."""
    kx = math.radians(1) * EARTH_R * math.cos(math.radians(lat0))
    ky = math.radians(1) * EARTH_R

    def fwd(lat, lon):
        return (lon - lon0) * kx, (lat - lat0) * ky

    def back(x, y):
        return lat0 + y / ky, lon0 + x / kx
    return fwd, back


class Ellipse:
    """Foci A and B (lat, lon), semi-major a and semi-minor b in metres."""

    def __init__(self, a_pt: tuple[float, float], b_pt: tuple[float, float], a: float, b: float):
        self.A, self.B, self.a, self.b = a_pt, b_pt, a, b
        self.lat0, self.lon0 = (a_pt[0] + b_pt[0]) / 2, (a_pt[1] + b_pt[1]) / 2
        self.fwd, self.back = _proj(self.lat0, self.lon0)
        ax, ay = self.fwd(*a_pt)
        bx, by = self.fwd(*b_pt)
        self.ang = math.atan2(by - ay, bx - ax)

    def _local(self, lat: float, lon: float) -> tuple[float, float]:
        x, y = self.fwd(lat, lon)
        c, s = math.cos(-self.ang), math.sin(-self.ang)
        return x * c - y * s, x * s + y * c

    def contains(self, lat: float, lon: float) -> bool:
        u, v = self._local(lat, lon)
        return (u / self.a) ** 2 + (v / self.b) ** 2 <= 1.0

    def detour_m(self, lat: float, lon: float) -> float:
        """Half the straight-line detour of A -> P -> B over A -> B: how far off the direct line, roughly."""
        return max(0.0, (haversine(self.A, (lat, lon)) + haversine((lat, lon), self.B) - haversine(self.A, self.B)) / 2)

    def outline(self, n: int = OUTLINE_POINTS) -> list[list[float]]:
        """[[lon, lat], ...], closed."""
        c, s = math.cos(self.ang), math.sin(self.ang)
        out = []
        for i in range(n + 1):
            t = 2 * math.pi * i / n
            u, v = self.a * math.cos(t), self.b * math.sin(t)
            lat, lon = self.back(u * c - v * s, u * s + v * c)
            out.append([round(lon, 6), round(lat, 6)])
        return out

    def bbox(self) -> tuple[float, float, float, float]:
        """(south, west, north, east)."""
        pts = self.outline(180)
        return (min(p[1] for p in pts), min(p[0] for p in pts), max(p[1] for p in pts), max(p[0] for p in pts))

    def touches(self, s: float, w: float, n: float, e: float) -> bool:
        """Whether the box meets the ellipse (a corner, the centre or an outline point inside the other)."""
        pts = [(s, w), (s, e), (n, w), (n, e), ((s + n) / 2, (w + e) / 2)]
        if any(self.contains(*p) for p in pts):
            return True
        return any(s <= lat <= n and w <= lon <= e for lon, lat in self.outline(90))


def haversine(p: tuple[float, float], q: tuple[float, float]) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (p[0], p[1], q[0], q[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * EARTH_R * math.asin(math.sqrt(min(1.0, h)))


def search_area(frm: tuple[float, float], to: tuple[float, float], direct_road_m: float, mode: str = "ride",
                budget: float = BUDGET, road_factor: float = ROAD_FACTOR) -> tuple[Ellipse, dict]:
    """The ellipse and its description for the file: {factor, budget, roadFactor, directRoadM, straightM, majorM,
    halfWidthM, minHalfWidthM, outline}."""
    d = haversine(frm, to)
    c = d / 2
    a = max(budget * direct_road_m / road_factor / 2, c)
    min_b = MIN_HALF_WIDTH_M.get(mode, MIN_HALF_WIDTH_M["ride"])
    b = math.sqrt(max(0.0, a * a - c * c))
    if b < min_b:
        b = min_b
        a = math.sqrt(b * b + c * c)
    e = Ellipse(frm, to, a, b)
    return e, {"factor": budget, "roadFactor": road_factor, "directRoadM": round(direct_road_m),
               "straightM": round(d), "majorM": round(2 * a), "halfWidthM": round(b), "minHalfWidthM": min_b,
               "rule": f"|AP| + |PB| <= {budget} x the direct road distance / {road_factor}, half-width at least "
                       f"{min_b:.0f} m", "outline": e.outline()}


def tiles(e: Ellipse, deg: float = WD_TILE_DEG) -> list[tuple[float, float, float, float]]:
    s, w, n, ea = e.bbox()
    out = []
    la = math.floor(s / deg) * deg
    while la < n:
        lo = math.floor(w / deg) * deg
        while lo < ea:
            t = (round(la, 6), round(lo, 6), round(la + deg, 6), round(lo + deg, 6))
            if e.touches(*t):
                out.append(t)
            lo += deg
        la += deg
    return out


# --- 2. candidates -------------------------------------------------------------------------------------------

def wd_query(s: float, w: float, n: float, e: float, local: str | None = None) -> str:
    loc = ""
    if local:
        loc = (f"OPTIONAL {{ ?la schema:about ?item ; schema:isPartOf <https://{local}.wikipedia.org/> ; "
               f"schema:name ?lw_ }} OPTIONAL {{ ?item rdfs:label ?ll_ FILTER(LANG(?ll_) = \"{local}\") }} ")
    return ("SELECT ?item (SAMPLE(?lat_) AS ?lat) (SAMPLE(?lon_) AS ?lon) (SAMPLE(?sl) AS ?sitelinks) "
            "(SAMPLE(?ao_) AS ?ao) (SAMPLE(?her_) AS ?her) "
            "(GROUP_CONCAT(DISTINCT STRAFTER(STR(?p31_), \"entity/\"); separator=\" \") AS ?p31) "
            "(SAMPLE(?en_) AS ?enwiki) (SAMPLE(?lab_) AS ?label) (SAMPLE(?mul_) AS ?labelMul) "
            "(SAMPLE(?desc_) AS ?desc)" + (" (SAMPLE(?lw_) AS ?localwiki) (SAMPLE(?ll_) AS ?labelLocal)" if local else "")
            + " WHERE { SERVICE wikibase:box { ?item wdt:P625 ?co . "
            f"bd:serviceParam wikibase:cornerSouthWest \"Point({w} {s})\"^^geo:wktLiteral . "
            f"bd:serviceParam wikibase:cornerNorthEast \"Point({e} {n})\"^^geo:wktLiteral . }} "
            "?item wikibase:sitelinks ?sl . OPTIONAL { ?item wdt:P7772 ?ao_ } OPTIONAL { ?item wdt:P1435 ?her_ } "
            "FILTER(?sl > 0 || BOUND(?ao_) || BOUND(?her_)) "
            "BIND(geof:latitude(?co) AS ?lat_) BIND(geof:longitude(?co) AS ?lon_) "
            "OPTIONAL { ?item wdt:P31 ?p31_ } "
            "OPTIONAL { ?a schema:about ?item ; schema:isPartOf <https://en.wikipedia.org/> ; schema:name ?en_ } "
            "OPTIONAL { ?item rdfs:label ?lab_ FILTER(LANG(?lab_) = \"en\") } "
            "OPTIONAL { ?item rdfs:label ?mul_ FILTER(LANG(?mul_) = \"mul\") } "
            "OPTIONAL { ?item schema:description ?desc_ FILTER(LANG(?desc_) = \"en\") } " + loc + "} GROUP BY ?item")


def wd_count_query(s: float, w: float, n: float, e: float) -> str:
    """How many items in the box have no article, no Atlas Obscura ID and no heritage designation (left out)."""
    return ("SELECT (COUNT(?item) AS ?n) WHERE { SERVICE wikibase:box { ?item wdt:P625 ?co . "
            f"bd:serviceParam wikibase:cornerSouthWest \"Point({w} {s})\"^^geo:wktLiteral . "
            f"bd:serviceParam wikibase:cornerNorthEast \"Point({e} {n})\"^^geo:wktLiteral . }} "
            "?item wikibase:sitelinks 0 . FILTER NOT EXISTS { ?item wdt:P7772 [] } "
            "FILTER NOT EXISTS { ?item wdt:P1435 [] } }")


def _sparql(q: str) -> dict:
    from .ambient import sparql_retried
    return sparql_retried(q)


def wikidata_area(e: Ellipse, local: str | None = None, sparql=None, count: bool = True) -> tuple[dict, dict]:
    """({QID: item}, stats). An item: {lat, lon, sitelinks, atlasObscura, heritage, p31: [QID], enwiki, localwiki,
    label, labelMul, labelLocal, desc}. Only items inside the ellipse."""
    sparql = sparql or _sparql
    items: dict[str, dict] = {}
    st = {"tiles": 0, "split": 0, "failed": 0, "leftOut": 0}

    def run(t, depth=0):
        s, w, n, ea = t
        try:
            d = sparql(wd_query(s, w, n, ea, local))
        except Exception as ex:  # a timeout or server error: four smaller boxes, twice at most
            if depth < 2:
                st["split"] += 1
                ms, mw = (s + n) / 2, (w + ea) / 2
                for q in ((s, w, ms, mw), (s, mw, ms, ea), (ms, w, n, mw), (ms, mw, n, ea)):
                    if e.touches(*q):
                        run(q, depth + 1)
                return
            st["failed"] += 1
            log(f"Wikidata tile {t} failed: {type(ex).__name__}: {str(ex)[:120]}")
            return
        st["tiles"] += 1
        for b in (d.get("results") or {}).get("bindings") or []:
            g = lambda k: (b.get(k) or {}).get("value")  # noqa: E731
            lat, lon = float(g("lat")), float(g("lon"))
            if not e.contains(lat, lon):
                continue
            q = g("item").rsplit("/", 1)[-1]
            items[q] = {"lat": lat, "lon": lon, "sitelinks": int(float(g("sitelinks") or 0)),
                        "atlasObscura": bool(g("ao")), "atlasObscuraId": g("ao"), "heritage": bool(g("her")),
                        "p31": [x for x in (g("p31") or "").split() if x], "enwiki": g("enwiki"),
                        "localwiki": g("localwiki"), "label": g("label"), "labelMul": g("labelMul"),
                        "labelLocal": g("labelLocal"), "desc": g("desc")}
        if count:
            try:
                c = sparql(wd_count_query(s, w, n, ea))
                st["leftOut"] += int(((c.get("results") or {}).get("bindings") or [{}])[0].get("n", {}).get("value") or 0)
            except Exception:
                pass
    for t in tiles(e):
        run(t)
    return items, st


def selectors_for(plan: dict) -> tuple[str, ...]:
    """The Overpass selectors the plan's kindsNeeded ask for (named features only), else tourstops' sightseeing set."""
    out = []
    for k in plan.get("kindsNeeded") or []:
        if k.get("osmKey") in OSM_KEYS and k.get("osmValues"):
            vals = "|".join(v for v in k["osmValues"] if re.fullmatch(r"[a-z_]{2,40}", v))
            if vals:
                out.append(f'nwr["{k["osmKey"]}"~"^({vals})$"]{TS.OSM_NAMED}')
    return tuple(out) or TS.OSM_SELECTORS


def osm_query(bb: str, selectors: tuple[str, ...]) -> str:
    union = "".join(f"{sel}({bb});" for sel in selectors)
    return f"[out:json][timeout:{TS.OVERPASS_TIMEOUT_S}][maxsize:{TS.OVERPASS_MAXSIZE}];({union});out tags center;"


def osm_kind(tags: dict, keys: tuple[str, ...] = ()) -> str:
    for k in keys:
        v = tags.get(k)
        if v and v != "yes":
            return v.replace("_", " ")
    return TS.osm_kind(tags)


def osm_blurb(tags: dict, kind: str) -> str:
    """tourstops' line from the feature's own tags, with the cuisine and the opening year where they are tagged
    (a place to eat has little else)."""
    if tags.get("description") or tags.get("inscription") or tags.get("artist_name") or tags.get("architect"):
        return TS.osm_blurb(tags, kind)
    bits = [f"A {kind}"]
    if tags.get("cuisine"):
        bits.append("serving " + ", ".join(x.strip().replace("_", " ") for x in tags["cuisine"].split(";")[:3]) + " food")
    if tags.get("start_date"):
        bits.append(f"since {tags['start_date']}")
    return " ".join(bits) + "."


NAME_RULE_SOURCES = ("OpenStreetMap", "parallel")   # places to eat: the map's and the ones Parallel Places added


def mark_one_of_a_kind(cands: list[dict]) -> int:
    """c["oneOfAKind"] for the OSM candidates and the places Parallel added: no brand, and its name used by no other
    candidate in the area (a chain's branches share the name). A brand any map entry in the area names (OSM's brand
    tags: the chains we know of here) counts against a place of that name too. A place with no map entry has
    brandUnknown set. Run again after the Parallel stage, over everything (the manager, 2026-11-25). Returns how many
    are one of a kind."""
    from collections import Counter
    names = Counter(TS.norm_name(c["title"]) for c in cands)
    # a chain's branch named with an add-on ("Pizza Hut / WingStreet", "Denny's - Arcadia"): its first part, when
    # that part alone is another place's whole name, counts as that name
    heads = Counter(chain_head(c["title"]) for c in cands)
    brands = {TS.norm_name(b) for c in cands for b in [(c.get("tags") or {}).get("brand")] if b}
    n = 0
    for c in cands:
        tags = c.get("tags") or {}
        if c.get("source") not in NAME_RULE_SOURCES and not tags:
            continue
        c["nameCount"] = max(names[TS.norm_name(c["title"])], heads[chain_head(c["title"])])
        own = TS.norm_name(c["title"])
        known_chain = not tags.get("brand") and (chain_head(c["title"]) in brands or own in brands or
                                                 any(len(b) >= 4 and own.startswith(b + " ") for b in brands))
        c["brandUnknown"] = c.get("source") != "OpenStreetMap" and not tags   # no map entry at all
        c["knownChain"] = known_chain
        c["oneOfAKind"] = not (tags.get("brand") or tags.get("brand:wikidata")) and not known_chain and c["nameCount"] == 1
        n += int(c["oneOfAKind"])
    return n


def chain_head(title: str) -> str:
    """A name's first part before " / ", " - ", " – ", " (" or " @ " (normalised), else the whole name."""
    head = re.split(r"\s+(?:/|-|–|—|@)\s+|\s*\(", title or "", maxsplit=1)[0]
    return TS.norm_name(head) or TS.norm_name(title)


def facts_line(c: dict) -> str:
    """What the place's own map entry states, for the grader to cite: the tags a plan's criteria can be judged by,
    and whether its name is shared with other places in the area (chains). Empty for a place with no tags."""
    tags = c.get("tags") or {}
    if not tags and "nameCount" not in c:
        return ""
    bits = []
    for k in ("cuisine", "start_date", "opening_hours", "description"):
        if tags.get(k):
            bits.append(f"{k}={tags[k][:120]}")
    if c.get("brandUnknown"):
        bits.append("no map entry: brand unknown")
    else:
        bits.append(f"brand={tags['brand']}" if tags.get("brand") else "no brand tag")
    if c.get("knownChain"):
        bits.append("a chain's name (another place in the area carries it as a brand)")
    if "nameCount" in c:
        n = c["nameCount"] - 1
        bits.append(f"{n} other place{'s share' if n != 1 else ' shares'} this name in the area" if n else
                    "no other place in the area has this name")
    if tags.get("website"):
        bits.append("has a website")
    line = ("" if c.get("brandUnknown") else "Map entry: ") + "; ".join(bits) + "."
    pf = parallel_facts(c)
    return line + (" " + pf + "." if pf else "")


def parallel_facts(c: dict) -> str:
    """Parallel's facts about the place in plain words: the price level, the rating tier, the Decisions estimates.
    Never their description."""
    p, d = c.get("parallel") or {}, c.get("decisions") or {}
    bits = []
    if p.get("priceLevel") is not None:
        bits.append(f"price level {p['priceLevel']} of 4")
    if p.get("rating"):
        bits.append(f"rating tier {p['rating']}")
    s = (", ".join(bits) + " (Parallel Places)") if bits else ""
    est = []
    if "independent" in d:
        est.append(f"independent {d['independent']:.2f}")
    if "inexpensive" in d:
        est.append(f"inexpensive {d['inexpensive']:.2f}")
    if est:
        s += ("; " if s else "") + "Parallel Decisions estimates " + ", ".join(est)
    return s


def osm_area(e: Ellipse, url: str = TS.OVERPASS_LOCAL, post=None, free_gb=None,
             selectors: tuple[str, ...] = TS.OSM_SELECTORS) -> tuple[list[dict], dict]:
    """Named features inside the ellipse from the local Overpass (tourstops' tourism / historic / visitor-amenity
    set, or the plan's kinds), read in OSM_TILE_M tiles one at a time (each waits for OSM_MIN_FREE_GB free)."""
    keys = tuple(dict.fromkeys(re.findall(r'nwr\["([a-z_]+)"', " ".join(selectors))))
    custom = selectors != TS.OSM_SELECTORS
    post = post or (lambda q: requests.post(url, data={"data": q}, timeout=TS.OVERPASS_TIMEOUT_S + 20,
                                            headers={"User-Agent": TS.UA}))
    deg_lat = OSM_TILE_M / 111195.0
    out: dict[str, dict] = {}
    st = {"tiles": 0, "failed": 0, "waits": 0}
    for t in tiles(e, deg_lat):
        if free_gb:
            while free_gb() < OSM_MIN_FREE_GB:
                st["waits"] += 1
                time.sleep(20)
        bb = f"{t[0]:.6f},{t[1]:.6f},{t[2]:.6f},{t[3]:.6f}"
        qtext = osm_query(bb, selectors)
        cp = net.cache_path("seed-overpass", qtext)   # a tile's answer kept 30 days: a rerun reads no Overpass
        try:
            if cp.exists() and time.time() - cp.stat().st_mtime < OSM_CACHE_DAYS * 86400:
                els = json.loads(cp.read_text(encoding="utf-8"))
                st["cached"] = st.get("cached", 0) + 1
            else:
                r = post(qtext)
                r.raise_for_status()
                els = r.json().get("elements", [])
                net.write_atomic(cp, json.dumps(els))
        except Exception as ex:
            st["failed"] += 1
            log(f"Overpass tile {bb} failed: {type(ex).__name__}: {str(ex)[:120]}")
            continue
        st["tiles"] += 1
        for el in els:
            lat = el.get("lat") or (el.get("center") or {}).get("lat")
            lon = el.get("lon") or (el.get("center") or {}).get("lon")
            tags = el.get("tags") or {}
            name = tags.get("name:en") or tags.get("name") or tags.get("int_name")
            if lat is None or not name or not e.contains(lat, lon):
                continue
            if tags.get("tourism") in TS.TOURISM_SKIP and not custom:
                continue
            kind = osm_kind(tags, keys if custom else ())
            oid = f"osm-{el['type'][0]}{el['id']}"
            out[oid] = {"id": oid, "title": name, "lat": lat, "lon": lon, "source": "OpenStreetMap",
                        "sourceUrl": f"https://www.openstreetmap.org/{el['type']}/{el['id']}", "kind": kind,
                        "blurb": osm_blurb(tags, kind), "wikidata": tags.get("wikidata"), "tags": tags}
    return list(out.values()), st


def kind_labels(items: dict) -> dict[str, str]:
    """{P31 QID: English label} for every instance-of the items have (cached per QID)."""
    targets = sorted({x for it in items.values() for x in it["p31"]})
    return TS._wd_lookup(targets, "label", "labels",
                         lambda en: (en.get("labels", {}).get("en") or {}).get("value", ""), 180)


def wd_candidates(items: dict, labels: dict, local: str | None = None) -> tuple[list[dict], int]:
    """Candidates from the Wikidata items (not_a_place ones dropped, counted)."""
    out, dropped = [], 0
    for q, it in items.items():
        title = it.get("enwiki") or it.get("label") or it.get("labelMul") or it.get("labelLocal") or it.get("localwiki")
        if not title:
            continue
        kinds = [labels.get(x) for x in it["p31"] if labels.get(x)]
        c = {"id": f"wd-{q}", "title": title, "lat": it["lat"], "lon": it["lon"], "wikidata": q,
             "source": "Wikipedia" if (it.get("enwiki") or it.get("localwiki")) else "Wikidata",
             "sourceUrl": (f"https://en.wikipedia.org/wiki/{it['enwiki'].replace(' ', '_')}" if it.get("enwiki") else
                           f"https://{local}.wikipedia.org/wiki/{it['localwiki'].replace(' ', '_')}" if it.get("localwiki")
                           else f"https://www.wikidata.org/wiki/{q}"),
             "kind": kinds[0] if kinds else None, "kinds": kinds, "description": it.get("desc") or "",
             "sitelinks": it["sitelinks"], "atlasObscura": it["atlasObscura"], "heritage": it["heritage"],
             "enwiki": it.get("enwiki"), "localwiki": it.get("localwiki")}
        if TS.not_a_place(c):
            dropped += 1
            continue
        out.append(c)
    return out, dropped


def add_intros(cands: list[dict], local: str | None = None) -> dict:
    """The Wikipedia opening paragraph into c["text"] (English, else the region's language), 20 a request."""
    st = {"en": 0, local or "local": 0}
    en = [c["enwiki"] for c in cands if c.get("enwiki")]
    got = TS.intros("en", sorted(set(en))) if en else {}
    loc = {}
    if local:
        lw = [c["localwiki"] for c in cands if c.get("localwiki") and not c.get("enwiki")]
        loc = TS.intros(local, sorted(set(lw))) if lw else {}
    for c in cands:
        t = got.get(c.get("enwiki") or "") if c.get("enwiki") else None
        if t:
            c["text"], c["textLang"] = t.split("\n")[0].strip(), "en"
            st["en"] += 1
        elif c.get("localwiki") and loc.get(c["localwiki"]):
            c["text"], c["textLang"] = loc[c["localwiki"]].split("\n")[0].strip(), local
            st[local] += 1
    return st


GRID_DEG = 0.002   # about 200 m: the merge looks in a candidate's own cell and the eight around it


def merge(wd: list[dict], osm: list[dict]) -> tuple[list[dict], int]:
    """Wikidata/Wikipedia first, then OSM: an OSM feature joins the item its wikidata tag names, else one nearby
    with the same name (tourstops' rules: a matching name within SAME_NAME_M, the same distinctive words within
    SAME_PLACE_M), else it is its own candidate. Returns (candidates, merged OSM features)."""
    kept = [dict(c, alsoIn=[]) for c in wd]
    by_q = {c["wikidata"]: c for c in kept if c.get("wikidata")}
    grid: dict[tuple[int, int], list[dict]] = {}

    def cell(c):
        return int(math.floor(c["lat"] / GRID_DEG)), int(math.floor(c["lon"] / GRID_DEG))

    for c in kept:
        grid.setdefault(cell(c), []).append(c)
    merged = 0
    for o in sorted(osm, key=lambda x: x["id"]):
        hit = by_q.get(o.get("wikidata") or "")
        if hit is None:
            ci, cj = cell(o)
            near = [k for di in (-1, 0, 1) for dj in (-1, 0, 1) for k in grid.get((ci + di, cj + dj), [])]
            for k in near:
                dm = haversine((o["lat"], o["lon"]), (k["lat"], k["lon"]))
                if (TS.same_name(o["title"], k["title"]) and dm <= TS.SAME_NAME_M) or \
                        (TS.same_place_name(o["title"], k["title"]) and dm <= TS.SAME_PLACE_M) or \
                        (dm <= TS.SAME_NAME_M and across_scripts(o, k)):
                    hit = k
                    break
        if hit is not None:
            merged += 1
            hit["alsoIn"].append({"source": "OpenStreetMap", "url": o["sourceUrl"]})
            hit.setdefault("osmKind", o["kind"])
            if not hit.get("kind"):
                hit["kind"] = o["kind"]
            continue
        c = dict(o, alsoIn=[], sitelinks=0, atlasObscura=False, heritage=False, kinds=[o["kind"]])
        kept.append(c)
        grid.setdefault(cell(c), []).append(c)
    return kept, merged


def across_scripts(a: dict, b: dict) -> bool:
    """The same name in two scripts or forms ("Αγία Παρασκευή" / "Agia Paraskevi church, Platsa"): placenames'
    transliterating match over every name each goes by (only when one of them is not in Latin script)."""
    from . import placenames as P
    va, vb = P.variants(a), P.variants(b)
    if not any(P.scripts(x) - {"LATIN"} for x in va + vb):
        return False
    return any(P.same_across_scripts(x, y) or same_core(x, y) for x in va for y in vb)


def _tok_match(w: str, v: str) -> bool:
    """Two core words for one name: equal, placenames' shared stem, or one the other plus an ending of at most two
    letters (a Greek genitive: "manis" / "mani", "kazantzaki" / "kazantzakis")."""
    from . import placenames as P
    if w == v or P._close(w, v):
        return True
    short, long_ = (w, v) if len(w) <= len(v) else (v, w)
    return len(short) >= 4 and long_.startswith(short) and len(long_) - len(short) <= 2


def same_core(a: str, b: str) -> bool:
    """Every core word of the shorter name matches one of the longer, and one matched pair has a word of 5 letters
    or more (either way round: "mani" / "manis")."""
    from . import placenames as P
    x, y = P.core_tokens(a), P.core_tokens(b)
    if not x or not y:
        return False
    small, big = (x, y) if len(x) <= len(y) else (y, x)
    return all(any(_tok_match(w, v) for v in big) for w in small) and \
        any(_tok_match(w, v) and max(len(w), len(v)) >= 5 for w in small for v in big)


def names_agree(name: str, original: str) -> bool:
    """A model's English name keeps the original's proper name: placenames.check_name, and when the original has a
    core word of 5 letters or more, at least one of them is in the new name (so "A lovely place" is refused)."""
    from difflib import SequenceMatcher

    from . import placenames as P
    if not P.check_name(name, original, "en"):
        return False
    x = [w for w in P.core_tokens(original) if len(w) >= 5]
    if not x:
        return True
    y = P.core_tokens(name)
    # the English form of a Greek name counts ("dimitrios" / "demetrius", "georgios" / "george")
    return any(_tok_match(w, v) or SequenceMatcher(None, w, v).ratio() >= 0.6 for w in x for v in y)


def fallback_english(original: str) -> str:
    """placenames' transliteration with the kind words translated, with "Saint" put first as English writes it
    ("Άγιος Δημήτριος": "Saint Dimitrios", not "Dimitrios Saint")."""
    from . import placenames as P
    name = P.fallback_name(original, "en")
    words = name.split()
    if "Saint" in words[1:]:
        words.remove("Saint")
        words.insert(0, "Saint")
    return " ".join(words)


NAMES_VERSION = "v1"
NAMES_SCHEMA = {"type": "OBJECT", "properties": {"names": {"type": "ARRAY", "items": {
    "type": "OBJECT", "properties": {"i": {"type": "INTEGER"}, "name": {"type": "STRING"}}, "required": ["i", "name"]}}},
    "required": ["names"]}


def name_cache_path(original: str, model: str, version: str = NAMES_VERSION) -> Path:
    """data/cache/seed-names/<digest>.json in the shared cache: {original, name, model, version, made}."""
    return net.cache_path("seed-names", f"{version}|{model}|{original.strip()}")


def english_names(cands: list[dict], spend=None, api=None, cache: bool = True) -> dict:
    """The viewer-language rule (English here), the original kept beside it (titleOriginal): a name not in Latin
    script takes OSM's own name:en / int_name, else a cached model translation (data/cache/seed-names, keyed by
    version, model and original text), else ONE call to the grader's model for all remaining uncached names (checked
    by placenames.check_name, inside the request's spend), else a transliteration with the kind words translated."""
    from . import placenames as P
    st = {"tags": 0, "model": 0, "cached": 0, "transliterated": 0, "error": None}
    todo = []
    for c in cands:
        if not P.needs_translation(c.get("title") or "", "en"):
            continue
        tag = P.from_tags(c.get("tags") or {}, "en")
        if tag:
            TS.set_name(c, tag, c["title"], P.guess_lang(c["title"]))
            c["nameBy"] = "tags"
            st["tags"] += 1
        else:
            todo.append(c)
    got: dict[int, str] = {}
    if todo:
        from . import graderank as G
        model = (getattr(spend, "model", None) if spend is not None else None) or G.MODEL
        uncached: list[tuple[int, dict]] = []
        for i, c in enumerate(todo):
            orig = c["title"]
            hit = None
            if cache:
                cp = name_cache_path(orig, model)
                if cp.exists():
                    try:
                        rec = json.loads(cp.read_text(encoding="utf-8"))
                        nm = " ".join(str(rec.get("name") or "").split())
                        if rec.get("version") == NAMES_VERSION and nm and names_agree(nm, orig):
                            hit = nm
                    except (OSError, ValueError):
                        hit = None
            if hit is not None:
                got[i] = hit
                st["cached"] += 1
            else:
                uncached.append((i, c))
        if uncached and spend is not None:
            prompt = ("Give each numbered place name in English, as an English guidebook would write it: translate the "
                      "words that say what the place is (house, museum, church, offices, mines, town hall), keep or "
                      "transliterate the proper names, add nothing. Return {\"names\":[{\"i\":0,\"name\":\"...\"}]}, one "
                      "entry per number.\n\n" + "\n".join(f"{k}: {c['title']}" for k, (_, c) in enumerate(uncached)))
            try:
                api = api or G.Gemini(model=model)
                spend.check(G.estimate(len(prompt), len(uncached)), "the English names")
                text, tin, tout = api.ask(prompt, NAMES_SCHEMA, max_out=4000)
                spend.add(tin, tout)
                parsed = {int(e["i"]): " ".join(str(e.get("name") or "").split())
                          for e in (json.loads(text).get("names") or []) if isinstance(e, dict) and "i" in e}
                now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                for k, (orig_i, c) in enumerate(uncached):
                    m = parsed.get(k)
                    if m and names_agree(m, c["title"]):
                        got[orig_i] = m
                        if cache:
                            net.write_atomic(
                                name_cache_path(c["title"], model),
                                json.dumps({"original": c["title"], "name": m, "model": model,
                                            "version": NAMES_VERSION, "made": now}, ensure_ascii=False),
                            )
            except Exception as ex:  # a cap, the model down: transliterations
                st["error"] = f"{type(ex).__name__}: {str(ex)[:120]}"
    for i, c in enumerate(todo):
        orig = c["title"]
        m = got.get(i)
        if m and names_agree(m, orig):
            TS.set_name(c, m, orig, P.guess_lang(orig))
            c["nameBy"] = "model"
            st["model"] += 1
        else:
            TS.set_name(c, fallback_english(orig), orig, P.guess_lang(orig))
            c["nameBy"] = "transliteration"
            st["transliterated"] += 1
    return st


def blurb(c: dict) -> str:
    if c.get("text"):
        return TS.sentences(c["text"], 2)
    if c.get("description"):
        d = c["description"]
        return d[0].upper() + d[1:] + ("" if d.endswith(".") else ".")
    return c.get("blurb") or (f"A {c['kind']}." if c.get("kind") else "")


# --- 3. the plan ---------------------------------------------------------------------------------------------

DEFAULT_DESCRIPTION = "famous landmarks, history and sights worth stopping for, of many different kinds"


def default_plan() -> dict:
    return {"source": "default", "prompt": "", "fame": "for", "favourKinds": [], "avoidKinds": [], "signals": [],
            "variety": True, "description": DEFAULT_DESCRIPTION, "kindsNeeded": [], "criteria": [],
            "stopsWanted": None, "stopsWantedWhy": None, "position": None, "positionWhy": None,
            "why": "no prompt: notable places of many kinds",
            "weights": weights_for("for", [], [])}


def weights_for(fame: str, signals: list[str], favour: list[str], text: float = TEXT_WEIGHT) -> dict:
    """The score's weights from the plan (they sum to 1): relevance carries most; notability only as the plan's
    fame says (for: notable first; against: lesser-known first; neutral: not at all); each signal 0.15; favoured
    kinds 0.1; how much text there is to read, `text`."""
    w = {"relevance": 0.6, "notability": 0.0 if fame == "neutral" else (0.3 if fame == "for" else 0.2), "text": text}
    for s in signals:
        w[s] = 0.15
    if favour:
        w["kinds"] = 0.1
    tot = sum(w.values())
    return {k: round(v / tot, 4) for k, v in w.items()}


PLAN_SCHEMA = {"type": "OBJECT", "properties": {
    "fame": {"type": "STRING", "enum": list(FAME)},
    "favourKinds": {"type": "ARRAY", "items": {"type": "STRING"}},
    "avoidKinds": {"type": "ARRAY", "items": {"type": "STRING"}},
    "signals": {"type": "ARRAY", "items": {"type": "STRING", "enum": list(SIGNALS)}},
    "variety": {"type": "BOOLEAN"},
    "description": {"type": "STRING"},
    "kindsNeeded": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
        "kind": {"type": "STRING"}, "osmKey": {"type": "STRING", "enum": list(OSM_KEYS)},
        "osmValues": {"type": "ARRAY", "items": {"type": "STRING"}}}, "required": ["kind", "osmKey", "osmValues"]}},
    "criteria": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
        "asks": {"type": "STRING"},
        "judgedBy": {"type": "ARRAY", "items": {"type": "STRING", "enum": list(DATA_FIELDS)}}},
        "required": ["asks", "judgedBy"]}},
    "stopsWanted": {"type": "INTEGER"},
    "stopsWantedWhy": {"type": "STRING"},
    "position": {"type": "STRING", "enum": ["start", "middle", "end"]},
    "positionWhy": {"type": "STRING"},
    "why": {"type": "STRING"}},
    "required": ["fame", "favourKinds", "avoidKinds", "signals", "variety", "description", "kindsNeeded", "criteria",
                 "why"]}


def plan_prompt(prompt: str) -> str:
    return (
        "A person planning a trip from A to B asked for stops with this request:\n"
        f"\"{prompt.strip()[:TS.MAX_PROMPT]}\"\n\n"
        "Read it into a plan for scoring candidate places. Answer in JSON:\n"
        "- fame: \"for\" if famous, well-known places suit the request; \"against\" if it asks for lesser-known, "
        "hidden or offbeat places; \"neutral\" if fame has no bearing.\n"
        "- favourKinds: up to 8 short kinds of place the request favours (e.g. \"museum\", \"oddity\", "
        "\"abandoned building\"), [] if none.\n"
        "- avoidKinds: kinds of place the request rules out, [] if none.\n"
        "- signals: which of these help: \"atlasObscura\" (the place has an entry in Atlas Obscura, the guide to "
        "curious and unusual places), \"heritage\" (the place has an official heritage listing), \"oneOfAKind\" "
        "(not a chain: no brand tag and its name not repeated elsewhere in the area). [] if none.\n"
        "- variety: true unless the request wants one kind of place only.\n"
        "- description: one or two sentences describing the places wanted, in plain words a text-similarity model "
        "can match against a place's description (no brand or site names).\n"
        "- kindsNeeded: ONLY when the request asks for a particular kind of place that a sightseeing search "
        "(attractions, history, museums, monuments, churches, parks) would not find, such as places to eat, shops "
        "or markets: each such kind with the OpenStreetMap key and values that tag it (e.g. a cafe: amenity, "
        "[\"cafe\"]). [] for a sightseeing request.\n"
        "- criteria: EVERY separate thing the request asks of a place, one entry each, including qualities no "
        "data can show such as taste, price, atmosphere or service (e.g. \"cheap\", \"delicious\", \"old\", \"quiet\"), "
        "and judgedBy: which of the data below can actually tell it; [] when none of it can. Do not stretch: a "
        "tag that does not state the thing does not judge it. The data: " + "; ".join(DATA_FIELDS) + ".\n"
        "- stopsWanted and stopsWantedWhy: ONLY when the request's own words imply how many stops (\"dinner\" is "
        "one; \"three viewpoints\" is three), the number (1 to " + str(MAX_STOPS) + ") and the exact words of the "
        "request that imply it. When the words imply no number, leave both out: the person sets the count.\n"
        "- position and positionWhy: ONLY when the request's own words imply where in the trip the stops belong "
        "(\"dinner\" or \"before we arrive\": \"end\"; \"breakfast\" or \"to start\": \"start\"; \"lunch\": "
        "\"middle\"), that point and the exact words of the request that imply it. Otherwise leave both out.\n"
        "- why: one short sentence on how you read the request.")


def unjudged_warning(crit: list[dict]) -> str | None:
    """The plan's loud line when part of the prompt is judged by nothing we hold."""
    un = [c["asks"] for c in crit if not c["judgedBy"]]
    if not un:
        return None
    judged = [c["asks"] for c in crit if c["judgedBy"]]
    return (f"NOT JUDGED: {', '.join(un)}. Nothing we hold states {'these' if len(un) > 1 else 'this'}; "
            + (f"the grades are on {', '.join(judged)} alone." if judged else "the grades cannot speak to the request."))


MIN_COVERAGE = 0.10   # a criterion's data must be there for at least this share of the candidates to judge it


def _field_present(c: dict, field: str) -> bool:
    tags = c.get("tags") or {}
    osm = c.get("source") == "OpenStreetMap" or bool(tags)
    return {"Wikipedia text": bool(c.get("text")), "Wikidata sitelink count": bool(c.get("wikidata")),
            "Atlas Obscura flag": bool(c.get("wikidata")), "heritage listing": bool(c.get("wikidata")),
            "OSM kind of place": osm, "OSM cuisine tag": bool(tags.get("cuisine")),
            "OSM brand tag": osm, "name repeated elsewhere in the area": osm,   # an absent brand tells too
            "OSM start_date tag": bool(tags.get("start_date")), "OSM opening_hours tag": bool(tags.get("opening_hours")),
            "OSM description tag": bool(tags.get("description")), "OSM website tag": bool(tags.get("website"))}.get(field, False)


# What a field can state, whatever the model claims: a quality of the place (price, taste, service, atmosphere)
# only a text can state; the narrow tags state only their own thing (the model mapped "cheap" to the website tag).
QUALITY_RE = re.compile(r"cheap|inexpensive|afford|budget|price|pric|cost|value|delicious|tast|flavou?r|good|great|"
                        r"best|quality|fresh|authentic|friendly|service|atmospher|cozy|cosy|romantic|clean|popular|"
                        r"rated|recommend", re.I)
TEXT_FIELDS = ("Wikipedia text", "OSM description tag")
FIELD_STATES = {"OSM website tag": re.compile(r"web|online|internet", re.I),
                "OSM opening_hours tag": re.compile(r"open|hour|late|night|evening|dinner|supper|lunch|breakfast|"
                                                    r"brunch|morning|weekend|sunday|day", re.I),
                "OSM start_date tag": re.compile(r"old|histor|age|since|establish|found|vintage|classic|year|decade|"
                                                 r"legacy|one.of.a.kind|unique|institution|long", re.I)}


def field_can_judge(field: str, asks: str) -> bool:
    if QUALITY_RE.search(asks or ""):
        return field in TEXT_FIELDS
    rx = FIELD_STATES.get(field)
    return rx is None or bool(rx.search(asks or ""))


def refine_plan(plan: dict, cands: list[dict]) -> dict:
    """The plan checked against the gathered data: a criterion's judgedBy keeps only the fields present for at
    least MIN_COVERAGE of the candidates (the model may claim "cheap" is judged by a description tag that 1% of
    places have); a criterion left with none is unjudged, and the warning says so. Records the coverage."""
    if not plan.get("criteria") or not cands:
        return plan
    plan = dict(plan)
    cov: dict[str, float] = {}
    crit = []
    for c in plan["criteria"]:
        keep = []
        for f in c.get("judgedBy") or []:
            if f not in cov:
                cov[f] = round(sum(1 for x in cands if _field_present(x, f)) / len(cands), 4)
            if cov[f] >= MIN_COVERAGE and field_can_judge(f, c["asks"]):
                keep.append(f)
        crit.append({**c, "judgedBy": keep or None,
                     **({"dropped": [f for f in c.get("judgedBy") or [] if f not in keep]}
                        if c.get("judgedBy") and len(keep) < len(c["judgedBy"]) else {})})
    plan.update(criteria=crit, coverage=cov, unjudged=[c["asks"] for c in crit if not c["judgedBy"]],
                warning=unjudged_warning(crit))
    plan = as_filters(plan)
    plan["warning"] = unjudged_warning(plan["criteria"])
    return plan


def short_topic(plan: dict) -> str | None:
    """What the letters mean, for the why template: the judged criteria when some are unjudged, else the prompt."""
    judged = [c["asks"] for c in plan.get("criteria") or [] if c.get("judgedBy")]
    return ", ".join(judged) if plan.get("unjudged") and judged else (plan.get("prompt") or None)


def stops_wanted(obj: dict, prompt: str) -> tuple[int | None, str | None, str | None]:
    """(count, why, dropped): a count of stops only when the prompt itself implies one, with stopsWantedWhy quoting the
    prompt's own words ("dinner" is one; "three viewpoints" is three). A number with no why, or a why the prompt does
    not contain, is dropped (and says so): the requester's own stop count then stands (the manager, 2026-11-25: the
    Atlas plan's 5 had capped a route below the wizard's 7)."""
    sw, why = obj.get("stopsWanted"), obj.get("stopsWantedWhy")
    if sw is None or isinstance(sw, bool) or not isinstance(sw, (int, float)):
        return None, None, None
    norm = lambda t: " ".join(re.findall(r"[a-z0-9']+", str(t or "").lower()))  # noqa: E731
    if not isinstance(why, str) or not norm(why) or norm(why) not in norm(prompt):
        return None, None, f"{int(sw)} without words of the prompt that imply it"
    return max(1, min(MAX_STOPS, int(sw))), why.strip()[:120], None


POSITIONS = ("start", "middle", "end")


def plan_position(obj: dict, prompt: str) -> tuple[str | None, str | None, str | None]:
    """(position, why, dropped): where in the trip the prompt's stops belong ("start", "middle", "end"), kept only
    with positionWhy quoting the prompt's own words, as stopsWanted (the manager, 2026-11-25: dinner and "before we
    arrive" toward B, breakfast and "to start" toward A, lunch in the middle; worker2 makes it a soft preference)."""
    pos, why = obj.get("position"), obj.get("positionWhy")
    if pos is None:
        return None, None, None
    if pos not in POSITIONS:
        return None, None, f"{str(pos)[:20]!r} is not start, middle or end"
    norm = lambda t: " ".join(re.findall(r"[a-z0-9']+", str(t or "").lower()))  # noqa: E731
    if not isinstance(why, str) or not norm(why) or norm(why) not in norm(prompt):
        return None, None, f"{pos} without words of the prompt that imply it"
    return pos, why.strip()[:120], None


def parse_plan(obj, prompt: str) -> dict:
    """The model's answer, checked, into a plan; anything malformed falls back to the default's value for that
    field (and says so in `fixed`)."""
    if isinstance(obj, str):
        try:
            obj = json.loads(obj)
        except ValueError:
            obj = {}
    obj = obj if isinstance(obj, dict) else {}
    fixed = []

    def strs(k, n=8):
        v = obj.get(k)
        if not isinstance(v, list):
            fixed.append(k)
            return []
        return [s.strip()[:60] for s in v if isinstance(s, str) and s.strip()][:n]
    fame = obj.get("fame")
    if fame not in FAME:
        fixed.append("fame")
        fame = "for"
    favour, avoid = strs("favourKinds"), strs("avoidKinds")
    sig = [s for s in strs("signals") if s in SIGNALS]
    desc = obj.get("description") if isinstance(obj.get("description"), str) and obj["description"].strip() else None
    if not desc:
        fixed.append("description")
        desc = prompt.strip()[:300] or DEFAULT_DESCRIPTION
    variety = obj.get("variety") if isinstance(obj.get("variety"), bool) else True
    needed = []
    for k in obj.get("kindsNeeded") if isinstance(obj.get("kindsNeeded"), list) else []:
        if not isinstance(k, dict) or k.get("osmKey") not in OSM_KEYS:
            continue
        vals = [v.strip().lower() for v in k.get("osmValues") or [] if isinstance(v, str) and re.fullmatch(r"[a-z_]{2,40}", v.strip().lower())][:8]
        if vals:
            needed.append({"kind": str(k.get("kind") or vals[0])[:60], "osmKey": k["osmKey"], "osmValues": vals})
    if not isinstance(obj.get("kindsNeeded"), list):
        fixed.append("kindsNeeded")
    crit = []
    for c in obj.get("criteria") if isinstance(obj.get("criteria"), list) else []:
        if isinstance(c, dict) and isinstance(c.get("asks"), str) and c["asks"].strip():
            jb = [x for x in (c.get("judgedBy") or []) if x in DATA_FIELDS] if isinstance(c.get("judgedBy"), list) else []
            crit.append({"asks": c["asks"].strip()[:80], "judgedBy": jb or None})
    if not isinstance(obj.get("criteria"), list):
        fixed.append("criteria")
    sw, sw_why, sw_dropped = stops_wanted(obj, prompt)
    pos, pos_why, pos_dropped = plan_position(obj, prompt)
    plan = {"source": "grader", "prompt": prompt, "fame": fame, "favourKinds": favour, "avoidKinds": avoid,
            "signals": sig, "variety": variety, "description": desc.strip()[:500], "kindsNeeded": needed[:6],
            "criteria": crit[:8], "stopsWanted": sw, "stopsWantedWhy": sw_why,
            **({"stopsWantedDropped": sw_dropped} if sw_dropped else {}),
            "position": pos, "positionWhy": pos_why, **({"positionDropped": pos_dropped} if pos_dropped else {}),
            "unjudged": [c["asks"] for c in crit if not c["judgedBy"]],
            "warning": unjudged_warning(crit),
            "why": str(obj.get("why") or "")[:300], "weights": weights_for(fame, sig, favour)}
    if fixed:
        plan["fixed"] = fixed
    return plan


PLAN_VERSION = "p5"   # the plan prompt and schema's version: a new one asks again; until then a prompt has one plan


def plan_cache_path(prompt: str, version: str = PLAN_VERSION) -> Path:
    """data/cache/seed-plans/<digest>.json in the shared cache: {prompt, version, made, plan}, readable, and deleted
    by hand to ask again."""
    key = f"{version}|{' '.join((prompt or '').split()).lower()}"
    return net.cache_path("seed-plans", key)


def plan_from_prompt(prompt: str, api=None, spend=None, cache: bool = True) -> dict:
    """The prompt's plan: from the plan cache (one plan per prompt text and PLAN_VERSION, so two runs of the same
    prompt score against the same plan), else ONE grader-model call (inside the request's spend), then kept. A
    failure gives the default plan with the prompt as its description, says why, and is not kept."""
    from . import graderank as G
    if not (prompt or "").strip():
        return default_plan()
    cp = plan_cache_path(prompt)
    if cache:
        try:
            got = json.loads(cp.read_text(encoding="utf-8"))
            if got.get("version") == PLAN_VERSION and got.get("plan"):
                return {**got["plan"], "cachedFrom": got.get("made")}
        except (OSError, ValueError):
            pass
    try:
        api = api or G.Gemini()
        spend = spend or G.Spend()
        p = plan_prompt(prompt)
        spend.check(G.estimate(len(p), 16), "the plan call")
        text, tin, tout = api.ask(p, PLAN_SCHEMA, max_out=2048)
        spend.add(tin, tout)
        plan = parse_plan(text, prompt)
        if cache:
            net.write_atomic(cp, json.dumps({"prompt": prompt, "version": PLAN_VERSION,
                                             "made": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "plan": plan},
                                            ensure_ascii=False, indent=1))
        return plan
    except Exception as ex:
        plan = default_plan()
        plan.update(source="fallback", prompt=prompt, description=prompt.strip()[:500],
                    why=f"the plan call failed ({type(ex).__name__}: {str(ex)[:160]}); the prompt is scored as written")
        return plan


# --- 4. free scoring -----------------------------------------------------------------------------------------

def notability(sitelinks: int) -> float:
    return round(min(1.0, math.log1p(max(0, sitelinks)) / math.log1p(NOTABLE_SITELINKS)), 4)


def text_richness(c: dict) -> float:
    """How much there is to read about the place, 0..1: an article's opening paragraph 0.4 and up (1.0 at 60
    words); a Wikidata description, or an OSM description or inscription, 0.25; a name and a tag only, 0."""
    t = c.get("text") or ""
    if t.strip():
        return round(min(1.0, 0.4 + len(t.split()) / 100), 4)
    tags = c.get("tags") or {}
    if c.get("description") or tags.get("description") or tags.get("inscription"):
        return 0.25
    return 0.0


def score_text(c: dict) -> str:
    return ". ".join(x for x in (c["title"], c.get("kind") or "", c.get("description") or "", blurb(c)) if x)


def kind_hit(c: dict, kinds: list[str]) -> bool:
    """A favoured or avoided kind in the candidate's kinds, name or description (word stems, all of the kind's)."""
    from .tourrank import stem, words
    have = {stem(w) for w in words(" ".join([c["title"], c.get("kind") or "", " ".join(c.get("kinds") or []),
                                             c.get("description") or ""]))}
    for k in kinds:
        ts = [stem(w) for w in words(k)]
        if ts and all(t in have for t in ts):
            return True
    return False


def relevance_topics(plan: dict) -> list[str]:
    """What MiniLM scores against: the person's prompt and the plan's description (their mean, so one rewording of
    the description moves the field less), or the description alone with no prompt."""
    prompt = " ".join((plan.get("prompt") or "").split())
    return [prompt, plan["description"]] if prompt else [plan["description"]]


def mean_relevance(topics: list[str], texts: list[str], embed=None) -> list[float]:
    """MiniLM's relevance (tourrank's scale: (cos - 0.05) / 0.6, clipped) to each topic, averaged; the texts are
    embedded once."""
    import numpy as np
    if not texts:
        return []
    if embed is None:
        from .tourrank import _embedder
        embed = _embedder().embed
    v = embed(list(topics) + list(texts))
    tv, xv = v[:len(topics)], v[len(topics):]
    cos = xv @ np.asarray(tv).T                                   # texts x topics
    sc = np.clip((cos - 0.05) / 0.6, 0.0, 1.0).mean(axis=1)
    return [float(x) for x in sc]


def score_all(cands: list[dict], plan: dict, relevance=None) -> None:
    """Fills relevance, notability, signals, score and freeRank on every candidate. relevance(text, texts) is
    MiniLM's embed_relevance unless given (tests)."""
    if relevance is None:
        relevance = lambda desc, texts: mean_relevance(relevance_topics(plan), texts)  # noqa: E731
    rel = relevance(plan["description"], [score_text(c) for c in cands]) if cands else []
    w = plan["weights"]
    for c, r in zip(cands, rel):
        n = notability(c.get("sitelinks") or 0)
        parts = {"relevance": round(float(r), 4),
                 # "against" rewards the lesser-known, but only where Wikidata can say so: a map entry with no
                 # Wikidata item is unknown, not obscure (0.5), or every bare OSM name would top the ranking.
                 "notability": n if plan["fame"] != "against" else (round(1 - n, 4) if c.get("wikidata") else 0.5),
                 "text": text_richness(c)}
        for s in plan.get("signals") or []:
            parts[s] = 1.0 if c.get(s) else 0.0
        if "web" in w:   # the web stage's signal: named by independent results (2 sites or more: 1.0)
            parts["web"] = min(1.0, (c.get("webNamed") or 0) / 2)
        if "cheap" in w or "rated" in w:   # Parallel Places' facts; a place without them is unknown (0.5), not bad
            from .seedweb import parallel_parts
            pp = parallel_parts(c)
            if "cheap" in w:
                parts["cheap"] = pp.get("cheap", 0.5)
            if "rated" in w:
                parts["rated"] = pp.get("rated", 0.5)
        if plan.get("favourKinds"):
            parts["kinds"] = 1.0 if kind_hit(c, plan["favourKinds"]) else 0.0
        sc = sum(w.get(k, 0.0) * v for k, v in parts.items())
        if plan.get("avoidKinds") and kind_hit(c, plan["avoidKinds"]):
            parts["avoided"] = True
            sc *= AVOID_FACTOR
        c["relevance"], c["notability"], c["parts"] = parts["relevance"], n, parts
        c["score"] = round(min(1.0, max(0.0, sc)), 4)
    free_rank(cands, plan.get("variety", True))


def kind_key(c: dict) -> str:
    return (c.get("kind") or "").lower().strip() or "place"


def free_rank(cands: list[dict], variety: bool = True) -> None:
    """freeRank 1..n: by score; with variety, greedily, each place's score lowered by VARIETY_STEP for every
    place of its kind already ranked (at most VARIETY_MAX). The score itself is left as it is."""
    left = sorted(cands, key=lambda c: (-c["score"], c["id"]))
    if not variety:
        for i, c in enumerate(left, 1):
            c["freeRank"] = i
        return
    seen: dict[str, int] = {}
    rank = 1
    import heapq
    # A lazy greedy: a place's penalty only grows as its kind is ranked, so a heap re-checked on pop is exact.
    heap = [(-c["score"], c["id"], 0, c) for c in left]
    heapq.heapify(heap)
    while heap:
        neg, cid, pen_seen, c = heapq.heappop(heap)
        k = kind_key(c)
        n = seen.get(k, 0)
        if n != pen_seen:
            heapq.heappush(heap, (-(c["score"] - min(VARIETY_MAX, VARIETY_STEP * n)), cid, n, c))
            continue
        c["freeRank"] = rank
        rank += 1
        seen[k] = n + 1


# --- 5. the letter grader ------------------------------------------------------------------------------------

NO_INVENTION = (" (Grade only on what each place's own text shows. When the text cannot show something asked "
                "for, such as {what}, do not assume it either way, and say in the reason that the text does not "
                "show it.)")


JUDGED_ONLY = ("Grade ONLY on {judged}. The person asked for \"{prompt}\", but {unjudged} cannot be judged from "
               "what we hold: do not grade on {them}, do not guess {them}, and end each reason with \"{not_judged} "
               "not judged\". Each reason must say what in the place's own text or map entry supports the letter. "
               "Use no word about taste, food quality, price or atmosphere that the text does not contain, and "
               "nothing about distance, closeness or the route.")


def grade_theme(plan: dict) -> str | None:
    """The grader's theme. With criteria (la-dinners: cheap, delicious, one-of-a-kind): the evidence rule, so a
    letter says how well the place's own evidence supports the request and absence of evidence never earns an A, and
    each reason names what it judged on and what it could not; with none, the prompt (with a warning not to invent
    what nothing we hold can show)."""
    theme = plan.get("prompt") or None
    if not theme:
        return None
    crit = [c.get("asks") for c in plan.get("criteria") or [] if c.get("asks")]
    if crit:
        return (f"The person asked for \"{theme}\". Judge each place on: {_list(crit)}. " + EVIDENCE_RULE +
                " Each reason must say what in the place's own text, map entry or the facts given supports the letter, "
                "and name the criteria it has no evidence on. Use no word about taste, food quality, price or atmosphere "
                "that the text does not contain, and nothing about distance, closeness or the route.")
    if plan.get("unjudged"):
        return theme + NO_INVENTION.format(what=" or ".join(plan["unjudged"]))
    return theme

def _list(xs: list[str]) -> str:
    xs = [x for x in xs if x]
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1] if xs else ""


def plain_why(c: dict, plan: dict, letters: str) -> str:
    """The why of a place graded from its map entry or from web text that is not ours: what and when from its own
    tags only, the web facts with their sources, what is not known, then the grade in short. No other site's words
    and no adjectives (the manager, 2026-11-25)."""
    tags = c.get("tags") or {}
    kind = (c.get("kind") or "place").strip()
    what = f"{TS.article(kind).capitalize()} {kind}"
    if tags.get("cuisine"):
        what += " serving " + _list([x.strip().replace("_", " ") for x in tags["cuisine"].split(";")[:3]]) + " food"
    if tags.get("start_date"):
        what += f" since {tags['start_date'][:20]}"
    if tags.get("artist_name"):
        what += f" by {tags['artist_name'][:60]}"
    elif tags.get("architect"):
        what += f" designed by {tags['architect'][:60]}"
    if c.get("heritage"):
        what += ", heritage-listed"
    src = {"OpenStreetMap": "map entry", "Wikidata": "Wikidata entry", "web": "found on the web",
           "parallel": "found by Parallel Places"}.get(c.get("source"), "")
    lines = [what + (f" ({src})" if src else "")]
    crit = " ".join(x.get("asks", "") for x in plan.get("criteria") or []).lower()
    if c.get("source") in NAME_RULE_SOURCES and ("kind" in crit or "unique" in crit or "oneOfAKind" in (plan.get("signals") or [])):
        n = int(c.get("nameCount") or 1) - 1
        brand = ("Brand unknown: no map entry" if c.get("brandUnknown") else
                 f"Brand {tags['brand']}" if tags.get("brand") else "No brand tag")
        if c.get("knownChain"):
            brand += "; a chain's name in the area"
        lines.append(brand + "; " +
                     (f"{n} other place{'s share' if n != 1 else ' shares'} its name in the area" if n
                      else "no other place in the area has its name"))
    ev = c.get("web") or []
    towns = list(dict.fromkeys(e.get("town") for e in ev if e.get("kind") == "listing" and e.get("town")))
    if c.get("atlasObscuraListed"):
        lines.append("Listed by Atlas Obscura" + (f" ({_list(towns)} listing{'s' if len(towns) > 1 else ''})" if towns else ""))
    elif c.get("atlasObscura"):
        lines.append("Has an Atlas Obscura entry (Wikidata)")
    if c.get("webNamed"):
        sites = list(dict.fromkeys(e.get("site") for e in ev if e.get("kind") == "search result" and e.get("site")))
        n = c["webNamed"]
        lines.append(f"Named in this search's results by {n} site{'s' if n != 1 else ''}" + (f" ({_list(sites[:4])})" if sites else ""))
    pf = parallel_facts(c)
    if pf:
        lines.append(pf)
    if not c.get("text"):
        lines.append("No text to read beyond its " + (src or "entry"))
    if plan.get("unjudged"):
        # per place: a criterion Parallel's facts judge for this place is judged here
        p = c.get("parallel") or {}
        has = {"price": p.get("priceLevel") is not None, "rating": bool(p.get("rating"))}
        by = {x.get("asks"): x.get("judgedByParallel") for x in plan.get("criteria") or []}
        un = [a for a in plan["unjudged"]
              if not ((by.get(a) or "").startswith("price") and has["price"])
              and not ((by.get(a) or "").startswith("rating") and has["rating"])]
        if un:
            lines.append(f"{_list(un)} not judged")
    # the judged-on line (after the why) names what the letters rest on; without one, the plan's judged criteria
    topic = short_topic(plan) if plan.get("unjudged") and not c.get("judgedOn") and not c.get("notJudgedOn") else None
    lines.append(f"Graded {letters}" + (f" on {topic}" if topic else ""))
    return ". ".join(x[0].upper() + x[1:] for x in lines if x) + "."


POSITIVE_SIGNAL = os.environ.get("JE_SEED_POSITIVE_SIGNAL", "1") == "1"   # off for a rerun held to cached grades


def carries_signal(c: dict, plan: dict | None = None) -> bool:
    """A place the web or Wikidata marked for this kind of prompt: an Atlas Obscura ID (P7772), an Atlas Obscura
    listing, a name in web results for the prompt, a place Parallel Places found that we did not hold, a place
    Decisions' citations single out; and, where the plan asks for one-of-a-kind, any place with positive evidence of
    it (the manager, 2026-11-25; JE_SEED_POSITIVE_SIGNAL=0 holds a rerun to the places already graded). Always
    graded, so it can reach the top on its merits."""
    if c.get("atlasObscura") or c.get("atlasObscuraListed") or c.get("webNamed") or c.get("source") == "parallel"             or c.get("citedBy"):
        return True
    if POSITIVE_SIGNAL and plan and any(UNIQUE_RE.search(x.get("asks") or "") for x in plan.get("criteria") or []):
        return bool(positive_unique(c))
    return False


NEAR_ROUTE_M = 1000.0      # places this close to the direct route ...
NEAR_ROUTE_TOP = 40        # ... the best of them by score are graded too, so the route can reach the stop count with
                           # graded places (the manager, 2026-11-25: the count is a target the route must hit)


def grade_pick(cands: list[dict], top: int = GRADE_TOP, plan: dict | None = None) -> list[dict]:
    """What the grader reads: the `top` by raw score (variety is the route chooser's, not the grader's), every place
    carrying a signal, and the best NEAR_ROUTE_TOP by score within NEAR_ROUTE_M of the direct route (offRouteM, when
    the candidates carry it), in score order."""
    by_score = sorted(cands, key=lambda c: (-c.get("score", 0.0), c["id"]))
    pick = by_score[:top]
    seen = {c["id"] for c in pick}
    near = [c for c in by_score if c.get("offRouteM") is not None and float(c["offRouteM"]) <= NEAR_ROUTE_M]
    for c in near[:NEAR_ROUTE_TOP]:
        if c["id"] not in seen:
            pick.append(c)
            seen.add(c["id"])
    pick += [c for c in by_score[top:] if carries_signal(c, plan) and c["id"] not in seen]
    return pick


ROUND2_FIELD_TOP = 40      # round 2's field: the top 40 by free score, and every signal place beside them


def round2_field(cands: list[dict], plan: dict, case_key: str | None = None) -> set[str]:
    """The ids the grader's second round judges against each other, chosen BEFORE grading (the top
    ROUND2_FIELD_TOP by free score plus every place carrying a signal), so places added or graded elsewhere cannot
    reshuffle who is judged twice. Cached by plan version, prompt and case (data/cache/seed-fields), so a rerun
    judges the same field; a cached id no longer among the candidates simply drops out."""
    key = f"{PLAN_VERSION}|{' '.join((plan.get('prompt') or '').split()).lower()}|{case_key}"
    cp = net.cache_path("seed-fields", key) if case_key else None
    if cp is not None:
        try:
            got = json.loads(cp.read_text(encoding="utf-8"))
            have = {c["id"] for c in cands}
            return {i for i in got.get("ids") or [] if i in have}
        except (OSError, ValueError):
            pass
    by_score = sorted(cands, key=lambda c: (-c.get("score", 0.0), c["id"]))
    ids = [c["id"] for c in by_score[:ROUND2_FIELD_TOP]] + [c["id"] for c in by_score[ROUND2_FIELD_TOP:] if carries_signal(c, plan)]
    if cp is not None:
        net.write_atomic(cp, json.dumps({"version": PLAN_VERSION, "prompt": plan.get("prompt"), "case": case_key,
                                         "made": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "ids": ids}))
    return set(ids)


def grade_top(cands: list[dict], plan: dict, top: int = GRADE_TOP, spend=None, api=None,
              case_key: str | None = None) -> dict:
    """The grader on the free top `top` and the signal places (its own two rounds when there is a prompt, one against
    the default topic without), round 2's field fixed beforehand (round2_field); fills grade (the majority letter)
    and why. Returns the grader's info, or {"error"} on a fallback."""
    from . import graderank as G
    from .decisionrank import Fallback
    pick = grade_pick(cands, top, plan)
    field = round2_field(cands, plan, case_key)
    for c in pick:
        c["offRouteM"] = c.get("detourM", 0.0)
        c.setdefault("text", c.get("text") or "")
    theme = grade_theme(plan)
    # The live grader's header tells it each place's distance off the route; here there is no route yet (closeness
    # is the chooser's job), so the header leaves it out for this call only.
    header = G.candidate_header
    G.candidate_header = lambda c, words: (f"[{' · '.join([c.get('kind') or 'place', c.get('source') or 'source', f'{words:,} words' if words else 'length unknown'])}]")
    # round 2 judges the fixed field (those of it round 1 graded), not the grade groups' top 40 of this run
    select = G.select_round2
    G.select_round2 = lambda items, size=G.ROUND2_SIZE, pick_=None, **kw: [i for i, _ in items if pick[i]["id"] in field]
    try:
        rel, info = G.relevance(theme, pick, api=api, spend=spend,
                                # _judgeText: what a web lookup found (a listing's line, a result's snippet), read
                                # for judging only and never written to the file
                                texts=lambda c: (c["title"] + "\n\n" + " ".join(x for x in (c.get("text") or blurb(c),
                                                                                         facts_line(c),
                                                                                         c.get("_judgeText")) if x),
                                                 "summary" if c.get("text") else "map entry"),
                                scores=[c["score"] for c in pick])
    except Fallback as ex:
        return {"error": str(ex)}
    finally:
        G.candidate_header = header
        G.select_round2 = select
    info["capped"] = apply_evidence_caps(pick, plan)
    for c in pick:
        g = c.get("_grade") or {}
        worse = g.get("worse")
        c["grade"] = G.LETTERS[worse] if isinstance(worse, int) and 0 <= worse < len(G.LETTERS) else None
        c["_gk"] = c.get("_gkey")
        if c["grade"]:
            # The model's own reason when it passed the name check, else the grader's template from the letters
            # (a reason naming something not in the place's text is not shown): every graded place has a why.
            where = f"from {c.get('source') or 'its source'}"   # never distance: closeness is the chooser's
            a_kind = f"{TS.article(c.get('kind') or 'place')} {c.get('kind') or 'place'}"
            if c.get("_judgeText") or not c.get("text"):
                # Graded from a map entry alone, or from web text that is not ours (a listing's line, a result's
                # snippet, which the model's reason may repeat): the plain why from its own tags and the facts found.
                c["why"] = plain_why(c, plan, G.letters_of(c["_grade"]))
                c["whyFromModel"] = False
            else:
                c["why"] = G.why(c, short_topic(plan), a_kind, where)
                c["whyFromModel"] = bool(c.get("_whyModel"))
            if c.get("citedBy") and "singled out by" not in c["why"]:
                c["why"] = c["why"].rstrip() + f" Singled out by {_list(c['citedBy'][:4])}, per Parallel Decisions' citations."
            jl = judged_line(c)
            if jl:
                c["why"] = c["why"].rstrip() + " " + jl
        else:
            c["why"] = None
    info.pop("spend", None)
    return info


# --- the evidence rule (the manager, 2026-11-25) -------------------------------------------------------------------
#
# A letter says how well a place's own evidence supports what the prompt asked, so absence of evidence never earns an
# A. A time-of-day or meal criterion ("dinners") is a filter on who is a candidate, not a graded criterion. One-of-a-
# kind is judged on positive evidence (a history, a named speciality, a described setting, being named in results):
# "no brand tag and an unrepeated name" alone is a C at most. Where a place has evidence on a criterion the plan
# otherwise marks unjudged (a price level for "cheap", a rating tier for "delicious", being named by independent sites
# for this search), it is used; a place with no evidence on some criterion is a B at most, and its why says what it was
# judged on and what not.

MEAL_RE = re.compile(r"\b(dinners?|suppers?|lunch(?:es)?|breakfasts?|brunch(?:es)?|evenings?|nights?|late[- ]night)\b", re.I)
UNIQUE_RE = re.compile(r"one.of.a.kind|unique|independent|distinctive|unusual|original|not a chain", re.I)
CHEAP_RE = re.compile(r"cheap|inexpensive|afford|budget|price|value", re.I)
TASTE_RE = re.compile(r"delicious|tast|flavou?r|good food|quality|best", re.I)
CAP_NO_EVIDENCE = "B"        # a place with no evidence on some criterion
CAP_BARE_UNIQUE = "C"        # one-of-a-kind on "no brand, unrepeated name" alone


def as_filters(plan: dict) -> dict:
    """Criteria that are a time of day or a meal become filters (who is a candidate: the kinds gathered), not
    graded criteria."""
    crit = plan.get("criteria") or []
    meal = [c for c in crit if MEAL_RE.search(c.get("asks") or "") and not UNIQUE_RE.search(c.get("asks") or "")
            and not CHEAP_RE.search(c.get("asks") or "") and not TASTE_RE.search(c.get("asks") or "")]
    if not meal:
        return plan
    plan = dict(plan)
    plan["filters"] = [{"asks": c["asks"], "as": "who is a candidate: the kinds of place gathered "
                        + ", ".join(f"{k['osmKey']}={'/'.join(k['osmValues'])}" for k in plan.get("kindsNeeded") or [])
                        } for c in meal]
    plan["criteria"] = [c for c in crit if c not in meal]
    plan["unjudged"] = [c["asks"] for c in plan["criteria"] if not c.get("judgedBy")]
    return plan


def positive_unique(c: dict) -> list[str]:
    """The positive evidence that a place is unlike others (empty when there is none)."""
    tags = c.get("tags") or {}
    out = []
    if c.get("text"):
        out.append("its own text")
    if tags.get("description"):
        out.append("its map entry's description")
    if tags.get("start_date"):
        out.append(f"open since {tags['start_date'][:12]}")
    if c.get("webNamed"):
        out.append("named by sites in web results for this search")
    if c.get("atlasObscuraListed") or c.get("atlasObscura"):
        out.append("listed by Atlas Obscura")
    if c.get("citedBy"):
        out.append(f"singled out by {_list(c['citedBy'][:4])}, per Parallel Decisions' citations")
    if c.get("heritage"):
        out.append("a heritage listing")
    return out


def evidence_for(c: dict, asks: str) -> list[str]:
    """What of the place's own evidence bears on one criterion (empty when nothing does)."""
    p = c.get("parallel") or {}
    a = asks or ""
    if UNIQUE_RE.search(a):
        return positive_unique(c)
    out = []
    if CHEAP_RE.search(a):
        if p.get("priceLevel") is not None:
            out.append(f"price level {p['priceLevel']} of 4")
    elif TASTE_RE.search(a):
        if p.get("rating"):
            out.append(f"rating tier {p['rating']}")
    else:
        return ["its kind and tags"]   # a criterion our data judges for every candidate (coverage-checked)
    if c.get("webNamed"):
        out.append("named by sites in web results for this search (weak)")
    return out


def evidence_cap(c: dict, plan: dict) -> tuple[str | None, list[str], list[str]]:
    """(the best letter the evidence allows, or None for no cap; criteria judged on; criteria not judged on)."""
    crit = plan.get("criteria") or []
    if not crit:
        return None, [], []
    on, off, cap = [], [], None
    for cr in crit:
        a = cr.get("asks") or ""
        ev = evidence_for(c, a)
        (on if ev else off).append(a)
        if UNIQUE_RE.search(a) and not ev:
            cap = CAP_BARE_UNIQUE
    if off and cap is None:
        cap = CAP_NO_EVIDENCE
    return cap, on, off


def apply_evidence_caps(pick: list[dict], plan: dict) -> int:
    """Hold each graded place's letters to what its evidence allows (both rounds' letters: the order reads them);
    the model's own letters are kept as gradeModel. Returns how many were capped."""
    from .graderank import LETTERS
    n = 0
    for c in pick:
        g = c.get("_grade")
        if not g:
            continue
        cap, on, off = evidence_cap(c, plan)
        c["judgedOn"], c["notJudgedOn"] = on, off
        if cap is None:
            continue
        changed = False
        for k in ("g1", "g2"):
            if isinstance(g.get(k), str) and g[k] in LETTERS and LETTERS.index(g[k]) < LETTERS.index(cap):
                c.setdefault("gradeModel", {})[k] = g[k]
                g[k] = cap
                changed = True
        if changed:
            c["cappedAt"] = cap
            from .graderank import couplet_key, graded_key
            g["worse"], g["better"] = couplet_key(g.get("g1"), g.get("g2"))
            c["_gkey"] = graded_key(g)
            n += 1
    return n


def judged_line(c: dict) -> str:
    """The why's closing words: what the letter rests on and what it does not."""
    bits = []
    if c.get("judgedOn"):
        bits.append("Judged on " + _list(c["judgedOn"]))
    if c.get("notJudgedOn"):
        bits.append("not on " + _list(c["notJudgedOn"]) + " (no evidence)")
    s = "; ".join(bits)
    if c.get("cappedAt"):
        s += f"; held to {c['cappedAt']} for want of evidence"
    return (s[0].upper() + s[1:] + ".") if s else ""


EVIDENCE_RULE = ("A letter says how well the place's own evidence supports what was asked; absence of evidence never "
                 "earns an A. Grade one-of-a-kind only on positive evidence in the place's text, tags or the facts given "
                 "(a long history, a named speciality, a described setting, being named in web results): no brand tag "
                 "and an unrepeated name alone is a C at most. Where the text gives a price level, use it for cheap; a "
                 "rating tier, for delicious. A place with no evidence on one of the criteria is a B at most.")


ORDER_GRADE_W = 0.7       # the final order: the grade's weight ...
ORDER_SCORE_W = 0.3       # ... and the free score's
NO_GRADE_VALUE = 0.45     # an ungraded place's letter value: just under a C (0.5), so no letter never outranks a
                          # letter of C (the manager, 2026-11-25; worker2's chooser moves with it)


def grade_value(c: dict) -> float | None:
    """The mean letter value (A 1, B .75, C .5, D .25, F 0) over the rounds the place got, or None ungraded."""
    from .graderank import VALUE
    g = c.get("_grade") or {}
    vals = [VALUE[x] for x in (g.get("g1"), g.get("g2")) if x in VALUE]
    return sum(vals) / len(vals) if vals else None


def order_of(c: dict, plan: dict | None = None) -> float:
    """ORDER_GRADE_W x the grade value + ORDER_SCORE_W x the free score. An ungraded place counts NO_GRADE_VALUE, but
    never more than the evidence rule would let its own evidence earn (a bare independent restaurant, ungraded, is
    no better than a C), so an ungraded place cannot outrank a graded one for having no evidence."""
    from .graderank import VALUE
    gv = grade_value(c)
    if gv is None:
        gv = NO_GRADE_VALUE
        if plan and plan.get("criteria"):
            cap = evidence_cap(c, plan)[0]
            if cap:
                gv = min(gv, VALUE[cap])
    return round(ORDER_GRADE_W * gv + ORDER_SCORE_W * float(c.get("score") or 0.0), 4)


def final_rank(cands: list[dict], plan: dict | None = None) -> None:
    """rank by ONE number, `order`: the grade (mean letter value over the rounds it got; NO_GRADE_VALUE ungraded)
    blended with the free score. No tier between judged once and judged twice, so grading more places elsewhere
    does not move a place whose own letters and score are unchanged (the manager, 2026-11-25)."""
    for c in cands:
        c["order"] = order_of(c, plan)
    for i, c in enumerate(sorted(cands, key=lambda c: (-c["order"], -c.get("score", 0.0), c["id"])), 1):
        c["rank"] = i


# --- a case --------------------------------------------------------------------------------------------------

OUT_FIELDS = ("id", "name", "lat", "lon", "kind", "source", "sourceUrl", "blurb", "sitelinks", "atlasObscura",
              "relevance", "notability", "score", "freeRank", "grade", "why", "rank")


def row(c: dict) -> dict:
    r = {"id": c["id"], "name": c["title"], "lat": round(c["lat"], 6), "lon": round(c["lon"], 6),
         "kind": c.get("kind"), "source": c["source"], "sourceUrl": c["sourceUrl"], "blurb": blurb(c),
         "sitelinks": int(c.get("sitelinks") or 0), "atlasObscura": bool(c.get("atlasObscura")),
         "relevance": c.get("relevance"), "notability": c.get("notability"), "score": c.get("score"),
         "freeRank": c.get("freeRank"), "grade": c.get("grade"), "why": c.get("why"), "rank": c.get("rank")}
    r["parts"] = c.get("parts")
    if c.get("order") is not None:
        r["order"] = c["order"]
    for k in ("judgedOn", "notJudgedOn", "cappedAt", "gradeModel", "citedBy"):
        if c.get(k):
            r[k] = c[k]
    r["heritage"] = bool(c.get("heritage"))
    r["detourM"] = round(c.get("detourM") or 0)
    if c.get("wikidata"):
        r["wikidata"] = c["wikidata"]
    if c.get("alsoIn"):
        r["alsoIn"] = c["alsoIn"]
    if c.get("web"):
        r["web"] = c["web"]
    if c.get("webNamed"):
        r["webNamed"] = c["webNamed"]
    if c.get("parallel"):
        r["parallel"] = {k: v for k, v in c["parallel"].items() if v is not None}
    if c.get("decisions"):
        r["decisions"] = c["decisions"]
    if c.get("atlasObscuraListed"):
        r["atlasObscuraListed"] = True
        r["atlasObscura"] = True
    if c.get("freeRankBeforeWeb"):
        r["freeRankBeforeWeb"] = c["freeRankBeforeWeb"]
    if "oneOfAKind" in c:
        r["oneOfAKind"] = c["oneOfAKind"]
    if c.get("titleOriginal"):
        r["nameOriginal"], r["nameBy"] = c["titleOriginal"], c.get("nameBy") or "tags"
    if c.get("grade"):
        r["whyFromModel"] = bool(c.get("whyFromModel"))
    tags = c.get("tags") or {}
    for k in ("cuisine", "brand", "start_date", "opening_hours", "website"):
        if tags.get(k):
            r.setdefault("osm", {})[k] = tags[k]
    return r
