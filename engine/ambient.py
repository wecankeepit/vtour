"""Ambient place labels between stops: every named place the tour passes, for the drone view and the Street View
inset (the owner, 2026-11-22: "yes, let's start and start by leaving out nothing and then go from there").

    python -m engine.ambient <slug> [--request <id>] [--lang en] [--corridor 2000] [--no-spend]

Gathers, within the corridor (about 2 km either side of the Rail), from free sources:
  - Wikipedia geotagged pages, every kind (settlements count here), on English, the viewer's and the region's
    wikis (the languages of the tour's own place names);
  - Wikidata items with coordinates (the query service's `around`), their labels, descriptions, kinds, sitelinks;
  - OpenStreetMap named features from the local Overpass: places, peaks, bays, beaches, capes, islands, castles and
    towers, churches, monasteries, museums, archaeological sites, ruins, viewpoints, monuments and other historic
    features, including ones named only in name:en or int_name;
  - the tour's stop candidates that were not chosen (with the grader's letters where they were graded).
Leaves out the tour's own stops. Merges the same place across sources (Wikidata item, the OSM wikidata/wikipedia
tags, the same name nearby). Names in the viewer's language as the stops get them (OSM name:<lang>, the Wikidata
label, the Wikipedia title, then one batched call to the grader's model under the paid caps, else a
transliteration); a 2-3 sentence Wikipedia extract for the card (translated in one more call when the only article
is in another language); ground heights from Re:Earth; an importance score.

Writes data/ambient/<slug>.json (format vtour-ambient/1, documented in docs/VTOUR-GENERATE.md). worker2's
visibility (data/web/<slug>/ambient-view.json) and the package copy read it; nothing here publishes.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
import time
from pathlib import Path

import numpy as np
import requests

from . import net
from . import placenames as P
from . import tourstops as TS
from .geo import haversine_m

ROOT = Path(__file__).resolve().parents[1]
SHARED = Path(__import__("os").environ.get("JE_SHARED_ROOT") or ROOT)
FORMAT = "vtour-ambient/1"
EXTRACT_CHARS = 300            # the card's extract (worker1)
SAME_KIND_M = 60.0             # a place of the stop's own kind this close is the stop under another name
STOP_NEAR_M = 200.0            # a place this close whose distinctive name words are all the stop's: the stop
CORRIDOR_M = 2000.0
PEAK_RADIUS_M = 15000.0        # summits and named ridges this far from the Rail: the drone sees them from altitude
PEAK_LIFT_MAX_M = 150.0        # a summit more than this above the DEM at the point is someone else's height
PEAK_TYPES = {"Q8502": "mountain", "Q207326": "summit", "Q54050": "hill", "Q740445": "ridge", "Q46831": "mountain range"}
GEO_R = 3000.0                 # GeoSearch and Wikidata circle radius (m) for a 2 km corridor
GEO_LIMIT = 500                # GeoSearch's most pages a circle; a full answer is asked again as smaller circles
GEO_MIN_R = 400.0              # ...down to this radius
OVERTURE_TILE_M = 4000.0       # the corridor asked as tiles this wide (one box over the LA ride saturated at 20,000)
SPARQL = "https://query.wikidata.org/sparql"

# --- kinds ------------------------------------------------------------------------------------------------------

ADMIN_RX = r"(?i)^(δήμος|δημοτική ενότητα|κοινότητα)\b|\bmunicipal(ity| unit)\b"  # an administrative area, not a village
AREA_KINDS = {"settlement", "bay", "island", "beach", "natural_area", "admin"}
KIND_WEIGHT = {"settlement": 0.45, "admin": 0.15, "peak": 0.45, "bay": 0.35, "beach": 0.3, "cape": 0.35,
               "island": 0.4, "castle": 0.55, "tower": 0.4, "church": 0.25, "monastery": 0.45, "museum": 0.45,
               "archaeological_site": 0.5, "ruins": 0.35, "viewpoint": 0.3, "monument": 0.3, "natural": 0.25,
               "natural_area": 0.3, "historic": 0.3, "lighthouse": 0.35, "cave": 0.4, "lodging": 0.05, "place": 0.15}
SETTLEMENT_WEIGHT = {"city": 0.7, "town": 0.6, "village": 0.45, "suburb": 0.3, "hamlet": 0.25, "neighbourhood": 0.2,
                     "isolated_dwelling": 0.12, "locality": 0.12}
DOT_UP_M = {"tower": 10.0, "lighthouse": 15.0, "castle": 10.0, "peak": 0.0}

OSM_SELECT = [
    'nwr["place"~"^(city|town|village|hamlet|suburb|neighbourhood|isolated_dwelling|locality|island|islet)$"]',
    'nwr["natural"~"^(peak|volcano|hill|bay|beach|cape|cliff|cave_entrance|spring|saddle|ridge|valley|gorge|plateau|rock|stone)$"]',
    'nwr["historic"]',
    'nwr["tourism"~"^(museum|viewpoint|attraction|artwork|gallery)$"]',
    'nwr["amenity"="place_of_worship"]',
    'nwr["building"~"^(church|chapel|monastery|cathedral|tower|castle)$"]',
    'nwr["man_made"~"^(tower|lighthouse|windmill|watermill)$"]',
    'nwr["heritage"]',
]


def osm_query(bb: str) -> str:
    named = '[~"^(name|name:en|int_name)$"~"."]'
    return (f"[out:json][timeout:{TS.OVERPASS_TIMEOUT_S}];(" + "".join(f"{s}{named}({bb});" for s in OSM_SELECT)
            + ");out tags center;")


def osm_kind(tags: dict) -> tuple[str, str]:
    """(kind, kindLabel) for an OSM feature."""
    pl, nat, hist = tags.get("place"), tags.get("natural"), tags.get("historic")
    if pl in ("island", "islet"):
        return "island", pl
    if pl:
        return "settlement", pl.replace("_", " ")
    if nat in ("peak", "volcano", "hill"):
        return "peak", nat
    if nat in ("bay", "beach", "cape"):
        return nat, nat
    if nat == "cave_entrance":
        return "cave", "cave"
    if nat in ("valley", "gorge", "ridge", "plateau", "saddle"):
        return "natural_area", nat
    if nat:
        return "natural", nat
    if hist in ("castle", "fort", "citadel", "fortification"):
        return "castle", hist
    if hist in ("tower",) or tags.get("tower:type") == "defensive" or tags.get("building") == "tower" or \
            tags.get("man_made") == "tower":
        return "tower", "tower"
    if tags.get("man_made") == "lighthouse":
        return "lighthouse", "lighthouse"
    if hist == "monastery" or tags.get("building") == "monastery" or tags.get("amenity") == "monastery":
        return "monastery", "monastery"
    if hist in ("archaeological_site",):
        return "archaeological_site", (tags.get("site_type") or "archaeological site").replace("_", " ")
    if hist in ("ruins",):
        return "ruins", "ruins"
    if hist in ("monument", "memorial", "wayside_shrine", "wayside_cross"):
        return "monument", hist.replace("_", " ")
    if tags.get("tourism") == "museum":
        return "museum", "museum"
    if tags.get("tourism") == "viewpoint":
        return "viewpoint", "viewpoint"
    if tags.get("amenity") == "place_of_worship" or tags.get("building") in ("church", "chapel", "cathedral") \
            or hist in ("church", "chapel"):
        return "church", tags.get("building") if tags.get("building") in ("chapel", "cathedral") else "church"
    if hist:
        return "historic", hist.replace("_", " ")
    if tags.get("man_made"):
        return "historic", tags["man_made"].replace("_", " ")
    return "place", (tags.get("tourism") or "place").replace("_", " ")


WD_KIND = [  # (words in an English instance-of label, or the title when an item has none, kind)
    (r"\b(archaeological site|ancient city|acropolis|tholos|sanctuary|temple|temenos|cult|oracular|oracle|"
     r"ancient settlement)\b", "archaeological_site"),
    (r"\b(hotel|suites|resort|guest ?house|villas?|apartments?)\b", "lodging"),
    (r"\b(town ?hall|townhall|city hall|school|post office|police)\b", "historic"),
    (r"\b(bust|monument|memorial|statue)\b", "monument"),
    (r"\b(city|town|village|hamlet|settlement|human settlement|locality|neighbourhood|suburb)\b", "settlement"),
    (r"\b(municipal unit|municipality|community of greece|local community|prefecture|regional unit|district|"
     r"administrative)\b", "admin"),
    (r"\b(mountain range|massif|ridge)\b", "natural_area"),
    (r"\b(mountain|peak|summit|hill|volcano)\b", "peak"),
    (r"\b(bay|gulf|cove|inlet)\b", "bay"), (r"\bbeach\b", "beach"), (r"\b(cape|headland|promontory)\b", "cape"),
    (r"\b(island|islet)\b", "island"), (r"\b(castle|fortress|fort|citadel|fortification)\b", "castle"),
    (r"\b(tower house|tower)\b", "tower"), (r"\blighthouse\b", "lighthouse"),
    (r"\b(monastery|convent|abbey)\b", "monastery"),
    (r"\b(church|chapel|cathedral|basilica|katholikon|place of worship)\b", "church"),
    (r"\bmuseum\b", "museum"), (r"\btomb\b", "archaeological_site"),
    (r"\bruins?\b", "ruins"), (r"\b(viewpoint|lookout)\b", "viewpoint"), (r"\btheat(re|er)\b", "historic"),
    (r"\bcave\b", "cave"), (r"\b(gorge|canyon|valley|ridge|plateau)\b", "natural_area"),
    (r"\b(river|stream|spring|waterfall|lake)\b", "natural"),
]


def wd_kind(labels: list[str]) -> tuple[str, str] | None:
    for lab in labels:
        for rx, kind in WD_KIND:
            if re.search(rx, (lab or "").lower()):
                return kind, lab
    return None


# --- the route ---------------------------------------------------------------------------------------------------

class Rail:
    """The tour's Rail samples: corridor tests and the along-route s (the Rail's own ground metres)."""

    def __init__(self, samples: list[dict]):
        self.lat = np.array([float(x["lat"]) for x in samples])
        self.lon = np.array([float(x["lon"]) for x in samples])
        self.s = np.array([float(x["s"]) for x in samples])
        self.route = TS.Route(TS.simplify_latlon(list(zip(self.lat.tolist(), self.lon.tolist())), 600))

    def place(self, lat: float, lon: float) -> tuple[float, float]:
        """(s of the nearest Rail sample, metres to it)."""
        ky = 111195.0
        kx = ky * math.cos(math.radians(lat))
        d2 = ((self.lat - lat) * ky) ** 2 + ((self.lon - lon) * kx) ** 2
        i = int(np.argmin(d2))
        return float(self.s[i]), haversine_m(lat, lon, float(self.lat[i]), float(self.lon[i]))

    def circles(self, r: float, width: float) -> list[tuple[float, float]]:
        step = 2 * math.sqrt(max(r ** 2 - width ** 2, 1.0)) * 0.95
        n = max(1, math.ceil(self.route.length / step) + 1)
        return [self.route.at(self.route.length * i / max(1, n - 1)) for i in range(n)]


# --- sources -----------------------------------------------------------------------------------------------------

def wiki_api(lang: str) -> str:
    return f"https://{lang}.wikipedia.org/w/api.php"


def wikipedia_pages(rail: Rail, width: float, lang: str) -> list[dict]:
    """Geotagged pages on one wiki inside the corridor: {lang, pageid, title, lat, lon, qid, description, bytes}."""
    pages: dict[int, dict] = {}
    todo = [(lat, lon, GEO_R) for lat, lon in rail.circles(GEO_R, width)]
    while todo:
        lat, lon, r = todo.pop(0)
        d = TS._get_json("tour-wiki", wiki_api(lang), {"action": "query", "list": "geosearch",
                                                         "gscoord": f"{lat:.5f}|{lon:.5f}", "gsradius": int(r),
                                                         "gslimit": GEO_LIMIT, "gsnamespace": 0, "gsprimary": "primary",
                                                         "format": "json"}, max_age_days=30)
        got = (d.get("query") or {}).get("geosearch") or []
        for g in got:
            pages.setdefault(g["pageid"], {"pageid": g["pageid"], "title": g["title"], "lat": g["lat"], "lon": g["lon"]})
        if len(got) >= GEO_LIMIT and r / 2 >= GEO_MIN_R:
            todo.extend(sub_circles(lat, lon, r))  # a full answer (a city): the nearest 500 only, so ask smaller
    inside = [p for p in pages.values() if rail.place(p["lat"], p["lon"])[1] <= width]
    ids = [p["pageid"] for p in inside]
    meta: dict[int, dict] = {}
    for i in range(0, len(ids), 50):
        d = TS._get_json("tour-wiki", wiki_api(lang), {"action": "query", "pageids": "|".join(map(str, ids[i:i + 50])),
                                                         "prop": "pageprops|description|info", "ppprop": "wikibase_item",
                                                         "format": "json", "formatversion": 2}, max_age_days=30)
        for pg in (d.get("query") or {}).get("pages") or []:
            meta[pg["pageid"]] = pg
    out = []
    for p in inside:
        m = meta.get(p["pageid"], {})
        out.append({"lang": lang, **p, "qid": (m.get("pageprops") or {}).get("wikibase_item"),
                    "description": m.get("description") or "", "bytes": int(m.get("length") or 0)})
    return out


def sub_circles(lat: float, lon: float, r: float) -> list[tuple[float, float, float]]:
    """Seven circles of radius r/2 covering a circle of radius r: one at its centre, six round it at r * sqrt(3)/2."""
    ky = 111195.0
    kx = ky * math.cos(math.radians(lat))
    d = r * math.sqrt(3) / 2
    return [(lat, lon, r / 2)] + [(lat + d * math.cos(math.radians(a)) / ky, lon + d * math.sin(math.radians(a)) / kx, r / 2)
                                  for a in range(0, 360, 60)]


def corridor_boxes(rail: Rail, width: float, tile_m: float = OVERTURE_TILE_M) -> list[dict]:
    """The corridor as boxes {west, south, east, north} on a grid tile_m wide: the tiles whose centre lies within
    width plus half the tile's diagonal of the Rail."""
    ky = 111195.0
    kx = ky * max(0.05, math.cos(math.radians(float(rail.lat.mean()))))
    pad_la, pad_lo = width / ky, width / kx
    dla, dlo = tile_m / ky, tile_m / kx
    s0, w0 = float(rail.lat.min() - pad_la), float(rail.lon.min() - pad_lo)
    n_la = max(1, math.ceil((float(rail.lat.max() + pad_la) - s0) / dla))
    n_lo = max(1, math.ceil((float(rail.lon.max() + pad_lo) - w0) / dlo))
    reach = width + tile_m * math.sqrt(2) / 2
    out = []
    for i in range(n_la):
        for j in range(n_lo):
            s, w = s0 + i * dla, w0 + j * dlo
            if rail.place(s + dla / 2, w + dlo / 2)[1] <= reach:
                out.append({"west": w, "south": s, "east": w + dlo, "north": s + dla})
    return out


