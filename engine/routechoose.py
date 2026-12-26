"""The live route chooser (2026-11-25): what the wizard offers a requester once area-first replaces the corridor
method (the owner, 2026-11-25: area-first "yes"; the stop count is a "target the route must hit"). The runner calls
choose_route(); engine/seedroute stays the dry run's comparison bench and lends its exact search.

Offered, each with EXACTLY N stops (N: plan.stopsWanted when the prompt implies a count, as a dinner implies one, else
the request's stopCount, else 7), found by one exact search (seedroute.choose with exact=N):
  "interesting"  Most interesting (the default), up to 1.4x the direct drive
  "balanced"     Balanced, up to 1.2x
  "direct"       Most direct, up to 1.05x
When N stops do not fit an alternative's budget it is not cut short silently: the route with N stops is shown at the
smallest budget that fits (seedroute.min_drive_exact), with a note ("7 stops need 1.53x; shown at that"), up to
MAX_STRETCH (2.0x); beyond that, the largest count that fits the alternative's own budget, with a note saying how many
and why. One more choice, "fewer" (Fewer, better stops), the free-count route at 1.4 (at most N), is offered when it
differs from all three. "mayPassB" (no end rule) is a diagnostic only, never offered.

The ends: a stop lies between A and B along the straight A-to-B line, or past B with a drive on to B of at most
NEAR_END_S, or behind A with a drive from A of at most NEAR_END_S (it may then be the first stop although not nearer B
by road than A). This replaces both the old 2% line tolerance and the start tolerance. Each stop after the first is
nearer B by road than the one before.

Value of a stop: its score times its grade's weight (seedroute.GRADE_W; an ungraded place at the file's noGradeValue,
else seedroute.NO_GRADE_W), times its position weight when the plan says where in the trip the stops belong
(plan.position "start" | "middle" | "end"; a dinner is "end"): f is the stop's place along the drive, 1 - (its drive to
B / A's drive to B), clamped to 0..1, and the weight is POSITION_FLOOR + (1 - POSITION_FLOOR) x g(f), g(f) = f for
"end", 1 - f for "start", 1 - |2f - 1| for "middle". At the wrong end a stop keeps POSITION_FLOOR (70%) of its value,
so equal evidence goes to the stop in the right place and much better evidence still wins. Same kinds diminish as in
seedroute (DECAY, PER_KIND).

Pool: seedroute's rule (the POOL best places by value, from the graded alone when there are at least POOL of them),
lines (roads, rails) never, places over MAX_SNAP_M from any road dropped (offRoad), a stop the line reaches by a foot
spur over MAX_SPUR_M dropped (longWalk) and the alternatives searched again.

In a request (docs/VTOUR-GENERATE.md, "Area-first stop candidates in the request", contract version 1), worker3's
stage calls choose_for_request(doc, router, table) in-process: the request's data in, no file read or written; its
"request" part ({alternatives, defaultKey}, the contract's keys only) goes into the request document and the whole
output into the bucket as routes.json. The wizard and Go order ticked stops by s (metres along the DIRECT route);
where that order differs from the drive order an alternative was costed in, the alternative says so (sOrderDiffers).

Time: TIME_LIMIT_S for the whole call. The one OSRM table request gets what is left of it; refused or failing, the
times come from straight lines (seedroute.matrix_estimate, or a fixed speed) and the note says so. The exact search
stops at the deadline with the best found so far (said in the note); lines left unbuilt when time runs out are said.
"""
from __future__ import annotations

import argparse
import json
import math
import time
from pathlib import Path

from . import seedroute as SR
from .geo import haversine_m

