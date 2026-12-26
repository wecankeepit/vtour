"""The seeding dry run's route chooser (2026-11-25; the owner, 2026-11-24: "finding stops in a reasonable geometry
that encompasses A and B and then finding routes through the top most interesting ... such that each stop brings the
user closer to B and that the default-proposed route (top hit) is maximally interesting"). A dry run only: nothing in
tourd, the wizard or a live tour uses it.

Input: worker3's data/seed-dryrun/<case>/candidates.json ({case, mode, prompt, from, to, area, plan, candidates:
[{id, name, lat, lon, kind, score, grade, ...}], currentStops: [{name, lat, lon}]}).
Output: routes.json beside it ({case, directS, directM, alternatives: [...], current: {...}}), three alternatives:
"interesting" (budget 1.4, the proposed default), "balanced" (1.2) and "direct" (1.05); one that picks the
same stops as an earlier one says so (sameAs) rather than being pushed apart. A fourth, "interestingSlack", is
"interesting" with a first stop allowed up to START_SLACK_S (120 s) farther from B than A (letInBySlack on it), so
the cost of the strict rule shows; the three stay strict. No overshoot is the rule in all four (2026-11-25):
every stop lies between A and B along the straight A-to-B line (along(), within ALONG_TOL = 2% at either end). A
fifth, "interestingPastB" ("Most interesting, may pass B"), is the 1.4 route without that test. A sixth,
"interestingN" ("Most interesting, N stops"), is the 1.4 route with all the default rules but EXACTLY N stops, N the
request's stop count (stopCount in the candidates file, else plan.stopsWanted, else 7, the wizard's default; --exact-n
overrides), for comparison: the cap alone lets the search spend the budget on a few costly stops (the manager,
2026-11-25: la-default had 5 stops at 60.1 of 60.6 min where the old tour had 7). When no N-stop route fits, it holds
the largest count that does, and the case's "trade" gives the smallest budget at which N would fit (min_drive_exact).
Two more for comparison (the manager, 2026-11-25), the others unchanged: "interestingNear" ("Most interesting, near
the ends") is the default rules with the no-overshoot test at the ends measured in drive time: a stop may lie past B
if its drive on to B is at most NEAR_END_S (3 min), or behind A if the drive from A to it is (la-dinners' Villa's
Tacos, 1.07 km past B, was out by 0.3% of the line; downtown, 8 km past, stays out). "interestingNFill" ("Most
interesting, N stops, ungraded fill") is interestingN with ungraded places within FILL_NEAR_M (300 m) of the direct
route allowed to fill the remaining slots at their neutral weight (NO_GRADE_W), the old tour's way of reaching seven:
at most N less the most graded stops that fit (interestingN's count), so with N graded stops it is interestingN; the
best of them by score, as many as the one table request still holds (TABLE_MAX coordinates).
Order: ORDER. Every alternative carries a label and a one-line rule for the page.
droppedLines lists the candidates that are lines. The stop cap: plan.stopsWanted when the
candidates file has it (la-dinners: one dinner, perhaps two), else 7.

Road times. Free routers only: FOSSGIS OSRM (routing.openstreetmap.de, the car or foot profile; the local
GraphHopper covers Maryland only). The best POOL candidates by interest, the current stops, A and B go into ONE table
request (OSRM's table service: durations and distances between every pair; OSRM's default limit is 100 coordinates,
and FOSSGIS's stated policy is one request a second, a valid User-Agent and no heavy use, with nothing said about the
table service), cached on disk by its coordinates. Should the table be refused, the times are estimated from straight
lines (matrix_estimate: the A-to-B route's time over its straight distance, per metre).

Candidates: places only (is_place: a road or other line, LINEAR_KINDS, is no stop), the best POOL by interest;
after the table, on a ride, a place more than MAX_SNAP_M (400 m) from any road (the table's snap) is dropped too
(offRoad): the budget counts driving, and a stop at the end of a long trail is a hike, not a stop. The principled form
would count each stop's foot spur, out and back, against the budget, which needs foot times the car table lacks.
On a ride, a stop whose built line needs a foot spur over MAX_SPUR_M (500 m) each way is dropped (longWalk, listed with
its reason) and its alternative searched again until none does. The live tour's own stored line goes into current.line (live_line: the tourd request with the same stops), thinned.

Interest of a stop: its score (0-1) times its grade's weight (GRADE_W: A 1.0, B 0.85, C 0.6, D 0.35, E/F 0.1). A
grade is evidence and no grade is not a C: an ungraded place weighs NO_GRADE_W (0.45), just under a graded C (worker3's
evidence rule makes C the common letter; the manager, 2026-11-25), or the candidates file's own noGradeValue when it
carries one (no_grade_weight), so the chooser and worker3's order cannot drift; and when the file holds at
least a pool's worth of graded places (worker3 grades the free top 80), the pool is drawn from those alone. Variety: stops of the same kind group (kind_group: worship, museum, fortification, nature,
historic, education, else the kind itself) count with diminishing returns, the k-th one (from 0) at DECAY**k of its
interest, and at most PER_KIND of a group. The tour's interest is the sum.

The choice is exact, not greedy. Rule (b), each stop nearer B by road time than the one before (and the first nearer
than A), fixes the order by time-to-B, so a route is a subset taken in that order. A depth-first search over the
candidates sorted by time-to-B tries every such subset, pruned only by what is safe: (a) the drive, A through the
stops to B, at most budget x the direct drive; a partial route that cannot reach B within it is dropped (road times
obey the triangle inequality, so last-to-next-to-B is a true lower bound); (c) at most max_stops stops, each at least
spacing_m (straight line: max(500 m, 2.5% of A to B)) from the one before; (d) at most PER_KIND of a group; and a bound (the interest so far plus
the best remaining interests, undiminished) that cannot beat the best found. Ties go to the shorter drive.

The final line for each alternative goes through engine/stopreach (the route reaches each stop, by a foot spur when
the road ends short), in the chosen order.
"""
from __future__ import annotations

import argparse
import json
import math
import time
from pathlib import Path

from .geo import haversine_m

