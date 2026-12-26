"""tools/open_tour.py: a tour from openly licensed pictures only, on made-up Panoramax answers (no network)."""
import unittest
from unittest import mock

from tools import open_tour as T


def item(i, lat, lic="CC-BY-SA-4.0", az=0.0, maker="A. Maker", fov=360):
    return {"id": f"p{i}", "geometry": {"coordinates": [2.0, lat]}, "assets": {"hd": {"href": f"https://x/{i}.jpg"}},
            "providers": [{"name": "The host", "roles": ["host"]}] + ([{"name": maker, "roles": ["producer"]}] if maker else []),
            "properties": {"license": lic, "view:azimuth": az, "datetime": "2025-06-01T10:00:00Z",
                           "pers:interior_orientation": {"field_of_view": fov}}}


WALK = [item(i, 48.0 + i * 3 / 111194.93) for i in range(20)]   # north, a picture every 3 m


class OpenTour(unittest.TestCase):
    def choose(self, items, **plan):
        with mock.patch.object(T, "sequence_items", lambda sid: [i for i in items if T.is_360(i)]):
            return T.choose({"parts": [{"sequence": "s"}], **plan})

    def test_spacing_heading_and_credit(self):
        ps = self.choose(WALK, spacingM=7)
        self.assertEqual([p["id"] for p in ps][:3], ["p0", "p3", "p6"])
        self.assertAlmostEqual(ps[1]["s"], 9.0, places=1)
        self.assertTrue(all(min(p["heading"], 360 - p["heading"]) < 0.1 for p in ps))
        self.assertEqual((ps[0]["credit"], ps[0]["license"], ps[0]["date"]), ("A. Maker", "CC BY-SA 4.0", "2025-06-01"))

    def test_a_part_can_be_walked_backwards(self):
        ps = self.choose(WALK, parts=[{"sequence": "s", "first": "p12", "last": "p2"}], spacingM=7)
        self.assertEqual(ps[0]["id"], "p12")
        self.assertAlmostEqual(ps[0]["heading"], 180.0, places=1)

    def test_refuses_what_may_not_be_shared(self):
        with self.assertRaisesRegex(SystemExit, "licence"):
            self.choose(WALK[:5] + [item(5, WALK[5]["geometry"]["coordinates"][1], lic="proprietary")] + WALK[6:], spacingM=1)
        nameless = {**WALK[0], "providers": []}
        with self.assertRaisesRegex(SystemExit, "no maker"):
            self.choose([nameless] + WALK[1:])
        with self.assertRaisesRegex(SystemExit, "closer together"):
            self.choose(WALK + [item(30, 48.01)])

    def test_stops_stand_at_the_nearest_picture_and_look_at_the_place(self):
        ps = self.choose(WALK, spacingM=7)
        st = T.stops_of({"stops": [{"title": "Tower", "lat": ps[2]["lat"], "lon": 2.001, "text": "word " * 26}]}, ps)[0]
        self.assertEqual((st["pano"], st["s"]), (2, ps[2]["s"]))
        self.assertAlmostEqual(st["heading"], 90.0, delta=0.5)
        self.assertEqual(st["narrationS"], 10.0)

    def test_a_stop_can_name_its_picture_and_heading(self):
        ps = self.choose(WALK, spacingM=7)
        stop = {"title": "Tower", "lat": ps[2]["lat"], "lon": 2.001, "text": "word"}
        self.assertEqual(T.stops_of({"stops": [{**stop, "picture": ps[4]["id"]}]}, ps)[0]["pano"], 4)
        self.assertEqual(T.stops_of({"stops": [{**stop, "heading": 12.5}]}, ps)[0]["heading"], 12.5)
        with self.assertRaisesRegex(SystemExit, "not on the walk"):
            T.stops_of({"stops": [{**stop, "picture": "p1"}]}, ps)


if __name__ == "__main__":
    unittest.main()
