"""The questions a tour asks a language model (reading the wish, grading places, their short texts, translations),
sent wherever this computer's owner chose. The callers see one thing: ask(prompt, schema, max_out) -> (text, input
tokens, output tokens), as graderank.Gemini has it.

JE_AI (left out: the first of the first two whose key is in the secrets file):
  bloomwinnow  BLOOMWINNOW_KEY. The owner's own subscriptions, through their onebrowser; bloomwinnow picks the plan and
               the model. An account without any plan gets free AI instead, and so does a time when every plan is out.
  openrouter   OPENROUTER_API_KEY. Paid per token on that account (JE_OPENROUTER_MODEL; "openrouter/free" costs nothing).
  free         BLOOMWINNOW_KEY too (free with a Google account): free models only, about 40 questions a day.
  google       GEMINI_API_KEY. Paid per token at Google. Only when named here, never by itself.
With no choice and no key nothing is asked: the free ranker on this computer orders the places.

No key is ever in a URL, a log or an error."""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid

BLOOMWINNOW = (os.environ.get("JE_BLOOMWINNOW") or "https://bloomwinnow.web.app").rstrip("/")
CATALOG = ("https://firestore.googleapis.com/v1/projects/bloomwinnow/databases/(default)/documents/system/catalog"
           "?mask.fieldPaths=models")
OPENROUTER = "https://openrouter.ai/api/v1"
CHOICES = ("bloomwinnow", "openrouter", "free", "google")
KEYS = {"bloomwinnow": "BLOOMWINNOW_KEY", "free": "BLOOMWINNOW_KEY", "openrouter": "OPENROUTER_API_KEY",
        "google": "GEMINI_API_KEY"}
WAIT_S = 40            # one request is held this long at most (the service ends a longer one unanswered)
ASK_S = 15 * 60.0      # one question, queue included
FREE_MODELS = 4        # free models tried for one question
FREE_CONTEXT = 100_000
PLAIN = "Write every text in plain sentences: no links, no source notes, no Markdown.\n\n"


def has(name: str) -> bool:
    from .stopvideos import secret
    try:
        return bool(secret(name))
    except LookupError:
        return False


def choice() -> str | None:
    """Which of CHOICES answers here, or None when nothing is set up."""
    want = (os.environ.get("JE_AI") or "").strip().lower()
    if want:
        if want not in CHOICES:
            raise LookupError(f"JE_AI={want[:20]!r} is not one of {', '.join(CHOICES)}")
        return want
    return next((c for c in ("bloomwinnow", "openrouter") if has(KEYS[c])), None)


def request(method: str, url: str, body: dict | None, headers: dict, timeout: float = 60) -> tuple[int, dict]:
    import requests
    try:
        r = requests.request(method, url, json=body, headers=headers, timeout=timeout)
        got = r.json() if r.content else {}
        return r.status_code, got if isinstance(got, dict) else {}
    except (requests.RequestException, ValueError) as e:
        return 599, {"error": {"code": type(e).__name__, "message": ""}}


def error_words(status: int, body: dict) -> str:
    e = body.get("error") if isinstance(body.get("error"), dict) else {}
    return f"{status} {e.get('code') or ''} {str(e.get('message') or '')[:200]}".strip()


def json_schema(s: dict) -> dict:
    """Google's way of writing a schema (OBJECT, nullable) as JSON Schema."""
    out = {k: v for k, v in s.items() if k != "nullable"}
    if "type" in s:
        t = s["type"].lower()
        out["type"] = [t, "null"] if s.get("nullable") else t
    if "properties" in s:
        out["properties"] = {k: json_schema(v) for k, v in s["properties"].items()}
    if "items" in s:
        out["items"] = json_schema(s["items"])
    return out


def bare_json(text: str) -> str:
    """The JSON in an answer that may stand in a fence or between sentences; the text itself when there is none."""
    text = (text or "").strip()
    m = re.search(r"```(?:json)?\s*\n(.*?)\n?\s*```", text, re.S)
    for t in ([m.group(1)] if m else []) + [text, text[text.find("{"):text.rfind("}") + 1]]:
        try:
            json.loads(t)
            return t.strip()
        except ValueError:
            continue
    return text