POOL = 60
MAX_STOPS = 7
GRADE_W = {"A": 1.0, "B": 0.85, "C": 0.6, "D": 0.35, "E": 0.1, "F": 0.1}
NO_GRADE_W = 0.45  # a grade is evidence; no grade is not a C (the manager, 2026-11-25: 0.6 to 0.45, under a graded C)
_no_grade_w = NO_GRADE_W  # the weight in use: run_case sets the candidates file's own value for its run
DECAY = 0.6
PER_KIND = 3
SPACING_MIN_M, SPACING_SHARE = 500.0, 0.025  # consecutive stops at least max(500 m, 2.5% of A-to-B straight) apart
# Kinds that are lines, not places: a road the route drives anyway is no stop (the LA candidates' "California State
# Route 66", kind road, scored 0.85 and joined every alternative at +0 s before this rule).
LINEAR_KINDS = ("road", "highway", "street", "motorway", "railway line", "railway", "route", "trail")
BUDGETS = (("interesting", 1.4), ("balanced", 1.2), ("direct", 1.05))
# A fourth entry, the "interesting" budget with a first stop allowed up to START_SLACK_S farther from B than A
# (the manager, 2026-11-25: so the owner sees what the strict rule costs; the three above stay strict).
START_SLACK_S = 120.0
# No overshoot is the rule (the owner, 2026-11-25: "how does an ellipse ... terminated on either end with [A] and [B]
# encompass sites downtown?"): every stop's position along the straight A-to-B line (0 at A, 1 at B) within
# [-ALONG_TOL, 1 + ALONG_TOL] in all three main alternatives and the start-tolerance one; the old 1.4 route that may
# pass B stays as a variant (interestingPastB). A per-place test made before the search, so the search stays exact.
ALONG_TOL = 0.02
_ON_LINE = "every stop between A and B along the straight A-to-B line (within 2% of its length at either end)"
# Each alternative's label and rule for the page (it needs no knowledge of the keys).
LABELS = {
    "interesting": ("Most interesting", f"Up to 1.4x the direct drive; each stop nearer B by road than the one before; {_ON_LINE}."),
    "balanced": ("Balanced", f"Up to 1.2x the direct drive; each stop nearer B by road than the one before; {_ON_LINE}."),
    "direct": ("Most direct", f"Up to 1.05x the direct drive; each stop nearer B by road than the one before; {_ON_LINE}."),
    "interestingSlack": ("Most interesting, start tolerance",
                         "As Most interesting, but the first stop may be up to 2 min farther from B by road than the start "
                         "is; along the line it may still lie no more than 2% of the A-to-B distance behind A."),
    "interestingPastB": ("Most interesting, may pass B",
                         "Up to 1.4x the direct drive; each stop nearer B by road than the one before; stops may lie past B "
                         "or behind A along the A-to-B line."),
    "interestingN": ("Most interesting, N stops",
                     f"As Most interesting (up to 1.4x the direct drive, each stop nearer B by road than the one before, "
                     f"{_ON_LINE}), but exactly the request's stop count, N; when no N-stop route fits, the largest count "
                     f"that does."),
    "interestingNear": ("Most interesting, near the ends",
                        "As Most interesting, but a stop may lie past B when its drive on to B is at most 3 min, or "
                        "behind A when the drive from A to it is (the ends measured in drive time, not 2% of the line)."),
    "interestingNFill": ("Most interesting, N stops, ungraded fill",
                         "As Most interesting, N stops, but ungraded places within 300 m of the direct route may fill "
                         "the remaining slots at the neutral weight an ungraded place gets (rules.noGradeWeight)."),
}
ORDER = ("interesting", "balanced", "direct", "interestingSlack", "interestingPastB", "interestingN", "interestingNear",
         "interestingNFill")
# interestingNear: how far past B (the drive on to B) or behind A (the drive from A) a stop may lie, in seconds.
NEAR_END_S = 180.0
# interestingNFill: ungraded places this near the direct route (straight distance to its line) may fill slots.
FILL_NEAR_M = 300.0
TABLE_MAX = 100     # OSRM's default coordinate limit for one table request
# How far min_drive_exact looks for the budget at which N stops would fit (x the direct drive).
MIN_BUDGET_CAP = 3.0
# A place farther than this from any road (the table's own snap) is no stop for a drive: la-atlas's "Cabin ruins"
# sat 2.8 km of trail from the road, and the budget counts only driving. Listed as offRoad, like the lines. Rides only
# (a walk's table is the foot profile's: its snap is already on a path). The principled form would count each stop's
# foot spur, out and back, against the budget; that needs foot times the car table does not have.
MAX_SNAP_M = 400.0
# A stop whose line reaches it by a foot spur longer than this, each way, from the nearest road a car can stop on is
# dropped (longWalk, with its reason) and the alternative searched again (rides only; the manager, 2026-11-25: the
# Santa Fe Arroyo Seco Railroad Bridge, 1.6 km each way). A stand-in for counting spur time against the budget.
MAX_SPUR_M = 500.0
LINE_POINTS = 400   # the live tour's line in routes.json (current.line), thinned to about this many points
TIMES_ABOUT = {"driveS": "drive only: by car from A through the stops to B (OSRM table times)",
               "lineS": "the drawn line's time, including each foot spur walked out and back to a stop the road misses"}
AIRGPU_USD_PER_HOUR = 1.15
CURRENT_MATCH_M = 150.0
TABLE = {"ride": "https://routing.openstreetmap.de/routed-car/table/v1/driving/",
         "walk": "https://routing.openstreetmap.de/routed-foot/table/v1/foot/"}

GROUPS = (("worship", ("church", "cathedral", "chapel", "mosque", "temple", "monastery", "synagogue", "shrine",
                       "religious", "parish", "basilica", "mission", "worship", "christian", "catholic", "orthodox")),
          ("museum", ("museum", "gallery", "exhibition")),
          ("fortification", ("castle", "tower", "fort", "fortification", "citadel", "keep")),
          ("nature", ("park", "garden", "beach", "rock", "formation", "peak", "mountain", "canyon", "viewpoint", "cave",
                      "waterfall", "lake", "river", "reserve", "trail", "nature", "spring", "forest", "bay", "cove")),
          ("education", ("college", "university", "school", "institute", "library", "observatory")),
          ("historic", ("historic", "district", "house", "mansion", "bridge", "monument", "memorial", "landmark",
                        "building", "station", "ruin", "archaeolog", "cemetery", "theatre", "theater", "statue")))


def is_place(c: dict) -> bool:
    """Not a line (LINEAR_KINDS): a stop is a place the tour stands at."""
    k = str(c.get("kind") or "").strip().lower()
    return not any(k == w or k.endswith(" " + w) for w in LINEAR_KINDS)


def along(p: dict, A: dict, B: dict) -> float:
    """p's position along the straight line from A (0) to B (1): its projection, in local metres."""
    k = math.cos(math.radians((A["lat"] + B["lat"]) / 2))
    bx, by = (B["lon"] - A["lon"]) * k, B["lat"] - A["lat"]
    px, py = (p["lon"] - A["lon"]) * k, p["lat"] - A["lat"]
    return (px * bx + py * by) / max(bx * bx + by * by, 1e-18)


def kind_group(kind) -> str:
    k = str(kind or "").lower()
    for g, words in GROUPS:
        if any(w in k for w in words):
            return g
    return k or "other"


def grade_weight(grade) -> float:
    if grade is None or grade == "":
        return _no_grade_w
    if isinstance(grade, (int, float)):  # a number: 0-1, or 0-10
        g = float(grade)
        return max(0.0, min(1.0, g / 10.0 if g > 1.0 else g))
    return GRADE_W.get(str(grade).strip().upper()[:1], _no_grade_w)


def graded(c: dict) -> bool:
    g = c.get("grade")
    return g is not None and g != ""


def pick_pool(cands: list[dict], pool_n: int = POOL) -> tuple[list[dict], str]:
    """The best pool_n places by interest: from the graded ones alone when there are at least pool_n of them, else
    from all (an ungraded place at NO_GRADE_W). Returns (pool, how)."""
    places = [c for c in cands if is_place(c)]
    with_grade = [c for c in places if graded(c)]
    if len(with_grade) >= pool_n:
        return sorted(with_grade, key=lambda c: -interest(c))[:pool_n], f"graded only ({len(with_grade)} graded places)"
    return (sorted(places, key=lambda c: -interest(c))[:pool_n],
            f"all places ({len(with_grade)} graded, under {pool_n}: ungraded ones at {_no_grade_w:g})")


