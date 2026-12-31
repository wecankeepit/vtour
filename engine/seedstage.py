"""Area-first stop candidates for a live request (tourd's candidates stage under JE_SEED_MODE=area) and for the
seeding dry run (qa/seed_dryrun.py): the one pipeline both use. The owner, 2026-11-25: area-first replaces the corridor
method in the wizard; his stop count is a "target the route must hit". The contract the request carries is in
docs/VTOUR-GENERATE.md ("Area-first stop candidates in the request").

seed() runs, in order: the area (engine/seedarea.py), the plan (one cached grader-model call per prompt), the
candidates from the whole area (OSM, Wikidata, Wikipedia; or the plan's own kinds from OSM), English names, the
plan checked against the data, each place's position along the direct route, the free scoring (MiniLM, under
cpu.lock), the lookups when the plan asks for what open data cannot judge (onebrowser and Parallel behind their own
switches and caps; engine/seedweb.py), the letter grader on the free top 80, the signal places and the best near the
direct route, under the standing caps, then the final order. Nothing waits on a lookup or a cap: a stage skipped or
cut short is named in `warnings`.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import time
from pathlib import Path

from . import net
from . import seedarea as SA
from . import tourstops as TS

STAGE_NAMES = {"area": "Finding the area", "gather": "Gathering places (OpenStreetMap, Wikidata)",
               "plan": "Reading the request", "score": "Scoring {n} places", "lookup": "Looking up ({provider})",
               "grade": "Grading", "choose": "Choosing routes"}
TOWNS_MAX = 6            # towns a lookup stage asks about (searches and Places requests: one each, per kind)
ATLAS_TOWNS_MAX = 9      # Atlas Obscura listings read (plain fetches)
ID_MAX = 40              # tourd's selectedStopIds rule: at most 40 characters, [A-Za-z0-9_-]
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


def log(m: str) -> None:
    print(f"[seedstage] {m}", flush=True)


def short_id(cid: str) -> str:
    """A candidate id tourd accepts (at most ID_MAX characters of [A-Za-z0-9_-]): a longer or odd one keeps its
    prefix and start and ends in a short hash of the whole, so it stays unique and stable."""
    cid = str(cid)
    if ID_RE.match(cid):
        return cid
    clean = re.sub(r"[^A-Za-z0-9_-]+", "-", cid).strip("-")
    h = hashlib.sha1(cid.encode("utf-8")).hexdigest()[:8]
    return f"{clean[:ID_MAX - 9]}-{h}"


def free_gb() -> float:
    from .tourroute import free_memory_mb
    mb = free_memory_mb()
    return (mb or 99999) / 1024


# --- towns in the area (for the lookups) ---------------------------------------------------------------------------

def area_towns(e: SA.Ellipse, n: int = TOWNS_MAX, post=None, reverse=None) -> list[dict]:
    """The area's largest towns and cities (OSM place nodes inside the ellipse, by population), each {name, region,
    country, abbr, lat, lon}: what a lookup names as "where" (never the tour's A or B). The region (US state, else
    country) comes from Nominatim's reverse geocode (generic User-Agent, cached a year)."""
    s, w, nth, ea = e.bbox()
    q = (f"[out:json][timeout:25];node[place~\"^(city|town)$\"][name]({s:.5f},{w:.5f},{nth:.5f},{ea:.5f});"
         "out tags;out center;")
    cp = net.cache_path("seed-towns", q)
    els = None
    if cp.exists() and time.time() - cp.stat().st_mtime < 30 * 86400:
        try:
            els = json.loads(cp.read_text(encoding="utf-8"))
        except ValueError:
            els = None
    if els is None:
        import requests
        post = post or (lambda body: requests.post(TS.OVERPASS_LOCAL, data={"data": body}, timeout=45,
                                                   headers={"User-Agent": TS.UA}))
        r = post(q)
        r.raise_for_status()
        els = [x for x in r.json().get("elements", []) if x.get("lat") is not None]
        net.write_atomic(cp, json.dumps(els))
    places = []
    for x in els:
        if not e.contains(x["lat"], x["lon"]):
            continue
        t = x.get("tags") or {}
        try:
            pop = int(re.sub(r"[^0-9]", "", str(t.get("population") or "0")) or 0)
        except ValueError:
            pop = 0
        places.append({"name": t.get("name:en") or t.get("name"), "lat": x["lat"], "lon": x["lon"], "pop": pop,
                       "city": t.get("place") == "city"})
    places.sort(key=lambda p: (-p["pop"], not p["city"], p["name"]))
    out = []
    for p in places[:n]:
        reg = (reverse or _reverse)(p["lat"], p["lon"])
        out.append({**{k: p[k] for k in ("name", "lat", "lon")}, **reg})
    return out


