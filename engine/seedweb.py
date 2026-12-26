"""The web stage of the seeding dry run (engine/seedarea.py): a few web lookups (engine/weblookup.py) after
the free ranking and before grading, only when the plan has unjudged criteria or names a web source, and only with
JE_PARALLEL=1. Two uses (2026-11-25):

- Atlas Obscura's listing pages for the area's main towns (fetch, settle "scroll"; 4 an hour is the ceiling, so 3
  pages a run). Their place names are matched to our candidates by name near the town; a listed place we do not
  hold is placed by Nominatim with the town and added with source "web". The signal is the fact of the listing,
  with the listing page as evidence. Their descriptions are theirs: never copied into a blurb or a why; the grader
  may read the one line for judging only (`_judgeText`, not written to the file).
- Google searches built from the shaping text and the area's towns (up to 6): titles, URLs and snippets kept as
  evidence; a candidate named in a result, within its town, gains "named in web results for this prompt" with the
  count of independent results (distinct sites) naming it.
"""
from __future__ import annotations

import math
import re
from urllib.parse import urlparse

from . import seedarea as SA
from . import tourstops as TS

AO_LISTING = "https://www.atlasobscura.com/things-to-do/{slug}"
AO_PAGES = 9                  # a run's Atlas Obscura listings, plain fetches (12 an hour; 3 kept spare)
SEARCHES = 6
TOWN_M = 12000.0              # a listed or named place matches a candidate of the same name within this of the town
NEAR_M = 400.0                # a listed place placed by Nominatim matches a candidate this close with a like name
PLACE_LINE = re.compile(r"^[A-Z][A-Z .'’&-]+, [A-Z][A-Z .]+$")
WEB_FIELD = "web results naming the place"


def town_parts(t) -> dict:
    """A town as {name, region, abbr, lat, lon}: a dict from engine/seedstage.area_towns, or a plain name (the dry
    run's fixed lists, all in California)."""
    if isinstance(t, dict):
        return {"name": t.get("name") or "", "region": t.get("region") or "", "abbr": t.get("abbr"),
                "lat": t.get("lat"), "lon": t.get("lon")}
    return {"name": str(t), "region": "California", "abbr": "CA", "lat": None, "lon": None}


def where(t: dict, short: bool = False) -> str:
    """"Pasadena, CA" (short, for a query or a Places location) or "Pasadena, California"."""
    reg = (t.get("abbr") if short and t.get("abbr") else t.get("region")) or ""
    return f"{t['name']}, {reg}" if reg else t["name"]


def ao_slug(town: str, state: str = "california") -> str:
    return re.sub(r"[^a-z0-9]+", "-", f"{town} {state}".lower()).strip("-")


def parse_ao_listing(text: str) -> list[dict]:
    """[{name, town, line}] from an Atlas Obscura listing page's text: each card reads "TOWN, STATE", the place's
    name, then its one line. `line` is for judging only."""
    lines = [x.strip() for x in (text or "").split("\n") if x.strip()]
    out, seen = [], set()
    for i, x in enumerate(lines[:-1]):
        if PLACE_LINE.match(x) and not PLACE_LINE.match(lines[i + 1]):
            name = lines[i + 1]
            if name.lower() in seen or len(name) > 120:
                continue
            seen.add(name.lower())
            line = lines[i + 2] if i + 2 < len(lines) and not PLACE_LINE.match(lines[i + 2]) else ""
            out.append({"name": name, "town": x.split(",")[0].title(), "line": line[:300]})
    return out


def _like(a: str, b: str) -> bool:
    return TS.same_name(a, b) or TS.same_place_name(a, b) or SA.same_core(a, b) or \
        TS.norm_name(a).replace("the ", "") == TS.norm_name(b).replace("the ", "")


def match_near(name: str, cands: list[dict], at: tuple[float, float], within: float) -> dict | None:
    best = None
    for c in cands:
        if _like(name, c["title"]) or (c.get("titleOriginal") and _like(name, c["titleOriginal"])):
            d = SA.haversine(at, (c["lat"], c["lon"]))
            if d <= within and (best is None or d < best[0]):
                best = (d, c)
    return best[1] if best else None


def add_evidence(c: dict, url: str | None, title: str, kind: str, **more) -> None:
    """One piece of evidence: {url, title, kind} (+ site, displayedUrl, query for a search result). A linkless
    search result (url null: Google gives the signed-out profile no links) keeps its site and breadcrumb."""
    ev = c.setdefault("web", [])
    if not any(e["url"] == url and e["title"] == title and e["kind"] == kind for e in ev):
        ev.append({"url": url, "title": title, "kind": kind, **{k: v for k, v in more.items() if v}})


