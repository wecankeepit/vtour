"""Rules for which videos are about a tour stop: a Python port of godseye's landmark-video work, generalised
from a Wikidata landmark (QID, label, aliases) to a stop given by free-text name and coordinates.

Sources (godseye, read 2026-11-17; godseye itself is not changed):
- server/providers/recordedVideo/landmarks.js: normalizeText (425-433), landmarkNames (436-446),
  titleNamesLandmark (449-454), INCIDENTAL_TITLE (457-462), kindOf (465-499), chapterCount (501-504),
  rankLandmarkVideos' gates (530-551).
- server/providers/recordedVideo/videos.js: SHORTS_MAX_S (51), the #shorts tag (57-65), durationSeconds
  (154-162).
- scripts/landmark-video-trial/trial.mjs: WEIGHTS and the penalties (159-176), chapterLines (230-234),
  scorePair (287-386). In the trial, 53 of 60 top-5 videos were about their place.

Generalised:
- The local-channel test (trial.mjs LOCAL, "baltimore|maryland|bmore|charm city") uses the tour's own place
  terms: the city and state of its ends.
- The competing-landmark penalty (trial.mjs 345-360) uses the tour's other stops as the competitors.
- Without Filmot captions, the two caption weights (0.20) are left out and the score is renormalised over
  the rest, so a stop is not scored down for a source we did not ask.
"""
from __future__ import annotations

import math
import re
import unicodedata

SHORTS_MAX_S = 60                       # videos.js:51
SHORTS_TAG = re.compile(r"(?:^|[^\w#])#shorts(?!\w)", re.I | re.U)  # videos.js:57
INCIDENTAL_TITLE = re.compile(          # landmarks.js:457-458
    r"\b(hotel|inn|apartments?|residences|condos?|realty|real estate|homes? for sale|listings?|neighbou?rhood|"
    r"living in|moving to|relocat\w*|shooting|shot|stabb\w*|killed|murder\w*|police|arrest\w*|voted|ranked|ranking)\b",
    re.I)
WEIGHTS = {"title": 0.30, "chapter": 0.10, "description": 0.15, "captions": 0.15, "captionsEarly": 0.05,
           "channelLocal": 0.10, "geotag": 0.10, "views": 0.05}   # trial.mjs:159-168
COMPETING_PENALTY, COMPETING_PENALTY_MAX = 0.08, 0.30          # trial.mjs:170-171
_DURATION = re.compile(r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?)?$")
_CHAPTER = re.compile(r"^\s*(?:\d{1,2}:)?\d{1,2}:\d{2}\b")


def normalize_text(value) -> str:
    """landmarks.js:425-433: lower case, accents gone, & as "and", punctuation as spaces."""
    t = unicodedata.normalize("NFKD", str(value or ""))
    t = "".join(c for c in t if not unicodedata.category(c).startswith("M")).lower().replace("&", " and ")
    return " ".join(re.sub(r"[^\w]+|_", " ", t, flags=re.U).split())


# --- name forms (2026-11-21: three real videos of the Patrick Leigh Fermor House were refused) ---------------
# A stop's name may carry an institution ("Patrick Leigh Fermor House Benaki Museum"), a title may drop the given
# name ("PATRCK LEIGH FERMOR HOUSE-BENAKI MUSEUM") or use a possessive ("Leigh Fermor's House"). Shorter forms
# are matched too, but never a form that is only generic words: "castle", "tower", "museum", a town or a region
# alone stays out (the Mani-wide videos, the other castles of the Peloponnese).

KIND_HEADS = {"house", "home", "residence", "mansion", "villa", "estate", "cottage", "studio", "birthplace", "tomb",
              "grave", "tower", "castle", "fort", "fortress", "church", "chapel", "monastery", "mosque", "synagogue",
              "temple", "palace", "museum", "library", "gallery", "collection", "theatre", "theater", "mill",
              "bridge", "monument", "memorial", "statue", "square", "park", "garden", "gardens", "school", "hall",
              "lighthouse", "cave", "caves", "ruins", "site", "harbor", "harbour", "market", "station"}
PERSONAL_HEADS = {"house", "home", "residence", "mansion", "villa", "estate", "cottage", "studio", "birthplace",
                  "tomb", "grave"}
INSTITUTIONS = {"museum", "foundation", "institute", "trust", "society", "gallery", "collection", "archive",
                "archives", "centre", "center"}
GENERIC = KIND_HEADS | INSTITUTIONS | {"the", "of", "and", "at", "in", "on", "old", "new", "saint", "st", "agios",
                                       "agia", "ag", "great", "little", "upper", "lower", "historic", "medieval"}