SPARQL_TRIES = (0, 10, 30)  # seconds before each try: the query service answers 502/503/504 under load (LA, 2026-11-23)


def sparql_retried(q: str, sleep=time.sleep) -> dict:
    """One corridor circle's query, tried again after a server error or a dropped connection (a single 502 lost the
    whole Wikidata source for the LA ride)."""
    for k, wait in enumerate(SPARQL_TRIES):
        if wait:
            sleep(wait)
        try:
            return TS._get_json("tour-wikidata", SPARQL, {"query": q, "format": "json"}, max_age_days=30, timeout=60)
        except (requests.HTTPError, requests.ConnectionError, requests.Timeout) as e:
            code = getattr(getattr(e, "response", None), "status_code", None)
            if k == len(SPARQL_TRIES) - 1 or (code is not None and code < 500 and code != 429):
                raise


def wikidata_items(rail: Rail, width: float) -> dict[str, dict]:
    """{QID: {lat, lon, sitelinks, p31: [QIDs]}} for every item with coordinates inside the corridor."""
    items: dict[str, dict] = {}
    for lat, lon in rail.circles(GEO_R, width):
        q = ("SELECT ?item ?lat ?lon ?sitelinks ?p31 WHERE { SERVICE wikibase:around { ?item wdt:P625 ?loc . "
             f'bd:serviceParam wikibase:center "Point({lon:.5f} {lat:.5f})"^^geo:wktLiteral . '
             f'bd:serviceParam wikibase:radius "{GEO_R / 1000:.1f}" . }} '
             "BIND(geof:latitude(?loc) AS ?lat) BIND(geof:longitude(?loc) AS ?lon) "
             "OPTIONAL { ?item wikibase:sitelinks ?sitelinks } OPTIONAL { ?item wdt:P31 ?p31 } }")
        d = sparql_retried(q)
        for b in (d.get("results") or {}).get("bindings") or []:
            qid = b["item"]["value"].rsplit("/", 1)[-1]
            it = items.setdefault(qid, {"lat": float(b["lat"]["value"]), "lon": float(b["lon"]["value"]),
                                        "sitelinks": int(float((b.get("sitelinks") or {}).get("value") or 0)), "p31": []})
            p31 = (b.get("p31") or {}).get("value", "").rsplit("/", 1)[-1]
            if p31 and p31 not in it["p31"]:
                it["p31"].append(p31)
    return {q: v for q, v in items.items() if rail.place(v["lat"], v["lon"])[1] <= width}


