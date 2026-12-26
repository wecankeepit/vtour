"""Run-continuous Street View selection: one capture run for as long as it lasts (JE_PANO_RULE=runs;
`package --runs`; default off).

The package's rule picks, every 10 m, the pano nearest the walking route. Where two capture runs lie
side by side (the other lane, the other pavement, the cross street at a corner, a 2007 drive beside
a 2026 one) it hops between them pano by pano. The player's in-between clips then travel 8-14 m
sideways from anchor to anchor: the owner's "drunken sailor path" (Mount Vernon, s 524-739 m).

This rule chooses the whole sequence at once, as the least-cost path along s over the official
panos near the route (dynamic programming over candidates sorted by s):

    node cost        PICK                           every pick (fewer, ~10 m apart, beat many)
                     + OFF  x |offset from the route|
                     + NEW  if not captured yet     (a Dynamic Street View load)
                     + OLD  if captured before 2015 (the package's date rule)
                     + AGE  x years old             (the newer of two equally continuous runs wins)
    step cost        GAP(ds)                        0 up to GAP_FREE_M, then quadratic
                     + LAT  x max(0, |d offset| - LAT_FREE_M)   a sideways jump between picks
                     + RUN  unless the two are one run (a Street View link between them, or the
                            same pass: a linked same-month chain, engine/passes.py)
                     + DATE if their capture months differ
                     + HEAD x max(0, angle(step, route) - HEAD_FREE_DEG) / 10

Steps shorter than MIN_STEP_M are not allowed (two picks within 2 m along the route are one place).
Fixed picks (each stop's dwell pano) cannot be skipped: the path passes through them.
The corridor is CORRIDOR_M (20 m, the pass walk's reach; the package's rule uses 15 m), so a run a
few metres further out but continuous can win.

Candidates come from the pass walk's metadata records (data/passes/<slug>/graph-log.json: position,
date and links; StreetViewService, not billed) or, where no walk exists, from the free metadata
endpoint probed across the route at several lateral offsets (positions and dates, no links: a run is
then a same-month chain of panos within RUN_GAP_M along s and RUN_LAT_M across).

Everything here reads metadata only; it selects, and the package captures what is new.
"""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field

import numpy as np
from shapely.geometry import LineString, Point

CORRIDOR_M = 20.0
MIN_STEP_M = 3.0
MAX_STEP_M = 60.0
GAP_FREE_M = 10.5
RUN_GAP_M = 15.0
RUN_LAT_M = 3.0
OLD_BEFORE = "2015"
NOW_YEAR = 2026


@dataclass
class Weights:
    """Chosen by a sweep on Mount Vernon and Fell's Point (qa/worker3-runpick.md, Nov 12, 2026)."""
    pick: float = 3.0
    off: float = 0.25
    new: float = 4.0
    old: float = 40.0
    age: float = 0.1        # per year before NOW_YEAR: the newer of two equally continuous runs wins
    gap: float = 0.3
    lat: float = 3.0
    lat_free_m: float = 1.0
    run: float = 20.0
    date: float = 8.0
    head: float = 1.0
    head_free_deg: float = 20.0


@dataclass
class Cand:
    id: str
    s: float
    off: float              # signed offset from the route (m), + to the left of travel
    x: float
    y: float
    month: str | None = None
    run: str | None = None
    links: set = field(default_factory=set)
    captured: bool = False
    fixed: bool = False
    lat: float | None = None
    lon: float | None = None


class RouteFrame:
    """The route in metric x/y with s, signed offsets and the travel direction."""

    def __init__(self, xy: np.ndarray, to_s=None):
        self.line = LineString(xy)
        self.to_s = to_s or (lambda d: d)

    def place(self, x: float, y: float) -> tuple[float, float, float]:
        """(s, signed offset, along-line distance) for a point."""
        p = Point(x, y)
        d = self.line.project(p)
        a = self.line.interpolate(max(0.0, d - 1.0))
        b = self.line.interpolate(min(self.line.length, d + 1.0))
        q = self.line.interpolate(d)
        cross = (b.x - a.x) * (y - q.y) - (b.y - a.y) * (x - q.x)
        return self.to_s(d), math.copysign(self.line.distance(p), cross), d

    def bearing_at(self, d: float) -> float:
        """Grid bearing of travel (deg, 0 = +y) at along-line distance d."""
        a = self.line.interpolate(max(0.0, d - 5.0))
        b = self.line.interpolate(min(self.line.length, d + 5.0))
        return math.degrees(math.atan2(b.x - a.x, b.y - a.y)) % 360


