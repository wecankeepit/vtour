"""The live route chooser (engine/routechoose.py): python -m unittest tests.test_routechoose
No network: road times are straight lines at a fixed speed (metric, so the triangle inequality holds); no lines."""
import itertools
import random
import time
import unittest

from engine import routechoose as RC
from engine import seedroute as SR
from engine.geo import haversine_m

V = 15.0  # m/s
A = {"lat": 34.0, "lon": -118.0}
B30 = {"lat": 34.0, "lon": -118.0 + 30000 / 92300}   # 30 km east: 2,000 s at 15 m/s


def lon_at(m):  # metres east of A along the line
    return -118.0 + m / 92300


def table(points, mode, timeout=None):
    return {"durations": [[haversine_m(p["lat"], p["lon"], q["lat"], q["lon"]) / V for q in points] for p in points],
            "distances": [[haversine_m(p["lat"], p["lon"], q["lat"], q["lon"]) for q in points] for p in points],
            "source": "test"}


def place(id_, m_east, m_north=0.0, score=0.8, grade="A", kind=None):
    return {"id": id_, "name": id_, "lat": 34.0 + m_north / 111320, "lon": lon_at(m_east), "kind": kind or id_,
            "score": score, "grade": grade}


def run(cands, n, B=B30, **kw):
    return RC.choose_route(cands, "ride", n, A, B, table=table, line=False, log=lambda m: None, **kw)


def brute(cands, T, a, b, budget_s, k, spacing, values, start_ok, per_kind=SR.PER_KIND):
    """Every k-subset in time-to-B order, checked one by one (reference for seedroute.choose with exact, start_ok,
    values)."""
    pool = sorted((c for c in cands if T[c["i"]][b] < T[a][b] or c["i"] in start_ok), key=lambda c: -T[c["i"]][b])
    best = None
    for combo in itertools.combinations(pool, k):
        if not all(T[x["i"]][b] > T[y["i"]][b] for x, y in zip(combo, combo[1:])):
            continue
        if not all(haversine_m(x["lat"], x["lon"], y["lat"], y["lon"]) >= spacing for x, y in zip(combo, combo[1:])):
            continue
        groups = [SR.kind_group(c.get("kind")) for c in combo]
        if not all(groups.count(g) <= per_kind for g in set(groups)):
            continue
        drive = SR.drive_of([a] + [c["i"] for c in combo] + [b], T)
        if drive > budget_s:
            continue
        seen, v = {}, 0.0
        for c in combo:
            g = SR.kind_group(c.get("kind"))
            v += values[c["i"]] * SR.DECAY ** seen.get(g, 0)
            seen[g] = seen.get(g, 0) + 1
        if best is None or v > best[0] + 1e-9 or (abs(v - best[0]) <= 1e-9 and drive < best[1] - 1e-6):
            best = (v, drive, [c["id"] for c in combo])
    return best


class Exact(unittest.TestCase):
    def test_exactly_n_with_the_start_allowance_and_values_matches_brute_force(self):
        for seed in range(10):
            rnd = random.Random(seed)
            cands = [{"id": f"c{k}", "name": f"C{k}", "lat": 34.0 + rnd.uniform(-0.03, 0.03),
                      "lon": -118.0 + rnd.uniform(-0.02, 0.11), "kind": rnd.choice(["church", "museum", "park", "bridge"]),
                      "score": rnd.random()} for k in range(11)]
            pts = [A, {"lat": 34.0, "lon": -117.9}] + cands
            T = [[haversine_m(p["lat"], p["lon"], q["lat"], q["lon"]) / V for q in pts] for p in pts]
            for k, c in enumerate(cands):
                c["i"] = 2 + k
            values = {c["i"]: round(rnd.random(), 4) for c in cands}
            start_ok = {c["i"] for c in cands if T[0][c["i"]] <= 240}
            for bud in (1.1, 1.4, 2.0):
                for n in (1, 3, 4):
                    got = SR.choose(cands, T, 0, 1, bud * T[0][1], spacing_m=500.0, exact=n, start_ok=start_ok,
                                    values=values)
                    ref = brute(cands, T, 0, 1, bud * T[0][1], n, 500.0, values, start_ok)
                    if ref is None:
                        self.assertEqual(got["stops"], [], (seed, bud, n))
                    else:
                        self.assertEqual([c["id"] for c in got["stops"]], ref[2], (seed, bud, n))
                        self.assertAlmostEqual(got["interest"], ref[0], places=4)

    def test_the_offered_three_hit_n_and_the_default_is_most_interesting(self):
        cands = [place(f"p{k}", 3000 + 3000 * k, (-1) ** k * 400, score=0.5 + 0.04 * k) for k in range(9)]
        out = run(cands, 4)
        self.assertEqual(out["defaultKey"], "interesting")
        self.assertEqual([a["key"] for a in out["alternatives"]][:3], ["interesting", "balanced", "direct"])
        for alt in out["alternatives"][:3]:
            self.assertEqual(len(alt["stops"]), 4, alt["key"])
            self.assertTrue(alt["fits"])
            self.assertIn("Exactly 4 stops", alt["rule"])
            self.assertIn("4 min's drive past B", alt["rule"])
        self.assertNotIn("mayPassB", [a["key"] for a in out["alternatives"]], "a diagnostic, never offered")
        self.assertIn("mayPassB", out["diagnostics"])
        self.assertEqual(out["stopCount"], 4)


