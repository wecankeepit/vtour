"""The route through the chosen stops that reaches each place itself, or as near as a router can get.

the owner (2026-11-19): the tour route, its stops and their videos must correspond 1-to-1 with the real world; a
stop off the first A-to-B route is navigated to, "or as close to stop C as Google Maps or an equivalent can get".

Per stop, in visiting order:
  1. route in the tour's mode from where the tour is (A, or the previous stop's road point) to the place. The
     router snaps the place to its nearest road; the leg ends there (the road point).
  2. if the road point is more than REACH_M from the place, a spur on foot from the road point to the place,
     walked out and back the same way (a Ride only: on a Walk the mode is already on foot);
  3. if the foot route also ends more than REACH_M short, the tour stands at its end and records the rest as a
     straight-line distance (approach "short").
The line carries each spur (path.details.spur, GraphHopper's detail shape: [from index, to index, stop id] over the
out-and-back points). Free routers only: GraphHopper locally where it covers, else OSRM's public foot and car
profiles (engine/tourroute.route); never Google.

The road point is one a car can stop on (2026-11-25): with the real router, a place whose nearest road is a motorway
(Heritage Square Museum beside the Arroyo Seco Parkway) is driven to the nearest stoppable road instead
(engine/tourroute.stop_road_point), the stop's road and the road avoided recorded on it.
"""
from __future__ import annotations

import os

from . import timeline as TL
from .geo import haversine_m

REACH_M = 25.0           # a stop closer than this to its standing point is reached
# The owner, 2026-11-30: no foot spurs. The route stays on roads and reaches each stop at the point nearest it that the
# router gives; a site off the road is the DRONE's to visit (engine/timeline.py excursions: out, a stop view centred on
# the site, back). JE_FOOT_SPURS=1 (or build(spurs=True)) brings the old walk-out-and-back back; published tours keep the
# spurs they were built with, in their data.
FOOT_SPURS = os.environ.get("JE_FOOT_SPURS") == "1"
FOOT_MPS = 1.3           # walking pace for a spur's time
GAIN_M = 5.0             # a spur must bring the tour at least this much closer, or it is not walked
SWAP_GAIN = 0.15         # a swap of two neighbouring stops is taken when it is this much shorter (and SWAP_MIN_M)
REORDER_GAIN = 0.05      # a multi-stop reordering is taken when it saves at least this share (and SWAP_MIN_M)
SWAP_MIN_M = 200.0
DETOUR_SHARE, DETOUR_MAX_M = 0.30, 5000.0   # a stop adding more than min(30% of the route, 5 km) is flagged


def detour_limit(direct_m: float) -> float:
    return min(DETOUR_SHARE * float(direct_m or 0), DETOUR_MAX_M)


def km(m: float) -> str:
    if m >= 1000:
        return f"{m / 1000:.1f} km"
    return f"{round(m / 10) * 10:.0f} m" if m >= 100 else f"{round(m):.0f} m"


def _pt(c) -> dict:
    return {"lat": float(c[1]), "lon": float(c[0])}


def _d(a: dict, b: dict) -> float:
    return haversine_m(a["lat"], a["lon"], b["lat"], b["lon"])


def _path_len(seq: list[int], dist: list[list[float]], end_i: int) -> float:
    if not seq:
        return dist[0][end_i]
    total = dist[0][seq[0]] + dist[seq[-1]][end_i]
    for a, b in zip(seq, seq[1:]):
        total += dist[a][b]
    return total


