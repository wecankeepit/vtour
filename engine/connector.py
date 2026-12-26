"""The dash-cam connector (connector v1, approved by the owner on Nov 4, 2026; gates 13c-13e).

Between stops the journey cuts from pano to pano (Hyperlapse.js's recipe) at `rate` panos a second
(12 by default, easing to 5 into and out of each stop: engine/timeline.build_connector), and each
pano faces the road's own direction: the pano's Street View link closest to the direction of travel
(GSV-hyperlapse's idea), averaged over 3 panos, or the travel bearing over 3 panos where a pano has
no usable link. Each pano is shown with a depth motion blur (gate 13d): the mean of BLUR_SAMPLES
depth-warped copies of the pano from camera positions spread over `blur` of the gap to the next pano
along the travel, computed once per pano as a whole equirect (so any gaze or field of view, and any
playback rate, can reuse it). Depth comes from the package's own equirects (engine/depth.py
ensure_package, cached in data/depth/<package>/).

Links: data/packages/<package>/links.json, read through Maps JS StreetViewService by pano id (not
billed), written by fetch_links (player on 4174 needed). A retired id takes the links of the nearest
current official pano (`via`).
"""
from __future__ import annotations

import json
import math
import subprocess
import tempfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
LINK_MAX_DEG = 60.0
BLUR = 0.05
BLUR_SAMPLES = 13
BLUR_MAX_GAP_M = 15.0


def _ang(a, b):
    return (b - a + 180.0) % 360.0 - 180.0


def _bearing(a, b):
    p1, p2 = math.radians(a["lat"]), math.radians(b["lat"])
    dl = math.radians(b["lon"] - a["lon"])
    return math.degrees(math.atan2(math.sin(dl) * math.cos(p2), math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl))) % 360.0


link_heading_sources: list[str] = []   # per pano, from the last link_headings call: link | travel


def link_headings(panos: list[dict], links: dict[str, list] | None) -> tuple[list[float], dict]:
    """One heading per pano (panos in Rail order): the link closest to the travel to the next pano,
    a 3-pano circular mean; the 3-pano travel bearing where there is no link within LINK_MAX_DEG."""
    n = len(panos)
    raw, stats = [], {"link": 0, "noLinks": 0, "offTravel": 0}
    sources = []
    for k in range(n):
        a, b = panos[max(0, k - 1)], panos[min(n - 1, k + 1)]
        smooth = _bearing(a, b) if a is not b else 0.0
        travel = _bearing(panos[k], panos[k + 1]) if k + 1 < n else smooth
        ls = (links or {}).get(panos[k]["id"])
        if not ls:
            stats["noLinks"] += 1
            raw.append(smooth)
            sources.append("travel")
            continue
        best = min(ls, key=lambda x: abs(_ang(travel, x["heading"])))
        if abs(_ang(travel, best["heading"])) > LINK_MAX_DEG:
            stats["offTravel"] += 1
            raw.append(smooth)
            sources.append("travel")
        else:
            stats["link"] += 1
            raw.append(best["heading"] % 360.0)
            sources.append("link")
    link_heading_sources[:] = sources
    r = np.radians(raw)
    out = [float(np.degrees(np.arctan2(np.sin(r[max(0, k - 1):k + 2]).sum(), np.cos(r[max(0, k - 1):k + 2]).sum())) % 360.0)
           for k in range(n)]
    return out, stats


def load_links(pdir: Path) -> dict[str, list] | None:
    f = pdir / "links.json"
    if not f.exists():
        return None
    return {x["panoId"]: x.get("links") for x in json.loads(f.read_text(encoding="utf-8"))["out"]}


