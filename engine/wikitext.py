"""Whole Wikipedia articles for the stop ranker, many at a time, as readable text.

Plain-text extracts of whole articles come one page per request, and Wikimedia allows a client that gives no contact
in its User-Agent about 10 requests a minute (mediawiki.org/wiki/Wikimedia_APIs/Rate_limits, read 2026-11-17), so
80 articles took about 8 minutes. Instead: action=query&prop=revisions&rvprop=content&rvslots=main takes up to 50
page ids a request and returns each page's wikitext, which strip() turns into rough readable text locally (enough for
a decision model). 80 articles are two requests.

Etiquette (mediawiki.org/wiki/API:Etiquette and the rate-limits page): requests in series (net spaces this host by
1 s), titles batched, maxlag=5 on these background reads, gzip (requests sends it), a 429 or a maxlag error waits
Retry-After (5 s doubling without one). Each page's wikitext is cached on disk (tour-wiki-text, 60 days; under
JE_SHARED_ROOT) and stripped when read, so a better stripper needs no new fetch. fetch() stops at its deadline and
returns what it has; the caller judges the rest on their summaries.
"""
from __future__ import annotations

import json
import re
import time

from . import net

WIKI_API = "https://en.wikipedia.org/w/api.php"
BATCH = 50
MAX_AGE_DAYS = 60
KIND = "tour-wiki-text"


def _cache(pid: int):
    return net.cache_path(KIND, f"pageid:{pid}")


def cached(pid: int) -> dict | None:
    p = _cache(pid)
    try:
        if time.time() - p.stat().st_mtime < MAX_AGE_DAYS * 86400:
            return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    return None


def _http(params: dict, timeout: float):
    from .tourstops import UA
    r = net.get(WIKI_API, params=params, timeout=timeout, headers={"User-Agent": UA})
    try:
        body = r.json()
    except ValueError:
        body = {}
    return r.status_code, r.headers, body


def fetch(pageids: list[int], deadline: float, http=None, clock=time.time, sleep=time.sleep,
          meta: bool = False) -> tuple[dict, dict]:
    """({pageid: {"title", "revid", "wikitext"}}, stats). The cache first, then batches of 50 in series. Stops at
    `deadline` (a clock() time): whatever is not in hand by then is left out.
    meta=True (gather): the same request also brings each page's short description, Wikidata item and size
    ({"description", "wikidata", "length", "meta": True}), so gather needs no extract requests; a cached page
    without them is fetched again."""
    http = http or _http
    out: dict[int, dict] = {}
    todo = []
    for pid in dict.fromkeys(int(x) for x in pageids):
        got = cached(pid)
        if got is not None and (got.get("meta") or not meta):
            out[pid] = got
        else:
            todo.append(pid)
    st = {"cached": len(out), "requests": 0, "waits": 0, "fetched": 0, "late": False}
    for i in range(0, len(todo), BATCH):
        ids = todo[i:i + BATCH]
        params = {"action": "query", "prop": "revisions", "rvprop": "content|ids", "rvslots": "main",
                  "pageids": "|".join(map(str, ids)), "format": "json", "formatversion": 2, "maxlag": 5}
        if meta:
            params.update(prop="revisions|description|pageprops|info", ppprop="wikibase_item")
        cont: dict = {}
        tries = 0
        recs: dict[int, dict] = {}
        while True:
            left = deadline - clock()
            if left <= 0.5:
                st["late"] = True
                break
            status, headers, body = http({**params, **cont}, min(30.0, left))
            st["requests"] += 1
            err = (body.get("error") or {}) if isinstance(body, dict) else {}
            if status in (429, 503) or err.get("code") == "maxlag":
                tries += 1
                wait = float((headers or {}).get("Retry-After") or 0) or 5.0 * 2 ** (tries - 1)
                if tries > 4 or clock() + wait >= deadline:
                    st["late"] = True
                    break
                st["waits"] += 1
                sleep(wait)
                continue
            if status != 200 or err:
                break  # this batch is lost; its pages are judged on their summaries
            for page in (body.get("query") or {}).get("pages") or []:
                if page.get("missing") or "pageid" not in page:
                    continue
                r = recs.setdefault(int(page["pageid"]), {"title": page.get("title")})
                revs = page.get("revisions") or []
                content = (((revs[0] if revs else {}).get("slots") or {}).get("main") or {}).get("content")
                if content is not None:
                    r.update(revid=revs[0].get("revid"), wikitext=content)
                if meta:
                    if "description" in page:
                        r["description"] = page["description"]
                    if (page.get("pageprops") or {}).get("wikibase_item"):
                        r["wikidata"] = page["pageprops"]["wikibase_item"]
                    if "length" in page:
                        r["length"] = page["length"]
            if body.get("continue"):  # a size limit cut the batch: ask again for the rest
                cont = body["continue"]
                continue
            break
        for pid, r in recs.items():  # only whole records are kept and cached
            if "wikitext" not in r:
                continue
            if meta:
                r["meta"] = True
            net.write_atomic(_cache(pid), json.dumps(r, ensure_ascii=False))
            out[pid] = r
            st["fetched"] += 1
        if st["late"]:
            return out, st
    return out, st