def interest(c: dict) -> float:
    return round(float(c.get("score") or 0.0) * grade_weight(c.get("grade")), 4)


def tour_interest(stops: list[dict]) -> float:
    """The sum of the stops' interests, the k-th of a kind group at DECAY**k."""
    seen: dict[str, int] = {}
    total = 0.0
    for c in stops:
        g = kind_group(c.get("kind"))
        total += interest(c) * DECAY ** seen.get(g, 0)
        seen[g] = seen.get(g, 0) + 1
    return round(total, 4)


# --- the search -------------------------------------------------------------------------------------------------

def choose(cands: list[dict], T, a: int, b: int, budget_s: float, max_stops: int = MAX_STOPS,
           spacing_m: float = SPACING_MIN_M, per_kind: int = PER_KIND, start_slack_s: float = 0.0,
           exact: int | None = None, ungraded_cap: int | None = None, start_ok: set | None = None,
           values: dict | None = None, deadline: float | None = None) -> dict:
    """The exact best route. cands: [{i (index into T), lat, lon, kind, score, grade, ...}]; T[i][j]: road time
    i -> j; a, b: A's and B's indices. Returns {stops (in order), interest, driveS}. exact: only routes of exactly
    that many stops count (max_stops is then exact); none fitting gives stops [] and found False. ungraded_cap: at
    most that many ungraded stops (interestingNFill's remaining slots). start_ok: indices that may be the first stop
    though not nearer B than A (engine/routechoose: within NEAR_END_S of A). values: index -> a stop's value in place
    of interest(c) (the live chooser's: the file's ungraded weight, the position weight). deadline: a time.monotonic()
    at which the search stops with the best found so far (timedOut True)."""
    if exact is not None:
        max_stops = int(exact)
    to_b = {c["i"]: T[c["i"]][b] for c in cands}
    start_ok = start_ok or set()
    # start_slack_s (0: rule (b) as asked): a first stop may be up to this much farther from B than A is (a place
    # beside the start, LA's Scripps College 12 s farther, is otherwise never a stop). Only the first stop's test
    # against A changes, so the search stays exact.
    pool = sorted((c for c in cands if to_b[c["i"]] < T[a][b] + start_slack_s or c["i"] in start_ok),
                  key=lambda c: -to_b[c["i"]])
    vals = [values[c["i"]] if values is not None else interest(c) for c in pool]
    groups = [kind_group(c.get("kind")) for c in pool]
    ungr = [not graded(c) for c in pool]
    ticks = [0]
    n = len(pool)
    # suffix_best[j][m]: the sum of the m best interests among pool[j:], an upper bound for what is left
    suffix_best = []
    for j in range(n + 1):
        top = sorted(vals[j:], reverse=True)[:max_stops]
        acc, sums = 0.0, [0.0]
        for v in top:
            acc += v
            sums.append(acc)
        sums += [acc] * (max_stops + 1 - len(sums))
        suffix_best.append(sums)
    # exact: nothing counts until a route has exactly max_stops stops (value -1 below any real route)
    best = {"value": -1.0 if exact is not None else 0.0, "drive": T[a][b], "seq": []}

    def dfs(start, last, last_c, used_s, value, seq, counts):
        ticks[0] += 1
        if deadline is not None and ticks[0] % DEADLINE_TICKS == 0 and time.monotonic() > deadline:
            raise _Deadline
        drive = used_s + T[last][b]
        if drive <= budget_s and (exact is None or len(seq) == max_stops) and (
                value > best["value"] + 1e-9 or (abs(value - best["value"]) <= 1e-9 and drive < best["drive"] - 1e-6)):
            best.update(value=value, drive=drive, seq=list(seq))
        if len(seq) >= max_stops:
            return
        if exact is not None and n - start < max_stops - len(seq):  # too few places left to make up the count
            return
        if value + suffix_best[start][max_stops - len(seq)] < best["value"] - 1e-9:  # ties still searched (the shorter drive wins)
            return
        for j in range(start, n):
            c = pool[j]
            i = c["i"]
            if value + suffix_best[j][max_stops - len(seq)] < best["value"] - 1e-9:  # ties still searched (the shorter drive wins)
                break  # (suffix bounds only fall as j grows)
            if last_c is not None and not to_b[i] < to_b[last_c["i"]]:
                continue
            g = groups[j]
            if counts.get(g, 0) >= per_kind:
                continue
            if ungr[j] and ungraded_cap is not None and counts.get(None, 0) >= ungraded_cap:
                continue
            if last_c is not None and haversine_m(last_c["lat"], last_c["lon"], c["lat"], c["lon"]) < spacing_m:
                continue
            t = used_s + T[last][i]
            if t + T[i][b] > budget_s:
                continue
            k = counts.get(g, 0)
            counts[g] = k + 1
            if ungr[j]:
                counts[None] = counts.get(None, 0) + 1
            seq.append(c)
            dfs(j + 1, i, c, t, value + vals[j] * DECAY ** k, seq, counts)
            seq.pop()
            counts[g] = k
            if ungr[j]:
                counts[None] -= 1

    timed_out = False
    try:
        dfs(0, a, None, 0.0, 0.0, [], {})
    except _Deadline:
        timed_out = True
    extra = {"timedOut": True} if timed_out else {}
    if exact is not None and best["value"] < 0:
        return {"stops": [], "interest": 0.0, "driveS": round(T[a][b], 1), "found": False, **extra}
    return {"stops": best["seq"], "interest": round(best["value"], 4), "driveS": round(best["drive"], 1),
            **({"found": True} if exact is not None else {}), **extra}


DEADLINE_TICKS = 1024  # the search looks at the clock every this many nodes


class _Deadline(Exception):
    """The search's time is up (choose, min_drive_exact)."""


def min_drive_exact(cands: list[dict], T, a: int, b: int, n_stops: int, cap_s: float, spacing_m: float = SPACING_MIN_M,
                    per_kind: int = PER_KIND, start_ok: set | None = None, deadline: float | None = None) -> float | None:
    """The shortest drive, A through exactly n_stops of cands to B, under the same rules as choose (each stop nearer B
    than the one before and than A, spacing, per kind), at most cap_s; None when none is that short. Exact: a
    depth-first search pruned by the drive so far plus last-to-B (a true lower bound) against the best found.
    start_ok and deadline as in choose (at the deadline: the shortest found so far)."""
    to_b = {c["i"]: T[c["i"]][b] for c in cands}
    start_ok = start_ok or set()
    pool = sorted((c for c in cands if to_b[c["i"]] < T[a][b] or c["i"] in start_ok), key=lambda c: -to_b[c["i"]])
    groups = [kind_group(c.get("kind")) for c in pool]
    n = len(pool)
    best = [cap_s + 1e-6]
    ticks = [0]

    def dfs(start, last, last_c, used_s, depth, counts):
        ticks[0] += 1
        if deadline is not None and ticks[0] % DEADLINE_TICKS == 0 and time.monotonic() > deadline:
            raise _Deadline
        if used_s + T[last][b] >= best[0]:
            return
        if depth == n_stops:
            best[0] = used_s + T[last][b]
            return
        if n - start < n_stops - depth:
            return
        for j in range(start, n):
            c, i = pool[j], pool[j]["i"]
            if last_c is not None and not to_b[i] < to_b[last_c["i"]]:
                continue
            g = groups[j]
            if counts.get(g, 0) >= per_kind:
                continue
            if last_c is not None and haversine_m(last_c["lat"], last_c["lon"], c["lat"], c["lon"]) < spacing_m:
                continue
            t = used_s + T[last][i]
            if t + T[i][b] >= best[0]:
                continue
            counts[g] = counts.get(g, 0) + 1
            dfs(j + 1, i, c, t, depth + 1, counts)
            counts[g] -= 1

    try:
        dfs(0, a, None, 0.0, 0, {})
    except _Deadline:
        pass
    return round(best[0], 1) if best[0] <= cap_s else None


