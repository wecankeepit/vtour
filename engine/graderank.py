"""Stop ranking by letter grades with a reason, from the AI set up in engine/ai.py ("grades"; OFF unless
JE_STOP_RANKER=grades). googlong's search-result grader adapted to places, following its code (read-only clone,
main 1e65dcd): functions/src/grade.ts (RUBRIC, gradePrompt, candidateHeader, bodyOf, labelled, seededShuffle,
packBinders, parseReply, salvage, callBinder, gradeEntries), round2.ts (selectForRound2, round2Body,
round2Instruction), enrich.ts (SUMMARY_INSTRUCTION, NAMING_RULE), gemini.ts and web/src/order.ts (coupletKey,
gradedKey).

Round 1 grades MiniLM's top 80 against the theme: shuffled with a seed from the request, THEN labelled C001...
(so a label carries no rank), packed 40 to a binder (or fewer when the text runs long), one call per binder, a
12-word rationale written before each letter:
  A  the place is about this; it is what the person came for
  B  a real and substantial link, though partial
  C  related and worth knowing, but not what was asked
  D  the same broad subject, no bearing on the request
  F  not about this at all; shares words and nothing else
The reply is parsed, else the JSON object is found inside it, else the verdicts are salvaged by pattern; a verdict
counts only if its id was in the manifest and its letter is A-F; whatever is left without a verdict is re-packed
and retried once, then sorts below F, never imputed. A binder that fails leaves its places ungraded (googlong);
only when nothing at all could be graded does the request fall back to MiniLM.

Round 2 (googlong's second judge): the top 40 by round-1 grade groups (a whole group while it fits; the group that
would overshoot is cut by our score) get a "what" each (one call per place, from its text, never a grade:
googlong's summary instruction adapted), and are graded again, against each other only, from those summaries. The
order is googlong's majority judgment: places judged twice, then once, then not at all; within a tier the worse
letter, then the better (a consensus B beats a split A/C); then source quality and closeness. A theme match is a
majority letter of A or B; a strong match A. When too few match, and when there is no theme, the places are graded
once against the default topic for the honest fill.

Ours, not googlong's: every capitalised name and year in a rationale or a "what" must occur in that place's own
text, or it is not shown (counted in the note). Round 2's places are shuffled before labelling too.

Spend, where questions are paid (a subscription and free AI cost nothing per question): the Decisions ranker's caps and its ledger (one ledger for all paid stop ranking): $0.25 a request (both
rounds, the summaries and the fill grading together) and $1 a day, estimated before each step; --no-spend, a cap or
an unreadable ledger means MiniLM ranks the whole request (decisionrank.Fallback). Each verdict and summary is
cached per place (googlong's per-hit cache) by (rubric version, model, theme, text hash, round); ignore_cache and
no_write exist for measurement, and a run that ignores the cache does not write to it.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .decisionrank import DAY_CAP_USD, LEDGER, REQUEST_CAP_USD, SHARED, DayLedger, Fallback, cap_words, secret  # noqa: F401

# googlong grades with gemini-2.5-flash-lite, but this project's key gets "no longer available to new users" for it
# (HTTP 404, 2026-11-18, pointing to 3.5); 3.5 is what googlong measured as its migration target.
MODEL = os.environ.get("JE_GRADES_MODEL") or "gemini-3.5-flash-lite"
URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
# USD per million tokens (input, output), from Google's pricing page, read 2026-11-18.
PRICES = {"gemini-2.5-flash-lite": (0.10, 0.40), "gemini-3.1-flash-lite": (0.25, 1.50),
          "gemini-3.5-flash-lite": (0.30, 2.50)}
RUBRIC_VERSION = "g2"
BODY_WORDS = 1200
MAX_PER_BINDER = 40
BINDER_CHAR_BUDGET = 120_000 * 4
ROUND2_SIZE = 40
WHAT_EXTRA = 8
WORKERS = 6
LETTERS = "ABCDF"
VALUE = {"A": 1.0, "B": 0.75, "C": 0.5, "D": 0.25, "F": 0.0}
UNGRADED = 99      # googlong's UNGRADED_RANK: below F
CACHE = SHARED / "data" / "cache" / "grades"
CHARS_PER_TOKEN = 3.0
OUT_TOKENS_PER_VERDICT = 45
DEFAULT_TOPIC = "famous landmarks, history and sights worth stopping for"


def price(model: str = MODEL) -> tuple[float, float]:
    if model in ("bloomwinnow", "free") or model.startswith("openrouter/free") or model.endswith(":free"):
        return 0.0, 0.0                            # a subscription or free AI: nothing is paid per question
    model = model.removeprefix("google/")         # OpenRouter's name for the same model
    return PRICES.get(model, max(PRICES.values()))  # an unknown model is priced as the dearest


def usd(tokens_in: int, tokens_out: int, model: str = MODEL) -> float:
    pi, po = price(model)
    return tokens_in / 1e6 * pi + tokens_out / 1e6 * po


def thinking(model: str) -> dict:
    # 2.5 models take a budget of 0; gemini-3.5-flash-lite refuses it (googlong measured HTTP 400) and needs the
    # minimal level, which bought 0 thinking tokens there.
    return {"thinkingBudget": 0} if "2.5" in model else {"thinkingLevel": "minimal"}


# --- the API (gemini.ts) ------------------------------------------------------------------------------------

def _post(url, body, headers, timeout=120):
    import requests
    try:
        r = requests.post(url, json=body, headers=headers, timeout=timeout)
        return r.status_code, (r.json() if r.content else {})
    except (requests.RequestException, ValueError) as e:
        return 599, {"error": {"code": type(e).__name__, "message": ""}}


class Gemini:
    """One generateContent call: (reply text, input tokens, output tokens incl. thinking). http(url, body,
    headers) -> (status, body). The key goes in the x-goog-api-key header only, never in a URL, a log or an
    error."""

    def __init__(self, key: str | None = None, http=None, model: str = MODEL):
        self.key, self.http, self.model = key, http or _post, model

    def ask(self, prompt: str, schema: dict | None = None, max_out: int = 16384) -> tuple[str, int, int]:
        key = self.key or secret("GEMINI_API_KEY")
        cfg = {"thinkingConfig": thinking(self.model), "temperature": 0, "responseMimeType": "application/json",
               "maxOutputTokens": max_out}
        if schema:
            cfg["responseSchema"] = schema
        body = {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": cfg}
        st, resp = self.http(URL.format(model=self.model), body, {"x-goog-api-key": key, "Content-Type": "application/json"})
        if st != 200:
            err = resp.get("error") if isinstance(resp.get("error"), dict) else {}
            raise RuntimeError(f"Gemini {st}: {str(err.get('status') or err.get('code') or '')} "
                               f"{str(err.get('message') or '')[:160]}".strip())
        cand = (resp.get("candidates") or [{}])[0]
        text = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts") or []).strip()
        u = resp.get("usageMetadata") or {}
        out = int(u.get("candidatesTokenCount") or 0) + int(u.get("thoughtsTokenCount") or 0)
        return text, int(u.get("promptTokenCount") or 0), out


def asker(model: str | None = None):
    """Who answers here (engine/ai.py, JE_AI): bloomwinnow, OpenRouter, free AI, or Google's API when it is named.
    Fallback when nothing is set up: the free ranker on this computer orders the places."""
    from . import ai
    try:
        who = ai.choice()
    except LookupError as e:
        raise Fallback(str(e), kind="no-key") from None
    if who is None:
        raise Fallback("no AI is set up (BLOOMWINNOW_KEY or OPENROUTER_API_KEY)", kind="no-key")
    if who == "google":
        return Gemini(model=model or MODEL)
    if not ai.has(ai.KEYS[who]):
        raise Fallback(f"{ai.KEYS[who]} is not set", kind="no-key")
    return ai.OpenRouter() if who == "openrouter" else ai.Bloomwinnow(free=who == "free")


def asker_model() -> str:
    """The model's name for prices, caches and the request document, without needing a key."""
    from . import ai
    try:
        who = ai.choice()
    except LookupError:
        who = None
    return ai.OpenRouter().model if who == "openrouter" else who if who in ("bloomwinnow", "free") else MODEL


