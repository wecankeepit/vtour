"""The web package's terrain grid (engine/terraingrid.py): python -m unittest tests.test_terraingrid"""
import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from engine import terraingrid as T


def route(km=3.0):
    """A straight route north from (36.85, 22.25), a sample every 100 m."""
    n = int(km * 10) + 1
    return [{"lat": 36.85 + math.degrees(k * 100.0 / T.R), "lon": 22.25, "s": k * 100.0} for k in range(n)]


class Grid(unittest.TestCase):
    def test_the_grid_covers_the_corridor_at_about_25_m(self):
        S = route()
        spec = T.grid_spec(S)
        self.assertAlmostEqual(spec["dLat"] * math.pi / 180 * T.R, 25.0, places=6)
        self.assertAlmostEqual(spec["dLon"] * math.pi / 180 * T.R * math.cos(math.radians(36.8635)), 25.0, delta=0.05)
        self.assertLessEqual(spec["lon0"], 22.25 - math.degrees(1000 / (T.R * math.cos(math.radians(36.85)))))
        m = T.corridor_mask(S, spec)
        self.assertEqual(m.shape, (spec["h"], spec["w"]))
        # about (2 x 1025 m x 3 km + pi 1025^2) / 625 cells
        self.assertAlmostEqual(m.sum(), (2 * 1025 * 3000 + math.pi * 1025 ** 2) / 625, delta=150)
        self.assertFalse(m[0, 0])  # the box's corner is outside the corridor

    def test_a_long_route_takes_coarser_cells(self):
        self.assertEqual(T.grid_spec(route(3))["stepM"], 25.0)
        self.assertGreater(T.grid_spec([{"lat": 39, "lon": -77, "s": 0}, {"lat": 40, "lon": -76, "s": 180670}])["stepM"], 50)

    def test_encode_and_read_back(self):
        z = np.array([[np.nan, 12.34], [1344.06, -3.2]])
        raw, off = T.encode(z)
        self.assertEqual(len(raw), 8)
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "terrain").mkdir()
            (Path(d) / T.FILE).write_bytes(raw)
            man = T.manifest_part({"w": 2, "h": 2, "lat0": 0, "lon0": 0, "dLat": 1, "dLon": 1, "stepM": 25,
                                   "corridorM": 1000}, off)
            back = T.read(Path(d), man)
        self.assertTrue(np.isnan(back[0, 0]))
        np.testing.assert_allclose(back[np.isfinite(back)], [12.3, 1344.1, -3.2], atol=0.051)

    def test_the_sea_lies_at_its_surface(self):
        self.assertEqual(T.sea_level({"elevation": -12.0, "geoid": 24.5, "ellipsoid": 12.5}), 24.5)
        self.assertEqual(T.sea_level({"elevation": 100.0, "geoid": 24.5, "ellipsoid": 124.5}), 124.5)
        self.assertTrue(math.isnan(T.sea_level(None)))
        with self.assertRaises(ValueError):
            T.encode(np.array([[0.0, 7000.0]]))

    def test_export_asks_only_the_corridor_once(self):
        S = route(1.0)
        asked = []

        def heights(pts):
            asked.extend(pts)
            return [{"ellipsoid": 30.0 + 1000.0 * (la - 36.85)} for la, lo in pts]
        with tempfile.TemporaryDirectory() as d, mock.patch("engine.terrain.heights", side_effect=heights):
            data, out = Path(d) / "data", Path(d) / "web"
            (data / "journeys" / "x").mkdir(parents=True)
            man = T.export(data, "x", out, S)
            n = len(asked)
            spec = T.grid_spec(S)
            self.assertEqual(n, int(T.corridor_mask(S, spec).sum()))
            z = T.read(out, man)
            self.assertEqual(json.loads((out / "terrain" / "ground.json").read_text(encoding="utf-8")), man)
            self.assertEqual((out / T.FILE).stat().st_size, man["bytes"])
            r, c = 50, man["w"] // 2  # a cell in the corridor: its height back to the decimetre
            self.assertAlmostEqual(z[r, c], 30.0 + 1000.0 * (man["lat0"] + r * man["dLat"] - 36.85), delta=0.051)
            T.export(data, "x", out, S)  # cached: Re:Earth not asked again
            self.assertEqual(len(asked), n)


if __name__ == "__main__":
    unittest.main()