VERSION = "choose-1"
TIME_LIMIT_S = 120.0
NEAR_END_S = 240.0        # the manager's choice (2026-11-25); the owner did not rule on the number
MAX_STRETCH = 2.0          # an alternative's budget may grow to this to hit N stops, no further
POSITION_FLOOR = 0.7       # plan.position: a stop at the wrong end keeps this share of its value
DEFAULT_STOPS = 7          # the wizard's count when the request names none
FALLBACK_MPS = {"ride": 13.9, "walk": 1.4}   # straight-line speeds when even the direct route cannot be asked
OFFERED = (("interesting", 1.4), ("balanced", 1.2), ("direct", 1.05))
LABELS = {
    "interesting": "Most interesting",
    "balanced": "Balanced",
    "direct": "Most direct",
    "fewer": "Fewer, better stops",
    "mayPassB": "Most interesting, may pass B (diagnostic, not offered)",
}
_ENDS = (f"every stop between A and B along the straight A-to-B line, or at most {NEAR_END_S / 60:g} min's drive past B "
         f"or behind A")


def rule_line(key: str, budget: float, n: int) -> str:
    if key == "fewer":
        return (f"Up to {budget:g}x the direct drive and at most {n} stops, the most interesting set; each stop nearer B "
                f"by road than the one before; {_ENDS}.")
    if key == "mayPassB":
        return f"Up to {budget:g}x the direct drive, at most {n} stops; stops may lie anywhere past B or behind A."
    return (f"Exactly {n} stops, up to {budget:g}x the direct drive (stretched up to {MAX_STRETCH:g}x if {n} stops need "
            f"more); each stop nearer B by road than the one before; {_ENDS}.")


def stop_target(stop_count, plan: dict | None) -> tuple[int, str]:
    """N and where it came from: plan.stopsWanted (a count the prompt implies), else the request's stopCount, else 7."""
    w = (plan or {}).get("stopsWanted")
    for v, how in ((w, "plan.stopsWanted (the prompt implies it)"), (stop_count, "the request's stopCount")):
        try:
            if v is not None and int(v) >= 1:
                return int(v), how
        except (TypeError, ValueError):
            pass
    return DEFAULT_STOPS, f"default ({DEFAULT_STOPS})"


def position_weight(f: float, position: str | None) -> float:
    """The plan.position multiplier for a stop at f (0 at A, 1 at B along the drive)."""
    f = max(0.0, min(1.0, f))
    g = {"end": f, "start": 1.0 - f, "middle": 1.0 - abs(2.0 * f - 1.0)}.get(position or "")
    return 1.0 if g is None else POSITION_FLOOR + (1.0 - POSITION_FLOOR) * g


def base_value(c: dict, no_grade: float) -> float:
    """score x the grade's weight; an ungraded place at no_grade."""
    w = SR.grade_weight(c.get("grade")) if SR.graded(c) else no_grade
    return float(c.get("score") or 0.0) * w


def ends_ok(c: dict, A: dict, B: dict, T, a: int, b: int, near_s: float = NEAR_END_S) -> bool:
    al = SR.along(c, A, B)
    if 0.0 <= al <= 1.0:
        return True
    return (T[c["i"]][b] if al > 1.0 else T[a][c["i"]]) <= near_s


def _no_grade(doc_value) -> tuple[float, str]:
    try:
        if doc_value is not None and 0.0 < float(doc_value) < 1.0:
            return float(doc_value), "the candidates' noGradeValue"
    except (TypeError, ValueError):
        pass
    return SR.NO_GRADE_W, "default (seedroute.NO_GRADE_W)"


