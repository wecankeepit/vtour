"""Re-title a packaged tour's stops and videos in the viewer's language, in place (tourd --relang).

For each stop whose name is not in the viewer's language (its script), the name comes from, in order:
OpenStreetMap's name:<lang> (then int_name) on the stop's own OSM element (the local Overpass clone), the
Wikidata label in that language, the Wikipedia article in that language (langlinks), then the grader's model
in ONE batched call (under the paid stop-ranking caps: $0.25 a request, the shared $1 day ledger) that also
translates the stops' video titles, and last a transliteration with the kind words translated
(engine/placenames.py). The original stays beside it (titleOriginal, titleLang).

The tour's JSON (stops, Rail copies, the package's Rail, the web manifest, the videos file, the local request copy)
is rewritten in place; narration is spoken again for the stops whose text changed. tourd uploads the manifest and
narration/ only.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import requests

from . import placenames as P

NAME_KEYS_TEXT = ("caption", "blurb", "description", "why", "text", "sourceBlurb")


# --- the sources ----------------------------------------------------------------------------------------------

def osm_ref(stop: dict) -> tuple[str, int] | None:
    """("node", 8954902794) from an OSM stop's id ("osm-n8954902794") or its source URL."""
    m = re.match(r"^osm-([nwr])(\d+)$", stop.get("id") or "")
    if m:
        return {"n": "node", "w": "way", "r": "relation"}[m.group(1)], int(m.group(2))
    m = re.search(r"openstreetmap\.org/(node|way|relation)/(\d+)", stop.get("sourceUrl") or "")
    return (m.group(1), int(m.group(2))) if m else None


def osm_tags(kind: str, osm_id: int, url: str | None = None) -> dict:
    """The element's tags from the local Overpass clone ({} when it cannot say)."""
    from .tourstops import OVERPASS_LOCAL, UA
    try:
        r = requests.post(url or OVERPASS_LOCAL, data={"data": f"[out:json][timeout:25];{kind}({osm_id});out tags;"},
                          timeout=40, headers={"User-Agent": UA})
        els = r.json().get("elements") or [] if r.status_code == 200 else []
    except (requests.RequestException, ValueError):
        return {}
    return (els[0].get("tags") or {}) if els else {}


def source_name(stop: dict, lang: str, tags: dict) -> tuple[str | None, str | None]:
    """(name, where it came from) from the sources in order, or (None, None)."""
    from . import tourstops as TS
    orig = stop.get("titleOriginal") or stop.get("title") or ""
    n = P.from_tags(tags, lang)
    if n and n != orig:
        return n, ("OSM name:" + lang) if tags.get(f"name:{lang}") == n else "OSM int_name"
    qid = tags.get("wikidata") or stop.get("wikidata")
    if qid:
        got = TS._wd_lookup([qid], f"label-item-{lang}", "labels",
                            lambda e: (e.get("labels", {}).get(lang) or {}).get("value", ""), 60, lang)
        n = got.get(qid)
        if n and P.in_script(n, lang) and n != orig:
            return n, "Wikidata"
    wp = tags.get("wikipedia") or ""
    if ":" in wp:
        wl, wt = wp.split(":", 1)
        if wl != lang:
            n = TS.langlinks(wl, [wt], lang).get(wt)
            if n:
                return n, "Wikipedia"
    return None, None


# --- the model: one call for every name and video title still needed ------------------------------------------

NAMES_SCHEMA = {"type": "OBJECT", "properties": {
    "places": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {"id": {"type": "STRING"}, "name": {"type": "STRING"}},
                                          "required": ["id", "name"]}},
    "videos": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {"id": {"type": "STRING"}, "title": {"type": "STRING"}},
                                          "required": ["id", "title"]}}}, "required": ["places", "videos"]}