def atlas_stage(cands: list[dict], e: SA.Ellipse, towns: list[str], lookup, geocode, notes: dict) -> list[dict]:
    """Fetch the towns' listings, match or place each listed place; returns the candidates added (source "web")."""
    added: list[dict] = []
    st = notes.setdefault("atlasObscura", {"pages": [], "listed": 0, "matched": 0, "added": 0, "outside": 0,
                                           "unplaced": 0})
    for t in towns[:AO_PAGES]:
        tp = town_parts(t)
        town = tp["name"]
        url = AO_LISTING.format(slug=ao_slug(town, tp["region"] or "california"))
        # settle idle: a listing's first 10 cards are in its text either way, and scrolling loads no more (the
        # manager, 2026-11-25: plain fetches, 12 an hour, not the 4 scroll reads)
        env = lookup.fetch(url, settle="idle")
        if not env.get("ok"):
            st["pages"].append({"town": town, "url": url, "error": (env.get("error") or {}).get("code")})
            if lookup.stoppedBy:
                break
            continue
        moved = ao_slug(town, tp["region"] or "california") not in str(env.get("finalUrl") or url)   # a missing listing redirects to the home page
        if (env.get("status") and int(env["status"]) != 200) or moved:   # no listing for this town: a result
            st["pages"].append({"town": town, "url": url, "status": env.get("status"), "items": 0,
                                **({"redirectedTo": env.get("finalUrl"), "note": "no listing (redirected)"} if moved else {})})
            continue
        items = parse_ao_listing(env.get("text") or "")
        page = {"town": town, "url": env.get("finalUrl") or url, "status": env.get("status"), "title": env.get("title"),
                "items": len(items), "matched": 0, "added": 0, "outside": 0, "unplaced": 0,
                "fromCache": bool(env.get("fromCache")), "warnings": env.get("warnings") or []}
        st["pages"].append(page)
        before = {k: st[k] for k in ("matched", "added", "outside", "unplaced")}
        _match_items(items, tp, env, url, cands, added, e, geocode, st)
        for k in before:
            page[k] = st[k] - before[k]
    return added


def _match_items(items, tp, env, url, cands, added, e, geocode, st) -> None:
    """Each listed place matched to a candidate near the town, else placed by Nominatim and matched there, else
    added (source "web") when it is inside the area."""
    town = tp["name"]
    centre = {"lat": tp["lat"], "lon": tp["lon"]} if tp.get("lat") is not None else geocode(where(tp))
    for it in items:
        st["listed"] += 1
        c = match_near(it["name"], cands + added, (centre["lat"], centre["lon"]), TOWN_M) if centre else None
        if c is None:
            g = geocode(f"{it['name']}, {it['town']}, {tp['region']}" if tp["region"] else f"{it['name']}, {it['town']}")
            if not g:
                st["unplaced"] += 1
                continue
            if not e.contains(g["lat"], g["lon"]):
                st["outside"] += 1
                continue
            c = match_near(it["name"], cands + added, (g["lat"], g["lon"]), NEAR_M)
            if c is None:
                c = {"id": short_place_id("web-ao-", it["name"]),
                     "title": it["name"], "lat": g["lat"], "lon": g["lon"], "source": "web", "sourceUrl": url,
                     "kind": "place", "kinds": ["place"], "blurb": "Listed by Atlas Obscura.", "sitelinks": 0,
                     "atlasObscura": False, "heritage": False, "alsoIn": [], "placedBy": g.get("source"),
                     "detourM": e.detour_m(g["lat"], g["lon"])}
                added.append(c)
                st["added"] += 1
            else:
                st["matched"] += 1
        else:
            st["matched"] += 1
        c["atlasObscuraListed"] = c["atlasObscura"] = True   # the plan's atlasObscura signal: P7772 or listed
        c["_judgeText"] = f"Atlas Obscura lists it: {it['line']}" if it["line"] else "Atlas Obscura lists it."
        add_evidence(c, env.get("finalUrl") or url, env.get("title") or "", "listing", town=town)


def _site(result: dict) -> str:
    """The result's site: its URL's host, else (a linkless result, url null) its displayedUrl breadcrumb's."""
    from .weblookup import site_of
    return site_of(result)