def choose_route(candidates, mode: str = "ride", stop_count: int | None = None, A: dict | None = None,
                 B: dict | None = None, *, plan: dict | None = None, no_grade_value: float | None = None,
                 router=None, table=None, line: bool = True, time_limit_s: float = TIME_LIMIT_S,
                 pool_n: int = SR.POOL, log=print, s_by_id: dict | None = None) -> dict:
    """The alternatives for one request. candidates: a candidates.json path, its parsed document, or the list of
    candidate places ({id, name, lat, lon, kind, score, grade, why, ...}); A and B {lat, lon} (from the document when
    not given). router(points, mode) -> (path, engine) and table(points, mode[, timeout]) -> {durations, distances,
    source, snapM} are seedroute's (OSRM, cached) unless handed in."""
    t0 = time.monotonic()
    deadline = t0 + time_limit_s
    notes: list[str] = []
    doc = {}
    if isinstance(candidates, (str, Path)):
        doc = json.loads(Path(candidates).read_text(encoding="utf-8"))
    elif isinstance(candidates, dict):
        doc = candidates
    cands_in = doc.get("candidates") if doc else candidates
    plan = plan if plan is not None else (doc.get("plan") or {})
    mode = mode or doc.get("mode") or "ride"
    A = A or {"lat": float(doc["from"]["lat"]), "lon": float(doc["from"]["lon"])}
    B = B or {"lat": float(doc["to"]["lat"]), "lon": float(doc["to"]["lon"])}
    A = {"lat": float(A["lat"]), "lon": float(A["lon"])}
    B = {"lat": float(B["lat"]), "lon": float(B["lon"])}
    n_want, n_from = stop_target(stop_count if stop_count is not None else doc.get("stopCount"), plan)
    no_grade, no_grade_from = _no_grade(no_grade_value if no_grade_value is not None else doc.get("noGradeValue"))
    position = plan.get("position") if plan.get("position") in ("start", "middle", "end") else None

    cands = [dict(c, lat=float(c["lat"]), lon=float(c["lon"])) for c in cands_in or []
             if c.get("lat") is not None and c.get("lon") is not None]
    lines_dropped = [{"id": c.get("id"), "name": c.get("name"), "kind": c.get("kind")} for c in cands if not SR.is_place(c)]
    places = [c for c in cands if SR.is_place(c)]
    with_grade = [c for c in places if SR.graded(c)]
    src = with_grade if len(with_grade) >= pool_n else places
    pool = sorted(src, key=lambda c: -base_value(c, no_grade))[:pool_n]
    pool_how = (f"graded only ({len(with_grade)} graded places)" if src is with_grade else
                f"all places ({len(with_grade)} graded, under {pool_n}: ungraded ones at {no_grade:g})")

    # --- road times: one table request, or straight lines
    pts = [A, B] + [{"lat": c["lat"], "lon": c["lon"]} for c in pool]
    table = table or SR.osrm_table
    mx = None
    try:
        remaining = max(5.0, deadline - time.monotonic() - 10.0)
        try:
            mx = table(pts, mode, timeout=remaining)
        except TypeError:  # a table without the timeout argument (tests)
            mx = table(pts, mode)
    except Exception as e:  # noqa: BLE001 — refused, unreachable or too slow: estimate instead
        notes.append(f"road times estimated from straight lines: the table request failed ({type(e).__name__}: "
                     f"{str(e)[:120]})")
        direct_s = None
        try:
            r_ = router or (lambda p, m: (__import__("engine.tourroute", fromlist=["osrm"]).osrm(p, m), "OSRM"))
            path, _ = r_([A, B], mode)
            direct_s = float(path["time"]) / 1000.0
        except Exception:  # noqa: BLE001
            pass
        straight = haversine_m(A["lat"], A["lon"], B["lat"], B["lon"])
        if direct_s is None:
            direct_s = straight / FALLBACK_MPS.get(mode, 13.9)
            notes.append(f"the direct route could not be asked either: {FALLBACK_MPS.get(mode, 13.9):g} m/s assumed")
        mx = SR.matrix_estimate(pts, direct_s, straight)
    T = SR.fix_matrix(mx["durations"])
    Dm = SR.fix_matrix(mx["distances"]) if mx.get("distances") else None
    a, b = 0, 1
    for k, c in enumerate(pool):
        c["i"] = 2 + k
    snap = mx.get("snapM") or []
    off_road = [c for c in pool if mode == "ride" and len(snap) > c["i"] and snap[c["i"]] > SR.MAX_SNAP_M]
    pool = [c for c in pool if c not in off_road]
    direct_s = T[a][b]
    direct_m = Dm[a][b] if Dm else None
    spacing = max(SR.SPACING_MIN_M, SR.SPACING_SHARE * haversine_m(A["lat"], A["lon"], B["lat"], B["lon"]))

    # --- values: grade, the file's ungraded weight, position
    def frac(c):
        return 1.0 - T[c["i"]][b] / direct_s if direct_s else 0.0
    pos_w = {c["i"]: position_weight(frac(c), position) for c in pool}
    values = {c["i"]: round(base_value(c, no_grade) * pos_w[c["i"]], 6) for c in pool}
    allowed = [c for c in pool if ends_ok(c, A, B, T, a, b)]
    past_ends = [{"id": c.get("id"), "name": c.get("name"), "along": round(SR.along(c, A, B), 3)}
                 for c in pool if c not in allowed]
    start_ok = {c["i"] for c in allowed if T[a][c["i"]] <= NEAR_END_S}

    long_walk: dict = {}
    build = SR.line_builder(A, B, mode, router, log, direct_m) if line else None
    timed_out = [False]

    def search(pool_k, budget, **kw):
        r = SR.choose(pool_k, T, a, b, budget * direct_s, kw.pop("max_stops", n_want), spacing, start_ok=start_ok,
                      values=values, deadline=deadline, **kw)
        if r.get("timedOut"):
            timed_out[0] = True
        return r

    def make(key, budget, r, extra=None):
        idx = [a] + [c["i"] for c in r["stops"]] + [b]
        stops = []
        for k, c in enumerate(r["stops"]):
            p, n = idx[k], idx[k + 2]
            stops.append({"id": c.get("id"), "name": c.get("name"), "title": c.get("name"), "lat": c["lat"], "lon": c["lon"],
                          "kind": c.get("kind"),
                          "grade": c.get("grade"), "score": c.get("score"), "why": c.get("why"),
                          "interest": round(base_value(c, no_grade), 4), "positionWeight": round(pos_w[c["i"]], 3),
                          "addedS": round(max(0.0, T[p][c["i"]] + T[c["i"]][n] - T[p][n]), 1),
                          "toBS": round(T[c["i"]][b], 1), "along": round(SR.along(c, A, B), 3),
                          **({"ungraded": True} if not SR.graded(c) else {})})
        drive_m = sum(Dm[x][y] for x, y in zip(idx, idx[1:])) if Dm else None
        return {"key": key, "label": LABELS[key], "rule": rule_line(key, budget, n_want), "budget": budget,
                "budgetUsed": round(r["driveS"] / direct_s, 3) if direct_s else None, "stopsAsked": n_want,
                "driveS": r["driveS"], "driveM": round(drive_m, 1) if drive_m is not None else None,
                "interest": r["interest"], "stops": stops, **(extra or {})}

    for _round in range(6):  # long walks found by the lines: dropped, and everything searched again
        pool_k = [c for c in allowed if c.get("id") not in long_walk]
        need_s = None
        alts = []
        for key, bud in OFFERED:
            r = search(pool_k, bud, exact=n_want)
            if r["stops"]:
                alts.append(make(key, bud, r, {"fits": True}))
                continue
            if need_s is None:
                need_s = SR.min_drive_exact(pool_k, T, a, b, n_want, MAX_STRETCH * direct_s, spacing, start_ok=start_ok,
                                            deadline=deadline) or -1.0
            if need_s > 0:
                stretch = math.ceil(need_s / direct_s * 1000) / 1000
                r = search(pool_k, stretch, exact=n_want)
                if r["stops"]:
                    alts.append(make(key, bud, r, {"fits": False, "stretchedTo": stretch,
                                                   "note": f"{n_want} stops need {stretch:.2f}x; shown at that"}))
                    continue
            for k in range(n_want - 1, 0, -1):
                r = search(pool_k, bud, exact=k)
                if r["stops"]:
                    alts.append(make(key, bud, r, {"fits": False, "note": (
                        f"{n_want} stops would need more than {MAX_STRETCH:g}x the direct drive; {k} is the most that "
                        f"fit {bud:g}x")}))
                    break
            else:
                alts.append(make(key, bud, {"stops": [], "interest": 0.0, "driveS": round(direct_s, 1)},
                                 {"fits": False, "note": f"no stop fits {bud:g}x the direct drive under the rules"}))
        fewer = make("fewer", 1.4, search(pool_k, 1.4, max_stops=n_want))
        diag = make("mayPassB", 1.4, search([c for c in pool if c.get("id") not in long_walk], 1.4, max_stops=n_want))
        offered = alts + [fewer]
        if build is None:
            break
        bad = []
        for alt in offered:
            if time.monotonic() > deadline:
                notes.append(f"time limit ({time_limit_s:g} s) reached: {alt['key']} and later alternatives have no line")
                build = None
                break
            if any(o is not alt and o.get("line") is not None and [s["id"] for s in o["stops"]] == [s["id"] for s in alt["stops"]]
                   for o in offered):
                twin = next(o for o in offered if o is not alt and o.get("line") is not None
                            and [s["id"] for s in o["stops"]] == [s["id"] for s in alt["stops"]])
                for k_ in ("line", "lineM", "lineS", "reach"):
                    if k_ in twin:
                        alt[k_] = twin[k_]
                continue
            build(alt)
            bad += [(st, r_) for st, r_ in zip(alt["stops"], alt.get("reach") or [])
                    if mode == "ride" and float(r_.get("spurM") or 0) > SR.MAX_SPUR_M]
        if not bad or build is None:
            break
        for st, r_ in bad:
            long_walk[st["id"]] = {"id": st["id"], "name": st["name"], "spurM": round(float(r_["spurM"])),
                                   "reason": f"long walk from the nearest road a car can stop on: {round(float(r_['spurM']))} m"}
        log(f"[routechoose] dropped {', '.join(st['name'] for st, _ in bad)} (long walk); searched again")
    if timed_out[0]:
        notes.append(f"the search reached the time limit ({time_limit_s:g} s): the best routes found by then")

    # sameAs, "fewer" offered only when it differs, the stops' reach merged in
    for k, alt in enumerate(offered):
        ids = [s["id"] for s in alt["stops"]]
        same = next((o["key"] for o in offered[:k] if [s["id"] for s in o["stops"]] == ids), None)
        if same:
            alt["sameAs"] = same
        for st, rc in zip(alt["stops"], alt.get("reach") or []):
            st.update({k_: rc[k_] for k_ in ("approach", "reachM", "spurM") if k_ in rc})
        meters = alt.get("lineM") or alt.get("driveM") or 0.0
        alt["estimates"] = SR.estimates(float(meters), len(alt["stops"]), mode) if meters else None
    # s_by_id (choose_for_request): the wizard and Go order ticked stops by s; where that differs from the drive order
    # an alternative was costed in, it says so, with the drive in the s order (the same table)
    if s_by_id is not None:
        for alt in offered + [diag]:
            ids = [st["id"] for st in alt["stops"]]
            by_s = sorted(ids, key=lambda i: s_by_id.get(i, 0.0))
            alt["sOrder"] = by_s
            alt["sOrderDiffers"] = by_s != ids
            if by_s != ids:
                at = {c.get("id"): c["i"] for c in pool}
                alt["sOrderDriveS"] = round(SR.drive_of([a] + [at[i] for i in by_s] + [b], T), 1)
    shown = alts + ([fewer] if not fewer.get("sameAs") else [])
    return {
        "version": VERSION, "mode": mode, "from": A, "to": B, "stopCount": n_want, "stopCountFrom": n_from,
        "position": position, "defaultKey": "interesting",
        "directS": round(direct_s, 1), "directM": round(direct_m, 1) if direct_m is not None else None,
        "times": mx.get("source"), "alternatives": shown,
        "dropped": {"lines": lines_dropped, "offRoad": [{"id": c.get("id"), "name": c.get("name"),
                                                        "snapM": round(snap[c["i"]])} for c in off_road],
                    "longWalk": list(long_walk.values()), "pastEnds": past_ends},
        "notes": notes,
        "diagnostics": {"mayPassB": diag, "fewerSameAs": fewer.get("sameAs")},
        "rules": {"budgets": dict(OFFERED), "maxStretch": MAX_STRETCH, "nearEndS": NEAR_END_S,
                  "positionFloor": POSITION_FLOOR, "noGradeWeight": no_grade, "noGradeWeightFrom": no_grade_from,
                  "gradeWeights": SR.GRADE_W, "perKind": SR.PER_KIND, "decay": SR.DECAY, "poolFrom": pool_how,
                  "pool": len(pool), "spacingM": round(spacing),
                  "search": "exact (seedroute.choose: depth-first over subsets in time-to-B order, safe bounds only)"},
        "timing": {"seconds": round(time.monotonic() - t0, 2), "limitS": time_limit_s},
    }