def _improve_order(seq: list[int], dist: list[list[float]], end_i: int) -> list[int]:
    """Local search (2-opt segment reversals + or-opt single-stop relocations) with fixed endpoints 0 and end_i."""
    cur = list(seq)
    n = len(cur)
    if n <= 1:
        return cur
    improved = True
    while improved:
        improved = False
        # 2-opt: reverse sub-segment cur[i..j] whenever it strictly shortens the A->...->B path.
        for i in range(n - 1):
            prev_i = 0 if i == 0 else cur[i - 1]
            for j in range(i + 1, n):
                next_j = end_i if j == n - 1 else cur[j + 1]
                before = dist[prev_i][cur[i]] + dist[cur[j]][next_j]
                after = dist[prev_i][cur[j]] + dist[cur[i]][next_j]
                if after + 1e-6 < before:
                    cur[i:j + 1] = reversed(cur[i:j + 1])
                    improved = True
        # Or-opt (single-stop relocate): move cur[i] to a shorter slot between A and B.
        for i in range(n):
            node = cur[i]
            prev_i = 0 if i == 0 else cur[i - 1]
            next_i = end_i if i == n - 1 else cur[i + 1]
            rem_gain = dist[prev_i][node] + dist[node][next_i] - dist[prev_i][next_i]
            rest = cur[:i] + cur[i + 1:]
            best_pos, best_delta = None, -1e-6
            for pos in range(n):
                if pos == i:
                    continue
                a = 0 if pos == 0 else rest[pos - 1]
                b = end_i if pos == len(rest) else rest[pos]
                ins_cost = dist[a][node] + dist[node][b] - dist[a][b]
                delta = ins_cost - rem_gain
                if delta < best_delta:
                    best_delta, best_pos = delta, pos
            if best_pos is not None:
                rest.insert(best_pos, node)
                cur = rest
                improved = True
                break
    return cur


def _nearest_neighbor(n: int, dist: list[list[float]]) -> list[int]:
    unvisited = set(range(1, n + 1))
    cur, out = 0, []
    while unvisited:
        nxt = min(unvisited, key=lambda u: (dist[cur][u], u))
        out.append(nxt)
        unvisited.remove(nxt)
        cur = nxt
    return out


def _cheapest_insertion(n: int, dist: list[list[float]], end_i: int) -> list[int]:
    path = [0, end_i]
    unvisited = list(range(1, n + 1))
    while unvisited:
        best = None
        for u in unvisited:
            for pos in range(1, len(path)):
                a, b = path[pos - 1], path[pos]
                delta = dist[a][u] + dist[u][b] - dist[a][b]
                if best is None or delta < best[0]:
                    best = (delta, pos, u)
        _, pos, u = best
        path.insert(pos, u)
        unvisited.remove(u)
    return path[1:-1]


def _adjacent_swaps(base: list[dict], best_idx: list[int]) -> list[str] | None:
    """If best_idx differs from [1..n] solely by disjoint adjacent pair swaps, describe them; else None."""
    n = len(base)
    i, swaps = 0, []
    while i < n:
        if best_idx[i] == i + 1:
            i += 1
        elif i + 1 < n and best_idx[i] == i + 2 and best_idx[i + 1] == i + 1:
            b, c = base[i], base[i + 1]
            swaps.append(f"{c.get('title') or c.get('id')} before {b.get('title') or b.get('id')}")
            i += 2
        else:
            return None
    return swaps


def order(frm: dict, to: dict, stops: list[dict]) -> tuple[list[dict], str]:
    """Order custom stops between frm and to: starts from route order (`s`), compares against 2-opt/or-opt A->B
    orderings (seeded from s-order, nearest-neighbor, and cheapest-insertion), and adopts the shorter order when it
    saves at least SWAP_MIN_M and REORDER_GAIN (or SWAP_GAIN for a 2-stop swap). Area-first alternatives taken
    unchanged bypass this via keep_order=True."""
    base = sorted(stops, key=lambda s: float(s.get("s") or 0))
    n = len(base)
    if n <= 1:
        return base, "in order along the first route"
    nodes = [frm] + base + [to]
    end_i = n + 1
    dist = [[0.0] * (n + 2) for _ in range(n + 2)]
    for i in range(n + 2):
        for j in range(i + 1, n + 2):
            d = _d(nodes[i], nodes[j])
            dist[i][j] = dist[j][i] = d

    base_idx = list(range(1, n + 1))
    base_len = _path_len(base_idx, dist, end_i)
    candidates = [
        base_idx,
        _improve_order(base_idx, dist, end_i),
        _improve_order(_nearest_neighbor(n, dist), dist, end_i),
        _improve_order(_cheapest_insertion(n, dist, end_i), dist, end_i),
    ]
    best_idx = min(candidates, key=lambda s: _path_len(s, dist, end_i))
    best_len = _path_len(best_idx, dist, end_i)
    saved = base_len - best_len
    min_gain = SWAP_GAIN if n == 2 else REORDER_GAIN
    if best_idx == base_idx or saved <= max(SWAP_MIN_M, min_gain * base_len):
        return base, "in order along the first route"
    swaps = _adjacent_swaps(base, best_idx)
    if swaps:
        note = "in order along the first route, except " + "; ".join(swaps) + " (clearly shorter)"
    else:
        note = f"reordered for a shorter route (saves ~{km(saved)} straight-line vs route order)"
    return [base[i - 1] for i in best_idx], note