def fetch_links(pdir: Path) -> dict:
    """Write pdir/links.json: each pano's links by id; a retired id borrows the nearest current pano's."""
    pkg = json.loads((pdir / "package.json").read_text(encoding="utf-8"))
    probe = ROOT / "player" / "scripts" / "sv_probe.mjs"
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        (td / "ids.json").write_text(json.dumps([p["id"] for p in pkg["panos"]]), encoding="utf-8")
        subprocess.run(["node", str(probe), str(td / "ids.json"), str(td / "links.json")], check=True, cwd=ROOT)
        d = json.loads((td / "links.json").read_text(encoding="utf-8"))
        by = {x["panoId"]: x for x in d["out"]}
        miss = [p for p in pkg["panos"] if not by[p["id"]].get("links")]
        if miss:
            (td / "pts.json").write_text(json.dumps([[p["lat"], p["lon"]] for p in miss]), encoding="utf-8")
            subprocess.run(["node", str(probe), str(td / "pts.json"), str(td / "near.json"), "8"], check=True, cwd=ROOT)
            near = json.loads((td / "near.json").read_text(encoding="utf-8"))["out"]
            ids = sorted({x["panoId"] for x in near if x.get("panoId")})
            if ids:
                (td / "nids.json").write_text(json.dumps(ids), encoding="utf-8")
                subprocess.run(["node", str(probe), str(td / "nids.json"), str(td / "nlinks.json"), ], check=True, cwd=ROOT)
                nl = {x["panoId"]: x for x in json.loads((td / "nlinks.json").read_text(encoding="utf-8"))["out"]}
                for p, pr in zip(miss, near):
                    got = nl.get(pr.get("panoId") or "", {})
                    if got.get("links"):
                        dm = math.hypot((pr["plat"] - pr["lat"]) * 111320, (pr["plng"] - pr["lng"]) * 111320 * math.cos(math.radians(pr["lat"])))
                        by[p["id"]].update(links=got["links"], via={"panoId": pr["panoId"], "distM": round(dm, 1), "date": got.get("date")})
        d["note"] = ("links by id from StreetViewService (not billed); a retired id takes the links of the current "
                     "official pano nearest its position (via)")
        tmp = pdir / "links.json.tmp"
        tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
        tmp.replace(pdir / "links.json")
    return {"panos": len(pkg["panos"]), "withLinks": sum(1 for x in d["out"] if x.get("links"))}


class BlurredPanos:
    """A Panos look-alike whose img(i) is pano i with the connector's depth motion blur, as a whole
    equirect at the package's resolution (computed once, the last few kept)."""

    def __init__(self, panos, order: list[int], ease: dict[int, float], blur: float = BLUR):
        from .render import Warper
        self.base, self.p, self.pos, self.ids = panos, panos.p, panos.pos, panos.ids
        self.order, self.ease, self.blur = order, ease, blur
        self._deep = Warper(panos, "depth")
        self._cache: dict[int, np.ndarray] = {}

    def shutter(self, i) -> float:
        return self.blur * self.ease.get(i, 0.0)

    def img(self, i):
        if i in self._cache:
            return self._cache[i]
        src = self.base.img(i)
        sh = self.shutter(i)
        if sh <= 1e-4:
            out = src
        else:
            k = self.order.index(i) if i in self.order else None
            a, b = (i, self.order[k + 1]) if k is not None and k + 1 < len(self.order) else (self.order[-2], self.order[-1])
            v = self.pos[b] - self.pos[a]
            gap = float(np.linalg.norm(v))
            u = v / max(gap, 1e-6)
            gap = min(gap, BLUR_MAX_GAP_M)
            H, W = src.shape[:2]
            c = float(self.p[i].get("centerHeading") or 0.0)
            acc = np.zeros((H, W, 3), np.float32)
            for t in np.linspace(-0.5, 0.5, BLUR_SAMPLES):
                acc += self._deep.maps("360", i, self.pos[i] + t * sh * gap * u, c, 0.0, W, H).astype(np.float32)
            out = np.clip(acc / BLUR_SAMPLES + 0.5, 0, 255).astype(np.uint8)
        if len(self._cache) >= 3:
            self._cache.pop(next(iter(self._cache)))
        self._cache[i] = out
        return out