# --- round 1: the prompt (grade.ts) -------------------------------------------------------------------------

RUBRIC = """A - the place is about this; it is what the person came for.
B - a real and substantial link (a person, an event, what it was built for), though the place is about more than that.
C - related and worth knowing about, but not what was asked for: a minor or generic link.
D - same broad subject, no bearing on the request.
F - not about this at all. Shares words with the request and nothing else."""


def grade_prompt(theme: str, ids: list[str], binder: str, lang: str = "en") -> str:
    return lang_line(lang) + f"""You are grading places along a route for a tour, for someone who asked for: {theme}

First, restate what this person wants to see in one sentence. Then grade EVERY candidate below.

{RUBRIC}

Grade on substance, not on word overlap. A place whose text repeats the person's words and has nothing to do with
them is an F; a place whose text never uses their words but is about what they asked for is an A. Do not grade on
the length of the text, on how well it is written, or on how famous or worth visiting the place is - only on whether
it bears on what was asked.

Most places are usually D or F. That is the normal shape of a route and not a sign you are being harsh. Do not
spread grades across the alphabet to make the list look balanced.

Write the rationale BEFORE the grade for each candidate, and let the rationale decide the grade rather than the
other way round. At most 12 words: what in this text bears on the request, or what is missing, naming the person,
event or fact. Not "relevant to the theme" - say what it actually contains.

Return one JSON object and nothing else:

{{"visitor_wants": "<one sentence>", "verdicts": [{{"candidate_id": "<id>", "rationale": "<at most 12 words>", "grade": "A"|"B"|"C"|"D"|"F"}}]}}

Exactly one verdict per candidate_id in this manifest, and no others. Never invent an id.

Manifest: {", ".join(ids)}

{binder}"""


def candidate_header(c: dict, words: int) -> str:
    """One line saying what this is (googlong's candidateHeader), with the detour we know and it does not."""
    parts = [c.get("kind") or "place", c.get("source") or "source", f"{round(c.get('offRouteM') or 0)} m off the route",
             f"{words:,} words" if words else "length unknown"]
    return f"[{' · '.join(parts)}]"


def body_of(c: dict, text: str, doc: str) -> str:
    """What the grader reads for one place: the header, the title and its source link, then its own text cut at
    1,200 words (bodyOf). An OSM entry has its tags only, and says so."""
    body = text.split("\n\n", 1)[1] if "\n\n" in text else text
    words = len(body.split())
    head = f"{candidate_header(c, words)} {c.get('title') or '(untitled)'}\n{c.get('sourceUrl') or ''}\n"
    if doc == "map entry":
        return f"{head}{body}\n(no text beyond these tags)"
    if not body.strip():
        return f"{head}(no text; nothing but the title is available)"
    return head + (cap_words(body, BODY_WORDS) if words > BODY_WORDS else body)


def labelled(items: list) -> list[tuple[str, object]]:
    """C001... in the order given, which must already be the shuffled one (labelled)."""
    return [(f"C{i + 1:03d}", it) for i, it in enumerate(items)]


def seeded_shuffle(items: list, seed: str) -> list:
    """googlong's seededShuffle: mulberry32 over an FNV-1a hash of the seed string, Fisher-Yates from the end."""
    h = 2166136261
    for ch in seed:
        h ^= ord(ch) & 0xFFFF
        h = (h * 16777619) & 0xFFFFFFFF
    a = h

    def rand():
        nonlocal a
        a = (a + 0x6D2B79F5) & 0xFFFFFFFF
        t = _imul(a ^ (a >> 15), 1 | a)
        t = ((t + _imul(t ^ (t >> 7), 61 | t)) & 0xFFFFFFFF) ^ t
        return ((t ^ (t >> 14)) & 0xFFFFFFFF) / 4294967296

    out = list(items)
    for i in range(len(out) - 1, 0, -1):
        j = int(rand() * (i + 1))
        out[i], out[j] = out[j], out[i]
    return out