def names_in(text: str, name: str) -> bool:
    """The place's name in a result's title or snippet, as a whole phrase (a short or generic name never counts)."""
    n = TS.norm_name(name)
    if len(n) < 5 or not TS.distinctive(name):
        return False
    if len(n.split()) == 1:   # one word ("Bistro", "Joy"): only as written, capitalised, a whole word
        return re.search(r"(?<![\w])" + re.escape(name.strip()) + r"(?![\w])", text or "") is not None
    return re.search(r"(?<![a-z0-9])" + re.escape(n) + r"(?![a-z0-9])", TS.norm_name(text)) is not None


def search_stage(cands: list[dict], towns: list[str], prompt: str, lookup, geocode, notes: dict) -> None:
    """Up to SEARCHES searches ("<prompt> <town> CA"), the results kept as evidence; a candidate named in a result,
    within TOWN_M of that town, gains webNamed (distinct sites naming it) and the results as its `web` evidence.
    A search that fails as parse_failed ends the searches of this run (Google's page could not be read: sending more
    loads Google from the home IP for nothing)."""
    st = notes.setdefault("search", {"queries": [], "results": 0, "named": 0})
    for t in towns[:SEARCHES]:
        tp = town_parts(t)
        q = f"{prompt} {tp['name']} {tp.get('abbr') or tp['region']}".strip()
        env = lookup.search(q)
        code = (env.get("error") or {}).get("code")
        st["queries"].append({"q": q, "ok": bool(env.get("ok")), "error": code,
                              "results": len(env.get("results") or []), "fromCache": bool(env.get("fromCache")),
                              "linkless": sum(1 for r in env.get("results") or [] if not r.get("url")),
                              "warnings": env.get("warnings") or []})
        if not env.get("ok"):
            if lookup.stoppedBy or code in ("parse_failed", "off", "paced"):
                st["stopped"] = code if not lookup.stoppedBy else lookup.stoppedBy
                break
            continue
        centre = {"lat": tp["lat"], "lon": tp["lon"]} if tp.get("lat") is not None else geocode(where(tp))
        near = [c for c in cands if centre and SA.haversine((centre["lat"], centre["lon"]), (c["lat"], c["lon"])) <= TOWN_M]
        for r in env.get("results") or []:
            if r.get("missingTerms"):
                continue
            if not singles_out(r):      # a map, directory, listing, booking or social page names everyone
                st["notCounted"] = st.get("notCounted", 0) + 1
                continue
            st["results"] += 1
            text = f"{r.get('title') or ''} {r.get('snippet') or ''}"
            for c in near:
                # the place's own website naming itself is not a mention by anyone else (Plate 38, 2026-11-25)
                own = (c.get("tags") or {}).get("website")
                if own and _site({"url": own}) == _site(r):
                    continue
                if names_in(text, c["title"]):
                    sites = c.setdefault("_webSites", set())
                    sites.add(_site(r))
                    add_evidence(c, r.get("url"), r.get("title") or "", "search result",
                                 site=_site(r), displayedUrl=r.get("displayedUrl"), query=q)
                    c["_judgeText"] = ((c.get("_judgeText") or "") + f" A web result: {r.get('title') or ''}: "
                                       f"{(r.get('snippet') or '')[:200]}").strip()
    for c in cands:
        if c.get("_webSites"):
            c["webNamed"] = len(c.pop("_webSites"))
            st["named"] += 1


def web_criteria(plan: dict, cands: list[dict]) -> dict:
    """The plan's unjudged criteria become judged by web results for the places that have such evidence, and stay
    unjudged for the rest (the plan says how many)."""
    n = sum(1 for c in cands if c.get("webNamed"))
    if not n:
        return plan
    plan = dict(plan)
    crit = []
    for c in plan.get("criteria") or []:
        if not c.get("judgedBy"):
            c = {**c, "judgedByWeb": WEB_FIELD, "webPlaces": n,
                 "note": f"judged by {WEB_FIELD} for {n} places only; unjudged for the rest"}
        crit.append(c)
    plan["criteria"] = crit
    plan["warning"] = (plan.get("warning") or "") + (f" Web results name {n} candidates: for those only, "
                                                     f"{', '.join(plan.get('unjudged') or [])} rest on what the results say.")
    return plan


def km(m: float) -> str:
    return f"{m / 1000:.1f} km" if m >= 1000 else f"{math.floor(m)} m"