LINK = r"\[([^\[\]]*)\]\((?:https?://|www\.)[^\s()]*(?:\([^\s()]*\)[^\s()]*)*(?:\s+\"[^\"]*\")?\)"


def spoken(text: str) -> str:
    """An answer's sentence as it is shown and read aloud. Models with web search put their sources in: a link inside a
    sentence keeps its words, a source note (links in brackets, a bare address) goes, and so do ** and backticks."""
    was = text
    text = re.sub(rf"\s*[(（]\s*{LINK}(?:\s*[,;]?\s*{LINK})*\s*[)）]", "", text)
    text = re.sub(LINK, r"\1", text)
    text = re.sub(r"\s*[(（]\s*https?://[^\s)）]+\s*[)）]|\s*<?https?://[^\s<>)）]*[^\s<>)）.,;:!?]>?", "", text)
    text = re.sub(r"\s*(?:【[^】]*†[^】]*】|\ue200.*?\ue201)", "", text)
    text = re.sub(r"\*\*(\S(?:.*?\S)?)\*\*", r"\1", text)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    return text if text == was else text.strip()


def clean(v):
    """spoken() on every text in a JSON value; the keys stay."""
    if isinstance(v, str):
        return spoken(v)
    if isinstance(v, list):
        return [clean(x) for x in v]
    return {k: clean(x) for k, x in v.items()} if isinstance(v, dict) else v


def tidy(text: str, schema) -> str:
    """A finished answer: the JSON alone where there is one, no links or markup in its texts."""
    text = bare_json(text)     # a caller without a schema may still have asked for JSON in words
    try:
        got = json.loads(text)
    except ValueError:
        return text if schema else spoken(text)   # cut off or broken: the caller reads what it can
    return json.dumps(clean(got), ensure_ascii=False) if isinstance(got, (dict, list)) else text


class NoPlan(RuntimeError):
    """The account has no subscription that can answer now."""