def _imul(x: int, y: int) -> int:
    return ((x & 0xFFFFFFFF) * (y & 0xFFFFFFFF)) & 0xFFFFFFFF


def request_seed(theme: str, ids: list[str]) -> str:
    """The same request (theme and candidates) shuffles the same way, so it shards into the same binders."""
    return hashlib.sha1(f"{theme}\n{'|'.join(sorted(ids))}".encode("utf-8")).hexdigest()


def pack_binders(entries: list[dict], budget: int = BINDER_CHAR_BUDGET) -> list[list[dict]]:
    """packBinders: in order, at most 40 to a binder or fewer when the bodies would pass the character budget; a
    single over-long entry still gets a binder of its own."""
    binders, cur, chars = [], [], 0
    for e in entries:
        size = len(e["body"])
        if cur and (len(cur) >= MAX_PER_BINDER or chars + size > budget):
            binders.append(cur)
            cur, chars = [], 0
        cur.append(e)
        chars += size
    if cur:
        binders.append(cur)
    return binders


# --- reading the reply (parseReply, salvage) ----------------------------------------------------------------

def _wants_of(obj: dict) -> str:
    w = obj.get("visitor_wants") or obj.get("searcher_wants") or obj.get("wants")
    return w.strip() if isinstance(w, str) else ""


def _read_verdicts(obj: dict):
    raw = obj.get("verdicts")
    if not isinstance(raw, list):
        return None
    out = []
    for v in raw:
        if not isinstance(v, dict):
            continue
        vid = v.get("candidate_id").strip().upper() if isinstance(v.get("candidate_id"), str) else ""
        g = v.get("grade").strip().upper() if isinstance(v.get("grade"), str) else ""
        if vid and g:
            out.append({"id": vid, "grade": g, "why": v["rationale"].strip() if isinstance(v.get("rationale"), str) else ""})
    return out


def _try(s: str):
    try:
        v = json.loads(s)
        return v if isinstance(v, dict) else None
    except ValueError:
        return None


def parse_reply(text: str) -> dict | None:
    """{wants, verdicts: [{id, grade, why}], salvaged}: parse it; else find the JSON object inside whatever else
    was said; else pull the verdicts out of broken JSON by pattern (an id followed by a letter)."""
    d = _try(text or "")
    if d is not None:
        v = _read_verdicts(d)
        if v is not None:
            return {"wants": _wants_of(d), "verdicts": v, "salvaged": False}
    cleaned = re.sub(r"```(?:json)?", "", text or "", flags=re.I)
    depth, start = 0, -1
    for i, ch in enumerate(cleaned):
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0 and start >= 0:
                obj = _try(cleaned[start:i + 1])
                v = _read_verdicts(obj) if obj else None
                if obj and v is not None:
                    return {"wants": _wants_of(obj), "verdicts": v, "salvaged": False}
                start = -1
    return salvage(text or "")


def salvage(text: str) -> dict | None:
    verdicts = []
    for chunk in re.split(r'"candidate_id"\s*:\s*', text)[1:]:
        i = re.match(r'^"?\s*(C\d+)', chunk, flags=re.I)
        g = re.search(r'"grade"\s*:\s*"([A-Fa-f])"', chunk)
        if not i or not g:
            continue
        r = re.search(r'"rationale"\s*:\s*"((?:[^"\\]|\\.)*)"', chunk)
        verdicts.append({"id": i.group(1).upper(), "grade": g.group(1).upper(), "why": r.group(1).strip() if r else ""})
    if not verdicts:
        return None
    w = re.search(r'"(?:visitor|searcher)_wants"\s*:\s*"((?:[^"\\]|\\.)*)"', text)
    return {"wants": w.group(1).strip() if w else "", "verdicts": verdicts, "salvaged": True}


# --- the name check (ours) ----------------------------------------------------------------------------------

_TOKEN = re.compile(r"[A-Za-z][A-Za-z'’-]*|\d{4}s?")
_SUFFIXES = ("ary", "ian", "ans", "an", "ers", "er", "ies", "es", "s", "ic", "al", "ism", "ist", "ists", "ed", "ing")


def _stem(w: str) -> str:
    for suf in sorted(_SUFFIXES, key=len, reverse=True):
        if w.endswith(suf) and len(w) - len(suf) >= 4:
            return w[: -len(suf)]
    return w


def missing_names(rationale: str, text: str, theme: str = "") -> list[str]:
    """The capitalised names and the years in the rationale that the place's text (and the theme) do not have.
    Words are compared by stem ("Revolutionary" finds "Revolution", "Quakers" finds "Quaker"), each part of a
    hyphenated word on its own, and "1980s" is found by any year of that decade. A sentence's first word counts
    only when the next word is capitalised too (part of a name)."""
    hay = re.sub(r"\s+", " ", (text or "") + " " + (theme or "")).lower()
    toks = [(m.group(0).rstrip("'’-"), m.start()) for m in _TOKEN.finditer(rationale or "")]
    bad = []
    for i, (t, pos) in enumerate(toks):
        if not t:
            continue
        if t[0].isdigit():
            if t.endswith("s"):
                if not re.search(re.escape(t[:3]) + r"\d", hay):
                    bad.append(t)
            elif t not in hay:
                bad.append(t)
            continue
        if not t[0].isupper() or t == "I":
            continue
        start = pos == 0 or re.search(r"[.!?:;]\s*$", rationale[:pos]) is not None
        nxt = toks[i + 1][0] if i + 1 < len(toks) else ""
        if start and not nxt[:1].isupper():
            continue
        for part in re.sub(r"['’]s$", "", t).split("-"):
            if not part or not part[0].isupper():
                continue  # a lower-case part after a hyphen ("Revolutionary-era")
            if not re.search(r"(?<![a-z])" + re.escape(_stem(part.lower())), hay):
                bad.append(t)
                break
    return bad


def name_check(rationale: str, text: str, theme: str = "") -> bool:
    """Every capitalised name and every year in the rationale occurs in the place's text (or the theme)."""
    return not missing_names(rationale, text, theme)