class Line:
    """The route being built: coordinates, GraphHopper-style details with their indices kept, length and time."""

    def __init__(self):
        self.coords: list[list[float]] = []
        self.details: dict[str, list] = {}
        self.distance = self.time = 0.0
        self.engines: list[str] = []

    def add(self, path: dict, engine: str | None = None) -> None:
        cs = [list(c) for c in path["points"]["coordinates"]]
        if not cs:
            return
        skip = 1 if self.coords and haversine_m(self.coords[-1][1], self.coords[-1][0], cs[0][1], cs[0][0]) < 0.5 else 0
        off = len(self.coords) - skip
        for k, ranges in (path.get("details") or {}).items():
            self.details.setdefault(k, []).extend([[a + off, b + off, v] for a, b, v in ranges])
        self.coords.extend(cs[skip:])
        self.distance += float(path.get("distance") or 0)
        self.time += float(path.get("time") or 0)
        if engine and engine not in self.engines:
            self.engines.append(engine)

    def spur(self, foot: dict, stop_id: str) -> None:
        """The foot route out and back, flagged over both ways."""
        cs = [list(c) for c in foot["points"]["coordinates"]]
        i0 = len(self.coords) - 1
        out = cs[1:] if self.coords and haversine_m(self.coords[-1][1], self.coords[-1][0], cs[0][1], cs[0][0]) < 0.5 else cs
        self.coords.extend(out)
        self.coords.extend(list(reversed(cs[:-1])))
        self.details.setdefault("spur", []).append([i0, len(self.coords) - 1, stop_id])
        m = float(foot.get("distance") or 0)
        self.distance += 2 * m
        self.time += 2 * m / FOOT_MPS * 1000

    def path(self) -> dict:
        cs = self.coords
        if any(len(c) < 3 for c in cs):  # a 2-d leg among 3-d ones: all 2-d, tourroute.fill_elevation fills them
            cs = [c[:2] for c in cs]
        return {"distance": round(self.distance, 1), "time": round(self.time), "points": {"coordinates": cs},
                "details": self.details}