class Bloomwinnow:
    """One question at bloomwinnow: on the account's subscriptions, or (free=True) by free models. Nothing is paid per
    question on either, so nothing counts against the money caps. http(method, url, body, headers) -> (status, body)."""

    paid = False
    max_chars = 200_000    # a place list longer than this goes in several questions
    pack = 10              # places summarized in one question: a plan's allowance and a day's free runs count questions

    def __init__(self, key: str | None = None, http=None, free: bool = False, sleep=time.sleep, clock=time.time, log=print):
        self.key, self.http, self.free = key, http or request, free
        self.sleep, self.clock, self.log = sleep, clock, log
        self.model = "free" if free else "bloomwinnow"
        self.models: list[str] | None = None
        self.last: dict = {}    # who answered the newest question (tools/check_ai.py shows it)
        self.lock = threading.Lock()

    def head(self) -> dict:
        if not self.key:
            from .stopvideos import secret
            self.key = secret("BLOOMWINNOW_KEY")
        return {"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"}

    def ask(self, prompt: str, schema: dict | None = None, max_out: int = 0) -> tuple[str, int, int]:
        if not self.free:
            try:
                return self.finish(self.on_plans(prompt, schema), schema)
            except NoPlan as e:
                with self.lock:
                    if not self.free:
                        self.free = True
                        self.log(f"[ai] no subscription can answer now, so free AI does: {e}")
        return self.finish(self.on_free(prompt, schema), schema)

    @staticmethod
    def finish(got: tuple[str, dict], schema) -> tuple[str, int, int]:
        text, usage = got
        n = lambda k: int(usage[k]) if isinstance(usage.get(k), (int, float)) else 0  # noqa: E731
        return tidy(text, schema), n("input_tokens"), n("output_tokens")

    def post(self, path: str, body: dict, again: bool) -> tuple[int, dict]:
        """again: the body holds a requestId, so a lost answer may be asked for once more without a second run."""
        st, got = self.http("POST", BLOOMWINNOW + path, body, self.head())
        if st in (502, 504, 599) and again:
            self.sleep(3)
            st, got = self.http("POST", BLOOMWINNOW + path, body, self.head())
        return st, got

    def hold(self, path: str, run: str, got: dict) -> dict:
        """Read a started run until it is finished."""
        until, lost = self.clock() + ASK_S, 0
        while not got.get("finished"):
            if self.clock() > until:
                self.http("POST", f"{BLOOMWINNOW}/v1/runs/{run}/cancel", {}, self.head())
                raise RuntimeError(f"bloomwinnow had no answer in {ASK_S / 60:.0f} minutes")
            began = self.clock()
            st, new = self.http("GET", f"{BLOOMWINNOW}{path}/{run}?wait={WAIT_S}", None, self.head())
            if st == 200:
                got, lost = new, 0
            elif st in (429, 500, 502, 503, 504, 599) and lost < 5:
                lost += 1
            else:
                raise RuntimeError(f"bloomwinnow {error_words(st, new)}")
            if not got.get("finished") and self.clock() - began < 2:
                self.sleep(2)
        return got

    def on_plans(self, prompt: str, schema: dict | None) -> tuple[str, dict]:
        # "fast": these are small, plain questions. No plan and no model is named: which one answers is bloomwinnow's.
        need = {"level": "fast", "out": "json" if schema else "text"}
        body = {"prompt": PLAIN + prompt, "need": need, "requestId": f"vtour-{uuid.uuid4().hex}", "wait": WAIT_S,
                **({"outputSchema": json_schema(schema)} if schema else {})}
        st, got = self.post("/v1/ask", body, again=True)
        if st == 503 or (st == 400 and re.search(r"no plan on the|not paired|bridge", error_words(st, got))):
            raise NoPlan(error_words(st, got))
        if st not in (200, 202) or not got.get("run_id"):
            raise RuntimeError(f"bloomwinnow {error_words(st, got)}")
        got = self.hold("/v1/ask", got["run_id"], got)
        if not got.get("answer"):
            errs = "; ".join(str(e.get("error") if isinstance(e, dict) else e) for e in got.get("errors") or [])
            raise RuntimeError(f"bloomwinnow gave no answer ({got.get('reason') or got.get('status')}) {errs}"[:300].strip())
        self.last = {k: v for k, v in (got.get("answeredBy") or {}).items() if k != "usage"}
        return got["answer"], (got.get("answeredBy") or {}).get("usage") or {}

    def watch(self, url: str, window: tuple[float, float], prompt: str, schema: dict) -> str:
        """One public YouTube video watched by a free Google model: nothing is downloaded and no plan is used. 45 a day for
        an account. Google may train on what is sent on its free tier, so public videos only, and not for people in the EEA."""
        if (os.environ.get("JE_REGION") or "").lower() == "eea":
            raise RuntimeError("free watching is not for the EEA")
        a, b = window
        body = {"kind": "video", "channel": "free", "prompt": prompt, "outputSchema": json_schema(schema),
                "video": {"url": url, **({"start": int(a)} if a else {}), **({"end": int(b)} if b else {})},
                "requestId": f"vtour-{uuid.uuid4().hex}", "wait": WAIT_S}
        st, got = self.post("/v1/ask", body, again=True)
        if st not in (200, 202) or not got.get("video_id"):
            raise RuntimeError(f"bloomwinnow {error_words(st, got)}")
        got = self.hold("/v1/ask/video", got["video_id"], got)
        if not got.get("answer"):
            raise RuntimeError(f"bloomwinnow did not watch it ({got.get('reason') or got.get('status')})")
        self.last = {"model": got.get("model"), "free": True}
        return tidy(got["answer"], schema)

    # -- free models
    def free_models(self) -> list[str]:
        if self.models is None:
            st, got = self.http("GET", CATALOG, None, {})
            if st != 200:
                raise RuntimeError(f"bloomwinnow's list of free models answered {st}")
            self.models = pick_free(plain({"mapValue": got}).get("models") or [])
        return list(self.models)

    def on_free(self, prompt: str, schema: dict | None) -> tuple[str, dict]:
        prompt = PLAIN + prompt
        if schema:
            prompt += "\n\nAnswer with one JSON value and nothing else, as this JSON Schema says:\n" + json.dumps(json_schema(schema))
        why = "no free model is listed"
        for model in self.free_models():
            body = {"prompt": prompt, "wait": WAIT_S, "council": {"peers": [{"root": "free", "model": model}],
                                                                  "grounding": "off", "level": 1, "stop": 1},
                    **({"region": os.environ["JE_REGION"]} if os.environ.get("JE_REGION") else {})}
            st, got = self.post("/v1/runs", body, again=False)
            if st in (401, 429):   # the key, or the day's free runs: the next model would hear the same
                raise RuntimeError(f"bloomwinnow {error_words(st, got)}")
            if st not in (200, 202) or not got.get("id"):
                why = error_words(st, got)
                continue
            got = self.hold("/v1/runs", got["id"], got)
            text = (got.get("output") or {}).get("text") or ""
            if text.strip():
                self.last = {"model": model, "free": True}
                return text, {}
            why = str(got.get("error") or "no text")[:200]
        raise RuntimeError(f"no free model answered: {why}")


