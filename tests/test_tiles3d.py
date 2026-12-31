"""Tests for engine/tiles3d.py (the monthly 3D Tiles root-request ledger and the session arithmetic) and for the
chunk-to-session grouping in engine/cesium_render.py. No network, no browser."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import cesium_render as CR  # noqa: E402
from engine import quotaday, tiles3d as T  # noqa: E402
from tests.test_esp_export import write_chase_csv  # noqa: E402


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "pools" / "tiles3d.json"
        self.now = utc(2026, 11, 30, 20, 0)
        self.lg = T.Ledger(self.path, stop=5, clock=lambda: quotaday.month(self.now))

    def tearDown(self):
        self._tmp.cleanup()

    def test_debit_counts_and_logs(self):
        self.assertEqual(self.lg.debit(1, "cesium_render", "chunks 1-40"), 1)
        self.assertEqual(self.lg.debit(2), 3)
        self.assertEqual(self.lg.used(), 3)
        self.assertEqual(self.lg.left(), 2)
        doc = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(doc["months"], {"2026-11": 3})
        self.assertEqual(doc["log"][0]["who"], "cesium_render")
        self.assertEqual(doc["log"][-1]["total"], 3)

    def test_stop_refuses_and_writes_nothing(self):
        self.lg.debit(5)
        before = self.path.read_text(encoding="utf-8")
        with self.assertRaises(T.Refused) as cm:
            self.lg.debit(1, "x", "one too many")
        self.assertIn("Nothing was requested", str(cm.exception))
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)
        self.assertFalse(self.lg.room(1))
        self.assertEqual(self.lg.left(), 0)

    def test_a_debit_that_straddles_the_stop_is_refused_whole(self):
        self.lg.debit(4)
        with self.assertRaises(T.Refused):
            self.lg.debit(2)
        self.assertEqual(self.lg.used(), 4)

    def test_month_turns_over_at_midnight_pacific_not_utc(self):
        self.lg.debit(5)
        # 2026-12-01 06:00 UTC is still 30 November 22:00 PST: the same Google month, no room
        self.now = utc(2026, 12, 1, 6, 0)
        self.assertEqual(quotaday.month(self.now), "2026-11")
        with self.assertRaises(T.Refused):
            self.lg.debit(1)
        # 2026-12-01 08:00 UTC is 00:00 PST on 1 December: a new month, the count starts again
        self.now = utc(2026, 12, 1, 8, 0)
        self.assertEqual(quotaday.month(self.now), "2026-12")
        self.assertEqual(self.lg.used(), 0)
        self.assertEqual(self.lg.debit(1), 1)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["months"], {"2026-11": 5, "2026-12": 1})

    def test_adjust_corrects_the_month(self):
        self.assertEqual(self.lg.adjust(3, "console count"), 3)
        self.assertEqual(self.lg.adjust(-10), 0)   # never below zero
        self.assertEqual(self.lg.used(), 0)

    def test_the_stop_is_ninety_percent_of_the_free_amount(self):
        self.assertEqual(T.FREE_PER_MONTH, 1000)
        self.assertEqual(T.STOP_PER_MONTH, 900)

    def test_a_stale_lock_file_is_taken_over_and_a_fresh_one_waits(self):
        lock = self.path.with_name(self.path.name + ".lock")
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text("", encoding="utf-8")
        import os
        old = lock.stat().st_mtime - 120
        os.utime(lock, (old, old))
        self.assertEqual(self.lg.debit(1), 1)        # stale: taken over
        self.assertFalse(lock.exists())
        lock.write_text("", encoding="utf-8")        # fresh: a live holder
        with self.assertRaises(RuntimeError):
            with T._FileLock(self.path, wait_s=0.2):
                pass

    def test_cli_debit_exit_codes(self):
        with mock.patch.object(T, "PATH", self.path), mock.patch.object(T, "STOP_PER_MONTH", 1):
            real_ledger = T.Ledger
            with mock.patch.object(T, "Ledger", lambda: real_ledger(self.path, stop=1)), \
                    mock.patch.object(T, "fetch_monitoring", lambda now=None, project=None, **kw: {"timeSeries": []}):
                self.assertEqual(T.main(["debit", "--who", "t"]), 0)
                self.assertEqual(T.main(["debit", "--who", "t"]), 3)    # refused: exit 3, nothing launched by the driver
                self.assertEqual(T.main(["status"]), 0)


def series(method, cls, n):
    return {"resource": {"labels": {"method": method}}, "metric": {"labels": {"response_code_class": cls}},
            "points": [{"value": {"int64Value": str(n)}}]}


ROOT_M = "google.maps.tile.v1.ThreeDTilesService.GetRootTileset"
FILE_M = "google.maps.tile.v1.ThreeDTilesService.GetFile"
CANNED = {"timeSeries": [series(ROOT_M, "2xx", 380), series(ROOT_M, "3xx", 67), series(ROOT_M, "4xx", 54),
                         series(FILE_M, "2xx", 763753),
                         series("google.maps.tile.v1.TileService.GetTileMedia", "2xx", 63583)]}


class SyncTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "tiles3d.json"
        self.now = utc(2026, 11, 30, 20, 0)
        self.lg = T.Ledger(self.path, clock=lambda: quotaday.month(self.now))

    def tearDown(self):
        self._tmp.cleanup()

    def test_root_count_is_root_tileset_2xx_and_3xx_only(self):
        self.assertEqual(T.root_count(CANNED), 447)          # not the 54 4xx, not the 763,753 child tiles
        self.assertEqual(T.root_count({}), 0)
        # no class label: counted (never under-counted)
        self.assertEqual(T.root_count({"timeSeries": [{"resource": {"labels": {"method": ROOT_M}}, "points": [{"value": {"int64Value": "5"}}]}]}), 5)

    def test_month_start_is_midnight_pacific(self):
        self.assertEqual(T.month_start_utc(utc(2026, 11, 30, 20)), utc(2026, 11, 1, 7))   # PDT still on 1 November
        self.assertEqual(T.month_start_utc(utc(2026, 12, 15, 0)), utc(2026, 12, 1, 8))    # PST
        self.assertEqual(T.month_start_utc(utc(2026, 7, 4, 0)), utc(2026, 7, 1, 7))       # PDT

    def test_query_shape(self):
        q = T.monitoring_query(self.now)
        self.assertEqual(q["interval.startTime"], "2026-11-01T07:00:00Z")
        self.assertEqual(q["aggregation.perSeriesAligner"], "ALIGN_SUM")
        self.assertIn("resource.labels.method", q["aggregation.groupByFields"])
        self.assertIn('tile.googleapis.com', q["filter"])
        self.assertGreaterEqual(int(q["aggregation.alignmentPeriod"][:-1]), 29 * 86400)

    def test_sync_raises_the_count_to_googles_and_records_it(self):
        self.lg.debit(3)
        r = T.sync(self.lg, fetch=lambda now=None: CANNED, now=self.now)
        self.assertTrue(r["ok"])
        self.assertEqual((r["google"], r["local"], r["used"]), (447, 3, 447))
        doc = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(doc["sync"]["2026-11"], {"at": "2026-11-30T20:00:00Z", "google": 447, "local": 3,
                                                  "byProject": {T.PROJECT: 447}})
        self.assertEqual(T.last_sync_age_s(self.lg, now=utc(2026, 11, 30, 20, 10)), 600.0)

    def test_sync_never_lowers_our_count(self):
        self.lg.adjust(500)
        T.sync(self.lg, fetch=lambda now=None: CANNED, now=self.now)
        self.assertEqual(self.lg.used(), 500)               # Monitoring lags our latest debits

    def test_failed_sync_warns_and_keeps_the_local_count(self):
        self.lg.debit(2)

        def offline(now=None):
            raise OSError("no network")
        r = T.sync(self.lg, fetch=offline, now=self.now)
        self.assertFalse(r["ok"])
        self.assertIn("using the local count", r["warning"])
        self.assertEqual(self.lg.used(), 2)
        self.assertIsNone(T.last_sync_age_s(self.lg))

    def test_the_cloud_workers_project_is_added_so_one_allowance_holds(self):
        # Google's count for the main project 447, and 5 root requests that landed on the workers' own project
        by = {T.PROJECT: CANNED, "your-project-id": {"timeSeries": [series(ROOT_M, "2xx", 5)]}}
        r = T.sync(self.lg, fetch=lambda now, project=None: by[project], now=self.now, projects=("your-project-id",))
        self.assertTrue(r["ok"])
        self.assertEqual(r["byProject"], {T.PROJECT: 447, "your-project-id": 5})
        self.assertEqual((r["google"], r["used"]), (452, 452))
        doc = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(doc["sync"]["2026-11"]["byProject"]["your-project-id"], 5)

    def test_an_extra_project_that_cannot_be_read_is_a_warning_not_a_failure(self):
        def fetch(now, project=None):
            if project != T.PROJECT:
                raise RuntimeError("Cloud Monitoring answered HTTP 403")
            return CANNED
        r = T.sync(self.lg, fetch=fetch, now=self.now, projects=("your-project-id",))
        self.assertTrue(r["ok"])
        self.assertEqual(r["used"], 447)
        self.assertIn("your-project-id", r["warnings"][0])

    def test_the_main_project_failing_still_leaves_the_local_count(self):
        def fetch(now, project=None):
            raise OSError("offline")
        self.lg.debit(2)
        r = T.sync(self.lg, fetch=fetch, now=self.now, projects=("your-project-id",))
        self.assertFalse(r["ok"])
        self.assertEqual(self.lg.used(), 2)

    def test_the_default_extra_project_is_the_cloud_workers(self):
        self.assertIn("your-project-id", T.EXTRA_PROJECTS)
        self.assertNotIn(T.PROJECT, T.EXTRA_PROJECTS)

    def test_fetch_sends_the_token_only_in_the_header_and_errors_hide_it(self):
        seen = {}

        class Resp:
            def __enter__(s): return s
            def __exit__(s, *a): return False
            def read(s): return json.dumps(CANNED).encode()

        def opener(req, timeout=0):
            seen["url"], seen["auth"] = req.full_url, req.get_header("Authorization")
            return Resp()
        out = T.fetch_monitoring(self.now, token_fn=lambda: "SECRET-TOKEN", opener=opener)
        self.assertEqual(T.root_count(out), 447)
        self.assertNotIn("SECRET-TOKEN", seen["url"])
        self.assertEqual(seen["auth"], "Bearer SECRET-TOKEN")
        self.assertIn("/projects/your-maps-project-id/timeSeries", seen["url"])

        def denied(req, timeout=0):
            import urllib.error
            raise urllib.error.HTTPError(req.full_url, 403, "no", {}, None)
        with self.assertRaises(RuntimeError) as cm:
            T.fetch_monitoring(self.now, token_fn=lambda: "SECRET-TOKEN", opener=denied)
        self.assertNotIn("SECRET-TOKEN", str(cm.exception))
        self.assertIn("403", str(cm.exception))


class SessionArithmeticTests(unittest.TestCase):
    def test_plan_packs_consecutive_chunks_into_a_session(self):
        # a 225 s chunk: 9000 // 225 = 40 chunks a session; the Baltimore tour's 281 chunks need 8 sessions, not 281
        p = T.session_plan(225.0, 281)
        self.assertEqual(p, {"chunksPerSession": 40, "sessions": 8})
        self.assertEqual(T.session_plan(225.0, 40)["sessions"], 1)
        self.assertEqual(T.session_plan(225.0, 41)["sessions"], 2)
        self.assertEqual(T.session_plan(225.0, 0)["sessions"], 0)

    def test_a_chunk_longer_than_the_window_still_gets_its_own_session(self):
        self.assertEqual(T.session_plan(20000.0, 3), {"chunksPerSession": 1, "sessions": 3})

    def test_group_chunks(self):
        g = T.group_chunks(list(range(1, 10)), 4000.0)    # 2 chunks a session
        self.assertEqual(g, [[1, 2], [3, 4], [5, 6], [7, 8], [9]])

    def test_needs_renewal_keeps_a_margin(self):
        self.assertFalse(T.needs_renewal(100.0, 225.0))
        self.assertFalse(T.needs_renewal(8600.0, 225.0))   # 8600 + 337 < 9000
        self.assertTrue(T.needs_renewal(8700.0, 225.0))
        self.assertLess(T.SESSION_RENEW_S, T.SESSION_GOOGLE_S - 1200)   # a margin of at least 20 minutes


class FakeSession:
    """Stands in for CaptureSession: no browser, no Google; ages by a shared clock the test advances."""
    opened: list = []
    clock = {"s": 0.0}

    def __init__(self, **kw):
        self.kw, self.t0, self.ran = kw, None, []

    def age_s(self):
        return 0.0 if self.t0 is None else FakeSession.clock["s"] - self.t0

    def open(self):
        self.t0 = FakeSession.clock["s"]
        FakeSession.opened.append(self)
        return {"ready": True}

    def run(self, job_path):
        job = json.loads(Path(job_path).read_text(encoding="utf-8"))
        for v in job["views"]:
            (Path(self.kw["frames_dir"]) / f"{v['name']}.jpg").write_bytes(b"jpg")
        self.ran.append(Path(job_path).name)
        FakeSession.clock["s"] += 100.0
        return {"ok": True}

    def close(self):
        self.closed = True


class DriverSourceTests(unittest.TestCase):
    """The capture driver is JavaScript and runs only in a live render; these keep its two safeguards from being dropped."""

    def test_the_ledger_is_debited_before_edge_is_launched_in_every_mode(self):
        src = (Path(__file__).resolve().parents[1] / "player" / "scripts" / "mesh_capture.mjs").read_text(encoding="utf-8")
        launch = src[src.index("async function launch()"):]
        self.assertLess(launch.index("debitRootRequest()"), launch.index("edge = startBrowser("))
        self.assertIn("engine.tiles3d", src)

    def test_the_tile_cache_is_trimmed_inside_a_job_every_300_views_by_default(self):
        src = (Path(__file__).resolve().parents[1] / "player" / "scripts" / "mesh_capture.mjs").read_text(encoding="utf-8")
        self.assertIn("process.env.JE_MESH_TRIM_EVERY ?? 300", src)
        body = src[src.index("async function captureFrames"):src.index("const summary =")]
        self.assertIn("lg.views % TRIM_EVERY === 0", body)
        self.assertIn("window.__mesh.trim", body)          # the trim never asks Google for the root again


class ChunkSessionTests(unittest.TestCase):
    def render(self, tmp, frames, chunk_frames, gpu_fn=None, **kw):
        FakeSession.opened, FakeSession.clock["s"] = [], 0.0
        p = write_chase_csv(Path(tmp) / "camera-msfs-chase-v2.csv", frames, fps=30)
        out = Path(tmp) / "out"
        ff = lambda cmd: Path(cmd[-1]).write_bytes(b"mp4")  # noqa: E731
        with mock.patch.object(CR.memguard, "check"), mock.patch.object(CR.memguard, "status", return_value=(9.0, 0)), \
                mock.patch.object(CR, "cpu", lambda *a, **k: __import__("contextlib").nullcontext()), \
                mock.patch.object(CR, "gpu", gpu_fn or (lambda *a, **k: __import__("contextlib").nullcontext())), \
                mock.patch.object(CR.time, "time", lambda: FakeSession.clock["s"]):
            return CR.render_csv(p, out, name="demo", fps=30, chunk_frames=chunk_frames, ffmpeg_fn=ff,
                                 session_factory=FakeSession, **kw), out

    def test_many_chunks_share_one_session_one_root_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            res, _ = self.render(tmp, 40, 5)          # 8 chunks
            self.assertEqual(res["chunks"], 8)
            self.assertEqual(len(FakeSession.opened), 1)
            self.assertEqual(len(FakeSession.opened[0].ran), 8)
            self.assertEqual(res["tiles3dSessions"], 1)
            self.assertTrue(FakeSession.opened[0].closed)

    def test_gpu_lock_is_held_for_the_session_not_taken_per_chunk(self):
        import contextlib
        events = []

        @contextlib.contextmanager
        def gpu(owner, purpose):
            events.append("gpu+")
            try:
                yield
            finally:
                events.append("gpu-")
        with tempfile.TemporaryDirectory() as tmp:
            orig_run = FakeSession.run

            def watching(self, job_path):
                events.append("run")
                return orig_run(self, job_path)
            with mock.patch.object(FakeSession, "run", watching):
                self.render(tmp, 20, 5, gpu_fn=gpu)       # 4 chunks, one session
        # an Edge left open between chunks would look like a foreign GPU job to engine.locks, so the lock spans them all
        self.assertEqual(events, ["gpu+", "run", "run", "run", "run", "gpu-"])

    def test_session_is_renewed_before_the_window_ends(self):
        with tempfile.TemporaryDirectory() as tmp:
            # each chunk takes 100 s of clock; the next-chunk estimate is run time + 45 s overhead = 145 s, so a session
            # holds chunks while age + 1.5 * 145 <= 9000; with the clock jumped to 8900 s the next chunk renews.
            orig_run = FakeSession.run

            def jump(self, job_path):
                r = orig_run(self, job_path)
                if len(self.ran) == 3 and self is FakeSession.opened[0]:
                    FakeSession.clock["s"] += 8800.0
                return r
            with mock.patch.object(FakeSession, "run", jump):
                res, _ = self.render(tmp, 40, 5)
            self.assertEqual(len(FakeSession.opened), 2)
            self.assertEqual(len(FakeSession.opened[0].ran), 3)
            self.assertEqual(len(FakeSession.opened[1].ran), 5)
            self.assertTrue(FakeSession.opened[0].closed)
            self.assertEqual(res["tiles3dSessions"], 2)

    def test_resume_opens_no_session_when_every_frame_is_on_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.render(tmp, 20, 5)
            res, _ = self.render(tmp, 20, 5)           # the frames are still there
            self.assertEqual(FakeSession.opened, [])
            self.assertEqual(res["tiles3dSessions"], 0)

    def test_a_failure_closes_the_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            def boom(self, job_path):
                raise SystemExit("driver failed")
            with mock.patch.object(FakeSession, "run", boom):
                with self.assertRaises(SystemExit):
                    self.render(tmp, 20, 5)
            self.assertTrue(FakeSession.opened[0].closed)

    def test_estimate_counts_sessions_not_chunks(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(T, "PATH", Path(tmp) / "t.json"):
            est = CR.estimate_cesium_render(9367.0, fps=30, ms_per_frame=200.0, chunk_frames=900)   # about 281 chunks
            self.assertEqual(est["chunks"], 313)
            self.assertEqual(est["chunksPerSession"], 40)
            self.assertEqual(est["sessions"], 8)           # 313 chunks, not 313 root requests
            self.assertEqual(est["monthLeft"], 900)
            self.assertTrue(est["withinFreeSessions"])


if __name__ == "__main__":
    unittest.main()
