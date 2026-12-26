"""engine/stopreach.py: the route through the chosen stops reaches each place (a leg in the tour's mode, a foot
spur out and back, or "short"), the spur flag, the order, the detour flag, the honest text, and tourd's use of it
(route-go.json, the candidates, routeBuilt, the Rail's stops and spurs, the manifest fields). A fake router on a
straight east-west road; no network.

    .venv\\Scripts\\python -m unittest tests.test_stopreach -v
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import stopreach as SR  # noqa: E402
from engine.geo import haversine_m  # noqa: E402
from engine.router import detail_ranges  # noqa: E402

LAT0, LON0 = 39.29, -76.62
KX = 1 / (111195.0 * 0.7741)
KY = 1 / 111195.0


def pt(x, y=0.0):
    return {"lat": LAT0 + y * KY, "lon": LON0 + x * KX}


class Road:
    """The road is y = 0. A mode leg runs along it to the point below the destination; a foot leg from the road
    goes north to the place, or stops at y = foot_max (no path closer). Records every call."""

    def __init__(self, foot_max=1e9, foot_fails=False, walk_road=False):
        """walk_road: every leg on the road, a Walk tour's legs (the foot router snaps to the road too)."""
        self.foot_max, self.foot_fails, self.walk_road, self.calls = foot_max, foot_fails, walk_road, []

    def __call__(self, points, mode):
        a, b = points[0], points[-1]
        self.calls.append((mode, len(points)))
        if mode == "walk" and not self.walk_road and abs(a["lat"] - LAT0) < 1e-9 and abs(b["lat"] - LAT0) > 1e-9:
            if self.foot_fails:
                raise RuntimeError("no foot route")
            y = min((b["lat"] - LAT0) / KY, self.foot_max)
            end = [b["lon"], LAT0 + y * KY]
            coords = [[a["lon"], a["lat"]], [b["lon"], LAT0 + y * KY / 2], end]
        else:
            coords = [[a["lon"], LAT0], [b["lon"], LAT0]]
        d = sum(haversine_m(p[1], p[0], q[1], q[0]) for p, q in zip(coords, coords[1:]))
        return {"distance": d, "time": d / 10 * 1000, "points": {"coordinates": coords}, "details": {}}, f"fake {mode}"


def stop(i, x, y, s=None):
    return {"id": f"s{i}", "title": f"Stop {i}", **pt(x, y), "s": x if s is None else s}


A, B = pt(0), pt(2000)