def angle_diff(a: float, b: float) -> float:
    return abs((a - b + 180) % 360 - 180)


def _gap(ds: float, w: Weights) -> float:
    return 0.0 if ds <= GAP_FREE_M else w.gap * (ds - GAP_FREE_M) ** 2


def same_run(a: Cand, b: Cand) -> bool:
    """One capture run: the same linked same-month chain, or a direct link between two panos of the same
    month. Street View also links neighbours of other capture dates (Map Tiles links, Nov 17, 2026), so a
    link alone is not one run."""
    if a.run is not None and a.run == b.run:
        return True
    return (b.id in a.links or a.id in b.links) and (a.month or "") == (b.month or "")


def step_cost(a: Cand, b: Cand, frame: RouteFrame | None, w: Weights) -> float:
    ds = b.s - a.s
    c = _gap(ds, w) + w.lat * max(0.0, abs(b.off - a.off) - w.lat_free_m)
    if not same_run(a, b):
        c += w.run
    if (a.month or "") != (b.month or ""):
        c += w.date
    if frame is not None and math.hypot(b.x - a.x, b.y - a.y) > 0.5:
        seg = math.degrees(math.atan2(b.x - a.x, b.y - a.y)) % 360
        _, _, d = frame.place((a.x + b.x) / 2, (a.y + b.y) / 2)
        c += w.head * max(0.0, angle_diff(seg, frame.bearing_at(d)) - w.head_free_deg) / 10.0
    return c


def node_cost(c: Cand, w: Weights) -> float:
    k = w.pick + w.off * abs(c.off)
    if not c.captured:
        k += w.new
    if c.month and c.month < OLD_BEFORE:
        k += w.old
    if c.month and c.month[:4].isdigit():
        k += w.age * max(0, NOW_YEAR - int(c.month[:4]))
    return k


def select(cands: list[Cand], frame: RouteFrame | None = None, w: Weights | None = None,
           s_lo: float | None = None, s_hi: float | None = None) -> list[Cand]:
    """The least-cost sequence over cands (any order), entering near s_lo and leaving near s_hi
    (default: the first and last candidate s). Fixed candidates are never skipped."""
    w = w or Weights()
    cs = sorted(cands, key=lambda c: (c.s, c.id))
    if not cs:
        return []
    n = len(cs)
    s_lo = cs[0].s if s_lo is None else s_lo
    s_hi = cs[-1].s if s_hi is None else s_hi
    ss = np.array([c.s for c in cs])
    fixed_s = sorted(c.s for c in cs if c.fixed)
    first_fixed = fixed_s[0] if fixed_s else math.inf
    last_fixed = fixed_s[-1] if fixed_s else -math.inf

    def skips_fixed(s0: float, s1: float) -> bool:
        if not fixed_s:
            return False
        i = np.searchsorted(fixed_s, s0, side="right")
        return i < len(fixed_s) and fixed_s[i] < s1

    cost = np.full(n, math.inf)
    back = np.full(n, -1, dtype=int)
    nc = [node_cost(c, w) for c in cs]
    for j, c in enumerate(cs):
        if c.s <= first_fixed + 1e-9:
            cost[j] = _gap(max(0.0, c.s - s_lo), w) + nc[j]
        lo = np.searchsorted(ss, c.s - MAX_STEP_M, side="left")
        preds = [i for i in range(lo, j) if c.s - cs[i].s >= MIN_STEP_M]
        if not preds:  # a hole in the imagery: bridge it from the nearest few behind
            preds = [i for i in range(j - 1, -1, -1) if c.s - cs[i].s >= MIN_STEP_M][:5]
        for i in preds:
            if not math.isfinite(cost[i]) or skips_fixed(cs[i].s, c.s):
                continue
            v = cost[i] + step_cost(cs[i], c, frame, w) + nc[j]
            if v < cost[j]:
                cost[j], back[j] = v, i
    best, bj = math.inf, -1
    for j, c in enumerate(cs):
        if c.s >= last_fixed - 1e-9 and math.isfinite(cost[j]):
            v = cost[j] + _gap(max(0.0, s_hi - c.s), w)
            if v < best:
                best, bj = v, j
    out = []
    while bj >= 0:
        out.append(cs[bj])
        bj = back[bj]
    return out[::-1]


