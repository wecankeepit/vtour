"""The inlay map over the dash-cam film: where the camera is, in the context of the whole route.

Everything comes from the package and its rail; nothing is placed by hand:

- positions(): the camera's lat/lon for every frame of a timeline. In a leg this is the shown pano's
  position, moving on toward the next pano across its hold. During a dwell it is the dwell pano's
  position. On a story-card stop it eases to the stop itself as the card fades in, and stays there
  when the credits hold the card. Each frame also has its rail s and the fraction of the route done.
- MapFrame: the route's bounding box (rail, panos and stops) with padding, at an aspect between 1:1
  and 4:3 landscape chosen from the route's own shape. The inlay is `width` of the
  frame width, placed in a `corner` with a margin. The whole route is always visible.
- context(): light context layers drawn from the local Overpass (roads, water including the tidal
  coastline, parks), fetched once per journey and cached as JSON.
- Inlay.rgba(k) / Inlay.paint(img, k): the inlay for timeline frame k, alpha-composited onto a frame.
  Fixed whole-route frame, moving marker, stops lighting up as their dwells start. One quiet style,
  all of it (size, corner, colours, line widths) in engine/inlay_style.json; no tiles. The OSM data
  is credited in the film's credits ("Map data (c) OpenStreetMap contributors (ODbL)").
  The renderer calls paint(). positions_json() writes the same per-frame data for the player.

    .venv\\Scripts\\python -m engine.inlay positions <package>    # writes data/journeys/<slug>/inlay.json
    .venv\\Scripts\\python -m engine.inlay rail <package>         # the same for a tour with no film (write_from_rail)
"""
from __future__ import annotations

import json
import math
import os
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
JOURNEYS = ROOT / "data" / "journeys"
OVERPASS_URL = os.environ.get("OVERPASS_URL", "http://127.0.0.1:12345/api/interpreter")
R_EARTH = 6371008.8
CONTEXT_VERSION = 1
# A map frame coarser than this (metres per pixel) draws no minor roads (residential and the like): they fill it grey,
# and over the LA ride's 39 x 52 km frame (128 m/px, 2026-11-23) they were most of an Overpass answer of hundreds of MB.
# Every tour before it was at 36 m/px or finer (Kardamyli 35.8, Penn Station 15).
MINOR_MAX_M_PER_PX = 40.0
CONTEXT_MAX_BYTES = 64 << 20  # an Overpass answer past this is refused (the map keeps the route and the stops)

STYLE_FILE = Path(__file__).with_name("inlay_style.json")
STYLE = json.loads(STYLE_FILE.read_text(encoding="utf-8"))   # the one place for size, corner and colours
WIDTH = STYLE["width"]           # inlay width as a fraction of the frame width
CORNER = STYLE["corner"]         # br | bl | tr | tl
ASPECT = tuple(STYLE["aspect"])  # width over height, from the route's own shape, clamped to this
PAD_FRAC = STYLE["padFrac"]      # padding inside the inlay around the route, as a fraction of its short side
SS = STYLE["supersample"]        # drawn at SS x and downsampled, for clean edges


def _bgr(hexcol: str) -> tuple[int, ...]:
    h = hexcol.lstrip("#")
    return (int(h[4:6], 16), int(h[2:4], 16), int(h[0:2], 16))


def _rgba(hexcol: str) -> tuple[int, int, int, int]:
    h = hexcol.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), int(h[6:8], 16) if len(h) >= 8 else 255)


C = {k: _bgr(v) for k, v in STYLE["colors"].items()}
Z = STYLE["sizes"]

MAJOR = {"motorway", "trunk", "primary", "secondary", "motorway_link", "trunk_link", "primary_link", "secondary_link"}
MINOR = {"tertiary", "tertiary_link", "unclassified", "residential", "living_street", "pedestrian"}


# --- positions ------------------------------------------------------------------------------

def _lerp(a, b, f):
    return a + (b - a) * f


