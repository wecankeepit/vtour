"""Candidate stops for a generated tour (docs/VTOUR-GENERATE.md): anywhere on earth, inside a
corridor of the route, from keyless sources, deduplicated, ranked against the prompt and spaced.

Sources (each keeps `source` and `sourceUrl` for attribution):
- Wikipedia GeoSearch plus the pages' intro extracts and short descriptions (en.wikipedia.org;
  text CC BY-SA 4.0, the URL kept). Circles of GEO_R along the route cover the corridor.
- Wikidata: the `instance of` labels of those pages, as the stop's kind.
- OpenStreetMap: named tourism, historic and selected amenity features from the local Overpass
  clone (127.0.0.1:12345, the whole planet), queried with `around` the route in short chunks.
- Explore Baltimore Heritage: its sites inside the corridor, when the route is in Baltimore.

Blurbs are one or two sentences cut from the source's own text; an OSM-only stop gets a line built
from its tags (kind, artist, date), never invented facts.
"""
from __future__ import annotations

import html
import json
import math
import re
import sys
import time
from dataclasses import dataclass

import requests
from shapely.geometry import LineString, Point

from . import net
from .tourrank import get_ranker, matched_terms, stem, words

UA = "journey-engine/0.1 (personal non-commercial tour planner)"
# Wikimedia answered 429 to 0.2 s spacing (Nov 12, 2026): one request a second per host.
net.MIN_SPACING.setdefault("en.wikipedia.org", 1.0)
net.MIN_SPACING.setdefault("www.wikidata.org", 1.0)
CORRIDOR_M = {"walk": 150.0, "ride": 400.0}
WIKI_API = "https://en.wikipedia.org/w/api.php"
WIKIDATA_API = "https://www.wikidata.org/w/api.php"
OVERPASS_LOCAL = "http://127.0.0.1:12345/api/interpreter"
GEO_R = 1000.0           # GeoSearch circle radius (m) on routes up to about 20 km
GEO_R_MAX = 10000.0      # the API's largest radius
GEO_TARGET_CIRCLES = 12  # longer routes get a larger radius, so about this many circles cover them
GEO_LIMIT = 500          # the API's most results per circle: a full circle is searched again in smaller circles
GEO_MAX_REQUESTS = 60    # never more GeoSearch calls than this on one route
GATHER_WIKI_BUDGET_S = 90.0  # gather's page fetch; a page not in hand by then has no text (its title still counts)
# The manager's rules for the shared clone (Nov 12, 2026): small queries, 25 s, a 256 MB cap, one at a time,
# never buildings. A chunk part that times out is skipped and counted in candidatesNote.
OVERPASS_TIMEOUT_S = 25
OVERPASS_MAXSIZE = 268435456
OVERPASS_CHUNK_M = 1500.0   # up to 60 km of route; longer routes get longer chunks
OVERPASS_MAX_CHUNKS = 40
OVERPASS_WORKERS = 4        # queries at once (the local dispatcher allows 8)
MAX_CANDIDATES = 40
AMENITY = ("place_of_worship|theatre|library|arts_centre|fountain|townhall|courthouse|planetarium|"
           "marketplace|clock|monastery|public_bookcase|music_venue|cinema|concert_hall|university|college")
TOURISM_SKIP = {"hotel", "hostel", "guest_house", "motel", "apartment", "information", "camp_site", "caravan_site",
                "chalet", "alpine_hut", "wilderness_hut", "trail_riding_station", "yes"}
# OSM-only features carry a name and a tag or two: thin text the embedding over-rates (Nov 12 live run:
# "Heroic Shore Points I" beside the Lincoln Memorial), so they rank on quality 0.3, 0.5 with a wiki link.
SOURCE_QUALITY = {"Wikipedia": 0.9, "Explore Baltimore Heritage": 0.85, "OpenStreetMap": 0.3}


def log(m: str) -> None:
    print(f"[tourstops] {m}", file=sys.stderr, flush=True)


# --- geometry -----------------------------------------------------------------------------------

class Local:
    """Equirectangular metres about a reference point: good to well under 1% over a city route."""

    def __init__(self, lat0: float, lon0: float):
        self.lat0, self.lon0 = lat0, lon0
        self.kx = math.radians(1) * 6371008.8 * math.cos(math.radians(lat0))
        self.ky = math.radians(1) * 6371008.8

    def xy(self, lat, lon):
        return ((lon - self.lon0) * self.kx, (lat - self.lat0) * self.ky)

    def ll(self, x, y):
        return (self.lat0 + y / self.ky, self.lon0 + x / self.kx)