def lang_of(cands: list[dict]) -> str:
    """The viewer's language the candidates were marked with (finish sets `_lang`), "en" when none."""
    from .placenames import norm_lang
    return norm_lang(next((c.get("_lang") for c in cands if c.get("_lang")), "en"))


def hay_of(c: dict, text: str) -> str:
    """What a name in a rationale or a "what" may come from: the place's text, every name it goes by, and, for a
    Greek or Cyrillic text, the text transliterated ("Mourtzinos" is in "Πύργος Μούρτζινου")."""
    from .placenames import scripts, transliterate, variants
    extra = list(variants(c))
    if c.get("_modelName"):
        extra.append(c["_modelName"])
    if scripts(text or "") & {"GREEK", "CYRILLIC"}:
        extra.append(transliterate(text))
    return (text or "") + " " + " ".join(extra)


def lang_line(lang: str) -> str:
    from .placenames import lang_name
    return "" if lang == "en" else f"Write every rationale and summary in {lang_name(lang)}.\n\n"


# --- caching (per place, as googlong's grades collection) ---------------------------------------------------

def _key(*parts) -> str:
    return hashlib.sha1("\n".join(str(p) for p in (RUBRIC_VERSION, *parts)).encode("utf-8")).hexdigest()


def _path(key: str) -> Path:
    return CACHE / key[:2] / f"{key}.json"


