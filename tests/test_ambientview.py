"""Where the ambient place labels are in view (engine/ambientview.py): the drone's frustum and sightlines, the
panoramas' places with bearing and elevation, intervals. python -m unittest tests.test_ambientview"""
import math
import unittest

import numpy as np
from shapely.geometry import LineString, Point, box

from engine import ambientview as AV
from engine.chase_los import Frame, Prism, Scene


def flat_grid(z=100.0, half=5000.0, step=50.0, hill=None):
    """A grid over +-half m at height z; hill (x0, x1, height) raises a north-south ridge between x0 and x1."""
    n = int(2 * half / step) + 1
    g = np.full((n, n), z)
    if hill:
        xs = -half + step * np.arange(n)
        g[:, (xs >= hill[0]) & (xs <= hill[1])] = z + hill[2]
    return AV.Grid(-half, -half, step, g)


def world(prisms=(), veg=(), hill=None):
    fr = Frame(36.85, 22.25)
    g = flat_grid(hill=hill)
    sc = Scene(fr, list(prisms), np.array([0.0, 1.0]), np.array([[0.0, 0.0], [1.0, 0.0]]), np.array([100.0, 100.0]),
               np.array([70.0, 70.0]))
    els = [{"kind": k, "geom": [list(fr.latlon(x, y)) for x, y in poly.exterior.coords]} for k, poly in veg]
    return AV.World(fr, AV.Ground(g, g), sc, AV.Canopy(fr, els))


class Basics(unittest.TestCase):
    def test_the_grid_is_bilinear_and_nan_outside(self):
        g = AV.Grid(0.0, 0.0, 10.0, np.array([[0.0, 10.0], [20.0, 30.0], [40.0, 50.0]]))
        self.assertAlmostEqual(float(g(np.array([5.0]), np.array([5.0]))[0]), 15.0)
        self.assertTrue(math.isnan(float(g(np.array([50.0]), np.array([5.0]))[0])))

    def test_the_frustum(self):
        cam = np.array([0.0, 0.0, 200.0])
        dots = np.array([[0.0, 1000.0, 100.0],    # ahead (north), below: in view at -10 deg pitch
                         [0.0, -1000.0, 100.0],   # behind
                         [900.0, 1000.0, 100.0],  # 42 deg right: outside a 72 deg field
                         [500.0, 1000.0, 100.0]])  # 26.6 deg right: inside
        self.assertEqual(AV.frustum(cam, 0.0, -10.0, dots, 72.0, 16 / 9).tolist(), [True, False, False, True])
        self.assertEqual(AV.frustum(cam, 90.0, -10.0, dots, 72.0, 16 / 9).tolist(), [False, False, False, False])
        # Looking straight down at the near ground hides the far dots (above the top edge).
        self.assertFalse(AV.frustum(cam, 0.0, -60.0, dots, 72.0, 16 / 9)[0])

    def test_runs(self):
        self.assertEqual(AV.runs([0.0, 0.5, 1.0, 2.0, 2.5, 6.0], 0.5), [(0.0, 3.0)])  # the 1 s gap closed; 6.0 alone dropped
        self.assertEqual(AV.runs([0.0, 0.5, 5.0, 5.5, 6.0], 0.5), [(0.0, 1.0), (5.0, 6.5)])