class Build(unittest.TestCase):
    def test_on_the_road(self):
        r = SR.build(A, B, [stop(1, 500, 10)], "ride", router=Road(), direct_m=2000)
        s = r["stops"][0]
        self.assertEqual((s["approach"], s["spurM"]), ("road", 0.0))
        self.assertAlmostEqual(s["reachM"], 10, delta=0.5)
        self.assertNotIn("spur", r["path"]["details"])
        self.assertEqual(SR.where(s), "on the route")

    @mock.patch.object(SR, "FOOT_SPURS", True)   # the foot spurs of before 2026-11-30 (JE_FOOT_SPURS=1)
    def test_spur_out_and_back(self):
        r = SR.build(A, B, [stop(1, 500, 140)], "ride", router=Road(), direct_m=2000)
        s = r["stops"][0]
        self.assertEqual(s["approach"], "spur")
        self.assertAlmostEqual(s["spurM"], 140, delta=1)
        self.assertLess(s["reachM"], 1)
        self.assertAlmostEqual(s["standLat"], pt(500, 140)["lat"], places=6)
        self.assertAlmostEqual(r["path"]["distance"], 2000 + 280, delta=2)
        [[i0, i1, sid]] = r["path"]["details"]["spur"]
        cs = r["path"]["points"]["coordinates"]
        self.assertEqual(sid, "s1")
        self.assertEqual(cs[i0], cs[i1])                       # out and back the same way
        tip = max(range(i0, i1 + 1), key=lambda k: cs[k][1])
        self.assertAlmostEqual(cs[tip][1], pt(500, 140)["lat"], places=6)
        rng = detail_ranges(r["path"], "spur")
        self.assertAlmostEqual(rng[0]["s1"] - rng[0]["s0"], 280, delta=2)
        self.assertEqual(SR.where(s), "a 140 m walk from the road, included")

    @mock.patch.object(SR, "FOOT_SPURS", True)   # the foot spurs of before 2026-11-30 (JE_FOOT_SPURS=1)
    def test_short_after_the_spur(self):
        r = SR.build(A, B, [stop(1, 500, 140)], "ride", router=Road(foot_max=80), direct_m=2000)
        s = r["stops"][0]
        self.assertEqual(s["approach"], "short")
        self.assertAlmostEqual(s["reachM"], 60, delta=1)
        self.assertAlmostEqual(s["spurM"], 80, delta=1)
        self.assertIn("spur", r["path"]["details"])
        self.assertEqual(SR.where(s), "the tour stops 60 m short after a 80 m walk: no path closer")

    @mock.patch.object(SR, "FOOT_SPURS", True)   # the foot spurs of before 2026-11-30 (JE_FOOT_SPURS=1)
    def test_short_at_the_road(self):
        for router, mode in ((Road(foot_fails=True), "ride"), (Road(walk_road=True), "walk")):
            r = SR.build(A, B, [stop(1, 500, 60)], mode, router=router, direct_m=2000)
            s = r["stops"][0]
            self.assertEqual((s["approach"], s["spurM"]), ("short", 0.0), mode)
            self.assertAlmostEqual(s["reachM"], 60, delta=1)
            self.assertEqual(SR.where(s), "the tour stops 60 m short: no path closer")
        calls = Road(walk_road=True)
        SR.build(A, B, [stop(1, 500, 60)], "walk", router=calls, direct_m=2000)
        self.assertEqual([m for m, _ in calls.calls], ["walk"] * 3)   # two legs and the skip leg: no spur asked

    @mock.patch.object(SR, "FOOT_SPURS", True)   # the foot spurs of before 2026-11-30 (JE_FOOT_SPURS=1)
    def test_added_and_flagged_never_dropped(self):
        far = stop(2, 1000, 3000)
        r = SR.build(A, B, [stop(1, 500, 0), far], "ride", router=Road(), direct_m=2000)
        self.assertEqual([s["id"] for s in r["stops"]], ["s1", "s2"])
        by = {s["id"]: s for s in r["stops"]}
        self.assertAlmostEqual(by["s2"]["addedM"], 6000, delta=5)       # 3 km out and back on foot
        self.assertEqual(by["s2"]["adds"], "adds 6.0 km")
        self.assertNotIn("adds", by["s1"])
        self.assertAlmostEqual(r["addedM"], 6000, delta=5)
        self.assertEqual(SR.detour_limit(2000), 600)
        self.assertEqual(SR.detour_limit(100000), 5000)

    def test_order(self):
        seq, note = SR.order(A, B, [stop(2, 1500, 0), stop(1, 500, 0)])
        self.assertEqual([s["id"] for s in seq], ["s1", "s2"])
        self.assertEqual(note, "in order along the first route")
        # s says 1 then 2, but 2 sits back near A: clearly shorter the other way round
        seq, note = SR.order(A, B, [stop(1, 1900, 0, s=100), stop(2, 100, 0, s=200)])
        self.assertEqual([s["id"] for s in seq], ["s2", "s1"])
        self.assertIn("except Stop 2 before Stop 1", note)
        # Zig-zag east/west across A->B: 1D s-order ping-pongs north (+1500m) and south (-1500m); 2-opt/or-opt visits
        # one side cleanly then the other, saving kilometres vs s-order.
        zig = [
            stop(1, 300, 1500, s=300),
            stop(2, 500, -1500, s=500),
            stop(3, 900, 1500, s=900),
            stop(4, 1100, -1500, s=1100),
            stop(5, 1500, 1500, s=1500),
            stop(6, 1700, -1500, s=1700),
        ]
        seq, note = SR.order(A, B, zig)
        def total(xs):
            pts = [A] + xs + [B]
            return sum(haversine_m(p["lat"], p["lon"], q["lat"], q["lon"]) for p, q in zip(pts, pts[1:]))
        self.assertLess(total(seq), total(zig) * 0.65)
        self.assertIn("reordered for a shorter route", note)

    def test_km(self):
        self.assertEqual((SR.km(26), SR.km(140.4), SR.km(3200)), ("26 m", "140 m", "3.2 km"))