US_STATES = {"Alabama": "AL", "Alaska": "AK", "Arizona": "AZ", "Arkansas": "AR", "California": "CA", "Colorado": "CO",
             "Connecticut": "CT", "Delaware": "DE", "Florida": "FL", "Georgia": "GA", "Hawaii": "HI", "Idaho": "ID",
             "Illinois": "IL", "Indiana": "IN", "Iowa": "IA", "Kansas": "KS", "Kentucky": "KY", "Louisiana": "LA",
             "Maine": "ME", "Maryland": "MD", "Massachusetts": "MA", "Michigan": "MI", "Minnesota": "MN",
             "Mississippi": "MS", "Missouri": "MO", "Montana": "MT", "Nebraska": "NE", "Nevada": "NV",
             "New Hampshire": "NH", "New Jersey": "NJ", "New Mexico": "NM", "New York": "NY", "North Carolina": "NC",
             "North Dakota": "ND", "Ohio": "OH", "Oklahoma": "OK", "Oregon": "OR", "Pennsylvania": "PA",
             "Rhode Island": "RI", "South Carolina": "SC", "South Dakota": "SD", "Tennessee": "TN", "Texas": "TX",
             "Utah": "UT", "Vermont": "VT", "Virginia": "VA", "Washington": "WA", "West Virginia": "WV",
             "Wisconsin": "WI", "Wyoming": "WY", "District of Columbia": "DC"}


def _reverse(lat: float, lon: float) -> dict:
    """{region, country, abbr}: the US state (and its postal abbreviation), else the country, from Nominatim."""
    try:
        d = net.cached_json("geocode", "https://nominatim.openstreetmap.org/reverse",
                            params={"lat": f"{lat:.5f}", "lon": f"{lon:.5f}", "format": "jsonv2", "zoom": 8,
                                    "accept-language": "en"}, max_age_days=365) or {}
    except Exception:
        d = {}
    a = d.get("address") or {}
    country = a.get("country") or ""
    if (a.get("country_code") or "").lower() == "us" and a.get("state"):
        return {"region": a["state"], "country": country, "abbr": US_STATES.get(a["state"])}
    return {"region": country or a.get("state") or "", "country": country, "abbr": None}


# --- gathering -----------------------------------------------------------------------------------------------------

def wd_enrich(cands: list[dict]) -> int:
    """For OSM candidates with a wikidata tag (a plan's own kinds, no Wikidata area query): the item's sitelink
    count, Atlas Obscura ID and English article's opening paragraph."""
    qids = sorted({c["wikidata"] for c in cands if c.get("wikidata")})
    if not qids:
        return 0

    def pick(en):
        cl = en.get("claims") or {}
        return {"sitelinks": len(en.get("sitelinks") or {}), "enwiki": ((en.get("sitelinks") or {}).get("enwiki") or {}).get("title"),
                "ao": bool(cl.get("P7772")), "her": bool(cl.get("P1435"))}
    got = TS._wd_lookup(qids, "seed-sitelinks", "sitelinks|claims", pick, 30)
    for c in cands:
        g = got.get(c.get("wikidata") or "")
        if g:
            c.update(sitelinks=g["sitelinks"], atlasObscura=g["ao"], heritage=g["her"], enwiki=g["enwiki"])
    SA.add_intros([c for c in cands if c.get("enwiki")])
    return len(got)


