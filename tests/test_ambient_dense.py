"""The ambient gather in a city (2026-11-23, the LA ride: 56 km through Los Angeles County): Overture asked as the
corridor's tiles, a saturated tile split in four and its places merged by id (tools/overture_places.mjs, run here
against a fake index), and Wikipedia GeoSearch's full circles asked again as smaller ones. No network.
python -m unittest tests.test_ambient_dense"""
from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from engine import ambient as A

ROOT = Path(__file__).resolve().parents[1]
LAT0, LON0 = 34.1, -118.0
KY = 111195.0
KX = KY * math.cos(math.radians(LAT0))


def diagonal_rail(km=40.0, n=400):
    """North-east at 45 degrees for km."""
    d = km * 1000 / math.sqrt(2)
    return A.Rail([{"s": km * 1000 * i / (n - 1), "lat": LAT0 + d * i / (n - 1) / KY, "lon": LON0 + d * i / (n - 1) / KX}
                   for i in range(n)])


FAKE_INDEX = r"""
// A fake godseye placesIndex: places on a grid every `step` degrees in the box; at most `limit` a box.
export function createPlacesIndex({ dir }) {
  const step = 0.002;
  return {
    pins({ west, south, east, north, limit }) {
      const all = [];
      for (let j = Math.ceil(south / step); j <= Math.floor(north / step); j++)
        for (let i = Math.ceil(west / step); i <= Math.floor(east / step); i++)
          all.push({ id: `pl:${i}:${j}`, name: `P ${i}:${j}`, basic: 'museum', confidence: 0.9, at: [i * step, j * step] });
      return { status: 200, version: 'fake', body: { saturated: all.length > limit, places: all.slice(0, limit) } };
    },
  };
}
"""


