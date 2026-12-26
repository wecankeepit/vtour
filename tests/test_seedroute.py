"""The seeding dry run's route chooser (engine/seedroute.py): python -m unittest tests.test_seedroute
No network: the road times are straight lines at a fixed speed (metric, so the triangle inequality holds)."""
import json
import random
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from engine import seedroute as SR
from engine.geo import haversine_m

V = 15.0  # m/s


def case(n, seed, kinds=("church", "museum", "castle", "park", "bridge")):
    rnd = random.Random(seed)
    A = {"lat": 34.0, "lon": -118.0}
    B = {"lat": 34.0, "lon": -117.9}
    cands = [{"id": f"c{k}", "name": f"C{k}", "lat": 34.0 + rnd.uniform(-0.03, 0.03), "lon": -118.0 + rnd.uniform(-0.01, 0.11),
              "kind": rnd.choice(kinds), "score": round(rnd.uniform(0.3, 1.0), 3), "grade": rnd.choice(["A", "B", "C", None])}
             for k in range(n)]
    pts = [A, B] + cands
    T = [[haversine_m(p["lat"], p["lon"], q["lat"], q["lon"]) / V for q in pts] for p in pts]
    for k, c in enumerate(cands):
        c["i"] = 2 + k
    return A, B, cands, T


class Exact(unittest.TestCase):
    def test_the_search_matches_brute_force(self):
        for seed in range(12):
            A, B, cands, T = case(10, seed)
            for bud in (1.05, 1.2, 1.4, 2.0):
                for cap in (2, 3, 7):
                    got = SR.choose(cands, T, 0, 1, bud * T[0][1], max_stops=cap, spacing_m=500.0)
                    ref = SR.brute(cands, T, 0, 1, bud * T[0][1], max_stops=cap, spacing_m=500.0)
                    self.assertAlmostEqual(got["interest"], ref["interest"], places=6, msg=(seed, bud, cap))
                    self.assertEqual([c["id"] for c in got["stops"]], [c["id"] for c in ref["stops"]], (seed, bud, cap))

    def test_monotone_budget_and_caps(self):
        for seed in range(8):
            A, B, cands, T = case(25, seed)
            for bud in (1.05, 1.2, 1.4):
                r = SR.choose(cands, T, 0, 1, bud * T[0][1], max_stops=7, spacing_m=500.0)
                idx = [0] + [c["i"] for c in r["stops"]] + [1]
                to_b = [T[i][1] for i in idx]
                self.assertTrue(all(x > y for x, y in zip(to_b, to_b[1:])), "each stop nearer B than the one before")
                self.assertLessEqual(SR.drive_of(idx, T), bud * T[0][1] + 1e-6, "within the budget")
                self.assertAlmostEqual(r["driveS"], SR.drive_of(idx, T), places=0)
                self.assertLessEqual(len(r["stops"]), 7)
                groups = [SR.kind_group(c["kind"]) for c in r["stops"]]
                self.assertTrue(all(groups.count(g) <= SR.PER_KIND for g in groups), "at most PER_KIND of a group")
                for x, y in zip(r["stops"], r["stops"][1:]):
                    self.assertGreaterEqual(haversine_m(x["lat"], x["lon"], y["lat"], y["lon"]), 500.0)
                self.assertAlmostEqual(r["interest"], SR.tour_interest(r["stops"]), places=6)
            r2 = SR.choose(cands, T, 0, 1, 3.0 * T[0][1], max_stops=2, spacing_m=500.0)
            self.assertEqual(len(r2["stops"]), 2, "a looser budget still stops at the cap")

    def test_a_stop_behind_the_start_is_never_taken_and_is_named(self):
        A, B, cands, T = case(6, 3)
        star = {"id": "star", "name": "Behind A", "lat": 34.0, "lon": -118.004, "kind": "museum", "score": 1.0, "grade": "A"}
        pts = [A, B] + cands + [star]
        T = [[haversine_m(p["lat"], p["lon"], q["lat"], q["lon"]) / V for q in pts] for p in pts]
        star["i"] = len(pts) - 1
        allc = cands + [star]
        r = SR.choose(allc, T, 0, 1, 1.4 * T[0][1], spacing_m=500.0)
        self.assertNotIn("star", [c["id"] for c in r["stops"]])
        ex = SR.excluded_by_monotone(allc, T, 0, 1, r["stops"], 1.4 * T[0][1])
        self.assertEqual(ex["id"], "star")
        self.assertIn("behind the start", ex["why"])


class Interest(unittest.TestCase):
    def test_grade_weights_and_diminishing_kinds(self):
        self.assertEqual(SR.interest({"score": 0.8, "grade": "A"}), 0.8)
        self.assertEqual(SR.interest({"score": 0.8, "grade": "C"}), 0.48)
        self.assertEqual(SR.interest({"score": 0.8, "grade": None}), 0.36)   # no grade is not a C (0.45)
        self.assertLess(SR.interest({"score": 0.8, "grade": None}), SR.interest({"score": 0.8, "grade": "C"}))
        self.assertLess(SR.interest({"score": 0.8, "grade": None}), SR.interest({"score": 0.8, "grade": "B"}))
        self.assertEqual(SR.interest({"score": 0.8, "grade": 7}), 0.56)   # 0-10
        self.assertEqual(SR.kind_group("Catholic church building"), "worship")
        self.assertEqual(SR.kind_group("castle"), "fortification")
        two = [{"score": 1.0, "grade": "A", "kind": "church"}, {"score": 1.0, "grade": "A", "kind": "chapel"}]
        self.assertAlmostEqual(SR.tour_interest(two), 1.0 + SR.DECAY)
        self.assertEqual(SR.kind_group("christian place of worship"), "worship")
        self.assertFalse(SR.is_place({"kind": "road"}))
        self.assertFalse(SR.is_place({"kind": "railway line"}))
        self.assertTrue(SR.is_place({"kind": "railway station"}))