def prepare_v2(name: str, out_name: str | None = None, blur_w: int = 2048) -> dict:
    """journey-pano-package/2 from a v1 Street View package (qa/connector-playback-design.md):
    data/packages/<out_name>/ (default <name>-v2) with the v1 panos hard-linked (no extra disk), a
    blurred texture per pano (panos/<id>.blur.jpg at blur_w, 0.05 of the gap, 13 samples) and
    package.json with per pano heading, headingSource (link | travel | via), ease (0 at a stop or the
    route's ends, 1 at full rate), easeStop (the rail stop index whose look it eases onto) and blur,
    plus a connector block. Needs links.json (fetch_links) and depth (engine/depth.py ensure_package)."""
    import os
    import shutil

    import cv2

    from . import timeline as TL
    from .render import PACKAGES, Panos
    src = PACKAGES / name
    dst = PACKAGES / (out_name or f"{name}-v2")
    pkg = json.loads((src / "package.json").read_text(encoding="utf-8"))
    panos = Panos(pkg, src, None)
    P = panos.p
    links_raw = json.loads((src / "links.json").read_text(encoding="utf-8"))["out"] if (src / "links.json").exists() else []
    via = {x["panoId"] for x in links_raw if x.get("via")}
    heads, stats = link_headings(P, load_links(src))
    sources = ["via" if (srcs == "link" and P[k]["id"] in via) else srcs for k, srcs in enumerate(link_heading_sources)]
    stops = TL._make_stops(pkg["rail"], panos.s, panos.ids, TL.DWELL_S, {})
    stop_k = []
    for st in stops:
        k = panos.ids.index(st.dwell_pano_id) if st.dwell_pano_id in panos.ids else min(range(len(P)), key=lambda j: abs(panos.s[j] - st.s))
        stop_k.append(k)
    anchors = sorted({0, len(P) - 1, *stop_k})
    ease, ease_stop = [], []
    for k in range(len(P)):
        lo = max(a for a in anchors if a <= k)
        hi = min(a for a in anchors if a >= k)
        d_lo, d_hi = panos.s[k] - panos.s[lo], panos.s[hi] - panos.s[k]
        e = TL._smooth(min(d_lo, d_hi) / TL.CONNECTOR_EASE_M)
        near = lo if d_lo <= d_hi else hi
        ease.append(round(e, 4))
        ease_stop.append(stop_k.index(near) if near in stop_k and min(d_lo, d_hi) < TL.CONNECTOR_EASE_M else None)
    (dst / "panos").mkdir(parents=True, exist_ok=True)
    blurred = BlurredPanos(panos, list(range(len(P))), {k: 1.0 for k in range(len(P))}, BLUR)
    out_panos = []
    for k, p in enumerate(P):
        f_src, f_dst = src / p["file"], dst / p["file"]
        if not f_dst.exists():
            try:
                os.link(f_src, f_dst)
            except OSError:
                shutil.copy2(f_src, f_dst)
        bfile = f"panos/{p['id']}.blur.jpg"
        if not (dst / bfile).exists():
            im = cv2.resize(blurred.img(k), (blur_w, blur_w // 2), interpolation=cv2.INTER_AREA)
            tmp = dst / f"panos/{p['id']}.blur.tmp.jpg"
            cv2.imwrite(str(tmp), im, [cv2.IMWRITE_JPEG_QUALITY, 90])
            tmp.replace(dst / bfile)
        a, b = (k, k + 1) if k + 1 < len(P) else (k - 1, k)
        out_panos.append({**p, "heading": round(heads[k], 2), "headingSource": sources[k], "ease": ease[k],
                          "easeStop": ease_stop[k],
                          "blur": {"file": bfile, "fraction": BLUR, "samples": BLUR_SAMPLES, "maxGapM": BLUR_MAX_GAP_M,
                                   "gapM": round(float(np.linalg.norm(panos.pos[b] - panos.pos[a])), 2), "width": blur_w}})
    if (src / "links.json").exists():
        shutil.copy2(src / "links.json", dst / "links.json")
    v2 = {**pkg, "format": "journey-pano-package/2", "name": dst.name, "panos": out_panos,
          "connector": {"defaultRate": TL.CONNECTOR_RATE, "minRate": TL.CONNECTOR_MIN_RATE, "easeM": TL.CONNECTOR_EASE_M,
                        "hfov": TL.CONNECTOR_HFOV, "dwellHfov": TL.DWELL_HFOV, "blurFraction": BLUR, "blurFullRate": TL.CONNECTOR_RATE,
                        "stopPanoIds": [P[k]["id"] for k in stop_k], "heading": stats, "from": name}}
    tmp = dst / "package.json.tmp"
    tmp.write_text(json.dumps(v2, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(dst / "package.json")
    return {"package": dst.name, "panos": len(P), "heading": stats, "stops": len(stop_k),
            "blurBytes": sum((dst / x["blur"]["file"]).stat().st_size for x in out_panos)}


if __name__ == "__main__":
    import sys
    if sys.argv[1] == "prepare-v2":
        # .venv\\Scripts\\python -m engine.connector prepare-v2 <package> [<out-name>]
        print(json.dumps(prepare_v2(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None), indent=1))