# --- Parallel Places and Decisions (la-dinners-parallel) ---------------------------------------------------------
#
# The manager, 2026-11-25: Parallel. Places in advanced mode for
# the plan's kinds of place over the area's towns (what in the query, where in the location; "cheap" and "best" left
# out, as Parallel's guidance says); each place has coordinates, a price level and a rating tier where known. Matched
# to our candidates by name and nearness, else added as source "parallel" at its own coordinates. Then "cheap" is
# judged by the price level and "delicious" by the rating tier, per place where it has them. One Decisions request asks,
# for the top candidates, whether each is independent and whether it is inexpensive. Their descriptions are not shown
# (their terms: see engine/weblookup.py); the facts are.

PARALLEL_KINDS_MAX = 3
PARALLEL_MATCH_M = 200.0
RATING_TIER = {"fair": 0.25, "good": 0.5, "great": 0.75, "excellent": 1.0}
PRICE_WORDS = {"free": 0, "inexpensive": 1, "cheap": 1, "moderate": 2, "expensive": 3, "very expensive": 4,
               "very_expensive": 4}
DECISION_TOP = 50     # two questions a place, 100 in all: Decisions' most a request, the same $0.001
PARALLEL_FIELD_PRICE = "price level from Parallel Places"
PARALLEL_FIELD_RATING = "rating tier from Parallel Places"


def price_level(p: dict) -> int | None:
    """A Places result's price level as 0..4, from whichever field and form it comes in (the docs name the fact, not
    its field): an integer, "$$", or a word."""
    for k in ("price_level", "priceLevel", "price"):
        v = p.get(k)
        if v is None or v == "":
            continue
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return int(max(0, min(4, v)))
        s = str(v).strip().lower()
        if s and set(s) == {"$"}:
            return min(4, len(s))
        if s.replace("price_level_", "") in PRICE_WORDS:
            return PRICE_WORDS[s.replace("price_level_", "")]
        if s.isdigit():
            return int(max(0, min(4, int(s))))
    return None


def place_kinds(plan: dict) -> list[str]:
    """Up to PARALLEL_KINDS_MAX kinds of place to ask for, from the plan (never "cheap", "best" or the like)."""
    ks = [k.get("kind") for k in plan.get("kindsNeeded") or []] + list(plan.get("favourKinds") or [])
    out = []
    for k in ks:
        k = re.sub(r"\b(cheap|best|top|delicious|affordable|good|great|inexpensive)\b", "", str(k or ""), flags=re.I).strip()
        if k and k.lower() not in [x.lower() for x in out]:
            out.append(k)
    return out[:PARALLEL_KINDS_MAX] or ["restaurant"]


def parallel_stage(cands: list[dict], e, plan: dict, towns: list[str], lookup, notes: dict) -> list[dict]:
    """Places for each kind in each town (advanced mode); returns the candidates added (source "parallel")."""
    st = notes.setdefault("parallelPlaces", {"requests": [], "places": 0, "matched": 0, "added": 0, "outside": 0})
    added: list[dict] = []
    for t in towns:
        tp = town_parts(t)
        town = tp["name"]
        for kind in place_kinds(plan):
            env = lookup.places(kind, location=where(tp, short=True), mode="advanced", max_results=20)
            st["requests"].append({"town": town, "query": kind, "ok": bool(env.get("ok")),
                                   "error": (env.get("error") or {}).get("code"), "results": len(env.get("results") or []),
                                   "fromCache": bool(env.get("fromCache"))})
            if not env.get("ok"):
                if lookup.stoppedBy or (env.get("error") or {}).get("code") in ("capped", "no_key", "off", "held"):
                    st["stopped"] = lookup.stoppedBy or env["error"]["code"]
                    return added
                continue
            for p in env.get("results") or []:
                lat, lon = p.get("latitude"), p.get("longitude")
                if lat is None or lon is None or not p.get("name"):
                    continue
                p = {**p, "name": place_name(p["name"])}
                st["places"] += 1
                if not e.contains(lat, lon):
                    st["outside"] += 1
                    continue
                c = match_near(p["name"], cands + added, (lat, lon), PARALLEL_MATCH_M)
                if c is None:
                    c = {"id": short_place_id("par-", p["name"]), "title": p["name"],
                         "lat": lat, "lon": lon, "source": "parallel", "sourceUrl": p.get("url") or "https://parallel.ai/",
                         "kind": kind, "kinds": [kind], "blurb": f"A {kind} found by Parallel Places.", "sitelinks": 0,
                         "atlasObscura": False, "heritage": False, "alsoIn": [], "detourM": e.detour_m(lat, lon)}
                    added.append(c)
                    st["added"] += 1
                elif c.get("parallel"):
                    continue          # already met under another kind or town
                else:
                    st["matched"] += 1
                c["parallel"] = {"priceLevel": price_level(p), "rating": p.get("rating") if p.get("rating") in RATING_TIER else None,
                                 "hoursKnown": bool(p.get("opening_hours")), "url": p.get("url"), "query": kind, "town": town}
                add_evidence(c, p.get("url"), p["name"], "places", site="Parallel Places", town=town)
    return added