class Pool(unittest.TestCase):
    def test_graded_only_when_there_are_enough_grades(self):
        cands = [{"id": f"g{k}", "kind": "museum", "score": 0.3, "grade": "B"} for k in range(5)]
        cands += [{"id": f"u{k}", "kind": "museum", "score": 0.9, "grade": None} for k in range(5)]
        cands.append({"id": "road", "kind": "road", "score": 1.0, "grade": "A"})
        pool, how = SR.pick_pool(cands, 5)
        self.assertEqual(sorted(c["id"] for c in pool), [f"g{k}" for k in range(5)])
        self.assertIn("graded only", how)
        pool, how = SR.pick_pool(cands, 6)   # too few grades: all places, the ungraded at 0.6 (0.54 > 0.255)
        self.assertEqual([c["id"] for c in pool][:5], [f"u{k}" for k in range(5)])
        self.assertNotIn("road", [c["id"] for c in pool])
        self.assertIn("all places", how)


class Case(unittest.TestCase):
    def test_a_case_writes_the_agreed_shape(self):
        A, B, cands, T = case(15, 5)
        cur = [{"name": cands[3]["name"], "lat": cands[3]["lat"], "lon": cands[3]["lon"]},
               {"name": "somewhere else", "lat": 34.02, "lon": -117.95}]
        doc = {"case": "t", "mode": "ride", "prompt": "", "from": dict(A, label="A"), "to": dict(B, label="B"),
               "candidates": [{k: v for k, v in c.items() if k != "i"} for c in cands], "currentStops": cur}
        doc["candidates"].append({"id": "road1", "name": "Route 66", "lat": 34.0, "lon": -117.95, "kind": "road",
                                  "score": 0.99, "grade": "A"})

        def table(points, mode):
            return {"durations": [[haversine_m(p["lat"], p["lon"], q["lat"], q["lon"]) / V for q in points] for p in points],
                    "distances": [[haversine_m(p["lat"], p["lon"], q["lat"], q["lon"]) * 1.3 for q in points] for p in points],
                    "source": "test"}

        def router(points, mode):
            m = sum(haversine_m(p["lat"], p["lon"], q["lat"], q["lon"]) for p, q in zip(points, points[1:]))
            return {"distance": m, "time": m / V * 1000, "points": {"coordinates": [[p["lon"], p["lat"]] for p in points]},
                    "details": {}}, "test"
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "candidates.json").write_text(json.dumps(doc), encoding="utf-8")
            out = SR.run_case(Path(d), table=table, router=router, log=lambda m: None)
        self.assertEqual([a["key"] for a in out["alternatives"]], list(SR.ORDER))
        self.assertTrue(all(a["label"] and a["rule"] for a in out["alternatives"]))
        for alt in out["alternatives"][:4]:  # no overshoot in the main three and the start-tolerance one
            for s_ in alt["stops"]:
                self.assertTrue(-SR.ALONG_TOL <= s_["along"] <= 1 + SR.ALONG_TOL, alt["key"])
            self.assertIn("2%", alt["rule"])
        self.assertGreaterEqual(out["alternatives"][4]["interest"], out["alternatives"][0]["interest"])  # may pass B
        self.assertEqual(out["alternatives"][3]["startSlackS"], SR.START_SLACK_S)
        self.assertGreaterEqual(out["alternatives"][3]["interest"], out["alternatives"][0]["interest"])
        self.assertEqual(set(out["timesAbout"]), {"driveS", "lineS"})
        self.assertEqual(out["droppedLines"], [{"id": "road1", "name": "Route 66", "kind": "road"}])
        self.assertEqual(set(out) >= {"case", "directS", "directM", "alternatives", "current"}, True)
        i, b_, dct, *_ = out["alternatives"]
        self.assertEqual(len(out["alternatives"]), len(SR.ORDER))
        self.assertGreaterEqual(i["interest"], b_["interest"])
        self.assertGreaterEqual(b_["interest"], dct["interest"])
        for alt in out["alternatives"]:
            self.assertLessEqual(alt["driveS"], alt["budget"] * out["directS"] + 1e-6)
            self.assertTrue(alt["line"] and all(len(c) == 2 for c in alt["line"]))
            for s in alt["stops"]:
                self.assertEqual(set(s) >= {"id", "name", "lat", "lon", "score", "grade", "addedS", "toBS"}, True)
            self.assertEqual(set(alt["estimates"]) >= {"streetViewLoads", "droneMin", "airgpuUsd"}, True)
        cu = out["current"]
        self.assertEqual([s["matched"] for s in cu["stops"]], [True, False])
        self.assertEqual(set(cu) >= {"interest", "driveS", "driveM", "stops"}, True)


