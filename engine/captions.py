"""Translated captions for stop videos, served by the owner's vid2lang (its Captions API, docs/CAPTIONS-API.md in
the vid2lang project, amended 2026-11-19; live at vid2lang.web.app since 2026-12-02).

  POST /api/v1/captions {videoId, lang}                       submit (idempotent)
  GET  /api/v1/videos/{id}/captions?lang=en                   status, and cues when done (ETag = version)

The key is VID2LANG_API_KEY in godseye's .env, read by name at run time (stopvideos.secret), sent only in the
Authorization header, never printed. Firebase Hosting drops If-None-Match, so a conditional GET also carries
&ifNoneMatch=<version> (contract amended 2026-12-02); a 200 whose version equals the stored one still counts as
unchanged. 60 requests a minute: requests are spaced, a 429 waits its Retry-After. No
spend on our side: translation is on vid2lang's budget. v1 translates into English only; another viewer language
is not submitted.

Our status for a video, in the videos file and the manifest:
  "ready"         done, translated (or already in English)
  "untranslated"  done, the translation failed: original cues only
  "pending"       queued or running, or a retryable failure (submitted again next time)
  "none"          no speech, unavailable, too long without captions
The raw answers are kept in data/videos/captions/<id>.<lang>.json ({etag, body, fetchedAt}).
"""
from __future__ import annotations

import json
import os
import time
import urllib.parse
from pathlib import Path

API = os.environ.get("JE_VID2LANG_API") or "https://vid2lang.web.app/api/v1"
KEY_NAME = "VID2LANG_API_KEY"
LANGS = ("en",)            # what v1 translates into
POLL_FIRST_S, POLL_MAX_S = 15.0, 120.0
BUDGET_S = 20 * 60.0       # a tour waits at most this long; the rest stay pending for a later Go or the command
PAD_S = 5.0                # cues kept this far either side of the video's played window
SPACING_S = 1.05           # 60 a minute
OFFLINE_POLLS = 2          # every pending video queued with the worker offline this many polls in a row: stop
FINAL = ("ready", "untranslated", "none")


class Unavailable(RuntimeError):
    """vid2lang cannot be asked now (key refused, the service down)."""


def http_default(method: str, url: str, body: dict | None, headers: dict) -> tuple[int, dict, dict | None]:
    import requests
    r = requests.request(method, url, json=body, headers=headers, timeout=30)
    try:
        data = r.json() if r.content else None
    except ValueError:
        data = None
    return r.status_code, {k.lower(): v for k, v in r.headers.items()}, data


class Client:
    def __init__(self, key: str | None = None, http=None, sleep=time.sleep, clock=time.time, api: str = API):
        self.key, self.http, self.sleep, self.clock, self.api = key, http or http_default, sleep, clock, api.rstrip("/")
        self.last = 0.0
        self.calls = 0

    def _key(self) -> str:
        if not self.key:
            from .stopvideos import secret
            self.key = secret(KEY_NAME)
        return self.key

    def _call(self, method: str, path: str, body: dict | None = None, etag: str | None = None):
        headers = {"Authorization": f"Bearer {self._key()}", "Accept": "application/json"}
        if etag:
            headers["If-None-Match"] = etag
        for attempt in range(4):
            wait = SPACING_S - (self.clock() - self.last)
            if wait > 0:
                self.sleep(wait)
            self.last = self.clock()
            self.calls += 1
            st, hdr, data = self.http(method, self.api + path, body, headers)
            if st == 429:
                try:
                    ra = float(hdr.get("retry-after") or 30)
                except ValueError:
                    ra = 30.0
                self.sleep(min(max(ra, 1.0), 120.0))
                continue
            if st in (500, 502, 503, 504) and attempt < 3:
                self.sleep(5.0 * (attempt + 1))
                continue
            if st in (401, 403):
                raise Unavailable(f"vid2lang refused the key ({st})")
            if st >= 500:
                raise Unavailable(f"vid2lang answered {st}")
            return st, hdr, data
        raise Unavailable("vid2lang kept answering 429 (rate limited)")

    def submit(self, video_id: str, lang: str = "en") -> dict | None:
        st, _, data = self._call("POST", "/captions", {"videoId": video_id, "lang": lang})
        return data if st in (200, 202) else None

    def get(self, video_id: str, lang: str = "en", etag: str | None = None) -> tuple[int, dict | None, str | None]:
        path = f"/videos/{video_id}/captions?lang={lang}"
        if etag:  # the query form survives Firebase Hosting (amended 2026-12-02); the bare version, no quotes
            bare = etag.removeprefix("W/").strip('"')
            path += "&ifNoneMatch=" + urllib.parse.quote(bare, safe=":*")
        st, hdr, data = self._call("GET", path, etag=etag)
        return st, (data if st == 200 else None), (hdr.get("etag") or (data or {}).get("version"))