# --- candidates ---------------------------------------------------------------------------------

def _month_str(v) -> str | None:
    """Normalize a capture date to 'YYYY-MM' (ignores non-string timestamps such as Mapillary epoch ms ints)."""
    if isinstance(v, str) and v:
        return v[:7] or None
    return None


def from_records(records: dict, frame: RouteFrame, to_xy, corridor: float = CORRIDOR_M, runs: dict | None = None,
                 captured=lambda pid: False) -> list[Cand]:
    """Official panos of a pass walk within the corridor. runs: {panoId: passId} (engine/passes.group)."""
    out = []
    for pid, r in records.items():
        if r.get("status") != "OK" or r.get("lat") is None or "Google" not in (r.get("copyright") or ""):
            continue
        x, y = to_xy(r["lon"], r["lat"])
        s, off, _ = frame.place(x, y)
        if abs(off) > corridor:
            continue
        out.append(Cand(id=pid, s=s, off=off, x=x, y=y, month=_month_str(r.get("date")),
                        run=(runs or {}).get(pid), links={ln.get("pano") for ln in r.get("links") or [] if ln.get("pano")},
                        captured=captured(pid), lat=r["lat"], lon=r["lon"]))
    return out


def link_runs(cands: list[Cand]) -> None:
    """Runs from Street View links: a connected chain of linked panos with the same capture month
    (engine/passes.py's pass, computed here over the wider corridor). Panos with no links at all
    keep run None for chain_runs."""
    by = {c.id: c for c in cands}
    parent = {c.id: c.id for c in cands}

    def find(k):
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    linked = set()
    for c in cands:
        for q in c.links:
            if q in by:
                linked.update((c.id, q))
                if by[q].month == c.month:
                    parent[find(c.id)] = find(q)
    for c in cands:
        if c.id in linked:
            c.run = "r-" + find(c.id)


def chain_runs(cands: list[Cand]) -> None:
    """Runs where no links are known: a same-month chain within RUN_GAP_M along s and RUN_LAT_M across."""
    cs = sorted(cands, key=lambda c: c.s)
    parent = {c.id: c.id for c in cs}

    def find(k):
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    for i, a in enumerate(cs):
        for b in cs[i + 1:]:
            if b.s - a.s > RUN_GAP_M:
                break
            if a.month == b.month and abs(b.off - a.off) <= RUN_LAT_M:
                parent[find(a.id)] = find(b.id)
    for c in cs:
        if c.run is None:
            c.run = "c-" + find(c.id)


# --- measures (the manager's, applied to old and new alike) -------------------------------------