class Wanted(unittest.TestCase):
    def test_the_plans_stops_wanted_caps_and_coinciding_alternatives_are_said(self):
        self.assertEqual(SR.stops_wanted({"plan": {"stopsWanted": 2}}), 2)
        self.assertEqual(SR.stops_wanted({"plan": {}}), SR.MAX_STOPS)
        self.assertEqual(SR.stops_wanted({}), SR.MAX_STOPS)
        self.assertEqual(SR.stops_wanted({"plan": {"stopsWanted": 2}}, 4), 4)
        A, B, cands, T = case(12, 2)
        doc = {"case": "dinner", "mode": "ride", "from": A, "to": B, "plan": {"stopsWanted": 1},
               "candidates": [{k: v for k, v in c.items() if k != "i"} for c in cands]}
        # one place far better than the rest, on the way: every budget picks it
        doc["candidates"][0].update(score=1.0, grade="A", lat=34.0005, lon=-117.95, kind="restaurant")

        def table(points, mode):
            return {"durations": [[haversine_m(p["lat"], p["lon"], q["lat"], q["lon"]) / V for q in points] for p in points],
                    "distances": None, "source": "test"}
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "candidates.json").write_text(json.dumps(doc), encoding="utf-8")
            out = SR.run_case(Path(d), table=table, log=lambda m: None, line=False)
        self.assertEqual(out["rules"]["maxStops"], 1)
        self.assertTrue(all(len(a["stops"]) <= 1 for a in out["alternatives"]))
        self.assertEqual([a.get("sameAs") for a in out["alternatives"]],
                         [None] + ["interesting"] * (len(SR.ORDER) - 1))

    def test_a_slack_lets_a_first_stop_behind_the_start_and_marks_it(self):
        A, B, cands, T = case(6, 3)
        star = {"id": "star", "name": "Beside A", "lat": 34.0, "lon": -118.0008, "kind": "museum", "score": 1.0, "grade": "A"}
        doc = {"case": "s", "mode": "ride", "from": A, "to": B,
               "candidates": [{k: v for k, v in c.items() if k != "i"} for c in cands] + [star]}

        def table(points, mode):
            return {"durations": [[haversine_m(p["lat"], p["lon"], q["lat"], q["lon"]) / V for q in points] for p in points],
                    "distances": None, "source": "test"}
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "candidates.json").write_text(json.dumps(doc), encoding="utf-8")
            out = SR.run_case(Path(d), table=table, log=lambda m: None, line=False)
        strict, slack = out["alternatives"][0], out["alternatives"][3]
        self.assertNotIn("star", [s["id"] for s in strict["stops"]])
        star_stop = next(s for s in slack["stops"] if s["id"] == "star")
        self.assertTrue(star_stop.get("letInBySlack"))
        for s in slack["stops"]:  # marked exactly when not nearer B than A
            self.assertEqual(bool(s.get("letInBySlack")), not s["toBS"] < out["directS"])

    def test_a_walkable_length_is_noted(self):
        self.assertIn("walkable threshold", SR.estimates(19800.0, 5, "ride")["note"])
        self.assertNotIn("note", SR.estimates(23100.0, 7, "ride"))


class OnTheWay(unittest.TestCase):
    def test_along_and_the_no_overshoot_alternative(self):
        A, B = {"lat": 34.0, "lon": -118.0}, {"lat": 34.0, "lon": -117.9}
        self.assertAlmostEqual(SR.along({"lat": 34.0, "lon": -117.95}, A, B), 0.5)
        self.assertAlmostEqual(SR.along({"lat": 34.05, "lon": -117.95}, A, B), 0.5)   # off to the side: still 0.5
        self.assertGreater(SR.along({"lat": 34.0, "lon": -117.85}, A, B), 1.0)        # past B
        self.assertLess(SR.along({"lat": 34.0, "lon": -118.01}, A, B), 0.0)           # behind A
        # a star past B (reachable by road time: nearer B than A) is taken only by "interestingPastB"
        A, B, cands, T = case(8, 6)
        star = {"id": "star", "name": "Past B", "lat": 34.0, "lon": -117.885, "kind": "museum", "score": 1.0, "grade": "A"}
        doc = {"case": "w", "mode": "ride", "from": A, "to": B,
               "candidates": [{k: v for k, v in c.items() if k != "i"} for c in cands] + [star]}

        def table(points, mode):
            return {"durations": [[haversine_m(p["lat"], p["lon"], q["lat"], q["lon"]) / V for q in points] for p in points],
                    "distances": None, "source": "test"}
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "candidates.json").write_text(json.dumps(doc), encoding="utf-8")
            out = SR.run_case(Path(d), table=table, log=lambda m: None, line=False)
        alts = {a["key"]: a for a in out["alternatives"]}
        self.assertIn("star", [s["id"] for s in alts["interestingPastB"]["stops"]])
        for k in ("interesting", "balanced", "direct", "interestingSlack"):
            self.assertNotIn("star", [s["id"] for s in alts[k]["stops"]], k)
        self.assertEqual(alts["interestingPastB"]["label"], "Most interesting, may pass B")
        # exact on its own pool: brute force over the same on-the-way places agrees
        pool = [dict(c, i=2 + k) for k, c in enumerate(doc["candidates"])]
        pts = [A, B] + doc["candidates"]
        T2 = [[haversine_m(p["lat"], p["lon"], q["lat"], q["lon"]) / V for q in pts] for p in pts]
        on = [c for c in pool if -SR.ALONG_TOL <= SR.along(c, A, B) <= 1 + SR.ALONG_TOL]
        sp = max(SR.SPACING_MIN_M, SR.SPACING_SHARE * haversine_m(A["lat"], A["lon"], B["lat"], B["lon"]))
        got = SR.choose(on, T2, 0, 1, 1.4 * T2[0][1], 7, sp)
        ref = SR.brute(on, T2, 0, 1, 1.4 * T2[0][1], 7, sp)
        self.assertEqual([c["id"] for c in got["stops"]], [c["id"] for c in ref["stops"]])