def brute(cands, T, a, b, budget_s, max_stops=MAX_STOPS, spacing_m=SPACING_MIN_M, per_kind=PER_KIND) -> dict:
    """Every subset in time-to-B order, checked one by one (the tests' reference for `choose`)."""
    from itertools import combinations
    pool = sorted((c for c in cands if T[c["i"]][b] < T[a][b]), key=lambda c: -T[c["i"]][b])
    best = {"interest": 0.0, "driveS": T[a][b], "stops": []}
    for k in range(1, max_stops + 1):
        for combo in combinations(pool, k):
            ok = all(T[x["i"]][b] > T[y["i"]][b] for x, y in zip(combo, combo[1:]))
            ok = ok and all(haversine_m(x["lat"], x["lon"], y["lat"], y["lon"]) >= spacing_m for x, y in zip(combo, combo[1:]))
            groups = [kind_group(c.get("kind")) for c in combo]
            ok = ok and all(groups.count(g) <= per_kind for g in set(groups))
            if not ok:
                continue
            idx = [a] + [c["i"] for c in combo] + [b]
            drive = sum(T[x][y] for x, y in zip(idx, idx[1:]))
            if drive > budget_s:
                continue
            seen: dict = {}
            v = 0.0  # unrounded, as the search sums it (tour_interest rounds to 4 places)
            for c in combo:
                g = kind_group(c.get("kind"))
                v += interest(c) * DECAY ** seen.get(g, 0)
                seen[g] = seen.get(g, 0) + 1
            if v > best["interest"] + 1e-9 or (abs(v - best["interest"]) <= 1e-9 and drive < best["driveS"] - 1e-6):
                best = {"interest": round(v, 4), "driveS": round(drive, 1), "stops": list(combo)}
    return best


def drive_of(idx: list[int], T) -> float:
    return sum(T[x][y] for x, y in zip(idx, idx[1:]))


def excluded_by_monotone(cands, T, a, b, chosen: list[dict], budget_s: float) -> dict | None:
    """What rule (b) cost: the most interesting unchosen candidate (more interesting than the least interesting chosen
    stop) that the budget would take somewhere in the chosen route, added or in place of that least interesting stop,
    but only at a place where it is not nearer B than the stop before it (or than A). None when there is none."""
    to_b = lambda i: T[i][b]  # noqa: E731
    low = min((interest(c) for c in chosen), default=0.0)
    taken = {c["i"] for c in chosen}
    routes = [[c["i"] for c in chosen]]
    if chosen:
        w = min(chosen, key=interest)
        routes.append([c["i"] for c in chosen if c is not w])
    for c in sorted(cands, key=lambda c: -interest(c)):
        if c["i"] in taken or interest(c) <= low:
            continue
        i = c["i"]
        free = mono = False
        for r in routes:
            idx = [a] + r + [b]
            base = drive_of(idx, T)
            for k in range(len(idx) - 1):
                if base + T[idx[k]][i] + T[i][idx[k + 1]] - T[idx[k]][idx[k + 1]] > budget_s:
                    continue
                free = True
                before = T[a][b] if k == 0 else to_b(idx[k])
                after = 0.0 if k + 1 == len(idx) - 1 else to_b(idx[k + 1])
                if before > to_b(i) > after:
                    mono = True
        if free and not mono:
            behind = not to_b(i) < T[a][b]
            return {"id": c.get("id"), "name": c.get("name"), "interest": interest(c), "toBS": round(to_b(i), 1),
                    "why": "it is not nearer B than A (behind the start)" if behind else
                           "its only places within the budget break 'each stop nearer B'"}
    return None


# --- the road times ------------------------------------------------------------------------------------------------

def osrm_table(points: list[dict], mode: str, timeout: float = 120) -> dict:
    """{durations, distances} between every pair of points (OSRM's table service, one request, cached)."""
    from . import net
    from .tourroute import UA  # noqa: F401  (also sets the FOSSGIS host's request spacing)
    url = TABLE[mode] + ";".join(f"{p['lon']:.6f},{p['lat']:.6f}" for p in points)
    params = {"annotations": "duration,distance"}
    key = url + "?" + json.dumps(params, sort_keys=True)
    cp = net.cache_path("tour-osrm-table", key)
    if cp.exists():
        d = json.loads(cp.read_text(encoding="utf-8"))
    else:
        r = net.get(url, params=params, timeout=timeout, headers={"User-Agent": UA})
        if r.status_code != 200:
            raise RuntimeError(f"OSRM table {r.status_code}: {r.text[:200]}")
        d = r.json()
        if d.get("code") != "Ok":
            raise RuntimeError(f"OSRM table: {d.get('code')} {str(d.get('message') or '')[:150]}")
        cp.write_text(r.text, encoding="utf-8")
    return {"durations": d["durations"], "distances": d.get("distances"), "source": "OSRM table (FOSSGIS routing.openstreetmap.de)",
            "snapM": [float(w.get("distance") or 0.0) for w in d.get("sources") or []]}


def matrix_estimate(points: list[dict], direct_s: float, direct_straight_m: float) -> dict:
    """Times from straight lines when no table is allowed: the A-to-B route's seconds per straight metre."""
    rate = direct_s / max(direct_straight_m, 1.0)
    n = len(points)
    dur = [[haversine_m(points[i]["lat"], points[i]["lon"], points[j]["lat"], points[j]["lon"]) * rate for j in range(n)]
           for i in range(n)]
    return {"durations": dur, "distances": None, "source": f"estimated: straight lines at the A-to-B route's {rate:.3f} s per metre"}


def fix_matrix(D: list[list]) -> list[list[float]]:
    """None (unreachable) as infinity; the diagonal 0."""
    return [[0.0 if i == j else (math.inf if v is None else float(v)) for j, v in enumerate(row)] for i, row in enumerate(D)]


# --- a case --------------------------------------------------------------------------------------------------------