# --- wikitext to readable text ------------------------------------------------------------------------------

DROP_SECTIONS = re.compile(r"^(see also|references|notes|footnotes|citations|sources|bibliography|further reading|"
                           r"external links|gallery|notes and references|references and notes)$", re.I)
_NESTED = [(re.compile(r"\{\{[^{}]*\}\}"), ""),                       # templates, innermost first
           (re.compile(r"\{\|(?:(?!\{\|)[\s\S])*?\|\}"), "")]          # tables
_LINK = re.compile(r"\[\[([^\[\]]*)\]\]")


def _link(m: re.Match) -> str:
    inner = m.group(1)
    head = inner.split(":", 1)[0].strip().lower() if ":" in inner else ""
    if head in ("file", "image", "media", "category"):
        return ""
    return inner.split("|")[-1] if "|" in inner else inner


def strip(wt: str) -> str:
    """Rough readable text from wikitext: no templates, references, tables, files, categories or markup; link text
    and headings kept; the reference sections at the end dropped."""
    t = re.sub(r"<!--[\s\S]*?-->", "", wt or "")
    t = re.sub(r"<ref[^>/]*/>", "", t, flags=re.I)
    t = re.sub(r"<ref[^>]*>[\s\S]*?</ref>", "", t, flags=re.I)
    t = re.sub(r"<(gallery|math|score|timeline|syntaxhighlight|mapframe|graph)[^>]*>[\s\S]*?</\1>", "", t, flags=re.I)
    for rx, rep in _NESTED:
        for _ in range(20):
            t, n = rx.subn(rep, t)
            if not n:
                break
    for _ in range(10):
        t, n = _LINK.subn(_link, t)
        if not n:
            break
    t = re.sub(r"\[(?:https?:)?//[^\s\]]+\s+([^\]]+)\]", r"\1", t)
    t = re.sub(r"\[(?:https?:)?//[^\]]+\]", "", t)
    t = re.sub(r"<[^>]+>", "", t)
    t = re.sub(r"'{2,}", "", t)
    t = re.sub(r"\(\s*[,;]?\s*\)", "", t)       # what a removed template (a pronunciation) leaves behind
    t = re.sub(r"\(\s*[,;]\s*", "(", t)
    t = re.sub(r"[ \t]+([,.;:])", r"\1", t)
    t = re.sub(r"[ \t]{2,}", " ", t)
    t = re.sub(r"__[A-Z]+__", "", t)
    t = t.replace("&nbsp;", " ").replace("&ndash;", "–").replace("&mdash;", "—").replace("&amp;", "&")
    lines, out = t.splitlines(), []
    for ln in lines:
        m = re.match(r"^\s*(={2,6})\s*(.*?)\s*\1\s*$", ln)
        if m:
            if len(m.group(1)) == 2 and DROP_SECTIONS.match(m.group(2).strip()):
                break
            out += ["", m.group(2).strip(), ""]
            continue
        ln = re.sub(r"^[*#:;]+\s*", "", ln).strip()
        if ln and not re.fullmatch(r"[|!{}\-\s]*", ln):
            out.append(ln)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def lead(wt: str) -> str:
    """The article's introduction (everything before its first heading), as readable text."""
    m = re.search(r"^\s*={2,6}[^=\n].*={2,6}\s*$", wt or "", flags=re.M)
    return strip((wt or "")[: m.start()] if m else (wt or ""))