def wikidata_details(qids: list[str], langs: list[str]) -> dict[str, dict]:
    """{QID: {labels: {lang: text}, descriptions: {lang: text}, sitelinks: {wiki: title}, ele: m or None}}."""
    def pick(e):
        claims = e.get("claims", {})
        ele = None
        for c in claims.get("P2044", [])[:1]:
            try:
                ele = float(c["mainsnak"]["datavalue"]["value"]["amount"])
            except (KeyError, TypeError, ValueError):
                ele = None
        return {"labels": {k: v.get("value") for k, v in (e.get("labels") or {}).items()},
                "descriptions": {k: v.get("value") for k, v in (e.get("descriptions") or {}).items()},
                "sitelinks": {k: v.get("title") for k, v in (e.get("sitelinks") or {}).items() if k.endswith("wiki")},
                "ele": ele}
    langs_s = "|".join(dict.fromkeys(langs))
    return TS._wd_lookup(qids, f"ambient-{langs_s}", "labels|descriptions|sitelinks|claims", pick, 30, langs_s)


def osm_features(rail: Rail, width: float) -> list[dict]:
    """Named OSM features inside the corridor (the local Overpass), with their tags."""
    out: dict[str, dict] = {}
    for ch in rail.route.chunks(TS.overpass_chunk_m(rail.route.length)):
        la, lo = [p[0] for p in ch], [p[1] for p in ch]
        dla, dlo = width / 111195.0, width / (111195.0 * max(0.05, math.cos(math.radians(la[0]))))
        bb = f"{min(la) - dla:.6f},{min(lo) - dlo:.6f},{max(la) + dla:.6f},{max(lo) + dlo:.6f}"
        r = requests.post(TS.OVERPASS_LOCAL, data={"data": osm_query(bb)}, timeout=TS.OVERPASS_TIMEOUT_S + 20,
                          headers={"User-Agent": TS.UA})
        r.raise_for_status()
        for e in r.json().get("elements", []):
            lat = e.get("lat") or (e.get("center") or {}).get("lat")
            lon = e.get("lon") or (e.get("center") or {}).get("lon")
            if lat is None:
                continue
            oid = f"osm-{e['type'][0]}{e['id']}"
            if oid not in out and rail.place(lat, lon)[1] <= width:
                out[oid] = {"id": oid, "osm": f"{e['type']}/{e['id']}", "lat": lat, "lon": lon, "tags": e.get("tags") or {}}
    return list(out.values())


def osm_peaks(rail: Rail, radius: float = PEAK_RADIUS_M) -> list[dict]:
    """Named summits and ridges within radius of the Rail (the local Overpass, one box)."""
    pad_la = radius / 111195.0
    pad_lo = radius / (111195.0 * max(0.05, math.cos(math.radians(float(rail.lat.mean())))))
    bb = (f"{rail.lat.min() - pad_la:.5f},{rail.lon.min() - pad_lo:.5f},"
          f"{rail.lat.max() + pad_la:.5f},{rail.lon.max() + pad_lo:.5f}")
    q = (f"[out:json][timeout:{TS.OVERPASS_TIMEOUT_S}];"
         f'nwr["natural"~"^(peak|volcano|ridge)$"][~"^(name|name:en|int_name)$"~"."]({bb});out tags center;')
    r = requests.post(TS.OVERPASS_LOCAL, data={"data": q}, timeout=TS.OVERPASS_TIMEOUT_S + 20, headers={"User-Agent": TS.UA})
    r.raise_for_status()
    out = []
    for e in r.json().get("elements", []):
        lat = e.get("lat") or (e.get("center") or {}).get("lat")
        lon = e.get("lon") or (e.get("center") or {}).get("lon")
        if lat is not None and rail.place(lat, lon)[1] <= radius:
            out.append({"id": f"osm-{e['type'][0]}{e['id']}", "osm": f"{e['type']}/{e['id']}", "lat": lat, "lon": lon,
                        "tags": e.get("tags") or {}})
    return out


def wikidata_peaks(rail: Rail, radius: float = PEAK_RADIUS_M) -> dict[str, dict]:
    """Wikidata mountains, summits, hills, ridges and ranges within radius of the Rail (one query around the
    route's middle)."""
    mid = len(rail.lat) // 2
    c_lat, c_lon = float(rail.lat[mid]), float(rail.lon[mid])
    reach = max(haversine_m(c_lat, c_lon, float(a), float(b)) for a, b in zip(rail.lat[::25], rail.lon[::25])) + radius
    types = " ".join(f"wd:{q}" for q in PEAK_TYPES)
    q = ("SELECT ?item ?lat ?lon ?sitelinks ?t WHERE { SERVICE wikibase:around { ?item wdt:P625 ?loc . "
         f'bd:serviceParam wikibase:center "Point({c_lon:.5f} {c_lat:.5f})"^^geo:wktLiteral . '
         f'bd:serviceParam wikibase:radius "{reach / 1000:.1f}" . }} '
         f"?item wdt:P31 ?t . VALUES ?t {{ {types} }} "
         "BIND(geof:latitude(?loc) AS ?lat) BIND(geof:longitude(?loc) AS ?lon) "
         "OPTIONAL { ?item wikibase:sitelinks ?sitelinks } }")
    d = TS._get_json("tour-wikidata", SPARQL, {"query": q, "format": "json"}, max_age_days=30, timeout=90)
    out: dict[str, dict] = {}
    for b in (d.get("results") or {}).get("bindings") or []:
        qid = b["item"]["value"].rsplit("/", 1)[-1]
        lat, lon = float(b["lat"]["value"]), float(b["lon"]["value"])
        if rail.place(lat, lon)[1] > radius:
            continue
        it = out.setdefault(qid, {"lat": lat, "lon": lon,
                                  "sitelinks": int(float((b.get("sitelinks") or {}).get("value") or 0)), "p31": []})
        t = b["t"]["value"].rsplit("/", 1)[-1]
        if t not in it["p31"]:
            it["p31"].append(t)
    return out


# --- Overture Places (a gap-filler after OSM, Wikipedia and Wikidata; the owner's terms, 2026-11-22) ---------------

OVERTURE_HELPER = ROOT / "tools" / "overture_places.mjs"
OVERTURE_MIN_CONFIDENCE = 0.6
OVERTURE_KINDS = {"beach": ("beach", "beach"), "museum": ("museum", "museum"), "castle": ("castle", "castle"),
                  "historic_site": ("historic", "historic site"), "monument": ("monument", "monument"),
                  "landmark_and_historical_building": ("historic", "landmark"), "landmark": ("historic", "landmark"),
                  "memorial_site": ("monument", "memorial")}
# Meta labels holiday apartments "historic_site": names that say lodging are left out (English and Greek)
LODGING_NAME = re.compile(r"(?i)\b(apartments?|apartamentos?|villas?|suites?|studios?|rooms?|hotels?|resorts?|"
                          r"guest ?houses?|maisonettes?|residences?|bungalows?)\b|διαμερ|βίλ|βιλλ|δωμάτι|δωματι|ενοικιαζ")


def overture_kind(basic: str) -> tuple[str, str] | None:
    """(kind, kindLabel) for the Overture basic categories the owner allowed, None for any other."""
    b = (basic or "").lower()
    if b.endswith("place_of_worship"):  # christian_place_of_worship, and the other religions' too
        return "church", "church" if b.startswith("christian") else "place of worship"
    return OVERTURE_KINDS.get(b)


