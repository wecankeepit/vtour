"""MSFS's ground along the route (engine/simground.py): python -m unittest tests.test_simground"""
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from engine import simground as SG


def route(length=1000.0, ground=100.0):
    return np.array([[s, 36.8, 22.3, ground] for s in np.arange(0.0, length + 0.1, 5.0)])


class Grid(unittest.TestCase):
    def test_dz_is_sim_ground_plus_geoid_minus_ours(self):
        # A hairpin 13 m lower in MSFS between s 400 and 600, level elsewhere (our ground 100 m ellipsoid, geoid 25 m).
        rd = []
        for s in np.arange(0.0, 1000.1, 20.0):
            sim = 75.0 - (13.0 if 400 <= s <= 600 else 0.0)
            rd += [(s, sim), (s, sim + 0.2)]
        g = SG.dz_grid(rd, route(), 25.0, 1000.0)
        dz = g["dzM"]
        self.assertEqual(len(dz), 51)
        self.assertAlmostEqual(dz[25], -13.0, delta=0.2)   # s 500
        self.assertAlmostEqual(dz[5], 0.0, delta=0.2)      # s 100
        self.assertAlmostEqual(g["maxAbsDzM"], 13.0, delta=0.3)
        self.assertEqual((g["probes"], g["points"], g["covered"]), (102, 51, 1.0))

    def test_outliers_clamp_gaps_and_nothing_near(self):
        rd = [(s, 75.0) for s in np.arange(0.0, 400.1, 20.0)]
        rd += [(200.0, 75.0), (200.0, 75.0 + 30)]        # one wild reading of three at a point: its median holds
        rd.append((210.0, 75.0 + 25))                    # a wild point among level neighbours: dropped
        rd += [(s, 75.0 + 60) for s in np.arange(700.0, 800.1, 20.0)]   # a stretch 60 m off: clamped to 40
        g = SG.dz_grid(rd, route(), 25.0, 1000.0)
        dz = g["dzM"]
        self.assertAlmostEqual(dz[10], 0.0, delta=0.1)   # s 200
        self.assertEqual(g["kept"], g["points"] - 1)
        self.assertEqual(dz[37], 40.0)                   # s 740
        self.assertTrue(0 < dz[27] < 40)                 # s 540: a 260 m gap, a straight line across it
        self.assertIsNone(dz[50])                        # s 1000: no reading near
        rd2 = [(0.0, 75.0), (200.0, 75.0 - 10)]          # a 200 m gap: a straight line across it
        g2 = SG.dz_grid(rd2, route(), 25.0, 1000.0)
        self.assertAlmostEqual(g2["dzM"][5], -5.0, delta=1.0)


class Files(unittest.TestCase):
    def test_a_reading_repeating_the_previous_points_is_dropped(self):
        with tempfile.TemporaryDirectory() as d:
            j = Path(d)
            (j / "x.probes.csv").write_text("s,simGroundM" + chr(10) + chr(10).join(
                ["17380,61.04", "17400,64.42", "17380,61.04", "17400,68.5", "17420,68.5", "17420,73.07"]) + chr(10), encoding="utf-8")
            self.assertEqual(SG.read_probes(j), [(17380.0, 61.04), (17400.0, 64.42), (17380.0, 61.04), (17400.0, 68.5),
                                                 (17420.0, 73.07)])
            (j / "x.probes.csv").write_text("s,simGroundM" + chr(10) + chr(10).join(
                ["0,0.0", "20,0.0", "0,0.0", "20,0.0"]) + chr(10), encoding="utf-8")   # the sea: repeats kept
            self.assertEqual(len(SG.read_probes(j)), 4)

    def test_export_reads_every_probes_file_and_versions_its_output(self):
        with tempfile.TemporaryDirectory() as d:
            jdir, out = Path(d) / "j", Path(d) / "web"
            jdir.mkdir()
            out.mkdir()
            hdr = "s,lat,lon,simGroundM,acLat,acLon,acAltM,t,try\n"
            (jdir / "camera-msfs-chase-v2.bridge.probes.csv").write_text(
                hdr + "".join(f"{s},36.8,22.3,62.0,36.8,22.3,1700,{s / 10},1\n" for s in range(0, 501, 20)), encoding="utf-8")
            (jdir / "camera-msfs-chase-v2.s400-1000.bridge.probes.csv").write_text(
                hdr + "".join(f"{s},36.8,22.3,62.0,36.8,22.3,1700,{s / 10},1\n" for s in range(520, 1001, 20)) + "bad,row\n",
                encoding="utf-8")
            (out / "ground-20261101T000000.json").write_text("{}", encoding="utf-8")
            track = {"route": route().tolist()}
            info = SG.export(jdir, out, track, {"heightDatum": {"geoidOffsetM": 25.0}}, log=lambda m: None, version="20261124T120000")
            self.assertEqual(info["file"], "ground-20261124T120000.json")
            self.assertEqual(sorted(p.name for p in out.iterdir()), ["ground-20261124T120000.json"])
            doc = json.loads((out / info["file"]).read_text(encoding="utf-8"))
            self.assertEqual(doc["format"], SG.FORMAT)
            self.assertEqual(doc["probes"], 51)
            self.assertTrue(all(abs(v + 13.0) < 0.05 for v in doc["dzM"]))   # 62 + 25 - 100
            (out / "manifest.json").write_text(json.dumps({"ground": {"file": info["file"]}}), encoding="utf-8")
            self.assertEqual(SG.current(out).name, info["file"])
            self.assertEqual(SG.stale(["ground.json", info["file"], "ground-20261101T000000.json", "manifest.json"], [info["file"]]),
                             ["ground.json", "ground-20261101T000000.json"])
            self.assertIsNone(SG.export(Path(d) / "none", out, track, {}, log=lambda m: None))


if __name__ == "__main__":
    unittest.main()