def measures(picks: list[Cand], frame: RouteFrame, forward=None) -> dict:
    """lateral: each pick's distance from the line through the picks two before and two after (the
    manager's measure; it also counts the route's own corners); excess: that distance less the route's
    own bend over the same picks (a weave, not a corner);
    heading: the travel direction (bearing from the pick before to the pick after) against the
    route's forward heading at the pick (what the clip anchors face); dates; gaps."""
    lat, excess, head = [], [], []

    def dev(a, b, p):
        L = math.hypot(b[0] - a[0], b[1] - a[1])
        return abs((b[0] - a[0]) * (a[1] - p[1]) - (a[0] - p[0]) * (b[1] - a[1])) / L if L > 0.5 else None

    along = [frame.place(p.x, p.y)[2] for p in picks]
    on = [frame.line.interpolate(d) for d in along]
    for k in range(len(picks)):
        if 2 <= k < len(picks) - 2:
            a, b, p = picks[k - 2], picks[k + 2], picks[k]
            v = dev((a.x, a.y), (b.x, b.y), (p.x, p.y))
            if v is not None:
                lat.append(v)
                # The route's own bend over the same stretch: a corner is not a weave.
                r = dev((on[k - 2].x, on[k - 2].y), (on[k + 2].x, on[k + 2].y), (on[k].x, on[k].y)) or 0.0
                excess.append(max(0.0, v - r))
        if 1 <= k < len(picks) - 1:
            a, b = picks[k - 1], picks[k + 1]
            if math.hypot(b.x - a.x, b.y - a.y) > 0.5:
                seg = math.degrees(math.atan2(b.x - a.x, b.y - a.y)) % 360
                _, _, d = frame.place(picks[k].x, picks[k].y)
                head.append(angle_diff(seg, frame.bearing_at(d)))
    months = [p.month or "" for p in picks]
    years = [int(m[:4]) for m in months if m[:4].isdigit()]
    gaps = [math.hypot(b.x - a.x, b.y - a.y) for a, b in zip(picks, picks[1:])]
    sgaps = [b.s - a.s for a, b in zip(picks, picks[1:])]
    return {"panos": len(picks),
            "lateralOver2m": sum(v > 2 for v in lat), "lateralOver4m": sum(v > 4 for v in lat),
            "lateralMaxM": round(max(lat), 1) if lat else 0.0,
            "excessOver2m": sum(v > 2 for v in excess), "excessOver4m": sum(v > 4 for v in excess),
            "dateChanges": sum(a != b for a, b in zip(months, months[1:])), "dates": len(set(months)),
            "headingOver20": sum(v > 20 for v in head),
            "maxGapM": round(max(gaps), 1) if gaps else 0.0, "maxSGapM": round(max(sgaps), 1) if sgaps else 0.0,
            "pre2015": sum(y < 2015 for y in years), "medianYear": statistics.median(years) if years else None,
            "runChanges": sum(not same_run(a, b) for a, b in zip(picks, picks[1:]))}


PROBE_OFFSETS = (-16, -12, -8, -4, 0, 4, 8, 12, 16)
PROBE_STEP_M = 5.0
PROBE_RADIUS = 5
CENTRE_RADIUS = 8      # the centre probe looks a little wider: it decides where the fan is needed
FAN_WINDOW = 3         # stations either side (15 m) that a station's fan decision looks at
FAN_SPREAD_M = 3.0     # centre answers this far apart across the route: more than one run
FAN_OFF_M = 6.0        # a centre answer this far out: a nearer run may be hiding
PROBE_WORKERS = 12


def _station(frame: RouteFrame, d: float):
    L = frame.line.length
    a = frame.line.interpolate(max(0.0, d - 1.0))
    b = frame.line.interpolate(min(L, d + 1.0))
    q = frame.line.interpolate(d)
    norm = math.hypot(b.x - a.x, b.y - a.y) or 1.0
    return q.x, q.y, -(b.y - a.y) / norm, (b.x - a.x) / norm  # point, unit normal to the left of travel


def _official(r: dict) -> bool:
    return r.get("status") == "OK" and "Google" in (r.get("copyright") or "") and bool(r.get("pano_id"))