def overture_places(rail: Rail, width: float, run=None) -> list[dict]:
    """Overture places in the corridor from godseye's global index (tools/overture_places.mjs: node imports godseye's
    reader, read-only), kept to the allowed categories, confidence >= 0.6, no lodging names. run(query) -> the
    helper's JSON (tests). Raises LookupError when the index or the reader is not there (E: is a USB drive)."""
    import subprocess
    # The corridor's tiles, each split in four by the helper while its answer is saturated (2026-11-23: the LA
    # ride's one box of 39 x 52 km held far more than the 20,000 the index gives a box, so which came back was
    # arbitrary). Places are merged by id there.
    q = {"boxes": corridor_boxes(rail, width), "minConfidence": OVERTURE_MIN_CONFIDENCE, "limit": 20000}
    if run is None:
        def run(query):
            r = subprocess.run(["node", str(OVERTURE_HELPER)], input=json.dumps(query), capture_output=True, text=True,
                               encoding="utf-8", timeout=900)
            if r.returncode != 0:
                raise LookupError((r.stderr or "").strip().splitlines()[-1][:200] if r.stderr else f"exit {r.returncode}")
            return json.loads(r.stdout)
    got = run(q)
    overture_places.last = {"boxes": int(got.get("boxes") or 1), "saturated": bool(got.get("saturated"))}
    out = []
    for e in got.get("places") or []:
        kk = overture_kind(e.get("basic") or "")
        name = " ".join(str(e.get("name") or "").split())
        site = re.sub(r"[^a-z0-9]+", " ", str(e.get("website") or "").lower())   # "zervas-apartments.business.site"
        if not kk or not name or LODGING_NAME.search(name) or LODGING_NAME.search(site) or \
                float(e.get("confidence") or 0) < OVERTURE_MIN_CONFIDENCE:
            continue
        lon, lat = e["at"]
        if rail.place(lat, lon)[1] > width:
            continue
        src = (e.get("source") or "").strip()
        out.append({"id": "ov-" + re.sub(r"[^0-9A-Za-z]+", "-", str(e.get("id") or f"{lat}-{lon}")).strip("-"),
                    "name": name, "kind": kk[0], "kindLabel": kk[1], "lat": lat, "lon": lon, "website": e.get("website"),
                    "source": f"Overture ({src.capitalize() if src.islower() else src})" if src else "Overture"})
    return out


# --- merging -----------------------------------------------------------------------------------------------------