class Stretch(unittest.TestCase):
    def test_n_stops_shown_at_the_smallest_budget_that_fits_with_a_note(self):
        # four places far off the line: 4 stops need about 1.6x
        cands = [place(f"p{k}", 6000 * (k + 1), (-1) ** k * 6000) for k in range(4)]
        out = run(cands, 4)
        alts = {a["key"]: a for a in out["alternatives"]}
        i = alts["interesting"]
        self.assertEqual(len(i["stops"]), 4)
        self.assertFalse(i["fits"])
        pts = [A, B30] + cands
        T = [[haversine_m(p["lat"], p["lon"], q["lat"], q["lon"]) / V for q in pts] for p in pts]
        need = SR.drive_of([0, 2, 3, 4, 5, 1], T) / T[0][1]
        self.assertGreater(need, 1.4)
        self.assertLess(need, 2.0)
        self.assertAlmostEqual(i["stretchedTo"], need, delta=0.002)
        self.assertEqual(i["note"], f"4 stops need {i['stretchedTo']:.2f}x; shown at that")
        self.assertEqual(alts["direct"].get("sameAs"), "interesting", "all three stretch to the same smallest budget")

    def test_beyond_the_ceiling_the_largest_count_that_fits_and_why(self):
        cands = [place(f"p{k}", 6000 * (k + 1), (-1) ** k * 14000) for k in range(4)]  # far out: over 2x for 4
        out = run(cands, 4)
        i = out["alternatives"][0]
        self.assertFalse(i["fits"])
        self.assertLess(len(i["stops"]), 4)
        self.assertIn("4 stops would need more than 2x the direct drive", i["note"])
        self.assertIn(f"{len(i['stops'])} is the most that fit 1.4x", i["note"])


class Ends(unittest.TestCase):
    def test_240_s_past_b_and_behind_a(self):
        inside = place("mid", 15000, score=0.3, grade="C")
        past_ok = place("pastB-200s", 33000)          # 3 km past B: 200 s on to B
        past_far = place("pastB-300s", 34500)         # 4.5 km past: 300 s
        behind_ok = place("behindA-200s", -3000)      # 3 km behind A: 200 s from A
        behind_far = place("behindA-300s", -4500)
        for c, ok in ((past_ok, True), (past_far, False), (behind_ok, True), (behind_far, False)):
            out = run([inside, c], 1)
            got = [s["id"] for s in out["alternatives"][0]["stops"]]
            self.assertEqual(got == [c["id"]], ok, (c["id"], got))
            if not ok:
                self.assertIn(c["id"], [p["id"] for p in out["dropped"]["pastEnds"]])
            if c["id"].startswith("pastB"):
                self.assertIn(c["id"], [s["id"] for s in out["diagnostics"]["mayPassB"]["stops"]], "the diagnostic ignores the ends")
        # behind A by road (farther from B than A) yet first: the allowance replaces the start tolerance
        out = run([behind_ok, place("on", 20000, score=0.5)], 2)
        self.assertEqual([s["id"] for s in out["alternatives"][0]["stops"]], ["behindA-200s", "on"])