def build(frm: dict, to: dict, stops: list[dict], mode: str, router=None, direct_m: float | None = None,
          keep_order: bool = False, snap=None, spurs: bool | None = None) -> dict:
    """{path, engine, stops: [{id, standLat, standLon, reachM, approach, spurM, addedM, adds?}], order, orderNote,
    directM, addedM}. router(points, mode) -> (path, engine) (default tourroute.route). direct_m: the first
    A-to-B route's length (else routed). A ticked stop is never dropped; one over the detour limit is flagged.
    spurs (default FOOT_SPURS, off): walk a foot spur out and back to a place the road ends short of. Off, the stop
    stands where the road gets nearest (approach "road" within REACH_M of the place, else "site": reachM is the straight
    line from there to the place, which the drone flies; siteM and excursionS say how far and how much film that adds,
    and `adds` warns past timeline.EXCURSION_WARN_M)."""
    use_spurs = FOOT_SPURS if spurs is None else spurs
    if router is None:
        from .tourroute import route as router
        if snap is None:  # the real router: the real road-point check too (a router handed in brings its own, or none)
            from .tourroute import stop_road_point as snap
    # keep_order: the stops in the order given (engine/seedroute's chosen order), no swaps
    seq, note = (list(stops), "in the order given") if keep_order else order(frm, to, stops)
    line = Line()
    cur = {"lat": frm["lat"], "lon": frm["lon"]}
    road_pts, info, legs = [cur], [], []
    for st in seq:
        place = {"lat": float(st["lat"]), "lon": float(st["lon"])}
        # A road a car can stop on (tourroute.stop_road_point): when the place's nearest road is a motorway, the leg
        # ends at the nearest stoppable road instead, and the foot spur (if any) starts there.
        try:
            rp = snap(place, mode) if snap else None
        except Exception:  # noqa: BLE001 — the check failed: the router's own snap, as before
            rp = None
        leg, eng = router([cur, {"lat": rp["lat"], "lon": rp["lon"]} if rp else place], mode)
        line.add(leg, eng)
        legs.append(float(leg.get("distance") or 0))
        e = _pt(line.coords[-1])
        reach, stand, approach, spur_m = _d(e, place), e, "road", 0.0
        if reach > REACH_M and not use_spurs:
            approach = "site"   # the road ends here; the drone visits the place (timeline.py excursions)
        elif reach > REACH_M:
            approach = "short"
            if mode != "walk":
                try:
                    foot, feng = router([e, place], "walk")
                except Exception:  # noqa: BLE001 — no foot route: the tour stands at the road
                    foot = None
                if foot and foot["points"]["coordinates"]:
                    f = _pt(foot["points"]["coordinates"][-1])
                    if _d(f, place) < reach - GAIN_M and float(foot.get("distance") or 0) > 0:
                        line.spur(foot, st["id"])
                        if feng and feng not in line.engines:
                            line.engines.append(feng)
                        spur_m, stand, reach = float(foot["distance"]), f, _d(f, place)
                        approach = "spur" if reach <= REACH_M else "short"
        info.append({"id": st["id"], "standLat": round(stand["lat"], 7), "standLon": round(stand["lon"], 7),
                     "reachM": round(reach, 1), "approach": approach, "spurM": round(spur_m, 1),
                     **({"siteM": round(reach, 1), "excursionS": round(TL.excursion_added_s(reach), 1)}
                        if approach == "site" else {}),
                     **({"road": rp["road"], "avoided": rp["avoided"]} if rp else {})})
        cur = e  # the spur came back to the road point
        road_pts.append(e)
    last, eng = router([cur, {"lat": to["lat"], "lon": to["lon"]}], mode)
    line.add(last, eng)
    legs.append(float(last.get("distance") or 0))
    road_pts.append(_pt(line.coords[-1]))
    if direct_m is None:
        direct_m = float(router([frm, to], mode)[0]["distance"])
    path = line.path()
    # What each stop adds: its two legs and its spur, less the leg that would join its neighbours without it.
    for k, st in enumerate(info):
        try:
            skip = float(router([road_pts[k], road_pts[k + 2]], mode)[0]["distance"])
        except Exception:  # noqa: BLE001 — unknown: the stop is not flagged
            continue
        st["addedM"] = round(max(0.0, legs[k] + legs[k + 1] + 2 * st["spurM"] - skip), 1)
        notes = []
        if st["addedM"] > detour_limit(direct_m):
            notes.append(f"adds {km(st['addedM'])}")
        if st.get("siteM", 0) > TL.EXCURSION_WARN_M:
            notes.append(f"the site is {km(st['siteM'])} from the road: the drone flies there and back, adding "
                         f"{TL.film_time(st['excursionS'])} of film")
        if notes:
            st["adds"] = "; ".join(notes)
    return {"path": path, "engine": " + ".join(line.engines), "stops": info, "order": [s["id"] for s in seq],
            "orderNote": note, "directM": round(float(direct_m), 1),
            "addedM": round(max(0.0, path["distance"] - float(direct_m)), 1)}


def where(st: dict) -> str:
    """The honest line for a built stop."""
    a, reach, spur = st.get("approach"), float(st.get("reachM") or 0), float(st.get("spurM") or 0)
    if a == "site":
        if reach > TL.EXCURSION_MIN_M:
            return f"the site is {km(reach)} off the road: the drone flies there and back"
        return f"the site is {km(reach)} off the road, in view from it"
    if a == "spur":
        return f"a {km(spur)} walk from the road, included"
    if a == "short":
        walk = f" after a {km(spur)} walk" if spur else ""
        return f"the tour stops {km(reach)} short{walk}: no path closer"
    return "on the route"