class Store:
    def __init__(self, ignore_cache: bool = False, no_write: bool = False):
        self.ignore, self.no_write = ignore_cache, no_write or ignore_cache

    def get(self, key: str):
        if self.ignore:
            return None
        try:
            return json.loads(_path(key).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def put(self, key: str, rec: dict) -> None:
        if self.no_write:  # an experiment must not decide stored state as a side effect of running
            return
        from . import net
        p = _path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        net.write_atomic(p, json.dumps(rec, ensure_ascii=False))


def text_hash(text: str) -> str:
    return hashlib.sha1((text or "").encode("utf-8")).hexdigest()[:16]


# --- a request's spend --------------------------------------------------------------------------------------

class Spend:
    """One request's spend against the request cap and the shared day ledger; checked before every step."""

    def __init__(self, ledger: DayLedger | None = None, request_cap: float = REQUEST_CAP_USD, model: str | None = None,
                 start_usd: float = 0.0):
        """start_usd: what this request document already spent (earlier asks): the request cap counts it."""
        self.ledger, self.cap, self.model = ledger or DayLedger(LEDGER), request_cap, model or asker_model()
        self.start = float(start_usd or 0.0)
        self.usd, self.tin, self.tout, self.calls = self.start, 0, 0, 0
        self.lock = threading.Lock()

    def check(self, est_usd: float, what: str) -> None:
        if price(self.model) == (0.0, 0.0):
            return
        used = self.ledger.used()  # Fallback when it cannot be read
        if self.usd + est_usd > self.cap:
            raise Fallback(f"{what} would bring the request to about ${self.usd + est_usd:.3f}, over the "
                           f"${self.cap:.2f} cap", kind="cap")
        if used + est_usd > self.ledger.cap:
            raise Fallback(f"today's paid stop ranking ${used:.3f} plus about ${est_usd:.3f} would pass the "
                           f"${self.ledger.cap:.2f} day cap", kind="day-cap")

    def add(self, tin: int, tout: int) -> None:
        cost = usd(tin, tout, self.model)
        self.ledger.add(cost, tin + tout)
        with self.lock:
            self.usd += cost
            self.tin += tin
            self.tout += tout
            self.calls += 1


def estimate(prompt_chars: int, verdicts: int) -> float:
    return usd(int(prompt_chars / CHARS_PER_TOKEN) + 50, verdicts * OUT_TOKENS_PER_VERDICT + 100)


# --- grading: pack, call, retry once (gradeEntries) ---------------------------------------------------------

def grade_entries(entries: list[dict], build, api: Gemini, spend: Spend, stats: dict) -> tuple[dict, str]:
    """{label: (grade, why)} for entries [{id, body}], and the restatement. Binders run at once; a binder that
    fails leaves its places ungraded (and counted); whatever is still missing is re-packed and retried once."""
    verdicts: dict[str, tuple[str, str]] = {}
    wants = [""]
    ids = {e["id"] for e in entries}

    def call(binder):
        prompt = build([e["id"] for e in binder], "\n\n".join(f"# {e['id']}\n{e['body']}" for e in binder))
        try:
            text, tin, tout = api.ask(prompt)
        except Exception as e:  # noqa: BLE001 — googlong: warn, and its places go ungraded
            with spend.lock:
                stats["binderErrors"] += 1
                stats.setdefault("lastError", str(e)[:200])
            return {}
        spend.add(tin, tout)
        parsed = parse_reply(text)
        got = {}
        if parsed is None:
            with spend.lock:
                stats["unparseable"] += 1
            return got
        with spend.lock:
            stats["salvaged"] += int(parsed["salvaged"])
            if parsed["wants"] and not wants[0]:
                wants[0] = parsed["wants"][:300]
        manifest = {e["id"] for e in binder}
        for v in parsed["verdicts"]:
            if v["id"] not in manifest:   # an invented id is dropped, never attached to a neighbour
                with spend.lock:
                    stats["invented"] += 1
                continue
            if v["grade"] not in LETTERS:
                with spend.lock:
                    stats["badGrade"] += 1
                continue
            got.setdefault(v["id"], (v["grade"], " ".join(v["why"].split())[:200]))
        return got

    def run(binders):
        spend.check(sum(estimate(sum(len(e["body"]) for e in b) + 2500, len(b)) for b in binders), "grading")
        with ThreadPoolExecutor(max_workers=max(1, min(WORKERS, len(binders)))) as ex:
            for got in ex.map(call, binders):
                for k, v in got.items():
                    verdicts.setdefault(k, v)

    if not entries:
        return verdicts, ""
    budget = getattr(api, "max_chars", BINDER_CHAR_BUDGET)
    run(pack_binders(entries, budget))
    missed = [e for e in entries if e["id"] not in verdicts and e["id"] in ids]
    if missed:
        stats["retried"] += len(missed)
        run(pack_binders(missed, budget))
    return verdicts, wants[0]


def _stats() -> dict:
    return {"invented": 0, "badGrade": 0, "salvaged": 0, "retried": 0, "binderErrors": 0, "unparseable": 0}


def round1(theme: str, cands: list[dict], texts: list[tuple[str, str]], api: Gemini, spend: Spend, store: Store,
           stats: dict) -> tuple[list[tuple[str, str] | None], str]:
    """One verdict per candidate (or None), cached per place: shuffle, then label, then pack."""
    lang = lang_of(cands)
    keys = [_key("r1", api.model, theme.lower().strip(), text_hash(t), *([lang] if lang != "en" else []))
            for t, _ in texts]
    out: list = [None] * len(cands)
    todo = []
    for i, k in enumerate(keys):
        rec = store.get(k)
        if rec and rec.get("grade") in LETTERS:
            out[i] = (rec["grade"], rec.get("why", ""))
        else:
            todo.append(i)
    stats["cached"] = stats.get("cached", 0) + len(cands) - len(todo)
    wants = ""
    if todo:
        ordered = seeded_shuffle(todo, request_seed(theme, [str(cands[i].get("id")) for i in todo]))
        entries, by_id = [], {}
        for lab, i in labelled(ordered):
            entries.append({"id": lab, "body": body_of(cands[i], *texts[i])})
            by_id[lab] = i
        got, wants = grade_entries(entries, lambda ids, binder: grade_prompt(theme, ids, binder, lang), api, spend, stats)
        for lab, v in got.items():
            i = by_id[lab]
            out[i] = v
            store.put(keys[i], {"grade": v[0], "why": v[1], "title": cands[i].get("title")})
    return out, wants


# --- round 2 (round2.ts) ------------------------------------------------------------------------------------

NO_SUMMARY_NOTE = ("NOTE: this place has no summary yet, as a matter of how we fetch it rather than because there was "
                   "nothing to say about it. Only its source's own blurb appears below. It is shorter than the others "
                   "for that reason. Judge it on what is here and do not let its brevity count against it.")


def select_round2(items: list[tuple[int, str]], size: int = ROUND2_SIZE, pick=None) -> list[int]:
    """selectForRound2: whole grade groups from the top while they fit; the group that would overshoot supplies
    the rest through pick (googlong cuts it longest first; we pass our score). items: (candidate index, letter)."""
    out: list[int] = []
    for g in LETTERS:
        group = [i for i, x in items if x == g]
        if not group:
            continue
        room = size - len(out)
        if room <= 0:
            break
        out += group if len(group) <= room else (pick(group, room) if pick else group[:room])
    return out


def round2_body(c: dict, what: str | None) -> str:
    head = " · ".join([c.get("kind") or "place", c.get("source") or "source", f"{round(c.get('offRouteM') or 0)} m off the route"])
    body = f"WHAT: {what}" if what else f"{NO_SUMMARY_NOTE}\nWHAT: {c.get('blurb') or '(the source gave no blurb either)'}"
    return f"[{head}] {c.get('title') or '(untitled)'}\n{c.get('sourceUrl') or ''}\n{body}"


def round2_instruction(theme: str, cards: list[tuple[dict, str | None]]) -> str:
    thin = sum(1 for _, w in cards if not w)
    return ("You are grading places for a tour a second time, against a narrower field.\n\n"
            f"The person asked for: {theme}\n\n"
            "Every place below already earned a top grade against the whole set along the route. They are the "
            "finalists. Grade them A to F **against each other only** - a grade that was right against the whole "
            f"route is not automatically right against these {len(cards)}.\n\n"
            + (f"{thin} of these {len(cards)} have no summary yet and are marked as such. Their entries are shorter "
               "for that reason alone.\n\n" if thin else "")
            + f"Write each rationale in {_lname(cards)}, one sentence of at most 20 words, saying what this one offers that "
            "its rivals here do not.\n\n"
            'Return {"verdicts":[{"candidate_id":"C001","grade":"A","rationale":"..."}]} with one entry per '
            "candidate, and write the rationale before the grade.")


def round2(theme: str, cands: list[dict], idx: list[int], whats_: dict, texts: list, api: Gemini, spend: Spend,
           store: Store, stats: dict) -> dict[int, tuple[str, str]]:
    """{candidate index: (grade, why)} for the round-2 pool, graded against each other from their summaries.
    Cached by the pool itself (a round-2 grade belongs to the field it was given), shuffled before labelling."""
    cards = [(cands[i], whats_.get(cands[i]["id"])) for i in idx]
    lang = lang_of([c for c, _ in cards])
    pool_key = _key("r2", api.model, theme.lower().strip(), *sorted(text_hash(round2_body(c, w)) for c, w in cards),
                    *([lang] if lang != "en" else []))
    rec = store.get(pool_key)
    if rec:
        stats["cached2"] = len(idx)
        by_id = {str(cands[i]["id"]): i for i in idx}
        return {by_id[k]: tuple(v) for k, v in rec.get("verdicts", {}).items() if k in by_id}
    ordered = seeded_shuffle(list(range(len(idx))), request_seed("r2 " + theme, [str(cands[i]["id"]) for i in idx]))
    entries, by_lab = [], {}
    for lab, j in labelled(ordered):
        entries.append({"id": lab, "body": round2_body(*cards[j])})
        by_lab[lab] = idx[j]
    instr = round2_instruction(theme, cards)
    got, _ = grade_entries(entries, lambda ids, binder: instr + "\n\n" + binder, api, spend, stats)
    out = {by_lab[lab]: v for lab, v in got.items()}
    if out:
        store.put(pool_key, {"verdicts": {str(cands[i]["id"]): list(v) for i, v in out.items()}})
    return out


# --- the order (order.ts) -----------------------------------------------------------------------------------

def couplet_key(a: str | None, b: str | None) -> tuple[int, int]:
    """(majority, gauge): with two judges the majority grade is the lower middlemost - the worse letter - and the
    gauge the better; one judge's letter is both; none sorts below F."""
    r = sorted(LETTERS.index(x) for x in (a, b) if x and x in LETTERS)
    if not r:
        return UNGRADED, UNGRADED
    if len(r) == 1:
        return r[0], r[0]
    return r[1], r[0]


def graded_key(g: dict) -> tuple[int, int, int]:
    """(tier, majority, gauge): judged twice, then once, then not at all (gradedKey)."""
    tier = 0 if g.get("g2") else 1 if g.get("g1") else 2
    return (tier, *couplet_key(g.get("g1"), g.get("g2")))


# --- the "what" (enrich.ts SUMMARY_INSTRUCTION) -------------------------------------------------------------

_LACK = re.compile(r"\b(the|this) (provided |given )?(text|article|story|entry|source)s? (does not|doesn't|do not|"
                   r"contains? no|makes? no|has no|offers? no|provides? no|gives? no)\b|\bno (specific |further )?"
                   r"(information|mention|details?) (about|on|regarding|related to|of)\b|\bnot (mentioned|stated) in "
                   r"the (text|article)\b", re.I)


def drop_lack(what: str) -> str:
    """The summary without its sentences about what the text lacks ("The text does not mention feminism...") -
    the instruction forbids them and the model still writes some; they read badly on a card."""
    parts = re.split(r"(?<=[.!?])\s+", what or "")
    return " ".join(p for p in parts if p and not _LACK.search(p)).strip()


WHAT_VERSION = "w2"  # the summary instruction's own version: a new wording asks again, the grades stay cached
WHAT_SCHEMA = {"type": "OBJECT", "properties": {"what": {"type": "STRING"}}, "required": ["what"]}
WHAT_NAME_SCHEMA = {"type": "OBJECT", "properties": {"what": {"type": "STRING"}, "name": {"type": "STRING"}},
                    "required": ["what", "name"]}
WHAT_MANY_SCHEMA = {"type": "OBJECT", "properties": {"items": {"type": "ARRAY", "items": {
    "type": "OBJECT", "properties": {"i": {"type": "INTEGER"}, "what": {"type": "STRING"}, "name": {"type": "STRING"}},
    "required": ["i", "what"]}}}, "required": ["items"]}


def _lname(cards) -> str:
    from .placenames import lang_name
    return lang_name(lang_of([c for c, _ in cards]))


def wants_name(c: dict) -> bool:
    """This place's title is not in the viewer's language's script: the "what" call names it too."""
    from .placenames import needs_translation
    return needs_translation(c.get("title") or "", lang_of([c]))


def what_prompt(theme: str, c: dict, text: str, doc: str) -> str:
    from .placenames import lang_name
    lang = lang_of([c])
    ln = lang_name(lang)
    named = wants_name(c)
    name_part = (f"- \"name\": the place's name in {ln}, as a {ln} guidebook would print it: translate the words that "
                 "say what kind of place it is, transliterate the proper nouns, and keep any name already written in "
                 f"the Latin alphabet exactly as it is (\"Πύργος Μούρτζινου\" -> \"Mourtzinos Tower\"; \"Λαογραφική "
                 "Συλλογή Μάνης\" -> \"Mani Folklore Collection\"). Only the name, never empty.\n" if named else "")
    return (f"You annotate one place on a tour route. The person asked for: \"{theme}\".\n"
            + (f"Write in {ln}.\n" if lang != "en" else "")
            + f"Below is its text from {c.get('source') or 'its source'} (title: \"{c.get('title')}\").\n"
            "Return JSON:\n"
            "- \"what\": one or two sentences, at most 60 words. One job: say what this place IS, then what in it "
            "bears on the request.\n"
            "  * Open by naming the place concretely - what kind of place, built or founded by whom, when. Include "
            "the people and the dates ONLY where the text shows them; never invent a name or a date, and simply omit "
            "what the text does not say.\n"
            "  * Then what the text actually says that bears on the request: specific facts, names, numbers. Not the "
            "request restated. Mention the request ONLY when the text itself shows the link; when it does not, say "
            "only what the place is (a second sentence about the place itself if there is more to say) and do not "
            "mention the request at all. Never write that the text lacks something: no \"the text does not "
            "mention...\", no \"no information regarding...\".\n"
            "  * Name people, places and terms plainly. What is banned is padding about relevance: \"relevant to the "
            "request\", \"a good stop\", \"worth visiting\".\n"
            + name_part + "\nTEXT:\n" + body_of(c, text, doc))


def _take_name(c: dict, name: str | None, st: dict) -> None:
    """The model's name for a place, kept (as `_modelName`) only when it passes the checks: not empty, in the
    viewer's script, every Latin-script proper noun of the original kept."""
    from .placenames import check_name
    if not name:
        return
    if check_name(name, c.get("titleOriginal") or c.get("title") or "", lang_of([c])):
        c["_modelName"] = name
    else:
        st["badName"] = st.get("badName", 0) + 1


def whats(cands: list[dict], texts: list, theme: str, api: Gemini, spend: Spend, store: Store) -> tuple[dict, dict]:
    """({id: what}, stats) for these candidates, one call each, cached per place by (theme, text). A summary whose
    names or years are not in the text is not used (counted)."""
    st = {"nameFail": 0, "errors": 0, "calls": 0, "cached": 0}
    jobs, out = [], {}
    for c, (t, doc) in zip(cands, texts):
        lang, named = lang_of([c]), wants_name(c)
        k = _key("what", WHAT_VERSION, api.model, theme.lower().strip(), text_hash(t),
                 *([lang] if lang != "en" else []), *(["name"] if named else []))
        rec = store.get(k)
        if rec is not None and rec.get("what") and (not named or rec.get("name")):
            st["cached"] += 1
            _take_name(c, rec.get("name"), st)
            w = drop_lack(rec["what"])
            if w and name_check(w, hay_of(c, t), theme):
                out[c["id"]] = w
            elif w:
                st["nameFail"] += 1
        else:  # not asked yet (or stored empty by an older check): ask
            jobs.append((c, t, doc, k))
    if jobs:
        spend.check(sum(usd(int(len(what_prompt(theme, c, t, d)) / CHARS_PER_TOKEN) + 50, 120) for c, t, d, _ in jobs),
                    "the summaries")

    def ask(batch) -> list:
        """What was answered for each of these places: one question each, or several places in one question where
        questions are what is counted (api.pack)."""
        if pack == 1:
            c, t, doc, _ = batch[0]
            named = wants_name(c)
            text, tin, tout = api.ask(what_prompt(theme, c, t, doc), schema=WHAT_NAME_SCHEMA if named else WHAT_SCHEMA,
                                      max_out=340 if named else 300)
            spend.add(tin, tout)
            return [_read(batch[0], _try(text) or {})]
        text, tin, tout = api.ask(
            f"Below are {len(batch)} separate tasks, numbered from 0. Do each one by itself, from its own text only. Return "
            '{"items":[{"i":0, ...}]}: one entry a task, holding the task\'s number and the fields it asks for.\n\n'
            + "\n\n".join(f"=== TASK {i} ===\n{what_prompt(theme, c, t, d)}" for i, (c, t, d, _) in enumerate(batch)),
            schema=WHAT_MANY_SCHEMA, max_out=400 * len(batch))
        spend.add(tin, tout)
        items = (_try(text) or {}).get("items")
        by_i = {str(e.get("i")): e for e in items if isinstance(e, dict)} if isinstance(items, list) else {}
        return [_read(job, by_i.get(str(i)) or {}) for i, job in enumerate(batch)]

    def _read(job, got: dict):
        c, t, doc, k = job
        named = wants_name(c)
        raw = " ".join(str(got.get("what") or "").split())
        name = " ".join(str(got.get("name") or "").split())[:160] if named else ""
        _take_name(c, name, st)
        w = drop_lack(raw)
        ok = bool(w) and name_check(w, hay_of(c, t), theme)
        words = w.split()
        w = " ".join(words[:60]) + ("…" if len(words) > 60 else "")
        return c, k, w, ok, name

    pack = max(1, getattr(api, "pack", 1))
    batches = [jobs[i:i + pack] for i in range(0, len(jobs), pack)]
    done = []
    with ThreadPoolExecutor(max_workers=max(1, min(WORKERS, len(batches) or 1))) as ex:
        for batch, f in [(b, ex.submit(ask, b)) for b in batches]:
            try:
                done += f.result()
                st["calls"] += 1
            except Exception:  # noqa: BLE001 — those places keep their source's blurb
                st["errors"] += len(batch)
    if done:
        for c, k, w, ok, name in done:
            if w:
                store.put(k, {"what": w, **({"name": name} if name else {})})   # stored as written (less any "the text lacks" sentence); checked on read
            if not ok:
                st["nameFail"] += 1
                continue
            out[c["id"]] = w
    return out, st


# --- the ranker ---------------------------------------------------------------------------------------------

def relevance(topic: str | None, cands: list[dict], no_spend: bool = False, api: Gemini | None = None,
              ledger: DayLedger | None = None, request_cap: float = REQUEST_CAP_USD, texts=None,
              ignore_cache: bool = False, no_write: bool = False, spend: Spend | None = None,
              scores: list[float] | None = None) -> tuple[list[float], dict]:
    """Relevance 0..1 per candidate (the mean letter value) and what the request cost. Each candidate gets
    c["_grade"] = {g1, r1, g2, r2, ok1, ok2, doc, theme, text, what} and c["_gkey"] (tier, majority, gauge).
    scores (the caller's own, best first) cut the round-2 boundary group. With no theme there is one round
    against the default topic."""
    if no_spend:
        raise Fallback("--no-spend", kind="cap")
    t0 = time.time()
    api = api or asker()
    if isinstance(api, Gemini) and not api.key:
        try:
            api.key = secret("GEMINI_API_KEY")
        except LookupError as e:
            raise Fallback(str(e), kind="no-key") from None
    spend = spend or Spend(ledger, request_cap, api.model)
    store = Store(ignore_cache, no_write)
    if not cands:
        return [], {"calls": 0, "tokens": 0, "usd": 0.0, "seconds": 0.0}
    from .decisionrank import prepare_texts
    if texts:
        prepared, fetch_st = [texts(c) for c in cands], {}
    else:
        prepared, fetch_st = prepare_texts(cands)
    t_text = time.time() - t0
    theme = topic or DEFAULT_TOPIC
    stats = _stats()
    t1 = time.time()
    r1, wants = round1(theme, cands, prepared, api, spend, store, stats)
    if not any(r1) and (stats["binderErrors"] or stats["unparseable"]):
        raise Fallback(stats.get("lastError") or "no grade came back")
    what_map: dict = {}
    r2: dict = {}
    wst: dict = {}
    pool: list[int] = []
    if topic:
        sc = scores or [float(c.get("_mscore") or 0.0) for c in cands]
        pool = select_round2([(i, v[0]) for i, v in enumerate(r1) if v],
                             pick=lambda group, take: sorted(group, key=lambda i: -sc[i])[:take])
        what_map, wst = whats([cands[i] for i in pool], [prepared[i] for i in pool], theme, api, spend, store)
        r2 = round2(theme, cands, pool, what_map, prepared, api, spend, store, stats) if pool else {}
    rel, name_fail, disagree, ungraded = [], 0, 0, 0
    for i, c in enumerate(cands):
        v1, v2 = r1[i], r2.get(i)
        ok1 = bool(v1) and name_check(v1[1], hay_of(c, prepared[i][0]), theme)
        ok2 = bool(v2) and name_check(v2[1], hay_of(c, prepared[i][0]) + " " + (what_map.get(c["id"]) or ""), theme)
        name_fail += int(bool(v1) and not ok1) + int(bool(v2) and not ok2)
        g = {"g1": v1[0] if v1 else None, "r1": v1[1] if v1 else "", "ok1": ok1,
             "g2": v2[0] if v2 else None, "r2": v2[1] if v2 else "", "ok2": ok2,
             "doc": prepared[i][1], "theme": theme, "text": prepared[i][0], "what": what_map.get(c["id"]),
             "name": c.get("_modelName")}
        maj, gauge = couplet_key(g["g1"], g["g2"])
        g["worse"], g["better"] = maj, gauge
        if g["g1"] and g["g2"] and abs(LETTERS.index(g["g1"]) - LETTERS.index(g["g2"])) > 1:
            disagree += 1
        if not (g["g1"] or g["g2"]):
            ungraded += 1
        c["_grade"], c["_gkey"] = g, graded_key(g)
        known = [x for x in (g["g1"], g["g2"]) if x]
        rel.append(sum(VALUE[x] for x in known) / len(known) if known else 0.0)
    info = {"calls": spend.calls, "cached": stats.get("cached", 0), "tokensIn": spend.tin, "tokensOut": spend.tout,
            "tokens": spend.tin + spend.tout, "usd": round(spend.usd - spend.start, 6), "seconds": round(time.time() - t0, 1),
            "textSeconds": round(t_text, 1), "apiSeconds": round(time.time() - t1, 1), "fetch": fetch_st,
            "summaryOnly": sum(1 for _, d in prepared if d == "summary"), "round2": len(pool),
            "round2Graded": len(r2), "nameFail": name_fail, "whatNameFail": wst.get("nameFail", 0),
            "disagree": disagree, "ungraded": ungraded, "wants": wants, "model": api.model, "spend": spend,
            **{k: stats[k] for k in ("invented", "badGrade", "salvaged", "retried", "binderErrors", "unparseable")}}
    return rel, info


def add_worth(cands: list[dict], api: Gemini | None = None, spend: Spend | None = None, store: Store | None = None) -> dict:
    """Grade the (already graded) candidates against the default topic, one round: their general worth, for the
    honest fill. Sets c["_grade"]["worth"] = (letter or None, rationale, name check)."""
    api = api or asker()
    spend = spend or Spend(model=api.model)
    graded = [c for c in cands if c.get("_grade")]
    texts = [(c["_grade"]["text"], c["_grade"]["doc"]) for c in graded]
    stats = _stats()
    got, _ = round1(DEFAULT_TOPIC, graded, texts, api, spend, store or Store(), stats)
    for c, v, (t, _) in zip(graded, got, texts):
        c["_grade"]["worth"] = (v[0], v[1], name_check(v[1], hay_of(c, t), DEFAULT_TOPIC)) if v else (None, "", False)
    return stats


def more_whats(cands: list[dict], api: Gemini | None = None, spend: Spend | None = None) -> tuple[dict, dict]:
    """Summaries for graded candidates that have none yet (a ticked fill outside the round-2 pool, the next few)."""
    api = api or asker()
    spend = spend or Spend(model=api.model)
    need = [c for c in cands if c.get("_grade") and (not c["_grade"].get("what")
                                                     or (wants_name(c) and not c.get("_modelName")))]
    if not need:
        return {}, {}
    theme = need[0]["_grade"]["theme"]
    got, st = whats(need, [(c["_grade"]["text"], c["_grade"]["doc"]) for c in need], theme, api, spend, Store())
    for c in need:
        c["_grade"]["what"] = got.get(c["id"]) or c["_grade"].get("what")
        c["_grade"]["name"] = c.get("_modelName")
    return got, st


# --- the why line -------------------------------------------------------------------------------------------

def _cut(s: str, n: int = 200) -> str:
    return s if len(s) <= n else s[: n - 1].rsplit(" ", 1)[0] + "…"


def letters_of(g: dict) -> str:
    return "/".join(x or "–" for x in (g.get("g1"), g.get("g2")) if x) or "–"


def why(c: dict, topic: str | None, a_kind: str, where: str) -> str:
    """The model's own rationale from the round that gave the worse letter, when it passed the name check, then
    where it is; otherwise a template from the letters. Fills and places without a verdict say so. Sets
    c["_whyModel"]: whether the line carries the model's own words (rankerInfo's whyFromModel)."""
    c["_whyModel"] = False
    g = c.get("_grade") or {}
    doc = g.get("doc") or "source"
    if not (g.get("g1") or g.get("g2")):
        return f"Not graded (no verdict from the model, after a retry): {a_kind} {where}."
    rounds = [(g.get("g1"), g.get("r1"), g.get("ok1")), (g.get("g2"), g.get("r2"), g.get("ok2"))]
    if c.get("_fill") and topic and g.get("worse") == 2:
        # A minor link (a majority C): ticked in grade order because too few places match; it says so.
        worse = max((r for r in rounds if r[0]), key=lambda r: LETTERS.index(r[0]))
        rat = worse[1].rstrip(".") if worse[2] and worse[1] else f"graded {letters_of(g)}"
        c["_whyModel"] = bool(worse[2] and worse[1])
        return _cut(f"Only a minor link to “{topic[:60]}”: {rat} ({where}).")
    if c.get("_fill") and topic:
        wl, wr, wok = g.get("worth") or (None, "", False)
        head = (f"No real link to “{topic[:60]}” in its {doc} (graded {letters_of(g)}); ticked as one of the most "
                f"notable places on the route")
        c["_whyModel"] = bool(wl and wok and wr)
        return _cut(f"{head}: {wr.rstrip('.')} ({where})." if wl and wok and wr else f"{head}: {a_kind} {where}.")
    rounds = [r for r in rounds if r[0]]
    worse = max(rounds, key=lambda r: LETTERS.index(r[0]))
    if worse[2] and worse[1]:
        line = f"{worse[1].rstrip('.')} ({where})."
        c["_whyModel"] = True
    else:
        line = f"Graded {letters_of(g)} for “{(topic or DEFAULT_TOPIC)[:60]}” from its {doc}: {a_kind} {where}."
    close = c.get("_close")
    if close:
        line += f" Kept {close['m']} m from {close['title'][:40]} as a strong match."
    if doc == "summary":
        line += " Judged on its summary only."
    return _cut(line)