# --- what we keep ------------------------------------------------------------------------------------------

def cache_path(data: Path, video_id: str, lang: str = "en") -> Path:
    return Path(data) / "videos" / "captions" / f"{video_id}.{lang}.json"


def load(data: Path, video_id: str, lang: str = "en") -> dict | None:
    try:
        return json.loads(cache_path(data, video_id, lang).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def save(data: Path, video_id: str, lang: str, body: dict, etag: str | None) -> None:
    p = cache_path(data, video_id, lang)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps({"etag": etag or body.get("version"), "body": body,
                               "fetchedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, ensure_ascii=False),
                   encoding="utf-8")
    tmp.replace(p)


def status_of(body: dict | None) -> str | None:
    """Our status for vid2lang's answer (see the module doc); None when there is none."""
    if not body:
        return None
    st = body.get("status")
    if st in ("queued", "running"):
        return "pending"
    if st == "done":
        return "untranslated" if (body.get("translation") or {}).get("status") == "failed" else "ready"
    if st == "failed":
        return "pending" if (body.get("failure") or {}).get("retryable") else "none"
    return None


def package_file(body: dict, start_s: float | None, end_s: float | None) -> dict:
    """The package's stops/<i>/v<k>.captions.<lang>.json: the cues overlapping the played window +- PAD_S."""
    lo = max(0.0, float(start_s or 0) - PAD_S)
    hi = float(end_s) + PAD_S if end_s is not None else float("inf")
    cues = [{"start": c.get("start"), "end": c.get("end"), "original": c.get("original"), "translated": c.get("translated")}
            for c in body.get("cues") or [] if float(c.get("end") or 0) >= lo and float(c.get("start") or 0) <= hi]
    tr = body.get("translation") or {}
    return {"videoId": body.get("videoId"), "lang": body.get("lang"), "spokenLanguage": body.get("spokenLanguage"),
            "source": body.get("source"), "machineTranslated": bool(tr.get("machineTranslated")),
            "version": body.get("version"), "title": body.get("title") or {"original": None, "translated": None},
            "description": body.get("description") or {"original": None, "translated": None}, "cues": cues}


# --- the step ----------------------------------------------------------------------------------------------

def refresh(video_ids: list[str], data: Path, client: Client | None = None, lang: str = "en", budget_s: float = BUDGET_S,
            progress=None, cancelled=None) -> dict:
    """Submit each video that has no answer yet (or a retryable failure), then poll the pending ones politely
    (15 s, doubling to 2 min) until none is pending, the budget is spent, or the worker has been offline for
    OFFLINE_POLLS polls. Answers that are already final are asked once with If-None-Match (a translation may land
    later). Returns {status: {id: ours}, notes: [...], waiting: bool (the source is offline)}. Never raises for a
    video: an Unavailable service stops the step with a note."""
    client = client or Client()
    ids = list(dict.fromkeys(v for v in video_ids if v))
    status: dict[str, str | None] = {}
    notes: list[str] = []
    offline_run = 0
    t0 = client.clock()

    def say(text):
        if progress:
            progress(text)

    def ask(vid):
        rec = load(data, vid, lang)
        st, body, etag = client.get(vid, lang, (rec or {}).get("etag"))
        if st == 304 and rec:
            return status_of(rec["body"]), rec["body"]
        if st == 404:
            return None, None
        if body is not None:
            if rec and etag and etag == rec.get("etag"):
                return status_of(rec["body"]), rec["body"]  # unchanged: Hosting answers 200 where 304 was meant
            save(data, vid, lang, body, etag)
            return status_of(body), body
        return status_of((rec or {}).get("body")), (rec or {}).get("body")

    try:
        for vid in ids:
            s, body = ask(vid)
            if s is None or (body or {}).get("status") == "failed" and s == "pending":
                got = client.submit(vid, lang)
                if got:
                    save(data, vid, lang, got, got.get("version"))
                    s, body = status_of(got), got
            status[vid] = s or "pending"
            if body and not (body.get("worker") or {}).get("online", True) and status[vid] == "pending":
                offline_run = 1
        wait = POLL_FIRST_S
        while any(s == "pending" for s in status.values()):
            if cancelled and cancelled():
                notes.append("cancelled while waiting for captions")
                break
            if client.clock() - t0 + wait > budget_s:
                break
            if offline_run >= OFFLINE_POLLS:
                break
            n_ready = sum(1 for s in status.values() if s in ("ready", "untranslated"))
            pend = sum(1 for s in status.values() if s == "pending")
            say(f"captions: {n_ready} of {len(status)} ready, {pend} pending"
                + (" (waiting for the source)" if offline_run else ""))
            client.sleep(wait)
            wait = min(POLL_MAX_S, wait * 2)
            offline = True
            for vid in [v for v, s in status.items() if s == "pending"]:
                s, body = ask(vid)
                status[vid] = s or "pending"
                if status[vid] == "pending" and (body or {}).get("status") == "failed":
                    got = client.submit(vid, lang)  # a retryable failure: a new attempt
                    if got:
                        save(data, vid, lang, got, got.get("version"))
                if not (status[vid] == "pending" and (body or {}).get("status") == "queued"
                        and not ((body or {}).get("worker") or {}).get("online", True)):
                    offline = False
            offline_run = offline_run + 1 if offline and any(s == "pending" for s in status.values()) else 0
    except Unavailable as e:
        notes.append(f"captions: {e}")
    except LookupError:
        notes.append("captions: no vid2lang key")
    return {"status": status, "notes": notes, "waiting": offline_run > 0}


def summary(res: dict) -> str:
    st = list(res["status"].values())
    if not st and res["notes"]:
        return "; ".join(res["notes"])
    parts = [f"{sum(1 for s in st if s == 'ready')} ready"]
    for k in ("untranslated", "pending", "none"):
        n = sum(1 for s in st if s == k)
        if n:
            parts.append(f"{n} {k}")
    out = f"captions for {len(st)} video(s): " + ", ".join(parts)
    if res.get("waiting"):
        out += " (waiting for the source)"
    return "; ".join([out] + res["notes"])


def manifest_entry(data: Path, video: dict, out_dir: Path | None, rel: str, lang: str = "en") -> dict | None:
    """The manifest video's `captions` {lang, path, version, spokenLanguage, status}, writing the clipped file to
    out_dir/rel when there are cues; the video's `lang` and translated `title` set from the answer. None when the
    video was never asked."""
    rec = load(data, video.get("id") or "", lang)
    if not rec:
        return None
    body = rec.get("body") or {}
    s = status_of(body) or "pending"
    path = None
    if s in ("ready", "untranslated") and body.get("cues") is not None:
        path = rel
        if out_dir is not None:
            dst = Path(out_dir) / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(json.dumps(package_file(body, video.get("startS"), video.get("endS")), ensure_ascii=False),
                           encoding="utf-8")
    if body.get("spokenLanguage"):
        video["lang"] = body["spokenLanguage"]
    t = (body.get("title") or {}).get("translated")
    if t and t != video.get("title"):
        video.setdefault("titleOriginal", (body.get("title") or {}).get("original") or video.get("title"))
        video["title"] = str(t)[:200]
    return {"lang": lang, "path": path, "version": body.get("version") if path else None,
            "spokenLanguage": body.get("spokenLanguage"), "status": s}