def gather(e, notes: dict, plan: dict) -> tuple[list[dict], str | None]:
    """The area's candidates, merged; and the region's language (from the OSM names) used for Wikidata. A plan
    with kindsNeeded gathers those kinds from OSM only (the Wikidata area query is sightseeing)."""
    t0 = time.time()
    sel = SA.selectors_for(plan)
    osm, ost = SA.osm_area(e, free_gb=free_gb, selectors=sel)
    if sel != TS.OSM_SELECTORS:
        notes["osm"] = {**ost, "features": len(osm), "selectors": list(sel), "seconds": round(time.time() - t0, 1)}
        cands = [dict(o, alsoIn=[], sitelinks=0, atlasObscura=False, heritage=False, kinds=[o["kind"]]) for o in osm]
        notes["wikidata"] = {"enrichedFromTags": wd_enrich(cands), "areaQuery": "not run: the plan names its own kinds"}
        notes["oneOfAKind"] = SA.mark_one_of_a_kind(cands)
        notes["merge"] = {"wikidata": 0, "osm": len(osm), "osmMerged": 0, "candidates": len(cands)}
        for c in cands:
            c["detourM"] = e.detour_m(c["lat"], c["lon"])
        return cands, None
    notes["osm"] = {**ost, "features": len(osm), "seconds": round(time.time() - t0, 1)}
    langs = TS.region_langs(osm)
    local = langs[0] if langs else None
    notes["regionLang"] = local
    t0 = time.time()
    items, wst = SA.wikidata_area(e, local)
    notes["wikidata"] = {**wst, "items": len(items), "atlasObscura": sum(1 for i in items.values() if i["atlasObscura"]),
                         "seconds": round(time.time() - t0, 1)}
    labels = SA.kind_labels(items)
    wd, dropped = SA.wd_candidates(items, labels, local)
    notes["wikidata"]["notAPlace"] = dropped
    notes["textCut"] = {"count": wst["leftOut"], "what": "Wikidata items inside the area with no article in any "
                        "language, no Atlas Obscura ID (P7772) and no heritage designation (P1435): left out, having "
                        "only a label to read"}
    t0 = time.time()
    notes["intros"] = {**SA.add_intros(wd, local), "seconds": round(time.time() - t0, 1)}
    cands, merged = SA.merge(wd, osm)
    notes["oneOfAKind"] = SA.mark_one_of_a_kind(cands)
    notes["merge"] = {"wikidata": len(wd), "osm": len(osm), "osmMerged": merged, "candidates": len(cands)}
    for c in cands:
        c["detourM"] = e.detour_m(c["lat"], c["lon"])
    return cands, local


# --- the lookups ---------------------------------------------------------------------------------------------------

def which_lookup(plan: dict, web: str | None = "auto") -> str | None:
    """Which lookup the plan calls for: "atlas" (Atlas Obscura's listings) when the plan uses its signal, "parallel"
    (Places) when the plan gathers its own kinds and leaves criteria unjudged, "search" (Google results) when criteria
    are unjudged; None when open data judges everything. web: "auto", one of those to force it, or None for none."""
    if web != "auto":
        return web
    if "atlasObscura" in (plan.get("signals") or []):
        return "atlas"
    if plan.get("unjudged"):
        return "parallel" if plan.get("kindsNeeded") else "search"
    return None


def run_lookups(kind: str, e, cands: list[dict], plan: dict, notes: dict, data: Path, towns: list, forbid: list,
                points: list, spend, run_id: str, warnings: list) -> dict:
    """One lookup stage; never raises for a switch, a cap, a held request or a failure: it says so in warnings.
    Returns {ran, summary, lookup?}."""
    from . import seedweb as SW
    from . import weblookup as WL
    from .tourroute import _nominatim
    web: dict = {}
    notes["web"] = web
    try:
        if kind == "parallel":
            lk = WL.ParallelLookup(data, run_id=run_id, forbid=forbid, forbid_points=points)
            gate = lk._gate()
            if gate:
                warnings.append(f"Parallel lookups skipped: {gate['error']['message']}")
                return {"ran": False, "summary": {"provider": "parallel", "stoppedBy": gate["error"]["code"]}}
            cands.extend(SW.parallel_stage(cands, e, plan, towns, lk, web))
            web["oneOfAKind"] = SA.mark_one_of_a_kind(cands)
            web["names"] = SA.english_names([c for c in cands if c.get("source") == "parallel"], spend=spend)
            s = lk.summary()
            if s.get("held") or s.get("capped") or s.get("stoppedBy"):
                warnings.append(f"Parallel lookups cut short: {s.get('held', 0)} held (cache only), {s.get('capped', 0)} "
                                f"capped, stopped by {s.get('stoppedBy') or 'nothing'}")
            return {"ran": True, "lookup": lk, "summary": {"provider": "parallel", **s}}
        lk = WL.Lookup(data)
        if not lk.on:
            warnings.append(f"web lookups ({kind}) skipped: onebrowser lookups are switched off (JE_WEBLOOKUP)")
            return {"ran": False, "summary": {"provider": "onebrowser", "stoppedBy": "off"}}
        geocode = lambda text: _nominatim(text, False)  # noqa: E731  (Nominatim's generic User-Agent, cached a year)
        if kind == "atlas":
            cands.extend(SW.atlas_stage(cands, e, towns, lk, geocode, web))
        else:
            SW.search_stage(cands, towns, plan.get("prompt") or "", lk, geocode, web)
        s = lk.summary()
        if s.get("held") or s.get("paced") or s.get("stoppedBy"):
            warnings.append(f"web lookups ({kind}) cut short: {s.get('held', 0)} held (cache only), {s.get('paced', 0)} "
                            f"paced, stopped by {s.get('stoppedBy') or 'nothing'}")
        return {"ran": True, "summary": {"provider": "onebrowser", **{k: v for k, v in s.items()}}}
    except Exception as ex:  # a lookup never fails the request
        warnings.append(f"web lookups ({kind}) failed: {type(ex).__name__}: {str(ex)[:160]}")
        return {"ran": False, "summary": {"provider": kind, "stoppedBy": "error"}}