REQUEST_KEYS = ("key", "label", "rule", "stops", "driveS", "driveM", "interest", "line", "estimates", "note")
REQUEST_LINE_POINTS = 200
_LABEL_BY_KEY = {k: v for k, v in LABELS.items()}


def _end(v) -> dict:
    v = v or {}
    return {"lat": float(v["lat"]), "lon": float(v.get("lon", v.get("lng")))}


def _s_of(rows: list[dict], route_line: list | None, A: dict, B: dict) -> tuple[dict, str]:
    """id -> s (metres along the DIRECT route): the rows' own s, else measured on the request's route line, else on the
    straight A-to-B line (along x its length)."""
    if rows and all(r.get("s") is not None for r in rows):
        return {r["id"]: float(r["s"]) for r in rows}, "the rows' s"
    pts = [(float(p["lon"]), float(p["lat"])) for p in (route_line or []) if p.get("lat") is not None]
    if len(pts) >= 2:
        k = math.cos(math.radians(A["lat"]))
        xy = [(x * k * 111_320.0, y * 111_320.0) for x, y in pts]
        cum = [0.0]
        for (x1, y1), (x2, y2) in zip(xy, xy[1:]):
            cum.append(cum[-1] + math.hypot(x2 - x1, y2 - y1))
        out = {}
        for r in rows:
            px, py = float(r["lon"]) * k * 111_320.0, float(r["lat"]) * 111_320.0
            best = (math.inf, 0.0)
            for j, ((x1, y1), (x2, y2)) in enumerate(zip(xy, xy[1:])):
                dx, dy = x2 - x1, y2 - y1
                t = 0.0 if dx == dy == 0 else max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / (dx * dx + dy * dy)))
                d = math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))
                if d < best[0]:
                    best = (d, cum[j] + t * math.hypot(dx, dy))
            out[r["id"]] = best[1]
        return out, "measured on the request's route line"
    length = haversine_m(A["lat"], A["lon"], B["lat"], B["lon"])
    return {r["id"]: max(0.0, min(1.0, SR.along(r, A, B))) * length for r in rows}, "the straight A-to-B line"