class OffRoad(unittest.TestCase):
    def test_a_place_far_from_any_road_is_dropped_and_listed(self):
        A, B, cands, T = case(8, 4)
        doc = {"case": "o", "mode": "ride", "from": A, "to": B,
               "candidates": [{k: v for k, v in c.items() if k != "i"} for c in cands]}
        doc["candidates"][0].update(score=1.0, grade="A", name="Cabin ruins")

        def table(points, mode):
            snap = [0.0] * len(points)
            for k, p in enumerate(points):
                if (p["lat"], p["lon"]) == (doc["candidates"][0]["lat"], doc["candidates"][0]["lon"]):
                    snap[k] = 2832.9
            return {"durations": [[haversine_m(p["lat"], p["lon"], q["lat"], q["lon"]) / V for q in points] for p in points],
                    "distances": None, "source": "test", "snapM": snap}
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "candidates.json").write_text(json.dumps(doc), encoding="utf-8")
            out = SR.run_case(Path(d), table=table, log=lambda m: None, line=False)
        self.assertEqual([x["name"] for x in out["offRoad"]], ["Cabin ruins"])
        self.assertFalse(any(s["name"] == "Cabin ruins" for alt in out["alternatives"] for s in alt["stops"]))


class CurrentLine(unittest.TestCase):
    def test_the_live_tours_line_found_by_its_stops_and_thinned(self):
        with tempfile.TemporaryDirectory() as d:
            t = Path(d) / "tourd"
            (t / "other").mkdir(parents=True)
            (t / "other" / "stops.json").write_text(json.dumps([{"title": "Elsewhere"}]), encoding="utf-8")
            (t / "live").mkdir()
            (t / "live" / "stops.json").write_text(json.dumps([{"title": "Leuktron Castle"}, {"title": "Mani Folklore"}]),
                                                   encoding="utf-8")
            coords = [[22.2 + k * 1e-4, 36.8, 10.0] for k in range(1000)]
            (t / "live" / "route-go.json").write_text(json.dumps({"path": {"points": {"coordinates": coords}}}), encoding="utf-8")
            line, req = SR.live_line([{"name": "Mani Folklore"}, {"name": "Leuktron Castle"}], t)
            self.assertEqual(req, "live")
            self.assertTrue(350 <= len(line) <= SR.LINE_POINTS)
            self.assertEqual((line[0], line[-1]), ([22.2, 36.8], [round(22.2 + 999e-4, 6), 36.8]))
            self.assertTrue(all(len(c) == 2 for c in line))
            self.assertEqual(SR.live_line([{"name": "Nowhere"}], t), ([], None))
            # the same stops in another request, published (library done) though older: that one is the live line
            (t / "published").mkdir()
            (t / "published" / "stops.json").write_text((t / "live" / "stops.json").read_text(encoding="utf-8"), encoding="utf-8")
            (t / "published" / "route-go.json").write_text(json.dumps({"path": {"points": {"coordinates": coords[:10]}}}),
                                                           encoding="utf-8")
            (t / "published" / "tourgen").mkdir()
            (t / "published" / "tourgen" / "state.json").write_text(json.dumps({"stages": {"library": {"state": "done"}}}),
                                                                   encoding="utf-8")
            self.assertEqual(SR.live_line([{"name": "Leuktron Castle"}, {"name": "Mani Folklore"}], t)[1], "published")

    def test_current_stops_match_by_name_not_by_nearness_alone(self):
        cands = [{"id": "r", "name": "The State", "lat": 34.1, "lon": -118.0, "score": 0.8, "grade": "D", "kind": "restaurant"},
                 {"id": "b", "name": "Colorado Street Bridge", "lat": 34.2, "lon": -118.0, "score": 0.5, "grade": "B", "kind": "bridge"}]
        cur = [{"name": "California State Route 66", "lat": 34.1003, "lon": -118.0},           # 33 m from the restaurant
               {"name": "Colorado Street Bridge (Pasadena, California)", "lat": 34.2002, "lon": -118.0}]
        m = SR.match_current(cur, cands)
        self.assertEqual([x["matched"] for x in m], [False, True])
        self.assertEqual(m[1]["matchedName"], "Colorado Street Bridge")

    def test_off_road_applies_to_rides_only(self):
        A, B, cands, T = case(8, 4)
        doc = {"case": "o", "mode": "walk", "from": A, "to": B,
               "candidates": [{k: v for k, v in c.items() if k != "i"} for c in cands]}

        def table(points, mode):
            return {"durations": [[haversine_m(p["lat"], p["lon"], q["lat"], q["lon"]) / V for q in points] for p in points],
                    "distances": None, "source": "test", "snapM": [5000.0] * len(points)}
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "candidates.json").write_text(json.dumps(doc), encoding="utf-8")
            out = SR.run_case(Path(d), table=table, log=lambda m: None, line=False, tourd_dir=Path(d) / "none")
        self.assertEqual(out["offRoad"], [])