def short_place_id(prefix: str, name: str) -> str:
    """An id from a place's name that tourd accepts (at most 40 characters, [A-Za-z0-9_-]), stable for the name."""
    slug = re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-") or "place"
    cid = prefix + slug
    if len(cid) <= 40:
        return cid
    import hashlib
    return f"{cid[:31]}-{hashlib.sha1(cid.encode('utf-8')).hexdigest()[:8]}"


def place_name(name: str) -> str:
    """A Places name without a trailing " | Town" or " | Town, CA" (listing sites' suffix: "Chubby Don | Arcadia")."""
    parts = [x.strip() for x in re.split(r"\s+\|\s+", str(name or "")) if x.strip()]
    return parts[0] if parts else str(name or "").strip()


def parallel_parts(c: dict) -> dict:
    """The score's parts from Parallel's facts: cheap (price level 1 of 4: 1.0 ... 4 of 4: 0.0) and rated (the tier),
    each only where the place has it."""
    p = c.get("parallel") or {}
    out = {}
    if p.get("priceLevel") is not None:
        out["cheap"] = round(1.0 - max(0, p["priceLevel"] - 1) / 3, 4)
    if p.get("rating"):
        out["rated"] = RATING_TIER[p["rating"]]
    return out


def parallel_criteria(plan: dict, cands: list[dict]) -> dict:
    """cheap judged by the price level, delicious by the rating tier, for the places that have them (counted); the
    unjudged warning stays for the rest."""
    np_ = sum(1 for c in cands if (c.get("parallel") or {}).get("priceLevel") is not None)
    nr = sum(1 for c in cands if (c.get("parallel") or {}).get("rating"))
    plan = dict(plan)
    crit = []
    for cr in plan.get("criteria") or []:
        a = cr.get("asks", "").lower()
        if re.search(r"cheap|inexpensive|afford|price|budget", a) and np_:
            cr = {**cr, "judgedByParallel": PARALLEL_FIELD_PRICE, "parallelPlaces": np_,
                  "note": f"judged by the {PARALLEL_FIELD_PRICE} for {np_} places; unjudged for the rest"}
        elif re.search(r"delicious|tast|good|quality|flavou?r", a) and nr:
            cr = {**cr, "judgedByParallel": PARALLEL_FIELD_RATING, "parallelPlaces": nr,
                  "note": f"judged by the {PARALLEL_FIELD_RATING} for {nr} places; unjudged for the rest"}
        crit.append(cr)
    plan["criteria"] = crit
    plan["warning"] = (plan.get("warning") or "") + (
        f" Parallel Places gives a price level for {np_} candidates and a rating tier for {nr}: for those only, "
        "cheap rests on the price level and delicious on the rating tier."
        " The chain list is only as good as the map's brand tags: a chain that no map entry in the area tags as a "
        "brand passes as one of a kind."
        " The grade sorts before the score: a graded place ranks above an ungraded or lower-graded one that scores "
        "higher.")
    return plan