class NoFootSpurs(unittest.TestCase):
    """the owner, 2026-11-30: no foot spurs. The route stays on the road, each stop stands where the road gets nearest, and
    a site off the road is the drone's to visit (engine/timeline.py excursions)."""

    def test_default_is_no_spur_and_the_foot_router_is_never_asked(self):
        road = Road()
        r = SR.build(A, B, [stop(1, 500, 140)], "ride", router=road, direct_m=2000)
        st = r["stops"][0]
        self.assertEqual((st["approach"], st["spurM"]), ("site", 0.0))
        self.assertAlmostEqual(st["reachM"], 140.0, delta=2)                  # the straight line road point -> place
        self.assertAlmostEqual(st["siteM"], st["reachM"], places=1)
        self.assertEqual(st["excursionS"], 0.0)                              # 140 m is within the dwell shot's reach
        self.assertNotIn("walk", [c[0] for c in road.calls])
        self.assertEqual(r["path"]["details"].get("spur"), None)
        self.assertAlmostEqual(r["path"]["distance"], 2000, delta=3)         # the road, nothing out and back
        self.assertAlmostEqual(st["standLat"], LAT0, places=5)               # the road point, not the site

    def test_a_far_site_gets_its_film_seconds_and_a_warning_past_a_kilometre(self):
        from engine import timeline as TL
        r = SR.build(A, B, [stop(1, 500, 300), stop(2, 1500, 1300)], "ride", router=Road(), direct_m=2000)
        near, far = r["stops"]
        self.assertAlmostEqual(near["excursionS"], TL.excursion_added_s(near["siteM"]), places=1)
        self.assertGreater(near["excursionS"], 60)
        self.assertNotIn("adds", near)                                        # under EXCURSION_WARN_M
        self.assertIn("1.3 km from the road", far["adds"])
        self.assertIn("the drone flies there and back", far["adds"])
        self.assertIn(TL.film_time(far["excursionS"]), far["adds"])

    def test_the_honest_line_for_a_site(self):
        near = SR.build(A, B, [stop(1, 500, 60)], "ride", router=Road(), direct_m=2000)["stops"][0]
        far = SR.build(A, B, [stop(1, 500, 400)], "ride", router=Road(), direct_m=2000)["stops"][0]
        self.assertEqual(SR.where(near), "the site is 60 m off the road, in view from it")
        self.assertEqual(SR.where(far), "the site is 400 m off the road: the drone flies there and back")
        self.assertEqual(SR.where({"approach": "road", "reachM": 4}), "on the route")

    def test_a_stop_at_the_road_is_unchanged_and_a_walk_tour_is_the_same(self):
        for mode in ("ride", "walk"):
            r = SR.build(A, B, [stop(1, 500, 10)], mode, router=Road(), direct_m=2000)
            self.assertEqual(r["stops"][0]["approach"], "road")
            self.assertNotIn("siteM", r["stops"][0])
        w = SR.build(A, B, [stop(1, 500, 300)], "walk", router=Road(walk_road=True), direct_m=2000)
        self.assertEqual(w["stops"][0]["approach"], "site")                   # a walk is no different: the drone goes

    def test_the_old_spur_is_still_there_on_request(self):
        r = SR.build(A, B, [stop(1, 500, 140)], "ride", router=Road(), direct_m=2000, spurs=True)
        self.assertEqual(r["stops"][0]["approach"], "spur")
        self.assertGreater(r["path"]["distance"], 2200)


