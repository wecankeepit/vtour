"""Stop relevance from the Gemini Decisions API (gemini-decision-1): each candidate's own source text is read and
three typed questions answered, with no generated text. A ranker behind tourrank.RANKERS, OFF unless
JE_STOP_RANKER=decisions; routing and candidate gathering are untouched, only relevance changes.

the owner's approval (relayed by the manager, 2026-11-17): "Use the Gemini Decisions API for stop ranking, with a
cap of $0.25 per request and $1 a day" -> "proceed". Both caps are hard: the whole request's estimate is checked
against them before any call, every call is checked again before it starts, actual usage is recorded per day in
data/cache/decisions-ledger.json, and a ledger that cannot be read means the ranker is not used.

The API (aistudio.google.com/docs/decisions-api, read 2026-11-17): POST
https://generativelanguage.googleapis.com/v1beta/decisions, header x-goog-api-key, body {model, input, questions};
questions are noul / choice / score; every answer has a confidence; usage.total_input_tokens is billed at
$0.10 per million (output is always 0 tokens). The key (GEMINI_API_KEY, godseye/.env, read by name) is never
in a URL, a log or an error.

Per candidate, one request, its text as input:
  a  score 0-4   how much the place has to do with the theme (nothing ... the place is about it)
  b  choice      the kind of connection (the place itself, a person, an event, an organisation, its architecture, none)
  c  score 0-3   how worthwhile a stop it is for a visitor, regardless of theme
With no theme only c is asked. Relevance = a / 4 (or c / 3 with no theme).
Any API error, a cap that would be passed, --no-spend, or an unreadable ledger: Fallback, and the caller ranks the
whole request with MiniLM, saying so in candidatesNote.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHARED = Path(os.environ.get("JE_SHARED_ROOT") or ROOT)
URL = "https://generativelanguage.googleapis.com/v1beta/decisions"
MODEL = "gemini-decision-1"
USD_PER_M_INPUT = 0.10
REQUEST_CAP_USD = 0.25
DAY_CAP_USD = 2.00
LEDGER = SHARED / "data" / "cache" / "decisions-ledger.json"
MAX_WORDS = 6000
WORKERS = 8           # calls in flight; 4 after a 429
PREFILTER = 80        # only MiniLM's top 80 are judged (the rest keep MiniLM's order below them)
CACHE = SHARED / "data" / "cache" / "decisions"
FETCH_BUDGET_S = 20.0  # the whole text-fetch phase; what is not in hand by then is judged on its summary
CHARS_PER_TOKEN = 3.0   # conservative (English runs about 4): the estimate errs high, the cap check with it

THEME_LEVELS = ["Nothing: the place has nothing to do with the theme.",
                "A passing or generic link: the theme could be said of almost any place like it.",
                "A real but minor link: something specific about the place touches the theme, but it is not what the place is about.",
                "A substantial link: an important part of the place's story is about the theme.",
                "The place is about it: the theme is what the place is known for or exists for."]
KINDS = {"place_itself": "The place itself is about the theme (what it is, or what it is for).",
         "person": "A person associated with the place connects it to the theme.",
         "event": "An event that happened there connects it to the theme.",
         "organisation": "An organisation or institution based there connects it to the theme.",
         "architecture": "Its architecture or design connects it to the theme.",
         "none": "Nothing connects it to the theme."}
VISIT_LEVELS = ["Not worth a stop: nothing much to see or learn.",
                "A minor stop: of some interest to a visitor passing by.",
                "Worth a stop: a visitor would be glad to have stopped.",
                "A highlight: one of the places a visitor should not miss."]


class Fallback(RuntimeError):
    """The paid ranker is not used for this request; the caller ranks with MiniLM. kind (for rankerInfo.fallback):
    "cap" (the request cap, or --no-spend), "day-cap", "no-key" or "error"."""

    def __init__(self, message: str = "", kind: str = "error"):
        super().__init__(message)
        self.kind = kind


def secret(name: str) -> str:
    from .stopvideos import secret as _secret  # godseye/.env, by name; never printed
    return _secret(name)


# --- the candidate's own text -------------------------------------------------------------------------------

def cap_words(text: str, n: int = MAX_WORDS) -> str:
    w = (text or "").split()
    return " ".join(w[:n]) + (" …" if len(w) > n else "")


def _head(c: dict) -> str:
    return f"Place: {c.get('title')}\nKind: {c.get('kind') or 'place'}\n"


def summary_text(c: dict) -> tuple[str, str]:
    """The intro gather already has (a Wikipedia extract's introduction, a Heritage caption): no fetch."""
    text = c.get("text") or c.get("blurb") or c.get("description") or ""
    return _head(c) + f"Source: {c.get('source') or 'source'} summary only\n\n" + cap_words(text), "summary"


def _heritage_cached(item_id: int) -> bool:
    from . import net
    from .seeds import heritage
    url = f"{heritage.BASE}/items/show/{item_id}"
    return net.cache_path("heritage", url + "?" + json.dumps({"output": "mobile-json"}, sort_keys=True)).exists()


def prepare_texts(cands: list[dict], budget_s: float = FETCH_BUDGET_S, fetch=None, clock=time.time) -> tuple[list, dict]:
    """[(text, doc)] per candidate and the fetch phase's stats. doc is "article" (the whole Wikipedia article, its
    wikitext stripped), "story" (the Explore Baltimore Heritage story), "map entry" (an OSM entry's tags) or
    "summary" (the intro gather already had, when the fuller text was not in hand within budget_s)."""
    from . import wikitext
    t0 = clock()
    deadline = t0 + budget_s
    pids = [int(str(c["id"])[3:]) for c in cands if str(c.get("id") or "").startswith("wp-")]
    got, st = (fetch or wikitext.fetch)(pids, deadline) if pids else ({}, {"cached": 0, "requests": 0, "fetched": 0})
    out = []
    for c in cands:
        cid = str(c.get("id") or "")
        if cid.startswith("wp-"):
            rec = got.get(int(cid[3:]))
            body = wikitext.strip(rec["wikitext"]) if rec else ""
            if len(body.split()) >= 30:
                out.append((_head(c) + "Source: Wikipedia article\n\n" + cap_words(body), "article"))
            else:
                out.append(summary_text(c))
        elif cid.startswith("ebh-"):
            from .seeds import heritage
            text = ""
            if _heritage_cached(int(cid[4:])) or clock() < deadline:
                try:
                    stv = heritage.story(int(cid[4:]), max_chars=60000)
                    text = "\n\n".join(x for x in (stv.get("caption"), stv.get("text")) if x)
                except Exception:
                    text = ""
            out.append((_head(c) + "Source: Explore Baltimore Heritage story\n\n" + cap_words(text), "story")
                       if text else summary_text(c))
        elif (c.get("text") or "").strip() and (c.get("source") != "OpenStreetMap" or c.get("textLang")):
            # another wiki's introduction, a Wikidata description, the history lookup's text for an OSM pin
            tags = c.get("tags") or {}
            lines = [f"{k}={v}" for k, v in tags.items()]
            body = "\n".join(x for x in [c["text"], *lines] if x)
            out.append((_head(c) + f"Source: {c.get('source') or 'source'} (introduction or description)\n\n"
                        + cap_words(body), "summary"))
        else:
            tags = c.get("tags") or {}
            lines = [f"{k}={v}" for k, v in tags.items()]
            body = "\n".join(x for x in [c.get("blurb") or "", *lines] if x)
            out.append((_head(c) + "Source: OpenStreetMap map entry (tags only)\n\n" + body, "map entry"))
    st = {**st, "seconds": round(clock() - t0, 1), "summaryOnly": sum(1 for _, d in out if d == "summary")}
    return out, st


def source_text(c: dict) -> tuple[str, str]:
    """One candidate's text (see prepare_texts)."""
    return prepare_texts([c])[0][0]


# --- the API ------------------------------------------------------------------------------------------------

def questions(topic: str | None) -> dict:
    q = {"c": {"type": "score", "criteria": VISIT_LEVELS,
               "instructions": "How worthwhile a stop is this place for a visitor on a walking tour, regardless of any theme?"}}
    if topic:
        q["a"] = {"type": "score", "criteria": THEME_LEVELS,
                  "instructions": f"How much does this place have to do with the theme “{topic}”? "
                                  "Judge only from the text given."}
        q["b"] = {"type": "choice", "criteria": KINDS,
                  "instructions": f"What connects this place to the theme “{topic}”? Judge only from the text given."}
    return q


def _post(url, body, headers, timeout=120):
    import requests
    try:
        r = requests.post(url, json=body, headers=headers, timeout=timeout)
        return r.status_code, (r.json() if r.content else {})
    except (requests.RequestException, ValueError) as e:
        return 599, {"error": {"code": type(e).__name__, "message": ""}}


class Decisions:
    """One call: (answers, input tokens). http(url, body, headers) -> (status, body)."""

    def __init__(self, key: str | None = None, http=None):
        self.key, self.http = key, http or _post

    def ask(self, text: str, qs: dict) -> tuple[dict, int]:
        key = self.key or secret("GEMINI_API_KEY")
        body = {"model": MODEL, "input": [{"type": "text", "text": text}], "questions": qs}
        st, resp = self.http(URL, body, {"x-goog-api-key": key, "Content-Type": "application/json"})
        if st != 200:
            err = resp.get("error") if isinstance(resp.get("error"), dict) else {}
            raise RuntimeError(f"Decisions API {st}: {str(err.get('code') or '')} {str(err.get('message') or '')[:160]}".strip())
        return resp.get("answers") or {}, int((resp.get("usage") or {}).get("total_input_tokens") or 0)


def estimate_tokens(text: str, qs: dict) -> int:
    return int((len(text) + len(json.dumps(qs))) / CHARS_PER_TOKEN) + 50


def usd(tokens: int) -> float:
    return tokens / 1e6 * USD_PER_M_INPUT


# --- the day ledger -----------------------------------------------------------------------------------------

class DayLedger:
    def __init__(self, path: Path = LEDGER, cap: float = DAY_CAP_USD, clock=time.time):
        self.path, self.cap, self.clock = Path(path), cap, clock
        self.lock = threading.RLock()  # a read and a rename of the ledger must not overlap (Windows denies the rename)

    def day(self) -> str:
        return datetime.fromtimestamp(self.clock()).strftime("%Y-%m-%d")

    def _read(self) -> dict:
        if not self.path.exists():
            return {}
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise Fallback(f"the decisions ledger cannot be read ({type(e).__name__})") from None
        if not isinstance(d, dict):
            raise Fallback("the decisions ledger is not a ledger")
        return d

    def used(self) -> float:
        with self.lock:
            return float(self._read().get(self.day(), {}).get("usd", 0.0))

    def add(self, usd_: float, tokens: int) -> None:
        with self.lock:
            d = self._read()
            e = d.setdefault(self.day(), {"usd": 0.0, "tokens": 0, "calls": 0})
            e["usd"] = round(e["usd"] + usd_, 8)
            e["tokens"] += tokens
            e["calls"] += 1
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
            for attempt in range(5):  # another process reading it (a second runner, a check) holds it briefly
                try:
                    tmp.replace(self.path)
                    break
                except PermissionError:
                    if attempt == 4:
                        raise
                    time.sleep(0.1 * (attempt + 1))


# --- the ranker ---------------------------------------------------------------------------------------------

class RateLimited(RuntimeError):
    pass


class Gate:
    """At most `limit` calls in flight; the limit can drop (a 429: from 8 to 4) while calls run."""

    def __init__(self, limit: int):
        self.limit, self.active = limit, 0
        self.cv = threading.Condition()

    def __enter__(self):
        with self.cv:
            while self.active >= self.limit:
                self.cv.wait()
            self.active += 1

    def __exit__(self, *a):
        with self.cv:
            self.active -= 1
            self.cv.notify_all()

    def lower(self, limit: int) -> None:
        with self.cv:
            self.limit = min(self.limit, limit)


QSET = "v1"  # the questions' wording: a new wording is a new cache key


def cache_path(text: str, topic: str | None, root: Path | None = None) -> Path:
    import hashlib
    h = hashlib.sha1(f"{QSET}\n{MODEL}\n{topic or ''}\n{text}".encode("utf-8")).hexdigest()
    return (root or CACHE) / h[:2] / f"{h}.json"


def relevance(topic: str | None, cands: list[dict], no_spend: bool = False, api: Decisions | None = None,
              ledger: DayLedger | None = None, request_cap: float = REQUEST_CAP_USD, workers: int = WORKERS,
              texts=None, sleep=time.sleep, cache: Path | None = None) -> tuple[list[float], dict]:
    """Relevance 0..1 per candidate (a / 4, or c / 3 with no theme) and what the request cost. Each candidate gets
    c["_dec"] = {a, b, bProbs, aConf, bConf, c, cConf, doc}. Answers are cached on disk by (text, theme): a cached
    one costs nothing, so "Ask again" and a re-rank are free. Up to `workers` calls in flight, 4 after a 429 (each
    call retried 3 times on a 429, backing off). Raises Fallback on any other error, a cap or --no-spend."""
    if no_spend:
        raise Fallback("--no-spend", kind="cap")
    if not cands:
        return [], {"calls": 0, "tokens": 0, "usd": 0.0, "seconds": 0.0, "cached": 0}
    ledger = ledger or DayLedger()
    t0 = time.time()
    qs = questions(topic)
    if texts:
        prepared, fetch_st = [texts(c) for c in cands], {}
    else:
        prepared, fetch_st = prepare_texts(cands)
    t_text = time.time() - t0
    cached = {}
    for i, (t, _) in enumerate(prepared):
        try:
            got = json.loads(cache_path(t, topic, cache).read_text(encoding="utf-8"))
            cached[i] = got["answers"]
        except (OSError, ValueError, KeyError):
            pass
    todo = [i for i in range(len(cands)) if i not in cached]
    est = {i: estimate_tokens(prepared[i][0], qs) for i in todo}
    est_usd = usd(sum(est.values()))
    used = ledger.used()  # Fallback when it cannot be read
    if est_usd > request_cap:
        raise Fallback(f"the request would cost about ${est_usd:.3f}, over the ${request_cap:.2f} cap", kind="cap")
    if used + est_usd > ledger.cap:
        raise Fallback(f"today's decisions spend ${used:.3f} plus about ${est_usd:.3f} would pass the ${ledger.cap:.2f} day cap",
                       kind="day-cap")
    api = api or Decisions()
    spent = {"usd": 0.0, "tokens": 0, "calls": 0, "rate429": 0}
    lock = threading.Lock()
    failed: list[str] = []
    lat: list[float] = []
    log: list[list] = []  # per call: [start s after the first call, seconds, input tokens, in flight at the start]
    gate = Gate(max(1, workers))

    def one(i):
        if failed:
            return None
        with lock:
            if spent["usd"] + usd(est[i]) > request_cap or ledger.used() + usd(est[i]) > ledger.cap:
                failed.append("a cap would be passed")
                return None
        for attempt in range(4):
            with gate:
                t1 = time.time()
                try:
                    answers, tokens = api.ask(prepared[i][0], qs)
                    with lock:
                        lat.append(time.time() - t1)
                        log.append([round(t1 - t_api, 2), round(time.time() - t1, 2), tokens, gate.active])
                    break
                except Exception as e:
                    rate = " 429" in str(e) or isinstance(e, RateLimited)
                    if not rate or attempt == 3:
                        failed.append(str(e)[:200])
                        return None
            with lock:
                spent["rate429"] += 1
            gate.lower(4)  # the API says slow down: half as many at once from here on
            sleep(2 * 2 ** attempt)
        cost = usd(tokens)
        try:
            ledger.add(cost, tokens)
        except Exception as e:  # spent but not recorded: stop here, and say so
            failed.append(f"the decisions ledger could not be written ({type(e).__name__})")
            return None
        p = cache_path(prepared[i][0], topic, cache)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(f".{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps({"answers": answers, "tokens": tokens, "model": MODEL}), encoding="utf-8")
        tmp.replace(p)
        with lock:
            spent["usd"] += cost
            spent["tokens"] += tokens
            spent["calls"] += 1
        return answers

    t_api = time.time()
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        fresh = dict(zip(todo, ex.map(one, todo)))
    info = {"calls": spent["calls"], "tokens": spent["tokens"], "usd": round(spent["usd"], 6), "cached": len(cached),
            "estimateUsd": round(est_usd, 6), "seconds": round(time.time() - t0, 1), "textSeconds": round(t_text, 1), "fetch": fetch_st,
            "summaryOnly": sum(1 for _, d in prepared if d == "summary"),
            "apiSeconds": round(time.time() - t_api, 1), "workers": gate.limit, "rate429": spent["rate429"],
            "callSeconds": {"median": round(sorted(lat)[len(lat) // 2], 2) if lat else None,
                            "max": round(max(lat), 2) if lat else None}, "callLog": log}
    if failed or any(fresh.get(i) is None for i in todo):
        raise Fallback(f"{failed[0] if failed else 'an answer is missing'} (spent ${info['usd']:.4f} first)")
    results = [cached.get(i) if i in cached else fresh[i] for i in range(len(cands))]
    rel = []
    for c, ans, (_, doc) in zip(cands, results, prepared):
        a, b, cc = ans.get("a") or {}, ans.get("b") or {}, ans.get("c") or {}
        d = {"c": float(cc.get("score") or 0.0), "cConf": float(cc.get("confidence") or 0.0), "doc": doc}
        if topic:
            d.update(a=float(a.get("score") or 0.0), aConf=float(a.get("confidence") or 0.0),
                     b=str(b.get("choice") or "none"), bConf=float(b.get("confidence") or 0.0),
                     bProbs={k: round(float(v), 3) for k, v in (b.get("probabilities") or {}).items()})
            r = max(0.0, min(1.0, d["a"] / (len(THEME_LEVELS) - 1)))
        else:
            r = max(0.0, min(1.0, d["c"] / (len(VISIT_LEVELS) - 1)))
        c["_dec"] = d
        rel.append(r)
    return rel, info


PHRASE = {"place_itself": "the place itself", "person": "a person associated with it", "event": "an event there",
          "organisation": "an organisation or institution there", "architecture": "its architecture or design"}


def why(c: dict, topic: str | None, a_kind: str, where: str) -> str:
    line = _why(c, topic, a_kind, where)
    if (c.get("_dec") or {}).get("doc") == "summary":
        line += " Judged on its summary only."
    return line


def _why(c: dict, topic: str | None, a_kind: str, where: str) -> str:
    """The why line from what the API returned only: the kind of connection and the confidence, never a fact."""
    d = c.get("_dec") or {}
    doc = d.get("doc") or "source"
    if not topic:
        lvl = ["not much of a stop", "a minor stop", "worth a stop", "a highlight"][min(3, max(0, round(d.get("c", 0))))]
        return f"{a_kind[:1].upper() + a_kind[1:]} {where}; judged {lvl} for a visitor from its {doc}."
    a, b, conf = d.get("a", 0.0), d.get("b", "none"), d.get("bConf", 0.0)
    t = topic[:60]
    if c.get("_fill"):  # ticked to fill a thin theme: says so plainly
        link = "No link" if a < 1 or b == "none" else "Only a passing link"
        return (f"{link} to “{t}” in its {doc}; ticked as one of the most notable places on the route: "
                f"{a_kind} {where}.")
    close = c.get("_close")
    tail = (f" Kept although it is {close['m']} m along the route from {close['title'][:60]}, closer than the usual "
            f"{close['gap']} m, because it is a strong match.") if close else ""
    if a >= 1.5 and b in PHRASE:
        return f"Its {doc} ties it to “{t}” through {PHRASE[b]} ({round(100 * conf)}% sure): {a_kind} {where}.{tail}"
    if b == "none" or a < 0.75:
        return f"Nothing in its {doc} relates to “{t}”: {a_kind} {where}, ranked on the rest."
    return f"Its {doc} has only a minor link to “{t}”, through {PHRASE.get(b, 'the place')}: {a_kind} {where}.{tail}"