def decisions_stage(cands: list[dict], lookup, notes: dict, top: int = DECISION_TOP,
                    area_label: str = "the San Gabriel Valley and the east of Los Angeles, California",
                    region: str = "California") -> None:
    """ONE Decisions request for the top `top` places to eat: is each independent (one of a kind), is it inexpensive.
    The answers (probabilities) and the citations' URLs are kept beside the Places fields."""
    pick = [c for c in sorted(cands, key=lambda c: (-c.get("score", 0.0), c["id"]))][:top]
    if not pick:
        return
    town = lambda c: (c.get("parallel") or {}).get("town") or ""  # noqa: E731
    state = {"area": area_label,
             "places": [{"key": f"p{i}", "name": c["title"], "town": town(c)} for i, c in enumerate(pick)]}
    qs = {}
    for i, c in enumerate(pick):
        at = f" in {town(c)}, {region}" if town(c) and region else (f" in {town(c)}" if town(c) else "")
        qs[f"p{i}_independent"] = {"type": "noul", "instructions": f"Is {c['title']}{at} an independent, one-of-a-kind "
                                   "restaurant rather than a branch of a chain?"}
        qs[f"p{i}_inexpensive"] = {"type": "noul", "instructions": f"Is {c['title']}{at} inexpensive for dinner "
                                   "(a typical dinner for one under about 20 US dollars)?"}
    env = lookup.decisions(state, qs)
    notes["parallelDecisions"] = {"places": len(pick), "questions": len(qs), "ok": bool(env.get("ok")),
                                  "error": (env.get("error") or {}).get("code"), "fromCache": bool(env.get("fromCache"))}
    if not env.get("ok"):
        return
    ans = env.get("answers") or {}
    cits = [x for x in env.get("citations") or [] if isinstance(x, dict) and x.get("url")]
    cites = [x["url"] for x in cits]
    refused = 0
    cited = 0
    for i, c in enumerate(pick):
        d = {}
        for q in ("independent", "inexpensive"):
            a = ans.get(f"p{i}_{q}") or {}
            if a.get("type") == "noul" and isinstance(a.get("noul"), (int, float)):
                d[q] = round(float(a["noul"]), 3)
            else:
                refused += 1
        c["decisions"] = {**d, "source": "Parallel Decisions"}
        sites = cited_by(c, cits)
        if sites:
            c["citedBy"] = sites
            cited += 1
            for x in cits:
                if _site({"url": x["url"]}) in sites:
                    add_evidence(c, x["url"], x.get("title") or "", "decisions citation", site=_site({"url": x["url"]}))
    notes["parallelDecisions"].update(refusals=refused, citations=cites[:30], placesCited=cited)


# Hosts whose naming a place singles nothing out: maps, directories and listings, booking and delivery, social pages
# (the manager, 2026-11-25). The same list holds for a Decisions citation and for "named by sites in results".
NOT_SINGLING_OUT = (
    "maps.apple.com", "maps.google.com", "yelp.com", "tripadvisor.com", "opentable.com", "doordash.com",
    "ubereats.com", "grubhub.com", "postmates.com", "seamless.com", "toasttab.com", "resy.com", "exploretock.com",
    "yellowpages.com", "mapquest.com", "foursquare.com", "zomato.com", "menupages.com", "allmenus.com",
    "restaurantji.com", "restaurantguru.com", "facebook.com", "instagram.com", "tiktok.com", "x.com", "twitter.com",
    "linkedin.com", "pinterest.com", "nextdoor.com",
)


def singles_out(result: dict) -> bool:
    """Whether a result or citation's host can single a place out (not a map, directory, listing, booking, delivery
    or social site; google.com/maps counted as a map). result: {url} or {displayedUrl}."""
    site = _site(result)
    if not site:
        return False
    if any(site == h or site.endswith("." + h) for h in NOT_SINGLING_OUT):
        return False
    path = str(result.get("url") or result.get("displayedUrl") or "").lower()
    if (site == "google.com" or site.endswith(".google.com")) and ("/maps" in path or "› maps" in path):
        return False
    return True


def cited_by(c: dict, citations: list[dict]) -> list[str]:
    """The sites among a Decisions request's citations (shared by all its questions) that single this place out: the
    citation's title names the place (names_in) or its URL carries the place's name as a slug; the place's own
    website does not count. Their URL and title only (never an excerpt)."""
    own = _site({"url": (c.get("tags") or {}).get("website") or (c.get("parallel") or {}).get("url") or ""})
    n = TS.norm_name(c["title"])
    slugs = {re.sub(r"[^a-z0-9]+", "-", n).strip("-"),                       # "villa-s-tacos"
             re.sub(r"[^a-z0-9]+", "-", re.sub(r"['’]", "", str(c["title"]).lower())).strip("-")}   # "villas-tacos"
    slugs = {x for x in slugs if len(x) >= 6}
    out = []
    for x in citations:
        site = _site({"url": x.get("url") or ""})
        if not site or (own and site == own) or not singles_out({"url": x.get("url") or ""}):
            continue
        u = (x.get("url") or "").lower()
        uslug = re.sub(r"[^a-z0-9]+", "-", u)
        if names_in(x.get("title") or "", c["title"]) or any(x_ in uslug for x_ in slugs):
            if site not in out:
                out.append(site)
    return out