class Position(unittest.TestCase):
    def test_equal_evidence_goes_to_the_stop_in_the_right_place(self):
        near_a = place("near-A", 3000, kind="restaurant")
        near_b = place("near-B", 27000, kind="restaurant")
        for pos, want in (("end", "near-B"), ("start", "near-A")):
            out = run([near_a, near_b], 1, plan={"position": pos})
            self.assertEqual(out["alternatives"][0]["stops"][0]["id"], want, pos)
            self.assertEqual(out["position"], pos)
        # much better evidence at the wrong end still wins
        strong_a = dict(near_a, score=0.95)
        weak_b = dict(near_b, score=0.5, grade="C")
        out = run([strong_a, weak_b], 1, plan={"position": "end"})
        self.assertEqual(out["alternatives"][0]["stops"][0]["id"], "near-A")
        self.assertAlmostEqual(RC.position_weight(1.0, "end"), 1.0)
        self.assertAlmostEqual(RC.position_weight(0.0, "end"), RC.POSITION_FLOOR)
        self.assertAlmostEqual(RC.position_weight(0.5, "middle"), 1.0)
        self.assertAlmostEqual(RC.position_weight(0.0, "middle"), RC.POSITION_FLOOR)
        self.assertEqual(RC.position_weight(0.2, None), 1.0)

    def test_the_count_comes_from_the_plan_then_the_request_then_seven(self):
        self.assertEqual(RC.stop_target(7, {"stopsWanted": 1})[0], 1)
        self.assertEqual(RC.stop_target(5, {})[0], 5)
        self.assertEqual(RC.stop_target(None, None)[0], 7)


class TimeLimit(unittest.TestCase):
    def test_a_failing_table_falls_back_to_straight_lines_and_says_so(self):
        def bad(points, mode, timeout=None):
            raise TimeoutError("read timed out")

        def router(points, mode):
            return ({"time": 2000 * 1000.0, "distance": 30000.0, "points": {"coordinates": []}}, "test")
        cands = [place(f"p{k}", 3000 + 3000 * k, 300) for k in range(5)]
        out = RC.choose_route(cands, "ride", 3, A, B30, table=bad, router=router, line=False, log=lambda m: None)
        self.assertTrue(any("estimated from straight lines" in n and "TimeoutError" in n for n in out["notes"]))
        self.assertEqual(len(out["alternatives"][0]["stops"]), 3)

    def test_the_search_stops_at_the_deadline_with_the_best_so_far(self):
        rnd = random.Random(1)
        cands = [{"id": f"c{k}", "name": f"C{k}", "lat": 34.0 + rnd.uniform(-0.02, 0.02), "lon": lon_at(rnd.uniform(0, 30000)),
                  "kind": f"k{k}", "score": rnd.random(), "grade": "A"} for k in range(60)]
        t0 = time.monotonic()
        ticks = SR.DEADLINE_TICKS
        SR.DEADLINE_TICKS = 1  # look at the clock at every node
        try:
            out = run(cands, 7, time_limit_s=0.0)
        finally:
            SR.DEADLINE_TICKS = ticks
        self.assertLess(time.monotonic() - t0, 30.0)
        self.assertTrue(any("time limit" in n for n in out["notes"]), out["notes"])
        self.assertTrue(out["alternatives"])


