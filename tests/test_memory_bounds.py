"""The drone export's memory, bounded whatever the route (2026-11-23: the 56 km LA export froze the 16 GB PC):
the memory guard, the buildings files read and written a line at a time, Overture read along the corridor only, the
planner's back pointers on disk, the v1 path read from its CSV. python -m unittest tests.test_memory_bounds"""
import json
import math
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from engine import chase_los as L
from engine import chase_v2 as C
from engine import memguard


class Guard(unittest.TestCase):
    def test_it_stops_a_big_process_on_low_ram_and_any_process_over_its_limit(self):
        env = {k: v for k, v in os.environ.items() if k != "JE_MEMGUARD"}
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.object(memguard, "status", return_value=(0.5, 2.0)):
                with self.assertRaises(memguard.MemoryGuard) as e:
                    memguard.check("stage x")
                self.assertIn("free RAM 0.50 GB", str(e.exception))
            with mock.patch.object(memguard, "status", return_value=(0.5, 0.1)):
                memguard.check("a small job on a busy PC")  # not what pages it: goes on
            with mock.patch.object(memguard, "status", return_value=(8.0, 4.5)):
                with self.assertRaises(memguard.MemoryGuard):
                    memguard.check("stage y")
            with mock.patch.dict(os.environ, {"JE_MEMGUARD": "0"}), \
                    mock.patch.object(memguard, "status", return_value=(0.1, 9.0)):
                memguard.check("off")
        free, priv = memguard.status()
        self.assertGreater(free, 0.0)
        self.assertGreater(priv, 0.0)


class BuildingsFiles(unittest.TestCase):
    def test_written_a_line_each_and_read_back_as_a_stream_or_whole(self):
        recs = [{"id": f"w{k}", "tags": {"building": "yes"}, "outer": [[[34.0 + k * 1e-4, -118.0], [34.0, -118.0001]]],
                 "inner": []} for k in range(5)]
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "b.json"
            n = L.write_buildings(f, {"source": "test", "bbox": "1,2,3,4"}, iter(recs))
            self.assertEqual(n, 5)
            self.assertEqual(json.loads(f.read_text(encoding="utf-8"))["buildings"], recs)  # still one JSON document
            head, it = L.iter_buildings(f)
            self.assertEqual(head, {"source": "test", "bbox": "1,2,3,4"})
            self.assertNotIsInstance(it, list)
            self.assertEqual(list(it), recs)
            old = Path(d) / "old.json"  # a file from before: one line
            old.write_text(json.dumps({"source": "s", "buildings": recs}), encoding="utf-8")
            self.assertEqual(L.load_buildings(old), {"source": "s", "buildings": recs})
            L.write_buildings(Path(d) / "e.json", {"source": "s"}, iter([]))
            self.assertEqual(L.load_buildings(Path(d) / "e.json"), {"source": "s", "buildings": []})


def rail(km=6.0):
    n = int(km * 1000 / 50) + 1
    return {"samples": [{"s": 50.0 * k, "lat": 34.1, "lon": -118.2 + math.degrees(50.0 * k / (6371008.8 * math.cos(
        math.radians(34.1)))), "heading": 90.0} for k in range(n)]}


class OvertureCorridor(unittest.TestCase):
    def test_the_tiles_are_the_corridors_not_the_box(self):
        r = rail(6.0)
        lat = [p["lat"] for p in r["samples"]]
        lon = [p["lon"] for p in r["samples"]]
        t = L.overture_tiles(lat, lon)
        xs = {x for x, _ in t}
        self.assertEqual(len({y for _, y in t}), 1 if len(t) == len(xs) else 2)  # an east-west line: a row or two
        self.assertEqual(L.overture_tile(34.105, -117.709), (2834, 6539))  # godseye's own numbering (checked in node)

    def test_only_footprints_within_the_corridor_are_kept_streamed(self):
        r = rail(2.0)
        near = {"id": "o1", "tags": {"height": "6"}, "outer": [[[34.1015, -118.19], [34.1016, -118.19],
                                                                 [34.1016, -118.1899], [34.1015, -118.19]]], "inner": []}
        far = {"id": "o2", "tags": {"height": "6"}, "outer": [[[34.12, -118.19], [34.1201, -118.19],
                                                                [34.1201, -118.1899], [34.12, -118.19]]], "inner": []}

        def node(cmd, **kw):
            nd = Path(cmd[cmd.index("--ndjson") + 1])
            nd.write_text(json.dumps(near) + "\n" + json.dumps(far) + "\n", encoding="utf-8")
            return mock.Mock(returncode=0, stdout=json.dumps({"buildings": 2, "release": "x", "source": "Overture x"}),
                             stderr="")
        with tempfile.TemporaryDirectory() as d, mock.patch("subprocess.run", side_effect=node):
            dst = Path(d) / "buildings-overture.json"
            got = L.fetch_overture_corridor(r, dst, log=lambda m: None)
            self.assertEqual(got["buildings"], 1)
            doc = L.load_buildings(dst)
            self.assertEqual([b["id"] for b in doc["buildings"]], ["o1"])  # 155 m off kept; 2.2 km off not
            self.assertEqual(doc["corridorM"], L.PAD_M)