def _thin_to(coords: list, n: int) -> list:
    """seedroute.thin, at most n points (thin may keep one over)."""
    k = n
    out = SR.thin(coords, k)
    while len(out) > n and k > 2:
        k -= 1
        out = SR.thin(coords, k)
    return out


def choose_for_request(doc: dict, router=None, table=None, *, line: bool = True, time_limit_s: float = TIME_LIMIT_S,
                       log=print) -> dict:
    """The chooser for one area-first request (contract version 1), in-process: nothing read from or written to a file.

    doc: the request's data, a dict with
      fromResolved, toResolved (or from, to): {lat, lon} (lng accepted)
      mode: "ride" | "walk"; stopCount: the requester's count (int or None)
      seed: {plan: {stopsWanted, position, ...}, noGradeValue} (or plan / noGradeValue at the top level)
      candidates: the rows to choose from, each {id, title (or name), lat, lon, kind, score, grade, s?, why?, ...}:
        every graded place and the rest, not only the 150 the request document keeps
      route: {line: [{lat, lon}, ...]} (the DIRECT route; used for s when the rows carry none)
    router(points, mode) -> (path, engine) and table(points, mode, timeout=) -> {durations, distances, source, snapM}:
    injectable; None means seedroute's (OSRM at FOSSGIS, cached; the local Overpass for the motorway check).

    Returns the whole output (routes.json; choose_route's shape, plus sFrom and, on each alternative, sOrder and
    sOrderDiffers) with "request": {"alternatives": [{key, label, rule, stops: [ids in drive order], driveS, driveM,
    interest, line: at most 200 points as [{lat, lon}, ...] (contract 1.1: Firestore refuses arrays inside arrays; the
    shape of route.line), estimates, note}], "defaultKey"} for the request document. An
    alternative whose stops are the same as an earlier one's is left out of "request" and named in that one's note.
    Never raises for a chooser problem it can describe: the notes say what was estimated, cut short or skipped."""
    seed = doc.get("seed") or {}
    plan = seed.get("plan") or doc.get("plan") or {}
    ngv = seed.get("noGradeValue", doc.get("noGradeValue"))
    A = _end(doc.get("fromResolved") or doc.get("from"))
    B = _end(doc.get("toResolved") or doc.get("to"))
    rows = [dict(r, name=r.get("title") or r.get("name")) for r in (doc.get("candidates") or [])
            if r.get("id") and r.get("lat") is not None and r.get("lon") is not None]
    s_by_id, s_from = _s_of(rows, (doc.get("route") or {}).get("line"), A, B)
    out = choose_route(rows, doc.get("mode") or "ride", doc.get("stopCount"), A, B, plan=plan, no_grade_value=ngv,
                       router=router, table=table, line=line, time_limit_s=time_limit_s, log=log, s_by_id=s_by_id)
    out["sFrom"] = s_from
    req = []
    for alt in out["alternatives"]:
        if alt.get("sameAs"):
            continue
        twins = [o["label"] for o in out["alternatives"] if o.get("sameAs") == alt["key"]]
        notes = [alt["note"]] if alt.get("note") else []
        if twins:
            notes.append(f"{' and '.join(twins)} {'comes' if len(twins) == 1 else 'come'} to the same stops")
        req.append({"key": alt["key"], "label": alt["label"], "rule": alt["rule"],
                    "stops": [st["id"] for st in alt["stops"]], "driveS": alt["driveS"], "driveM": alt.get("driveM"),
                    "interest": alt["interest"],
                    "line": [{"lat": y, "lon": x} for x, y in _thin_to(alt.get("line") or [], REQUEST_LINE_POINTS)],
                    "estimates": alt.get("estimates"), "note": "; ".join(notes) or None})
    out["request"] = {"alternatives": req, "defaultKey": out["defaultKey"]}
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("case_dir", help="data/seed-dryrun/<case> (candidates.json in it; choice.json written there)")
    ap.add_argument("--stop-count", type=int, default=None, help="the request's stop count (default: the file's, else 7)")
    ap.add_argument("--no-line", action="store_true")
    ap.add_argument("--out", default="choice.json")
    a = ap.parse_args(argv)
    d = Path(a.case_dir)
    # the dry run's file as a request would carry it: rows, seed.plan, seed.noGradeValue, the direct route's line
    cf = json.loads((d / "candidates.json").read_text(encoding="utf-8"))
    A, B = _end(cf["from"]), _end(cf["to"])
    geom = SR.direct_line(A, B, cf.get("mode") or "ride")
    doc = {"fromResolved": A, "toResolved": B, "mode": cf.get("mode") or "ride",
           "stopCount": a.stop_count if a.stop_count is not None else cf.get("stopCount"),
           "seed": {"plan": cf.get("plan") or {}, "noGradeValue": cf.get("noGradeValue")},
           "candidates": cf["candidates"], "route": {"line": [{"lat": y, "lon": x} for x, y in geom or []]}}
    out = choose_for_request(doc, line=not a.no_line)
    tmp = d / (a.out + ".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(d / a.out)
    for alt in out["alternatives"]:
        print(f"{alt['key']:11} {len(alt['stops'])} stops, interest {alt['interest']}, drive {alt['driveS'] / 60:.1f} min "
              f"({alt.get('budgetUsed')}x)" + (f"  [{alt['note']}]" if alt.get("note") else "")
              + (f"  (= {alt['sameAs']})" if alt.get("sameAs") else "")
              + ("  [s order differs]" if alt.get("sOrderDiffers") else ""))
    for n in out["notes"]:
        print("note:", n)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