class Tiles(unittest.TestCase):
    def test_the_tiles_cover_the_corridor_and_not_the_whole_box(self):
        rail = diagonal_rail()
        boxes = A.corridor_boxes(rail, 2000.0)
        side = lambda b: (b["north"] - b["south"]) * KY  # noqa: E731
        self.assertAlmostEqual(side(boxes[0]), A.OVERTURE_TILE_M, delta=1)
        whole = (math.ceil(((rail.lat.max() - rail.lat.min()) * KY + 4000) / 4000)
                 * math.ceil(((rail.lon.max() - rail.lon.min()) * KX + 4000) / 4000))
        self.assertLess(len(boxes), whole / 2)               # a diagonal route: far fewer tiles than its box holds
        # every point of the corridor (the Rail and 2 km either side) lies in a tile
        for i in range(0, len(rail.lat), 7):
            for off in (-1990, 0, 1990):
                la = rail.lat[i] + off / math.sqrt(2) / KY
                lo = rail.lon[i] - off / math.sqrt(2) / KX
                self.assertTrue(any(b["south"] <= la <= b["north"] and b["west"] <= lo <= b["east"] for b in boxes),
                                (i, off))

    def test_overture_asks_the_tiles(self):
        rail = diagonal_rail(10.0, 50)
        seen = []
        A.overture_places(rail, 2000.0, run=lambda q: seen.append(q) or {"places": [], "boxes": 3, "saturated": True})
        self.assertEqual(seen[0]["boxes"], A.corridor_boxes(rail, 2000.0))
        self.assertNotIn("west", seen[0])
        self.assertEqual(A.overture_places.last, {"boxes": 3, "saturated": True})


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Helper(unittest.TestCase):
    """tools/overture_places.mjs against a fake index (JE_GODSEYE pointing at it)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        (t / "gev" / "server" / "providers" / "overture").mkdir(parents=True)
        (t / "gev" / "server" / "providers" / "overture" / "placesIndex.js").write_text(FAKE_INDEX, encoding="utf-8")
        (t / "ov" / "places").mkdir(parents=True)
        self.env = {**os.environ, "JE_GODSEYE": str(t / "gev"), "JE_OVERTURE_DIR": str(t / "ov")}

    def tearDown(self):
        self.tmp.cleanup()

    def ask(self, q):
        r = subprocess.run(["node", str(ROOT / "tools" / "overture_places.mjs")], input=json.dumps(q), capture_output=True,
                           text=True, encoding="utf-8", env=self.env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_a_saturated_box_is_split_until_every_place_comes_back(self):
        box = {"west": 0.0001, "south": 0.0001, "east": 0.0199, "north": 0.0199}   # 9 x 9 places
        one = self.ask({**box, "limit": 30, "minEdgeDeg": 0.0001})
        self.assertEqual(len(one["places"]), 81)
        self.assertFalse(one["saturated"])
        self.assertGreater(one["boxes"], 1)
        self.assertEqual(len({p["id"] for p in one["places"]}), 81)

    def test_overlapping_tiles_merge_by_id(self):
        a = {"west": 0.0001, "south": 0.0001, "east": 0.0119, "north": 0.0199}
        b = {"west": 0.0079, "south": 0.0001, "east": 0.0199, "north": 0.0199}
        got = self.ask({"boxes": [a, b], "limit": 1000})
        self.assertEqual(got["boxes"], 2)
        self.assertEqual(len(got["places"]), 81)

    def test_a_tile_full_at_its_smallest_says_so(self):
        got = self.ask({"west": 0.0001, "south": 0.0001, "east": 0.0199, "north": 0.0199, "limit": 2, "minEdgeDeg": 0.01})
        self.assertTrue(got["saturated"])
        self.assertEqual(got["boxes"], 5)                      # the box, then its four quarters (at the smallest edge)
        self.assertEqual(len(got["places"]), 8)

    def test_one_box_as_before(self):
        got = self.ask({"west": 0.0001, "south": 0.0001, "east": 0.0059, "north": 0.0059, "limit": 1000})
        self.assertEqual((got["boxes"], len(got["places"]), got["saturated"]), (1, 4, False))


class GeoSearch(unittest.TestCase):
    def test_a_full_circle_is_asked_again_smaller(self):
        rail = diagonal_rail(2.0, 20)
        asked = []

        def get_json(tag, url, params, **kw):
            if params.get("list") == "geosearch":
                r = int(params["gsradius"])
                asked.append(r)
                lat, lon = map(float, params["gscoord"].split("|"))
                n = A.GEO_LIMIT if r >= 1500 else 3                  # the city: full at 3 km and 1.5 km
                base = int(abs(lat * 1e4)) * 1000 + len(asked) * 10
                return {"query": {"geosearch": [{"pageid": base + k, "title": f"T{base + k}", "lat": lat, "lon": lon}
                                                for k in range(n)]}}
            return {"query": {"pages": []}}
        with mock.patch.object(A.TS, "_get_json", get_json):
            pages = A.wikipedia_pages(rail, 2000.0, "en")
        n_top = len(rail.circles(A.GEO_R, 2000.0))
        self.assertEqual(asked.count(3000), n_top)
        self.assertEqual(asked.count(1500), 7 * n_top)          # each full circle as seven of half the radius
        self.assertEqual(asked.count(750), 49 * n_top)          # and those full ones again
        self.assertNotIn(375, asked)                            # never under GEO_MIN_R (400 m)
        self.assertGreater(len(pages), A.GEO_LIMIT)

    def test_sub_circles_cover_the_circle(self):
        subs = A.sub_circles(LAT0, LON0, 3000.0)
        self.assertEqual(len(subs), 7)
        for ang in range(0, 360, 15):
            for rr in (0.0, 1500.0, 2990.0):
                la = LAT0 + rr * math.cos(math.radians(ang)) / KY
                lo = LON0 + rr * math.sin(math.radians(ang)) / KX
                self.assertTrue(any(math.hypot((la - a) * KY, (lo - b) * KX) <= r + 1 for a, b, r in subs), (ang, rr))


if __name__ == "__main__":
    unittest.main()