def estimates(route_m: float, n_stops: int, mode: str) -> dict:
    """What a requester is shown, for this length: Street View loads (the stops' panoramas and the dense inset),
    the drone flight, and AirGPU's hours and cost at AIRGPU_USD_PER_HOUR."""
    from .insetq import est_panos
    from .tourreview import DRONE_SETUP_MIN, drone_estimate, stops_panos
    from .tourreview import WALK_MAX_H, WALK_MPS, walkable
    d = drone_estimate(route_m, n_stops, mode)
    hours = (d["flightMin"] + DRONE_SETUP_MIN + d["uploadMin"]) / 60.0
    out = {"routeKm": round(route_m / 1000.0, 2), "streetViewLoads": stops_panos(n_stops) + est_panos(route_m),
           "stopPanos": stops_panos(n_stops), "insetPanos": est_panos(route_m), "droneMin": d["flightMin"],
           "droneMps": d["cruiseMps"], "airgpuHours": round(hours, 2), "airgpuUsd": round(hours * AIRGPU_USD_PER_HOUR, 2),
           "airgpuRatePerHourUsd": AIRGPU_USD_PER_HOUR}
    if walkable(route_m):  # the existing pace rule (tourreview.pace_for), left as it is
        out["note"] = (f"under the {WALK_MPS * 3.6 * WALK_MAX_H:g} km walkable threshold, so flown at walking pace "
                       f"({d['cruiseMps']:g} m/s)")
    return out


def thin(coords: list, n: int = LINE_POINTS) -> list[list[float]]:
    """A line's [lon, lat] points, about n of them, evenly spaced along its length, its ends kept."""
    pts = [[float(c[0]), float(c[1])] for c in coords]
    if len(pts) <= n:
        return [[round(x, 6), round(y, 6)] for x, y in pts]
    cum = [0.0]
    for a, b in zip(pts, pts[1:]):
        cum.append(cum[-1] + haversine_m(a[1], a[0], b[1], b[0]))
    step, out, nxt = cum[-1] / (n - 1), [pts[0]], cum[-1] / (n - 1)
    for k in range(1, len(pts) - 1):
        if cum[k] >= nxt:
            out.append(pts[k])
            nxt += step
    out.append(pts[-1])
    return [[round(x, 6), round(y, 6)] for x, y in out]


def live_line(current: list[dict], tourd_dir: Path | None = None) -> tuple[list, str | None]:
    """The live tour's own line: among the tourd requests whose stops.json names the same stops (in any order), the
    one that reached the library (tourgen/state.json), else the newest route; its route-go.json path, thinned.
    ([], None) when none matches. (Kardamyli has three requests with the same five stops, two never published.)"""
    if not current:
        return [], None
    if tourd_dir is None:
        from .tourd import WORK as tourd_dir
    want = sorted(str(s.get("name") or "").strip().lower() for s in current)
    found = []
    for d in sorted(Path(tourd_dir).iterdir()) if Path(tourd_dir).is_dir() else []:
        try:
            stops = json.loads((d / "stops.json").read_text(encoding="utf-8"))
            names = sorted(str(s.get("title") or s.get("name") or "").strip().lower() for s in stops)
            if names != want:
                continue
            go_f = d / "route-go.json"
            go = json.loads(go_f.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError, AttributeError):
            continue
        coords = ((go.get("path") or {}).get("points") or {}).get("coordinates") or []
        if not coords:
            continue
        try:
            st = json.loads((d / "tourgen" / "state.json").read_text(encoding="utf-8"))
            live = ((st.get("stages") or {}).get("library") or {}).get("state") == "done"
        except (OSError, ValueError, AttributeError):
            live = False
        found.append((live, go_f.stat().st_mtime, d.name, coords))
    if not found:
        return [], None
    live, _, name, coords = max(found, key=lambda x: (x[0], x[1]))
    return thin(coords), name


NAME_STOP = {"the", "of", "and", "de", "la", "los", "las", "el", "del", "street", "avenue", "road", "california",
             "angeles", "station", "park", "house", "church", "museum", "historic", "district", "national"}


def name_words(name) -> set:
    import re
    return {w for w in re.findall(r"[^\W\d_]{6,}", str(name or "").lower()) if w not in NAME_STOP}


def match_current(current: list[dict], cands: list[dict]) -> list[dict]:
    """The live tour's stops with the candidates' scores: the same name (or one name inside the other), else the
    nearest within CURRENT_MATCH_M that shares a telling word of its name (six letters or more, not a common one); otherwise unmatched, interest 0. Nearness
    alone matched la-dinners' "California State Route 66" to a restaurant beside it."""
    out = []
    for s in current:
        name = str(s.get("name") or "").strip().lower()
        hit = None
        if name:
            hit = next((c for c in cands if str(c.get("name") or "").strip().lower() == name), None)
            hit = hit or next((c for c in cands if (cn := str(c.get("name") or "").strip().lower()) and len(cn) >= 6
                               and (cn in name or name in cn)
                               and haversine_m(c["lat"], c["lon"], s["lat"], s["lon"]) <= CURRENT_MATCH_M), None)
        if hit is None:
            words = name_words(s.get("name"))
            near = sorted((c for c in cands if haversine_m(c["lat"], c["lon"], s["lat"], s["lon"]) <= CURRENT_MATCH_M),
                          key=lambda c: haversine_m(c["lat"], c["lon"], s["lat"], s["lon"]))
            hit = next((c for c in near if words & name_words(c.get("name"))), None)
        out.append({**s, "id": (hit or {}).get("id"), "kind": (hit or {}).get("kind"),
                    "score": (hit or {}).get("score", 0.0), "grade": (hit or {}).get("grade"), "matched": hit is not None,
                    **({"matchedName": hit.get("name")} if hit is not None else {})})
    return out


def stops_wanted(doc: dict, given: int | None = None) -> int:
    """The stop cap: given (--max-stops), else the plan's stopsWanted (la-dinners: one dinner, perhaps two), else
    MAX_STOPS (what tours have now)."""
    if given:
        return int(given)
    w = (doc.get("plan") or {}).get("stopsWanted")
    try:
        return max(1, int(w)) if w is not None else MAX_STOPS
    except (TypeError, ValueError):
        return MAX_STOPS


def stop_count(doc: dict, given: int | None = None) -> tuple[int, str]:
    """N for interestingN, and where it came from: given (--exact-n), else the request's stopCount in the candidates
    file, else the plan's stopsWanted (a count the prompt implies: one dinner), else MAX_STOPS (the wizard's 7)."""
    if given:
        return int(given), "given (--exact-n)"
    for v, how in ((doc.get("stopCount"), "the request's stopCount"),
                   ((doc.get("plan") or {}).get("stopsWanted"), "plan.stopsWanted")):
        try:
            if v is not None and int(v) >= 1:
                return int(v), how
        except (TypeError, ValueError):
            pass
    return MAX_STOPS, f"default ({MAX_STOPS}, the wizard's stop count)"


def no_grade_weight(doc: dict) -> tuple[float, str]:
    """An ungraded place's weight: the candidates file's own noGradeValue (top level, or under grading), the same
    number worker3's order gives an ungraded place, when it is there and between 0 and 1; else NO_GRADE_W."""
    for v, where in ((doc.get("noGradeValue"), "the candidates file's noGradeValue"),
                     ((doc.get("grading") or {}).get("noGradeValue"), "the candidates file's grading.noGradeValue")):
        try:
            if v is not None and 0.0 < float(v) < 1.0:
                return float(v), where
        except (TypeError, ValueError):
            pass
    return NO_GRADE_W, "default (NO_GRADE_W)"


