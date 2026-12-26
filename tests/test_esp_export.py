"""Tests for engine/esp_export.py: exact Earth Studio .esp encoding, pan unwrapping, chunking, and CLI."""
from __future__ import annotations

import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import esp_export as E  # noqa: E402


def write_chase_csv(path: Path, n_frames: int, fps: int = 30, heading_fn=None, phase_fn=None) -> Path:
    fields = ["t", "s", "lat", "lon", "altMslM", "altAglM", "groundMslM", "altEllipsoidM",
              "headingDeg", "pitchDeg", "rollDeg", "speedMps", "phase", "stop",
              "targetLat", "targetLon", "trailM", "azOffsetDeg"]
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for i in range(n_frames):
            t = round(i / fps, 3)
            hdg = heading_fn(i) if heading_fn else (87.0 + i * 0.2) % 360.0
            ph = phase_fn(i) if phase_fn else ("title" if i < 10 else "cruise")
            w.writerow({
                "t": t, "s": round(i * 0.5, 2),
                "lat": round(39.297 + i * 1e-5, 7), "lon": round(-76.616 + i * 1e-5, 7),
                "altMslM": round(115.0 + 0.05 * i, 2), "altAglM": 90.0, "groundMslM": 25.0,
                "altEllipsoidM": round(81.5 + 0.05 * i, 2),
                "headingDeg": round(hdg, 2), "pitchDeg": -30.0, "rollDeg": 0.0,
                "speedMps": 3.0, "phase": ph, "stop": "",
                "targetLat": 39.297, "targetLon": -76.615, "trailM": 155.0, "azOffsetDeg": 0.0,
            })
    return path


def _attrs(esp: dict) -> dict[str, dict]:
    cam = esp["scenes"][0]["attributes"][0]["attributes"]
    pos = {a["type"]: a for a in cam[0]["attributes"][0]["attributes"]}
    rot = {a["type"]: a for a in cam[1]["attributes"]}
    lens = {a["type"]: a for a in cam[2]["attributes"]}
    return {**pos, **rot, **lens}


class EncodingCalibration(unittest.TestCase):
    def test_lon_lat_alt_match_verified_earth_studio_fixture(self):
        # Exact reference triples from qa/fixtures/earth-studio-mtvernon-harbor.{esp,json}.
        self.assertAlmostEqual(E.encode_lon(-76.6156667), 0.28717870361111114, places=9)
        self.assertAlmostEqual(E.decode_lon(0.28717870361111114), -76.6156667, places=7)
        self.assertAlmostEqual(E.encode_lat(39.2975329), 0.7183198697998553, places=9)
        self.assertAlmostEqual(E.decode_lat(0.7183198697998553), 39.2975329, places=7)
        for alt_m, rel in ((542.3721, 0.478947733340073),
                           (2886.0017, 0.518082691475928),
                           (2049.9142, 0.508379828094186)):
            self.assertAlmostEqual(E.encode_alt(alt_m), rel, places=7)
            self.assertAlmostEqual(E.decode_alt(rel), alt_m, places=2)

    def test_tilt_and_fov_calibration(self):
        # pitch -30 deg -> Tilt 60 deg (60/180 = 1/3); pitch 0 -> horizon 90 deg (0.5).
        self.assertAlmostEqual(E.encode_tilt(-30.0), 1.0 / 3.0, places=9)
        self.assertAlmostEqual(E.decode_tilt(E.encode_tilt(-30.0)), 60.0, places=6)
        self.assertAlmostEqual(E.encode_tilt(0.0), 0.5, places=9)
        # Verified against Earth Studio UI readout: relative 0.36638655 -> 66.217 deg.
        self.assertAlmostEqual(E.decode_fov((44.6 - 1.0) / 119.0), 66.217, places=2)
        self.assertAlmostEqual(E.decode_fov(E.encode_fov(44.6)), 44.6, places=6)
        # Default vertical FOV matches chasefilm's 72.04 deg horizontal FOV on 16:9.
        vfov = E.default_vfov_deg(1920, 1080)
        self.assertAlmostEqual(E.hfov_from_vfov(vfov, 1920, 1080), 72.04, places=1)


