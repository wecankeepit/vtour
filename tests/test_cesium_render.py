"""Tests for engine/cesium_render.py: CSV-to-Cesium view mapping, chunking, resumability, credit burn-in, and dry-run."""
from __future__ import annotations

import csv
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import cesium_render as CR  # noqa: E402
from engine import tourd, tourgen, tourreview  # noqa: E402
from tests.test_esp_export import write_chase_csv  # noqa: E402


class CesiumRenderTests(unittest.TestCase):
    def test_row_to_view_uses_ellipsoid_height_and_exact_chase_orientation(self):
        v = CR.row_to_view({
            "lon": "-76.616864", "lat": "39.2972349",
            "altMslM": "118.13", "altEllipsoidM": "84.55",
            "headingDeg": "86.97", "pitchDeg": "-30.0", "rollDeg": "0.5",
        }, 42, hfov_deg=72.04)
        self.assertEqual(v["name"], "000042")
        self.assertAlmostEqual(v["h"], 84.55, places=2)
        self.assertAlmostEqual(v["heading"], 86.97, places=2)
        self.assertAlmostEqual(v["pitch"], -30.0, places=2)
        self.assertAlmostEqual(v["roll"], 0.5, places=2)
        self.assertAlmostEqual(v["fov"], 72.04, places=2)

    def test_dry_run_reports_chunks_and_touches_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = write_chase_csv(Path(tmp) / "camera-msfs-chase-v2.csv", 121, fps=30)
            out = Path(tmp) / "out"
            res = CR.render_csv(p, out, name="demo", fps=30, chunk_frames=50, dry_run=True)
            self.assertTrue(res["dryRun"])
            self.assertEqual(res["frames"], 121)
            self.assertEqual(res["chunks"], 3)
            self.assertAlmostEqual(res["hfovDeg"], 72.04, places=1)
            self.assertFalse(out.exists())

    @mock.patch("engine.cesium_render.has_drawtext", lambda ff: True)  # this form, whatever this computer's ffmpeg can
    def test_render_chunks_resumes_existing_frames_and_burns_credits(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = write_chase_csv(Path(tmp) / "camera-msfs-chase-v2.csv", 10, fps=30)
            out = Path(tmp) / "out"
            frames = out / "frames"
            frames.mkdir(parents=True)
            # Pre-populate entire first chunk (frames 0..4) to verify chunk skipping / resume.
            for i in range(5):
                (frames / f"{i:06d}.jpg").write_bytes(b"jpg")

            driver_calls = []
            ff_calls = []

            def fake_driver(job, fdir):
                driver_calls.append(job)
                for v in job["views"]:
                    (fdir / f"{v['name']}.jpg").write_bytes(b"jpg")
                return {"credits": {"Google · Airbus · Maxar": 4}, "unloaded": []}

            def fake_ffmpeg(cmd):
                ff_calls.append(cmd)
                Path(cmd[-1]).write_bytes(b"mp4")

            res = CR.render_csv(
                p, out, name="demo", fps=30, chunk_frames=5,
                driver_fn=fake_driver, ffmpeg_fn=fake_ffmpeg,
            )
            # Chunk 1 was completely on disk so only chunk 2 ran.
            self.assertEqual(len(driver_calls), 1)
            self.assertEqual([v["name"] for v in driver_calls[0]["views"]], ["000005", "000006", "000007", "000008", "000009"])
            self.assertEqual(len(ff_calls), 1)
            vf = ff_calls[0][ff_calls[0].index("-vf") + 1]
            self.assertIn("Google", vf)
            self.assertIn("Airbus", vf)
            self.assertTrue(Path(res["film"]).is_file())
            mf = json.loads((out / "cesium-manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(mf["frames"], 10)
            self.assertEqual(mf["unloadedFrames"], 0)

    def test_best_credit_line_always_includes_google(self):
        self.assertEqual(CR.best_credit_line([]), "Google")
        self.assertEqual(CR.best_credit_line([{"credits": {"Airbus": 3}}]), "Google · Airbus")
        self.assertEqual(CR.best_credit_line([{"credits": {"Google, Maxar": 2, "Other": 1}}]), "Google, Maxar")

    def test_drone_backend_and_estimate(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("JE_DRONE_BACKEND", None)
            self.assertEqual(CR.drone_backend(), "cesium")
        with mock.patch.dict(os.environ, {"JE_DRONE_BACKEND": "airgpu"}):
            self.assertEqual(CR.drone_backend(), "airgpu")
        with mock.patch.dict(os.environ, {"JE_DRONE_BACKEND": "cesium"}):
            self.assertEqual(CR.drone_backend(), "cesium")
        est = CR.estimate_cesium_render(900.0, fps=30, ms_per_frame=200.0, chunk_frames=900)
        self.assertEqual(est["usd"], 0.0)
        self.assertEqual(est["frames"], 27001)
        self.assertEqual(est["chunks"], 31)
        self.assertEqual(est["sessions"], 1)   # 31 chunks share one 3D Tiles root request (a session lasts 3 hours)
        self.assertTrue(est["withinFreeSessions"])
        self.assertAlmostEqual(est["renderMin"], 90.0, places=1)

    def test_resampled_60_to_30_writes_aligned_csv_progress_and_publishes(self):
        with tempfile.TemporaryDirectory() as tmp:
            jdir = Path(tmp) / "journeys" / "demo-slug"
            jdir.mkdir(parents=True, exist_ok=True)
            p = write_chase_csv(jdir / "camera-msfs-chase-v2.csv", 20, fps=60)
            out = jdir / "cesium-3d"
            events = []

            def fake_driver(job, fdir):
                for v in job["views"]:
                    (fdir / f"{v['name']}.jpg").write_bytes(b"jpg")
                return {"credits": {"Google": 5}, "unloaded": []}

            def fake_ffmpeg(cmd):
                Path(cmd[-1]).write_bytes(b"mp4-data")

            res = CR.render_csv(
                p, out, name="demo-slug", fps=30, chunk_frames=5,
                progress=lambda d, t, n: events.append((d, t, n)),
                driver_fn=fake_driver, ffmpeg_fn=fake_ffmpeg,
            )
            self.assertEqual(res["frames"], 11)
            self.assertEqual(res["csv"], "camera-cesium-chase-v2.csv")
            self.assertTrue(len(events) >= 3)
            pub = CR.publish_to_journey(res, jdir)
            self.assertEqual(pub["film"], "cesium-chase-v2.mp4")
            self.assertEqual(pub["csv"], "camera-cesium-chase-v2.csv")
            self.assertTrue((jdir / "cesium-chase-v2.mp4").is_file())
            self.assertTrue((jdir / "camera-cesium-chase-v2.csv").is_file())
            with (jdir / "camera-cesium-chase-v2.csv").open(encoding="utf-8") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(len(rows), 11)
            td = json.loads((jdir / "tour-drone.json").read_text(encoding="utf-8"))
            self.assertEqual(td["film"], "cesium-chase-v2.mp4")
            self.assertEqual(td["csv"], "camera-cesium-chase-v2.csv")
            self.assertEqual(td["source"], "cesium-3d-tiles")

    def test_tourreview_and_tourd_report_zero_usd_under_cesium_backend(self):
        with mock.patch.dict(os.environ, {"JE_DRONE_BACKEND": "cesium"}):
            d = tourreview.drone_estimate(3000.0, 5, mode="walk")
            self.assertEqual(d["backend"], "cesium")
            self.assertEqual(d["usd"], 0.0)
            self.assertEqual(d["uploadMin"], 0.0)
            self.assertEqual(d["cutMin"], 0.0)
            self.assertGreater(d["renderMin"], 0.0)
            parts = tourreview.drone_parts(d)
            self.assertEqual(parts["setup"], 0.0)
            self.assertEqual(parts["recordingUpload"], 0.0)
            self.assertEqual(parts["flight"], d["renderMin"])

            stub = tourd.review_stub(3000.0, 5, 100, 4500)
            self.assertEqual(stub["drone"]["usd"], 0.0)
            self.assertEqual(stub["drone"]["backend"], "cesium")

            est = tourd.estimate(3000.0, 5, 100, 4500)
            self.assertEqual(est["droneUsd"], 0.0)

    def test_tourgen_stage_drone_runs_cesium_unattended_without_airgpu_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            job_path = root / "job.json"
            job_path.write_text(json.dumps({
                "id": "req1", "workDir": str(root / "work"),
                "slug": "demo-slug", "options": {"streetview": "stops", "drone": True},
                "approvals": {},
            }), encoding="utf-8")
            st = tourgen.Status(root / "status.jsonl")
            t = tourgen.Tour(job_path, st)
            t.slug = lambda: "demo-slug"
            t.chase_path = lambda: "camera-msfs-chase-v2.bridge.json"
            called = []

            def fake_cesium(jdir, csv_path):
                called.append((jdir, csv_path))
                return {"frames": 451, "renderWallS": 81.8, "msPerFrame": 181.4, "unloadedFrames": 0}

            t._cesium_render = fake_cesium
            with mock.patch.dict(os.environ, {"JE_DRONE_BACKEND": "cesium"}), \
                 mock.patch.object(tourgen, "DATA", root / "data"):
                self.assertEqual(t.drone_usd(), 0.0)
                detail = t.stage_drone({})
                self.assertIn("cesium 3D Tiles 451 frames", detail)
                self.assertEqual(len(called), 1)
                self.assertTrue(str(called[0][1]).endswith("camera-msfs-chase-v2.csv"))

    def test_chunk_encode_encodes_and_prunes_each_chunk_and_resumes_cached_chunk_mp4(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = write_chase_csv(Path(tmp) / "camera-msfs-chase-v2.csv", 12, fps=30)
            out = Path(tmp) / "out"
            # Pre-populate chunk 1 as an already-encoded MP4, chunk 2 as cached JPEGs, chunk 3 unrendered.
            (out / "chunks").mkdir(parents=True)
            (out / "chunks" / "chunk-0001.mp4").write_bytes(b"mp4-1")
            (out / "frames").mkdir(parents=True)
            for i in range(5, 10):
                (out / "frames" / f"{i:06d}.jpg").write_bytes(b"jpg")

            driver_calls = []
            ff_calls = []

            def fake_driver(job, fdir):
                driver_calls.append([v["name"] for v in job["views"]])
                for v in job["views"]:
                    (fdir / f"{v['name']}.jpg").write_bytes(b"jpg")
                return {"credits": {"Google": 2}, "unloaded": []}

            def fake_ffmpeg(cmd):
                ff_calls.append(cmd)
                Path(cmd[-1]).write_bytes(b"mp4")

            res = CR.render_csv(
                p, out, name="demo", fps=30, chunk_frames=5, chunk_encode=True,
                driver_fn=fake_driver, ffmpeg_fn=fake_ffmpeg,
            )
            self.assertTrue(res["chunkEncode"])
            # Only chunk 3 ran headless Edge (chunk 1 had MP4, chunk 2 had JPEGs).
            self.assertEqual(driver_calls, [["000010", "000011"]])
            # Two chunk encodes (chunk 2 + chunk 3) + 1 lossless concat = 3 ffmpeg calls.
            self.assertEqual(len(ff_calls), 3)
            self.assertIn("-start_number", ff_calls[0])
            self.assertEqual(ff_calls[0][ff_calls[0].index("-start_number") + 1], "5")
            self.assertIn("-f", ff_calls[2])
            self.assertIn("concat", ff_calls[2])
            # All raw JPEGs were pruned after chunk encoding.
            self.assertEqual(list((out / "frames").glob("*.jpg")), [])
            self.assertTrue(Path(res["film"]).is_file())


if __name__ == "__main__":
    unittest.main()