def names_prompt(places: list[dict], videos: list[dict], lang: str) -> str:
    ln = P.lang_name(lang)
    lines = [f"Give each place's name and each video title below in {ln}, as a {ln} guidebook would print them: translate "
             "the words that say what kind of place it is, transliterate the proper nouns, and keep any name already "
             f"written in the Latin alphabet exactly as it is (\"Πύργος Μούρτζινου\" -> \"Mourtzinos Tower\"; "
             "\"Λαογραφική Συλλογή Μάνης\" -> \"Mani Folklore Collection\"). A video title is translated whole, "
             "hashtags and handles kept as they are. Never leave one empty.",
             'Return {"places":[{"id":"...","name":"..."}],"videos":[{"id":"...","title":"..."}]}, one entry per id.', ""]
    for p in places:
        lines.append(f"PLACE {p['id']}: {p['title']}" + (f" (a {p['kind']})" if p.get("kind") else "")
                     + (f" - {p['blurb'][:200]}" if p.get("blurb") else ""))
    for v in videos:
        lines.append(f"VIDEO {v['id']}: {v['title']}")
    return "\n".join(lines)


def model_names(places: list[dict], videos: list[dict], lang: str, api=None, spend=None) -> tuple[dict, dict, dict]:
    """({place id: name}, {video id: title}, info) in one call to the grader's model; the names are checked
    (placenames.check_name), the titles must be in the viewer's script."""
    from .graderank import Gemini, Spend, usd
    if not places and not videos:
        return {}, {}, {"calls": 0, "usd": 0.0}
    api = api or Gemini()
    spend = spend or Spend(model=api.model)
    prompt = names_prompt(places, videos, lang)
    spend.check(usd(len(prompt) // 3 + 50, 60 * (len(places) + len(videos)) + 100, api.model), "the names")
    text, tin, tout = api.ask(prompt, schema=NAMES_SCHEMA, max_out=4000)
    spend.add(tin, tout)
    try:
        got = json.loads(text)
    except ValueError:
        got = {}
    by_id = {p["id"]: p for p in places}
    names, titles, bad = {}, {}, []
    for e in got.get("places") or []:
        p = by_id.get(str(e.get("id")))
        n = " ".join(str(e.get("name") or "").split())[:160]
        if p and n and P.check_name(n, p["title"], lang):
            names[p["id"]] = n
        elif p:
            bad.append(p["id"])
    vids = {v["id"] for v in videos}
    for e in got.get("videos") or []:
        t = " ".join(str(e.get("title") or "").split())[:200]
        if str(e.get("id")) in vids and t and P.in_script(t, lang):
            titles[str(e["id"])] = t
    return names, titles, {"calls": 1, "usd": round(spend.usd - spend.start, 6), "tokensIn": tin, "tokensOut": tout,
                           "badNames": bad, "model": api.model}


# --- the plan -------------------------------------------------------------------------------------------------

def plan(stops: list[dict], videos_doc: dict | None, lang: str, tags_fn=None, model_fn=None) -> dict:
    """{"stops": {original title: {title, titleOriginal, titleLang, by}}, "videos": {video id: {title, titleOriginal}},
    "model": info}. tags_fn(kind, id) -> tags; model_fn(places, videos, lang) -> (names, titles, info), or None
    to skip the model (a dry run: the fallback names)."""
    lang = P.norm_lang(lang)
    tags_fn = tags_fn or osm_tags
    out: dict = {"stops": {}, "videos": {}, "model": {"calls": 0, "usd": 0.0}}
    need = []
    for st in stops:
        orig = st.get("titleOriginal") or st.get("title") or ""
        if not P.needs_translation(st.get("title") or "", lang):
            if st.get("titleOriginal") and st["titleOriginal"] != st.get("title"):
                # translated by an earlier run: kept, so a file still holding the original (an older inlay.json)
                # catches up without asking anything again
                out["stops"][orig] = {"title": st["title"], "titleOriginal": orig, "titleLang": st.get("titleLang"),
                                      "by": "kept"}
            continue  # already in the viewer's language (an earlier run, or the source)
        ref = osm_ref(st)
        tags = tags_fn(*ref) if ref else {}
        name, by = source_name(st, lang, tags)
        olang = (tags.get("wikipedia") or "").split(":")[0] if ":" in (tags.get("wikipedia") or "") else P.guess_lang(orig)
        if name:
            out["stops"][orig] = {"title": name, "titleOriginal": orig, "titleLang": olang, "by": by}
        else:
            need.append({"id": st.get("id") or orig, "title": orig, "kind": st.get("kind"), "blurb": st.get("blurb") or "",
                         "_lang": olang})
    vids = []
    for e in (videos_doc or {}).get("stops") or []:
        for v in e.get("videos") or []:
            t = v.get("titleOriginal") or v.get("title") or ""
            # a title still in another script, or only that original spelled in Latin letters (not the viewer's
            # language either: "Pyrgos Mourtzinou Xenagisi")
            shown = v.get("title") or ""
            again = P.needs_translation(shown, lang) or P.is_transliteration(shown, v.get("titleOriginal") or "")
            if v.get("id") and again and v["id"] not in {x["id"] for x in vids}:
                vids.append({"id": v["id"], "title": t})
    names, titles = {}, {}
    if model_fn is not None and (need or vids):
        names, titles, info = model_fn(need, vids, lang)
        out["model"] = info
    for p in need:
        n, by = names.get(p["id"]), "model"
        if not n:
            n, by = P.fallback_name(p["title"], lang), "transliteration"
        out["stops"][p["title"]] = {"title": n, "titleOriginal": p["title"], "titleLang": p["_lang"], "by": by}
    for v in vids:
        t = titles.get(v["id"]) or P.transliterate(v["title"])
        if t and t != v["title"]:
            out["videos"][v["id"]] = {"title": t, "titleOriginal": v["title"],
                                      "by": "model" if titles.get(v["id"]) else "transliteration"}
    return out


# --- applying it to the tour's JSON ---------------------------------------------------------------------------

def apply(obj, p: dict) -> int:
    """Rewrite every stop (a dict titled with an original name), its texts, and every video in a JSON tree.
    Returns how many values changed."""
    stops, videos = p["stops"], p["videos"]
    n = 0

    def swap(s: str) -> str:
        for orig, e in stops.items():
            if orig in s:
                s = s.replace(orig, e["title"])
        return s

    def walk(x, in_stop=False):
        nonlocal n
        if isinstance(x, list):
            for y in x:
                walk(y, in_stop)
            return
        if not isinstance(x, dict):
            return
        is_video = isinstance(x.get("id"), str) and (x.get("provider") == "youtube" or "youtube" in str(x.get("url") or ""))
        e = stops.get(x.get("title")) if isinstance(x.get("title"), str) and not is_video else None
        v = videos.get(x.get("id")) if is_video else None
        if v and x.get("title") != v["title"]:
            x["titleOriginal"], x["title"] = v["titleOriginal"], v["title"]
            n += 1
        if is_video and not x.get("lang"):
            g = P.guess_lang(x.get("titleOriginal") or x.get("title") or "")  # the title's script, until captions say
            if g:
                x["lang"] = g
                n += 1
        elif e:
            x["title"], x["titleOriginal"] = e["title"], e["titleOriginal"]
            if e.get("titleLang"):
                x["titleLang"] = e["titleLang"]
            n += 1
        if x.get("role") == "stop" and x.get("name") in stops:
            x["name"] = stops[x["name"]]["title"]
            n += 1
        here = in_stop or bool(e) or "spoken" in x or "stopId" in x
        for k, val in list(x.items()):
            if k in NAME_KEYS_TEXT and isinstance(val, str) and here:
                new = swap(val)
                if new != val:
                    x[k] = new
                    n += 1
            elif isinstance(val, (dict, list)) and k not in ("titleOriginal",):
                walk(val, here and k in ("spoken",))
    walk(obj)
    return n


def narration_text(stop: dict) -> str:
    """The text tourd.narrate speaks: the name, then the blurb."""
    return ". ".join(x.strip().rstrip(".") for x in (stop.get("title") or "", stop.get("blurb") or "") if x.strip()) + "."