def positions(tl, panos, rail: dict, card_stops: set[int] | None = None, end_card: int | None = None,
              card_fade_s: float = 0.8) -> list[dict]:
    """Per frame of `tl`: lat, lon, s (rail metres), fraction (s over the rail's length), phase, stop.

    Connector timelines (Frame.pano set): each pano's run of frames moves from that pano toward the
    next one shown, so the position is the shown pano at each cut and never jumps. Other timelines
    use Frame.s along the panos. Dwell frames hold the dwell pano. A stop in card_stops (its dwell
    shows the story card) eases to the stop's own lat/lon as the card fades in, and back as it fades
    out, unless it is end_card (the credits hold it, engine/render.py _end_card)."""
    card_stops = card_stops or set()
    src = sorted(rail.get("stops", []), key=lambda x: x["s"])
    length = float(rail.get("stats", {}).get("lengthM") or rail["samples"][-1]["s"])
    P = panos.p
    lat = np.array([p["lat"] for p in P])
    lon = np.array([p["lon"] for p in P])
    ps = np.array(panos.s)
    frames = tl.frames
    n = len(frames)
    out = [None] * n

    def at_s(s):
        k = int(np.clip(np.searchsorted(ps, s, side="right") - 1, 0, len(ps) - 1))
        if k >= len(ps) - 1 or ps[k + 1] == ps[k]:
            return float(lat[k]), float(lon[k])
        f = float(np.clip((s - ps[k]) / (ps[k + 1] - ps[k]), 0.0, 1.0))
        return float(_lerp(lat[k], lat[k + 1], f)), float(_lerp(lon[k], lon[k + 1], f))

    connector = n and frames[0].pano is not None
    moving = {"cruise", "approach", "depart", "gap"}
    i = 0
    while i < n:
        fr = frames[i]
        if connector and fr.phase in moving:
            j = i
            while j < n and frames[j].pano == fr.pano and frames[j].phase in moving:
                j += 1
            nxt = frames[j].pano if j < n and frames[j].phase in moving else fr.pano
            for m in range(i, j):
                f = (m - i) / (j - i) if nxt != fr.pano else 0.0
                a, b = fr.pano, nxt
                out[m] = {"lat": float(_lerp(lat[a], lat[b], f)), "lon": float(_lerp(lon[a], lon[b], f)),
                          "s": float(_lerp(ps[a], ps[b], f))}
            i = j
            continue
        if connector and fr.pano is not None:
            k = fr.pano
            out[i] = {"lat": float(lat[k]), "lon": float(lon[k]), "s": float(ps[k])}
        else:
            la, lo = at_s(fr.s)
            out[i] = {"lat": la, "lon": lo, "s": float(fr.s)}
        i += 1
    # Dwells: the dwell pano, or the stop itself on a story card (eased with the card's fade).
    for m, fr in enumerate(frames):
        st = tl.stops[fr.stop] if fr.stop is not None else None
        if fr.phase == "dwell" and st is not None:
            if st.dwell_pano_id in panos.ids:
                k = panos.ids.index(st.dwell_pano_id)
                out[m] = {"lat": float(lat[k]), "lon": float(lon[k]), "s": float(ps[k])}
            if st.i in card_stops:
                held = st.i == end_card
                left = math.inf if held else st.dwell_s - fr.dwell_t
                w = _smooth(min(fr.dwell_t, left) / card_fade_s)
                rs = src[st.i]
                base = out[m]
                out[m] = {"lat": _lerp(base["lat"], rs["lat"], w), "lon": _lerp(base["lon"], rs["lon"], w),
                          "s": _lerp(base["s"], float(rs.get("s", st.s)), w)}
    if end_card is not None:
        rs = src[end_card]
        for m, fr in enumerate(frames):
            if fr.phase == "end":
                out[m] = {"lat": rs["lat"], "lon": rs["lon"], "s": float(rs.get("s", tl.stops[end_card].s))}
    for m, fr in enumerate(frames):
        o = out[m]
        o["fraction"] = float(np.clip(o["s"] / max(length, 1e-6), 0.0, 1.0))
        o["phase"] = fr.phase
        o["stop"] = fr.stop
    return out


def _smooth(x):
    x = min(1.0, max(0.0, x))
    return x * x * (3 - 2 * x)


# --- the map frame --------------------------------------------------------------------------