class ForRequest(unittest.TestCase):
    """choose_for_request: the request's data in (contract version 1), the contract's keys out, nothing on disk."""

    @staticmethod
    def router(points, mode):
        m = sum(haversine_m(p["lat"], p["lon"], q["lat"], q["lon"]) for p, q in zip(points, points[1:]))
        coords = []
        for p, q in zip(points, points[1:]):  # many points a leg, so the line needs thinning
            coords += [[p["lon"] + (q["lon"] - p["lon"]) * t / 60, p["lat"] + (q["lat"] - p["lat"]) * t / 60] for t in range(60)]
        coords.append([points[-1]["lon"], points[-1]["lat"]])
        return {"distance": m, "time": m / V * 1000, "points": {"coordinates": coords}, "details": {}}, "test"

    def doc(self, rows, **kw):
        return {"fromResolved": {"lat": A["lat"], "lng": A["lon"]}, "toResolved": B30, "mode": "ride", "stopCount": 3,
                "seed": {"mode": "area", "plan": {"stopsWanted": None, "position": None}, "noGradeValue": 0.4},
                "candidates": rows, **kw}

    def rows(self):
        out = []
        for k in range(6):
            r = place(f"p{k}", 4000 + 4500 * k, (-1) ** k * 500, score=0.5 + 0.05 * k)
            r["title"] = r.pop("name")
            r["s"] = 4000 + 4500 * k
            out.append(r)
        return out

    def test_the_request_part_carries_the_contracts_keys_only(self):
        import builtins
        real_open = builtins.open
        builtins.open = lambda *a, **k: (_ for _ in ()).throw(AssertionError(f"opened {a[0]}"))
        try:
            out = RC.choose_for_request(self.doc(self.rows()), router=self.router, table=table, log=lambda m: None)
        finally:
            builtins.open = real_open
        req = out["request"]
        self.assertEqual(req["defaultKey"], "interesting")
        self.assertEqual(req["alternatives"][0]["key"], "interesting")
        ids = {r["id"] for r in self.rows()}
        for alt in req["alternatives"]:
            self.assertEqual(tuple(alt), RC.REQUEST_KEYS)
            self.assertEqual(len(alt["stops"]), 3)
            self.assertTrue(set(alt["stops"]) <= ids)
            self.assertLessEqual(len(alt["line"]), RC.REQUEST_LINE_POINTS)
            self.assertGreater(len(alt["line"]), 2)
            # contract 1.1: no arrays inside arrays (Firestore), points as route.line's {lat, lon}
            for pt in alt["line"]:
                self.assertEqual(set(pt), {"lat", "lon"})
                self.assertIsInstance(pt["lat"], float)
            self.assertFalse(any(isinstance(v, list) and any(isinstance(x, list) for x in v)
                                 for v in alt.values() if isinstance(v, list)), "no nested arrays")
            self.assertEqual(alt["line"][0], {"lat": A["lat"], "lon": A["lon"]})
        full = out["alternatives"][0]["line"]
        self.assertIsInstance(full[0], list, "the bucket's full output keeps [lon, lat]")
        self.assertEqual(out["rules"]["noGradeWeight"], 0.4, "seed.noGradeValue")
        self.assertEqual(out["sFrom"], "the rows' s")
        self.assertEqual(out["alternatives"][0]["stops"][0]["title"], out["alternatives"][0]["stops"][0]["name"])

    def test_twins_are_left_out_and_named_and_the_s_order_is_checked(self):
        rows = self.rows()
        out = RC.choose_for_request(self.doc(rows), router=self.router, table=table, line=False, log=lambda m: None)
        req = out["request"]["alternatives"]
        keys = [a["key"] for a in req]
        for alt in out["alternatives"]:
            if alt.get("sameAs"):
                self.assertNotIn(alt["key"], keys)
                kept = next(a for a in req if a["key"] == alt["sameAs"])
                self.assertIn(alt["label"], kept["note"])
        self.assertFalse(out["alternatives"][0]["sOrderDiffers"], "along the line, drive order is s order")
        # a stop whose s puts it first though it is driven last
        rows[5]["s"] = 0
        out = RC.choose_for_request(self.doc(rows), router=self.router, table=table, line=False, log=lambda m: None)
        alt = next(a for a in out["alternatives"] if "p5" in [s_["id"] for s_ in a["stops"]])
        self.assertTrue(alt["sOrderDiffers"])
        self.assertEqual(alt["sOrder"][0], "p5")
        self.assertGreater(alt["sOrderDriveS"], alt["driveS"], "visiting it first costs more")
        self.assertLessEqual(len(RC._thin_to([[x, 0] for x in range(1000)], 200)), 200)

    def test_s_measured_on_the_route_line_when_the_rows_have_none(self):
        rows = self.rows()
        for r in rows:
            del r["s"]
        line = [{"lat": A["lat"], "lon": lon_at(m)} for m in range(0, 30001, 1000)]
        out = RC.choose_for_request(self.doc(rows, route={"line": line}), table=table, line=False, log=lambda m: None)
        self.assertEqual(out["sFrom"], "measured on the request's route line")
        self.assertFalse(out["alternatives"][0]["sOrderDiffers"])
        s_, how = RC._s_of(rows, line, A, B30)
        self.assertAlmostEqual(s_["p2"], 13000, delta=30)


if __name__ == "__main__":
    unittest.main()