class Sightlines(unittest.TestCase):
    def test_terrain_blocks_and_clears(self):
        w = world(hill=(400.0, 600.0, 80.0))  # a ridge 80 m high between camera and place
        self.assertFalse(AV.sees(w, (0.0, 0.0, 150.0), (1000.0, 0.0, 108.0), None, far=True))
        self.assertTrue(AV.sees(w, (0.0, 0.0, 300.0), (1000.0, 0.0, 108.0), None, far=True))

    def test_a_building_blocks_but_not_the_places_own(self):
        wall = Prism("w1", box(490, -20, 510, 20), 100.0, 130.0, "height", 800.0)
        own = Prism("own", box(990, -10, 1010, 10), 100.0, 115.0, "height", 400.0)
        w = world(prisms=[wall, own])
        self.assertFalse(AV.sees(w, (0.0, 0.0, 110.0), (1000.0, 0.0, 115.0), own, far=True))  # through the wall
        self.assertTrue(AV.sees(w, (0.0, 0.0, 200.0), (1000.0, 0.0, 115.0), own, far=True))   # over it
        # At street level any wall crossed hides the place (stop_panos' rule); its own building does not.
        self.assertFalse(AV.sees(w, (0.0, 0.0, 102.5), (1000.0, 0.0, 108.0), own, far=False))
        self.assertTrue(AV.sees(w, (0.0, 100.0, 102.5), (1000.0, 0.0, 108.0), own, far=False))

    def test_a_bust_beside_a_house_does_not_stand_in_it(self):
        house = Prism("h1", box(990, -10, 1010, 10), 100.0, 109.0, "levels", 400.0)
        w = world(prisms=[house])
        la, lo = w.frame.latlon(1013.0, 0.0)  # 3 m east of the house's wall, behind it from the west
        bust = {"id": "b", "kind": "monument", "lat": la, "lon": lo}
        tower = {"id": "t", "kind": "tower", "lat": la, "lon": lo}
        dots, owns = AV.place_dots(w, [bust, tower])
        self.assertIsNone(owns[0])
        self.assertIs(owns[1], house)  # a tower's point a few metres off its footprint is its own
        self.assertEqual(dots[0, 2], 102.0)  # a bust: 2 m up
        eye = (0.0, 0.0, 102.5)
        self.assertFalse(AV.sees(w, eye, dots[0], owns[0], far=False))  # the house hides the bust
        self.assertTrue(AV.sees(w, eye, dots[1], owns[1], far=False))   # the tower is the house: its facade is seen

    def test_a_canopy_hides_a_low_sightline(self):
        wood = box(100, -50, 140, 50)  # 40 m of wood (12 m canopy) across the line
        w = world(veg=[("wood", wood)])
        self.assertFalse(AV.sees(w, (0.0, 0.0, 102.5), (300.0, 0.0, 108.0), None, far=False))
        self.assertTrue(AV.sees(w, (0.0, 0.0, 160.0), (300.0, 0.0, 108.0), None, far=True))  # over the trees