def run_case(case_dir: Path, cand_file: Path | None = None, router=None, table=None, pool_n: int = POOL,
             max_stops: int | None = None, log=print, line: bool = True, tourd_dir: Path | None = None,
             exact_n: int | None = None) -> dict:
    global _no_grade_w
    doc = json.loads((cand_file or case_dir / "candidates.json").read_text(encoding="utf-8"))
    w, w_from = no_grade_weight(doc)
    _no_grade_w = w
    try:
        out = _run_case(doc, case_dir, router, table, pool_n, max_stops, log, line, tourd_dir, exact_n)
    finally:
        _no_grade_w = NO_GRADE_W
    out["rules"]["noGradeWeight"] = w
    out["rules"]["noGradeWeightFrom"] = w_from
    return out


def _run_case(doc, case_dir, router, table, pool_n, max_stops, log, line, tourd_dir, exact_n) -> dict:
    max_stops_given = bool(max_stops)
    max_stops = stops_wanted(doc, max_stops)
    n_want, n_from = stop_count(doc, exact_n)
    mode = doc.get("mode") or "ride"
    A = {"lat": float(doc["from"]["lat"]), "lon": float(doc["from"]["lon"])}
    B = {"lat": float(doc["to"]["lat"]), "lon": float(doc["to"]["lon"])}
    cands = [dict(c, lat=float(c["lat"]), lon=float(c["lon"])) for c in doc["candidates"]
             if c.get("lat") is not None and c.get("lon") is not None]
    dropped = [{"id": c.get("id"), "name": c.get("name"), "kind": c.get("kind")} for c in cands if not is_place(c)]
    pool, pool_how = pick_pool(cands, pool_n)
    current = match_current(doc.get("currentStops") or [], cands)
    pts = [A, B] + [{"lat": c["lat"], "lon": c["lon"]} for c in pool] + [{"lat": s["lat"], "lon": s["lon"]} for s in current]
    # interestingNFill's candidates: ungraded places near the direct route, the best by score, as many as the table holds
    fill_note, fillers = None, []
    geom = direct_line(A, B, mode, router) if (line or router is not None) else None
    if geom is None:
        fill_note = "no direct route line: no ungraded fill"
    else:
        in_pool = {id(c) for c in pool}
        near = [c for c in cands if is_place(c) and not graded(c) and id(c) not in in_pool
                and dist_to_line_m(c, geom) <= FILL_NEAR_M]
        room = max(0, TABLE_MAX - len(pts))
        fillers = [dict(c) for c in sorted(near, key=lambda c: -float(c.get("score") or 0.0))[:room]]
        fill_note = (f"{len(near)} ungraded places within {FILL_NEAR_M:g} m of the direct route; the best {len(fillers)} "
                     f"by score went into the table ({TABLE_MAX} coordinates at most)")
        pts += [{"lat": c["lat"], "lon": c["lon"]} for c in fillers]
    if table is None:
        table = osrm_table
    try:
        mx = table(pts, mode)
    except Exception as e:  # noqa: BLE001 — refused or unreachable: estimate instead
        log(f"[seedroute] no table ({e}); times from straight lines")
        if router is None:
            from .tourroute import osrm as router_
            router = lambda p, m: (router_(p, m), "OSRM")  # noqa: E731
        path, _ = router([A, B], mode)
        mx = matrix_estimate(pts, float(path["time"]) / 1000.0, haversine_m(A["lat"], A["lon"], B["lat"], B["lon"]))
    T = fix_matrix(mx["durations"])
    Dm = fix_matrix(mx["distances"]) if mx.get("distances") else None
    a, b = 0, 1
    for k, c in enumerate(pool):
        c["i"] = 2 + k
    for k, s in enumerate(current):
        s["i"] = 2 + len(pool) + k
    for k, c in enumerate(fillers):
        c["i"] = 2 + len(pool) + len(current) + k
    snap = mx.get("snapM") or []
    off_road = [c for c in pool if mode == "ride" and len(snap) > c["i"] and snap[c["i"]] > MAX_SNAP_M]
    pool = [c for c in pool if c not in off_road]
    fillers = [c for c in fillers if not (mode == "ride" and len(snap) > c["i"] and snap[c["i"]] > MAX_SNAP_M)]
    direct_s = T[a][b]
    direct_m = Dm[a][b] if Dm else None
    spacing = max(SPACING_MIN_M, SPACING_SHARE * haversine_m(A["lat"], A["lon"], B["lat"], B["lon"]))
    out = {"case": doc.get("case") or case_dir.name, "mode": mode, "prompt": doc.get("prompt"),
           "directS": round(direct_s, 1), "directM": round(direct_m, 1) if direct_m is not None else None,
           "times": mx["source"], "timesAbout": TIMES_ABOUT, "pool": len(pool), "candidates": len(cands),
           "droppedLines": dropped, "poolFrom": pool_how, "spacingM": round(spacing),
           "offRoad": [{"id": c.get("id"), "name": c.get("name"), "snapM": round(snap[c["i"]])} for c in off_road],
           "rules": {"maxStops": max_stops, "maxStopsFrom": "given (--max-stops)" if max_stops_given else "plan.stopsWanted" if (doc.get("plan") or {}).get("stopsWanted") else "default", "stopCount": n_want, "stopCountFrom": n_from, "perKind": PER_KIND, "decay": DECAY, "gradeWeights": GRADE_W,
                     "noGradeWeight": _no_grade_w, "search": "exact (depth-first over subsets in time-to-B order, "
                     "bounded only by safe limits)"}, "alternatives": []}
    t0 = time.time()
    on_way = [c for c in pool if -ALONG_TOL <= along(c, A, B) <= 1 + ALONG_TOL]
    near_way = [c for c in pool if near_ends(c, A, B, T, a, b)]
    fill_way = on_way + [c for c in fillers if -ALONG_TOL <= along(c, A, B) <= 1 + ALONG_TOL]
    runs = ([(k, b_, 0.0, on_way) for k, b_ in BUDGETS] + [("interestingSlack", BUDGETS[0][1], START_SLACK_S, on_way),
            ("interestingPastB", BUDGETS[0][1], 0.0, pool), ("interestingN", BUDGETS[0][1], 0.0, on_way),
            ("interestingNear", BUDGETS[0][1], 0.0, near_way), ("interestingNFill", BUDGETS[0][1], 0.0, fill_way)])
    build = line_builder(A, B, mode, router, log, direct_m) if line else None
    long_walk: dict = {}  # id -> {id, name, spurM, reason}: dropped from the pool once its line shows the walk
    for key, bud, slack, cands_k in runs:
        while True:
            pool_k = [c for c in cands_k if c.get("id") not in long_walk]
            if key in ("interestingN", "interestingNFill"):
                # the fill takes only the slots the graded places cannot: N less interestingN's count
                cap = (n_want - len(next(x for x in out["alternatives"] if x["key"] == "interestingN")["stops"])
                       if key == "interestingNFill" else None)
                alt = make_alt_n(n_want, bud, pool_k, T, Dm, a, b, A, B, direct_s, spacing, len(pool) - len(on_way), key,
                                 ungraded_cap=cap)
            else:
                alt = make_alt(key, bud, slack, cands_k is on_way, pool_k, T, Dm, a, b, A, B, direct_s, max_stops,
                               spacing, len(pool) - len(on_way))
            if build is None:
                break
            build(alt)
            # Rides only: a stop the line reaches by a foot spur longer than MAX_SPUR_M each way is dropped with its
            # reason and the alternative searched again, until no chosen stop needs one.
            bad = [(st, r) for st, r in zip(alt["stops"], alt.get("reach") or [])
                   if mode == "ride" and float(r.get("spurM") or 0) > MAX_SPUR_M]
            if not bad:
                break
            for st, r in bad:
                long_walk[st["id"]] = {"id": st["id"], "name": st["name"], "spurM": round(float(r["spurM"])),
                                       "reason": f"long walk from the nearest road a car can stop on: {round(float(r['spurM']))} m"}
            log(f"[seedroute] {key}: dropped {', '.join(st['name'] for st, _ in bad)} (long walk); searched again")
        out["alternatives"].append(alt)
    out["longWalk"] = list(long_walk.values())
    out["trade"] = trade(out["alternatives"], [c for c in on_way if c.get("id") not in long_walk], T, a, b, direct_s,
                         n_want, spacing)
    if out["trade"]:
        out["trade"]["poolFrom"] = pool_how
        out["trade"]["fillNote"] = fill_note
        out["trade"]["fillersOnTheWay"] = len(fill_way) - len(on_way)
    out["searchS"] = round(time.time() - t0, 2)
    # With one or two stops wanted the budgets often pick the same places: said, not padded apart.
    for k, alt in enumerate(out["alternatives"]):
        ids = [s["id"] for s in alt["stops"]]
        same = next((o["key"] for o in out["alternatives"][:k] if [s["id"] for s in o["stops"]] == ids), None)
        if same:
            alt["sameAs"] = same
    cidx = [a] + [s["i"] for s in current] + [b]
    cur_drive = drive_of(cidx, T) if current else direct_s
    cur_m = sum(Dm[x][y] for x, y in zip(cidx, cidx[1:])) if (Dm and current) else direct_m
    cur_line, cur_req = live_line(doc.get("currentStops") or [], tourd_dir)
    out["current"] = {"interest": tour_interest(current), "driveS": round(cur_drive, 1),
                      "line": cur_line, **({"request": cur_req} if cur_req else {}),
                      "driveM": round(cur_m, 1) if cur_m is not None else None,
                      "detour": round(cur_drive / direct_s, 3) if direct_s else None,
                      "monotone": all(T[x][b] > T[y][b] for x, y in zip(cidx[:-1], cidx[1:-1])) if current else True,
                      "stops": [{"name": s.get("name"), "id": s.get("id"), "lat": s["lat"], "lon": s["lon"],
                                 "score": s.get("score"), "grade": s.get("grade"), "interest": interest(s),
                                 "matched": s["matched"], "toBS": round(T[s["i"]][b], 1)} for s in current]}
    for alt in out["alternatives"] + [out["current"]]:
        n = len(alt["stops"])
        meters = alt.get("lineM") or alt.get("driveM") or 0.0
        alt["estimates"] = estimates(float(meters), n, mode) if meters else None
    return out


