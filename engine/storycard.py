"""Story cards: what a dwell shows when no Street View panorama sees the stop.

A stop is unfilmed when its dwellPano has no line of sight, or when it has no
dwellPano and no package panorama within 25 m (engine/timeline.py). Its dwell
then shows a full-frame card instead of a panorama 500 m short: the stop's
Explore Baltimore Heritage photo with a slow Ken Burns move, the stop title, a
line of its story and the photo's credit.

The photo is fetched once into the package (data/packages/<name>/cards/,
cards.json): the item's mobile-json gives each file a description, which
Explore Baltimore Heritage uses as the photo credit (source, date, author).
That description is kept as the credit; it holds no separate licence, so these
cards stay private like everything else in data/. An item with no image, or no
credit for it, gets a map card instead: the route over the local OpenStreetMap
extract (parks, water, paths), the stop marked.

    .venv\\Scripts\\python -m engine package <slug> --story-cards   (fetch for an existing package)
"""
from __future__ import annotations

import html
import json
import math
import re
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
OSM = ROOT / "data" / "osm" / "baltimore-scenic.geojson"
HERITAGE = "https://explore.baltimoreheritage.org"
FADE_S = 0.8          # crossfade between the panorama and the card at each end of the dwell
ZOOM = (1.0, 1.14)    # Ken Burns: scale over the dwell
PAN = ((0.46, 0.52), (0.54, 0.46))  # and centre, as fractions of the photo
MAP_SPAN_M = 900.0


def _clean(text: str | None) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    return re.sub(r"\s+", " ", text).strip(" |")


def _item_id(stop: dict) -> int | None:
    m = re.search(r"(\d+)$", str(stop.get("id") or "")) or re.search(r"/items/show/(\d+)", stop.get("sourceUrl") or "")
    return int(m.group(1)) if m else None


def ensure(name: str) -> dict:
    """Cards for every stop of a package, fetched or drawn once (cards/cards.json)."""
    from . import net
    from .package import PACKAGES
    pdir = PACKAGES / name
    pkg = json.loads((pdir / "package.json").read_text(encoding="utf-8"))
    rail = pkg["rail"]
    cdir = pdir / "cards"
    cdir.mkdir(exist_ok=True)
    index_f = cdir / "cards.json"
    cards = json.loads(index_f.read_text(encoding="utf-8")) if index_f.exists() else {}
    for i, st in enumerate(sorted(rail.get("stops", []), key=lambda x: x["s"])):
        key = str(st.get("id") or i)
        if key in cards and (cdir / cards[key]["file"]).exists():
            continue
        card = None
        item = _item_id(st)
        if item is not None:
            d = net.cached_json("heritage", f"{HERITAGE}/items/show/{item}", {"output": "mobile-json"})
            files = d.get("files") or {}
            files = files if isinstance(files, dict) else {f.get("fullsize") or f.get("id"): f for f in files}
            url = st.get("imageUrl") if st.get("imageUrl") in files else next(iter(files), None)
            meta = files.get(url) or {}
            credit = _clean(meta.get("description"))
            if url and credit and str(meta.get("mime-type", "image/jpeg")).startswith("image/"):
                r = net.get(url, timeout=60)
                r.raise_for_status()
                f = cdir / f"{key}.jpg"
                tmp = f.with_suffix(".part")
                tmp.write_bytes(r.content)
                tmp.replace(f)
                card = {"kind": "photo", "file": f.name, "credit": credit, "imageUrl": url,
                        "sourceUrl": f"{HERITAGE}/items/show/{item}", "fileTitle": _clean(meta.get("title"))}
        if card is None:
            f = cdir / f"{key}-map.png"
            map_card(rail, st).save(f)
            card = {"kind": "map", "file": f.name, "credit": "Map data © OpenStreetMap contributors (ODbL)",
                    "sourceUrl": st.get("sourceUrl")}
        card |= {"stop": st.get("title"), "s": st.get("s")}
        cards[key] = card
        tmp = index_f.with_suffix(".part")
        tmp.write_text(json.dumps(cards, indent=1, ensure_ascii=False), encoding="utf-8")
        tmp.replace(index_f)
    return cards