class ExportAndChunking(unittest.TestCase):
    def test_heading_unwraps_smoothly_across_north(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = write_chase_csv(Path(tmp) / "camera-msfs-chase-v2.csv", 31, fps=30,
                                heading_fn=lambda i: (350.0 + i * 1.0) % 360.0)
            manifest = E.export_csv(p, Path(tmp) / "out", name="north-cross", fps=30, step=5)
            self.assertEqual(len(manifest["parts"]), 1)
            esp = json.loads((Path(tmp) / "out" / "north-cross.esp").read_text(encoding="utf-8"))
            pans = [k["value"] * 360.0 for k in _attrs(esp)["rotationX"]["keyframes"]]
            # Must go smoothly 350 -> 380, never jump down to 0..20.
            self.assertAlmostEqual(pans[0], 350.0, places=2)
            self.assertAlmostEqual(pans[-1], 380.0, places=2)
            self.assertTrue(all(b > a for a, b in zip(pans, pans[1:])))

    def test_splits_over_max_frames_and_writes_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = write_chase_csv(Path(tmp) / "camera-msfs-chase-v2.csv", 250, fps=30)
            out = Path(tmp) / "out"
            manifest = E.export_csv(p, out, name="long-tour", fps=30, step=5, max_frames=100)
            self.assertEqual(len(manifest["parts"]), 3)
            self.assertEqual([x["frames"] for x in manifest["parts"]], [100, 100, 50])
            self.assertEqual(manifest["totalFrames"], 250)
            self.assertTrue((out / "esp-manifest.json").exists())
            for part in manifest["parts"]:
                esp = json.loads((out / part["file"]).read_text(encoding="utf-8"))
                self.assertEqual(esp["modelVersion"], 18)
                self.assertEqual(esp["settings"]["duration"], part["frames"] - 1)
                a = _attrs(esp)
                self.assertEqual(a["longitude"]["keyframes"][0]["time"], 0.0)
                self.assertEqual(a["longitude"]["keyframes"][-1]["time"], 1.0)

    def test_avoids_one_frame_tail_chunk(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = write_chase_csv(Path(tmp) / "camera-msfs-chase-v2.csv", 101, fps=30)
            manifest = E.export_csv(p, Path(tmp) / "out", name="tail", fps=30, step=5, max_frames=100)
            self.assertEqual([x["frames"] for x in manifest["parts"]], [99, 2])

    def test_resamples_60fps_to_30fps_and_slices(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = write_chase_csv(Path(tmp) / "camera-msfs-chase-v2.csv", 601, fps=60)  # 10 s @ 60 fps
            manifest = E.export_csv(p, Path(tmp) / "out", name="half", fps=30, step=5, start_s=2.0, seconds=4.0)
            self.assertEqual(manifest["srcFps"], 60)
            self.assertEqual(manifest["fps"], 30)
            self.assertEqual(manifest["parts"][0]["durationFrames"], 120)
            self.assertAlmostEqual(manifest["parts"][0]["durationS"], 4.0, places=2)

    def test_preserves_phase_boundaries_in_keyframes(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = write_chase_csv(Path(tmp) / "camera-msfs-chase-v2.csv", 61, fps=30,
                                phase_fn=lambda i: "title" if i < 13 else "cruise")
            manifest = E.export_csv(p, Path(tmp) / "out", name="ph", fps=30, step=10)
            esp = json.loads((Path(tmp) / "out" / manifest["parts"][0]["file"]).read_text(encoding="utf-8"))
            times = [round(k["time"] * 60) for k in _attrs(esp)["longitude"]["keyframes"]]
            self.assertIn(12, times)
            self.assertIn(13, times)


if __name__ == "__main__":
    unittest.main()