class Runner(unittest.TestCase):
    """tourd: route-go.json carries the reach; the candidates and routeBuilt say what is true; the Rail gets the
    stops' standing points and the spurs."""

    @mock.patch.object(SR, "FOOT_SPURS", True)   # the foot spurs of before 2026-11-30 (JE_FOOT_SPURS=1)
    def test_go_records_the_reach(self):
        from tests.test_tourd import FakeFirestore, new_request
        from engine import tourd as T
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            s1 = {**stop(1, 500, 140), "id": "wp-1", "offRouteM": 140.0, "selected": True,
                  "why": "A monument 140 m off the route, from Wikipedia."}
            s2 = {**stop(2, 1500, 5), "id": "wp-2", "offRouteM": 5.0, "selected": True, "why": "A church on the route."}
            new_request(fs, status="go_requested", mode="ride", selectedStopIds=["wp-1", "wp-2"], candidates=[s1, s2],
                        **{"from": {"text": "A", **A}, "to": {"text": "B", **B}})
            got = {}
            road = Road()
            r = T.Runner(fs, work=Path(tmp) / "work", router=road, tourgen_root=Path(tmp) / "no-tourgen", host="pc-test",
                         scan_fn=lambda jobfile: [], sources=[], budget_fn=lambda: {"loads": 0},
                         narr_fn=lambda stops, d: [{"stopId": s["id"], "wav": "x.wav", "seconds": 3.0} for s in stops],
                         rail_fn=lambda d, inp: got.setdefault("inp", inp) and str(Path(d) / "rail.json"))
            d = Path(tmp) / "work" / "req1"
            d.mkdir(parents=True)
            full, _ = road([A, B], "ride")
            (d / "route-full.json").write_text(json.dumps({"path": full, "engine": "fake", "from": A, "to": B}), encoding="utf-8")
            r.poll_once()
            doc = fs.docs["tourRequests/req1"]["data"]
            go = json.loads((d / "route-go.json").read_text(encoding="utf-8"))
            self.assertEqual(go["reach"], 1)
            self.assertEqual([s["approach"] for s in go["stops"]], ["spur", "road"])
            c = {x["id"]: x for x in doc["candidates"]}
            self.assertEqual(c["wp-1"]["why"], "A monument a 140 m walk from the road, included, from Wikipedia.")
            self.assertEqual(c["wp-1"]["where"], "a 140 m walk from the road, included")
            self.assertEqual(c["wp-1"]["reach"]["approach"], "spur")
            self.assertEqual(c["wp-2"]["why"], "A church on the route.")
            self.assertAlmostEqual(doc["routeBuilt"]["lengthM"], 2280, delta=3)
            self.assertAlmostEqual(doc["routeBuilt"]["directM"], 2000, delta=1)
            self.assertEqual(doc["routeBuilt"]["addedM"], go["addedM"])
            self.assertGreaterEqual(len(doc["routeBuilt"]["line"]), 2)
            self.assertTrue(all("lat" in p and "lon" in p for p in doc["routeBuilt"]["line"]))
            rail_stops = {s["id"]: s for s in got["inp"]["stops"]}
            self.assertEqual(rail_stops["wp-1"]["approach"], "spur")
            self.assertAlmostEqual(rail_stops["wp-1"]["standLat"], s1["lat"], places=6)
            self.assertIn("standLat", T.REACH_KEYS)