def make_alt_n(n_want, bud, pool_k, T, Dm, a, b, A, B, direct_s, spacing, off_line_n, key="interestingN",
               ungraded_cap: int | None = None) -> dict:
    """interestingN (or interestingNFill, with the fillers in pool_k): the 1.4 route with exactly n_want stops; when
    none fits, the largest count that does."""
    for k in range(n_want, 0, -1):
        alt = make_alt(key, bud, 0.0, True, pool_k, T, Dm, a, b, A, B, direct_s, k, spacing, off_line_n, exact=k,
                       ungraded_cap=ungraded_cap)
        if alt["stops"]:
            break
    alt["label"] = f"Most interesting, {n_want} stops" + (", ungraded fill" if key == "interestingNFill" else "")
    if key == "interestingNFill":
        alt["ungradedStops"] = sum(1 for st in alt["stops"] if not graded(st))
        alt["ungradedSlots"] = ungraded_cap
    alt["stopsAsked"] = n_want
    alt["fits"] = len(alt["stops"]) == n_want
    if not alt["fits"]:
        alt["note"] = (f"no {n_want}-stop route fits {bud:g}x the direct drive; the largest count that fits is "
                       f"{len(alt['stops'])}" if alt["stops"] else f"no route with stops fits {bud:g}x the direct drive")
    return alt


def trade(alts: list[dict], on_way: list[dict], T, a: int, b: int, direct_s: float, n_want: int, spacing: float) -> dict:
    """The free-count route ("interesting") against the exactly-N one: stops, interest and drive of each, and, when
    N stops do not fit 1.4x, the smallest budget at which they would (min_drive_exact, up to MIN_BUDGET_CAP)."""
    by = {x["key"]: x for x in alts}
    free, nn, fill = by.get("interesting"), by.get("interestingN"), by.get("interestingNFill")
    if not free or not nn:
        return {}
    side = lambda x: {"stops": len(x["stops"]), "interest": x["interest"], "driveS": x["driveS"],  # noqa: E731
                      "driveMin": round(x["driveS"] / 60, 1), "budgetUsed": round(x["driveS"] / direct_s, 3)}
    out = {"stopsAsked": n_want, "freeCount": side(free), "exactN": side(nn),
           "interestDelta": round(nn["interest"] - free["interest"], 4), "driveDeltaS": round(nn["driveS"] - free["driveS"], 1)}
    if fill:
        out["ungradedFill"] = {**side(fill), "fits": fill.get("fits"), "ungradedStops": fill.get("ungradedStops", 0),
                               "ungradedSlots": fill.get("ungradedSlots")}
    if not nn.get("fits"):
        d = min_drive_exact(on_way, T, a, b, n_want, MIN_BUDGET_CAP * direct_s, spacing)
        out["minBudgetForN"] = round(d / direct_s, 3) if d is not None else None
        out["minDriveForNS"] = d
        if d is None:
            out["minBudgetNote"] = f"no {n_want}-stop route under {MIN_BUDGET_CAP:g}x the direct drive"
    return out


def near_ends(c: dict, A: dict, B: dict, T, a: int, b: int) -> bool:
    """interestingNear's test: on the way (along within ALONG_TOL), or past B with a drive on to B of at most
    NEAR_END_S, or behind A with a drive from A to it of at most NEAR_END_S."""
    al = along(c, A, B)
    if -ALONG_TOL <= al <= 1 + ALONG_TOL:
        return True
    return (T[c["i"]][b] if al > 1 else T[a][c["i"]]) <= NEAR_END_S