@dataclass
class MapFrame:
    """Inlay placement in the film frame and the projection lat/lon -> inlay pixels (local metres,
    equirectangular about the route's centre: fine at city scale)."""
    w: int
    h: int
    x0: int
    y0: int
    lat0: float
    lon0: float
    m_per_px: float
    cx_m: float
    cy_m: float

    @classmethod
    def fit(cls, points_latlon, frame_w: int, frame_h: int, *, width: float = WIDTH, corner: str = CORNER,
            margin: tuple[int, int] | None = None, aspect=ASPECT, pad_frac: float = PAD_FRAC) -> "MapFrame":
        pts = np.asarray(points_latlon, float)
        lat0, lon0 = float(pts[:, 0].mean()), float(pts[:, 1].mean())
        xy = _proj(pts, lat0, lon0)
        mn, mx = xy.min(0), xy.max(0)
        span = np.maximum(mx - mn, 1.0)
        # Width over height from the route's own shape, clamped to `aspect` (square to 4:3 landscape).
        lo, hi = aspect
        r = min(max(span[0] / span[1], lo), hi)
        w = int(round(frame_w * width))
        h = int(round(w / r))
        pad = pad_frac * min(w, h)
        m_per_px = max(span[0] / (w - 2 * pad), span[1] / (h - 2 * pad))
        c = (mn + mx) / 2
        # Margins: clear of the pano caption and Street View credit along the bottom (render.Overlay).
        mx_, my_ = margin or (frame_w // 40, frame_h // 18 + frame_h // 30)
        x0 = frame_w - w - mx_ if corner[1] == "r" else mx_
        y0 = frame_h - h - my_ if corner[0] == "b" else frame_h // 30
        return cls(w, h, x0, y0, lat0, lon0, float(m_per_px), float(c[0]), float(c[1]))

    def px(self, latlon, ss: int = 1) -> np.ndarray:
        xy = _proj(np.asarray(latlon, float).reshape(-1, 2), self.lat0, self.lon0)
        u = (xy[:, 0] - self.cx_m) / self.m_per_px + self.w / 2
        v = self.h / 2 - (xy[:, 1] - self.cy_m) / self.m_per_px
        return np.stack([u, v], 1) * ss

    def bbox_latlon(self, grow: float = 1.05) -> tuple[float, float, float, float]:
        """(south, west, north, east) of the inlay's whole extent, a little grown."""
        hw, hh = self.w / 2 * self.m_per_px * grow, self.h / 2 * self.m_per_px * grow
        k = math.cos(math.radians(self.lat0))
        lat = self.lat0 + np.degrees((self.cy_m + np.array([-hh, hh])) / R_EARTH)
        lon = self.lon0 + np.degrees((self.cx_m + np.array([-hw, hw])) / (R_EARTH * k))
        return float(lat[0]), float(lon[0]), float(lat[1]), float(lon[1])

    def to_json(self) -> dict:
        return {k: getattr(self, k) for k in ("w", "h", "x0", "y0", "lat0", "lon0", "m_per_px", "cx_m", "cy_m")}


def _proj(latlon: np.ndarray, lat0: float, lon0: float) -> np.ndarray:
    k = math.cos(math.radians(lat0))
    return np.stack([np.radians(latlon[:, 1] - lon0) * R_EARTH * k, np.radians(latlon[:, 0] - lat0) * R_EARTH], 1)


# --- context layers (local Overpass) --------------------------------------------------------

def context(bbox: tuple[float, float, float, float], cache: Path, refresh: bool = False, minor: bool = True) -> dict:
    """Roads, water (polygons and tidal coastline) and parks inside bbox (s, w, n, e) from the local
    Overpass; cached at `cache` (one per journey). OpenStreetMap data, ODbL. minor False: the major roads only (a
    coarse frame, MINOR_MAX_M_PER_PX). An answer over CONTEXT_MAX_BYTES raises ValueError."""
    if cache.exists() and not refresh:
        c = json.loads(cache.read_text(encoding="utf-8"))
        if c.get("version") == CONTEXT_VERSION and c.get("bbox") == [round(x, 6) for x in bbox] \
                and (c.get("minor", True) or not minor):
            return c
    b = ",".join(f"{x:.6f}" for x in bbox)
    hw = "|".join(sorted(MAJOR | MINOR if minor else MAJOR))
    q = (f'[out:json][timeout:120];('
         f'way["highway"~"^({hw})$"]({b});'
         f'way["natural"="water"]({b});relation["natural"="water"]({b});way["waterway"="riverbank"]({b});'
         f'way["natural"="coastline"]({b});'
         f'way["leisure"~"^(park|nature_reserve|garden)$"]({b});relation["leisure"~"^(park|nature_reserve|garden)$"]({b});'
         f');out geom;')
    t = time.time()
    req = urllib.request.Request(OVERPASS_URL, data=urllib.parse.urlencode({"data": q}).encode(),
                                 headers={"User-Agent": "journey-engine/inlay"})
    with urllib.request.urlopen(req, timeout=180) as r:
        body = r.read(CONTEXT_MAX_BYTES + 1)
    if len(body) > CONTEXT_MAX_BYTES:
        raise ValueError(f"the Overpass answer is over {CONTEXT_MAX_BYTES >> 20} MB")
    from . import memguard
    memguard.check("minimap context")
    els = json.loads(body.decode("utf-8"))["elements"]
    del body
    roads, water, parks, coast = [], [], [], []
    for e in els:
        tags = e.get("tags", {})
        if e["type"] == "way" and e.get("geometry"):
            g = [[p["lat"], p["lon"]] for p in e["geometry"]]
            if "highway" in tags:
                roads.append({"cls": "major" if tags["highway"] in MAJOR else "minor", "g": g})
            elif tags.get("natural") == "coastline":
                coast.append(g)
            elif tags.get("natural") == "water" or tags.get("waterway") == "riverbank":
                water.append({"outer": [g], "inner": []})
            elif "leisure" in tags:
                parks.append({"outer": [g], "inner": []})
        elif e["type"] == "relation":
            outer = _rings([[[p["lat"], p["lon"]] for p in m["geometry"]] for m in e.get("members", [])
                            if m.get("type") == "way" and m.get("role") in ("outer", "") and m.get("geometry")])
            inner = _rings([[[p["lat"], p["lon"]] for p in m["geometry"]] for m in e.get("members", [])
                            if m.get("type") == "way" and m.get("role") == "inner" and m.get("geometry")])
            (water if tags.get("natural") == "water" else parks).append({"outer": outer, "inner": inner})
    out = {"version": CONTEXT_VERSION, "bbox": [round(x, 6) for x in bbox], **({} if minor else {"minor": False}),
           "source": "OpenStreetMap via local Overpass (ODbL)",
           "fetchedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "fetchS": round(time.time() - t, 1),
           "roads": roads, "water": water, "parks": parks, "coastline": _chains(coast)}
    cache.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache.with_suffix(".tmp")
    tmp.write_text(json.dumps(out), encoding="utf-8")
    tmp.replace(cache)
    return out


def _chains(ways: list[list]) -> list[list]:
    """Join ways end to start (OSM coastline direction is kept: land on the left)."""
    ways = [list(w) for w in ways if len(w) >= 2]
    starts = {}
    for i, w in enumerate(ways):
        starts.setdefault(tuple(w[0]), []).append(i)
    used, out = set(), []
    ends = {tuple(w[-1]) for w in ways}
    order = [i for i, w in enumerate(ways) if tuple(w[0]) not in ends] + list(range(len(ways)))
    for i in order:
        if i in used:
            continue
        used.add(i)
        chain = list(ways[i])
        while True:
            nxt = [j for j in starts.get(tuple(chain[-1]), []) if j not in used]
            if not nxt or tuple(chain[-1]) == tuple(chain[0]):
                break
            used.add(nxt[0])
            chain += ways[nxt[0]][1:]
        out.append(chain)
    return out


def _rings(ways: list[list]) -> list[list]:
    """Multipolygon member ways joined into closed rings (either direction)."""
    ways = [list(w) for w in ways if len(w) >= 2]
    rings = []
    while ways:
        ring = ways.pop(0)
        changed = True
        while tuple(ring[0]) != tuple(ring[-1]) and changed:
            changed = False
            for j, w in enumerate(ways):
                if tuple(w[0]) == tuple(ring[-1]):
                    ring += w[1:]
                elif tuple(w[-1]) == tuple(ring[-1]):
                    ring += w[::-1][1:]
                elif tuple(w[-1]) == tuple(ring[0]):
                    ring = w[:-1] + ring
                elif tuple(w[0]) == tuple(ring[0]):
                    ring = w[::-1][:-1] + ring
                else:
                    continue
                ways.pop(j)
                changed = True
                break
        rings.append(ring)
    return rings


def _coast_water(chains_px: list[np.ndarray], W: float, H: float) -> tuple[list[np.ndarray], list[np.ndarray]]:
    """Water polygons inside the rectangle [0,W]x[0,H] (pixels, y down) from coastline chains (land on
    the left of the way's direction): each piece crossing the rectangle is closed by walking the
    border clockwise to the next piece's entry. Returns (water polygons, island rings)."""
    def inside(p):
        return 0 <= p[0] <= W and 0 <= p[1] <= H

    def cross(a, b):
        # Point where segment a->b meets the rectangle's border (Liang-Barsky on the outside end).
        d = b - a
        ts = []
        for p, q in ((-d[0], a[0]), (d[0], W - a[0]), (-d[1], a[1]), (d[1], H - a[1])):
            if p != 0:
                ts.append(q / p)
        tbest = None
        for t in ts:
            if 0 <= t <= 1:
                c = a + t * d
                if -1e-6 <= c[0] <= W + 1e-6 and -1e-6 <= c[1] <= H + 1e-6:
                    if inside(a) and (tbest is None or t > tbest):
                        tbest = t
                    elif not inside(a) and (tbest is None or t < tbest):
                        tbest = t
        return a + (tbest if tbest is not None else 0.0) * d

    def perim(p):
        x, y = float(np.clip(p[0], 0, W)), float(np.clip(p[1], 0, H))
        dl, dr, dt, db = x, W - x, y, H - y
        m = min(dl, dr, dt, db)
        if m == dt:
            return x
        if m == dr:
            return W + y
        if m == db:
            return W + H + (W - x)
        return 2 * W + H + (H - y)

    corners = [(W, 0.0, W), (W + H, W, H), (2 * W + H, 0.0, H), (2 * W + 2 * H, 0.0, 0.0)]
    pieces, islands = [], []
    for c in chains_px:
        closed = len(c) > 2 and np.allclose(c[0], c[-1])
        if closed and all(inside(p) for p in c):
            islands.append(c)
            continue
        cur = []
        for i in range(len(c)):
            p = c[i]
            if inside(p):
                if not cur and i > 0 and not inside(c[i - 1]):
                    cur.append(cross(p, c[i - 1]))
                cur.append(p)
                if i + 1 < len(c) and not inside(c[i + 1]):
                    cur.append(cross(p, c[i + 1]))
                    pieces.append(np.array(cur))
                    cur = []
            elif i + 1 < len(c) and not inside(c[i + 1]):
                pass  # both outside: a pass through a corner is ignored at this scale
        if cur:
            pieces.append(np.array(cur))  # ends inside (data edge): treated as reaching the border
    if not pieces:
        return [], islands
    ent = [perim(p[0]) for p in pieces]
    ext = [perim(p[-1]) for p in pieces]
    used, polys = set(), []
    P4 = 2 * W + 2 * H
    for s in range(len(pieces)):
        if s in used:
            continue
        poly, i = [], s
        for _ in range(len(pieces) + 1):
            used.add(i)
            poly.extend(pieces[i].tolist())
            t0 = ext[i]
            # The next entry clockwise from this exit.
            j = min(range(len(pieces)), key=lambda k: (ent[k] - t0) % P4)
            t1 = ent[j]
            dist = (t1 - t0) % P4
            for tc, cx, cy in sorted(corners, key=lambda c: (c[0] - t0) % P4):
                if 0 < (tc - t0) % P4 < dist:
                    poly.append([cx, cy])
            if j == s:
                break
            i = j
        polys.append(np.array(poly))
    return polys, islands


# --- the inlay ------------------------------------------------------------------------------

class Inlay:
    """The inlay for one timeline: a static base (context, the whole route) drawn once, and per frame
    the route done so far, the stops (each lights up as its dwell starts), the moving marker and the
    current stop's label. Style: engine/inlay_style.json."""

    def __init__(self, rail: dict, pos: list[dict], frame_w: int, frame_h: int, ctx: dict | None, *,
                 width: float = WIDTH, corner: str = CORNER, mf: MapFrame | None = None,
                 arrivals: dict[int, int] | None = None, fps: int = 30):
        """arrivals: stop index -> the frame its dwell starts (stop_arrivals()); a stop lights up then."""
        self.rail, self.pos, self.fps = rail, pos, fps
        self.arrivals = arrivals if arrivals is not None else {}
        self.stops = sorted(rail.get("stops", []), key=lambda x: x["s"])
        route = [[p["lat"], p["lon"]] for p in rail["samples"]]
        self.route_s = np.array([p["s"] for p in rail["samples"]])
        pts = route + [[p["lat"], p["lon"]] for p in pos[:: max(1, len(pos) // 400)]] + [[s["lat"], s["lon"]] for s in self.stops]
        self.mf = mf or MapFrame.fit(pts, frame_w, frame_h, width=width, corner=corner)
        self.route_px = self.mf.px(route, SS)
        self.stops_px = self.mf.px([[s["lat"], s["lon"]] for s in self.stops], SS)
        self.base = self._base(ctx)
        self._cache_k, self._cache = None, None

    def _base(self, ctx) -> np.ndarray:
        mf, W, H = self.mf, self.mf.w * SS, self.mf.h * SS
        img = np.full((H, W, 3), C["land"], np.uint8)
        if ctx:
            def poly_px(rings):
                return [np.round(mf.px(r, SS)).astype(np.int32) for r in rings if len(r) >= 3]
            for wp in ctx["water"]:
                cv2.fillPoly(img, poly_px(wp["outer"]), C["water"], cv2.LINE_AA)
                if wp["inner"]:
                    cv2.fillPoly(img, poly_px(wp["inner"]), C["land"], cv2.LINE_AA)
            chains = [mf.px(c, SS) for c in ctx.get("coastline", []) if len(c) >= 2]
            polys, islands = _coast_water(chains, W - 1, H - 1)
            if polys:
                cv2.fillPoly(img, [np.round(p).astype(np.int32) for p in polys], C["water"], cv2.LINE_AA)
            for r in islands:
                cv2.fillPoly(img, [np.round(r).astype(np.int32)], C["land"], cv2.LINE_AA)
            for pk in ctx["parks"]:
                cv2.fillPoly(img, poly_px(pk["outer"]), C["park"], cv2.LINE_AA)
            minor = [np.round(mf.px(r["g"], SS)).astype(np.int32) for r in ctx["roads"] if r["cls"] == "minor"]
            major = [np.round(mf.px(r["g"], SS)).astype(np.int32) for r in ctx["roads"] if r["cls"] == "major"]
            cv2.polylines(img, minor, False, C["roadMinor"], Z["roadMinor"] * SS, cv2.LINE_AA)
            cv2.polylines(img, major, False, C["roadCasing"], Z["roadCasing"] * SS, cv2.LINE_AA)
            cv2.polylines(img, major, False, C["roadMajor"], Z["roadMajor"] * SS, cv2.LINE_AA)
        # Wash the context toward one quiet tone so the route and the marker lead.
        w = STYLE["contextWash"]
        img = cv2.addWeighted(img, 1.0 - w, np.full_like(img, C["wash"]), w, 0)
        route = [np.round(self.route_px).astype(np.int32)]
        cv2.polylines(img, route, False, C["routeCasing"], Z["routeCasing"] * SS, cv2.LINE_AA)
        cv2.polylines(img, route, False, C["routeAhead"], Z["routeAhead"] * SS, cv2.LINE_AA)
        return img

    def _done_px(self, s: float) -> np.ndarray:
        k = int(np.searchsorted(self.route_s, s, side="right"))
        pts = self.route_px[:max(k, 1)]
        if 0 < k < len(self.route_s):
            a, b = self.route_s[k - 1], self.route_s[k]
            f = 0.0 if b == a else (s - a) / (b - a)
            pts = np.vstack([pts, self.route_px[k - 1] + f * (self.route_px[k] - self.route_px[k - 1])])
        return pts

    def rgba(self, k: int) -> np.ndarray:
        """The inlay for timeline frame k, BGRA at (h, w)."""
        if self._cache_k == k:
            return self._cache
        p = self.pos[min(max(k, 0), len(self.pos) - 1)]
        img = self.base.copy()
        done = self._done_px(p["s"])
        if len(done) >= 2:
            cv2.polylines(img, [np.round(done).astype(np.int32)], False, C["routeDone"], Z["routeDone"] * SS, cv2.LINE_AA)
        active = p["stop"] if p["phase"] in ("approach", "dwell") else None
        light_f = STYLE["stopLightS"] * self.fps
        for i, (x, y) in enumerate(self.stops_px):
            c = (int(x), int(y))
            k_arr = self.arrivals.get(i)
            lit = k_arr is not None and k >= k_arr
            r = (Z["stopActive"] if i == active else Z["stop"]) * SS
            if lit and k - k_arr < light_f:
                # Lighting up: a ring swells out from the stop and fades.
                u = (k - k_arr) / light_f
                rr = int(r + (Z["stopPulseMax"] * SS - r) * (1 - (1 - u) ** 2))
                ring = img.copy()
                cv2.circle(ring, c, rr, C["stopPulse"], 2 * SS, cv2.LINE_AA)
                img = cv2.addWeighted(ring, 1.0 - u, img, u, 0)
            cv2.circle(img, c, r + Z["stopRing"] * SS, C["stopRing"], -1, cv2.LINE_AA)
            if lit:
                cv2.circle(img, c, r, C["stopLit"], -1, cv2.LINE_AA)
            else:
                cv2.circle(img, c, r, C["stopUnlit"], Z["stopUnlitStroke"] * SS, cv2.LINE_AA)
        u, v = self.mf.px([[p["lat"], p["lon"]]], SS)[0]
        cv2.circle(img, (int(u), int(v)), Z["markerRing"] * SS, C["markerRing"], -1, cv2.LINE_AA)
        cv2.circle(img, (int(u), int(v)), Z["marker"] * SS, C["marker"], -1, cv2.LINE_AA)
        img = cv2.resize(img, (self.mf.w, self.mf.h), interpolation=cv2.INTER_AREA)
        if active is not None:
            self._label(img, self.stops[active]["title"], self.stops_px[active] / SS)
        cv2.rectangle(img, (0, 0), (self.mf.w - 1, self.mf.h - 1), C["border"], Z["border"], cv2.LINE_AA)
        a = np.full((self.mf.h, self.mf.w, 1), int(255 * STYLE["alpha"]), np.uint8)
        out = np.concatenate([img, a], 2)
        self._cache_k, self._cache = k, out
        return out

    def _label(self, img, text, xy):
        """The active stop's title above its dot (below it near the top), wrapped to two lines,
        kept inside the inlay."""
        from PIL import Image, ImageDraw
        f = _font(max(12, int(round(self.mf.h * Z["labelFontFrac"]))), True)
        d = ImageDraw.Draw(Image.new("L", (1, 1)))
        words, lines, maxw = text.split(), [""], self.mf.w - 20
        for wd in words:
            t = (lines[-1] + " " + wd).strip()
            if d.textlength(t, font=f) > maxw and lines[-1]:
                lines.append(wd)
            else:
                lines[-1] = t
        if len(lines) > 2:
            lines = [lines[0], " ".join(lines[1:])]
            while d.textlength(lines[1] + "...", font=f) > maxw and " " in lines[1]:
                lines[1] = lines[1].rsplit(" ", 1)[0]
            lines[1] += "..."
        asc, desc = f.getmetrics()
        lh, pad = asc + desc, 4
        tw = int(max(d.textlength(t, font=f) for t in lines))
        bw, bh = tw + 2 * pad, lh * len(lines) + 2 * pad
        x = int(np.clip(xy[0] - bw / 2, 4, self.mf.w - bw - 4))
        y = int(xy[1] - 14 - bh)
        if y < 4:
            y = int(xy[1] + 14)
        box = Image.new("RGBA", (bw, bh), _rgba(STYLE["colors"]["labelBg"]))
        bd = ImageDraw.Draw(box)
        for i, t in enumerate(lines):
            bd.text((pad, pad + i * lh), t, font=f, fill=_rgba(STYLE["colors"]["label"]))
        _paste(img, np.asarray(box), x, y)

    def paint(self, img: np.ndarray, k: int, alpha: float = 1.0) -> None:
        """Composite the inlay for timeline frame k onto img (BGR, the film frame) in place."""
        if alpha <= 0.001:
            return
        ov = self.rgba(k)
        x0, y0, w, h = self.mf.x0, self.mf.y0, self.mf.w, self.mf.h
        a = ov[..., 3:4].astype(np.float32) / 255.0 * alpha
        roi = img[y0:y0 + h, x0:x0 + w].astype(np.float32)
        img[y0:y0 + h, x0:x0 + w] = (roi * (1 - a) + ov[..., :3].astype(np.float32) * a).astype(np.uint8)

    def reserved(self) -> tuple[int, int, int, int]:
        """(x0, y0, w, h) of the frame the inlay covers, for overlays that should keep clear of it."""
        return self.mf.x0, self.mf.y0, self.mf.w, self.mf.h


_FONTS: dict = {}


def _font(size: int, bold: bool = False):
    from PIL import ImageFont
    key = (size, bold)
    if key not in _FONTS:
        for name in (("arialbd.ttf" if bold else "arial.ttf"), "DejaVuSans.ttf"):
            try:
                _FONTS[key] = ImageFont.truetype(name, size)
                break
            except OSError:
                continue
        else:
            _FONTS[key] = ImageFont.load_default()
    return _FONTS[key]


def _paste(img: np.ndarray, rgba: np.ndarray, x: int, y: int) -> None:
    """Alpha-blend an RGBA (PIL order) patch onto a BGR image at (x, y), clipped to the image."""
    h, w = rgba.shape[:2]
    H, W = img.shape[:2]
    x0, y0, x1, y1 = max(x, 0), max(y, 0), min(x + w, W), min(y + h, H)
    if x1 <= x0 or y1 <= y0:
        return
    p = rgba[y0 - y:y1 - y, x0 - x:x1 - x].astype(np.float32)
    a = p[..., 3:4] / 255.0
    roi = img[y0:y1, x0:x1].astype(np.float32)
    img[y0:y1, x0:x1] = (roi * (1 - a) + p[..., [2, 1, 0]] * a).astype(np.uint8)


def stop_arrivals(tl) -> dict[int, int]:
    """Stop index -> the timeline frame its dwell starts."""
    return {e["stop"]: int(round(e["t0"] * tl.fps)) for e in tl.events if e["type"] == "stop"}


def positions_json(pos: list[dict], mf: MapFrame, rail: dict, fps: int, extra: dict | None = None,
                   arrivals: dict[int, int] | None = None) -> dict:
    """The per-frame data for the player: [lat, lon, s, fraction, phase, stop] per frame, each stop's
    arrival frame, the map frame and the style (engine/inlay_style.json) so the player can match it."""
    return {"format": "journey-inlay/1", "fps": fps, "frameCount": len(pos), "map": mf.to_json(), "style": STYLE,
            "stopArrivalFrames": {str(k): v for k, v in sorted((arrivals or {}).items())},
            "route": [[round(p["lat"], 6), round(p["lon"], 6), round(p["s"], 1)] for p in rail["samples"]],
            # the Rail's titles are in the viewer's language; the original beside it, as in the manifest
            "stops": [{"title": s["title"], "lat": s["lat"], "lon": s["lon"], "s": s.get("s"),
                       **({"titleOriginal": s["titleOriginal"], "titleLang": s.get("titleLang")} if s.get("titleOriginal") else {})}
                      for s in sorted(rail.get("stops", []), key=lambda x: x["s"])],
            "columns": ["lat", "lon", "s", "fraction", "phase", "stop"],
            "frames": [[round(p["lat"], 6), round(p["lon"], 6), round(p["s"], 1), round(p["fraction"], 5), p["phase"], p["stop"]]
                       for p in pos], **(extra or {})}


EMPTY_CONTEXT = {"roads": [], "water": [], "parks": [], "coastline": []}


def write_from_rail(rail: dict, jdir: Path, extra_points=(), frame_w: int = 1920, frame_h: int = 1080,
                    fetch=None) -> dict:
    """The player's minimap data for a tour that has no film (a generated tour): inlay.json and
    inlay-context.json in jdir from the Rail alone, no timeline and no render. The map frame is fitted to the
    route, its stops and extra_points (the package's panoramas), as Inlay does for a film; the context layers
    (roads, water, parks) come from the local Overpass as for the films, OpenStreetMap data (ODbL), no tiles.
    `frames` is empty: the player draws the route, the stops and its own position, never the film's frames.
    If the Overpass cannot answer, the context is left empty (the base is the route alone) and that is noted."""
    stops = sorted(rail.get("stops", []), key=lambda x: x["s"])
    pts = [[p["lat"], p["lon"]] for p in rail["samples"]] + [list(p) for p in extra_points] + \
        [[s["lat"], s["lon"]] for s in stops]
    mf = MapFrame.fit(pts, frame_w, frame_h)
    note = None
    try:
        minor = mf.m_per_px <= MINOR_MAX_M_PER_PX  # a long route's frame: the major roads only
        ctx = fetch(mf.bbox_latlon(), jdir / "inlay-context.json") if fetch else \
            context(mf.bbox_latlon(), jdir / "inlay-context.json", minor=minor)
    except Exception as e:  # noqa: BLE001  the map still shows the route and the stops
        note = f"no context layers ({type(e).__name__}: {e})"[:300]
        ctx = {"version": CONTEXT_VERSION, "bbox": [round(x, 6) for x in mf.bbox_latlon()], **EMPTY_CONTEXT,
               "source": "none (the Overpass did not answer)", "note": note}
        jdir.mkdir(parents=True, exist_ok=True)
        (jdir / "inlay-context.json").write_text(json.dumps(ctx), encoding="utf-8")
    doc = positions_json([], mf, rail, 30, {"options": {"width": WIDTH, "corner": CORNER, "context": not note,
                                                         "from": "the Rail alone (engine/inlay.py write_from_rail)"}})
    jdir.mkdir(parents=True, exist_ok=True)
    tmp = jdir / "inlay.json.tmp"
    tmp.write_text(json.dumps(doc), encoding="utf-8")
    tmp.replace(jdir / "inlay.json")
    return {"map": mf.to_json(), "stops": len(stops), "roads": len(ctx.get("roads", [])), "note": note}


if __name__ == "__main__":
    import sys
    if len(sys.argv) >= 3 and sys.argv[1] == "rail":
        # .venv\Scripts\python -m engine.inlay rail <package>: the minimap data from the Rail alone (no film)
        from .package import PACKAGES
        pkg = json.loads((PACKAGES / sys.argv[2] / "package.json").read_text(encoding="utf-8"))
        jd = Path(os.environ.get("JE_SHARED_ROOT") or ROOT) / "data" / "journeys" / pkg["rail"]["slug"]
        print(json.dumps(write_from_rail(pkg["rail"], jd, [[p["lat"], p["lon"]] for p in pkg["panos"]]), indent=1))
    elif len(sys.argv) >= 3 and sys.argv[1] == "positions":
        # .venv\Scripts\python -m engine.inlay positions <package>: writes data/journeys/<slug>/inlay.json
        # (and fetches the context layers once into inlay-context.json) for the connector film's timeline.
        from .render import inlay_for
        inl, tl = inlay_for(sys.argv[2])
        print(json.dumps({"frames": len(inl.pos), "map": inl.mf.to_json()}, indent=1))
    else:
        raise SystemExit("usage: python -m engine.inlay positions|rail <package>")