class RailSpurs(unittest.TestCase):
    def test_rail_snaps_by_the_standing_point(self):
        import numpy as np
        from engine import rail as R
        # a line that passes the place twice: the stop belongs where the tour stands for it (the second pass)
        xs = np.array([0.0, 100.0, 200.0, 300.0])
        r = {"x": xs, "y": np.zeros(4), "s": xs, "lat": np.full(4, LAT0), "lon": LON0 + xs * KX}
        place = {"id": "p", "lat": LAT0 + 30 * KY, "lon": LON0 + 100 * KX}
        to_metric = R.to_metric
        try:
            R.to_metric = lambda lon, lat: ((lon - LON0) / KX, (lat - LAT0) / KY)
            [a] = R.snap_stops(r, [place])
            [b] = R.snap_stops(r, [{**place, "standLat": LAT0, "standLon": LON0 + 290 * KX}])
        finally:
            R.to_metric = to_metric
        self.assertEqual(a["s"], 100.0)
        self.assertEqual(b["s"], 300.0)
        self.assertAlmostEqual(b["offsetM"], 30, delta=0.5)

    def test_a_stop_is_snapped_in_the_rails_own_s_not_the_lines_length(self):
        # The Rail's s runs along the route; the line through its 5 m samples cuts the corners, 0.37% shorter on the
        # Kardamyli road. Taken as an s, the length along the line put Leuktron's stop 45 m short of its spur's end.
        import numpy as np
        from engine import rail as R
        n = 2400
        xs = np.arange(n) * 5.0
        r = {"x": xs, "y": np.zeros(n), "s": xs * 1.0037, "lat": np.full(n, LAT0), "lon": LON0 + xs * KX}
        k = 2047  # the standing point: the sample at s 10,283.9 (Leuktron's spur end lies near s 10,290)
        stand = {"id": "c", "lat": LAT0 + 15 * KY, "lon": LON0 + xs[k] * KX, "standLat": LAT0, "standLon": LON0 + xs[k] * KX}
        to_metric = R.to_metric
        try:
            R.to_metric = lambda lon, lat: ((lon - LON0) / KX, (lat - LAT0) / KY)
            [c] = R.snap_stops(r, [stand])
        finally:
            R.to_metric = to_metric
        self.assertAlmostEqual(c["s"], round(float(r["s"][k]), 1))  # the old rule: 38 m short

    def test_a_stop_on_a_spur_lands_on_its_tip(self):
        # Out 1 km east and back the same way, the Rail's s 1% longer than its chords (Mount Vernon's): the tip at
        # s 1010. The old rule (a length along the line taken as an s) put the stop 5 m short of it.
        import numpy as np
        from engine import rail as R
        out = np.arange(0, 1001, 5.0)
        xs = np.concatenate([out, out[::-1][1:]])
        ys = np.concatenate([np.zeros(len(out)), np.full(len(out) - 1, 0.5)])  # the way back a pace beside
        chord = np.concatenate([[0.0], np.cumsum(np.hypot(np.diff(xs), np.diff(ys)))])
        r = {"x": xs, "y": ys, "s": chord * 1.01, "lat": LAT0 + ys * KY, "lon": LON0 + xs * KX}
        st = {"id": "t", "lat": LAT0 + 10 * KY, "lon": LON0 + 1005 * KX, "standLat": LAT0, "standLon": LON0 + 1000 * KX}
        to_metric = R.to_metric
        try:
            R.to_metric = lambda lon, lat: ((lon - LON0) / KX, (lat - LAT0) / KY)
            [c] = R.snap_stops(r, [st])
        finally:
            R.to_metric = to_metric
        self.assertAlmostEqual(c["s"], 1010.0, delta=0.1)

    def test_the_kardamyli_rail_of_2026_11_19(self):
        """DA8mMF47's rail (its own UTM zone): each stop re-snapped where its standing point lies; the two spur stops
        on their tips (Fermor 3480, Leuktron 10290, 17 and 45 m on from the old rule), the last one near the end."""
        import numpy as np
        from pyproj import Transformer
        from engine import rail as R
        from engine.package import SHARED
        f = SHARED / "data" / "tourd" / "DA8mMF47xyMaadgql90d" / "rail.json"
        if not f.exists():
            self.skipTest("the request's rail is not on this machine")
        rail = json.loads(f.read_text(encoding="utf-8"))
        tf = Transformer.from_crs("EPSG:4326", rail.get("metricCrs") or "EPSG:32634", always_xy=True)
        S = rail["samples"]
        x, y = tf.transform([p["lon"] for p in S], [p["lat"] for p in S])
        r = {"x": np.asarray(x), "y": np.asarray(y), "s": np.array([p["s"] for p in S]),
             "lat": np.array([p["lat"] for p in S]), "lon": np.array([p["lon"] for p in S])}
        to_metric = R.to_metric
        try:
            R.to_metric = lambda lon, lat: tf.transform(lon, lat)
            got = {st["id"]: st["s"] for st in R.snap_stops(r, rail["stops"])}
        finally:
            R.to_metric = to_metric
        self.assertEqual(got["osm-w1176593591"], 3480.0)   # Fermor (the old rule: 3465)
        self.assertEqual(got["wp-75008978"], 10290.0)      # Leuktron (10245)
        self.assertEqual(got["osm-n9484124075"], 21225.0)  # the Folklore Collection, 2.6 km from the end (21140)
        for sp in rail["spurs"]:  # each spur stop on its tip: the spur's sample nearest its standing point
            st = next(s for s in rail["stops"] if s["id"] == sp["stopId"])
            span = [p for p in S if sp["s0"] <= p["s"] <= sp["s1"]]
            tip = min(span, key=lambda p: haversine_m(p["lat"], p["lon"], st["standLat"], st["standLon"]))
            self.assertLessEqual(abs(got[st["id"]] - tip["s"]), 5.0, st["id"])

    def test_rail_and_manifest_carry_the_spurs(self):
        src = Path(SR.__file__).with_name("rail.py").read_text(encoding="utf-8")
        self.assertIn('"spurs": [{"s0": x["s0"], "s1": x["s1"], "stopId": x["value"], "mode": "foot"}', src)
        web = Path(SR.__file__).with_name("webexport.py").read_text(encoding="utf-8")
        self.assertIn('"spurs": rail.get("spurs") or []', web)
        self.assertIn('("approach", "reachM", "spurM", "standLat", "standLon", "siteM", "excursionS")', web)