class LongWalk(unittest.TestCase):
    @mock.patch("engine.stopreach.FOOT_SPURS", True)   # the foot spurs of before 2026-11-30 (JE_FOOT_SPURS=1): no spur, no long walk
    def test_a_stop_with_a_long_walk_is_dropped_and_the_alternative_searched_again(self):
        A, B, cands, T = case(10, 7)
        doc = {"case": "lw", "mode": "ride", "from": A, "to": B,
               "candidates": [{k: v for k, v in c.items() if k != "i"} for c in cands]}
        bridge = {"id": "bridge", "name": "Railroad Bridge", "lat": 34.0, "lon": -117.95, "kind": "bridge", "score": 1.0, "grade": "A"}
        doc["candidates"].append(bridge)

        def table(points, mode):
            return {"durations": [[haversine_m(p["lat"], p["lon"], q["lat"], q["lon"]) / V for q in points] for p in points],
                    "distances": None, "source": "test"}

        def router(points, mode):
            # the road ends 1.6 km short of the bridge on foot; elsewhere at the place
            end = points[-1]
            if mode == "walk" and abs(end["lon"] + 117.95) < 1e-9:
                pts = [points[0], {"lat": end["lat"] + 0.0144, "lon": end["lon"]}, end]
            else:
                pts = points
            m = sum(haversine_m(p["lat"], p["lon"], q["lat"], q["lon"]) for p, q in zip(pts, pts[1:]))
            if mode == "ride" and abs(end["lon"] + 117.95) < 1e-9:  # the car stops 30 m from the bridge
                pts = points[:-1] + [{"lat": end["lat"] + 0.0003, "lon": end["lon"]}]
            return {"distance": m, "time": m / V * 1000, "points": {"coordinates": [[p["lon"], p["lat"]] for p in pts]},
                    "details": {}}, "test"
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "candidates.json").write_text(json.dumps(doc), encoding="utf-8")
            out = SR.run_case(Path(d), table=table, router=router, log=lambda m: None, tourd_dir=Path(d) / "none")
        self.assertEqual([x["id"] for x in out["longWalk"]], ["bridge"])
        self.assertIn("long walk from the nearest road a car can stop on", out["longWalk"][0]["reason"])
        for alt in out["alternatives"]:
            self.assertNotIn("bridge", [s["id"] for s in alt["stops"]], alt["key"])
            self.assertTrue(all(float(r["spurM"]) <= SR.MAX_SPUR_M for r in alt["reach"]))


class KeepOrder(unittest.TestCase):
    def test_stopreach_keeps_a_given_order(self):
        from engine import stopreach

        def router(points, mode):
            m = sum(haversine_m(p["lat"], p["lon"], q["lat"], q["lon"]) for p, q in zip(points, points[1:]))
            return {"distance": m, "time": m / V * 1000, "points": {"coordinates": [[p["lon"], p["lat"]] for p in points]},
                    "details": {}}, "test"
        A, B = {"lat": 34.0, "lon": -118.0}, {"lat": 34.0, "lon": -117.9}
        st = [{"id": "far", "lat": 34.0, "lon": -117.95, "s": 0}, {"id": "near", "lat": 34.0, "lon": -117.99, "s": 1}]
        self.assertEqual(stopreach.build(A, B, st, "walk", router=router, keep_order=True)["order"], ["far", "near"])
        # without it, stopreach's own order swaps a clearly longer pair (why seedroute passes keep_order)
        self.assertEqual(stopreach.build(A, B, st, "walk", router=router)["order"], ["near", "far"])


def brute_exact(cands, T, a, b, budget_s, k, spacing_m=500.0, per_kind=SR.PER_KIND, ungraded_cap=None):
    """Every k-subset in time-to-B order, checked one by one: (best by interest, then drive; the shortest drive)."""
    from itertools import combinations
    pool = sorted((c for c in cands if T[c["i"]][b] < T[a][b]), key=lambda c: -T[c["i"]][b])
    best, shortest = None, None
    for combo in combinations(pool, k):
        if not all(T[x["i"]][b] > T[y["i"]][b] for x, y in zip(combo, combo[1:])):
            continue
        if not all(haversine_m(x["lat"], x["lon"], y["lat"], y["lon"]) >= spacing_m for x, y in zip(combo, combo[1:])):
            continue
        groups = [SR.kind_group(c.get("kind")) for c in combo]
        if not all(groups.count(g) <= per_kind for g in set(groups)):
            continue
        if ungraded_cap is not None and sum(1 for c in combo if not SR.graded(c)) > ungraded_cap:
            continue
        drive = SR.drive_of([a] + [c["i"] for c in combo] + [b], T)
        shortest = drive if shortest is None else min(shortest, drive)
        if drive > budget_s:
            continue
        seen, v = {}, 0.0
        for c in combo:
            g = SR.kind_group(c.get("kind"))
            v += SR.interest(c) * SR.DECAY ** seen.get(g, 0)
            seen[g] = seen.get(g, 0) + 1
        if best is None or v > best[0] + 1e-9 or (abs(v - best[0]) <= 1e-9 and drive < best[1] - 1e-6):
            best = (v, drive, [c["id"] for c in combo])
    return best, shortest


