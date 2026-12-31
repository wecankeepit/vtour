"""Option B + Vidonto + Ozor fallback stop-video generator (Nebula-style mini-documentaries).

Invoked **if and only if** YouTube discovery (`engine/stopvideos.py`) finds no suitable human-generated
video for a tour stop (`videoDefault is None`). Keeps each stop unpredictable and engaging by randomly
rotating across distinct styles without repeating back-to-back:

- Local Option B styles (zero video-SaaS fee, runs on this PC via Pillow + local TTS + ffmpeg):
  * `archival_doc` — "Then & Now" historical documentary pairing Wikimedia Commons archival imagery
                     with the stop's Street View facade and historical context.
  * `urban_map`    — Wendover / City Beautiful spatial explainer with locator diagram, timeline bar,
                     and architectural/urbanism callouts.
  * `two_host`     — NotebookLM-style two-voice curious dialogue (two distinct local TTS voices
                     trading grounded insights from multi-source research).
- Turnkey API complements (join the random pool automatically when their keys are in `.env`):
  * `vidonto`      — Vidonto REST API (`https://www.vidonto.com/api/v1`, `VIDONTO_API_KEY`,
                     `POST /runs` -> poll `GET /runs/{id}` -> download `GET /runs/{id}/video`).
  * `ozor`         — Ozor REST API (`https://ozor.ai/api/v1`, `OZOR_API_KEY`,
                     `POST /videos/generate` -> poll job & export -> download `downloadUrl`).

CLI prototype usage (render one stop from an existing tour's videos/rail files):
    .venv\\Scripts\\python.exe -m engine.stopdoc --title "National Katyn Memorial" \\
        --place "Baltimore, Maryland" --lat 39.2825 --lon -76.6012 \\
        --style urban_map --out data/stopdoc-demo/katyn.mp4
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import re
import shutil
import subprocess
import tempfile
import textwrap
import time
import urllib.parse
import wave
from pathlib import Path

from . import audio as AU
from .bake360 import ffmpeg_exe
from .locks import cpu
from .weblookup import read_key

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
W, H, FPS = 1280, 720, 30
LOCAL_STYLES = ("archival_doc", "urban_map", "two_host")
VIDONTO_API = os.environ.get("JE_VIDONTO_API") or "https://www.vidonto.com/api/v1"
VIDONTO_KEY_NAME = "VIDONTO_API_KEY"
VIDONTO_MAX_PER_TOUR = int(os.environ.get("JE_VIDONTO_MAX_PER_TOUR") or 3)
OZOR_API = os.environ.get("JE_OZOR_API") or "https://ozor.ai/api/v1"
OZOR_KEY_NAME = "OZOR_API_KEY"
OZOR_MAX_PER_TOUR = int(os.environ.get("JE_OZOR_MAX_PER_TOUR") or 2)
GEMINI_MODEL = os.environ.get("JE_STOPDOC_MODEL") or "gemini-2.5-flash"
USER_AGENT = "journey-engine/0.1 (personal non-commercial tour planner)"

# Palette matched to your-project-id's dark editorial theme.
BG_DARK = (15, 20, 30)
BG_PANEL = (24, 32, 46)
ACCENT = (232, 145, 58)
ACCENT_SOFT = (180, 118, 56)
TEXT_MAIN = (242, 244, 248)
TEXT_MUTED = (165, 176, 194)
LINE_SUBTLE = (52, 65, 86)

HOST_VOICES = ("Microsoft Zira Desktop", "Microsoft David Desktop")


# --- Trigger & randomized style selection ---------------------------------------------------------

def needs_fallback(stop_entry: dict) -> bool:
    """True iff YouTube discovery found no suitable human-generated default video."""
    return stop_entry.get("videoDefault") is None


def available_styles(*, vidonto_key: str | None = None, ozor_key: str | None = None,
                     include_external: bool = True) -> list[str]:
    """Styles available for the randomized fallback pool."""
    styles = list(LOCAL_STYLES)
    if include_external:
        vk = vidonto_key if vidonto_key is not None else read_key(VIDONTO_KEY_NAME)
        ok = ozor_key if ozor_key is not None else read_key(OZOR_KEY_NAME)
        if vk:
            styles.append("vidonto")
        if ok:
            styles.append("ozor")
    return styles


def assign_styles(stops: list[dict], styles: list[str] | None = None, *,
                  seed: int | str | None = None, max_vidonto: int = VIDONTO_MAX_PER_TOUR,
                  max_ozor: int = OZOR_MAX_PER_TOUR) -> list[str]:
    """Pick one style per fallback stop: randomized for surprise, never repeating back-to-back
    (when >= 2 styles exist), and respecting per-tour external credit caps."""
    pool = list(styles or LOCAL_STYLES)
    if not pool:
        raise ValueError("at least one style is required")
    rng = random.Random(seed)
    chosen: list[str] = []
    used = {"vidonto": 0, "ozor": 0}
    caps = {"vidonto": max_vidonto, "ozor": max_ozor}
    prev = None
    for _ in stops:
        cands = [s for s in pool if s not in caps or used[s] < caps[s]]
        if not cands:
            cands = [s for s in LOCAL_STYLES if s in pool] or list(LOCAL_STYLES)
        non_repeat = [s for s in cands if s != prev]
        pick = rng.choice(non_repeat or cands)
        chosen.append(pick)
        if pick in used:
            used[pick] += 1
        prev = pick
    return chosen


# --- Multi-source grounding (Wikipedia + Wikimedia Commons archival media) ------------------------

def _http_get_json(url: str, timeout: float = 20.0) -> dict:
    import requests
    r = requests.get(url, timeout=timeout, headers={"User-Agent": USER_AGENT})
    if r.status_code != 200:
        return {}
    try:
        return r.json()
    except ValueError:
        return {}


def fetch_wikipedia_extract(title: str, source_url: str | None = None, http_get=_http_get_json) -> dict:
    """Fetch plain-text summary + intro sections for a stop from Wikipedia."""
    slug = None
    if source_url:
        m = re.search(r"wikipedia\.org/wiki/([^?#]+)", source_url)
        if m:
            slug = urllib.parse.unquote(m.group(1))
    query_title = slug or title
    params = urllib.parse.urlencode({
        "action": "query", "format": "json", "prop": "extracts|pageimages",
        "exintro": "0", "explaintext": "1", "exchars": "3500", "redirects": "1",
        "piprop": "original", "titles": query_title,
    })
    data = http_get(f"https://en.wikipedia.org/w/api.php?{params}")
    pages = (data.get("query") or {}).get("pages") or {}
    for p in pages.values():
        if isinstance(p, dict) and p.get("extract"):
            return {
                "title": p.get("title") or title,
                "extract": str(p["extract"])[:3500],
                "leadImageUrl": (p.get("original") or {}).get("source"),
            }
    return {"title": title, "extract": "", "leadImageUrl": None}


def fetch_commons_images(title: str, place: str = "", *, limit: int = 4, http_get=_http_get_json) -> list[dict]:
    """Search Wikimedia Commons for real archival/historical photos of the place."""
    q = f"{title} {place.split(',')[0]}".strip()
    params = urllib.parse.urlencode({
        "action": "query", "format": "json", "generator": "search",
        "gsrnamespace": "6", "gsrsearch": q, "gsrlimit": str(max(limit * 2, 6)),
        "prop": "imageinfo", "iiprop": "url|extmetadata|mime|size", "iiurlwidth": "1280",
    })
    data = http_get(f"https://commons.wikimedia.org/w/api.php?{params}")
    pages = (data.get("query") or {}).get("pages") or {}
    out = []
    for p in sorted(pages.values(), key=lambda x: x.get("index", 999)):
        info = ((p.get("imageinfo") or [{}])[0]) or {}
        mime = str(info.get("mime") or "")
        if not mime.startswith("image/") or mime == "image/svg+xml":
            continue
        url = info.get("thumburl") or info.get("url")
        if not url:
            continue
        meta = info.get("extmetadata") or {}
        artist = re.sub(r"<[^>]+>", "", str((meta.get("Artist") or {}).get("value") or "")).strip()[:80]
        lic = str((meta.get("LicenseShortName") or {}).get("value") or "Wikimedia Commons").strip()[:40]
        desc = re.sub(r"<[^>]+>", "", str((meta.get("ImageDescription") or {}).get("value") or "")).strip()[:160]
        out.append({
            "title": str(p.get("title") or "").replace("File:", ""),
            "url": url,
            "credit": f"{artist} · {lic}" if artist else lic,
            "description": desc,
        })
        if len(out) >= limit:
            break
    return out


def gather_sources(stop: dict, place: str = "", *, http_get=_http_get_json,
                   local_images: list[Path] | None = None) -> dict:
    """Assemble grounded multi-source research + visual leads for one stop."""
    title = str(stop.get("title") or "Untitled Stop")
    wiki = fetch_wikipedia_extract(title, stop.get("sourceUrl"), http_get=http_get)
    commons = fetch_commons_images(title, place, limit=4, http_get=http_get)
    return {
        "title": title,
        "place": place,
        "lat": stop.get("lat"),
        "lon": stop.get("lon"),
        "blurb": str(stop.get("blurb") or stop.get("caption") or stop.get("story") or ""),
        "wikipedia": wiki.get("extract") or "",
        "leadImageUrl": wiki.get("leadImageUrl"),
        "commonsImages": commons,
        "localImages": [str(p) for p in (local_images or []) if Path(p).is_file()],
    }


# --- Nebula-style storyboard scripting ------------------------------------------------------------

STYLE_GUIDES = {
    "archival_doc": (
        "Write an engaging 50-70 second historical mini-documentary ('Then & Now') in 5 scenes. "
        "Open with a surprising human hook or mystery rather than 'X is a landmark located in Y'. "
        "Contrast what stood here in the past with what the visitor sees right now."
    ),
    "urban_map": (
        "Write a crisp 50-70 second Wendover/City-Beautiful style urbanism & geography explainer in 5 scenes. "
        "Explain WHY this site is in this exact spot, how it connects to surrounding streets/water/history, "
        "and highlight 1-2 memorable years or concrete numbers."
    ),
    "two_host": (
        "Write a lively 55-75 second two-host NotebookLM-style curious conversation in 6 short turns "
        "(alternate speaker 'A' and speaker 'B'). Host A brings the curious visitor perspective; "
        "Host B reveals the surprising historical or architectural backstory. Natural spoken cadence, zero fluff."
    ),
}

STORYBOARD_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "headline": {"type": "STRING"},
        "subtitle": {"type": "STRING"},
        "scenes": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "speaker": {"type": "STRING", "enum": ["A", "B"]},
                    "narration": {"type": "STRING"},
                    "visual": {"type": "STRING", "enum": ["title", "photo", "map", "timeline", "stat"]},
                    "heading": {"type": "STRING"},
                    "caption": {"type": "STRING"},
                    "year": {"type": "STRING", "nullable": True},
                    "stat": {"type": "STRING", "nullable": True},
                },
                "required": ["speaker", "narration", "visual", "heading", "caption"],
            },
        },
    },
    "required": ["headline", "subtitle", "scenes"],
}


def fallback_storyboard(sources: dict, style: str) -> dict:
    """Deterministic grounded storyboard when no LLM key is passed (or in unit tests)."""
    title = sources["title"]
    place = sources.get("place") or "this neighborhood"
    raw = (sources.get("wikipedia") or sources.get("blurb") or "").strip()
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", raw) if len(s.strip()) > 20]
    s1 = sents[0] if len(sents) > 0 else f"Look closely at {title} right here in {place}."
    s2 = sents[1] if len(sents) > 1 else "Its design and placement tell a story most passersby miss."
    s3 = sents[2] if len(sents) > 2 else "Notice how it anchors the surrounding streetscape today."
    years = re.findall(r"\b(1[6-9]\d{2}|20[0-2]\d)\b", raw)
    y0 = years[0] if years else None
    sp_b = "B" if style == "two_host" else "A"
    return {
        "style": style,
        "headline": title,
        "subtitle": place,
        "scenes": [
            {"speaker": "A", "visual": "title", "heading": title, "caption": place,
             "narration": f"Pause here for a moment at {title}."},
            {"speaker": sp_b, "visual": "photo", "heading": "The Story Here", "caption": s1[:90],
             "year": y0, "narration": s1[:240]},
            {"speaker": "A", "visual": "map" if style == "urban_map" else "timeline",
             "heading": "Why This Exact Spot", "caption": s2[:90], "year": y0, "narration": s2[:240]},
            {"speaker": sp_b, "visual": "photo", "heading": "Look Around Today", "caption": s3[:90],
             "narration": s3[:240]},
        ],
    }


def generate_storyboard(sources: dict, style: str = "archival_doc", *,
                        gemini_key: str | None = None, http_post=None) -> dict:
    """Ask Gemini Flash for a Nebula-style scene storyboard grounded in `sources`. That is paid, so only when Google is named
    (JE_AI=google); otherwise the storyboard is made from the sources without an AI."""
    named = (os.environ.get("JE_AI") or "").strip().lower() == "google"
    key = gemini_key if gemini_key is not None else read_key("GEMINI_API_KEY") if named else ""
    if not key and gemini_key is None:
        print("stopdoc: no AI is asked (a paid one only with JE_AI=google); the storyboard is made from the sources alone.")
    if not key:
        return fallback_storyboard(sources, style)
    guide = STYLE_GUIDES.get(style, STYLE_GUIDES["archival_doc"])
    context = "\n\n".join(x for x in (
        f"STOP: {sources['title']} ({sources.get('place') or ''})",
        f"COORDINATES: {sources.get('lat')}, {sources.get('lon')}",
        f"TOUR NOTE: {sources.get('blurb')}" if sources.get("blurb") else "",
        f"SOURCE TEXT:\n{sources.get('wikipedia')[:3000]}" if sources.get("wikipedia") else "",
    ) if x)
    prompt = (
        f"{guide}\n\n"
        "Rules:\n"
        "- Never start with a dry encyclopedia definition ('X is a ... located in ...').\n"
        "- Stay 100% faithful to the facts in SOURCE TEXT; do not invent dates or events.\n"
        "- Keep each scene's narration concise (18-32 spoken words) and vivid.\n"
        "- Use visual='photo' where an archival photo or street view fits, 'map' for spatial context, "
        "'timeline' when highlighting a key year, 'stat' for a striking number, and 'title' for scene 1.\n\n"
        f"{context}"
    )
    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "responseSchema": STORYBOARD_SCHEMA,
                             "temperature": 0.4},
    }
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
    if http_post is None:
        import requests

        def http_post(u, b, h):
            r = requests.post(u, json=b, headers=h, timeout=45)
            return r.status_code, (r.json() if r.headers.get("content-type", "").startswith("application/json") else {})
    st, resp = http_post(url, body, {"x-goog-api-key": key, "Content-Type": "application/json"})
    if st != 200:
        return fallback_storyboard(sources, style)
    text = "".join(p.get("text", "") for c in (resp.get("candidates") or []) for p in (c.get("content") or {}).get("parts") or [])
    try:
        sb = json.loads(text)
        if isinstance(sb.get("scenes"), list) and sb["scenes"]:
            sb["style"] = style
            return sb
    except ValueError:
        pass
    return fallback_storyboard(sources, style)


# --- Local Pillow + ffmpeg motion-graphic assembly (Option B) -------------------------------------

def _load_font(size: int, bold: bool = False):
    from PIL import ImageFont
    names = (["C:/Windows/Fonts/segoeuib.ttf", "C:/Windows/Fonts/arialbd.ttf"] if bold
             else ["C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/arial.ttf"])
    for p in names:
        if Path(p).is_file():
            return ImageFont.truetype(p, size)
    from . import fonts
    return fonts.load(size, bold)


def _download_images(sources: dict, work_dir: Path) -> list[tuple[Path, str]]:
    """Download available Wikimedia Commons / Wikipedia images + include local tour images."""
    import requests
    out: list[tuple[Path, str]] = []
    for lp in sources.get("localImages") or []:
        p = Path(lp)
        if p.is_file():
            out.append((p, "Tour Street View / Aerial"))
    urls: list[tuple[str, str]] = []
    if sources.get("leadImageUrl"):
        urls.append((sources["leadImageUrl"], "Wikimedia / Wikipedia"))
    for ci in sources.get("commonsImages") or []:
        if ci.get("url") and ci["url"] not in {u for u, _ in urls}:
            urls.append((ci["url"], ci.get("credit") or "Wikimedia Commons"))
    img_dir = work_dir / "imgs"
    img_dir.mkdir(parents=True, exist_ok=True)
    for i, (u, credit) in enumerate(urls[:4]):
        try:
            r = requests.get(u, timeout=20, headers={"User-Agent": USER_AGENT})
            if r.status_code == 200 and len(r.content) > 2000:
                dst = img_dir / f"img_{i:02d}.jpg"
                dst.write_bytes(r.content)
                out.append((dst, credit))
        except Exception:
            continue
    return out


def render_scene_card(scene: dict, storyboard: dict, *, idx: int, total: int,
                      photo: tuple[Path, str] | None, sources: dict, dst: Path) -> Path:
    """Render one crisp 1280x720 Nebula-style editorial visual card via Pillow."""
    from PIL import Image, ImageDraw, ImageOps

    im = Image.new("RGB", (W, H), BG_DARK)
    draw = ImageDraw.Draw(im)

    # Subtle architectural grid background (Nebula/Wendover vibe).
    for x in range(0, W, 64):
        draw.line([(x, 0), (x, H)], fill=(20, 27, 40), width=1)
    for y in range(0, H, 64):
        draw.line([(0, y), (W, y)], fill=(20, 27, 40), width=1)

    vis = scene.get("visual") or "title"
    f_kicker = _load_font(18, bold=True)
    f_h1 = _load_font(54, bold=True)
    f_h2 = _load_font(36, bold=True)
    f_body = _load_font(24, bold=False)
    f_small = _load_font(16, bold=False)
    f_stat = _load_font(88, bold=True)

    # Top progress bar & kicker.
    style_tag = {
        "archival_doc": "ARCHIVAL MINI-DOC",
        "urban_map": "SPATIAL EXPLAINER",
        "two_host": "FIELD DIALOGUE",
    }.get(storyboard.get("style"), "FIELD NOTE")
    draw.rectangle([48, 36, 48 + int((W - 96) * (idx + 1) / max(1, total)), 40], fill=ACCENT)
    draw.rectangle([48 + int((W - 96) * (idx + 1) / max(1, total)), 36, W - 48, 40], fill=LINE_SUBTLE)
    draw.text((48, 52), f"{style_tag}  ·  {storyboard.get('subtitle', '').upper()}", fill=ACCENT, font=f_kicker)

    if vis == "photo" and photo and photo[0].is_file():
        try:
            ph = Image.open(photo[0]).convert("RGB")
            ph = ImageOps.fit(ph, (W - 96, 460), method=Image.Resampling.LANCZOS)
            im.paste(ph, (48, 96))
            draw.rectangle([48, 96, W - 48, 556], outline=LINE_SUBTLE, width=2)
            # Bottom editorial band.
            draw.rectangle([48, 574, W - 48, 680], fill=BG_PANEL, outline=LINE_SUBTLE, width=1)
            draw.text((68, 588), str(scene.get("heading") or "")[:62], fill=TEXT_MAIN, font=f_h2)
            cap = textwrap.shorten(str(scene.get("caption") or ""), width=110, placeholder="…")
            draw.text((68, 638), cap, fill=TEXT_MUTED, font=f_body)
            draw.text((W - 420, 52), f"Image: {photo[1][:44]}", fill=TEXT_MUTED, font=f_small)
            im.save(dst, "PNG")
            return dst
        except Exception:
            vis = "timeline"

    if vis == "map":
        # Stylized urban locator frame with coordinates & compass crosshair.
        cx, cy = W - 340, 360
        draw.rectangle([W - 600, 120, W - 80, 600], fill=BG_PANEL, outline=LINE_SUBTLE, width=2)
        for r in (60, 130, 200):
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=LINE_SUBTLE, width=1)
        draw.line([(W - 600, cy), (W - 80, cy)], fill=LINE_SUBTLE, width=1)
        draw.line([(cx, 120), (cx, 600)], fill=LINE_SUBTLE, width=1)
        draw.ellipse([cx - 14, cy - 14, cx + 14, cy + 14], fill=ACCENT, outline=TEXT_MAIN, width=3)
        lat, lon = sources.get("lat"), sources.get("lon")
        coord_txt = f"{float(lat):.4f}°N, {abs(float(lon)):.4f}°W" if lat is not None and lon is not None else ""
        draw.text((W - 576, 560), coord_txt, fill=ACCENT, font=f_kicker)
        # Left narrative column.
        y = 150
        for ln in textwrap.wrap(str(scene.get("heading") or storyboard.get("headline") or ""), width=22)[:3]:
            draw.text((64, y), ln, fill=TEXT_MAIN, font=f_h2)
            y += 48
        y += 18
        for ln in textwrap.wrap(str(scene.get("caption") or scene.get("narration") or ""), width=36)[:6]:
            draw.text((64, y), ln, fill=TEXT_MUTED, font=f_body)
            y += 34
    elif vis in ("timeline", "stat"):
        badge = str(scene.get("stat") or scene.get("year") or f"0{idx + 1}")
        draw.text((64, 150), badge[:18], fill=ACCENT, font=f_stat)
        draw.line([(64, 275), (W - 64, 275)], fill=ACCENT_SOFT, width=3)
        y = 305
        for ln in textwrap.wrap(str(scene.get("heading") or ""), width=34)[:2]:
            draw.text((64, y), ln, fill=TEXT_MAIN, font=f_h1)
            y += 66
        y += 14
        for ln in textwrap.wrap(str(scene.get("caption") or scene.get("narration") or ""), width=64)[:4]:
            draw.text((64, y), ln, fill=TEXT_MUTED, font=f_body)
            y += 36
    else:
        # Clean Nebula opening title card.
        y = 190
        for ln in textwrap.wrap(str(storyboard.get("headline") or scene.get("heading") or ""), width=28)[:3]:
            draw.text((64, y), ln, fill=TEXT_MAIN, font=f_h1)
            y += 68
        draw.rectangle([64, y + 16, 220, y + 22], fill=ACCENT)
        y += 46
        for ln in textwrap.wrap(str(scene.get("caption") or storyboard.get("subtitle") or ""), width=58)[:3]:
            draw.text((64, y), ln, fill=TEXT_MUTED, font=f_body)
            y += 36

    if storyboard.get("style") == "two_host":
        sp = "HOST A" if scene.get("speaker") == "A" else "HOST B"
        col = ACCENT if scene.get("speaker") == "A" else (96, 178, 228)
        draw.rectangle([W - 180, 640, W - 48, 678], fill=col)
        draw.text((W - 160, 648), sp, fill=BG_DARK, font=f_kicker)

    im.save(dst, "PNG")
    return dst


def _wav_duration_s(wav_path: Path) -> float:
    with wave.open(str(wav_path), "rb") as wf:
        return wf.getnframes() / float(wf.getframerate() or 22050)


def _vtt_ts(sec: float) -> str:
    ms = int(round(max(0.0, sec) * 1000))
    h, rem = divmod(ms, 3600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def render_local_doc(storyboard: dict, sources: dict, out_mp4: Path, *,
                     out_vtt: Path | None = None, tts_fn=None, ffmpeg_fn=None) -> dict:
    """Synthesize voiceover per scene, render Pillow cards, and stitch into a 1280x720 MP4 + VTT."""
    out_mp4 = Path(out_mp4)
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    out_vtt = Path(out_vtt) if out_vtt else out_mp4.with_suffix(".vtt")
    tts_fn = tts_fn or AU.tts

    with tempfile.TemporaryDirectory(prefix="stopdoc-") as td:
        work = Path(td)
        photos = _download_images(sources, work) if ffmpeg_fn is None else []
        scenes = storyboard.get("scenes") or []
        clips: list[Path] = []
        vtt_lines = ["WEBVTT", ""]
        t_cur = 0.0
        photo_idx = 0

        for i, sc in enumerate(scenes):
            voice = HOST_VOICES[1] if (storyboard.get("style") == "two_host" and sc.get("speaker") == "B") else HOST_VOICES[0]
            narr = str(sc.get("narration") or sc.get("caption") or storyboard.get("headline") or "").strip()
            wav = Path(tts_fn(narr, voice))
            dur = max(3.0, _wav_duration_s(wav) + 0.6)
            ph = None
            if sc.get("visual") == "photo" and photos:
                ph = photos[photo_idx % len(photos)]
                photo_idx += 1
            card = render_scene_card(sc, storyboard, idx=i, total=len(scenes), photo=ph, sources=sources,
                                     dst=work / f"scene_{i:02d}.png")
            clip = work / f"clip_{i:02d}.mp4"
            frames = int(math.ceil(dur * FPS))
            # Subtle slow Ken Burns zoom (1.0 -> 1.04) so every scene feels alive.
            vf = (
                f"scale=1344:756,zoompan=z='min(1.04,1+0.04*on/{max(1, frames)})':"
                f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={W}x{H}:fps={FPS},setsar=1"
            )
            cmd = [
                ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error",
                "-loop", "1", "-i", str(card), "-i", str(wav),
                "-t", f"{dur:.3f}", "-vf", vf,
                "-c:v", "libx264", "-preset", "fast", "-crf", "22", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
                "-shortest", "-threads", "2", str(clip),
            ]
            if ffmpeg_fn is not None:
                ffmpeg_fn(cmd)
                clip.write_bytes(b"mp4-clip")
            else:
                subprocess.run(cmd, check=True)
            clips.append(clip)
            vtt_lines.append(f"{_vtt_ts(t_cur)} --> {_vtt_ts(t_cur + dur)}")
            vtt_lines.append(narr)
            vtt_lines.append("")
            t_cur += dur

        lst = work / "concat.txt"
        lst.write_text("\n".join(f"file '{c.as_posix()}'" for c in clips), encoding="utf-8")
        join_cmd = [
            ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error",
            "-f", "concat", "-safe", "0", "-i", str(lst),
            "-c", "copy", "-movflags", "+faststart", str(out_mp4),
        ]
        if ffmpeg_fn is not None:
            ffmpeg_fn(join_cmd)
            out_mp4.write_bytes(b"mp4-final")
        else:
            with cpu("stopdoc", f"stitching {out_mp4.name}"):
                subprocess.run(join_cmd, check=True)
        out_vtt.write_text("\n".join(vtt_lines), encoding="utf-8")

    return {
        "provider": "local-stopdoc",
        "style": storyboard.get("style"),
        "headline": storyboard.get("headline"),
        "mp4": str(out_mp4),
        "vtt": str(out_vtt),
        "durationS": round(t_cur, 1),
        "scenes": len(scenes),
    }


# --- Turnkey API complements: Vidonto & Ozor ------------------------------------------------------

class VidontoClient:
    """Vidonto REST API (`https://www.vidonto.com/api/v1`, Bearer `qsv_...`).
    Uses `POST /runs` (with `Idempotency-Key`), polls `GET /runs/{runId}`, downloads MP4 from
    `GET /runs/{runId}/video`. Never sends anything without `VIDONTO_API_KEY`."""

    def __init__(self, key: str | None = None, api_base: str = VIDONTO_API, http=None, sleep=time.sleep):
        self.key = key if key is not None else read_key(VIDONTO_KEY_NAME)
        self.api_base = api_base.rstrip("/")
        self.http = http
        self.sleep = sleep

    def _req(self, method: str, path: str, *, json_body: dict | None = None,
             extra_headers: dict | None = None) -> tuple[int, dict]:
        if not self.key:
            raise RuntimeError(f"{VIDONTO_KEY_NAME} is not set")
        headers = {"Authorization": f"Bearer {self.key}", "User-Agent": USER_AGENT, **(extra_headers or {})}
        if json_body is not None:
            headers["Content-Type"] = "application/json"
        if self.http is not None:
            return self.http(method, f"{self.api_base}{path}", json_body, headers)
        import requests
        r = requests.request(method, f"{self.api_base}{path}", json=json_body, headers=headers, timeout=45)
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, {"error": r.text[:200]}

    def create_explainer(self, sources: dict, out_mp4: Path, *, target_duration: int = 60,
                         max_wait_s: float = 360.0, poll_s: float = 5.0) -> dict:
        title = f"{sources['title']} ({sources.get('place') or ''})".strip()[:160]
        src_text = "\n\n".join(x for x in (sources.get("blurb") or "", sources.get("wikipedia") or "") if x)[:180_000]
        if not src_text:
            src_text = f"{title}. Located at {sources.get('lat')}, {sources.get('lon')}."
        idem = hashlib.sha256(f"vidonto|{title}|{src_text[:500]}".encode()).hexdigest()[:32]
        body = {
            "title": title,
            "text": src_text,
            "targetDuration": int(max(15, target_duration)),
            "videoFormat": "landscape",
            "videoQuality": "720p",
            "textMode": "narration",
            "captionLength": "short",
            "openingStyle": "question",
            "endingStyle": "takeaway",
            "aiImages": False,
            "instructions": (
                "Nebula-style mini-documentary for an adult visitor standing at this exact place. "
                "Open with a surprising hook, stay 100% faithful to the provided text, avoid dry Wikipedia phrasing."
            ),
        }
        st, resp = self._req("POST", "/runs", json_body=body, extra_headers={"Idempotency-Key": idem})
        if st not in (200, 201, 202):
            raise RuntimeError(f"Vidonto POST /runs failed ({st}): {resp}")
        run_id = resp.get("id") or resp.get("runId")
        if not run_id:
            raise RuntimeError(f"Vidonto returned no run id: {resp}")
        t0 = time.time()
        run = resp
        while time.time() - t0 < max_wait_s:
            state = str(run.get("status") or "").lower()
            if state == "succeeded":
                break
            if state in ("failed", "cancelled"):
                raise RuntimeError(f"Vidonto run {run_id} ended {state}: {run}")
            self.sleep(poll_s)
            rst, run = self._req("GET", f"/runs/{run_id}")
            if rst != 200:
                raise RuntimeError(f"Vidonto poll /runs/{run_id} failed ({rst}): {run}")
        if str(run.get("status") or "").lower() != "succeeded":
            raise RuntimeError(f"Vidonto run {run_id} timed out ({run.get('status')})")
        out_mp4 = Path(out_mp4)
        out_mp4.parent.mkdir(parents=True, exist_ok=True)
        dl_url = (run.get("video") or {}).get("downloadUrl") or f"{self.api_base}/runs/{run_id}/video"
        if self.http is None:
            import requests
            r = requests.get(dl_url, timeout=180,
                             headers={"Authorization": f"Bearer {self.key}", "User-Agent": USER_AGENT})
            r.raise_for_status()
            out_mp4.write_bytes(r.content)
        else:
            out_mp4.write_bytes(b"vidonto-mp4")
        return {
            "provider": "vidonto",
            "style": "vidonto",
            "runId": run_id,
            "chargedCredits": run.get("chargedCredits"),
            "mp4": str(out_mp4),
            "vtt": None,
        }


class OzorClient:
    """Ozor REST API (`https://ozor.ai/api/v1`, header `X-API-Key: sk_live_...`).
    Uses `POST /videos/generate` (with `export=True`, 1 credit on success, 0 credits for export),
    polls `GET /videos/{videoId}/jobs/{jobId}` then `GET /videos/{videoId}`, downloads `downloadUrl`.
    Never sends anything without `OZOR_API_KEY`."""

    def __init__(self, key: str | None = None, api_base: str = OZOR_API, http=None, sleep=time.sleep):
        self.key = key if key is not None else read_key(OZOR_KEY_NAME)
        self.api_base = api_base.rstrip("/")
        self.http = http
        self.sleep = sleep

    def _req(self, method: str, path: str, *, json_body: dict | None = None) -> tuple[int, dict]:
        if not self.key:
            raise RuntimeError(f"{OZOR_KEY_NAME} is not set")
        headers = {"X-API-Key": self.key, "User-Agent": USER_AGENT}
        if json_body is not None:
            headers["Content-Type"] = "application/json"
        if self.http is not None:
            return self.http(method, f"{self.api_base}{path}", json_body, headers)
        import requests
        r = requests.request(method, f"{self.api_base}{path}", json=json_body, headers=headers, timeout=45)
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, {"error": r.text[:200]}

    def create_explainer(self, sources: dict, out_mp4: Path, *, max_wait_s: float = 360.0,
                         poll_s: float = 5.0) -> dict:
        facts = " ".join((sources.get("blurb") or sources.get("wikipedia") or "").split())[:1400]
        prompt = (
            f"Create a crisp 60-second Nebula/Wendover-style animated explainer about "
            f"{sources['title']} in {sources.get('place') or 'this city'}. "
            f"Open with a surprising hook, use clean maps/timelines/diagrams, stay faithful to these facts: {facts}"
        )[:2000]
        body = {"prompt": prompt, "aspect": "16:9", "export": True, "exportQuality": "720p"}
        st, resp = self._req("POST", "/videos/generate", json_body=body)
        if st not in (200, 201, 202):
            raise RuntimeError(f"Ozor POST /videos/generate failed ({st}): {resp}")
        video_id, job_id = resp.get("videoId"), resp.get("jobId")
        if not video_id or not job_id:
            raise RuntimeError(f"Ozor returned incomplete ids: {resp}")
        t0 = time.time()
        job = resp
        while time.time() - t0 < max_wait_s:
            jst = str(job.get("status") or "").lower()
            if jst == "completed":
                break
            if jst in ("failed", "error"):
                raise RuntimeError(f"Ozor job {job_id} failed: {job}")
            self.sleep(poll_s)
            code, job = self._req("GET", f"/videos/{video_id}/jobs/{job_id}")
            if code != 200:
                raise RuntimeError(f"Ozor job poll failed ({code}): {job}")
        vid: dict = {}
        while time.time() - t0 < max_wait_s:
            code, vid = self._req("GET", f"/videos/{video_id}")
            if code != 200:
                raise RuntimeError(f"Ozor video poll failed ({code}): {vid}")
            es = str(vid.get("exportStatus") or "").lower()
            if es == "complete" and vid.get("downloadUrl"):
                break
            if es in ("failed", "error"):
                raise RuntimeError(f"Ozor export failed for {video_id}: {vid}")
            self.sleep(poll_s)
        dl_url = vid.get("downloadUrl")
        if not dl_url:
            raise RuntimeError(f"Ozor export timed out without downloadUrl for {video_id}: {vid}")
        out_mp4 = Path(out_mp4)
        out_mp4.parent.mkdir(parents=True, exist_ok=True)
        if self.http is None:
            import requests
            r = requests.get(dl_url, timeout=180, headers={"User-Agent": USER_AGENT})
            r.raise_for_status()
            out_mp4.write_bytes(r.content)
        else:
            out_mp4.write_bytes(b"ozor-mp4")
        return {
            "provider": "ozor",
            "style": "ozor",
            "videoId": video_id,
            "jobId": job_id,
            "mp4": str(out_mp4),
            "vtt": None,
        }


# --- Unified fallback entrypoint ------------------------------------------------------------------

def generate_for_stop(stop: dict, place: str, out_mp4: Path, *, style: str | None = None,
                      local_images: list[Path] | None = None, vidonto: VidontoClient | None = None,
                      ozor: OzorClient | None = None, gemini_key: str | None = None,
                      http_get=_http_get_json, tts_fn=None, ffmpeg_fn=None) -> dict:
    """Generate a fallback educational stop video in the selected style (Option B local, Vidonto, or Ozor)."""
    chosen = style or random.choice(available_styles())
    sources = gather_sources(stop, place, http_get=http_get, local_images=local_images)
    if chosen == "vidonto":
        client = vidonto or VidontoClient()
        try:
            return client.create_explainer(sources, out_mp4)
        except Exception:
            chosen = "archival_doc"
    elif chosen == "ozor":
        client = ozor or OzorClient()
        try:
            return client.create_explainer(sources, out_mp4)
        except Exception:
            chosen = "urban_map"
    sb = generate_storyboard(sources, chosen, gemini_key=gemini_key)
    return render_local_doc(sb, sources, out_mp4, tts_fn=tts_fn, ffmpeg_fn=ffmpeg_fn)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--title", required=True)
    ap.add_argument("--place", default="")
    ap.add_argument("--lat", type=float, default=None)
    ap.add_argument("--lon", type=float, default=None)
    ap.add_argument("--source-url", default=None)
    ap.add_argument("--blurb", default="")
    ap.add_argument("--style", choices=[*LOCAL_STYLES, "vidonto", "ozor", "random"], default="random")
    ap.add_argument("--local-image", action="append", type=Path, default=[])
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    style = None if a.style == "random" else a.style
    stop = {"title": a.title, "lat": a.lat, "lon": a.lon, "sourceUrl": a.source_url, "blurb": a.blurb}
    res = generate_for_stop(stop, a.place, a.out, style=style, local_images=a.local_image)
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