def map_card(rail: dict, stop: dict, w: int = 1920, h: int = 1080) -> Image.Image:
    """The route over the local OSM extract around the stop, the stop marked."""
    lat0, lon0 = stop["lat"], stop["lon"]
    k = math.cos(math.radians(lat0))
    scale = w / MAP_SPAN_M  # px per metre

    def xy(lon, lat):
        return (w / 2 + math.radians(lon - lon0) * 6371008.8 * k * scale, h / 2 - math.radians(lat - lat0) * 6371008.8 * scale)

    im = Image.new("RGB", (w, h), (238, 234, 226))
    d = ImageDraw.Draw(im)
    half_lon = MAP_SPAN_M / (6371008.8 * k) * 180 / math.pi
    half_lat = MAP_SPAN_M * h / w / 6371008.8 * 180 / math.pi
    if OSM.exists():
        style = {"water": ((170, 211, 223), None), "park": ((200, 225, 180), None), "pier": ((205, 200, 190), (160, 150, 140)),
                 "named_path": (None, (190, 160, 120)), "stream": (None, (120, 170, 200))}
        for f in json.loads(OSM.read_text(encoding="utf-8"))["features"]:
            kind = f["properties"].get("kind")
            if kind not in style:
                continue
            g = f["geometry"]
            polys = g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]] if g["type"] == "Polygon" else []
            lines = g["coordinates"] if g["type"] == "MultiLineString" else [g["coordinates"]] if g["type"] == "LineString" else []
            fill, line = style[kind]
            for poly in polys:
                ring = poly[0]
                if not any(abs(x - lon0) < half_lon and abs(y - lat0) < half_lat for x, y in ring[:: max(1, len(ring) // 20)]):
                    continue
                d.polygon([xy(x, y) for x, y in ring], fill=fill, outline=line)
            for ln in lines:
                if line and any(abs(x - lon0) < half_lon and abs(y - lat0) < half_lat for x, y in ln):
                    d.line([xy(x, y) for x, y in ln], fill=line, width=3)
    route = [xy(p["lon"], p["lat"]) for p in rail["samples"]]
    d.line(route, fill=(255, 255, 255), width=14)
    d.line(route, fill=(214, 64, 52), width=8)
    x, y = xy(lon0, lat0)
    d.ellipse((x - 22, y - 22, x + 22, y + 22), fill=(255, 255, 255))
    d.ellipse((x - 15, y - 15, x + 15, y + 15), fill=(30, 30, 30))
    return im


def _font(size, bold=False):
    try:
        return ImageFont.truetype("arialbd.ttf" if bold else "arial.ttf", size)
    except OSError:
        return ImageFont.load_default()


def _wrap(d, text, font, width):
    words, lines, cur = text.split(), [], ""
    for wd in words:
        t = f"{cur} {wd}".strip()
        if d.textlength(t, font=font) <= width:
            cur = t
        else:
            lines.append(cur)
            cur = wd
    return lines + ([cur] if cur else [])


def _first_sentences(text: str, n_chars: int = 190) -> str:
    out = ""
    for sent in re.split(r"(?<=[.!?])\s+", text or ""):
        if out and len(out) + len(sent) > n_chars:
            break
        out = f"{out} {sent}".strip()
    return out


class CardRenderer:
    """Frames of one stop's card at a given size: Ken Burns on the image, text overlay on top."""

    def __init__(self, pdir: Path, card: dict, stop: dict, w: int, h: int, text_right: int = 0):
        """text_right: pixels at the right the caption keeps clear of (an inlay map in that corner)."""
        self.w, self.h = w, h
        self.img = cv2.imread(str(pdir / "cards" / card["file"]), cv2.IMREAD_COLOR)
        self.kind = card["kind"]
        ov = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(ov)
        # Darken the lower part for the text.
        grad = np.linspace(0, 200, int(h * 0.45)).astype(np.uint8)
        band = Image.fromarray(np.repeat(grad[:, None], w, 1), "L")
        ov.paste(Image.new("RGBA", (w, band.height), (0, 0, 0, 255)), (0, h - band.height), band)
        pad = int(w * 0.05)
        ft, fc, fs = _font(int(h * 0.062), True), _font(int(h * 0.032)), _font(int(h * 0.022))
        caption = _first_sentences(stop.get("caption") or stop.get("story") or "")
        lines = _wrap(d, caption, fc, w - 2 * pad - text_right)[:3]
        y = h - pad - int(h * 0.03) - len(lines) * int(h * 0.042)
        d.text((pad, y - int(h * 0.085)), stop.get("title") or "", font=ft, fill=(255, 255, 255, 255))
        for ln in lines:
            d.text((pad, y), ln, font=fc, fill=(235, 235, 235, 255))
            y += int(h * 0.042)
        credit = ("Photo: " + card["credit"] + " · via Explore Baltimore Heritage") if self.kind == "photo" else card["credit"]
        d.text((pad, h - int(h * 0.045)), credit[:160], font=fs, fill=(210, 210, 210, 255))
        a = np.asarray(ov)
        self.ov_rgb = a[..., [2, 1, 0]].astype(np.float32)
        self.ov_a = a[..., 3:4].astype(np.float32) / 255.0

    def frame(self, u: float) -> np.ndarray:
        """u in [0, 1] across the dwell."""
        ih, iw = self.img.shape[:2]
        z = ZOOM[0] + (ZOOM[1] - ZOOM[0]) * u
        cx = PAN[0][0] + (PAN[1][0] - PAN[0][0]) * u
        cy = PAN[0][1] + (PAN[1][1] - PAN[0][1]) * u
        # Cover-fit crop of the output aspect, shrunk by the zoom, centred where it fits.
        aspect = self.w / self.h
        cw = min(iw, ih * aspect) / z
        ch = cw / aspect
        x0 = min(max(cx * iw - cw / 2, 0), iw - cw)
        y0 = min(max(cy * ih - ch / 2, 0), ih - ch)
        M = np.float32([[self.w / cw, 0, -x0 * self.w / cw], [0, self.h / ch, -y0 * self.h / ch]])
        base = cv2.warpAffine(self.img, M, (self.w, self.h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
        return (base.astype(np.float32) * (1 - self.ov_a) + self.ov_rgb * self.ov_a).astype(np.uint8)
