"""Explore Baltimore Heritage (Curatescape) seed: geolocated sites, tours and stories.

Only the keyless mobile-json feed works (the Omeka REST API is disabled). The
browse feed ignores `page` and returns every public item at once (547 on
2026-10-14), so paging stops as soon as a page brings no new ids. Responses
are cached under data/cache/heritage; the Rail keeps ids, links and a short
excerpt for display, never the full story text.
"""
from __future__ import annotations

import html
import re

from .. import net

BASE = "https://explore.baltimoreheritage.org"
LICENSE = "Explore Baltimore Heritage, per-site terms (link only; confirm before publishing)"

# Theme words that make a site a better match. Every site in the collection is
# historic, so the historic theme ranks by these as tie-breakers.
THEMES = {
    "historic": ["1812", "war", "fort", "battle", "civil war", "monument", "church", "harbor", "harbour",
                 "ship", "port", "industry", "immigra", "railroad", "station", "douglass", "underground",
                 "market", "historic", "museum", "shipyard", "warehouse", "rowhouse", "landmark"],
    "waterfront": ["harbor", "harbour", "pier", "wharf", "ship", "port", "waterfront", "point", "dock",
                   "promenade", "bay", "river", "shipyard"],
    "architecture": ["building", "tower", "hall", "house", "church", "cathedral", "bank", "theatre",
                     "theater", "hotel", "mansion", "architect"],
    "industry": ["factory", "mill", "works", "industry", "industrial", "warehouse", "shipyard", "plant",
                 "foundry", "brewery", "railroad", "cannery"],
}


def _clean(text: str | None) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    return re.sub(r"\s+", " ", text).strip()


def items() -> list[dict]:
    seen: dict[int, dict] = {}
    for page in range(1, 20):
        data = net.cached_json("heritage", f"{BASE}/items/browse", {"output": "mobile-json", "page": page})
        fresh = [it for it in data.get("items", []) if int(it["id"]) not in seen]
        if not fresh:
            break
        for it in fresh:
            seen[int(it["id"])] = it
    out = []
    for it in seen.values():
        try:
            lat, lon = float(it["latitude"]), float(it["longitude"])
        except (TypeError, ValueError):
            continue
        out.append({"id": int(it["id"]), "title": _clean(it.get("title")), "subtitle": _clean(it.get("subtitle")),
                    "lat": lat, "lon": lon, "address": it.get("address") or "",
                    "featured": bool(int(it.get("featured") or 0)), "image": it.get("fullsize") or ""})
    return out


def tours() -> list[dict]:
    data = net.cached_json("heritage", f"{BASE}/tours/browse", {"output": "mobile-json"})
    return [{"id": int(t["id"]), "title": _clean(t.get("title")),
             "itemIds": [int(i["id"]) for i in t.get("items", [])]} for t in data.get("tours", [])]


_ABBREV = re.compile(r"\b(?:Ft|St|Mt|Dr|Mr|Mrs|Ms|Jr|Sr|No|Co|Inc|Ave|Gen|Col|Capt|Rev|U\.S|ca|vs|e\.g|i\.e)\.$|\b[A-Z]\.$")


def _excerpt(text: str, max_chars: int) -> str:
    """Cut at the last sentence end inside max_chars, ignoring abbreviations like "Ft."."""
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars]
    ends = [m.start() for m in re.finditer(r"[.!?](?=\s)", cut)
            if not _ABBREV.search(cut[: m.start() + 1])]
    end = ends[-1] if ends else -1
    return cut[: end + 1] if end > max_chars // 3 else cut.rsplit(" ", 1)[0] + "…"


def story(item_id: int, max_chars: int = 420) -> dict:
    """Display excerpts plus the source link: the site's lede as the caption and
    the opening of its description as the story, each cut at a sentence end."""
    d = net.cached_json("heritage", f"{BASE}/items/show/{item_id}", {"output": "mobile-json"})
    lede, desc = _clean(d.get("lede")), _clean(d.get("description"))
    caption = _excerpt(lede or _clean(d.get("subtitle")) or desc, 200)
    return {"caption": caption, "text": _excerpt(desc or lede, max_chars), "url": f"{BASE}/items/show/{item_id}",
            "creator": _clean(str(d.get("creator") or "")).strip("[]'\" ") or "Explore Baltimore Heritage"}


def theme_score(site: dict, theme: str | None, tour_titles: list[str]) -> float:
    """[0, 1]: keyword hits in title, subtitle and tour names, plus curation bonuses."""
    words = THEMES.get((theme or "historic").lower(), THEMES["historic"])
    hay = " ".join([site["title"], site["subtitle"], *tour_titles]).lower()
    hits = sum(1 for w in words if w in hay)
    score = 0.45 + 0.35 * min(1.0, hits / 3)
    if tour_titles:
        score += 0.12  # a curator put it on a walking tour
    if site.get("featured"):
        score += 0.08
    return min(1.0, score)