class Planner(unittest.TestCase):
    def test_back_pointers_go_to_disk_past_the_limit(self):
        arr, td = C.back_store(10, (9, 25, 37))
        self.assertIsNone(td)
        self.assertIsInstance(arr, np.ndarray)
        with mock.patch.object(C, "BACK_RAM_MB", 0.01):
            arr, td = C.back_store(10, (9, 25, 37))
            self.assertIsInstance(arr, np.memmap)
            arr[3] = 5
            self.assertEqual(int(arr[3].max()), 5)
            del arr
            td.cleanup()

    def test_v1_rows_from_the_csv_every_third(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            lines = ["t,s,lat,lon,altEllipsoidM,phase"] + [f"{k / 60:.3f},{k * 0.1:.1f},34.1,-118.2,{100 + k},cruise"
                                                           for k in range(10)]
            (out / "camera-msfs-chase.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
            rows = C.v1_rows(out, 3)
            self.assertEqual([float(r["altEllipsoidM"]) for r in rows], [100.0, 103.0, 106.0, 109.0])
            self.assertEqual(set(rows[0]), {"t", "s", "lat", "lon", "altEllipsoidM"})



class Frames(unittest.TestCase):
    def doc(self, n=50):
        return {"clock": {"fps": 60}, "samples": [
            {"t": k / 60, "s": k * 0.2, "lat": 34.1 + k * 1e-6, "lon": -118.2, "groundMslM": 100.0 + k, "headingDeg": 90.0,
             "phase": "cruise" if k else "title", "stop": 2 if k == 7 else None, "speedMps": 12.0} for k in range(n)]}

    def test_the_track_is_columns_read_like_dicts(self):
        from engine import msfs as M
        tr = M.chase_track_from_msfs(self.doc())
        self.assertEqual(len(tr), 50)
        r = tr[7]
        self.assertEqual((r["t"], r["ground"], r["phase"], r["stop"], r.get("v", 0.0), r.get("nope", "x")),
                         (7 / 60, 107.0, "cruise", 2, 12.0, "x"))
        self.assertEqual(tr[-1]["s"], 49 * 0.2)
        self.assertEqual([x["phase"] for x in tr][:2], ["title", "cruise"])
        self.assertEqual(len(tr[10:20]), 10)
        with self.assertRaises(IndexError):
            tr[50]

    def test_the_doc_is_written_a_row_at_a_time_and_reads_the_same(self):
        from engine import msfs as M
        with tempfile.TemporaryDirectory() as d:
            rows = [{"t": 0.0, "s": 1.5, "phase": "title", "stop": None}, {"t": 0.017, "s": 1.6, "phase": "cruise", "stop": 3}]
            M._write_doc(Path(d), "x", {"format": "f", "clock": {"fps": 60}}, rows)
            doc = json.loads((Path(d) / "x.json").read_text(encoding="utf-8"))
            self.assertEqual(doc, {"format": "f", "clock": {"fps": 60}, "samples": rows})
            self.assertEqual((Path(d) / "x.csv").read_text(encoding="utf-8").splitlines()[0], "t,s,phase,stop")

    def test_the_poser_arrays_match_the_scene(self):
        from engine import msfs as M
        tr = M.chase_track_from_msfs(self.doc())
        fr = L.Frame(34.1, -118.2)
        S = [{"s": 0.0, "lat": 34.1, "lon": -118.2}, {"s": 20.0, "lat": 34.1002, "lon": -118.2}]
        sc = L.Scene(fr, [], np.array([0.0, 20.0]), np.array([fr.xy(p["lat"], p["lon"]) for p in S]),
                     np.array([50.0, 60.0]), np.array([20.0, 30.0]))
        po = C.Poser(sc, tr, [90.0] * len(tr))
        for i in (0, 13, 49):
            np.testing.assert_allclose(po.tx[i], fr.xy(tr[i]["lat"], tr[i]["lon"]), atol=1e-6)
            np.testing.assert_allclose(po.g[i], sc.at(tr[i]["s"]), atol=1e-9)


    def test_the_bridge_file_is_streamed_from_the_csv_and_matches_the_document(self):
        from engine import msfs as M
        rows = [{"t": round(k / 60, 3), "s": k * 0.2, "lat": 34.1 + k * 1e-6, "lon": -118.2, "altMslM": 300.0 + k,
                 "headingDeg": 90.0, "pitchDeg": -30.0, "rollDeg": 0.0, "phase": "cruise", "stop": None} for k in range(600)]
        with tempfile.TemporaryDirectory() as d:
            pk, jr = Path(d) / "packages", Path(d) / "journeys"
            (pk / "p").mkdir(parents=True)
            rail_samples = [{"s": 0.0, "lat": 34.1, "lon": -118.2}, {"s": 200.0, "lat": 34.1018, "lon": -118.2}]
            (pk / "p" / "package.json").write_text(json.dumps({"rail": {"slug": "x", "samples": rail_samples}}), encoding="utf-8")
            (jr / "x").mkdir(parents=True)
            M._write_doc(jr / "x", "camera-msfs-chase-v2", {"format": "f", "clock": {"fps": 60}}, rows)
            self.assertEqual(M.doc_head(jr / "x" / "camera-msfs-chase-v2.json"), {"format": "f", "clock": {"fps": 60}})
            with mock.patch("engine.package.PACKAGES", pk), mock.patch("engine.publish.JOURNEYS", jr):
                got = M.export_bridge("p", expect_min=10 / 60)
                streamed = json.loads((jr / "x" / "camera-msfs-chase-v2.bridge.json").read_text(encoding="utf-8"))
                probes = streamed.pop("probes")
                self.assertEqual(streamed, M.bridge_doc(rows, 60))
                self.assertEqual((got["samples"], got["fps"], got["probes"]), (600, 60, 6))
                # The ground probe's points (2026-11-24): every 20 m of s the flight covers (s 0..119.8), each with the
                # time the tourer first reaches it.
                self.assertEqual([p["s"] for p in probes], [0.0, 20.0, 40.0, 60.0, 80.0, 100.0])
                self.assertEqual(probes[1]["t"], rows[100]["t"])
                self.assertAlmostEqual(probes[5]["lat"], 34.1 + 0.0018 * 100 / 200, places=6)
                # A short check flight: s 40..80, from 10 s before (the path starts at 0 here, so at 0), probes in range.
                cut = M.export_bridge("p", s_range=(40.0, 80.0))
                doc = json.loads(Path(cut["file"]).read_text(encoding="utf-8"))
                self.assertTrue(cut["file"].endswith("camera-msfs-chase-v2.s40-80.bridge.json"))
                self.assertEqual([p["s"] for p in doc["probes"]], [40.0, 60.0, 80.0])
                self.assertEqual(doc["samples"][0]["t"], 0.0)
                self.assertEqual(doc["samples"][-1]["t"], rows[400]["t"])
                Path(cut["file"]).unlink()
                (jr / "x" / "camera-msfs-chase-v2.bridge.json").unlink()
                with self.assertRaises(SystemExit):  # 10 s against a 60-min estimate: refused, nothing written
                    M.export_bridge("p", expect_min=60)
                self.assertEqual(sorted(f.name for f in (jr / "x").iterdir()),
                                 ["camera-msfs-chase-v2.csv", "camera-msfs-chase-v2.json"])


if __name__ == "__main__":
    unittest.main()
