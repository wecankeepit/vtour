"""The chase film cut and the drone panel's ground (engine/chasefilm.py, engine/webexport.py):
python -m unittest tests.test_webexport_drone"""
import unittest
from unittest import mock

from engine import chasefilm, webexport


class ChaseFilm(unittest.TestCase):
    def test_crop_hfov_is_from_msfs_vertical_fov(self):
        # 60 deg vertical over 1080 rows: the 1360-wide centred crop is 72.04 deg across.
        self.assertAlmostEqual(chasefilm.crop_hfov("1360:765:280:157"), 72.04, places=2)
        # The whole 1920-wide view: 91.5 deg.
        self.assertAlmostEqual(chasefilm.crop_hfov("1920:1080:0:0"), 91.49, places=2)

    def test_the_cut_runs_at_the_paths_own_rate(self):
        # A ride's drone clock is 60 fps; the CSV rounds t to 3 decimals, so one step alone reads 59 or 62.
        self.assertEqual(chasefilm.path_fps([round(k / 60, 3) for k in range(6241)]), 60)
        self.assertEqual(chasefilm.path_fps([round(k / 30, 3) for k in range(3121)]), 30)
        self.assertEqual(chasefilm.path_fps([0.0]), 30)

    def test_a_segment_folder_is_checked_and_joined_already_cropped(self):
        # tools/airgpu-shrink.ps1's output: segments with their bytes and SHA-256 in a manifest Windows PowerShell
        # writes with a byte-order mark.
        import hashlib
        import json
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            segs = []
            for i, body in enumerate((b"one", b"two")):
                (d / f"seg00_{i:03d}.mp4").write_bytes(body)
                segs.append({"file": f"seg00_{i:03d}.mp4", "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest().upper()})
            doc = {"format": "gev-recording-segments/1", "crop": "1360:765:280:157", "cropped": True, "segments": segs}
            (d / "manifest.json").write_bytes(b"\xef\xbb\xbf" + json.dumps(doc).encode())
            args, crop = chasefilm.recording_input(d, "1360:765:280:157")
            self.assertEqual(crop, "1360:765:0:0")
            self.assertEqual(args[:4], ["-f", "concat", "-safe", "0"])
            self.assertEqual((d / "segments.ffconcat").read_text(encoding="utf-8").splitlines(),
                             ["ffconcat version 1.0", "file 'seg00_000.mp4'", "file 'seg00_001.mp4'"])
            self.assertEqual(chasefilm.recording_input(d / "manifest.json", "x")[1], "1360:765:0:0")
            (d / "seg00_001.mp4").write_bytes(b"twX")  # same size, other bytes: a broken upload
            with self.assertRaises(SystemExit) as e:
                chasefilm.recording_input(d, "1360:765:280:157")
            self.assertIn("seg00_001.mp4 (SHA-256 differs)", str(e.exception))
            (d / "seg00_000.mp4").unlink()
            with self.assertRaises(SystemExit) as e:
                chasefilm.recording_input(d, "1360:765:280:157")
            self.assertIn("2 of 2 segments", str(e.exception))
        self.assertEqual(chasefilm.recording_input(Path("raw.mp4"), "1360:765:280:157"), (["-i", "raw.mp4"], "1360:765:280:157"))
        with tempfile.TemporaryDirectory() as d:  # OBS's own split files, no manifest yet: name order, the crop given
            d = Path(d)
            for n in ("gev_2026-11-19_00-05-00.mp4", "gev_2026-11-19_00-00-00.mp4"):
                (d / n).write_bytes(b"x")
            args, crop = chasefilm.recording_input(d, "1360:765:0:0")
            self.assertEqual(crop, "1360:765:0:0")
            self.assertEqual((d / "segments.ffconcat").read_text(encoding="utf-8").splitlines()[1:],
                             ["file 'gev_2026-11-19_00-00-00.mp4'", "file 'gev_2026-11-19_00-05-00.mp4'"])

    def test_the_cut_writes_tour_drone_json(self):
        import json
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            f = chasefilm.write_tour_drone(Path(d), "msfs-chase-v2.mp4", "camera-msfs-chase-v2.csv", "1360:765:0:0")
            self.assertEqual(json.loads(f.read_text(encoding="utf-8")),
                             {"film": "msfs-chase-v2.mp4", "csv": "camera-msfs-chase-v2.csv", "hfovDeg": 72.04})

    def test_the_cut_command_takes_a_faster_preset_with_its_own_crf(self):
        from pathlib import Path
        base = dict(offset=1.5, frames=600, fps=60, crop="1360:765:0:0")
        cmd = chasefilm.cut_cmd(["-i", "r.mp4"], Path("o.mp4"), **base)
        self.assertEqual(cmd[cmd.index("-preset") + 1:cmd.index("-preset") + 4], ["medium", "-crf", "17"])  # as before
        cmd = chasefilm.cut_cmd(["-i", "r.mp4"], Path("o.mp4"), preset="veryfast", **base)
        self.assertEqual(cmd[cmd.index("-preset") + 1:cmd.index("-preset") + 4], ["veryfast", "-crf", "14"])
        self.assertEqual(cmd[cmd.index("-threads") + 1], "3")
        self.assertIn("crop=1360:765:0:0", cmd[cmd.index("-vf") + 1])
        self.assertEqual(cmd[cmd.index("-frames:v") + 1], "600")

    def test_the_drone_film_keeps_a_keyframe_every_half_second(self):
        self.assertEqual((webexport.drone_gop(30), webexport.drone_gop(60)), (15, 30))


class DroneGround(unittest.TestCase):
    rail = {"samples": [{"s": 0.0, "lat": 39.29, "lon": -76.61, "groundEllM": 2.4},
                        {"s": 5.0, "lat": 39.2901, "lon": -76.61, "groundEllM": 3.0},
                        {"s": 10.0, "lat": 39.2902, "lon": -76.61, "groundEllM": 4.0}]}

    def test_reearth_with_srtm_fallback(self):
        answers = [{"elevation": 28.0, "geoid": -33.6, "ellipsoid": -5.6}, None,
                   {"elevation": 27.0, "geoid": -33.6, "ellipsoid": -6.6}]
        with mock.patch("engine.terrain.heights", return_value=answers) as h:
            g, about = webexport.drone_ground(self.rail)
        self.assertEqual(h.call_args[0][0], [(39.29, -76.61), (39.2901, -76.61), (39.2902, -76.61)])
        self.assertEqual(g, [-5.6, 3.0, -6.6])
        self.assertIn("2 of 3", about)

    def test_srtm(self):
        with mock.patch("engine.terrain.heights") as h:
            g, _ = webexport.drone_ground(self.rail, "srtm")
        h.assert_not_called()
        self.assertEqual(g, [2.4, 3.0, 4.0])


class Probes(unittest.TestCase):
    """The bridge's ground-probe readings brought into the journey folder with the film (2026-11-24)."""

    def test_brought_in_from_beside_the_recording_or_named(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            jdir, back = Path(d) / "j", Path(d) / "back"
            jdir.mkdir()
            back.mkdir()
            raw = back / "gev.mp4"
            raw.write_bytes(b"")
            self.assertIsNone(chasefilm.bring_probes(jdir, "camera-msfs-chase-v2.csv", None, raw))  # none: nothing
            good = "s,lat,lon,simGroundM,acLat,acLon,acAltM,t,try" + chr(10) + "17000,36.8,22.3,27.3,36.8,22.3,1615,10,1" + chr(10)
            (back / "camera-msfs-chase-v2.bridge.probes.csv").write_text(good, encoding="utf-8")
            got = chasefilm.bring_probes(jdir, "camera-msfs-chase-v2.csv", None, raw)
            self.assertEqual(got, jdir / "camera-msfs-chase-v2.bridge.probes.csv")
            self.assertEqual(got.read_text(encoding="utf-8"), good)
            (back / "other.probes.csv").write_text(good, encoding="utf-8")
            with self.assertRaises(SystemExit):  # two beside it: which one?
                chasefilm.bring_probes(jdir, "camera-msfs-chase-v2.csv", None, raw)
            named = chasefilm.bring_probes(jdir, "camera-msfs-chase-v2.csv", back / "other.probes.csv", raw)
            self.assertEqual(named.name, "camera-msfs-chase-v2.bridge.probes.csv")
            (back / "bad.csv").write_text("a,b" + chr(10) + "1,2" + chr(10), encoding="utf-8")
            with self.assertRaises(SystemExit):
                chasefilm.bring_probes(jdir, "camera-msfs-chase-v2.csv", back / "bad.csv", raw)
            (back / "empty.csv").write_text("s,simGroundM" + chr(10), encoding="utf-8")
            with self.assertRaises(SystemExit):
                chasefilm.bring_probes(jdir, "camera-msfs-chase-v2.csv", back / "empty.csv", raw)


if __name__ == "__main__":
    unittest.main()
