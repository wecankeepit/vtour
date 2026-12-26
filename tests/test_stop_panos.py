"""A stop's panorama chosen for seeing its place (engine/stop_panos.py), on a synthetic route with stand-ins for the
metadata endpoint, Re:Earth and Overpass: python -m unittest tests.test_stop_panos"""
import math
import unittest

from shapely.geometry import Polygon

from engine import stop_panos as SP
from engine.geo import haversine_m, to_metric

LAT0, LON0 = 39.29, -76.61  # Baltimore: the default metric CRS (UTM 18N) is true there
M_LAT = 111320.0
M_LON = 111320.0 * math.cos(math.radians(LAT0))


def ll(x, y):
    """(lat, lon) x metres east and y north of the origin."""
    return LAT0 + y / M_LAT, LON0 + x / M_LON


def rail(stop_xy, stop_s):
    """A route due north from the origin, 1 km, one stop: the place at stop_xy, its s on the route stop_s."""
    S = []
    for k in range(201):
        la, lo = ll(0.0, 5.0 * k)
        S.append({"s": 5.0 * k, "lat": la, "lon": lo, "heading": 0.0})
    la, lo = ll(*stop_xy)
    return {"samples": S, "stops": [{"id": "st", "title": "Tower", "s": stop_s, "lat": la, "lon": lo}]}


class Meta:
    """The metadata endpoint over a list of panoramas (x, y, id, copyright, indoor): the nearest within the radius;
    the outdoor search leaves indoor ones out."""

    def __init__(self, panos):
        self.panos = [{"id": i, "lat": ll(x, y)[0], "lon": ll(x, y)[1], "copyright": c, "indoor": ind}
                      for x, y, i, c, ind in panos]
        self.calls = []

    def __call__(self, key, lat, lon, radius, source, fresh=False):
        self.calls.append(source)
        assert isinstance(radius, int), "the endpoint refuses a radius like 30.0"
        pool = [p for p in self.panos if source != "outdoor" or not p["indoor"]]
        best = min(pool, key=lambda p: haversine_m(lat, lon, p["lat"], p["lon"]), default=None)
        if best is None or haversine_m(lat, lon, best["lat"], best["lon"]) > radius:
            return {"status": "ZERO_RESULTS"}
        return {"status": "OK", "pano_id": best["id"], "copyright": best["copyright"], "date": "2025-05",
                "location": {"lat": best["lat"], "lng": best["lon"]}}