def plain(v: dict):
    """A Firestore REST value as a plain one."""
    if "mapValue" in v:
        return {k: plain(x) for k, x in ((v["mapValue"] or {}).get("fields") or {}).items()}
    if "arrayValue" in v:
        return [plain(x) for x in v["arrayValue"].get("values") or []]
    if "integerValue" in v:
        return int(v["integerValue"])
    return next((v[k] for k in ("doubleValue", "booleanValue", "stringValue") if k in v), None)


def pick_free(models: list[dict]) -> list[str]:
    """The free models that can take a long question, the ones that answered most dependably first."""
    def fits(m):
        return (m.get("alive") is True and not any(m.get(k) for k in ("gen", "out", "router", "coupling"))
                and any(s.get("free") is True and (s.get("context") or m.get("context") or 0) >= FREE_CONTEXT
                        and (s.get("tpm") is None or s["tpm"] >= 60_000) for s in m.get("sources") or []))

    def worth(m):
        live = m.get("live") or {}
        ok, bad = live.get("okAnswers") or 0, live.get("errors") or 0
        return (ok > 0, (0.5 + min(m.get("iq") or 0, 100) / 100) * (ok / (ok + bad + 3)) ** 2)
    return [m["id"] for m in sorted((m for m in models if fits(m)), key=worth, reverse=True)][:FREE_MODELS]


class OpenRouter:
    """One question at OpenRouter, paid on the account of the key; under the same money caps as Google's own API."""

    paid = True

    def __init__(self, key: str | None = None, http=None, model: str | None = None):
        self.key, self.http = key, http or request
        self.model = model or os.environ.get("JE_OPENROUTER_MODEL") or "google/gemini-3.5-flash-lite"

    def head(self) -> dict:
        if not self.key:
            from .stopvideos import secret
            self.key = secret("OPENROUTER_API_KEY")
        return {"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"}

    def chat(self, content, schema: dict | None, max_out: int, **more) -> tuple[str, int, int]:
        body = {"model": self.model, "messages": [{"role": "user", "content": content}], "temperature": 0,
                "max_tokens": max_out, "reasoning": {"effort": "minimal"},
                "response_format": {"type": "json_schema", "json_schema": {"name": "answer", "strict": False, "schema": json_schema(schema)}}
                if schema else {"type": "json_object"}, **more}
        st, got = self.http("POST", f"{OPENROUTER}/chat/completions", body, self.head(), 300)
        if st != 200 or got.get("error"):
            raise RuntimeError(f"OpenRouter {error_words(st, got)}")
        text = ((got.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        u = got.get("usage") or {}
        return tidy(text, True), int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0)

    def ask(self, prompt: str, schema: dict | None = None, max_out: int = 16384) -> tuple[str, int, int]:
        return self.chat(prompt, schema, max_out)
