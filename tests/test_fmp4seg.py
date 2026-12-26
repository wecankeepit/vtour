"""The drone film's fMP4 segments for MSE (engine/fmp4seg.py): python -m unittest tests.test_fmp4seg
Encodes a 10 s 160x90 test film the way webexport encodes drone.mp4 (libx264, an IDR every 15 frames,
B-frames), cuts it and checks what the player relies on. Local ffmpeg only, no network."""
import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from engine import fmp4seg as F

FPS, SECONDS = 30, 10


def film(path: Path, seconds: int = SECONDS) -> Path:
    subprocess.run([F.ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                    f"testsrc2=size=160x90:rate={FPS}:duration={seconds}", "-c:v", "libx264", "-preset", "veryfast",
                    "-g", "15", "-keyint_min", "15", "-sc_threshold", "0", "-bf", "2", "-pix_fmt", "yuv420p",
                    "-movflags", "+faststart", str(path)], check=True)
    return path


class Segments(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        cls.src = film(cls.dir / "drone.mp4")
        cls.part = F.segment(cls.src, cls.dir / "seg")
        cls.rec = json.loads((cls.dir / "seg" / "segments.json").read_text(encoding="utf-8"))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_count_and_files(self):
        self.assertEqual(len(self.part["files"]), 3)  # 4 s, 4 s, 2 s
        self.assertEqual(self.part["files"][0], "drone/seg/0000.m4s")
        self.assertEqual(self.part["init"], "drone/seg/init.mp4")
        self.assertTrue((self.dir / "seg" / "init.mp4").exists())
        self.assertFalse((self.dir / "seg" / "index.m3u8").exists())
        self.assertFalse((self.dir / "seg.tmp").exists())

    def test_starts_and_duration(self):
        st = self.part["starts"]
        self.assertEqual(st, [0.0, 4.0, 8.0])
        self.assertTrue(all(b > a for a, b in zip(st, st[1:])))
        last = st[-1] + self.rec["durations"][-1]
        self.assertAlmostEqual(last, self.part["durationS"], places=6)
        self.assertLessEqual(abs(self.part["durationS"] - SECONDS), 1 / FPS)
        self.assertEqual(self.rec["frames"], FPS * SECONDS)

    def test_codecs_string(self):
        self.assertRegex(self.part["mime"], r'^video/mp4; codecs="avc1\.[0-9a-f]{6}"$')
        codecs = re.search(r'avc1\.([0-9a-f]{6})', self.part["mime"]).group(1)
        self.assertIn(codecs[:2], ("42", "4d", "64"))  # Baseline, Main or High

    def test_every_segment_opens_on_an_idr(self):
        init = F.read_init((self.dir / "seg" / "init.mp4").read_bytes())
        self.assertFalse(init["editList"])
        for f in self.part["files"]:
            s = F.read_segment((self.dir / "seg" / Path(f).name).read_bytes(), init)
            self.assertTrue(s["idr"] and s["samples"][0]["sync"], f)
            self.assertEqual(s["samples"][0]["pts"], min(x["pts"] for x in s["samples"]), f)

    def test_manifest_part_keys(self):
        self.assertEqual(set(self.part), {"format", "mime", "init", "files", "starts", "durationS"})
        self.assertEqual(self.part["format"], "fmp4")

    def test_rerun_is_skipped_until_the_film_changes(self):
        before = (self.dir / "seg" / "0000.m4s").stat().st_mtime_ns
        self.assertEqual(F.segment(self.src, self.dir / "seg"), self.part)
        self.assertEqual((self.dir / "seg" / "0000.m4s").stat().st_mtime_ns, before)

    def test_add_to_manifest_touches_only_drone_segments(self):
        web = self.dir / "web"
        (web / "drone").mkdir(parents=True)
        (web / "drone" / "drone.mp4").write_bytes(self.src.read_bytes())
        man = {"format": "vtour-package/1", "slug": "x", "panos": [{"i": 0, "lo": "panos-lo/000.jpg"}],
               "drone": {"video": "drone/drone.mp4", "fps": 30.0, "durationS": 10.0}, "title": "Ünïcode"}
        (web / "manifest.json").write_text(json.dumps(man, indent=1, ensure_ascii=False), encoding="utf-8")
        F.add_to_manifest(web)
        new = json.loads((web / "manifest.json").read_text(encoding="utf-8"))
        segs = new["drone"].pop("segments")
        self.assertEqual(new, man)
        self.assertEqual(len(segs["files"]), 3)


class Rejects(unittest.TestCase):
    def test_a_segment_not_opening_on_an_idr_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            src = d / "f.mp4"
            # Keyframes only every 6 s with no IDR forced at the cut: x264 open GOP (non-IDR I frames).
            subprocess.run([F.ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                            f"testsrc2=size=160x90:rate={FPS}:duration=8", "-c:v", "libx264", "-preset", "veryfast",
                            "-x264-params", "keyint=60:min-keyint=60:open-gop=1:scenecut=0", "-bf", "3",
                            "-pix_fmt", "yuv420p", str(src)], check=True)
            with self.assertRaisesRegex(F.SegmentError, "IDR"):
                F.segment(src, d / "seg")
            self.assertFalse((d / "seg").exists())  # nothing half-made is left as the segments


class WebexportDronePart(unittest.TestCase):
    """webexport's drone part (what tourgen's package stage runs when a drone film is handed in) cuts the
    segments and the manifest lists them; a droneless export has none."""

    def test_drone_part_writes_segments_into_the_manifest(self):
        from unittest import mock
        from engine import webexport
        with tempfile.TemporaryDirectory() as d:
            data = Path(d)
            rail = {"slug": "a-to-b", "title": "A to B", "stats": {"lengthM": 12.0}, "stops": [],
                    "samples": [{"s": float(i), "lat": 39.29 + i / 1e5, "lon": -76.6, "heading": 0.0} for i in range(13)]}
            pdir = data / "packages" / "a-to-b-streetview"
            (pdir / "panos").mkdir(parents=True)
            import cv2
            import numpy as np
            panos = []
            for i, s in enumerate([0.0, 12.0]):
                cv2.imwrite(str(pdir / "panos" / f"p{i}.jpg"), np.zeros((64, 128, 3), np.uint8))
                panos.append({"id": f"p{i}", "file": f"panos/p{i}.jpg", "s": s, "lat": 39.29, "lon": -76.6, "width": 128})
            (pdir / "package.json").write_text(json.dumps({"rail": rail, "panos": panos}))
            jdir = data / "journeys" / "a-to-b"
            jdir.mkdir(parents=True)
            film(jdir / "film.mp4", seconds=6)
            with (jdir / "cam.csv").open("w", encoding="utf-8") as f:
                f.write("t,s,lat,lon,altEllipsoidM,altAglM,headingDeg,pitchDeg,rollDeg,phase,stop\n")
                for k in range(FPS * 6):
                    f.write(f"{k / FPS},{k / (FPS * 6) * 12},39.29,-76.6,90,90,0,-30,0,cruise,\n")
            with mock.patch.object(webexport, "drone_ground", return_value=([0.0] * 13, "test")), \
                    mock.patch.object(webexport, "view_centre_s", side_effect=lambda rows, rail: [0.0] * len(rows)):
                out = webexport.export("a-to-b-streetview", data, None, {"drone", "manifest"}, drone_film="film.mp4",
                                       drone_csv="cam.csv", drone_hfov=72.04)
            man = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
            seg = man["drone"]["segments"]
            self.assertEqual(seg["starts"], [0.0, 4.0])
            self.assertAlmostEqual(seg["durationS"], 6.0, delta=1 / FPS)
            self.assertTrue((out / "drone" / "seg" / "0001.m4s").exists())
            # The progressive film is only the segments' source: kept aside, not in the package (2026-11-19).
            self.assertIsNone(man["drone"]["video"])
            self.assertFalse((out / "drone" / "drone.mp4").exists())
            self.assertTrue((data / "web-aside" / "a-to-b-drone.mp4").exists())
            # Droneless: no segments, drone null.
            out2 = webexport.export("a-to-b-streetview", data, None, {"manifest"}, drone=False)
            self.assertIsNone(json.loads((out2 / "manifest.json").read_text(encoding="utf-8"))["drone"])


if __name__ == "__main__":
    unittest.main()