def bld(bid, x0, y0, x1, y1, h=9.0, name=None):
    pts = [to_metric(ll(x, y)[1], ll(x, y)[0]) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
    return {"id": bid, "poly": Polygon(pts), "heightM": h, "name": name}


def flat(points):
    return [0.0 for _ in points]


class Choose(unittest.TestCase):
    def choose(self, place, stop_s, panos, blds=(), layout="drone-led", ground=flat, package=(), veg=()):
        r = rail(place, stop_s)
        self.meta = Meta(panos)
        pk = [{"id": i, "lat": ll(x, y)[0], "lon": ll(x, y)[1], "s": y, "capturedAt": "2012-01",
               "credit": "© 2026 Google"} for x, y, i in package]
        res = SP.choose({"rail": r, "panos": pk}, "key", layout=layout, meta=self.meta, ground_fn=ground,
                        buildings_fn=lambda lat, lon, radius=200: list(blds),
                        vegetation_fn=lambda lat, lon, radius=200: list(veg))
        self.assertEqual(len(res), 1)
        return res[0]

    def test_no_official_sees_the_tower_so_a_contributor_photosphere_beside_it_does(self):
        # The Mourtzinos case: the package's only pano is far along the route; a house hides the official one
        # 60 m off; a contributor stood 3 m from the tower.
        r = self.choose((80.0, 300.0), 300.0,
                        [(20.0, 300.0, "official-lane", "© 2026 Google", False),
                         (80.0, 297.0, "photosphere", "© Cloudprint P. C.", False)],
                        blds=[bld("house", 40.0, 290.0, 50.0, 310.0)], package=[(0.0, 700.0, "far-pano")])
        p = r["dwellPano"]
        self.assertEqual(p["panoId"], "photosphere")
        self.assertTrue(p["contributor"])
        self.assertEqual(p["author"], "Cloudprint P. C.")
        self.assertIs(p["headingTrusted"], False)  # a photosphere's own north is not to be trusted
        self.assertTrue(p["lineOfSight"])
        self.assertAlmostEqual(p["heading"], 0.0, delta=1.0)  # it faces the place, 3 m north
        self.assertGreater(p["pitch"], 0)  # looking up the tower
        self.assertIn("contributor", p["why"])
        lane = next(c for c in r["candidates"] if c["panoId"] == "official-lane")
        self.assertEqual(lane["blockedBy"], ["house"])

    def test_an_official_pano_that_sees_it_wins_over_a_nearer_contributor(self):
        r = self.choose((80.0, 300.0), 300.0,
                        [(20.0, 300.0, "official-lane", "© 2026 Google", False),
                         (80.0, 297.0, "photosphere", "© Someone", False)])
        p = r["dwellPano"]
        self.assertEqual(p["panoId"], "official-lane")
        self.assertNotIn("contributor", p)
        self.assertAlmostEqual(p["heading"], 90.0, delta=1.0)

    def test_an_indoor_photosphere_is_never_taken(self):
        r = self.choose((80.0, 300.0), 300.0,
                        [(20.0, 300.0, "official-lane", "© 2026 Google", False),
                         (80.0, 298.0, "indoor", "© Shop", True)],
                        blds=[bld("house", 40.0, 290.0, 50.0, 310.0)])
        self.assertEqual(r["dwellPano"]["panoId"], "official-lane")
        self.assertFalse(r["dwellPano"]["lineOfSight"])
        self.assertNotIn("indoor", {c["panoId"] for c in r["candidates"]})

    def test_the_street_layout_stands_on_the_route(self):
        # The walk stands in its dwell pano: one 80 m off the route is left out there, kept in a drone-led tour.
        panos = [(0.0, 330.0, "on-route", "© 2026 Google", False),
                 (75.0, 300.0, "off-route", "© 2026 Google", False)]
        street = self.choose((80.0, 300.0), 300.0, panos, layout="street")
        self.assertEqual(street["dwellPano"]["panoId"], "on-route")
        self.assertNotIn("off-route", {c["panoId"] for c in street["candidates"]})
        drone = self.choose((80.0, 300.0), 300.0, panos)
        self.assertEqual(drone["dwellPano"]["panoId"], "off-route")
        self.assertAlmostEqual(drone["dwellPano"]["s"], 300.0, delta=1.0)  # the tour stands where it projects

    def test_a_ridge_between_blocks_the_sight(self):
        def ridge(points):  # 40 m high half way from the road to a place 200 m east
            return [40.0 if 0.3 < (to_metric(lo, la)[0] - to_metric(LON0, LAT0)[0]) / 200.0 < 0.7 else 0.0
                    for la, lo in points]
        r = self.choose((200.0, 300.0), 300.0, [(0.0, 300.0, "road", "© 2026 Google", False)], ground=ridge)
        self.assertFalse(r["dwellPano"]["lineOfSight"])
        self.assertEqual(r["candidates"][0]["terrain"], "blocks")
        r = self.choose((200.0, 300.0), 300.0, [(0.0, 300.0, "road", "© 2026 Google", False)])
        self.assertTrue(r["dwellPano"]["lineOfSight"])

    def test_the_towers_own_footprint_beside_its_node_does_not_hide_it(self):
        # The Christea case: the node sits 4 m outside its own footprint.
        tower = bld("tower", 84.0, 295.0, 94.0, 305.0, h=15.0)
        r = self.choose((80.0, 300.0), 300.0, [(20.0, 300.0, "lane", "© 2026 Google", False)], blds=[tower])
        self.assertTrue(r["dwellPano"]["lineOfSight"])
        r = self.choose((80.0, 300.0), 300.0, [(120.0, 300.0, "lane-east", "© 2026 Google", False)], blds=[tower])
        self.assertTrue(r["dwellPano"]["lineOfSight"], "seen from beyond: its far wall is its facade")
        self.assertEqual(r["dwellPano"]["target"], "building")


class DwellPanos(unittest.TestCase):
    def test_a_contributor_pick_is_captured_marked_and_the_layout_passed(self):
        from unittest import mock
        from engine import package as PK
        r = rail((80.0, 300.0), 300.0)
        pick = {"panoId": "photosphere", "s": 300.0, "lat": r["stops"][0]["lat"], "lon": r["stops"][0]["lon"],
                "date": "2022-01", "credit": "© Ann", "contributor": True, "author": "Ann"}
        with mock.patch.object(SP, "choose", return_value=[{"stop": "st", "dwellPano": pick}]) as ch,                 mock.patch.object(PK, "env", return_value="key"):
            cands = []
            picks = PK._dwell_panos(r, cands, layout="drone-led")
        self.assertEqual(ch.call_args.kwargs["layout"], "drone-led")
        self.assertEqual(picks["st"]["panoId"], "photosphere")
        self.assertEqual([(c["panoId"], c.get("contributor"), c["dwell"]) for c in cands], [("photosphere", True, True)])


def area(kind, x0, y0, x1, y1):
    pts = [to_metric(ll(x, y)[1], ll(x, y)[0]) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
    return (kind, Polygon(pts))


class Canopy(Choose):
    """A sightline more than 5 m under a mapped canopy does not see the place (2026-11-19, the Kardamyli ride: by eye
    Fermor's pick showed a wall of trees and Leuktron's an olive grove; measured 24 m under wood and 24 m under olives)."""

    def test_fermor(self):
        # The house 300 m up the route, 60 m west of it. Its pick 91.5 m away looks through 24 m of wood; another
        # official 147.7 m away through 9 m; a contributor's photosphere 31.7 m from the house sees it clear.
        place = (-60.0, 300.0)
        # (The two officials are in the package, as n0TQ was; the photosphere is found round the house.)
        package = [(-60.0 + 91.5, 300.0, "n0TQ"), (-60.0, 300.0 - 147.7, "c8QM")]
        panos = [(-60.0 - 31.7, 300.0, "photosphere", "© Cloudprint P. C.", False)]
        veg = [area("wood", -60.0 + 40.0, 290.0, -60.0 + 64.0, 310.0),     # 24 m across n0TQ's line
               area("wood", -70.0, 300.0 - 80.0, -50.0, 300.0 - 71.0)]    # 9 m across c8QM's
        r = self.choose(place, 300.0, panos, veg=veg, package=package)
        rows = {c["panoId"]: c for c in r["candidates"]}
        self.assertAlmostEqual(rows["n0TQ"]["underCanopyM"], 24.0, delta=3.1)
        self.assertAlmostEqual(rows["c8QM"]["underCanopyM"], 9.0, delta=3.1)
        self.assertFalse(rows["n0TQ"]["lineOfSight"] or rows["c8QM"]["lineOfSight"])
        self.assertEqual(r["dwellPano"]["panoId"], "photosphere")
        self.assertIs(r["dwellPano"]["headingTrusted"], False)
        # Without the woods the nearer official would see it, and win (official first).
        self.assertEqual(self.choose(place, 300.0, panos, package=package)["dwellPano"]["panoId"], "n0TQ")

    def test_leuktron(self):
        # The castle 165 m from the road; the sightline from 2.5 m rises slowly, so the olive grove beside the road
        # (5 m canopy) covers its first 21-24 m. No panorama sees it: the pick is kept but marked as not seeing.
        place = (165.0, 300.0)
        panos = [(0.0, 300.0, "C5nq", "© 2026 Google", False), (0.0, 310.0, "DGG1", "© 2026 Google", False)]
        veg = [area("orchard", 3.0, 280.0, 27.0, 320.0), area("heath", 30.0, 280.0, 150.0, 320.0)]
        r = self.choose(place, 300.0, panos, veg=veg)
        rows = {c["panoId"]: c for c in r["candidates"]}
        self.assertAlmostEqual(rows["C5nq"]["underCanopyM"], 24.0, delta=3.1)
        self.assertEqual(set(rows["C5nq"]["canopy"]), {"orchard"}, "heath (0.5 m) hides nothing")
        self.assertFalse(r["dwellPano"]["lineOfSight"])
        self.assertIn("no candidate has a clear line of sight", r["dwellPano"]["why"])

    def test_a_canopy_the_sightline_clears_or_a_short_one_does_not_hide(self):
        place = (165.0, 300.0)
        panos = [(0.0, 300.0, "road", "© 2026 Google", False)]
        far = [area("orchard", 120.0, 280.0, 150.0, 320.0)]  # the line is over 5 m by then
        self.assertTrue(self.choose(place, 300.0, panos, veg=far)["dwellPano"]["lineOfSight"])
        short = [area("wood", 50.0, 280.0, 54.0, 320.0)]  # 4 m of wood: within CANOPY_MAX_M
        r = self.choose(place, 300.0, panos, veg=short)
        self.assertTrue(r["dwellPano"]["lineOfSight"])
        self.assertLessEqual(r["candidates"][0]["underCanopyM"], SP.CANOPY_MAX_M)


class Helpers(unittest.TestCase):
    def test_place_panos_rings(self):
        meta = Meta([(0.0, 40.0, "official", "© 2026 Google", False),
                     (5.0, 5.0, "photo", "© Ann", False),
                     (2.0, 0.0, "indoor", "© Cafe", True),
                     (0.0, 400.0, "far", "© 2026 Google", False)])
        la, lo = ll(0.0, 0.0)
        found, probes = SP.place_panos("key", la, lo, meta=meta)
        self.assertEqual(set(found), {"official", "photo"})
        self.assertTrue(found["official"]["official"])
        self.assertFalse(found["photo"]["official"])
        self.assertEqual(probes, len(meta.calls))
        self.assertEqual(sum(n for _, n in SP.PLACE_RINGS), meta.calls.count("outdoor"))
        self.assertLess(meta.calls.count("default"), meta.calls.count("outdoor"), "default only where outdoor found no official")

    def test_terrain_clear(self):
        la0, lo0 = ll(0.0, 0.0)
        la1, lo1 = ll(300.0, 0.0)
        hill = lambda pts: [12.0 if 0.3 < k / (len(pts) - 1) < 0.7 else 0.0 for k in range(len(pts))]  # noqa: E731
        self.assertEqual(SP.terrain_clear((la0, lo0, 2.5), (la1, lo1, 8.0), hill)[0], False)
        self.assertEqual(SP.terrain_clear((la0, lo0, 2.5), (la1, lo1, 30.0), hill)[0], True)
        self.assertIsNone(SP.terrain_clear((la0, lo0, 2.5), (la1, lo1, 8.0), lambda pts: [None] * len(pts))[0])

    def test_author(self):
        self.assertEqual(SP.author_of("© Cloudprint P. C."), "Cloudprint P. C.")
        self.assertEqual(SP.author_of(None), "")
        self.assertEqual(SP.author_of("From the Owner, Photo by: Cloudprint P. C."), "Cloudprint P. C.")  # Map Tiles


if __name__ == "__main__":
    unittest.main()