class Reach(unittest.TestCase):
    def test_a_panorama_outside_a_village_lists_places_within_150_m(self):
        w = world()
        places = []
        for x in (120.0, 250.0):
            la, lo = w.frame.latlon(x, 0.0)
            places.append({"id": f"p{x:g}", "kind": "church", "lat": la, "lon": lo})
        dots, owns = AV.place_dots(w, places)
        args = (dots, owns, np.array([False, False]), np.array([[p["lat"], p["lon"]] for p in places]))
        got = AV.pano_places(w, [("s", *w.frame.latlon(0.0, 0.0))], *args)
        self.assertEqual([r[0] for r in got["s"]], [0])  # the church at 250 m is past the countryside's 150 m
        village = world(prisms=[Prism(f"b{k}", box(-60 + 12 * (k % 5), -50 + 12 * (k // 5), -55 + 12 * (k % 5),
                                                    -45 + 12 * (k // 5)), 100.0, 106.0, "levels", 25.0)
                                for k in range(10)])
        got = AV.pano_places(village, [("s", *w.frame.latlon(0.0, 0.0))], *args)
        self.assertEqual([r[0] for r in got["s"]], [0, 1])  # ten houses round it: a village, 300 m
        mapped = AV.World(w.frame, w.ground, w.scene, w.canopy, [box(-50, -50, 50, 50)])  # inside landuse=residential
        self.assertTrue(mapped.in_village(0.0, 0.0))
        self.assertFalse(mapped.in_village(500.0, 0.0))


class Areas(unittest.TestCase):
    def test_a_beach_behind_houses_is_not_seen_from_the_street(self):
        # Salio Beach from an Old Kardamyli lane (2026-11-22): the beach 100-140 m east, a row of houses between.
        houses = [Prism(f"h{k}", box(40, -150 + 30 * k, 60, -120 + 30 * k), 100.0, 107.0, "levels", 500.0) for k in range(11)]
        w = world(prisms=houses)
        la, lo = w.frame.latlon(110.0, 0.0)
        beach = {"id": "b", "kind": "beach", "area": True, "lat": la, "lon": lo}
        dots, owns = AV.place_dots(w, [beach])
        shapes = {0: box(100, -40, 140, 40)}
        args = (dots, owns, np.array([True]), np.array([[la, lo]]), None, shapes, ["beach"])
        pano = [("s", *w.frame.latlon(0.0, 0.0))]
        self.assertEqual(AV.pano_places(w, pano, *args), {})
        open_w = world()  # no houses: the beach's nearest point, due east
        got = AV.pano_places(open_w, pano, *args)["s"]
        (i, brg, el, d), = got
        self.assertEqual((i, d), (0, 100))
        self.assertAlmostEqual(brg, 90.0, delta=5.0)  # (its outline sampled every 15 m)

    def test_a_beach_point_is_placed_on_the_coast_near_it_or_not_at_all(self):
        # Overture's Kaminia Beach stands on the road 250 m from the sea: not placed. A point 20 m from the coast: the
        # coast near it, 15 m either side.
        w = world()
        w._coast = [LineString([(-500.0, 300.0), (500.0, 300.0)])]
        far_la, far_lo = w.frame.latlon(0.0, 50.0)
        near_la, near_lo = w.frame.latlon(0.0, 280.0)
        places = [{"id": "k", "kind": "beach", "area": True, "lat": far_la, "lon": far_lo},
                  {"id": "g", "kind": "beach", "area": True, "lat": near_la, "lon": near_lo},
                  {"id": "s", "kind": "bay", "area": True, "lat": far_la, "lon": far_lo}]
        shapes = AV.area_shapes(w, places, None)
        self.assertTrue(shapes[0].is_empty)
        self.assertEqual(len(AV.drone_area_samples(w, shapes[0], 1.0)), 0)
        self.assertAlmostEqual(shapes[1].distance(Point(0.0, 300.0)), 0.0)
        self.assertGreater(shapes[1].distance(Point(0.0, 250.0)), 30.0)  # not the inland point's surroundings
        self.assertFalse(shapes[2].is_empty)  # a bay keeps its disk (its point is in the water)
        dots, owns = AV.place_dots(w, places)
        got = AV.pano_places(w, [("s", far_la, far_lo)], dots, owns, np.array([True] * 3),
                             np.array([[p["lat"], p["lon"]] for p in places]), None, shapes, ["beach", "beach", "bay"])
        self.assertNotIn(0, [r[0] for r in got.get("s", [])])  # the unplaced beach is never listed

    def test_a_settlement_the_panorama_stands_in_is_at_the_horizon(self):
        w = world()
        la, lo = w.frame.latlon(50.0, 50.0)
        village = {"id": "v", "kind": "settlement", "area": True, "lat": la, "lon": lo}
        dots, owns = AV.place_dots(w, [village])
        got = AV.pano_places(w, [("s", *w.frame.latlon(0.0, 0.0))], dots, owns, np.array([True]), np.array([[la, lo]]),
                             None, {0: box(-100, -100, 100, 100)}, ["settlement"])["s"]
        (i, brg, el, d), = got
        self.assertEqual((i, el, d), (0, 0.0, 0))
        self.assertAlmostEqual(brg, 45.0, delta=0.5)

    def test_samples_nearest_first_within_reach(self):
        smp = AV.area_samples(box(100, -500, 400, 500), 0.0, 0.0, 300.0)
        self.assertLessEqual(len(smp), AV.AREA_MAX_SAMPLES)
        self.assertAlmostEqual(smp[0][0], 100.0, delta=1.0)
        self.assertTrue(all(d <= 300.0 for d, _, _ in smp))


class DotsAndDroneAreas(unittest.TestCase):
    def test_the_dots_height_by_kind(self):
        self.assertEqual(AV.dot_up({"kind": "monument", "kindLabel": "commemorative bust"}), 2.0)
        self.assertEqual(AV.dot_up({"kind": "place", "kindLabel": "artwork"}), 2.0)
        self.assertEqual(AV.dot_up({"kind": "cave"}), 3.0)
        self.assertEqual(AV.dot_up({"kind": "church"}), 8.0)  # (no footprint: a building's kind)
        self.assertEqual(AV.dot_up({"kind": "beach", "area": True}), 8.0)

    def test_a_beach_whose_point_is_out_of_frame_is_labelled_where_it_is_in_frame(self):
        # Salio Beach at the Kardamyli start: the beach fills the frame's upper left, its point outside it.
        w = world()
        la, lo = w.frame.latlon(-900.0, 600.0)  # the point: far left, out of a 72 deg frame looking north
        beach = {"id": "b", "kind": "beach", "area": True, "lat": la, "lon": lo}
        dots, owns = AV.place_dots(w, [beach])
        shape = box(-1000.0, 300.0, -100.0, 900.0)  # the beach runs into the frame's left side
        pts = AV.drone_area_samples(w, shape, 1.0)
        rows = [[k / 60, 0, *w.frame.latlon(0.0, 0.0), 300.0, 0.0, -20.0, 0, 1, -1, 0] for k in range(180)]
        track = {"fps": 60, "rows": rows, "hfovDeg": 72.0}
        self.assertEqual(AV.drone_visible(w, track, dots, owns, np.array([True])), [])  # point only: out of frame
        vis = AV.drone_visible(w, track, dots, owns, np.array([True]), area_pts={0: pts})
        (i, t0, t1, x, y, z), = vis
        self.assertEqual((i, t0, t1), (0, 0.0, 3.0))
        self.assertTrue(AV.frustum(np.array([0.0, 0.0, 300.0]), 0.0, -20.0, np.array([[x, y, z]]), 72.0, 16 / 9)[0])
        self.assertTrue(shape.buffer(1.0).contains(Point(x, y)))


class FarPeaks(unittest.TestCase):
    def test_a_peak_is_labelled_far_off_unless_a_ridge_hides_it(self):
        fr = Frame(36.85, 22.25)
        g = flat_grid(half=15000.0, step=100.0)
        g.z[:, np.abs(np.arange(g.z.shape[1]) * 100.0 - 15000.0 - 10000.0) < 50] = 1100.0  # a summit 10 km east
        sc = Scene(fr, [], np.array([0.0, 1.0]), np.array([[0.0, 0.0], [1.0, 0.0]]), np.array([100.0, 100.0]),
                   np.array([70.0, 70.0]))
        w = AV.World(fr, AV.Ground(g, g), sc, AV.Canopy(fr, []))
        la, lo = fr.latlon(10000.0, 0.0)
        peak = {"id": "p", "kind": "peak", "lat": la, "lon": lo, "groundEllM": 1100.0, "dotUpM": 0}
        church = {"id": "c", "kind": "church", "lat": la, "lon": lo, "groundEllM": 1100.0}
        dots, owns = AV.place_dots(w, [peak, church])
        self.assertEqual(dots[0, 2], 1100.0)  # worker3's ground at the summit, not the grid's
        rows = [[k / 60, 0, *fr.latlon(0.0, 0.0), 300.0, 90.0, 5.0, 0, 1, -1, 0] for k in range(240)]
        track = {"fps": 60, "rows": rows, "hfovDeg": 72.0}
        vis = AV.drone_visible(w, track, dots, owns, np.array([False, False]), ranges=AV.place_ranges([peak, church]))
        self.assertEqual({v[0] for v in vis}, {0})  # the peak at 10 km; a church that far is not labelled
        g.z[:, (np.abs(np.arange(g.z.shape[1]) * 100.0 - 15000.0 - 5000.0) < 150)] = 1500.0  # a ridge between
        self.assertEqual(AV.drone_visible(w, track, dots, owns, np.array([False, False]),
                                          ranges=AV.place_ranges([peak, church])), [])
        # A range (an area) that far is tested at its point too: hidden by the same ridge, from the air and the street.
        rng = {"id": "r", "kind": "natural_area", "area": True, "lat": la, "lon": lo, "groundEllM": 1100.0, "dotUpM": 0}
        d2, o2 = AV.place_dots(w, [rng])
        self.assertEqual(AV.drone_visible(w, track, d2, o2, np.array([True]), ranges=AV.place_ranges([rng])), [])
        self.assertEqual(AV.pano_places(w, [("s", *fr.latlon(0.0, 0.0))], d2, o2, np.array([True]),
                                        np.array([[la, lo]]), np.array([True])), {})


class Outputs(unittest.TestCase):
    def test_the_drone_intervals_and_the_panoramas_places(self):
        w = world(hill=(400.0, 600.0, 80.0))
        places = [{"id": "a", "lat": 0, "lon": 0}, {"id": "b", "lat": 0, "lon": 0, "area": True},
                  {"id": "c", "lat": 0, "lon": 0}]
        lat_a, lon_a = w.frame.latlon(0.0, 1000.0)
        lat_c, lon_c = w.frame.latlon(1000.0, 1000.0)
        places[0].update(lat=lat_a, lon=lon_a)
        places[1].update(lat=lat_c, lon=lon_c)
        places[2].update(lat=lat_c, lon=lon_c, dotUpM=0)
        dots, owns = AV.place_dots(w, places)
        self.assertEqual(dots[0, 2], 103.0)  # a point of no kind, no building, no dotUpM: 3 m up
        self.assertEqual(dots[2, 2], 100.0)
        areas = np.array([False, True, False])
        # A camera at the origin, 120 m up (220 ellipsoid), facing north for 10 s, then north-east for 10 s.
        rows = []
        for k in range(1200):
            la, lo = w.frame.latlon(0.0, 0.0)
            rows.append([k / 60, 0, la, lo, 160.0, 0.0 if k < 600 else 45.0, -5.0, 0, 1, -1, 0])
        vis = AV.drone_visible(w, {"fps": 60, "rows": rows, "hfovDeg": 72.0}, dots, owns, areas)
        self.assertEqual([v[0] for v in vis if v[1] == 0.0], [0])  # a: ahead, clear
        # c (north-east, behind the ridge from 60 m up): hidden; b at the same point is an area: in view, untested
        self.assertIn([1, 10.0, 20.0], vis)
        self.assertNotIn(2, [v[0] for v in vis])
        # A panorama 100 m south of a: sees it, bearing north, looking up at its dot.
        la, lo = w.frame.latlon(0.0, 900.0)
        got = AV.pano_places(w, [("7", la, lo)], dots, owns, areas, np.array([[p["lat"], p["lon"]] for p in places]))
        (i, brg, elev, dist), = got["7"]
        self.assertEqual((i, dist), (0, 100))
        self.assertAlmostEqual(brg, 0.0, delta=0.2)
        self.assertAlmostEqual(elev, math.degrees(math.atan2(103.0 - 102.5, 100.0)), delta=0.1)


class PlaceBuildings(unittest.TestCase):
    """buildings-ambient.json is saved every 50 places, and a rerun asks only the places not yet asked (LA,
    2026-11-23: a RAM stop lost about 650 of 1,135 place queries)."""

    @staticmethod
    def way(i):
        g = [{"lat": 34.0 + i * 1e-4 + d[0], "lon": -118.0 + d[1]} for d in ((0, 0), (1e-5, 0), (1e-5, 1e-5), (0, 0))]
        return {"type": "way", "id": i, "tags": {"building": "yes"}, "geometry": g}

    def test_saved_every_50_and_resumed(self):
        import json
        import tempfile
        from pathlib import Path
        places = [{"lat": 34.0 + i * 1e-3, "lon": -118.0} for i in range(130)]
        asked = []

        def query(bbox, stop_at=None):
            i = len(asked)
            asked.append(bbox)
            if stop_at is not None and i == stop_at:
                raise MemoryError("stopped")                        # a RAM stop part way
            return [self.way(i), self.way(0)]                       # way 0 is seen again and kept once
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "buildings-ambient.json"
            with self.assertRaises(MemoryError):
                AV.place_buildings(f, places, query=lambda b: query(b, stop_at=120))
            saved = json.loads(f.read_text(encoding="utf-8"))
            self.assertEqual(len(saved["around"]), 100)              # the last save: after place 100
            self.assertEqual(len(saved["buildings"]), 100)
            asked.clear()
            out = AV.place_buildings(f, places, query=query)
            self.assertEqual(len(asked), 30)                         # only the 30 not yet asked
            self.assertEqual(len(out["around"]), 130)
            self.assertEqual(len({b["id"] for b in out["buildings"]}), len(out["buildings"]))
            self.assertEqual(json.loads(f.read_text(encoding="utf-8")), out)   # saved at the end too
            asked.clear()
            AV.place_buildings(f, places, query=query)
            self.assertEqual(asked, [])                              # nothing left to ask
            self.assertFalse((Path(td) / "buildings-ambient.tmp").exists())


if __name__ == "__main__":
    unittest.main()