class ExactCount(unittest.TestCase):
    """interestingN (the manager, 2026-11-25): exactly the request's stop count, or the largest count that fits."""

    def test_an_exact_count_matches_brute_force(self):
        for seed in range(10):
            A, B, cands, T = case(11, seed)
            for bud in (1.1, 1.4, 2.0):
                for k in (1, 3, 5):
                    got = SR.choose(cands, T, 0, 1, bud * T[0][1], spacing_m=500.0, exact=k)
                    ref, shortest = brute_exact(cands, T, 0, 1, bud * T[0][1], k)
                    if ref is None:
                        self.assertEqual(got["stops"], [], (seed, bud, k))
                        self.assertFalse(got["found"])
                    else:
                        self.assertTrue(got["found"])
                        self.assertEqual(len(got["stops"]), k)
                        self.assertAlmostEqual(got["interest"], ref[0], places=4, msg=(seed, bud, k))
                        self.assertEqual([c["id"] for c in got["stops"]], ref[2], (seed, bud, k))
                    md = SR.min_drive_exact(cands, T, 0, 1, k, 5.0 * T[0][1], 500.0)
                    if shortest is None or shortest > 5.0 * T[0][1]:
                        self.assertIsNone(md, (seed, k))
                    else:
                        self.assertAlmostEqual(md, shortest, places=0, msg=(seed, k))

    def test_exact_differs_from_the_cap_where_a_few_costly_stops_win(self):
        # A star off the line beats five modest stops on it under a cap; exactly five drops the star.
        A, B = {"lat": 34.0, "lon": -118.0}, {"lat": 34.0, "lon": -117.9}
        cands = [{"id": f"m{k}", "name": f"M{k}", "lat": 34.0, "lon": -118.0 + 0.015 * (k + 1), "kind": f"kind{k}",
                  "score": 0.3, "grade": "C"} for k in range(5)]
        cands += [{"id": "star", "name": "Star", "lat": 34.03, "lon": -117.95, "kind": "star", "score": 1.0, "grade": "A"}]
        pts = [A, B] + cands
        T = [[haversine_m(p["lat"], p["lon"], q["lat"], q["lon"]) / V for q in pts] for p in pts]
        for k, c in enumerate(cands):
            c["i"] = 2 + k
        capped = SR.choose(cands, T, 0, 1, 1.4 * T[0][1], max_stops=5, spacing_m=500.0)
        five = SR.choose(cands, T, 0, 1, 1.4 * T[0][1], spacing_m=500.0, exact=5)
        self.assertLess(len(capped["stops"]), 5)
        self.assertEqual(len(five["stops"]), 5)
        self.assertLess(five["interest"], capped["interest"])
        self.assertIn("star", [c["id"] for c in capped["stops"]])
        self.assertNotIn("star", [c["id"] for c in five["stops"]])

    def test_the_count_comes_from_the_request_then_the_plan_then_seven(self):
        self.assertEqual(SR.stop_count({"stopCount": 4, "plan": {"stopsWanted": 1}}), (4, "the request's stopCount"))
        self.assertEqual(SR.stop_count({"plan": {"stopsWanted": 1}}), (1, "plan.stopsWanted"))
        self.assertEqual(SR.stop_count({})[0], 7)
        self.assertEqual(SR.stop_count({"plan": {"stopsWanted": 5}}, 7), (7, "given (--exact-n)"))

    def _run(self, A, B, cands, n, **kw):
        doc = {"case": "n", "mode": "ride", "from": A, "to": B,
               "candidates": [{k: v for k, v in c.items() if k != "i"} for c in cands]}

        def table(points, mode):
            return {"durations": [[haversine_m(p["lat"], p["lon"], q["lat"], q["lon"]) / V for q in points] for p in points],
                    "distances": None, "source": "test"}
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "candidates.json").write_text(json.dumps(doc), encoding="utf-8")
            return SR.run_case(Path(d), table=table, log=lambda m: None, line=False, tourd_dir=Path(d) / "none",
                               exact_n=n, **kw)

    def test_the_case_carries_interestingN_and_the_trade(self):
        A, B, cands, T = case(25, 2)
        out = self._run(A, B, cands, 3)
        alts = {a["key"]: a for a in out["alternatives"]}
        self.assertEqual([a["key"] for a in out["alternatives"]], list(SR.ORDER))
        n = alts["interestingN"]
        self.assertEqual(n["label"], "Most interesting, 3 stops")
        self.assertTrue(n["fits"])
        self.assertEqual(len(n["stops"]), 3)
        self.assertEqual(n["budget"], 1.4)
        for s in n["stops"]:  # the default rules: on the way
            self.assertTrue(-SR.ALONG_TOL <= s["along"] <= 1 + SR.ALONG_TOL)
        t = out["trade"]
        self.assertEqual(t["stopsAsked"], 3)
        self.assertEqual(t["freeCount"]["stops"], len(alts["interesting"]["stops"]))
        self.assertEqual(t["exactN"]["interest"], n["interest"])
        self.assertAlmostEqual(t["interestDelta"], n["interest"] - alts["interesting"]["interest"], places=4)
        self.assertNotIn("minBudgetForN", t)
        self.assertEqual(out["rules"]["stopCount"], 3)
        # the other alternatives are as they were without it
        self.assertEqual(len(alts["interesting"]["stops"]), len(SR.choose(
            [c for c in cands if -SR.ALONG_TOL <= SR.along(c, A, B) <= 1 + SR.ALONG_TOL], T, 0, 1, 1.4 * T[0][1], 7,
            out["spacingM"])["stops"]))

    def test_when_n_does_not_fit_the_largest_count_and_the_budget_that_would(self):
        # Three places on the way, far apart sideways: all three only fit a long drive.
        A, B = {"lat": 34.0, "lon": -118.0}, {"lat": 34.0, "lon": -117.9}
        cands = [{"id": f"p{k}", "name": f"P{k}", "lat": 34.0 + (0.03 if k % 2 else -0.03), "lon": -117.975 + 0.025 * k,
                  "kind": f"kind{k}", "score": 0.8, "grade": "A"} for k in range(3)]
        out = self._run(A, B, cands, 3)
        n = {a["key"]: a for a in out["alternatives"]}["interestingN"]
        self.assertFalse(n["fits"])
        self.assertLess(len(n["stops"]), 3)
        self.assertIn(f"the largest count that fits is {len(n['stops'])}", n["note"])
        t = out["trade"]
        self.assertGreater(t["minBudgetForN"], 1.4)
        pts = [A, B] + cands
        T = [[haversine_m(p["lat"], p["lon"], q["lat"], q["lon"]) / V for q in pts] for p in pts]
        self.assertAlmostEqual(t["minDriveForNS"], SR.drive_of([0, 2, 3, 4, 1], T), places=0)
        self.assertAlmostEqual(t["minBudgetForN"], round(t["minDriveForNS"] / out["directS"], 3), places=2)