# OSRM's nearest answers and the local Overpass's ways, as they came back on 2026-11-25 (abridged).
HERITAGE = {"lat": 34.088139, "lon": -118.208303}
HERITAGE_NEAREST = [
    {"distance": 72.0, "name": "Arroyo Seco Parkway", "location": [-118.208856, 34.088597], "nodes": [29416319, 29416319]},
    {"distance": 71.9, "name": "Homer Street", "location": [-118.207877, 34.088682], "nodes": [375212651, 375212647]},
    {"distance": 77.6, "name": "Arroyo Seco Parkway", "location": [-118.208633, 34.088782], "nodes": [29416325, 29416325]},
    {"distance": 80.5, "name": "Homer Street", "location": [-118.2078, 34.088732], "nodes": [375212647, 27026749]}]
HERITAGE_WAYS = [({29416319, 29416325, 1}, {"highway": "motorway", "name": "Arroyo Seco Parkway"}),
                 ({375212651, 375212647, 27026749}, {"highway": "residential", "name": "Homer Street"})]
GO_FOR_BROKE = {"lat": 34.051181, "lon": -118.239019}
GO_FOR_BROKE_NEAREST = [
    {"distance": 21.2, "name": "", "location": [-118.239248, 34.051164], "nodes": [13712631000.0, 10945143640.0]},
    {"distance": 22.2, "name": "", "location": [-118.238803, 34.051092], "nodes": [6696889047, 6696889044]}]
GO_FOR_BROKE_WAYS = [({6696889047, 6696889044, 6696889048}, {"highway": "service"})]