def probe_records(frame: RouteFrame, to_lonlat, to_xy, meta, workers: int = PROBE_WORKERS) -> tuple[dict, int, dict]:
    """Official panos found by the free metadata endpoint (meta(lat, lon, radius) -> its answer; for
    parallel use engine/imagery.sv_meta_fast, which shares _sv_meta's disk cache). Two passes, each
    run on `workers` threads:

    1. a centre probe every PROBE_STEP_M (radius CENTRE_RADIUS);
    2. the lateral fan (PROBE_OFFSETS, radius PROBE_RADIUS) only at stations whose window of centre
       answers (FAN_WINDOW either side) shows a gap, more than one capture month, answers more than
       FAN_SPREAD_M apart across the route, or an answer more than FAN_OFF_M out. Where one run is
       the nearest throughout, the nearest-pano rule cannot weave and the fan adds nothing.

    Positions and dates only (no links): runs then come from chain_runs.
    Returns (records, probes, info)."""
    from concurrent.futures import ThreadPoolExecutor

    L = frame.line.length
    stations = [_station(frame, k * PROBE_STEP_M) for k in range(int(L // PROBE_STEP_M) + 1)]

    def ask(job):
        x, y, radius = job
        lon, lat = to_lonlat(x, y)
        return meta(float(lat), float(lon), radius)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        centre = list(ex.map(ask, [(x, y, CENTRE_RADIUS) for x, y, _, _ in stations]))
        info_c = []
        for r in centre:
            if _official(r):
                loc = r.get("location") or {}
                lon, lat = loc.get("lng"), loc.get("lat")
                info_c.append((r["pano_id"], (r.get("date") or "")[:7], lat, lon))
            else:
                info_c.append(None)
        offs = []
        for c in info_c:
            if c is None or c[2] is None:
                offs.append(None)
                continue
            px, py = to_xy(c[3], c[2])
            offs.append(frame.place(float(px), float(py))[1])
        fan = []
        for k in range(len(stations)):
            lo, hi = max(0, k - FAN_WINDOW), min(len(stations), k + FAN_WINDOW + 1)
            win = [(info_c[i], offs[i]) for i in range(lo, hi)]
            if any(c is None for c, _ in win) or len({c[1] for c, _ in win}) > 1 \
                    or max(o for _, o in win) - min(o for _, o in win) > FAN_SPREAD_M or any(abs(o) > FAN_OFF_M for _, o in win):
                fan.append(k)
        jobs = [(stations[k][0] + stations[k][2] * off, stations[k][1] + stations[k][3] * off, PROBE_RADIUS)
                for k in fan for off in PROBE_OFFSETS if off]
        fanned = list(ex.map(ask, jobs))
    recs: dict = {}
    for r in centre + fanned:
        if _official(r):
            loc = r.get("location") or {}
            recs.setdefault(r["pano_id"], {"status": "OK", "panoId": r["pano_id"], "lat": loc.get("lat"),
                                           "lon": loc.get("lng"), "date": r.get("date"),
                                           "copyright": r.get("copyright"), "links": []})
    n = len(stations) + len(jobs)
    return recs, n, {"stations": len(stations), "fanned": len(fan), "centreProbes": len(stations),
                     "fanProbes": len(jobs), "workers": workers}


def candidates(records: dict, frame: RouteFrame, to_xy, extra: list[dict], fixed: set, captured) -> list[Cand]:
    """Candidates from metadata records plus `extra` picks the records lack ({id, lat, lon, month}),
    runs from links, then from same-month chains, then one run per lone pano."""
    cands = from_records(records, frame, to_xy, CORRIDOR_M, captured=captured)
    have = {c.id for c in cands}
    for e in extra:
        if e["id"] in have or e.get("lat") is None:
            continue
        x, y = to_xy(e["lon"], e["lat"])
        s, off, _ = frame.place(x, y)
        r = records.get(e["id"]) or {}
        cands.append(Cand(id=e["id"], s=s, off=off, x=x, y=y, month=_month_str(e.get("month")),
                          links={ln.get("pano") for ln in r.get("links") or [] if ln.get("pano")},
                          captured=captured(e["id"]), lat=e["lat"], lon=e["lon"]))
        have.add(e["id"])
    link_runs(cands)
    chain_runs([c for c in cands if c.run is None])
    for c in cands:
        c.fixed = c.id in fixed
        if c.run is None:
            c.run = "x-" + c.id
    return cands