class NearEndsAndFill(unittest.TestCase):
    """interestingNear and interestingNFill (the manager, 2026-11-25), beside the others, unchanged."""

    @staticmethod
    def _table(points, mode):
        return {"durations": [[haversine_m(p["lat"], p["lon"], q["lat"], q["lon"]) / V for q in points] for p in points],
                "distances": None, "source": "test"}

    def _run(self, doc, **kw):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "candidates.json").write_text(json.dumps(doc), encoding="utf-8")
            return SR.run_case(Path(d), table=self._table, log=lambda m: None, line=False, tourd_dir=Path(d) / "none", **kw)

    def test_a_stop_just_past_b_by_drive_time_is_near_downtown_is_not(self):
        A, B = {"lat": 34.0, "lon": -118.0}, {"lat": 34.0, "lon": -117.9}
        # B to A is 9.2 km; just past B: 1.07 km (71 s at 15 m/s); far past: 8 km (533 s)
        just = {"id": "just", "name": "Just past B", "lat": 34.0, "lon": -117.9 + 1070 / 92_300,
                "kind": "restaurant", "score": 1.0, "grade": "A"}
        far = {"id": "far", "name": "Downtown", "lat": 34.0, "lon": -117.9 + 8000 / 92_300,
               "kind": "museum", "score": 1.0, "grade": "A"}
        mid = {"id": "mid", "name": "On the way", "lat": 34.0, "lon": -117.95, "kind": "park", "score": 0.4, "grade": "C"}
        out = self._run({"case": "near", "mode": "ride", "from": A, "to": B, "candidates": [just, far, mid]}, pool_n=3)
        alts = {a["key"]: a for a in out["alternatives"]}
        ids = lambda k: [s["id"] for s in alts[k]["stops"]]  # noqa: E731
        self.assertNotIn("just", ids("interesting"), "out by the 2% line test")
        self.assertIn("just", ids("interestingNear"))
        self.assertNotIn("far", ids("interestingNear"), "8 km past B stays out")
        self.assertEqual(alts["interestingNear"]["label"], "Most interesting, near the ends")
        T = [[0, 0, 0], [0, 0, 100.0], [0, 181.0, 0]]
        c = {"i": 2, "lat": 34.0, "lon": -117.89}
        self.assertFalse(SR.near_ends(c, A, B, T, 0, 1))
        T[2][1] = 180.0
        self.assertTrue(SR.near_ends(c, A, B, T, 0, 1))
        behind = {"i": 2, "lat": 34.0, "lon": -118.01}
        T[0][2] = 179.0
        self.assertTrue(SR.near_ends(behind, A, B, T, 0, 1))

    def test_ungraded_places_near_the_route_fill_the_count_at_the_neutral_weight(self):
        A, B = {"lat": 34.0, "lon": -118.0}, {"lat": 34.0, "lon": -117.9}
        graded_ = [{"id": f"g{k}", "name": f"G{k}", "lat": 34.0, "lon": -117.97 + 0.04 * k, "kind": f"k{k}",
                    "score": 0.9, "grade": "A"} for k in range(2)]
        near = [{"id": f"u{k}", "name": f"U{k}", "lat": 34.001, "lon": -117.985 + 0.04 * k, "kind": f"u{k}",
                 "score": 0.5} for k in range(3)]       # about 110 m off the line
        off = {"id": "off", "name": "Off", "lat": 34.01, "lon": -117.95, "kind": "x", "score": 1.0}  # 1.1 km off

        def router(points, mode):
            return ({"points": {"coordinates": [[p["lon"], p["lat"]] for p in points]}, "distance": 0, "time": 0}, "test")
        doc = {"case": "fill", "mode": "ride", "from": A, "to": B, "candidates": graded_ + near + [off]}
        out = self._run(doc, pool_n=2, exact_n=4, router=router)
        self.assertTrue(out["poolFrom"].startswith("graded only"))
        alts = {a["key"]: a for a in out["alternatives"]}
        self.assertEqual(len(alts["interestingN"]["stops"]), 2, "only two graded places")
        self.assertFalse(alts["interestingN"]["fits"])
        fill = alts["interestingNFill"]
        self.assertEqual(fill["label"], "Most interesting, 4 stops, ungraded fill")
        self.assertTrue(fill["fits"])
        self.assertEqual(len(fill["stops"]), 4)
        self.assertEqual(fill["ungradedStops"], 2)
        self.assertNotIn("off", [s["id"] for s in fill["stops"]], "more than 300 m off the route")
        for st in fill["stops"]:
            self.assertEqual(bool(st.get("ungraded")), st["id"].startswith("u"))
            if st["id"].startswith("u"):
                self.assertAlmostEqual(st["interest"], 0.5 * SR.NO_GRADE_W)
        t = out["trade"]
        self.assertEqual(t["ungradedFill"]["stops"], 4)
        self.assertEqual(t["ungradedFill"]["ungradedStops"], 2)
        self.assertTrue(t["poolFrom"].startswith("graded only"))
        self.assertIn("3 ungraded places within 300 m", t["fillNote"])
        self.assertEqual(t["fillersOnTheWay"], 3)
        self.assertEqual(fill["ungradedSlots"], 2)
        # with enough graded places for N, nothing is filled: the fill is interestingN
        out3 = self._run(doc, pool_n=2, exact_n=2, router=router)
        alts3 = {a["key"]: a for a in out3["alternatives"]}
        self.assertEqual(alts3["interestingNFill"]["ungradedSlots"], 0)
        self.assertEqual([s_["id"] for s_ in alts3["interestingNFill"]["stops"]],
                         [s_["id"] for s_ in alts3["interestingN"]["stops"]])
        # the cap holds in the search itself, against brute force
        A2, B2, cands, T = case(11, 5)
        for c in cands[::2]:
            c["grade"] = None
        for cap in (0, 1, 2):
            got = SR.choose(cands, T, 0, 1, 1.6 * T[0][1], spacing_m=500.0, exact=3, ungraded_cap=cap)
            ok = [x for x in __import__("itertools").combinations(sorted(
                (c for c in cands if T[c["i"]][1] < T[0][1]), key=lambda c: -T[c["i"]][1]), 3)
                if sum(1 for c in x if not SR.graded(c)) <= cap]
            ref, _ = brute_exact([c for c in cands if any(c in x for x in ok)] if ok else [], T, 0, 1, 1.6 * T[0][1], 3)
            self.assertLessEqual(sum(1 for c in got["stops"] if not SR.graded(c)), cap)
            if not ok:
                self.assertEqual(got["stops"], [])
        # no line, no fill: said
        out2 = self._run(doc, pool_n=2, exact_n=4)
        self.assertIn("no ungraded fill", out2["trade"]["fillNote"])
        self.assertEqual(len({a["key"]: a for a in out2["alternatives"]}["interestingNFill"]["stops"]), 2)

    def test_distance_to_a_line(self):
        line = [[-118.0, 34.0], [-117.9, 34.0]]
        self.assertAlmostEqual(SR.dist_to_line_m({"lat": 34.001, "lon": -117.95}, line), 111.3, delta=0.5)
        self.assertAlmostEqual(SR.dist_to_line_m({"lat": 34.0, "lon": -117.95}, line), 0.0, delta=0.01)
        self.assertGreater(SR.dist_to_line_m({"lat": 34.0, "lon": -117.89}, line), 900)