class Route:
    """The route line ([(lat, lon), ...]) in local metres, with along-route positions."""

    def __init__(self, latlon: list[tuple[float, float]]):
        self.latlon = latlon
        mid = latlon[len(latlon) // 2]
        self.p = Local(*mid)
        self.line = LineString([self.p.xy(la, lo) for la, lo in latlon])
        self.length = self.line.length

    def locate(self, lat: float, lon: float) -> tuple[float, float]:
        """(s, offRouteM)."""
        pt = Point(self.p.xy(lat, lon))
        return self.line.project(pt), self.line.distance(pt)

    def at(self, s: float) -> tuple[float, float]:
        q = self.line.interpolate(max(0.0, min(self.length, s)))
        return self.p.ll(q.x, q.y)

    def chunks(self, size_m: float) -> list[list[tuple[float, float]]]:
        """Pieces of the line about size_m long, each as (lat, lon) vertices."""
        out, s = [], 0.0
        coords = list(self.line.coords)
        cum = [0.0]
        for a, b in zip(coords, coords[1:]):
            cum.append(cum[-1] + math.dist(a, b))
        while s < self.length or not out:
            e = min(self.length, s + size_m)
            pts = [self.line.interpolate(s)] + [Point(c) for c, d in zip(coords, cum) if s < d < e] + [self.line.interpolate(e)]
            out.append([self.p.ll(q.x, q.y) for q in pts])
            s = e
            if e >= self.length:
                break
        return out


def simplify_latlon(latlon: list[tuple[float, float]], max_points: int = 400) -> list[tuple[float, float]]:
    """Douglas-Peucker in local metres, tolerance raised until the line has at most max_points."""
    if len(latlon) <= max_points:
        return list(latlon)
    p = Local(*latlon[len(latlon) // 2])
    line = LineString([p.xy(a, b) for a, b in latlon])
    tol = 0.5
    while True:
        s = line.simplify(tol, preserve_topology=False)
        if len(s.coords) <= max_points:
            return [p.ll(x, y) for x, y in s.coords]
        tol *= 1.6


# --- text ---------------------------------------------------------------------------------------

_ABBREV = re.compile(r"\b(?:St|Mt|Ft|Dr|Mr|Mrs|Ms|Jr|Sr|No|Co|Inc|Ave|Gen|Col|Capt|Rev|U\.S|ca|c|vs|e\.g|i\.e|approx)\.$|\b[A-Z]\.$")


def sentences(text: str, n: int = 2, max_chars: int = 320) -> str:
    """The first n sentences of text (abbreviation-aware), at most max_chars."""
    text = re.sub(r"\s+", " ", html.unescape(text or "")).strip()
    text = re.sub(r"\s*\([^()]*\)", "", text) if len(text) > max_chars else text  # drop pronunciations etc.
    ends = [m.end() for m in re.finditer(r"[.!?](?=\s|$)", text) if not _ABBREV.search(text[: m.end()])]
    cut = text[: ends[n - 1]] if len(ends) >= n else text
    if len(cut) > max_chars:
        cut = text[: ends[0]] if ends and ends[0] <= max_chars else cut[:max_chars].rsplit(" ", 1)[0] + "…"
    return cut.strip()


def norm_name(name: str) -> str:
    t = re.sub(r"[^a-z0-9 ]+", " ", (name or "").lower())
    t = re.sub(r"\b(the|of|and|st|saint|memorial|monument|statue)\b", " ", t)
    return " ".join(t.split())


# Words that say what kind of thing a place is, not which one: two names with the same remaining words name the
# same place when they stand close together ("Stieff Silver Building" / "Stieff Silver Company Factory").
GENERIC_NAME_WORDS = set("""a an the of and at in on co inc corp corporation company companies building buildings
factory factories works plant house home hall store shop office offices headquarters site historic district landmark
former old original complex""".split())
SAME_PLACE_M = 60.0


SAME_NAME_M = 150.0


def name_words(name: str) -> list[str]:
    """Whole words, lower case: "(Baltimore)" and the like dropped, "St." read as "saint", "&" as "and"."""
    t = re.sub(r"\([^)]*\)", " ", (name or "").lower()).replace("&", " and ")
    return ["saint" if w in ("st", "ste") else w for w in re.findall(r"[a-z0-9]+", t)]


def distinctive(name: str) -> frozenset:
    return frozenset(w for w in name_words(name) if w not in GENERIC_NAME_WORDS)


def same_place_name(a: str, b: str) -> bool:
    """The same distinctive words (and at least one real word). Equal sets, not one inside the other: "Clifton Park"
    and "Clifton Park Valve House" are different stops."""
    x, y = distinctive(a), distinctive(b)
    return bool(x) and x == y and any(len(w) >= 4 and not w.isdigit() for w in x)


def same_name(a: str, b: str) -> bool:
    """One name is the other, word for word, plus only kind words ("Stieff Silver" / "Stieff Silver Building";
    "Washington Monument" / "Washington Monument (Baltimore)"). Whole words only: "War" is not in "Terminal
    Warehouse"; "Lincoln Memorial Reflecting Pool" is a part of the Lincoln Memorial, not the same place; "Mill
    No. 1" and "Mill No. 2" differ."""
    x, y = set(name_words(a)), set(name_words(b))
    if not x or not y:
        return False
    small, big = (x, y) if len(x) <= len(y) else (y, x)
    return small <= big and (big - small) <= GENERIC_NAME_WORDS and bool(small - GENERIC_NAME_WORDS)


# --- sources ------------------------------------------------------------------------------------

def _get_json(kind: str, url: str, params: dict, max_age_days: float = 14, timeout: int = 40):
    """net.cached_json with this module's generic User-Agent."""
    key = url + "?" + __import__("json").dumps(params, sort_keys=True)
    p = net.cache_path(kind, key)
    if p.exists() and time.time() - p.stat().st_mtime < max_age_days * 86400:
        return __import__("json").loads(p.read_text(encoding="utf-8"))
    for attempt in range(4):
        r = net.get(url, params=params, timeout=timeout, headers={"User-Agent": UA})
        if r.status_code not in (429, 503) or attempt == 3:
            break
        wait = min(60.0, float(r.headers.get("Retry-After") or 0) or 5.0 * 2 ** attempt)
        log(f"{r.status_code} from {url.split('/')[2]}: waiting {wait:.0f} s")
        time.sleep(wait)
    r.raise_for_status()
    net.write_atomic(p, r.text)
    return r.json()


def _geo_step(r: float, width: float) -> float:
    """Route covered by one GeoSearch circle of radius r around a point on it, the corridor kept inside."""
    return 2 * math.sqrt(max(r ** 2 - width ** 2, 1.0)) * 0.95


def geo_circles(length: float, width: float) -> tuple[float, list[float]]:
    """(radius, positions along the route). 1 km circles on routes up to about 20 km, as before; on longer ones
    the radius grows (up to the API's 10 km) so about GEO_TARGET_CIRCLES cover the whole route. (The old cap of
    60 one-km circles left gaps beyond about 90 km.)"""
    r = GEO_R
    if math.ceil(length / _geo_step(r, width)) + 1 > GEO_TARGET_CIRCLES:
        need = length / (GEO_TARGET_CIRCLES - 1) / 0.95 / 2
        r = min(GEO_R_MAX, math.sqrt(need ** 2 + width ** 2))
    n = max(1, math.ceil(length / _geo_step(r, width)) + 1)
    return r, [length * i / max(1, n - 1) for i in range(n)]


def wikipedia(route: Route, width: float, progress=None) -> tuple[list[dict], str]:
    r0, spots = geo_circles(route.length, width)
    todo = [(s, r0) for s in spots]
    pages: dict[int, dict] = {}
    asked = refined = 0
    while todo and asked < GEO_MAX_REQUESTS:
        s, r = todo.pop(0)
        lat, lon = route.at(s)
        d = _get_json("tour-wiki", WIKI_API, {"action": "query", "list": "geosearch", "gscoord": f"{lat:.5f}|{lon:.5f}",
                                               "gsradius": int(r), "gslimit": GEO_LIMIT, "gsnamespace": 0,
                                               "gsprimary": "primary", "format": "json"})
        asked += 1
        found = d.get("query", {}).get("geosearch", [])
        for g in found:
            pages.setdefault(g["pageid"], {"pageid": g["pageid"], "title": g["title"], "lat": g["lat"], "lon": g["lon"]})
        if len(found) >= GEO_LIMIT and r > GEO_R:
            # A full circle may have missed pages near its edge: search its stretch again in circles a third the size.
            sub = max(GEO_R, r / 3)
            half = _geo_step(r, width) / 2
            k = max(2, math.ceil(2 * half / _geo_step(sub, width)) + 1)
            todo += [(min(route.length, max(0.0, s - half + 2 * half * j / (k - 1))), sub) for j in range(k)]
            refined += 1
        if progress:
            progress("wikipedia", asked, asked + len(todo), f"Wikipedia {asked} of {asked + len(todo)} areas")
    inside = []
    for pg in pages.values():
        s, off = route.locate(pg["lat"], pg["lon"])
        if off <= width:
            inside.append({**pg, "s": s, "off": off})
    ids = [p["pageid"] for p in inside]
    # One request per 50 pages brings each page's wikitext (its introduction here; the whole article for the
    # Decisions ranker later, from the same cache), short description, Wikidata item and size. It replaced the
    # extract requests (20 pages each), which with the ranker's own article fetch reached Wikimedia's 10-a-minute
    # tier on a 3 km route.
    from . import wikitext
    if progress and ids:
        progress("wikipedia", asked, asked, f"Wikipedia: reading {len(ids)} articles")
    info, st = wikitext.fetch(ids, time.time() + GATHER_WIKI_BUDGET_S, meta=True) if ids else ({}, {})
    out = []
    for p in inside:
        v = info.get(p["pageid"], {})
        out.append({"id": f"wp-{p['pageid']}", "title": p["title"], "lat": p["lat"], "lon": p["lon"], "s": p["s"],
                    "offRouteM": p["off"], "source": "Wikipedia",
                    "sourceUrl": "https://en.wikipedia.org/wiki/" + p["title"].replace(" ", "_"),
                    "text": wikitext.lead(v["wikitext"]) if v.get("wikitext") else "",
                    "description": v.get("description") or "",
                    "wikidata": v.get("wikidata"), "kind": None, "tags": {},
                    "pageBytes": int(v.get("length") or 0)})
    missing = sum(1 for p in inside if p["pageid"] not in info)
    return out, (f"Wikipedia: {len(pages)} geotagged pages in {asked} searches ({len(spots)} circles of "
                 f"{r0 / 1000:.1f} km" + (f", {refined} searched again in smaller circles" if refined else "") +
                 f"), {len(out)} inside the corridor"
                 + (f" ({missing} without their text: the page fetch ran out of time)" if missing else ""))


def _wd_cached(key: str, max_age_days: float):
    p = net.cache_path("tour-wikidata", key)
    try:
        if time.time() - p.stat().st_mtime < max_age_days * 86400:
            return __import__("json").loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    return None


def _wd_lookup(ids: list[str], what: str, props: str, pick, max_age_days: float, languages: str = "en") -> dict:
    """{qid: pick(entity)} for ids, each cached on its own (so the next route reuses the items and labels it shares
    with this one), the rest fetched 50 a request."""
    out, todo = {}, []
    for q in ids:
        got = _wd_cached(f"{what}:{q}", max_age_days)
        if got is not None:
            out[q] = got
        else:
            todo.append(q)
    for i in range(0, len(todo), 50):
        d = _get_json("tour-wikidata", WIKIDATA_API, {"action": "wbgetentities", "ids": "|".join(todo[i:i + 50]),
                                                     "props": props, "languages": languages, "format": "json"},
                      max_age_days=max_age_days)
        for q, e in d.get("entities", {}).items():
            out[q] = pick(e)
            net.write_atomic(net.cache_path("tour-wikidata", f"{what}:{q}"), __import__("json").dumps(out[q]))
    return out


def wikidata_kinds(cands: list[dict], lang: str = "en") -> str:
    """Fill `kind` from Wikidata's instance-of (P31) labels, and an empty description; keep every P31 label in
    `kinds` (English, for not_a_place); the item's own label in the viewer's language in `_wdLabel` (a name source)."""
    from . import placenames as P
    lang = P.norm_lang(lang)
    qids = sorted({c["wikidata"] for c in cands if c.get("wikidata")})
    if not qids:
        return "Wikidata: nothing to look up"

    def item(e):
        p31 = [c["mainsnak"].get("datavalue", {}).get("value", {}).get("id") for c in e.get("claims", {}).get("P31", [])]
        ds, ls = e.get("descriptions", {}), e.get("labels", {})
        return {"p31": [x for x in p31 if x][:6],
                "desc": (ds.get(lang) or ds.get("en") or {}).get("value", ""),
                "label": (ls.get(lang) or {}).get("value", "")}

    langs = "en" if lang == "en" else f"{lang}|en"
    items = _wd_lookup(qids, f"item2-{lang}", "claims|descriptions|labels", item, 60, langs)
    targets = sorted({x for v in items.values() for x in v["p31"]})
    labels = _wd_lookup(targets, "label", "labels", lambda e: (e.get("labels", {}).get("en") or {}).get("value", ""), 180)
    shown = labels if lang == "en" else _wd_lookup(
        targets, f"label-{lang}", "labels", lambda e: (e.get("labels", {}).get(lang) or {}).get("value", ""), 180, lang)
    n = 0
    for c in cands:
        it = items.get(c.get("wikidata") or "")
        if not it:
            continue
        ks = [labels.get(x) for x in it["p31"] if labels.get(x)]
        c["kinds"] = ks
        if it.get("label"):
            c["_wdLabel"] = it["label"]
        shown_ks = [shown.get(x) for x in it["p31"] if shown.get(x)]
        if (shown_ks or ks) and not c.get("kind"):
            c["kind"] = (shown_ks or ks)[0]
            n += 1
        if not c.get("description") and it["desc"]:
            c["description"] = it["desc"]
    return f"Wikidata: kinds for {n} of {len(cands)}"


# --- not a place to stop -----------------------------------------------------------------------------------

# A candidate is not a stop when what it is (its Wikidata instance-of labels) is a settlement or an administrative
# area, a timeline or a list, an event, speech, work or document, or an organisation, with no site of its own;
# unless another of its labels makes it a place one visits (a neighbourhood that is also a historic district stays,
# a club that is also a building stays). A neighbourhood article ("Greenmount West") describes the area the route
# passes through, not a point to stop at, so it goes.
_NOT_PLACE = [
    ("a settlement or administrative area", re.compile(
        r"\b(city|town|village|hamlet|borough|township|county|municipality|metropolis|megacity|human settlement|"
        r"census-designated place|county seat|capital city|neighbo(u)?rhood|suburb|unincorporated community|"
        r"planned community|locality|ward|administrative|school district|congressional district|province|country|"
        r"sovereign state|federal district|incorporated (district|place|territory)|central business district)\b|"
        r"^(u\.s\. )?state( of the united states)?$")),
    ("a timeline or a list", re.compile(r"\b(timeline|chronology|wikimedia list article|list of)\b|^list$")),
    ("an event, speech, work or document", re.compile(
        r"\b(speech|address|oration|discourse|joint session|state of the union|event|occurrence|incident|protest|"
        r"demonstration|riot|bombing|bomb attack|shooting|attack|massacre|murder|assassination|battle|siege|parade|"
        r"festival|conference|election|treaty|document|legislation|act of congress|court case|legal case|lawsuit|"
        r"film|television series|television program|tv series|episode|season|song|album|novel|literary work|"
        r"confrontation|disaster|scandal|strike|rally|ceremony|inauguration|military operation|war|storming|"
        r"insurgency|rebellion|crime|march|newspaper|periodical)\b")),
    ("an organisation with no site of its own", re.compile(
        r"\b(organization|organisation|company|business|enterprise|institution|agency|department|club|association|"
        r"society|foundation|charity|nonprofit|501\(c\)\(3\)|vendor|sports team|band|political party)\b")),
]
_PLACE = re.compile(r"\b(historic district|park|square|plaza|garden|cemetery|monument|memorial|museum|building|"
                    r"structure|house|church|site|landmark|bridge|street|avenue|statue|sculpture|fountain|(?<!stock )market|"
                    r"station|library|school(?! district)|hall|theater|theatre|tower|lighthouse|fort|campus|zoo|aquarium|"
                    r"stadium|arena|venue|mansion|palace|castle|cathedral|temple|mosque|synagogue|shrine|nightclub|"
                    r"skyscraper|movie theater|cinema|hotel|store|shop|restaurant|tavern|pub|visitor cent(er|re)|"
                    r"university|college|conservatory)\b")
_TITLE_NOT_PLACE = re.compile(r"^(timeline|list|history|geography|demographics|economy|culture|government|"
                              r"politics) of\b", re.I)


def not_a_place(c: dict) -> str | None:
    """Why the candidate is not a stop (a phrase), or None."""
    if _TITLE_NOT_PLACE.match(c.get("title") or ""):
        return "a timeline or a list" if re.match(r"^(timeline|list)", c["title"], re.I) else "an overview article"
    ks = [k.lower() for k in c.get("kinds") or []]
    if not ks or any(_PLACE.search(k) for k in ks):
        return None
    for why, rx in _NOT_PLACE:
        if any(rx.search(k) for k in ks):
            return why
    return None


LAST_DROPPED: list[dict] = []  # the latest gather's dropped candidates (for qa)


def osm_kind(tags: dict) -> str:
    for k in ("historic", "tourism", "amenity"):
        v = tags.get(k)
        if v and v != "yes":
            if k == "amenity" and v == "place_of_worship":
                return f"{tags.get('religion', '')} place of worship".strip()
            if v == "artwork" and tags.get("artwork_type"):
                return tags["artwork_type"].replace("_", " ")
            return v.replace("_", " ")
    return "landmark"


def osm_blurb(tags: dict, kind: str) -> str:
    """A line from the feature's own tags only."""
    if tags.get("description"):
        return sentences(tags["description"])
    if tags.get("inscription"):
        return f"A {kind}, inscribed: “{sentences(tags['inscription'], 1, 200)}”"
    bits = [f"A {kind}"]
    if tags.get("artist_name"):
        bits.append(f"by {tags['artist_name']}")
    if tags.get("start_date"):
        bits.append(f"from {tags['start_date']}")
    if tags.get("architect"):
        bits.append(f"designed by {tags['architect']}")
    return " ".join(bits) + "."


OSM_NAMED = '[~"^(name|name:en|int_name)$"~"."]'   # a feature named only in name:en or int_name counts too
OSM_SELECTORS = (f"nwr[tourism]{OSM_NAMED}", f"nwr[historic]{OSM_NAMED}", f"nwr[amenity~\"^({AMENITY})$\"]{OSM_NAMED}")


def overpass_query(bb: str) -> str:
    """The three selectors as one union over the chunk's box: one round trip instead of three."""
    union = "".join(f"{sel}({bb});" for sel in OSM_SELECTORS)
    return f"[out:json][timeout:{OVERPASS_TIMEOUT_S}][maxsize:{OVERPASS_MAXSIZE}];({union});out tags center;"


def overpass_chunk_m(length: float) -> float:
    """1.5 km chunks up to 60 km of route; longer routes get longer chunks, never more than OVERPASS_MAX_CHUNKS."""
    return max(OVERPASS_CHUNK_M, length / OVERPASS_MAX_CHUNKS)


def overpass(route: Route, width: float, url: str = OVERPASS_LOCAL, progress=None) -> tuple[list[dict], str]:
    from concurrent.futures import ThreadPoolExecutor
    out: dict[str, dict] = {}
    fails = 0
    chunks = route.chunks(overpass_chunk_m(route.length))

    def one(ch):
        # A bounding box per chunk, padded by the corridor width, filtered to the corridor below:
        # `around` a line was far slower on the local clone (57 s for 1.5 km, timed out).
        la, lo = [p[0] for p in ch], [p[1] for p in ch]
        dla, dlo = width / 111195.0, width / (111195.0 * max(0.05, math.cos(math.radians(la[0]))))
        bb = f"{min(la) - dla:.6f},{min(lo) - dlo:.6f},{max(la) + dla:.6f},{max(lo) + dlo:.6f}"
        try:
            r = requests.post(url, data={"data": overpass_query(bb)}, timeout=OVERPASS_TIMEOUT_S + 15,
                              headers={"User-Agent": UA})
            d = r.json() if r.status_code == 200 else {}
            if r.status_code != 200 or "runtime error" in (d.get("remark") or ""):
                return None
        except (requests.RequestException, ValueError):
            return None
        return d.get("elements", [])

    elements = []
    with ThreadPoolExecutor(max_workers=OVERPASS_WORKERS) as ex:
        for i, got in enumerate(ex.map(one, chunks)):
            if got is None:
                fails += 1
            else:
                elements += got
            if progress:
                progress("osm", i + 1, len(chunks), f"OpenStreetMap {i + 1} of {len(chunks)} areas")
    for e in elements:
        tags = e.get("tags", {})
        if tags.get("tourism") in TOURISM_SKIP and not tags.get("historic"):
            continue
        lat, lon = (e.get("lat"), e.get("lon")) if "lat" in e else ((e.get("center") or {}).get("lat"), (e.get("center") or {}).get("lon"))
        if lat is None:
            continue
        s, off = route.locate(lat, lon)
        if off > width:
            continue
        kind = osm_kind(tags)
        oid = f"osm-{e['type'][0]}{e['id']}"
        name = tags.get("name") or tags.get("name:en") or tags.get("int_name")
        if not name:
            continue
        out[oid] = {"id": oid, "title": name, "lat": lat, "lon": lon, "s": s, "offRouteM": off,
                    "source": "OpenStreetMap", "sourceUrl": f"https://www.openstreetmap.org/{e['type']}/{e['id']}",
                    "text": "", "description": "", "wikidata": tags.get("wikidata"), "kind": kind,
                    "blurb": osm_blurb(tags, kind),
                    "tags": {k: tags[k] for k in tags if k in ("historic", "tourism", "amenity", "wikipedia", "int_name",
                                                               "alt_name", "old_name") or re.match(r"^name:[a-z]{2,3}$", k)}}
    note = f"OpenStreetMap (local Overpass): {len(out)} named features in {len(chunks)} chunks"
    if fails:
        note += f"; {fails} of {len(chunks)} queries failed or timed out"
    return list(out.values()), note


def heritage_sites(route: Route, width: float) -> tuple[list[dict], str]:
    from .seeds import heritage
    lat, lon = route.latlon[len(route.latlon) // 2]
    if not (39.19 <= lat <= 39.38 and -76.72 <= lon <= -76.52):
        return [], "Explore Baltimore Heritage: route not in Baltimore"
    out = []
    for it in heritage.items():
        s, off = route.locate(it["lat"], it["lon"])
        if off > width:
            continue
        st = heritage.story(it["id"])
        out.append({"id": f"ebh-{it['id']}", "title": it["title"], "lat": it["lat"], "lon": it["lon"], "s": s,
                    "offRouteM": off, "source": "Explore Baltimore Heritage", "sourceUrl": st["url"],
                    "text": st["caption"] or st["text"], "description": it.get("subtitle") or "", "wikidata": None,
                    "kind": "historic site", "tags": {}})
    return out, f"Explore Baltimore Heritage: {len(out)} sites in the corridor"


# --- dedupe -------------------------------------------------------------------------------------

PRIORITY = {"Wikipedia": 0, "Explore Baltimore Heritage": 1, "OpenStreetMap": 2, "Wikidata": 3}


# Words that name a part of a place, not the place: "Harborplace Amphitheatre" is not Harborplace, "United States
# Capitol rotunda" is not the Capitol. A name that is another plus one of these is never merged into it.
PART_WORDS = set("""amphitheatre amphetheatre amphitheater pool reflecting dome rotunda crypt subway wing room rooms
gallery market farmers gate gates garden gardens fountain tower statue bust chapel annex collection plaza square park
pavilion terrace lawn steps entrance lobby vault tomb grave stage confrontation""".split())
CONTAINED_M = 30.0   # one name inside the other, from two sources, this close: one place
STORY_M = 60.0       # a Heritage story whose title the nearby article's introduction names: one place


def contained_name(a: dict, b: dict) -> bool:
    """From two different sources, one name's distinctive words inside the other's, and the extra words name no
    part ("Mount Vernon Place United Methodist Church" / "... and Asbury House"; "Octavius V. Catto Memorial" /
    "A Quest for Parity: The Octavius V. Catto Memorial")."""
    if a["source"] == b["source"]:
        return False
    x, y = distinctive(a["title"]), distinctive(b["title"])
    small, big = (x, y) if len(x) <= len(y) else (y, x)
    if not small or not small <= big or not any(len(w) >= 4 and not w.isdigit() for w in small):
        return False
    return not ((big - small) & PART_WORDS)


def story_names_article(story: dict, art: dict) -> bool:
    """A Heritage story and a Wikipedia article on one building: a part of the story's title (split at "and" or a
    colon, two distinctive words or more) is a phrase in the article's introduction ("One Calvert Plaza,
    formerly the Continental Trust Company Building" / "Dashiell Hammett and the Continental Trust Company
    Building")."""
    if story["source"] != "Explore Baltimore Heritage" or art["source"] != "Wikipedia":
        return False
    lead = " ".join(name_words((art.get("text") or "")[:500]))
    for part in re.split(r"\s+(?:and|&)\s+|:\s*", story["title"] or ""):
        w = name_words(part)
        if sum(1 for x in w if x not in GENERIC_NAME_WORDS) >= 2 and f" {' '.join(w)} " in f" {lead} ":
            return True
    return False


DETOUR_ROAD_FACTOR = 1.3  # a road out to a place and back, over twice its straight-line distance from the route


def detour_limit(length_m: float) -> float:
    from .stopreach import detour_limit as lim
    return lim(length_m)


def km_text(m: float) -> str:
    from .stopreach import km
    return km(m)


ACROSS_SCRIPTS_M = 30.0  # the same name in two scripts ("Πύργος Μούρτζινου" / "Mourtzinos", 16 m apart): one place


def _names(c: dict) -> list[str]:
    from . import placenames as P
    t = c.get("title") or ""
    if c.get("titleOriginal") or c.get("names") or P.scripts(t) - {"LATIN"}:
        return P.variants(c)
    return [t]


def dedupe(cands: list[dict], near_m: float = 150.0) -> list[dict]:
    """Merge the same place from several sources: the same Wikidata item; a matching name within near_m; the
    same distinctive words within SAME_PLACE_M; one name inside the other from two sources within CONTAINED_M
    (contained_name); a Heritage story the article's introduction names within STORY_M (story_names_article).
    The best source (Wikipedia, then Heritage, then OSM) stays primary; the others go in
    `alsoIn` and an OSM kind fills a missing one."""
    from . import placenames as P
    cands = sorted(cands, key=lambda c: (PRIORITY.get(c["source"], 9), -len(c.get("text") or ""), c["id"]))
    kept: list[dict] = []
    strong = [lambda c, k: bool(c.get("wikidata")) and c["wikidata"] == k.get("wikidata"),
              lambda c, k: same_name(c["title"], k["title"]) and _dist(c, k) <= near_m,  # near_m: SAME_NAME_M
              lambda c, k: same_place_name(c["title"], k["title"]) and _dist(c, k) <= SAME_PLACE_M]
    weak = [lambda c, k: contained_name(c, k) and _dist(c, k) <= CONTAINED_M,
            lambda c, k: (story_names_article(c, k) or story_names_article(k, c)) and _dist(c, k) <= STORY_M,
            lambda c, k: _across_scripts(c, k) and _dist(c, k) <= ACROSS_SCRIPTS_M]
    names_of: dict[int, list[str]] = {}

    def names(c):  # every name a candidate goes by; just its title when it has no other
        if id(c) not in names_of:
            names_of[id(c)] = _names(c)
        return names_of[id(c)]
    strong = [strong[0],
              lambda c, k: any(same_name(x, y) for x in names(c) for y in names(k)) and _dist(c, k) <= near_m,
              lambda c, k: any(same_place_name(x, y) for x in names(c) for y in names(k)) and _dist(c, k) <= SAME_PLACE_M]

    def _across_scripts(c, k):
        if len(names(c)) == 1 and len(names(k)) == 1:
            return False
        return any(P.same_across_scripts(x, y) for x in names(c) for y in names(k))
    for c in cands:
        # The strong rules against every kept entry before the weak ones: the Heritage "Peabody Institute" story
        # belongs with the Peabody Institute article, not with the George Peabody Library whose text names it.
        hit = next((k for k in kept if any(r(c, k) for r in strong)), None)
        if hit is None:
            hit = next((k for k in kept if any(r(c, k) for r in weak)), None)
        if hit is None:
            kept.append({**c, "alsoIn": []})
            continue
        hit["alsoIn"].append({"source": c["source"], "url": c["sourceUrl"]})
        if not hit.get("kind") and c.get("kind"):
            hit["kind"] = c["kind"]
        if hit["source"] != "Wikipedia" and c.get("text") and not hit.get("text"):
            hit["text"] = c["text"]
    return kept


# --- names in the viewer's language ------------------------------------------------------------------------

def set_name(c: dict, name: str, original: str, original_lang: str | None) -> None:
    """The candidate's title in the viewer's language; the original kept beside it, and swapped for the new name in
    its blurb and description."""
    if not name or name == original:
        return
    c["titleOriginal"], c["titleLang"], c["title"] = original, original_lang, name
    for k in ("blurb", "description"):
        if isinstance(c.get(k), str) and original in c[k]:
            c[k] = c[k].replace(original, name)


def _wiki_api(lang: str) -> str:
    return f"https://{lang}.wikipedia.org/w/api.php"


def langlinks(src_lang: str, titles: list[str], lang: str) -> dict:
    """{source title: the title of the article in `lang`} from the source wiki's langlinks, 50 titles a request."""
    out = {}
    for i in range(0, len(titles), 50):
        d = _get_json("tour-wiki", _wiki_api(src_lang), {"action": "query", "prop": "langlinks", "lllang": lang,
                                                          "titles": "|".join(titles[i:i + 50]), "redirects": 1,
                                                          "format": "json", "formatversion": 2}, max_age_days=60)
        back = {r["to"]: r["from"] for r in (d.get("query") or {}).get("redirects") or []}
        back.update({n["to"]: n["from"] for n in (d.get("query") or {}).get("normalized") or []})
        for p in (d.get("query") or {}).get("pages") or []:
            ll = (p.get("langlinks") or [{}])[0]
            if ll.get("title"):
                src = p.get("title")
                out[back.get(back.get(src, src), back.get(src, src))] = ll["title"]
    return out


def intros(lang: str, titles: list[str]) -> dict:
    """{title: the article's introduction, plain text} on the `lang` Wikipedia, 20 a request."""
    out = {}
    for i in range(0, len(titles), 20):
        d = _get_json("tour-wiki", _wiki_api(lang), {"action": "query", "prop": "extracts", "exintro": 1,
                                                      "explaintext": 1, "exlimit": 20, "redirects": 1,
                                                      "titles": "|".join(titles[i:i + 20]), "format": "json",
                                                      "formatversion": 2}, max_age_days=60)
        for p in (d.get("query") or {}).get("pages") or []:
            if p.get("extract"):
                out[p["title"]] = p["extract"]
    return out


def localize_sources(cands: list[dict], lang: str = "en") -> str:
    """Names in the viewer's language from the sources, in order: OSM name:<lang> (then int_name), the Wikidata label
    in that language, the Wikipedia article in that language (langlinks: its title, and its introduction as the
    blurb). What is left is named in finish (the grader's model, else a transliteration). Returns a note."""
    from . import placenames as P
    lang = P.norm_lang(lang)
    links: dict[str, list] = {}
    n = 0
    for c in cands:
        orig = c.get("title") or ""
        tags = c.get("tags") or {}
        others = [v for k, v in tags.items() if isinstance(v, str) and v != orig
                  and (k.startswith("name:") or k in ("int_name", "alt_name", "old_name"))]
        if others:
            c["names"] = others[:12]
        wl, wt = (tags.get("wikipedia").split(":", 1) if ":" in (tags.get("wikipedia") or "") else (None, None))
        olang = wl or P.guess_lang(orig) or ("en" if c.get("source") == "Wikipedia" else None)
        if c.get("source") == "OpenStreetMap":
            name = P.from_tags(tags, lang)
            if name and name != orig:
                set_name(c, name, orig, olang)
                n += 1
                continue
        foreign_wiki = c.get("source") == "Wikipedia" and lang != "en"
        if not P.needs_translation(orig, lang) and not foreign_wiki:
            continue
        if c.get("_wdLabel") and P.in_script(c["_wdLabel"], lang) and c["_wdLabel"] != orig:
            set_name(c, c["_wdLabel"], orig, olang)
            n += 1
            continue
        if foreign_wiki:
            links.setdefault("en", []).append((c, orig))
        elif wl and wt and wl != lang:
            links.setdefault(wl, []).append((c, wt))
    for src, pairs in links.items():
        got = langlinks(src, sorted({t for _, t in pairs}), lang)
        texts = intros(lang, sorted(set(got.values()))) if got else {}
        for c, t in pairs:
            if got.get(t):
                orig = c["title"]
                set_name(c, got[t], orig, src)
                if texts.get(got[t]):
                    c["blurb"] = sentences(texts[got[t]])
                n += 1
    return f"names in {P.lang_name(lang)}: {n} from the sources" if n else ""


TEXTS_SCHEMA = {"type": "OBJECT", "properties": {"texts": {"type": "ARRAY", "items": {
    "type": "OBJECT", "properties": {"i": {"type": "INTEGER"}, "text": {"type": "STRING"}}, "required": ["i", "text"]}}},
    "required": ["texts"]}


def translate_rows(rows: list[dict], lang: str, spend=None, api=None) -> str:
    """The candidate rows' why lines and kind words in the viewer's language: our templates are English ("A castle
    375 m off the route, from OpenStreetMap"). One call to the grader's model, under the request's caps (spend: the
    grader's Spend for this request), only when the grader ran; else they stay English. Place names in them are
    already the viewer's. Returns a note."""
    from .graderank import CHARS_PER_TOKEN, Gemini, usd
    from .placenames import in_script, lang_name, norm_lang
    lang = norm_lang(lang)
    ln = lang_name(lang)
    if spend is None:
        return f"why lines and kinds stay in English (no {ln} translation without the graded ranker)"
    texts: list[str] = []
    for r in rows:
        for k in ("why", "kind"):
            if r.get(k) and r[k] not in texts:
                texts.append(r[k])
    api = api or Gemini(model=spend.model)
    prompt = (f"Translate each numbered text into {ln}. They describe places on a tour. Keep place names, numbers "
              "and units as they are; translate everything else naturally, with nothing added or left out. Return "
              '{"texts":[{"i":0,"text":"..."}]}, one entry per number.\n\n'
              + "\n".join(f"{i}: {t}" for i, t in enumerate(texts)))
    try:
        spend.check(usd(int(len(prompt) / CHARS_PER_TOKEN) + 50, int(len(prompt) / CHARS_PER_TOKEN) + 100, spend.model),
                    "the translation of the why lines")
        text, tin, tout = api.ask(prompt, schema=TEXTS_SCHEMA, max_out=8000)
        spend.add(tin, tout)
        got = {int(e["i"]): " ".join(str(e.get("text") or "").split())
               for e in (json.loads(text).get("texts") or []) if isinstance(e, dict) and "i" in e}
    except Exception as e:  # noqa: BLE001 — a cap, the model down: English stays
        return f"why lines and kinds stay in English ({str(e)[:100]})"
    tr = {}
    for i, t in enumerate(texts):
        g = got.get(i) or ""
        if g and len(g) <= 2 * len(t) + 60 and in_script(g, lang):
            tr[t] = g
    for r in rows:
        for k in ("why", "kind"):
            if r.get(k) in tr:
                if k == "kind":
                    r["kindOriginal"] = r[k]
                r[k] = tr[r[k]][:400 if k == "why" else 80]
    return f"{len(tr)} of {len(texts)} why lines and kinds put in {ln}"


def localize_final(cands: list[dict], lang: str = "en") -> int:
    """The names still not in the viewer's script after the sources: the grader's model's name (written with the
    place's "what" and checked), else a transliteration with the kind words translated. Returns how many."""
    from . import placenames as P
    lang = P.norm_lang(lang)
    n = 0
    for c in cands:
        if not P.needs_translation(c.get("title") or "", lang):
            continue
        orig = c.get("titleOriginal") or c["title"]
        model = (c.get("_grade") or {}).get("name") or c.get("_modelName")
        name = model if model and P.check_name(model, orig, lang) else P.fallback_name(orig, lang)
        if name and name != c["title"]:
            olang = c.get("titleLang") or P.guess_lang(orig)
            c["title"] = name
            c["titleOriginal"], c["titleLang"] = orig, olang
            for k in ("blurb", "description"):
                if isinstance(c.get(k), str) and orig in c[k]:
                    c[k] = c[k].replace(orig, name)
            g = c.get("_grade") or {}
            if isinstance(g.get("what"), str) and orig in g["what"]:
                g["what"] = g["what"].replace(orig, name)
            c["_nameBy"] = "model" if model and name == model else "transliteration"
            n += 1
    return n


def _dist(a: dict, b: dict) -> float:
    from .geo import haversine_m
    return haversine_m(a["lat"], a["lon"], b["lat"], b["lon"])


# --- prompt -------------------------------------------------------------------------------------

NUMBERS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve".split())}
COUNT_RE = re.compile(r"\b(\d{1,2}|" + "|".join(NUMBERS) + r")\s+(?:\w+\s+){0,2}?(stops|places|sights|spots|stations|landmarks)\b", re.I)
AVOID_RE = re.compile(r"\b(?:avoid(?:ing)?|no|not|skip(?:ping)?|without|except|exclude|excluding)\s+([a-z][a-z' -]{2,40}?)(?=[,.;!?]|\band\b|\bbut\b|$)", re.I)
ONLY_RE = re.compile(r"\bonly\s+([a-z][a-z' -]{2,40}?)(?=[,.;!?]|\band\b|\bbut\b|$)", re.I)
ROUTE_HINT_RE = re.compile(r"\b(quiet|busy|main|back)\s+(streets?|roads?)|\b(shortest|scenic|flat|hills?|steps|stairs)\b", re.I)
MAX_PROMPT = 2000


@dataclass
class Prompt:
    topic: str
    stop_count: int | None
    avoid: list[str]
    only: list[str]
    route_hints: list[str]


def parse_prompt(text: str) -> Prompt:
    """Deterministic: a stop count, `avoid X` (also no/skip/without/except), `only X`; the rest is the topic."""
    t = (text or "")[:MAX_PROMPT]
    rest = t
    count = None
    m = COUNT_RE.search(t)
    if m:
        v = m.group(1).lower()
        count = int(v) if v.isdigit() else NUMBERS[v]
        count = max(0, min(12, count))
        rest = rest.replace(m.group(0), " ")
    avoid = [a.strip() for a in AVOID_RE.findall(t) if words(a)]
    for mm in AVOID_RE.finditer(t):
        rest = rest.replace(mm.group(0), " ")
    only = [a.strip() for a in ONLY_RE.findall(t) if words(a)]
    for mm in ONLY_RE.finditer(t):
        rest = rest.replace(mm.group(0), " ")
    hints = [h.group(0) for h in ROUTE_HINT_RE.finditer(t)]
    for h in hints:
        rest = rest.replace(h, " ")
    topic = re.sub(r"\s+", " ", re.sub(r"\b(keep to|stick to|and|with)\s*(?=[,.;]|$)", " ", rest)).strip(" ,.;")
    return Prompt(topic=topic, stop_count=count, avoid=avoid, only=only, route_hints=hints)


DEFAULT_TOPIC = "famous landmarks, history and sights worth stopping for"


# --- rank, space, select ------------------------------------------------------------------------

def cand_text(c: dict) -> str:
    return ". ".join(x for x in (c["title"], c.get("kind") or "", c.get("description") or "", c.get("blurb") or "") if x)


def _matches(term: str, c: dict) -> bool:
    have = {stem(w) for w in words(cand_text(c))}
    ts = [stem(w) for w in words(term)]
    return bool(ts) and all(t in have for t in ts)


def _quality(c: dict) -> float:
    q = SOURCE_QUALITY.get(c["source"], 0.4)
    if c["source"] == "Wikipedia" and c.get("pageBytes"):
        # Notability from the article's size: 1 KB 0.55, 10 KB 0.75, 100 KB and over 0.95.
        q = 0.55 + 0.4 * min(1.0, max(0.0, (math.log10(c["pageBytes"]) - 3) / 2))
    elif c["source"] == "Wikipedia" and len(c.get("text") or "") < 120:
        q -= 0.2  # a stub
    elif c["source"] == "OpenStreetMap" and (c.get("wikidata") or (c.get("tags") or {}).get("wikipedia")):
        q = 0.5
    if c.get("alsoIn"):
        q += 0.05 * min(2, len(c["alsoIn"]))
    return q


def _score(c: dict, rel: float, width: float) -> float:
    close = 1.0 - min(1.0, c["offRouteM"] / width)
    return round(0.6 * rel + 0.25 * min(1.0, _quality(c)) + 0.15 * close, 4)


PAID = {"decisions": "Decisions ranker", "grades": "grader"}


def rank(cands: list[dict], prompt: Prompt, width: float, ranker=None, no_spend: bool = False,
         info_out: dict | None = None, progress=None) -> tuple[list[dict], str]:
    """Score = 0.6 relevance + 0.25 source quality + 0.15 closeness; avoid/only applied first. With a paid ranker
    (Decisions, grades), any error, a cap or --no-spend ranks the whole request with MiniLM instead, and the note
    says so. The grader orders by its letters (worse, then better), the score breaking ties. info_out gets the paid
    ranker's cost info."""
    name, fn, note = ranker or get_ranker()
    topic = prompt.topic or DEFAULT_TOPIC
    keep = []
    dropped = 0
    sim_avoid: dict[str, list[float]] = {}
    sim_only: dict[str, list[float]] = {}
    if name == "embed":
        from .tourrank import embed_similarity
        texts = [cand_text(c) for c in cands]
        for a in prompt.avoid:
            sim_avoid[a] = embed_similarity(a, texts) if texts else []
        for o in prompt.only:
            sim_only[o] = embed_similarity(o, texts) if texts else []
    for i, c in enumerate(cands):
        if any(_matches(a, c) or (sim_avoid.get(a) and sim_avoid[a][i] >= 0.55) for a in prompt.avoid):
            dropped += 1
            continue
        if prompt.only and not any(_matches(o, c) or (sim_only.get(o) and sim_only[o][i] >= 0.45) for o in prompt.only):
            dropped += 1
            continue
        keep.append(c)
    if name in PAID:
        from .decisionrank import PREFILTER, Fallback
        _, efn, enote = get_ranker("embed")
        mrel = efn(topic, [cand_text(c) for c in keep]) if keep else []
        # MiniLM's order (by the same score) picks the places the API reads: its top PREFILTER only.
        order = sorted(range(len(keep)), key=lambda i: (-_score(keep[i], mrel[i], width), keep[i]["id"]))
        top = sorted(order[:PREFILTER])
        for i in top:
            keep[i]["_mscore"] = _score(keep[i], mrel[i], width)  # the grader cuts its round-2 boundary by it
        if progress:
            progress("grading" if name == "grades" else "ranking", 0, len(top),
                     f"{'grading' if name == 'grades' else 'judging'} {len(top)} places")
        try:
            if top:
                drel, info = fn(prompt.topic or None, [keep[i] for i in top], no_spend=no_spend)
            else:
                drel, info = [], {"usd": 0, "tokens": 0, "calls": 0, "seconds": 0, "cached": 0}
            rel = [0.0] * len(keep)
            for i, r in zip(top, drel):
                rel[i] = r
            for i in order[PREFILTER:]:
                keep[i]["_unjudged"] = PAID[name]
            if info_out is not None:
                info_out.update(info)
            asked = f"{len(top)} places" + (f" (MiniLM's top {PREFILTER} of {len(keep)})" if len(keep) > len(top) else "")
            if name == "grades":
                note = (f"{note}: {asked} graded, the top {info.get('round2', 0)} again against each other; "
                        f"{info['calls']} calls ({info.get('cached', 0)} grades from the cache), "
                        f"{info.get('tokensIn', 0):,} tokens in and {info.get('tokensOut', 0):,} out, "
                        f"${info['usd']:.4f}, {info['seconds']} s")
                if info.get("disagree"):
                    note += f"; the two rounds differ by more than one letter on {info['disagree']}"
                if info.get("nameFail"):
                    note += f"; {info['nameFail']} reasons named something not in the place's text and are not shown"
                if info.get("binderErrors"):
                    note += f"; {info['binderErrors']} grading calls failed (their places retried once)"
                if info.get("ungraded"):
                    note += f"; {info['ungraded']} got no grade (sorted last)"
            else:
                note = (f"{note}: {asked}, {info['calls']} asked and {info.get('cached', 0)} from the cache, "
                        f"{info['tokens']:,} tokens, ${info['usd']:.4f}, {info['seconds']} s")
            if info.get("summaryOnly"):
                from .decisionrank import FETCH_BUDGET_S
                note += (f"; {info['summaryOnly']} judged on their summary only (the article fetch passed its "
                         f"{FETCH_BUDGET_S:.0f} s budget)")
            if info.get("rate429"):
                note += f"; the API answered 429 {info['rate429']} times, so 4 calls ran at once instead of 8"
        except Fallback as e:
            if info_out is not None:
                info_out.update(fallback=getattr(e, "kind", "error"), fallbackMessage=str(e)[:300])
            for c in keep:
                for k in ("_dec", "_grade", "_gkey", "_unjudged"):
                    c.pop(k, None)
            note = f"{enote} (the {PAID[name]} was not used: {e})"
            name, rel = "embed", mrel
    else:
        rel = fn(topic, [cand_text(c) for c in keep]) if keep else []
    for c, r in zip(keep, rel):
        c["_rel"], c["_q"], c["score"] = r, _quality(c), _score(c, r, width)
    if info_out is not None:
        info_out["used"] = name
    if name == "grades":  # majority judgment: the worse letter, then the better; unread places last
        keep.sort(key=lambda c: (c.get("_gkey") or (9, 999, 999), -c["score"], c["id"]))
    else:
        keep.sort(key=lambda c: (-c["score"], c["id"]))
    msg = f"ranked by {note}"
    if prompt.avoid or prompt.only:
        msg += f"; {dropped} dropped by " + ", ".join([f"avoid “{a}”" for a in prompt.avoid] + [f"only “{o}”" for o in prompt.only])
    return keep, msg


def min_gap(length_m: float, n: int) -> float:
    return max(50.0, 0.5 * length_m / (n + 1)) if n else 0.0


SAME_STOP_M = 40.0  # two ticks closer than this (on the ground) are one stop, whatever the names say


def same_stop(c: dict, chosen: list[dict]) -> bool:
    """The guard against two entries for one place both being ticked (a heritage story beside the article on
    the same building): a candidate within SAME_STOP_M of a ticked stop both along the route and on the ground is
    that stop. Without coordinates, along the route and across it (the detours)."""
    def near(k):
        if abs(c["s"] - k["s"]) >= SAME_STOP_M:
            return False
        if None in (c.get("lat"), c.get("lon"), k.get("lat"), k.get("lon")):
            return abs((c.get("offRouteM") or 0) - (k.get("offRouteM") or 0)) < SAME_STOP_M
        return _dist(c, k) < SAME_STOP_M
    return any(near(k) or part_of(c, k) for k in chosen)


PART_OF_M = 100.0


def part_of(c: dict, k: dict) -> bool:
    """A place inside a ticked stop: c's name (two distinctive words or more, kind and part words set aside) is a
    phrase in k's introduction and the two are within PART_OF_M ("Benjamin Franklin Grave" beside Christ Church
    Burial Ground, whose introduction names Benjamin Franklin). Used at tick time only, never to merge."""
    if None in (c.get("lat"), c.get("lon"), k.get("lat"), k.get("lon")) or _dist(c, k) > PART_OF_M:
        return False
    w = [x for x in name_words(c["title"]) if x not in GENERIC_NAME_WORDS and x not in PART_WORDS]
    if len(w) < 2:
        return False
    lead = " ".join(name_words((k.get("text") or "")[:500]))
    return f" {' '.join(w)} " in f" {lead} "


def select(ranked: list[dict], n: int, length_m: float) -> list[dict]:
    """The top n by score with at least min_gap between them along the route; the gap halves (twice)
    when that leaves fewer than n."""
    chosen: list[dict] = []
    gap = min_gap(length_m, n)
    for _ in range(3):
        for c in ranked:
            if len(chosen) >= n:
                break
            if c in chosen:
                continue
            if all(abs(c["s"] - k["s"]) >= gap for k in chosen) and not same_stop(c, chosen):
                chosen.append(c)
        if len(chosen) >= n:
            break
        gap /= 2
    return chosen


MATCH_A = 2.0   # a theme match: "a real but minor link" or more
STRONG_A = 3.0  # a strong match keeps its tick closer to another one (down to a quarter of the gap)


def _judged(c: dict) -> bool:
    return bool(c.get("_dec") or c.get("_grade"))


def _match(c: dict) -> bool:
    if c.get("_grade"):
        return c["_grade"]["worse"] <= 1          # A or B in both gradings
    return (c.get("_dec") or {}).get("a", 0.0) >= MATCH_A


def _strong(c: dict) -> bool:
    if c.get("_grade"):
        return c["_grade"].get("g1") == "A" and c["_grade"].get("g2") == "A"   # A in both rounds
    return (c.get("_dec") or {}).get("a", 0.0) >= STRONG_A


def _worth(c: dict) -> float:
    if c.get("_grade"):
        w = (c["_grade"].get("worth") or (None,))[0]
        return 4.0 - "ABCDF".index(w) if w else -1.0
    return (c.get("_dec") or {}).get("c", 0.0)


def select_decisions(ranked: list[dict], n: int, length_m: float) -> tuple[list[dict], int]:
    """With a theme, under a paid ranker: (ticked, how many of them match the theme). A match is a >= 2 under
    Decisions, both letters A or B under the grader; a strong match a >= 3, or A twice.
    1. Matches in ranked order, spaced by the full gap.
    2. Too few: a strong match skipped for spacing keeps its tick if it is at least a quarter of the gap
       from every tick (the alternative would be a stop with no real link); marked "_close" for the why line.
       Under the grader an A/A place does so ahead of any B/B or weaker match, before the other matches.
    Never two ticks closer than SAME_STOP_M on the ground (same_stop).
    3. Still too few: fill (under Decisions the most notable places by c; under the grader the next places in
       grade order, the default-topic grade breaking ties), spaced by the gap, halved twice, never
       closer than a quarter of it; a fill with no real link is marked "_fill" for the why line.
    Candidates the API did not read come last, by score."""
    gap = min_gap(length_m, n)
    chosen: list[dict] = []

    def far(c, g):
        return all(abs(c["s"] - k["s"]) >= g for k in chosen) and not same_stop(c, chosen)

    def keep_close(c):
        near = min(chosen, key=lambda k: abs(c["s"] - k["s"]))
        c["_close"] = {"title": near["title"], "m": round(abs(c["s"] - near["s"])), "gap": round(gap)}
        chosen.append(c)

    judged = [c for c in ranked if _judged(c)]
    matches = [c for c in judged if _match(c)]
    if any(c.get("_grade") for c in judged):
        # Under the grader an A/A place keeps its tick ahead of a spaced B/B or worse, down to a quarter of the
        # gap: strong matches spaced, then strong matches close, then the other matches spaced.
        strong = [c for c in matches if _strong(c)]
        for c in strong:
            if len(chosen) < n and far(c, gap):
                chosen.append(c)
        for c in strong:
            if len(chosen) < n and c not in chosen and far(c, gap / 4):
                keep_close(c)
        for c in matches:
            if len(chosen) < n and c not in chosen and far(c, gap):
                chosen.append(c)
    else:
        for c in matches:
            if len(chosen) < n and far(c, gap):
                chosen.append(c)
        for c in matches:
            if len(chosen) < n and c not in chosen and _strong(c) and far(c, gap / 4):
                keep_close(c)
    # The fill: under the grader the grade order first (a C/A before a C/C before a D/B before an F/F), general
    # worth only among equal letters; under Decisions the most notable first (its a below 2 says little).
    if any(c.get("_grade") for c in judged):
        fill_key = lambda c: (c.get("_gkey") or (9, 999, 999), -_worth(c), -c["score"], c["id"])  # noqa: E731
    else:
        fill_key = lambda c: (-_worth(c), -c["score"], c["id"])  # noqa: E731
    pool = sorted((c for c in judged if c not in chosen), key=fill_key)
    pool += [c for c in ranked if not _judged(c)]
    g = gap
    for _ in range(3):
        for c in pool:
            if len(chosen) < n and c not in chosen and far(c, g):
                chosen.append(c)
        if len(chosen) >= n:
            break
        g /= 2
    for c in chosen:
        if not _match(c):
            c["_fill"] = True
    return chosen, sum(1 for c in chosen if _match(c))


def article(word: str) -> str:
    return "an" if word[:1].lower() in "aeiou" else "a"


def why(c: dict, topic: str, default: bool) -> str:
    kind = c.get("kind") or "place"
    off = round(c["offRouteM"])
    where = "on the route" if off < 15 else f"{off} m off the route"
    a_kind = f"{article(kind)} {kind}"
    if c.get("_dec"):  # ranked by the Decisions API: its answers only, never a fact it did not return
        from .decisionrank import why as dwhy
        return dwhy(c, None if default else topic, a_kind, where)
    if c.get("_grade"):  # the grader's own reason, when it names only what the place's text says
        from .graderank import why as gwhy
        return gwhy(c, None if default else topic, a_kind, where)
    if c.get("_unjudged"):
        from .decisionrank import PREFILTER
        who = c["_unjudged"] if isinstance(c["_unjudged"], str) else "Decisions ranker"
        return (f"Not read by the {who} (outside MiniLM's top {PREFILTER} for "
                f"“{(topic or DEFAULT_TOPIC)[:60]}”): {a_kind} {where}, ranked by source and closeness.")
    if default:
        return f"{a_kind.capitalize()} {where}, from {c['source']}; no topic was given, so it is ranked by source and closeness."
    # Words from the source's own text first; the kind label only when the text has none.
    own = ". ".join(x for x in (c["title"], c.get("description") or "", c.get("blurb") or "") if x)
    hit = matched_terms(topic, own)
    if hit:
        return f"Its text mentions “{'”, “'.join(hit[:3])}” from your prompt: {a_kind} {where}."
    hit = matched_terms(topic, kind)
    if hit:
        return f"Listed as {a_kind}, matching “{'”, “'.join(hit[:3])}” in your prompt; {where}."
    level = "close" if c.get("_rel", 0) >= 0.5 else "loosely related"
    tail = "; ranked up as one of the best-documented places on the route" if c.get("pageBytes", 0) >= 30000 and level != "close" else ""
    return f"Its description is {level} in meaning to “{topic[:60]}”: {a_kind} {where}{tail}."


def build(route_latlon: list[tuple[float, float]], mode: str, prompt_text: str, stop_count: int,
          sources=None, ranker=None, no_spend: bool = False, progress=None, lang: str = "en") -> dict:
    """Everything for `candidates` and `candidatesNote`. progress(stage, done, total, note) hears how far it got."""
    width = CORRIDOR_M.get(mode, 150.0)
    route = Route(route_latlon)
    merged, notes, timing, raw_count = gather(route, width, sources, progress, lang)
    return finish(merged, route, width, prompt_text, stop_count, notes, timing, raw_count, ranker, no_spend, progress,
                  lang)


def _with_progress(fn, progress) -> dict:
    import inspect
    try:
        return {"progress": progress} if progress and "progress" in inspect.signature(fn).parameters else {}
    except (TypeError, ValueError):
        return {}


# --- the label pipeline's sources (engine/ambient.py), for stops too ---------------------------------------------

END_VILLAGE_M = 1500.0   # a settlement this close to the route's start or end is its origin or destination village


def region_langs(cands: list[dict], lang: str = "en") -> list[str]:
    """The region's languages beside English and the viewer's: the scripts of the OSM names in the corridor (Greek
    names: "el"), when at least 3 say so."""
    from . import placenames as P
    count: dict[str, int] = {}
    for c in cands:
        g = P.guess_lang((c.get("tags") or {}).get("name") or c.get("title") or "")
        if g:
            count[g] = count.get(g, 0) + 1
    return [g for g, n in sorted(count.items(), key=lambda kv: -kv[1]) if n >= 3 and g not in ("en", P.norm_lang(lang))][:2]


def wikipedia_regional(route: Route, width: float, wl: str) -> list[dict]:
    """Geotagged pages on another language's Wikipedia inside the corridor, with their introduction (for the grader;
    the shown name and blurb come from localize_sources and the grader's "what")."""
    r0, spots = geo_circles(route.length, width)
    api = _wiki_api(wl)
    pages: dict[int, dict] = {}
    for s in spots[:GEO_MAX_REQUESTS]:
        lat, lon = route.at(s)
        d = _get_json("tour-wiki", api, {"action": "query", "list": "geosearch", "gscoord": f"{lat:.5f}|{lon:.5f}",
                                         "gsradius": int(r0), "gslimit": GEO_LIMIT, "gsnamespace": 0,
                                         "gsprimary": "primary", "format": "json"})
        for g in (d.get("query") or {}).get("geosearch") or []:
            pages.setdefault(g["pageid"], {"pageid": g["pageid"], "title": g["title"], "lat": g["lat"], "lon": g["lon"]})
    inside = []
    for pg in pages.values():
        s, off = route.locate(pg["lat"], pg["lon"])
        if off <= width:
            inside.append({**pg, "s": s, "off": off})
    meta, ext = {}, {}
    ids = [p["pageid"] for p in inside]
    for i in range(0, len(ids), 20):
        d = _get_json("tour-wiki", api, {"action": "query", "pageids": "|".join(map(str, ids[i:i + 20])),
                                         "prop": "pageprops|description|info|extracts", "ppprop": "wikibase_item",
                                         "exintro": 1, "explaintext": 1, "exlimit": 20, "format": "json",
                                         "formatversion": 2})
        for pg in (d.get("query") or {}).get("pages") or []:
            meta[pg["pageid"]] = pg
            ext[pg["pageid"]] = pg.get("extract") or ""
    out = []
    for p in inside:
        m = meta.get(p["pageid"], {})
        out.append({"id": f"wiki-{wl}-{p['pageid']}", "title": p["title"], "lat": p["lat"], "lon": p["lon"], "s": p["s"],
                    "offRouteM": p["off"], "source": "Wikipedia",
                    "sourceUrl": f"https://{wl}.wikipedia.org/wiki/" + p["title"].replace(" ", "_"),
                    "text": ext.get(p["pageid"], ""), "textLang": wl, "description": m.get("description") or "",
                    "descriptionLang": wl, "wikidata": (m.get("pageprops") or {}).get("wikibase_item"), "kind": None,
                    "tags": {"wikipedia": f"{wl}:{p['title']}"}, "pageBytes": int(m.get("length") or 0)})
    return out


def wikidata_around(route: Route, width: float) -> dict[str, dict]:
    """{QID: {lat, lon, sitelinks}} for the Wikidata items with coordinates inside the corridor."""
    r0, spots = geo_circles(route.length, width)
    items: dict[str, dict] = {}
    for s in spots[:GEO_MAX_REQUESTS]:
        lat, lon = route.at(s)
        q = ("SELECT ?item ?lat ?lon ?sitelinks WHERE { SERVICE wikibase:around { ?item wdt:P625 ?loc . "
             f'bd:serviceParam wikibase:center "Point({lon:.5f} {lat:.5f})"^^geo:wktLiteral . '
             f'bd:serviceParam wikibase:radius "{r0 / 1000:.2f}" . }} '
             "BIND(geof:latitude(?loc) AS ?lat) BIND(geof:longitude(?loc) AS ?lon) "
             "OPTIONAL { ?item wikibase:sitelinks ?sitelinks } }")
        d = _get_json("tour-wikidata", "https://query.wikidata.org/sparql", {"query": q, "format": "json"},
                      max_age_days=30, timeout=60)
        for b in (d.get("results") or {}).get("bindings") or []:
            items.setdefault(b["item"]["value"].rsplit("/", 1)[-1],
                             {"lat": float(b["lat"]["value"]), "lon": float(b["lon"]["value"]),
                              "sitelinks": int(float((b.get("sitelinks") or {}).get("value") or 0))})
    return {q: v for q, v in items.items() if route.locate(v["lat"], v["lon"])[1] <= width}


def wikidata_candidates(route: Route, width: float, lang: str = "en", langs=(), around=None, details=None) -> list[dict]:
    """The corridor's Wikidata items as candidates: the label (the viewer's language, else the region's), the
    description as their text, the instance-of labels as kinds (for not_a_place), their articles as the
    wikipedia tag (localize_sources finds the name in the viewer's language there)."""
    from . import ambient
    from . import placenames as P
    lang = P.norm_lang(lang)
    order = list(dict.fromkeys([lang, "en", *langs]))
    items = (around or wikidata_around)(route, width)
    if not items:
        return []
    det = (details or ambient.wikidata_details)(sorted(items), order)
    out = []
    for q, it in items.items():
        d = det.get(q) or {}
        labels, descs = d.get("labels") or {}, d.get("descriptions") or {}
        title = next((labels[x] for x in [*langs, lang, "en"] if labels.get(x)), None)
        if not title:
            continue
        dl = next((x for x in order if descs.get(x)), None)
        wl = next((x for x in order if (d.get("sitelinks") or {}).get(f"{x}wiki")), None)
        s, off = route.locate(it["lat"], it["lon"])
        out.append({"id": f"wd-{q}", "title": title, "lat": it["lat"], "lon": it["lon"], "s": s, "offRouteM": off,
                    "source": "Wikidata", "sourceUrl": f"https://www.wikidata.org/wiki/{q}",
                    "text": descs.get(dl, "") if dl else "", "textLang": dl, "description": descs.get(dl, "") if dl else "",
                    "descriptionLang": dl, "wikidata": q, "kind": None, "sitelinks": it.get("sitelinks", 0),
                    "tags": {"wikidata": q, **({"wikipedia": f"{wl}:{d['sitelinks'][wl + 'wiki']}"} if wl else {})}})
    return out


def history_texts(cands: list[dict], lang: str = "en", langs=(), details=None, extracts=None) -> int:
    """Churches, towers and other pins that came with no text of their own: their Wikidata description and the
    introduction of their article (the viewer's language, English, else the region's), so the grader and the card
    have something real. Nothing is written that the sources do not say. Returns how many got text."""
    from . import ambient
    from . import placenames as P
    lang = P.norm_lang(lang)
    order = list(dict.fromkeys([lang, "en", *langs]))
    need = [c for c in cands if not (c.get("text") or "").strip() and re.match(r"^Q\d+$", c.get("wikidata") or "")]
    if not need:
        return 0
    det = (details or ambient.wikidata_details)(sorted({c["wikidata"] for c in need}), order)
    want: dict[str, list] = {}
    for c in need:
        d = det.get(c["wikidata"]) or {}
        descs = d.get("descriptions") or {}
        dl = next((x for x in order if descs.get(x)), None)
        if dl:
            c["description"], c["descriptionLang"] = descs[dl], dl
            c["text"], c["textLang"] = descs[dl], dl
        wl = next((x for x in order if (d.get("sitelinks") or {}).get(f"{x}wiki")), None)
        if wl:
            want.setdefault(wl, []).append((c, d["sitelinks"][f"{wl}wiki"]))
    for wl, pairs in want.items():
        got = (extracts or ambient.extracts)(wl, sorted({t for _, t in pairs}))
        for c, t in pairs:
            if got.get(t):
                c["text"], c["textLang"] = got[t], wl
                c.setdefault("tags", {})["wikipedia"] = f"{wl}:{t}"
    return sum(1 for c in need if (c.get("text") or "").strip())


def end_village(c: dict, ends: list[tuple[float, float]]) -> bool:
    """The route's origin or destination village itself, when it has an article: a stop candidate like any place."""
    has_article = c.get("source") == "Wikipedia" or bool((c.get("tags") or {}).get("wikipedia"))
    return has_article and any(_dist(c, {"lat": la, "lon": lo}) <= END_VILLAGE_M for la, lo in ends)


def gather(route: Route, width: float, sources=None, progress=None, lang: str = "en") -> tuple[list[dict], list[str], dict, int]:
    """The candidates inside the corridor from every source, deduplicated: (merged, notes, timing, raw count).
    progress(stage, done, total, note), when given, hears how far each source has got."""
    notes, raw, timing = [], [], {}
    for name, fn in (sources or [("wikipedia", wikipedia), ("osm", overpass), ("heritage", heritage_sites)]):
        t0 = time.time()
        try:
            got, note = fn(route, width, **_with_progress(fn, progress))
        except Exception as e:  # one source down must not sink the list
            if getattr(e, "abort", False):  # the request changed or was cancelled: stop here
                raise
            got, note = [], f"{name} failed: {type(e).__name__}: {str(e)[:150]}"
        timing[name] = round(time.time() - t0, 1)
        raw += got
        notes.append(note)
        log(f"{note} ({timing[name]} s)")
    if sources is None:  # the label pipeline's sources too (2026-11-22: nothing was found in Thalames)
        langs = region_langs(raw, lang)
        for wl in langs:
            t0 = time.time()
            try:
                got = wikipedia_regional(route, width, wl)
                raw += got
                notes.append(f"Wikipedia ({wl}): {len(got)} geotagged pages inside the corridor")
            except Exception as e:  # noqa: BLE001
                if getattr(e, "abort", False):
                    raise
                notes.append(f"Wikipedia ({wl}) failed: {type(e).__name__}: {str(e)[:120]}")
            timing[f"wikipedia-{wl}"] = round(time.time() - t0, 1)
        t0 = time.time()
        try:
            got = wikidata_candidates(route, width, lang, langs)
            raw += got
            notes.append(f"Wikidata: {len(got)} items with coordinates inside the corridor")
        except Exception as e:  # noqa: BLE001
            if getattr(e, "abort", False):
                raise
            notes.append(f"Wikidata items failed: {type(e).__name__}: {str(e)[:120]}")
        timing["wikidata-items"] = round(time.time() - t0, 1)
    else:
        langs = []
    wp = [c for c in raw if c.get("wikidata")]
    if wp and (sources is None):
        t0 = time.time()
        if progress:
            progress("wikidata", 0, len(wp), f"Wikidata: what {len(wp)} places are")
        try:
            notes.append(wikidata_kinds(wp, lang))
        except Exception as e:
            if getattr(e, "abort", False):
                raise
            notes.append(f"Wikidata failed: {type(e).__name__}")
        timing["wikidata"] = round(time.time() - t0, 1)
    try:
        note = localize_sources(raw, lang)
        if note:
            notes.append(note)
    except Exception as e:  # names in the viewer's language must never sink the list
        if getattr(e, "abort", False):
            raise
        notes.append(f"names in the viewer's language failed: {type(e).__name__}")
    for c in raw:
        if not c.get("blurb"):
            # Only text in the viewer's language is shown; a Greek extract is for the grader (its "what" is English).
            shown = c.get("text") if (c.get("textLang") or lang) == lang else ""
            desc = c.get("description") if (c.get("descriptionLang") or lang) == lang else ""
            c["blurb"] = sentences(shown or "") or (desc or "").capitalize()
        if not c.get("kind"):
            c["kind"] = (c.get("description") or "").split(",")[0][:60] or "place"
    # Non-places go before the merge, so a real place cannot be merged into one and dropped with it (the USDA
    # Building into the Department of Agriculture's article).
    keep, dropped = [], []
    ends = [route.latlon[0], route.latlon[-1]]
    for c in raw:
        why = not_a_place(c)
        if why == "a settlement or administrative area" and end_village(c, ends):
            c["endVillage"] = True  # the destination (or origin) village itself, with an article: may be a stop
            why = None
        if why:
            c["_drop"] = why
            dropped.append(c)
        else:
            keep.append(c)
    keep = dedupe(keep)
    if sources is None:
        try:
            n = history_texts(keep, lang, langs)
            if n:
                notes.append(f"history from Wikidata and Wikipedia for {n} places with no text of their own")
        except Exception as e:  # noqa: BLE001
            if getattr(e, "abort", False):
                raise
            notes.append(f"history lookup failed: {type(e).__name__}: {str(e)[:120]}")
    LAST_DROPPED[:] = dropped
    if dropped:
        by: dict[str, int] = {}
        for c in dropped:
            by[c["_drop"]] = by.get(c["_drop"], 0) + 1
        notes.append(f"{len(dropped)} dropped as not places to stop (" +
                     ", ".join(f"{k} {v}" for k, v in sorted(by.items(), key=lambda kv: -kv[1])) + ")")
    return keep, notes, timing, len(raw)


def finish(merged: list[dict], route: Route, width: float, prompt_text: str, stop_count: int, notes: list[str],
           timing: dict, raw_count: int, ranker=None, no_spend: bool = False, progress=None, lang: str = "en") -> dict:
    """Rank, space and select the gathered candidates (the same candidates can be finished by two rankers)."""
    import copy
    merged = copy.deepcopy(merged)
    notes, timing = list(notes), dict(timing)
    pr = parse_prompt(prompt_text)
    n = pr.stop_count if pr.stop_count is not None else max(0, min(12, int(stop_count)))
    t0 = time.time()
    rinfo: dict = {}
    try:
        for c in merged:
            c["_lang"] = lang  # the grader writes its "what", rationales and names in it
        ranked, rnote = rank(merged, pr, width, ranker, no_spend, info_out=rinfo, progress=progress)
    finally:
        from .tourrank import release
        release()  # the model's ~150 MB go back between requests
    timing["rank"] = round(time.time() - t0, 1)
    ranked = ranked[:MAX_CANDIDATES]
    default = not pr.topic
    extra = []
    graded = any(c.get("_grade") for c in ranked)
    if graded and not default and sum(1 for c in ranked if _match(c)) < n:
        # Too few match: grade the places for general worth (the default topic, one seed) for the honest fill.
        from .graderank import add_worth
        try:
            add_worth(ranked, spend=rinfo.get("spend"))
        except Exception as e:  # noqa: BLE001 — the fill then goes by score
            extra.append(f"the fill could not be graded for general worth ({str(e)[:120]}); filled by score")
    if not default and any(_judged(c) for c in ranked):
        chosen, k = select_decisions(ranked, n, route.length)
        t = pr.topic[:60]
        if chosen and k == 0:
            extra.append(f"Nothing along this route has a real link to “{t}”; the ticked stops are its most notable places")
        elif k < len(chosen):
            extra.append(f"{k} of {len(chosen)} stops match “{t}”; the other {len(chosen) - k} "
                         f"{'is' if len(chosen) - k == 1 else 'are'} the route's most notable "
                         f"{'place' if len(chosen) - k == 1 else 'places'}")
    else:
        chosen = select(ranked, n, route.length)
    if graded:
        # The "what": round 2 already summarised its pool; the ticked stops and the next few that it did not
        # reach get theirs now, one call each. It replaces the blurb when present.
        from .graderank import WHAT_EXTRA, more_whats
        rest = [c for c in ranked if c not in chosen][:WHAT_EXTRA]
        try:
            _, st = more_whats(chosen + rest, spend=rinfo.get("spend"))
            fails = st.get("nameFail", 0) + rinfo.get("whatNameFail", 0)
            if fails:
                extra.append(f"{fails} summaries named something not in the place's text and are not shown")
        except Exception as e:  # noqa: BLE001 — the source's own blurbs stay
            extra.append(f"no further summaries ({str(e)[:120]})")
    named = localize_final(ranked, lang)
    if named:
        by_model = sum(1 for c in ranked if c.get("_nameBy") == "model")
        from .placenames import lang_name
        extra.append(f"{named} names put in {lang_name(lang)}: {by_model} by the grader's model, "
                     f"{named - by_model} transliterated")
    out = []
    order = ranked if graded else sorted(ranked, key=lambda c: -c["score"])
    for c in order:
        row = {"id": c["id"], "title": c["title"][:200], "lat": round(c["lat"], 6), "lon": round(c["lon"], 6),
               "s": round(c["s"], 1), "offRouteM": round(c["offRouteM"], 1), "kind": (c.get("kind") or "place")[:80],
               "source": c["source"], "sourceUrl": c["sourceUrl"], "blurb": (c.get("blurb") or "")[:400],
               "score": c["score"], "why": why(c, pr.topic, default), "selected": c in chosen,
               "alsoIn": c.get("alsoIn", [])}
        if c.get("titleOriginal"):
            row["titleOriginal"], row["titleLang"] = c["titleOriginal"][:200], c.get("titleLang")
        # Out to the place and back, by road (about 1.3 times the straight line): a stop that would add more than
        # min(30% of the route, 5 km) says so here; it is never dropped if ticked (engine/stopreach.py measures it).
        est = 2 * float(c.get("offRouteM") or 0) * DETOUR_ROAD_FACTOR
        if est > detour_limit(route.length):
            row["detourEstM"] = round(est)
            row["adds"] = f"adds about {km_text(est)}"
            row["why"] = row["why"].rstrip() + f" It adds about {km_text(est)} to the route."
        if c.get("_grade"):
            g = c["_grade"]
            row["grades"] = (g.get("g1") or "–") + (g.get("g2") or "")
            row["whyFromModel"] = bool(c.get("_whyModel"))
            if g.get("what"):
                row["sourceBlurb"], row["blurb"] = row["blurb"], g["what"][:400]
        out.append(row)
    from .placenames import norm_lang
    if norm_lang(lang) != "en" and out:
        extra.append(translate_rows(out, lang, rinfo.get("spend") if graded and not no_spend else None))
    if pr.stop_count is not None and pr.stop_count != stop_count:
        extra.append(f"the prompt asks for {pr.stop_count} stops, which overrides the count of {stop_count}")
    if pr.route_hints:
        extra.append("route preferences in the prompt (" + ", ".join(pr.route_hints) + ") do not change the route yet")
    if len(chosen) < n:
        extra.append(f"only {len(chosen)} of {n} stops could be proposed")
    note = "; ".join(notes + [rnote] + extra)
    return {"candidates": out, "note": note, "stopCount": n, "prompt": pr, "timing": timing, "rawCount": raw_count,
            "mergedCount": len(merged), "width": width,
            "decisions": {c["id"]: c["_dec"] for c in ranked if c.get("_dec")},
            "grades": {c["id"]: {k: v for k, v in c["_grade"].items() if k not in ("text",)}
                       for c in ranked if c.get("_grade")},
            "rankInfo": {k: v for k, v in rinfo.items() if k != "spend"}}