def direct_line(A: dict, B: dict, mode: str, router=None) -> list | None:
    """The direct A-to-B route's [lon, lat] points (the router handed in, else OSRM), or None."""
    try:
        if router is None:
            from .tourroute import osrm
            path = osrm([A, B], mode)
        else:
            path, _ = router([A, B], mode)
        coords = ((path or {}).get("points") or {}).get("coordinates") or []
        return [[float(x), float(y)] for x, y, *_ in coords] or None
    except Exception:  # noqa: BLE001 — no line: no fill
        return None


def dist_to_line_m(p: dict, coords: list) -> float:
    """Straight distance from p to a [lon, lat] polyline, in local metres."""
    k = math.cos(math.radians(p["lat"]))
    m = 111_320.0
    px, py = p["lon"] * k * m, p["lat"] * m
    best = math.inf
    pts = [(x * k * m, y * m) for x, y in coords]
    if len(pts) == 1:
        return math.hypot(px - pts[0][0], py - pts[0][1])
    for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
        dx, dy = x2 - x1, y2 - y1
        t = 0.0 if dx == dy == 0 else max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / (dx * dx + dy * dy)))
        best = min(best, math.hypot(px - (x1 + t * dx), py - (y1 + t * dy)))
    return best


def make_alt(key, bud, slack, on_line, pool_k, T, Dm, a, b, A, B, direct_s, max_stops, spacing, off_line_n,
             exact: int | None = None, ungraded_cap: int | None = None) -> dict:
    """One alternative: the exact choice over pool_k, its stops and totals."""
    r = choose(pool_k, T, a, b, bud * direct_s, max_stops, spacing, start_slack_s=slack, exact=exact,
               ungraded_cap=ungraded_cap)
    idx = [a] + [c["i"] for c in r["stops"]] + [b]
    stops = []
    for k, c in enumerate(r["stops"]):
        p, n = idx[k], idx[k + 2]
        stops.append({"id": c.get("id"), "name": c.get("name"), "lat": c["lat"], "lon": c["lon"], "kind": c.get("kind"),
                      "group": kind_group(c.get("kind")), "score": c.get("score"), "grade": c.get("grade"),
                      "why": c.get("why"),
                      "interest": interest(c), "addedS": round(max(0.0, T[p][c["i"]] + T[c["i"]][n] - T[p][n]), 1),
                      "toBS": round(T[c["i"]][b], 1), "along": round(along(c, A, B), 3),
                      **({"ungraded": True} if not graded(c) else {}),
                      **({"letInBySlack": True} if not T[c["i"]][b] < direct_s else {})})
    drive_m = sum(Dm[x][y] for x, y in zip(idx, idx[1:])) if Dm else None
    return {"key": key, "label": LABELS[key][0], "rule": LABELS[key][1], "budget": bud,
            **({"startSlackS": slack} if slack else {}),
            **({"alongTolerance": ALONG_TOL} if on_line else {"pastOrBehindAllowed": off_line_n}),
            "driveS": r["driveS"], "driveM": round(drive_m, 1) if drive_m is not None else None,
            "interest": r["interest"], "stops": stops,
            "excludedByMonotone": excluded_by_monotone(pool_k, T, a, b, r["stops"], bud * direct_s)}


def line_builder(A: dict, B: dict, mode: str, router, log, direct_m):
    """build(alt): the alternative's final line through engine/stopreach, in its chosen order (a foot spur where the
    road ends short, from a road a car can stop on); lineM / lineS are that line's length and time, reach each stop's
    approach. A routing failure leaves the alternative without a line."""
    from . import stopreach as SR
    real = router is None  # the public router: its road points checked too (a test's router brings none)
    if router is None:
        from .tourroute import osrm
        router = lambda p, m: (osrm(p, m), "OSRM (FOSSGIS)")  # noqa: E731

    def build(alt):
        stops = [{"id": s["id"] or f"x{k}", "title": s["name"], "lat": s["lat"], "lon": s["lon"], "s": k}
                 for k, s in enumerate(alt["stops"])]
        try:
            from .tourroute import stop_road_point
            r = SR.build(A, B, stops, mode, router=router, direct_m=direct_m, keep_order=True,
                         snap=stop_road_point if real else None)
        except Exception as e:  # noqa: BLE001
            log(f"[seedroute] {alt['key']}: no line ({type(e).__name__}: {e})")
            alt["line"] = []
            return
        alt["line"] = [[round(c[0], 6), round(c[1], 6)] for c in r["path"]["points"]["coordinates"]]
        alt["lineM"] = round(float(r["path"]["distance"]), 1)
        alt["lineS"] = round(float(r["path"]["time"]) / 1000.0, 1)
        alt["reach"] = [{"id": s["id"], "approach": s["approach"], "reachM": s["reachM"], "spurM": s["spurM"],
                         **({"road": s["road"], "avoided": s["avoided"]} if s.get("avoided") else {})} for s in r["stops"]]
    return build


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("case_dir", help="data/seed-dryrun/<case> (candidates.json in it; routes.json written there)")
    ap.add_argument("--candidates", help="another candidates file in the same shape (a stand-in)")
    ap.add_argument("--pool", type=int, default=POOL)
    ap.add_argument("--max-stops", type=int, default=None, help="the stop cap (default: plan.stopsWanted, else 7)")
    ap.add_argument("--no-line", action="store_true", help="skip the stopreach lines (no route requests)")
    ap.add_argument("--exact-n", type=int, default=None,
                    help="N for interestingN (default: the request's stopCount, else plan.stopsWanted, else 7)")
    ap.add_argument("--out", default="routes.json", help="the file written in case_dir (default routes.json)")
    a = ap.parse_args(argv)
    d = Path(a.case_dir)
    out = run_case(d, Path(a.candidates) if a.candidates else None, pool_n=a.pool, max_stops=a.max_stops,
                   line=not a.no_line, exact_n=a.exact_n)
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / (a.out + ".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(d / a.out)
    for alt in out["alternatives"]:
        print(f"{alt['key']:11} budget {alt['budget']}: {len(alt['stops'])} stops, interest {alt['interest']}, "
              f"drive {alt['driveS'] / 60:.1f} min vs {out['directS'] / 60:.1f}" + (f" (the same as {alt['sameAs']})" if alt.get("sameAs") else ""))
    t = out.get("trade") or {}
    if t:
        print(f"trade       : free count {t['freeCount']['stops']} stops, interest {t['freeCount']['interest']}, "
              f"{t['freeCount']['driveMin']} min; exactly {t['stopsAsked']}: {t['exactN']['stops']} stops, interest "
              f"{t['exactN']['interest']}, {t['exactN']['driveMin']} min"
              + (f"; {t['stopsAsked']} stops fit from {t['minBudgetForN']}x" if t.get("minBudgetForN") else
                 f"; {t['minBudgetNote']}" if t.get("minBudgetNote") else "")
              + (f"; with ungraded fill {t['ungradedFill']['stops']} stops ({t['ungradedFill']['ungradedStops']} ungraded), "
                 f"interest {t['ungradedFill']['interest']}, {t['ungradedFill']['driveMin']} min" if t.get("ungradedFill") else ""))
    c = out["current"]
    print(f"current     : {len(c['stops'])} stops, interest {c['interest']}, drive {c['driveS'] / 60:.1f} min "
          f"(x{c['detour']}), monotone {c['monotone']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