class StopRoad(unittest.TestCase):
    """A stop's road point is one a car can stop on (2026-11-25: Heritage Square Museum on the Arroyo Seco Parkway)."""

    def test_heritage_square_moves_off_the_freeway_to_homer_street(self):
        from engine import tourroute as R
        rp = R.stop_road_point(HERITAGE, "ride", nearest=lambda p, m: HERITAGE_NEAREST, ways=lambda ids: HERITAGE_WAYS)
        self.assertEqual((rp["road"], rp["highway"], rp["avoided"]), ("Homer Street", "residential", "motorway Arroyo Seco Parkway"))
        self.assertEqual((rp["lat"], rp["lon"]), (34.088682, -118.207877))

    def test_go_for_broke_keeps_its_road(self):
        # its nearest segment's way is newer than the local Overpass (no tags): the name check, which finds nothing
        from engine import tourroute as R
        self.assertIsNone(R.stop_road_point(GO_FOR_BROKE, "ride", nearest=lambda p, m: GO_FOR_BROKE_NEAREST,
                                            ways=lambda ids: GO_FOR_BROKE_WAYS))

    def test_without_overpass_the_name_check_and_on_foot_no_check(self):
        from engine import tourroute as R

        def down(ids):
            raise OSError("no Overpass")
        named = [dict(HERITAGE_NEAREST[0], name="Pasadena Freeway"), HERITAGE_NEAREST[1]]
        self.assertEqual(R.stop_road_point(HERITAGE, "ride", nearest=lambda p, m: named, ways=down)["road"], "Homer Street")
        self.assertIsNone(R.stop_road_point(HERITAGE, "walk", nearest=lambda p, m: 1 / 0, ways=down))
        self.assertFalse(R.stoppable({"highway": "motorway_link"}))
        self.assertFalse(R.stoppable({"highway": "trunk", "motorroad": "yes"}))
        self.assertTrue(R.stoppable({"highway": "trunk"}))     # a Greek EO road through a village stays a stop
        self.assertFalse(R.stoppable_name("I-210"))
        self.assertTrue(R.stoppable_name("Homer Street"))

    @mock.patch.object(SR, "FOOT_SPURS", True)   # the foot spurs of before 2026-11-30 (JE_FOOT_SPURS=1)
    def test_build_drives_to_the_stoppable_road_and_walks_from_there(self):
        legs = []

        def router(points, mode):
            legs.append((mode, [(round(p["lat"], 6), round(p["lon"], 6)) for p in points]))
            m = sum(haversine_m(p["lat"], p["lon"], q["lat"], q["lon"]) for p, q in zip(points, points[1:]))
            return {"distance": m, "time": m / 10 * 1000, "points": {"coordinates": [[p["lon"], p["lat"]] for p in points]},
                    "details": {}}, "test"
        A, B = {"lat": 34.08, "lon": -118.20}, {"lat": 34.11, "lon": -118.18}
        stop = {"id": "hs", "title": "Heritage Square Museum", "lat": HERITAGE["lat"], "lon": HERITAGE["lon"], "s": 1}
        snap = lambda p, m: {"lat": 34.088682, "lon": -118.207877, "road": "Homer Street", "highway": "residential",  # noqa: E731
                             "avoided": "motorway Arroyo Seco Parkway", "distM": 71.9}
        r = SR.build(A, B, [stop], "ride", router=router, snap=snap)
        self.assertEqual(legs[0], ("ride", [(34.08, -118.2), (34.088682, -118.207877)]))   # to Homer Street, not the place
        self.assertEqual(legs[1][0], "walk")                                                # the spur starts there
        self.assertEqual((r["stops"][0]["road"], r["stops"][0]["avoided"]), ("Homer Street", "motorway Arroyo Seco Parkway"))
        legs.clear()

        def broken(p, m):
            raise RuntimeError("nearest down")
        r = SR.build(A, B, [stop], "ride", router=router, snap=broken)      # the check failing: as before
        self.assertEqual(legs[0][1][-1], (HERITAGE["lat"], HERITAGE["lon"]))
        self.assertNotIn("avoided", r["stops"][0])


if __name__ == "__main__":
    unittest.main()