def distinctive(form: str, generic_extra=()) -> bool:
    """The form has a word that is neither a kind word nor a town or region (at least 3 letters)."""
    extra = set(generic_extra)
    return any(len(w) >= 3 and w not in GENERIC and w not in extra for w in form.split())


def name_forms(name: str) -> list[str]:
    """Shorter forms of a stop's name that still identify it (normalised): an institution after the place's own
    kind word dropped ("patrick leigh fermor house benaki museum" -> "patrick leigh fermor house"), then a leading
    given name ("leigh fermor house"). Only forms of at least two words with a distinctive word."""
    w = normalize_text(name).split()
    out: list[str] = []
    head = max((i for i, x in enumerate(w[:-1]) if x in KIND_HEADS and x not in INSTITUTIONS), default=None)
    if head is not None and 1 <= len(w) - head - 1 <= 3 and w[-1] in INSTITUTIONS:
        cut = w[: head + 1]
        out.append(" ".join(cut))
        if head >= 3 and distinctive(" ".join(cut[1:head])):  # "patrick leigh fermor house" -> "leigh fermor house"
            out.append(" ".join(cut[1:]))
    elif w and w[-1] in PERSONAL_HEADS and len(w) >= 4 and distinctive(" ".join(w[1:-1])):
        out.append(" ".join(w[1:]))
    return [f for f in out if len(f.split()) >= 2 and distinctive(f)]


def owner_forms(name: str) -> list[str]:
    """The person a personal place is named for ("patrick leigh fermor", "leigh fermor"), from a name whose kind
    word is a house, home, villa and the like; at least two words. [] for any other place."""
    w = normalize_text(name).split()
    head = next((i for i, x in enumerate(w) if x in PERSONAL_HEADS), None)
    if head is None or head < 2:
        return []
    m = re.match(r"^\s*(.+?)['’‘]\s?s\s", name or "")  # "Amos Fuller's Harbor Road House": the possessor
    owner = normalize_text(m.group(1)).split() if m else [x for x in w[:head] if x != "s"]
    if len(owner) < 2 or not distinctive(" ".join(owner)):
        return []
    out = [" ".join(owner)]
    if len(owner) >= 3:
        out.append(" ".join(owner[1:]))
    return out


def _loose(text: str) -> str:
    """For town names: transliterations differ in y/i and doubled letters ("Kardamyli" / "Kardamili")."""
    return re.sub(r"(.)\1", r"\1", text.replace("y", "i"))


def owner_town_names(title: str, owners: list[str], towns: list[str]) -> bool:
    """The title names the place's owner and its town ("Mani, Kardamili: The legacy of Patrick Leigh Fermor")."""
    if not owners or not towns:
        return False
    text = f" {_plain(title)} "
    loose = f" {_loose(text.strip())} "
    return any(f" {o} " in text for o in owners) and any(f" {_loose(normalize_text(t))} " in loose for t in towns if t)


def _plain(title: str) -> str:
    """The title normalised with possessives folded ("fermor s house" -> "fermor house")."""
    return re.sub(r"(\w) s\b", r"\1", normalize_text(title))


def stop_names(title: str, aliases=()) -> list[str]:
    """landmarks.js:436-446 for a stop: its title and aliases, a parenthesis dropped ("The Pagoda (Baltimore)"),
    with and without a leading "the", normalised, at least 4 characters. A heritage-style title also gives its
    place (place_part: "... at the Peabody Library", "Baltimore's Inner Harbor"), and a possessive-headed house
    ("Amos Fuller's Harbor Road House") the owner's name with "house" ("Amos Fuller House"); "Harbor Road House"
    alone is not added (a two-word possessor: too generic)."""
    names: list[str] = []
    for raw in [title, *aliases]:
        base = re.sub(r"\s*\([^)]*\)\s*", " ", str(raw or ""))
        for name in (base, re.sub(r"^\s*the\s+", "", base, flags=re.I)):
            n = normalize_text(name)
            if len(n) >= 4 and n not in names:
                names.append(n)
        part = place_part(base)
        if part:
            n = normalize_text(part)
            if len(n) >= 4 and n not in names:
                names.append(n)
        m = re.match(r"^\s*(.+?)['’]s\s+(.+?\b(house|mansion|home|farm|mill|church|hall|shop|store))\s*$", base, re.I)
        if m:
            n = normalize_text(f"{m.group(1)} {m.group(3)}")
            if len(n) >= 4 and n not in names:
                names.append(n)
        for n in name_forms(base):
            if n not in names:
                names.append(n)
    return [n for n in names if distinctive(n)]


