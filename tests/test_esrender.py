"""Tests for engine/esrender.py: the Earth Studio fallback for the drone film.

Nothing here touches the real data/cache/earthstudio-quota.json, data/earthstudio-profile, data/pools/tiles3d.json or
data/locks: setUp points JE_ES_QUOTA_FILE / JE_ES_PROFILE_DIR into a temp folder, the worker is a fake runner, ffmpeg runs
through ffmpeg_fn (no cpu lock), and the 3D Tiles ledger is patched.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import cesium_render, esp_ingest, esrender, tiles3d, tourgen  # noqa: E402
from engine.bake360 import ffmpeg_exe  # noqa: E402
from tests.test_esp_export import write_chase_csv  # noqa: E402

REAL_ROOT = Path(__file__).resolve().parents[1]
REAL_PATHS = [REAL_ROOT / "data" / "cache" / "earthstudio-quota.json", REAL_ROOT / "data" / "earthstudio-profile",
              REAL_ROOT / "data" / "journeys"]
HAVE_FFMPEG = bool(ffmpeg_exe()) and Path(ffmpeg_exe()).exists()


def _real_state():
    return [(p.exists(), p.stat().st_mtime_ns if p.exists() else 0) for p in REAL_PATHS]


def run_ff(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(r.stderr[-400:])


def make_part_mp4(path: Path, frames: int, w: int = 1920, h: int = 1080, corner: bool = False) -> Path:
    """A real small MP4 standing in for a downloaded Cloud Render; corner=True puts a white 'attribution' box bottom right."""
    src = f"color=c=black:s={w}x{h}:r=30"
    if corner:
        src += f",drawbox=x={w - 220}:y={h - 80}:w=200:h=60:color=white:t=fill"
    run_ff([ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", src, "-frames:v", str(frames), "-c:v", "libx264",
            "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(path)])
    return path


class Base(unittest.TestCase):
    def setUp(self):
        self._before = _real_state()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {
            "JE_ES_QUOTA_FILE": str(self.root / "quota.json"), "JE_ES_PROFILE_DIR": str(self.root / "profile"),
            "JE_DRONE_BACKEND": "cesium", "JE_DRONE_FALLBACK": "earthstudio"})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()
        self.assertEqual(_real_state(), self._before, "a test touched the real quota file, profile or journeys folder")


class Planning(Base):
    def test_switch_off_changes_nothing(self):
        with mock.patch.dict(os.environ, {"JE_DRONE_FALLBACK": ""}), mock.patch.object(tiles3d.Ledger, "left", return_value=0):
            self.assertFalse(esrender.enabled())
            self.assertIsNone(esrender.preview(3600.0))
            d = esrender.decide(self.root / "j", 3600.0)
            self.assertEqual(d["backend"], "cesium")
            self.assertFalse((self.root / "j").exists(), "nothing is written when the switch is off")

    def test_paths_come_from_the_environment_never_the_real_ones(self):
        self.assertEqual(esrender.quota_file(), self.root / "quota.json")
        self.assertEqual(esrender.profile_dir(), self.root / "profile")
        a = esrender.worker_args("submit", self.root / "es")
        self.assertIn(str(self.root / "quota.json"), a)
        self.assertIn(str(self.root / "profile"), a)
        self.assertIn("--close", a)

    def test_parts_days_and_the_one_frame_tail(self):
        self.assertEqual(esrender.part_frames(18000), [18000])
        self.assertEqual(esrender.part_frames(18000 * 2 + 5), [18000, 18000, 5])
        self.assertEqual(esrender.fit_frames(18001), 18000, "a part of one frame is not made; it would leave the chunk grid")
        self.assertEqual(esrender.fit_frames(36001), 36000)
        self.assertEqual(esrender.fit_frames(5), 5)
        self.assertEqual(esrender.schedule([18000, 18000, 5]), [0, 1, 2])
        self.assertEqual(esrender.schedule([9000, 9000, 18000]), [0, 0, 1])
        self.assertEqual(esrender.schedule([18000, 100], used=10000), [1, 0], "a small part fits what is left of today")

    def test_the_review_says_the_daily_limit_plainly_and_marks_a_long_wait(self):
        p = esrender.plan_days(18000, used=0)
        self.assertEqual(p["days"], 1)
        self.assertIn("about 1 day (10 minutes of film a day)", p["note"])
        self.assertFalse(p["longWait"])
        p = esrender.plan_days(18000 * 3, used=0)
        self.assertEqual(p["days"], 3)
        self.assertIn("about 3 days (10 minutes of film a day, counted per UTC day)", p["note"])
        self.assertFalse(p["longWait"], "3 days is not over 3")
        p = esrender.plan_days(18000 * 3 + 1000, used=0)
        self.assertEqual(p["days"], 4)
        self.assertTrue(p["longWait"])
        self.assertIn("long wait", p["note"])
        self.assertEqual(esrender.plan_days(18000, used=1000)["days"], 2, "today's frames already used push a whole part a day on")

    def test_quota_is_read_per_utc_day_from_the_worker_file(self):
        day = datetime(2026, 12, 3, 23, 30, tzinfo=timezone.utc)
        (self.root / "quota.json").write_text(json.dumps({"2026-12-03": {"frames": 12000, "jobs": []}}), encoding="utf-8")
        self.assertEqual(esrender.used_today(now=day), 12000)
        self.assertEqual(esrender.used_today(now=datetime(2026, 12, 4, 0, 1, tzinfo=timezone.utc)), 0)
        self.assertEqual(esrender.next_reset(day), datetime(2026, 12, 4, tzinfo=timezone.utc))

    def test_decision_is_made_once_and_kept(self):
        jdir = self.root / "journey"
        with mock.patch.object(tiles3d.Ledger, "left", return_value=500):
            self.assertEqual(esrender.decide(jdir, 3600.0)["backend"], "cesium", "the month has room")
            self.assertFalse(esrender.choice_path(jdir).exists())
        with mock.patch.object(tiles3d.Ledger, "left", return_value=0):
            d = esrender.decide(jdir, 3600.0)
            self.assertEqual(d["backend"], "earthstudio")
            self.assertIn("0 root requests left", d["why"])
        self.assertTrue(esrender.choice_path(jdir).exists())
        with mock.patch.object(tiles3d.Ledger, "left", return_value=900):    # a new month: the film keeps its look
            d = esrender.decide(jdir, 3600.0)
            self.assertEqual(d["backend"], "earthstudio")
            self.assertTrue(d["kept"])
        with mock.patch.dict(os.environ, {"JE_DRONE_FALLBACK": ""}):       # switched off: nothing changes
            self.assertEqual(esrender.decide(jdir, 3600.0)["backend"], "cesium")

    def test_sessions_that_do_not_fit_the_month_choose_earth_studio(self):
        ce = cesium_render.estimate_cesium_render(3600.0, ledger=mock.Mock(left=lambda: 0))
        self.assertFalse(ce["withinFreeSessions"])
        self.assertIsNotNone(esrender.preview(3600.0, ce))

    def test_the_review_and_estimate_carry_the_earth_studio_figures(self):
        from engine import tourreview
        with mock.patch.object(tiles3d.Ledger, "left", return_value=0):
            d = tourreview.drone_estimate(3000.0, 5, mode="walk")
        self.assertEqual(d["backend"], "earthstudio")
        self.assertEqual(d["usd"], 0.0)
        self.assertIn("minutes of film a day", d["waitNote"])
        self.assertEqual(d["waitDays"], esrender.plan_days(d["frames"], used=0)["days"])
        self.assertEqual(tourreview.drone_parts(d)["flight"], 0.0)
        with mock.patch.object(tiles3d.Ledger, "left", return_value=800):
            self.assertEqual(tourreview.drone_estimate(3000.0, 5, mode="walk")["backend"], "cesium")


class Worker(Base):
    def manifest(self, n_parts=3):
        return {"parts": [{"part": i + 1, "file": f"t-part{i + 1:02d}.esp", "frames": 100, "startFrame": 100 * i}
                          for i in range(n_parts)]}

    def test_the_browser_does_not_start_below_the_ram_floor_and_never_without_the_lock(self):
        with mock.patch.object(esrender.memguard, "status", return_value=(1.0, 0.0)), \
             mock.patch.object(esrender.subprocess, "run", side_effect=AssertionError("started")):
            with self.assertRaises(esrender.EarthStudioBlocked) as c:
                esrender.run_worker(["submit", "x"])
            self.assertEqual(c.exception.kind, "memory")
        taken = []

        class Lock:
            def __enter__(s):
                taken.append("in")

            def __exit__(s, *a):
                taken.append("out")

        with mock.patch.object(esrender.memguard, "status", return_value=(8.0, 0.0)), \
             mock.patch.object(esrender, "cpu", lambda *a, **k: Lock()), \
             mock.patch.object(esrender.subprocess, "run", side_effect=lambda *a, **k: taken.append("node") or mock.Mock(returncode=0)):
            self.assertEqual(esrender.run_worker(["poll", "x"]), 0)
        self.assertEqual(taken, ["in", "node", "out"])

    def test_not_signed_in_blocks_with_his_sign_in_and_types_nothing(self):
        es = self.root / "es"
        es.mkdir()
        with self.assertRaises(esrender.EarthStudioBlocked) as c:
            esrender.drive(es, self.manifest(), runner=lambda a: 10, wait_min=0)
        self.assertEqual(c.exception.kind, "auth")
        self.assertIn("sign-in", str(c.exception))

    def test_a_worker_failure_blocks(self):
        es = self.root / "es"
        es.mkdir()
        with self.assertRaises(esrender.EarthStudioBlocked) as c:
            esrender.drive(es, self.manifest(), runner=lambda a: 1, wait_min=0)
        self.assertEqual(c.exception.kind, "worker")

    def test_what_is_left_is_named_quota_rendering_or_failed(self):
        es = self.root / "es"
        (es / "renders").mkdir(parents=True)
        (es / "renders" / "t-part01.mp4").write_bytes(b"x")
        m = self.manifest()
        (es / "esp-jobs.json").write_text(json.dumps({"jobs": {"t-part02": {"state": "submitted"}}}), encoding="utf-8")
        st = esrender.part_states(es, m)
        self.assertEqual([s["mp4"] is not None for s in st], [True, False, False])
        b = esrender.blocked_for(st, now=datetime(2026, 12, 3, 20, 0, tzinfo=timezone.utc))
        self.assertEqual(b.kind, "quota")
        self.assertIn("1 of 3 Earth Studio part(s) are in", str(b))
        self.assertIn("10 minutes of film a day", str(b))
        self.assertIn("after 00:00 UTC, in 4 h", str(b))
        self.assertIn("1 more are rendering", str(b))
        (es / "esp-jobs.json").write_text(json.dumps({"jobs": {"t-part02": {"state": "submitted"}, "t-part03": {"state": "submitted"}}}),
                                          encoding="utf-8")
        self.assertEqual(esrender.blocked_for(esrender.part_states(es, m)).kind, "rendering")
        (es / "esp-jobs.json").write_text(json.dumps({"jobs": {"t-part02": {"state": "failed"}}}), encoding="utf-8")
        b = esrender.blocked_for(esrender.part_states(es, m))
        self.assertEqual(b.kind, "failed")
        self.assertIn("his word", str(b))
        for p in ("t-part02", "t-part03"):
            (es / "renders" / f"{p}.mp4").write_bytes(b"x")
        self.assertIsNone(esrender.blocked_for(esrender.part_states(es, m)))

    def test_drive_polls_until_the_renders_land_then_stops_asking(self):
        es = self.root / "es"
        es.mkdir()
        m = self.manifest(2)
        calls = []

        def runner(args):
            calls.append(args[0])
            if args[0] == "submit":
                (es / "esp-jobs.json").write_text(json.dumps({"jobs": {"t-part01": {"state": "submitted"},
                                                                       "t-part02": {"state": "submitted"}}}), encoding="utf-8")
            elif args[0] == "poll" and calls.count("poll") == 2:
                (es / "renders").mkdir(exist_ok=True)
                for p in ("t-part01", "t-part02"):
                    (es / "renders" / f"{p}.mp4").write_bytes(b"x")
            return 0

        now = [0.0]
        st = esrender.drive(es, m, runner=runner, wait_min=30, poll_s=60, sleep=lambda s: now.__setitem__(0, now[0] + s),
                            clock=lambda: now[0])
        self.assertEqual(calls, ["submit", "poll", "poll"])
        self.assertTrue(all(s["mp4"] for s in st))
        self.assertEqual(now[0], 60.0)

    def test_drive_gives_up_waiting_after_its_window_and_the_stage_is_blocked_not_failed(self):
        es = self.root / "es"
        es.mkdir()
        m = self.manifest(1)

        def runner(args):
            if args[0] == "submit":
                (es / "esp-jobs.json").write_text(json.dumps({"jobs": {"t-part01": {"state": "submitted"}}}), encoding="utf-8")
            return 0

        now = [0.0]
        st = esrender.drive(es, m, runner=runner, wait_min=10, poll_s=300, sleep=lambda s: now.__setitem__(0, now[0] + s),
                            clock=lambda: now[0])
        self.assertEqual(esrender.blocked_for(st).kind, "rendering")


class Cutting(Base):
    def test_the_cut_scales_and_never_crops_so_the_attribution_stays_in_frame(self):
        cmd = esrender.cut_cmd(Path("p.mp4"), "chunks/chunk-%04d.mp4", frames=250, fps=30, chunk_frames=100, start_number=3)
        vf = cmd[cmd.index("-vf") + 1]
        self.assertIn("scale=1280:720", vf)
        self.assertNotIn("crop", vf.lower())
        self.assertNotIn("crop", " ".join(cmd).lower())
        self.assertEqual(cmd[cmd.index("-segment_frames") + 1], "100,200")
        self.assertEqual(cmd[cmd.index("-segment_start_number") + 1], "3")
        self.assertEqual(cmd[cmd.index("-g") + 1], "100")
        one = esrender.cut_cmd(Path("p.mp4"), "chunks/chunk-%04d.mp4", frames=80, fps=30, chunk_frames=100, start_number=4)
        self.assertNotIn("-segment_frames", one)
        self.assertEqual(one[-1], "chunks/chunk-0004.mp4")

    @unittest.skipUnless(HAVE_FFMPEG, "ffmpeg is needed")
    def test_a_real_part_is_cut_into_exact_chunks_and_its_attribution_corner_survives(self):
        part = make_part_mp4(self.root / "p.mp4", 250, corner=True)
        chunks = self.root / "chunks"
        chunks.mkdir()
        st = {"name": "t-part01", "mp4": part, "frames": 250, "startFrame": 0}
        got = esrender.cut_part(st, chunks, chunk_frames=100, fps=30, total_frames=250, preset="ultrafast", ffmpeg_fn=run_ff)
        self.assertEqual([p.name for p in got], ["chunk-0001.mp4", "chunk-0002.mp4", "chunk-0003.mp4"])
        self.assertEqual([esp_ingest.probe_video(p)["frames"] for p in got], [100, 100, 50])
        self.assertEqual({(esp_ingest.probe_video(p)["width"], esp_ingest.probe_video(p)["height"]) for p in got}, {(1280, 720)})
        self.assertFalse((chunks / "_cut-t-part01").exists(), "the work folder is gone")

        def luma(p, x, y):
            r = subprocess.run([ffmpeg_exe(), "-loglevel", "error", "-i", str(p), "-vf", f"crop=2:2:{x}:{y},format=gray",
                                "-frames:v", "1", "-f", "rawvideo", "pipe:1"], capture_output=True)
            return r.stdout[0]
        self.assertGreater(luma(got[0], 1200, 690), 200, "the white box in the bottom right is still there")
        self.assertLess(luma(got[0], 100, 100), 40)
        # a second call finds the chunks on disk and cuts nothing
        before = [p.stat().st_mtime_ns for p in got]
        esrender.cut_part(st, chunks, chunk_frames=100, fps=30, total_frames=250, ffmpeg_fn=lambda c: self.fail("cut again"))
        self.assertEqual(before, [p.stat().st_mtime_ns for p in got])

    @unittest.skipUnless(HAVE_FFMPEG, "ffmpeg is needed")
    def test_a_short_render_is_refused_not_stretched(self):
        part = make_part_mp4(self.root / "short.mp4", 60)
        chunks = self.root / "chunks"
        chunks.mkdir()
        st = {"name": "t-part01", "mp4": part, "frames": 100, "startFrame": 0}
        with self.assertRaises(RuntimeError) as c:
            esrender.cut_part(st, chunks, chunk_frames=100, fps=30, total_frames=100, preset="ultrafast", ffmpeg_fn=run_ff)
        self.assertIn("60 frames, expected 100", str(c.exception))
        self.assertFalse((chunks / "chunk-0001.mp4").exists())

    def test_a_part_off_the_chunk_grid_is_refused(self):
        with self.assertRaises(RuntimeError):
            esrender.cut_part({"name": "x", "mp4": Path("x"), "frames": 10, "startFrame": 50}, self.root, chunk_frames=100, fps=30,
                              total_frames=60)


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg is needed")
class WholeTour(Base):
    """render_csv end to end with a fake worker: parts of 100 frames (the daily limit is patched down), chunks of 50."""

    class Finisher:
        def __init__(self):
            self.got, self.failed, self.finished = [], None, False

        def add_chunk(self, index, start, n, mp4):
            self.got.append((index, start, n, Path(mp4).name))

        def wait(self):
            pass

        def finish(self):
            self.finished = True
            return {"upload": None}

    def test_two_days_one_film_chunks_in_order_and_the_same_outputs_as_cesium(self):
        csv = write_chase_csv(self.root / "camera-msfs-chase-v2.csv", 250, fps=30)
        out = self.root / "earth-studio"
        fins = []

        def factory(**kw):
            fins.append(self.Finisher())
            fins[-1].kw = kw
            return fins[-1]

        def day1(args):     # Google takes part 1 today; parts 2 and 3 wait for the daily limit
            if args[0] == "submit":
                (out / "esp-jobs.json").write_text(json.dumps({"jobs": {"t-part01": {"state": "submitted"}}}), encoding="utf-8")
                (out / "renders").mkdir(exist_ok=True)
                make_part_mp4(out / "renders" / "t-part01.mp4", 100)
            return 0

        def day2(args):
            if args[0] == "submit":
                make_part_mp4(out / "renders" / "t-part02.mp4", 100)
                make_part_mp4(out / "renders" / "t-part03.mp4", 50)
            return 0

        def run(runner):
            return esrender.render_csv(csv, out, name="t", fps=30, chunk_frames=50, preset="ultrafast", crf=30, ffmpeg_fn=run_ff,
                                       wait_min=0, finisher_factory=factory, runner=runner)

        with mock.patch.object(esrender, "DAILY_FRAMES", 100), mock.patch.object(esrender, "FINISH_MIN_FRAMES", 0):
            with self.assertRaises(esrender.EarthStudioBlocked) as c:
                run(day1)
            self.assertEqual(c.exception.kind, "quota")
            self.assertIn("1 of 3 Earth Studio part(s) are in", str(c.exception))
            self.assertEqual(sorted(p.name for p in (out / "chunks").glob("chunk-*.mp4")), ["chunk-0001.mp4", "chunk-0002.mp4"])
            self.assertEqual([g[0] for g in fins[0].got], [1, 2], "the finisher already has the first part's chunks, in order")
            self.assertFalse(fins[0].finished, "and is not finished until the last chunk")
            self.assertFalse((out / "t-earthstudio.mp4").exists())
            res = run(day2)
        self.assertEqual([g[0] for g in fins[1].got], [1, 2, 3, 4, 5], "none offered twice, none out of order")
        self.assertEqual([(g[1], g[2]) for g in fins[1].got], [(0, 50), (50, 50), (100, 50), (150, 50), (200, 50)])
        self.assertTrue(fins[1].finished)
        self.assertEqual(fins[1].kw["n_chunks"], 5)
        self.assertEqual(res["frames"], 250)
        self.assertEqual(res["source"], "earth-studio")
        pr = esp_ingest.probe_video(Path(res["film"]))
        self.assertEqual((pr["frames"], pr["width"], pr["height"]), (250, 1280, 720))
        for key in ("format", "name", "csv", "csvPath", "fps", "width", "height", "hfovDeg", "frames", "durationS", "chunks",
                    "chunkFrames", "film", "credit", "renderWallS", "msPerFrame", "unloadedFrames", "tiles3dSessions"):
            self.assertIn(key, res)    # the keys cesium_render.render_csv returns, which tourgen and publish_to_journey read
        jdir = self.root / "journey"
        jdir.mkdir()
        pub = cesium_render.publish_to_journey(res, jdir)
        td = json.loads((jdir / "tour-drone.json").read_text(encoding="utf-8"))
        self.assertEqual((td["source"], td["film"]), ("earth-studio", "earthstudio-chase-v2.mp4"))
        self.assertTrue((jdir / "earthstudio-chase-v2.mp4").is_file())
        self.assertEqual(pub["source"], "earth-studio")

    def test_dry_run_plans_and_writes_nothing(self):
        csv = write_chase_csv(self.root / "camera-msfs-chase-v2.csv", 250, fps=30)
        res = esrender.render_csv(csv, self.root / "never", name="t", fps=30, chunk_frames=50, dry_run=True)
        self.assertTrue(res["dryRun"])
        self.assertEqual((res["frames"], res["chunks"]), (250, 5))
        self.assertIn("minutes of film a day", res["note"])
        self.assertFalse((self.root / "never").exists())


class StageDrone(Base):
    """tourgen's drone stage: the fallback only when switched on AND the 3D Tiles month cannot carry the tour."""

    def tour(self):
        root = self.root
        (root / "job.json").write_text(json.dumps({"id": "r1", "workDir": str(root / "work"), "slug": "demo",
                                                   "options": {"streetview": "stops", "drone": True}, "approvals": {}}), encoding="utf-8")
        t = tourgen.Tour(root / "job.json", tourgen.Status(root / "status.jsonl"))
        t.slug = lambda: "demo"
        t.chase_path = lambda: "camera-msfs-chase-v2.bridge.json"
        jdir = root / "data" / "journeys" / "demo"
        jdir.mkdir(parents=True)
        write_chase_csv(jdir / "camera-msfs-chase-v2.csv", 301, fps=30)
        t.calls = []
        t._cesium_render = lambda j, c: t.calls.append("cesium") or {"frames": 301, "renderWallS": 1.0, "msPerFrame": 3.0, "unloadedFrames": 0}
        t._earthstudio_render = lambda j, c: t.calls.append("earthstudio") or {"frames": 301, "parts": 1, "renderWallS": 1.0}
        return t

    def test_the_month_has_room_so_nothing_changes(self):
        t = self.tour()
        with mock.patch.object(tourgen, "DATA", self.root / "data"), mock.patch.object(tiles3d.Ledger, "left", return_value=800):
            self.assertIn("cesium 3D Tiles", t.stage_drone({}))
        self.assertEqual(t.calls, ["cesium"])

    def test_the_month_is_used_up_so_the_film_is_earth_studio_and_stays_so(self):
        t = self.tour()
        with mock.patch.object(tourgen, "DATA", self.root / "data"):
            with mock.patch.object(tiles3d.Ledger, "left", return_value=0):
                self.assertIn("Earth Studio 301 frames", t.stage_drone({}))
            with mock.patch.object(tiles3d.Ledger, "left", return_value=900):   # next month: the same tour keeps its look
                self.assertIn("Earth Studio", t.stage_drone({}))
        self.assertEqual(t.calls, ["earthstudio", "earthstudio"])

    def test_switched_off_the_stage_is_what_it_was_even_with_the_month_used_up(self):
        t = self.tour()
        with mock.patch.dict(os.environ, {"JE_DRONE_FALLBACK": ""}), mock.patch.object(tourgen, "DATA", self.root / "data"), \
             mock.patch.object(tiles3d.Ledger, "left", return_value=0):
            t.stage_drone({})
        self.assertEqual(t.calls, ["cesium"])

    def test_a_blocked_earth_studio_is_a_blocked_stage_not_an_error(self):
        t = self.tour()
        del t._earthstudio_render                       # the real one, with a worker that is not signed in
        with mock.patch.object(tourgen, "DATA", self.root / "data"), mock.patch.object(tiles3d.Ledger, "left", return_value=0), \
             mock.patch.object(esrender, "run_worker", return_value=10), \
             mock.patch.object(esrender, "drive", side_effect=esrender.EarthStudioBlocked("auth", "Earth Studio needs his Google sign-in")):
            with self.assertRaises(tourgen.Blocked) as c:
                t.stage_drone({})
        self.assertIn("sign-in", str(c.exception))


if __name__ == "__main__":
    unittest.main()