# --- the pipeline --------------------------------------------------------------------------------------------------

def seed(*, frm: dict, to: dict, full_latlon: list, direct_m: float, direct_s: float, mode: str, prompt: str,
         data: Path, run_key: str, web: str | None = "auto", towns: list | None = None, atlas_towns: list | None = None,
         forbid: list | None = None, spend=None, grade: bool = True, progress=None, cpu=None,
         on_held: str = "warn") -> dict:
    """The candidates file (the seeding dry run's shape) for A, B and the prompt, with `warnings`. frm/to:
    {lat, lon, label}; full_latlon: the direct route's points (lat, lon); run_key: the request id or the case name
    (the round-2 field's cache key, the Parallel run id). on_held "raise": a cache-only lookup not in the cache stops
    the run (the dry run's rule); "warn": it is skipped and named (a live request)."""
    from . import graderank as G
    from .locks import cpu as cpu_lock
    cpu = cpu or cpu_lock
    say = progress or (lambda key, detail="": None)
    warnings: list[str] = []
    notes: dict = {}
    say("area", "")
    e, area = SA.search_area((frm["lat"], frm["lon"]), (to["lat"], to["lon"]), direct_m, mode)
    area["directSeconds"] = round(direct_s)
    if spend is None:
        spend = G.Spend()
    say("plan", "")
    plan = SA.plan_from_prompt(prompt, spend=spend) if (prompt and grade) else (
        SA.default_plan() if not prompt else {**SA.default_plan(), "source": "not asked", "prompt": prompt,
                                              "description": prompt})
    if plan.get("source") == "fallback":
        warnings.append(f"the plan call failed; the prompt is scored as written ({plan.get('why')})")
    say("gather", "")
    cands, local = gather(e, notes, plan)
    notes["names"] = SA.english_names(cands, spend=spend if grade else None)
    plan = SA.refine_plan(plan, cands)
    route = TS.Route(full_latlon)
    for c in cands:   # the place along the DIRECT route (the wizard and Go order stops by s); kept apart in _loc,
        c["_loc"] = route.locate(c["lat"], c["lon"])   # since the grader sets offRouteM to its own detour figure
        c["s"], c["offRouteM"] = c["_loc"]              # (grade_pick's near-route places read offRouteM first)
    say("score", f"{len(cands)}")
    with cpu("seedstage", f"MiniLM over {len(cands)} candidates ({run_key})"):
        rel = SA.mean_relevance(SA.relevance_topics(plan), [SA.score_text(c) for c in cands])
        from .tourrank import release
        release()
    SA.score_all(cands, plan, relevance=lambda d, t: rel)
    lookups = None
    kind = which_lookup(plan, web)
    if kind:
        say("lookup", "Parallel" if kind == "parallel" else "onebrowser")
        tw = towns
        if tw is None:
            try:
                tw = area_towns(e, ATLAS_TOWNS_MAX if kind == "atlas" else TOWNS_MAX)
            except Exception as ex:
                tw = []
                warnings.append(f"the area's towns could not be read ({type(ex).__name__}); lookups skipped")
        if kind == "atlas" and atlas_towns is not None:
            tw = atlas_towns
        if not tw:
            warnings.append(f"lookups ({kind}) skipped: no towns in the area to ask about")
        lookups = run_lookups(kind, e, cands, plan, notes, data, tw, forbid or [],
                              [(frm["lat"], frm["lon"]), (to["lat"], to["lon"])], spend, f"{run_key}-{int(time.time())}",
                              warnings) if tw else {"ran": False, "summary": {"provider": kind, "stoppedBy": "no towns"}}
        if on_held == "raise" and (lookups["summary"].get("held") or 0) > 0:
            raise SystemExit(f"[seed] {kind}: {lookups['summary']['held']} lookups not in the cache (cache only): "
                             "stopped, nothing sent")
        if lookups.get("ran"):
            new = [c for c in cands if c.get("freeRank") is None]
            for c in new:
                c["_loc"] = route.locate(c["lat"], c["lon"])
                c["s"], c["offRouteM"] = c["_loc"]
            if new:
                with cpu("seedstage", f"MiniLM over {len(new)} web places ({run_key})"):
                    extra = SA.mean_relevance(SA.relevance_topics(plan), [SA.score_text(c) for c in new])
                    release()
                rel_of = {id(c): r for c, r in zip(cands, rel)} | {id(c): r for c, r in zip(new, extra)}
                rel = [rel_of[id(c)] for c in cands]
            from . import seedweb as SW
            if kind == "search":
                plan = SW.web_criteria(plan, cands)
                plan["weights"] = {**plan["weights"], "web": 0.15}
            if kind == "parallel":
                plan = SW.parallel_criteria(plan, cands)
                plan["weights"] = {**plan["weights"], "cheap": 0.15, "rated": 0.15}
            tot = sum(plan["weights"].values())
            plan["weights"] = {k: round(v / tot, 4) for k, v in plan["weights"].items()}
            SA.score_all(cands, plan, relevance=lambda d, t: rel)
            if kind == "parallel":
                if tw and all(isinstance(t, dict) for t in tw):   # a live area: named by its own towns
                    tps = [SW.town_parts(t) for t in tw]
                    reg = tps[0]["region"]
                    SW.decisions_stage(cands, lookups["lookup"], notes["web"],
                                       area_label=f"the area around {SA._list([t['name'] for t in tps[:3]])}"
                                                  + (f", {reg}" if reg else ""), region=reg)
                else:                                              # the dry run's fixed towns (its cached request)
                    SW.decisions_stage(cands, lookups["lookup"], notes["web"])
                lk = lookups.pop("lookup")
                if lk.counts.get("held"):
                    if on_held == "raise":
                        raise SystemExit("[seed] parallel: the Decisions request is not in the cache (cache only): "
                                         "stopped, nothing sent")
                    warnings.append("the Parallel Decisions request was held (cache only): no estimates or citations")
                lookups["summary"] = {"provider": "parallel", **lk.summary()}
    grade_info = {}
    if grade:
        say("grade", "")
        grade_info = SA.grade_top(cands, plan, spend=spend, case_key=run_key)
        if grade_info.get("error"):
            grade_info["cutShort"] = f"grading stopped: {grade_info['error']}; the grades left are null"
            warnings.append(f"grading cut short: {grade_info['error']}")
    SA.final_rank(cands, plan)
    for c in cands:
        c["id"] = short_id(c["id"])
    rows = [SA.row(c) for c in sorted(cands, key=lambda c: c["rank"])]
    for r, c in zip(rows, sorted(cands, key=lambda c: c["rank"])):
        loc = c.get("_loc") or route.locate(c["lat"], c["lon"])
        r["s"], r["offRouteM"] = round(float(loc[0]), 1), round(float(loc[1]), 1)
    return {"mode": mode, "prompt": prompt, "noGradeValue": SA.NO_GRADE_VALUE,
            "from": {k: frm.get(k) for k in ("lat", "lon", "label")}, "to": {k: to.get(k) for k in ("lat", "lon", "label")},
            "area": area, "plan": plan,
            "spend": {"usd": round(spend.usd - spend.start, 6), "calls": spend.calls, "tokensIn": spend.tin,
                      "tokensOut": spend.tout},
            "grading": {k: v for k, v in grade_info.items() if k not in ("fetch",)},
            "sources": notes, "regionLang": local,
            **({"lookups": lookups["summary"]} if lookups else {}),
            "freeTop": [r["id"] for r in sorted(rows, key=lambda r: r["freeRank"] or 10 ** 9)[:100]],
            "warnings": warnings, "made": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "candidates": rows}


def nullcpu(owner: str, purpose: str):
    return contextlib.nullcontext()