def place_part(title: str) -> str:
    """The place in a heritage-style stop title: "John Dos Passos at the Peabody Library" -> "Peabody Library";
    "Baltimore's Inner Harbor" -> "Inner Harbor" (a one-word possessor, usually the city). "" when none."""
    t = re.sub(r"\s*\([^)]*\)\s*", " ", str(title or "")).strip()
    m = re.match(r"^.+?\s+at\s+(?:the\s+)?(.{4,})$", t, re.I)
    if m:
        return m.group(1).strip()
    m = re.match(r"^\w+['’]s\s+(\w+\s+\w.*)$", t)
    if m:
        return m.group(1).strip()
    return ""


def title_names(title: str, names: list[str]) -> bool:
    """landmarks.js:449-454: the title names the place (possessive and plural allowed; punctuation and hyphens are
    spaces; "fermor's house" reads as "fermor house")."""
    text = f" {normalize_text(title)} "
    plain = f" {_plain(title)} "
    return any(f" {n} " in text or f" {n}s " in text or f" {n} " in plain for n in names)


def mentions(text: str, names: list[str]) -> bool:
    return title_names(text, names)


def count_of(text: str, names: list[str]) -> int:
    t = f" {normalize_text(text)} "
    return sum(t.count(f" {n} ") + t.count(f" {n}s ") for n in names)


def is_incidental_title(title: str) -> bool:
    return bool(INCIDENTAL_TITLE.search(str(title or "")))


def kind_of(title: str, channel: str) -> str:
    """landmarks.js:465-499, the trial's one-word kind."""
    t, c = str(title or "").lower(), str(channel or "").lower()
    if re.search(r"\b(news|wbal|wjz|wmar|fox ?45|fox baltimore|baltimore sun|banner|cbs|nbc|abc ?2|wusa|wttg|fox 5|nbc4|cnn|"
                 r"associated press|reuters|msnbc|abc news)\b", c) or \
            re.search(r"\b(breaking|police|shooting|killed|crash|collapse|investigat|officials|mayor|update)\b", t):
        return "news"
    if re.search(r"\b(official (music )?video|music video|lyrics|ft\.|feat\.|vevo)\b", t) or re.search(r"vevo|records\b", c):
        return "music"
    if re.search(r"\b(tour|walk|walking|walkthrough|guide|things to do|visit(ing)?|explor|drive|driving|4k|sightseeing|"
                 r"history of|exhibit|inside)\b", t):
        return "tour"
    if re.search(r"\b(game|highlights|vs\.?|festival|parade|fireworks|concert|opening day|marathon|race|celebrat|ceremony|"
                 r"anniversary|show)\b", t):
        return "event"
    if re.search(r"\b(vlog|day in the life|my |we |our |trip|weekend|date)\b", t):
        return "vlog"
    return "other"