class UngradedWeight(unittest.TestCase):
    def test_an_ungraded_place_weighs_under_a_graded_c_or_the_files_own_value(self):
        self.assertEqual(SR.NO_GRADE_W, 0.45)
        self.assertLess(SR.grade_weight(None), SR.grade_weight("C"))
        self.assertGreater(SR.grade_weight(None), SR.grade_weight("D"))
        self.assertEqual(SR.no_grade_weight({}), (0.45, "default (NO_GRADE_W)"))
        self.assertEqual(SR.no_grade_weight({"noGradeValue": 0.4})[0], 0.4)
        self.assertEqual(SR.no_grade_weight({"grading": {"noGradeValue": 0.42}})[0], 0.42)
        self.assertEqual(SR.no_grade_weight({"noGradeValue": "x"})[0], 0.45)
        self.assertEqual(SR.no_grade_weight({"noGradeValue": 1.5})[0], 0.45)
        # a case run with the file's value weighs its ungraded places by it, says so, and leaves the default after
        A, B, cands, T = case(8, 1)
        for c in cands:
            c["grade"] = None
        doc = {"case": "w", "mode": "ride", "from": A, "to": B, "noGradeValue": 0.4,
               "candidates": [{k: v for k, v in c.items() if k != "i"} for c in cands]}

        def table(points, mode):
            return {"durations": [[haversine_m(p["lat"], p["lon"], q["lat"], q["lon"]) / V for q in points] for p in points],
                    "distances": None, "source": "test"}
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "candidates.json").write_text(json.dumps(doc), encoding="utf-8")
            out = SR.run_case(Path(d), table=table, log=lambda m: None, line=False, tourd_dir=Path(d) / "none")
        self.assertEqual(out["rules"]["noGradeWeight"], 0.4)
        self.assertEqual(out["rules"]["noGradeWeightFrom"], "the candidates file's noGradeValue")
        st = out["alternatives"][0]["stops"][0]
        self.assertAlmostEqual(st["interest"], round(st["score"] * 0.4, 4))
        self.assertEqual(SR.grade_weight(None), 0.45, "the default again after the run")


if __name__ == "__main__":
    unittest.main()