def _norm(s: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", P._strip_accents(P.transliterate(s or "")).lower()))


def merge(records: list[dict]) -> list[list[dict]]:
    """Groups of records that are one place: a shared Wikidata item, an OSM wikipedia tag naming a page we have,
    a candidate's own id, or the same name (in any script) close by (1.5 km for areas, 150 m otherwise)."""
    parent = list(range(len(records)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    qids = [{k for k in r.get("keys") or [] if k.startswith("wd:")} for r in records]

    def join(i, j, by_name=False):
        a, b = find(i), find(j)
        if a == b:
            return
        if by_name and qids[a] and qids[b] and not (qids[a] & qids[b]):
            return  # two Wikidata items are two places, whatever their names (Kardamyli the village, Cardamyle the town)
        parent[b] = a
        qids[a] |= qids[b]
    by_key: dict[str, int] = {}
    for i, r in enumerate(records):
        for k in r.get("keys") or []:
            if k in by_key:
                join(by_key[k], i)
            else:
                by_key[k] = i
    # the same name nearby (grid of ~1.5 km cells for speed)
    cells: dict[tuple, list[int]] = {}
    for i, r in enumerate(records):
        cells.setdefault((round(r["lat"] / 0.0135), round(r["lon"] / 0.017)), []).append(i)
    names = [{_norm(n) for n in r.get("names") or [] if _norm(n)} for r in records]
    for (cy, cx), idx in cells.items():
        near = [j for dy in (-1, 0, 1) for dx in (-1, 0, 1) for j in cells.get((cy + dy, cx + dx), [])]
        for i in idx:
            for j in near:
                if j <= i or find(i) == find(j) or not (names[i] & names[j]):
                    continue
                area = records[i].get("kind") in AREA_KINDS or records[j].get("kind") in AREA_KINDS
                if haversine_m(records[i]["lat"], records[i]["lon"], records[j]["lat"], records[j]["lon"]) <= \
                        (1500.0 if area else 150.0):
                    join(i, j, by_name=True)
    groups: dict[int, list[dict]] = {}
    for i, r in enumerate(records):
        groups.setdefault(find(i), []).append(r)
    return list(groups.values())


# --- the build ---------------------------------------------------------------------------------------------------

def importance(kind: str, kind_label: str, wiki: dict | None, en_wiki: bool, bytes_: int, sitelinks: int,
               grades: str | None) -> float:
    """0..1: the kind (settlements by size), a Wikipedia article (+0.1, +0.05 more in English), its length
    (up to +0.1), Wikidata sitelinks (up to +0.2) and the grader's letters where the place was a graded candidate
    (A +0.2 ... D +0.05)."""
    k = SETTLEMENT_WEIGHT.get(kind_label, KIND_WEIGHT["settlement"]) if kind == "settlement" else KIND_WEIGHT.get(kind, 0.15)
    w = (0.1 + (0.05 if en_wiki else 0.0)) if wiki else 0.0
    ln = min(0.1, max(0.0, (math.log10(bytes_) - 3) / 2 * 0.1)) if bytes_ > 1000 else 0.0
    sl = min(0.2, 0.04 * math.log2(1 + sitelinks)) if sitelinks else 0.0
    g = 0.0
    if grades:
        best = min((c for c in grades if c in "ABCDF"), default=None)
        g = {"A": 0.2, "B": 0.15, "C": 0.1, "D": 0.05}.get(best, 0.0)
    return round(max(0.0, min(1.0, k + w + ln + sl + g)), 3)


def extracts(lang: str, titles: list[str]) -> dict[str, str]:
    """{title: 2-3 sentence plain introduction} (the free extracts API, 20 a request)."""
    out = {}
    for i in range(0, len(titles), 20):
        d = TS._get_json("tour-wiki", wiki_api(lang), {"action": "query", "prop": "extracts", "exintro": 1,
                                                         "explaintext": 1, "exsentences": 3, "exlimit": 20,
                                                         "redirects": 1, "titles": "|".join(titles[i:i + 20]),
                                                         "format": "json", "formatversion": 2}, max_age_days=30)
        back = {x["to"]: x["from"] for x in ((d.get("query") or {}).get("redirects") or [])
                + ((d.get("query") or {}).get("normalized") or [])}
        for pg in (d.get("query") or {}).get("pages") or []:
            if pg.get("extract"):
                out[back.get(pg["title"], pg["title"])] = TS.sentences(pg["extract"], 3, EXTRACT_CHARS)
    return out


def translate_texts(texts: list[str], lang: str, spend, api=None) -> dict[str, str]:
    """{text: the text in the viewer's language}, one call to the grader's model under the caps."""
    from .graderank import CHARS_PER_TOKEN, Gemini, usd
    if not texts:
        return {}
    api = api or Gemini(model=spend.model)
    ln = P.lang_name(lang)
    prompt = (f"Translate each numbered text into {ln}. They describe places along a tour. Keep names, numbers and "
              "units; translate everything else naturally, with nothing added or left out. Return "
              '{"texts":[{"i":0,"text":"..."}]}, one entry per number.\n\n'
              + "\n".join(f"{i}: {t}" for i, t in enumerate(texts)))
    spend.check(usd(int(len(prompt) / CHARS_PER_TOKEN) + 50, int(len(prompt) / CHARS_PER_TOKEN) + 100, spend.model),
                "the place texts")
    text, tin, tout = api.ask(prompt, schema=TS.TEXTS_SCHEMA, max_out=16000)
    spend.add(tin, tout)
    got = {int(e["i"]): " ".join(str(e.get("text") or "").split())
           for e in (json.loads(text).get("texts") or []) if isinstance(e, dict) and "i" in e}
    return {t: got[i] for i, t in enumerate(texts) if got.get(i) and P.in_script(got[i], lang)}


def build(slug: str, data: Path, rid: str | None = None, lang: str = "en", width: float = CORRIDOR_M,
          no_spend: bool = False, sources=None, spend=None, log=print) -> dict:
    """The ambient file's content for a packaged tour. sources (tests): {"wikipedia": fn(rail, width, lang),
    "wikidata": fn(rail, width), "details": fn(qids, langs), "osm": fn(rail, width), "extracts": fn(lang, titles),
    "heights": fn(points), "names": fn(places, lang), "texts": fn(texts, lang)}."""
    src = sources or {}
    pkg = json.loads((Path(data) / "packages" / f"{slug}-streetview" / "package.json").read_text(encoding="utf-8"))
    rail = Rail(pkg["rail"]["samples"])
    stops = pkg["rail"].get("stops") or []
    stop_ids = {s.get("id") for s in stops}
    lang = P.norm_lang(lang)
    langs = list(dict.fromkeys(["en", lang] + [P.norm_lang(s.get("titleLang")) for s in stops if s.get("titleLang")]))
    notes: list[str] = []
    t0 = time.time()

    # 1. gather
    wp: list[dict] = []
    for lg in langs:
        try:
            got = (src.get("wikipedia") or wikipedia_pages)(rail, width, lg)
            wp += got
            notes.append(f"Wikipedia ({lg}): {len(got)} pages")
        except Exception as e:  # noqa: BLE001 — a wiki down leaves the others
            notes.append(f"Wikipedia ({lg}) failed: {type(e).__name__}: {str(e)[:120]}")
    try:
        wd = (src.get("wikidata") or wikidata_items)(rail, width)
        notes.append(f"Wikidata: {len(wd)} items")
    except Exception as e:  # noqa: BLE001
        wd = {}
        notes.append(f"Wikidata failed: {type(e).__name__}: {str(e)[:120]}")
    try:
        osm = (src.get("osm") or osm_features)(rail, width)
        notes.append(f"OpenStreetMap: {len(osm)} named features")
    except Exception as e:  # noqa: BLE001
        osm = []
        notes.append(f"OpenStreetMap failed: {type(e).__name__}: {str(e)[:120]}")
    try:  # the mountains the drone sees from altitude, beyond the corridor
        known = {o["id"] for o in osm}
        far = [o for o in (src.get("osm_peaks") or osm_peaks)(rail, max(width, PEAK_RADIUS_M)) if o["id"] not in known]
        osm += far
        wdp = (src.get("wikidata_peaks") or wikidata_peaks)(rail, max(width, PEAK_RADIUS_M))
        new = {q: v for q, v in wdp.items() if q not in wd}
        wd.update(new)
        notes.append(f"peaks and ridges within {max(width, PEAK_RADIUS_M) / 1000:.0f} km: {len(far)} from OpenStreetMap, "
                     f"{len(new)} from Wikidata")
    except Exception as e:  # noqa: BLE001
        notes.append(f"peaks failed: {type(e).__name__}: {str(e)[:120]}")
    try:
        ov = (src.get("overture") or overture_places)(rail, width)
        notes.append(f"Overture places (beaches, places of worship, museums, castles, historic sites; confidence >= "
                     f"{OVERTURE_MIN_CONFIDENCE}): {len(ov)}"
                     + (" (a tile still full at its smallest: its most confident kept)"
                        if (getattr(overture_places, "last", None) or {}).get("saturated") else ""))
    except Exception as e:  # noqa: BLE001 — never fails the build (the index lives on a USB drive)
        ov = []
        notes.append(f"Overture skipped: {str(e)[:160]}")
    cands = []
    if rid:
        cf = Path(data) / "tourd" / rid / "candidates.json"
        if cf.exists():
            cands = [c for c in json.loads(cf.read_text(encoding="utf-8")).get("candidates") or []
                     if c.get("id") not in stop_ids and not c.get("selected")]
    notes.append(f"stop candidates not chosen: {len(cands)}")
    qids = sorted(set(wd) | {p["qid"] for p in wp if p.get("qid")} | {o["tags"]["wikidata"] for o in osm
                                                                         if re.match(r"^Q\d+$", o["tags"].get("wikidata") or "")})
    det = (src.get("details") or wikidata_details)(qids, langs) if qids else {}
    p31_ids = sorted({x for v in wd.values() for x in v["p31"]})
    p31 = (src.get("p31") or (lambda ids: TS._wd_lookup(ids, "label", "labels",
                                                        lambda e: (e.get("labels", {}).get("en") or {}).get("value", ""),
                                                        180)))(p31_ids) if p31_ids else {}

    # 2. records
    records: list[dict] = []
    for o in osm:
        t = o["tags"]
        kind, kl = osm_kind(t)
        keys = [o["id"]]
        if re.match(r"^Q\d+$", t.get("wikidata") or ""):
            keys.append("wd:" + t["wikidata"])
        if ":" in (t.get("wikipedia") or ""):
            wl, wt = t["wikipedia"].split(":", 1)
            keys.append(f"wp:{wl}:{wt.replace('_', ' ')}")
        names = [v for k, v in t.items() if k in ("name", "int_name", "alt_name", "old_name") or re.match(r"^name:[a-z]{2,3}$", k)]
        records.append({"src": "OpenStreetMap", "keys": keys, "lat": o["lat"], "lon": o["lon"], "kind": kind,
                        "kindLabel": kl, "names": names, "osm": o["osm"], "tags": t, "id": o["id"]})
    for p in wp:
        keys = [f"wp:{p['lang']}:{p['title']}", f"wpid:{p['lang']}:{p['pageid']}"]
        if p.get("qid"):
            keys.append("wd:" + p["qid"])
        records.append({"src": f"Wikipedia ({p['lang']})", "keys": keys, "lat": p["lat"], "lon": p["lon"],
                        "kind": None, "names": [re.sub(r"\s*\([^)]*\)$", "", p["title"])], "wiki": p,
                        "id": f"wp-{p['lang']}-{p['pageid']}"})
    for q, v in wd.items():
        labs = [p31.get(x) for x in v["p31"] if p31.get(x)]
        kk = wd_kind(labs)
        d = det.get(q) or {}
        records.append({"src": "Wikidata", "keys": ["wd:" + q], "lat": v["lat"], "lon": v["lon"],
                        "kind": kk[0] if kk else None, "kindLabel": kk[1] if kk else (labs[0] if labs else None),
                        "names": [x for x in (d.get("labels") or {}).values() if x], "qid": q,
                        "sitelinks": v["sitelinks"], "id": f"wd-{q}"})
    for o in ov:
        records.append({"src": o["source"], "keys": [o["id"]], "lat": o["lat"], "lon": o["lon"], "kind": o["kind"],
                        "kindLabel": o["kindLabel"], "names": [o["name"]], "id": o["id"], "website": o.get("website")})
    for c in cands:
        keys = [c["id"]]
        m = re.match(r"^wp-(\d+)$", c["id"])
        if m:
            keys.append(f"wpid:en:{m.group(1)}")
        records.append({"src": "stop candidate", "keys": keys, "lat": c["lat"], "lon": c["lon"], "kind": None,
                        "kindLabel": c.get("kind"), "names": [x for x in (c.get("title"), c.get("titleOriginal")) if x],
                        "cand": c, "id": c["id"]})
    for st in stops:  # each stop as a record: whatever merges with it is the stop's, not an ambient label
        keys = [st["id"]]
        m = re.match(r"^wp-(\d+)$", st.get("id") or "")
        if m:
            keys.append(f"wpid:en:{m.group(1)}")
        records.append({"src": "stop", "keys": keys, "lat": st["lat"], "lon": st["lon"], "kind": None,
                        "names": [x for x in (st.get("title"), st.get("titleOriginal")) if x], "id": st["id"]})
    for r in records:
        r["isStop"] = r["src"] == "stop" or r["id"] in stop_ids or any(k in stop_ids for k in r["keys"])
    groups = merge(records)

    # 3. one place per group
    places = []
    stop_words = [(st, set().union(*[name_words(n) for n in (st.get("title"), st.get("titleOriginal")) if n]))
                  for st in stops]
    for g in groups:
        if any(r["isStop"] for r in g):
            continue
        words = [name_words(n) for r in g for n in r.get("names") or []]
        if any(w and w <= sw and any(haversine_m(r["lat"], r["lon"], st["lat"], st["lon"]) <= STOP_NEAR_M for r in g)
               for st, sw in stop_words for w in words):
            continue  # "Leigh Fermor House" beside the stop "Patrick Leigh Fermor House Benaki Museum"
        kinds = {r.get("kind") for r in g} | {(r.get("tags") and osm_kind(r["tags"])[0]) for r in g}
        all_words = set().union(*words) if words else set()
        if any(any(haversine_m(r["lat"], r["lon"], st["lat"], st["lon"]) <= SAME_KIND_M for r in g) and
               ((st.get("kind") and _stop_kind(st["kind"]) in kinds) or (all_words & sw)) for st, sw in stop_words):
            # "Castle of Beaufort" 13 m from the stop "Leuktron Castle" (the same castle, its Frankish name); the
            # "Museum of the fortified complex of Troupakis - Mourtzinos" 9 m from the stop "Mourtzinos Tower"
            continue  # "Castle of Beaufort", 13 m from the stop "Leuktron Castle": the same castle, its Frankish name
        osm_r = next((r for r in g if r["src"] == "OpenStreetMap"), None)
        wd_r = next((r for r in g if r["src"] == "Wikidata"), None)
        wp_rs = [r for r in g if r["src"].startswith("Wikipedia")]
        cand_r = next((r for r in g if r["src"] == "stop candidate"), None)
        ov_r = next((r for r in g if r["src"].startswith("Overture")), None)
        qid = (wd_r or {}).get("qid") or next((r["wiki"]["qid"] for r in wp_rs if r["wiki"].get("qid")), None) or \
            next((k[3:] for r in g for k in r["keys"] if k.startswith("wd:")), None)
        d = det.get(qid) or {}
        pos = osm_r or wd_r or (wp_rs[0] if wp_rs else None) or cand_r or ov_r
        kind, kl = next(((r["kind"], r.get("kindLabel")) for r in (osm_r, wd_r, ov_r) if r and r.get("kind")),
                        (None, None))
        if any(re.search(ADMIN_RX, n) for r in g for n in r.get("names") or []):
            kind, kl = "admin", kl if kind == "admin" else "municipality"
        if not kind:
            kk = wd_kind([n for r in g for n in r.get("names") or []] + [(cand_r or {}).get("kindLabel") or ""])
            kind, kl = kk if kk else ("place", (cand_r or {}).get("kindLabel") or "place")
        tags = (osm_r or {}).get("tags") or {}
        original = tags.get("name") or tags.get("int_name") or tags.get(f"name:{langs[-1]}") or tags.get("name:en") or next((d["labels"].get(x) for x in langs[::-1] if (d.get("labels") or {}).get(x)), None) \
            or (cand_r or {}).get("cand", {}).get("titleOriginal") or (cand_r or {}).get("cand", {}).get("title") \
            or (re.sub(r"\s*\([^)]*\)$", "", wp_rs[0]["wiki"]["title"]) if wp_rs else None) \
            or (ov_r["names"][0] if ov_r else None)
        if not original:
            continue
        sitelinks = (wd_r or {}).get("sitelinks") or len(d.get("sitelinks") or {})
        wiki_by_lang = {r["wiki"]["lang"]: r["wiki"] for r in wp_rs}
        for w, t in (d.get("sitelinks") or {}).items():  # articles the geosearch did not find (no coordinates there)
            lg = w[:-4]
            if lg in langs and lg not in wiki_by_lang and re.match(r"^[a-z]{2,3}$", lg):
                wiki_by_lang[lg] = {"lang": lg, "title": t, "pageid": None, "bytes": 0}
        s, off = rail.place(pos["lat"], pos["lon"])
        places.append({"id": f"wd-{qid}" if qid else pos["id"], "kind": kind, "kindLabel": kl or kind,
                       "original": original, "tags": tags, "qid": qid, "d": d, "wikis": wiki_by_lang,
                       "lat": round(float(pos["lat"]), 7), "lon": round(float(pos["lon"]), 7), "s": round(s, 1),
                       "offRouteM": round(off, 1), "sitelinks": sitelinks, "osm": (osm_r or {}).get("osm"),
                       "sources": sorted({r["src"] for r in g}), "cand": (cand_r or {}).get("cand"),
                       "website": next((r["website"] for r in g if r.get("website")), None),
                       "ele": _num(tags.get("ele")) if pos is osm_r else d.get("ele") if pos is wd_r else None})

    # 4. names in the viewer's language
    for p in places:
        t, by = None, None
        n = P.from_tags({"name": p["original"], **p["tags"]}, lang)
        loose = []
        if n and n != p["original"]:
            if loose_transliteration(n, p["original"]):
                loose.append(n)  # OSM's own "Agios Sophia" for Αγία Σοφία: the model names it properly
            else:
                t, by = n, "OSM"
        wd_label = (p["d"].get("labels") or {}).get(lang)
        if not t and wd_label and P.in_script(wd_label, lang) and not P.needs_translation(p["original"], lang):
            t, by = wd_label, "Wikidata"
        # for an other-script original, Wikidata's own English label is often a loose transliteration ("Agios
        # Sophia" for Αγία Σοφία, "Meropi Dytikis Manis Messinias"): the model names it, the label is the fallback
        p["_wdLabel"] = (loose + [wd_label if wd_label and P.in_script(wd_label, lang) else None])[0]
        if not t and lang in p["wikis"] and not loose_transliteration(p["wikis"][lang]["title"], p["original"]):
            t, by = re.sub(r"\s*\([^)]*\)$", "", p["wikis"][lang]["title"]), "Wikipedia"
        if not t and p["cand"] and not P.needs_translation(p["cand"].get("title") or "", lang):
            t, by = p["cand"]["title"], "candidate"
        if not t and not P.needs_translation(p["original"], lang):
            t, by = p["original"], "original"
        p["title"], p["titleBy"] = t, by
    need = [p for p in places if not p["title"]]
    if need and not no_spend:
        try:
            if spend is None:
                from .graderank import Spend as _S
                spend = _S()
            fn = src.get("names") or (lambda pl, lg: __import__("engine.relang", fromlist=["x"]).model_names(pl, [], lg, spend=spend)[0])
            got = fn([{"id": p["id"], "title": p["original"], "kind": p["kindLabel"], "blurb": ""} for p in need], lang)
            for p in need:
                if got.get(p["id"]):
                    p["title"], p["titleBy"] = without_kind(got[p["id"]], p["kindLabel"]), "model"
        except Exception as e:  # noqa: BLE001 — a cap or the model down: transliterations
            notes.append(f"names by the model failed: {type(e).__name__}: {str(e)[:120]}")
    for p in places:
        if not p["title"] and p.get("_wdLabel"):
            p["title"], p["titleBy"] = p["_wdLabel"], "Wikidata"
        if not p["title"]:
            p["title"], p["titleBy"] = P.fallback_name(p["original"], lang) or p["original"], "transliteration"
        p["title"] = plain_title(p["title"], p["original"])
        p["original"] = plain_title(p["original"], "")

    # 5. the card: description and a Wikipedia extract in the viewer's language
    by_lang: dict[str, list[str]] = {}
    for p in places:
        w = p["wikis"].get(lang) or next((p["wikis"][x] for x in langs if x in p["wikis"]), None)
        p["wiki"] = w
        if w:
            by_lang.setdefault(w["lang"], []).append(w["title"])
    ex: dict[tuple, str] = {}
    for lg, titles in by_lang.items():
        got = (src.get("extracts") or extracts)(lg, sorted(set(titles)))
        ex.update({(lg, t): v for t, v in got.items()})
    to_translate = []
    for p in places:
        desc = (p["d"].get("descriptions") or {}).get(lang) or p["tags"].get(f"description:{lang}") or None
        if not desc:
            other = next(((p["d"].get("descriptions") or {}).get(x) for x in langs if (p["d"].get("descriptions") or {}).get(x)),
                         None) or p["tags"].get("description")
            if other and not P.needs_translation(other, lang) and lang == "en" and other.isascii():
                desc = other
            elif other:
                to_translate.append(other)
                p["_desc"] = other
        p["description"] = desc
        w = p["wiki"]
        p["extract"] = ex.get((w["lang"], w["title"])) if w else None
        if p["extract"] and w["lang"] != lang:
            to_translate.append(p["extract"])
    tr = {}
    if to_translate and not no_spend:
        try:
            if spend is None:
                from .graderank import Spend as _S
                spend = _S()
            tr = (src.get("texts") or (lambda tx, lg: translate_texts(tx, lg, spend)))(sorted(set(to_translate)), lang)
        except Exception as e:  # noqa: BLE001
            notes.append(f"texts by the model failed: {type(e).__name__}: {str(e)[:120]}")
    for p in places:
        if p.get("_desc"):
            p["description"] = tr.get(p["_desc"])
        if p["extract"] and p["wiki"]["lang"] != lang:
            p["extract"] = tr.get(p["extract"])  # never shown in another language
        if p["extract"] and len(p["extract"]) > EXTRACT_CHARS:
            p["extract"] = p["extract"][:EXTRACT_CHARS - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"

    # 6. heights
    hs = (src.get("heights") or __import__("engine.terrain", fromlist=["x"]).heights)([(p["lat"], p["lon"]) for p in places])
    out_places = []
    for p, h in zip(places, hs):
        w = p["wiki"]
        rec = {"id": p["id"], "kind": p["kind"], "kindLabel": p["kindLabel"], "title": p["title"][:160],
               **({"titleOriginal": p["original"][:160], "titleLang": P.guess_lang(p["original"]) or (w or {}).get("lang")}
                  if p["original"] != p["title"] else {}),
               "lat": p["lat"], "lon": p["lon"],
               "groundM": round(h["elevation"], 1) if h else None, "groundEllM": round(h["ellipsoid"], 1) if h else None,
               "s": p["s"], "offRouteM": p["offRouteM"],
               "description": (p["description"] or None) and p["description"][:200],
               "wikipedia": ({"lang": lang if p["extract"] else w["lang"], "title": w["title"],
                              "url": f"https://{w['lang']}.wikipedia.org/wiki/" + w["title"].replace(" ", "_"),
                              "extract": p["extract"],
                              "machineTranslated": bool(p["extract"]) and w["lang"] != lang} if w else None),
               "wikidata": p["qid"], "sitelinks": p["sitelinks"], "osm": p["osm"], "sources": p["sources"],
               "importance": importance(p["kind"], p["kindLabel"], w, "en" in p["wikis"], int((w or {}).get("bytes") or 0),
                                        p["sitelinks"], (p["cand"] or {}).get("grades"))}
        if p.get("website"):
            rec["website"] = p["website"]
        if rec["wikipedia"]:
            rec["wikipedia"]["lang"] = w["lang"]  # the article's own language; the extract is the viewer's
        if p["kind"] in AREA_KINDS:
            rec["area"] = True
        if p["kind"] in DOT_UP_M:
            up = DOT_UP_M[p["kind"]]
            if p["kind"] == "peak" and p["ele"] is not None and h:
                up = max(0.0, round(float(p["ele"]) - h["elevation"], 1))  # the summit above a smoothed terrain
                if up > PEAK_LIFT_MAX_M:  # not this point's summit (a range's height on a label node): no lift
                    up = 0.0
            rec["dotUpM"] = up
        out_places.append(rec)
    out_places.sort(key=lambda r: (-r["importance"], len(r["title"]), r["s"]))
    out_places, n_junk, n_junk_gone = junk_doubles(out_places)
    if n_junk or n_junk_gone:
        notes.append(f'"X - X" names: {n_junk} folded into their settlement, {n_junk_gone} left out')
    out_places, n_collapsed = collapse(out_places)
    if n_collapsed:
        notes.append(f"{n_collapsed} places on the same spot folded into another (alsoHere)")
    # A beach only Overture knows stays (Gnospi Seaside Beach is real): worker2's coastline rule places it when its
    # point is within 60 m of the coast and leaves it unlabelled otherwise (Meta's Kaminia and Katafigio points lie
    # 200-250 m inland). One near an OSM beach of a close name folded into it above (500 m).
    return {"format": FORMAT, "slug": slug, "lang": lang, "createdAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "corridorM": width,
            "heightDatum": {"groundM": "Re:Earth, metres above the geoid (as the Rail's groundM)",
                            "groundEllM": "WGS84 ellipsoid (as the Rail's groundEllM: Cesium, 3D Tiles)"},
            "importance": importance.__doc__.split("\n")[0] + " " + " ".join(importance.__doc__.split("\n")[1:]).strip(),
            "notes": notes + [f"{len(out_places)} places in {time.time() - t0:.0f} s"],
            "places": out_places}


def _stop_kind(kind: str) -> str | None:
    """A stop's kind word (OSM or Wikidata, "castle", "tower house") as one of ours."""
    k = wd_kind([kind or ""])
    return k[0] if k else None


DESCRIPTOR_KINDS = {"village", "town", "city", "hamlet", "suburb", "neighbourhood", "locality", "human settlement",
                    "settlement", "mountain", "peak", "summit", "hill", "ancient city", "municipality", "municipal unit",
                    "isolated dwelling", "historic site", "church building", "eastern orthodox church building",
                    "landmark", "place of worship", "christian place of worship", "historic", "building"}


COLLAPSE_M = 30.0              # places this close that share a distinctive name word are one label (worker2's eye check)
SAME_NAME_KIND_M = 300.0
SAME_POINT_M = 2.0
BEACH_FOLD_M = 500.0           # an Overture beach point 200-250 m inland folds into the OSM beach of its name
OLD_TOWN_M = 1000.0            # "Kardamyli Old Town" (Overture) and "Old Kardamyli" (OSM) are 901 m apart
OLD_WORDS = {"old", "palia", "palaia", "palea", "ano"}
NATURAL_KINDS = {"beach", "bay", "cape", "island", "natural", "natural_area", "cave", "peak"}
KIN_FOLD_KINDS = {"beach", "bay", "cape", "island", "natural", "natural_area", "cave", "peak", "castle", "museum",
                  "archaeological_site", "historic"}   # not churches: two Agios Nikolaos 250 m apart are two churches             # one point under several items (a dataset's town-centre coordinate): one label
COLLAPSE_KIND_WORDS = {"bust", "statue", "memorial", "monument", "church", "chapel", "temple", "sanctuary", "cult",
                       "temenos", "monastery", "moni", "agios", "agia", "agioi", "aghios", "aghia", "ayios", "saint",
                       "holy", "ruins", "beach", "bay", "tower", "castle", "mountain", "peak", "hill", "acropolis",
                       # the same words in Greek, transliterated: Παραλία Ελιές and Παραλία Ριτσά share only "beach"
                       "paralia", "ormos", "akrotirio", "nisi", "nisida", "naos", "ekklisia", "pyrgos", "kastro",
                       "spilaio", "oros", "vouno", "faraggi", "farangi", "limani", "ieros", "iera", "agiou", "agias",
                       "agion", "profitis", "moni", "mnimeio", "mouseio", "gorge"}       # the same name and kind this close: one place mapped twice ("Old Kardamyli")


def _spelling(w: str) -> str:
    """A word's spelling with the usual transliteration variants evened out: ph/f, y/i, ch/kh/h, doubled letters
    ("delphinia" / "delfinia")."""
    w = w.replace("ph", "f").replace("kh", "h").replace("ch", "h").replace("ei", "i").replace("y", "i")
    return re.sub(r"(.)\1", r"\1", w)


def same_word(a: str, b: str) -> bool:
    """The same name word, allowing transliteration variants and a changed ending (Spyridon / Spyridonas)."""
    if a == b or P._close(a, b):
        return True
    x, y = _spelling(a), _spelling(b)
    return x == y or P._close(x, y)


def old_town(p: dict) -> bool:
    """An "old town" name: Old Kardamyli, Kardamyli Old Town, Καρδαμυλη Παλιά Πόλη."""
    ws = set(_norm(p["title"]).split()) | set(_norm(p.get("titleOriginal") or "").split())
    return bool(ws & OLD_WORDS)


def town_names(p: dict) -> set[str]:
    return (name_words(p["title"]) | name_words(p.get("titleOriginal") or "")) - OLD_WORDS - {"town", "poli", "polis"}


def doubled_name(title: str, original: str | None = None) -> str | None:
    """X for a junk name "X - X" (Overture's "Kardamyli Mani - Kardamyli Mani", "Καρδαμύλη Μάνη - Kardamyli Mani"),
    else None."""
    for t in (original, title):
        parts = [x.strip() for x in re.split(r"\s+[-–—]\s+", t or "")]
        if len(parts) == 2 and parts[0] and _norm(parts[0]) == _norm(parts[1]):
            return parts[1]
    return None


def junk_doubles(places: list[dict]) -> tuple[list[dict], int, int]:
    """Places named "X - X": folded into the settlement whose name X carries, within 2 km (alsoHere), else
    dropped. Returns (places, folded, dropped)."""
    keep, folded, dropped = [], 0, 0
    towns = [p for p in places if p["kind"] in ("settlement", "admin")]
    for p in places:
        x = doubled_name(p["title"], p.get("titleOriginal"))
        if not x:
            keep.append(p)
            continue
        words = set(_norm(x).split())
        host = min((t for t in towns if words & set(_norm(t.get("titleOriginal") or t["title"]).split() + _norm(t["title"]).split())
                    and haversine_m(p["lat"], p["lon"], t["lat"], t["lon"]) <= 2000),
                   key=lambda t: haversine_m(p["lat"], p["lon"], t["lat"], t["lon"]), default=None)
        if host is not None:
            host.setdefault("alsoHere", []).append({"id": p["id"], "title": p["title"], "kind": p["kind"]})
            host["sources"] = sorted(set(host["sources"]) | set(p["sources"]))
            folded += 1
        else:
            dropped += 1
    return keep, folded, dropped


def collapse(places: list[dict]) -> tuple[list[dict], int]:
    """Fold places that would stack into one label: within COLLAPSE_M and sharing a distinctive name word (close
    spellings too: Spyridon / Spyridonas), not counting the names of the settlements in the file (a square's busts
    and memorials all say "Kardamyli"); or the same name and kind within SAME_NAME_KIND_M. The most important stays
    (places come sorted by importance); the others are listed in its `alsoHere` [{id, title, kind}], their sources
    added, and their article or description used when it has none."""
    towns = set()
    for p in places:
        if p["kind"] in ("settlement", "admin"):
            towns |= name_words(p["title"]) | name_words(p.get("titleOriginal") or "")

    def own(p):  # the words that name this place itself: no kind word, no town (close spellings too: Kardamyle)
        ws = (name_words(p["title"]) | name_words(p.get("titleOriginal") or "")) - COLLAPSE_KIND_WORDS
        return {w for w in ws if not any(w == t or P._close(w, t) for t in towns)}
    words = [own(p) for p in places]
    # For two natural places of the same kind the town's name counts (Kalamitsi Beach, "Kalamitsi Beach West Mani" 24 m
    # away: Kalamitsi is also a village); for built kinds it does not (the Temple of Apollo and the Sanctuary of Athena
    # "at Kardamyle", 20 m apart, are two sites)
    kin_words = [(name_words(p["title"]) | name_words(p.get("titleOriginal") or "")) - COLLAPSE_KIND_WORDS
                 if p["kind"] in NATURAL_KINDS else words[i] for i, p in enumerate(places)]
    kept: list[int] = []
    n = 0
    for i, p in enumerate(places):
        host = None
        for k in kept:
            q = places[k]
            d = haversine_m(p["lat"], p["lon"], q["lat"], q["lon"])
            same = _norm(p["title"]) == _norm(q["title"]) and (d <= COLLAPSE_M or (d <= SAME_NAME_KIND_M and p["kind"] == q["kind"]))
            close_words = any(a == b or P._close(a, b) for a in words[i] for b in words[k])
            shared = d <= COLLAPSE_M and close_words
            # Overture's cross-language copies: Foneas beach, Παραλία Φονέα, Φονεας Καρδαμυλης, 100-300 m apart
            reach = BEACH_FOLD_M if p["kind"] == "beach" else SAME_NAME_KIND_M
            kin = d <= reach and p["kind"] == q["kind"] and p["kind"] in KIN_FOLD_KINDS and \
                any(same_word(a, b) for a in kin_words[i] for b in kin_words[k])
            old = d <= OLD_TOWN_M and old_town(p) and old_town(q) and \
                any(same_word(a, b) for a in town_names(p) for b in town_names(q))
            if same or shared or kin or old or d < SAME_POINT_M:
                host = q
                break
        if host is None:
            kept.append(i)
            continue
        n += 1
        host.setdefault("alsoHere", []).append({"id": p["id"], "title": p["title"], "kind": p["kind"]})
        host["sources"] = sorted(set(host["sources"]) | set(p["sources"]))
        if not host.get("osm") and p.get("osm"):
            # the mapped geometry wins over a Wikidata or Overture point (worker2 places beaches by OSM's coastline)
            host["osm"], host["lat"], host["lon"] = p["osm"], p["lat"], p["lon"]
            for k in ("s", "offRouteM", "groundM", "groundEllM"):
                if k in p:
                    host[k] = p[k]
        if not host.get("wikipedia") and p.get("wikipedia"):
            host["wikipedia"] = p["wikipedia"]
        if not host.get("description") and p.get("description"):
            host["description"] = p["description"]
    return [places[k] for k in kept], n


def without_kind(title: str, kind_label: str | None) -> str:
    """A model's name without the kind word it was given as context ("Agia Sofia Village" -> "Agia Sofia",
    "Taygetus Peak" -> "Taygetus"): the card shows kindLabel under the title."""
    k = (kind_label or "").strip()
    for d in sorted({k.lower(), "historic site", "church building", "building"} & DESCRIPTOR_KINDS, key=len, reverse=True):
        # "Foneas Beach", "Stoupa Bay": not in DESCRIPTOR_KINDS, the kind word is part of the name
        if d in DESCRIPTOR_KINDS and title.lower().endswith(" " + d) and len(title) > len(d) + 2:
            return title[: -len(d)].rstrip(" ,-")
    return title


def loose_transliteration(name: str, original: str) -> bool:
    """An English name that only respells the original's transliteration, word for word, not quite right
    ("Agios Sophia" for Αγία Σοφία, whose transliteration is "Agia Sofia"): each word close to the same word of
    the transliteration, not all of them equal. An exact transliteration ("Kalyves") or a translation ("Meropi
    Island") is not one."""
    import difflib
    if not name or not original or not (P.scripts(original) - {"LATIN"}):
        return False
    a, b = P._letters(name).split(), P._letters(P.transliterate(original)).split()
    if not a or len(a) != len(b) or a == b:
        return False
    return all(x == y or difflib.SequenceMatcher(None, x, y).ratio() >= 0.6 for x, y in zip(a, b))


def name_words(name: str) -> set[str]:
    """A name's distinctive words, in Latin letters, lower case: no kind words, articles or generic words."""
    generic = TS.GENERIC_NAME_WORDS | set(KIND_WEIGHT) | {"house", "home", "church", "tower", "castle", "museum",
                                                          "collection", "folklore", "of", "the", "and"}
    return {w for w in _norm(name).split() if len(w) >= 3 and w not in generic}


def plain_title(title: str, original: str) -> str:
    """The title without a disambiguator the original does not have: "Kalyves, Messinia" -> "Kalyves",
    "Leuctra (Laconia)" -> "Leuctra"."""
    t = re.sub(r"\s*\([^)]*\)\s*$", "", title)
    if "," not in (original or ""):
        t = t.split(",")[0]
    return t.strip() or title


def _num(v) -> float | None:
    try:
        return float(str(v).replace(",", ".").split()[0])
    except (TypeError, ValueError, IndexError):
        return None


def rid_for(slug: str, data: Path) -> str | None:
    for f in (Path(data) / "tourd").glob("*/slug.json"):
        try:
            if json.loads(f.read_text(encoding="utf-8")).get("slug") == slug:
                return f.parent.name
        except (OSError, ValueError):
            continue
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("slug")
    ap.add_argument("--data", default=str(SHARED / "data"))
    ap.add_argument("--request")
    ap.add_argument("--lang")
    ap.add_argument("--corridor", type=float, default=CORRIDOR_M)
    ap.add_argument("--out", help="write the places here instead of <data>/ambient/<slug>.json (held aside: a package "
                                   "made while it is there would make the ambient view)")
    ap.add_argument("--no-spend", action="store_true", help="no model call: transliterated names, untranslated texts left out")
    a = ap.parse_args(argv)
    data = Path(a.data)
    rid = a.request or rid_for(a.slug, data)
    lang = a.lang
    if not lang and rid:
        job = data / "tourd" / rid / "job.json"
        lang = (json.loads(job.read_text(encoding="utf-8")).get("lang") if job.exists() else None) or "en"
    doc = build(a.slug, data, rid, lang or "en", a.corridor, a.no_spend)
    out = Path(a.out) if a.out else data / "ambient" / f"{a.slug}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    net.write_atomic(out, json.dumps(doc, ensure_ascii=False, indent=1))
    print(json.dumps({"file": str(out), "places": len(doc["places"]), "notes": doc["notes"]}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