def duration_seconds(value) -> float:
    """videos.js:154-162: ISO 8601 duration to seconds, NaN when unreadable."""
    s = str(value or "")
    m = _DURATION.match(s)
    if not m or s in ("P", "PT"):
        return math.nan
    d, h, mi, se = (float(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + se


def is_tagged_short(title, description="") -> bool:
    return bool(SHORTS_TAG.search(str(title or "")) or SHORTS_TAG.search(str(description or "")))


def chapter_lines(description: str) -> list[str]:
    """trial.mjs:230-234: description lines that start with a timestamp."""
    return [ln for ln in str(description or "").splitlines() if _CHAPTER.match(ln)]


def chapter_start(description: str, names: list[str]) -> float | None:
    """The first chapter line naming the place, as seconds (a start time for the player)."""
    for ln in chapter_lines(description):
        if mentions(ln, names):
            m = re.match(r"^\s*(?:(\d{1,2}):)?(\d{1,2}):(\d{2})", ln)
            if m:
                return int(m.group(1) or 0) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
    return None


def distance_km(a_lat, a_lon, b_lat, b_lon) -> float:
    r = math.pi / 180
    h = math.sin((b_lat - a_lat) * r / 2) ** 2 + math.cos(a_lat * r) * math.cos(b_lat * r) * math.sin((b_lon - a_lon) * r / 2) ** 2
    return 2 * 6371 * math.asin(min(1.0, math.sqrt(h)))


def gate(item: dict, names: list[str], owners: list[str] | None = None, towns: list[str] | None = None) -> str | None:
    """Why a videos.list item is out (None when it stays): rankLandmarkVideos' gates (landmarks.js:538-551) plus
    the tour's: not embeddable, not public, live or upcoming, a Short, a title that does not name the place,
    an incidental title."""
    sn, st = item.get("snippet") or {}, item.get("status") or {}
    if st.get("embeddable") is False:
        return "not embeddable"
    if st.get("privacyStatus") not in (None, "public"):
        return "not public"
    if sn.get("liveBroadcastContent") in ("live", "upcoming"):
        return "live"
    sec = duration_seconds((item.get("contentDetails") or {}).get("duration"))
    if math.isfinite(sec) and sec <= SHORTS_MAX_S:
        return "short"
    if is_tagged_short(sn.get("title"), sn.get("description")):
        return "short"
    if not title_names(sn.get("title") or "", names) and not owner_town_names(sn.get("title") or "", owners or [], towns or []):
        return "title does not name the place"
    if is_incidental_title(sn.get("title")):
        return "incidental title"
    return None


def score_pair(item: dict, stop: dict, names: list[str], others: list[list[str]], place_terms: list[str],
               channel: dict | None = None, captions: list | None = None) -> dict:
    """trial.mjs:287-386 for a stop. Returns {score 0..1, evidence[], kind, signals}."""
    sn = item.get("snippet") or {}
    title, description = sn.get("title") or "", sn.get("description") or ""
    chapters = chapter_lines(description)
    channel = channel or {}
    loc = item.get("recordingDetails", {}).get("location") if isinstance(item.get("recordingDetails"), dict) else None
    sec = duration_seconds((item.get("contentDetails") or {}).get("duration"))
    try:
        views = float((item.get("statistics") or {}).get("viewCount") or 0)
    except (TypeError, ValueError):
        views = 0.0
    in_title = mentions(title, names)
    in_chapters = sum(1 for ln in chapters if mentions(ln, names))
    desc_count = count_of(description, names)
    channel_text = f"{channel.get('title') or sn.get('channelTitle') or ''} {channel.get('description') or ''}"
    local_terms = [normalize_text(t) for t in place_terms if normalize_text(t)]
    channel_local = any(f" {t} " in f" {normalize_text(channel_text)} " for t in local_terms)
    geotag_km = None
    if loc and loc.get("latitude") is not None:
        try:
            geotag_km = distance_km(float(loc["latitude"]), float(loc["longitude"]), stop["lat"], stop["lon"])
        except (TypeError, ValueError, KeyError):
            geotag_km = None
    w = dict(WEIGHTS)
    has_captions = captions is not None
    if not has_captions:  # no Filmot: score over the evidence actually asked for
        w.pop("captions")
        w.pop("captionsEarly")
    total_w = sum(w.values())
    caps = captions or []
    early = sum(1 for h in caps if float(h.get("start", 1e9)) < 60)
    score = (w["title"] * in_title + w["chapter"] * (1 if in_chapters else 0) + w["description"] * min(1, desc_count / 3)
             + (w["captions"] * min(1, len(caps) / 5) + w["captionsEarly"] * (early / len(caps) if caps else 0)
                if has_captions else 0)
             + w["channelLocal"] * channel_local + w["geotag"] * (geotag_km is not None and geotag_km <= 1)
             + w["views"] * min(1, math.log10(views + 1) / 6)) / total_w
    evidence = []
    if in_title:
        evidence.append("title names it")
    if in_chapters:
        evidence.append(f"{in_chapters} chapter line(s) name it")
    if desc_count:
        evidence.append(f"description mentions x{desc_count}")
    if channel_local:
        evidence.append("local channel")
    if geotag_km is not None:
        evidence.append(f"geotag {geotag_km:.2f} km away")
    evidence.append(f"{int(views):,} views, {round(sec / 60) if math.isfinite(sec) else '?'} min")
    if math.isfinite(sec) and (sec < 120 or sec > 3 * 3600):  # trial.mjs:339-343
        score *= 0.7
        evidence.append("length factor 0.7")
    strong = "\n".join([title, *chapters])
    named = [o for o in others if mentions(strong, o)]
    if named:  # trial.mjs:345-360: a "top 10 sights" video names many
        pen = min(COMPETING_PENALTY_MAX, COMPETING_PENALTY * len(named))
        score -= pen
        evidence.append(f"also names {len(named)} other stop(s) (-{pen:.2f})")
    return {"score": round(max(0.0, min(1.0, score)), 3), "evidence": evidence,
            "kind": kind_of(title, channel.get("title") or sn.get("channelTitle")),
            "signals": {"inTitle": in_title, "inChapters": in_chapters, "descriptionCount": desc_count,
                        "channelLocal": channel_local, "geotagKm": geotag_km, "views": views,
                        "durationS": sec if math.isfinite(sec) else None,
                        "chapterStartS": chapter_start(description, names)}}
