"""engine/tourgen.py (the generate-a-tour render stages) and webexport's clipless/droneless manifest.
No network: every stage's I/O is a fake. python -m unittest tests.test_tourgen"""
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

from engine import tourgen as TG
from engine import webexport


def rail(n=5, step=6.0):
    return {"slug": "a-to-b", "title": "Alpha Street to Beta Park", "stats": {"lengthM": step * (n - 1)},
            "samples": [{"s": i * step, "lat": 39.29 + i * step / 111000, "lon": -76.6, "heading": 0.0} for i in range(n)],
            "stops": []}


def setUpModule():
    """These tests are about the rented flight, which only JE_DRONE_BACKEND=airgpu asks for (the film from 3D tiles is the default)."""
    p = mock.patch.dict(os.environ, {"JE_DRONE_BACKEND": "airgpu"})
    p.start()
    unittest.addModuleCleanup(p.stop)


class Fake(TG.Tour):
    """A Tour whose I/O is recorded instead of done."""

    def __init__(self, *a, to_capture=0, loads=(100, 4000), pano_s=(0.0, 1.0, 5.0, 15.0, 40.0), pool_room=(0, 0), **k):
        self.calls = []
        self._to_capture, self._loads, self._pano_s = to_capture, loads, list(pano_s)
        self._pool_room = pool_room  # free panos left in (tiles, static): none unless a test gives some
        self._clips = 0
        self.drone = None
        super().__init__(*a, **k)

    def pool_plan(self, n, used, stop_at):
        from engine import svpools as SP
        pools = {"dynamic": {"freePanos": max(0, stop_at - used)}, "tiles": {"freePanos": self._pool_room[0]},
                 "static": {"freePanos": self._pool_room[1]}}
        return SP.plan(n, pools)

    def pkg(self):
        return {"rail": rail(), "panos": [{"s": s} for s in self._pano_s]}

    def month_loads(self):
        return self._loads

    def dry_run(self):
        return self._pano_s, self._to_capture

    def capture(self):
        self.calls.append("capture")

    def have_clips(self):
        return self._clips

    def run_clips(self, budget):
        self.calls.append(("clips", budget))
        self._clips = 3
        return {"clips": 3, "of": 3, "usd": budget}

    def chase_path(self):
        self.calls.append("chase")
        return "camera-msfs-chase-v2.bridge.json"

    def drone_film(self):
        return self.drone

    def export(self, clips, drone):
        self.calls.append(("export", clips, bool(drone)))
        out = Path(self.dir) / "web"
        out.mkdir(exist_ok=True)
        (out / "manifest.json").write_text(json.dumps({
            "slug": "a-to-b", "title": "Alpha Street to Beta Park", "lengthM": 24.0, "hasClips": clips, "hasDrone": bool(drone),
            "bytes": 1000, "panos": [{}] * 5, "steps": [{"clip": "x" if clips else None}] * 4, "stops": []}))
        return out

    def upload(self, slug):
        self.calls.append(("upload", slug))
        return {"objects": 9, "bytes": 1000, "log": ""}

    def write_library(self, doc):
        self.calls.append(("library", doc))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.p = [mock.patch.object(TG, "WORK", self.root / "tourgen"), mock.patch.object(TG, "DATA", self.root)]
        for p in self.p:
            p.start()
        pdir = self.root / "packages" / "a-to-b-streetview"
        pdir.mkdir(parents=True)
        (pdir / "package.json").write_text("{}")
        self.status = self.root / "status.jsonl"

    def tearDown(self):
        for p in self.p:
            p.stop()
        self.tmp.cleanup()

    def job(self, **kw):
        j = {"id": "req1", "v": 1, "slug": "a-to-b", "from": {"text": "Alpha Street"}, "to": {"text": "Beta Park"},
             "mode": "walk", **kw}
        f = self.root / "job.json"
        f.write_text(json.dumps(j))
        return f

    def lines(self):
        return [json.loads(x) for x in self.status.read_text(encoding="utf-8").splitlines()]

    def tour(self, job=None, **kw):
        return Fake(job if job is not None else self.job(), TG.Status(self.status), **kw)


class StageOrder(Base):
    def test_order_blocked_paid_stages_and_resume(self):
        t = self.tour()
        self.assertEqual(t.run(), 0)
        seen = [(x["key"], x["state"]) for x in self.lines() if x["state"] != "running"]
        self.assertEqual(seen, [("estimate", "done"), ("streetview", "done"), ("clips", "blocked"), ("drone", "blocked"),
                                ("package", "done"), ("upload", "done"), ("library", "done"), ("result", "done")])
        # No drone flight approved: no chase path either (its building query is heavy).
        self.assertEqual([c if isinstance(c, str) else c[0] for c in t.calls], ["export", "upload", "library"])
        self.assertEqual(t.calls[0], ("export", False, False))
        self.assertIn("queued for the manager", [x for x in self.lines() if x["key"] == "drone"][-1]["detail"])
        # Rerun: done stages skipped, the blocked ones tried again (and still blocked).
        t2 = self.tour()
        self.assertEqual(t2.run(), 0)
        self.assertEqual(t2.calls, [])

    def test_chase_path_only_with_an_approved_flight(self):
        t = self.tour(job=self.job(approvals={"droneUsd": 1.0}))
        t.run()
        self.assertIn("chase", t.calls)
        drone = [x for x in self.lines() if x["key"] == "drone"][-1]
        self.assertEqual(drone["state"], "blocked")
        self.assertIn("chase path written", drone["detail"])

    def test_order_follows_contract(self):
        self.assertEqual(TG.KEYS, ["streetview", "clips", "drone", "package", "upload", "library"])

    def test_capture_blocked_over_budget_stops_the_run(self):
        t = self.tour(to_capture=100, loads=(3950, 4000))
        t.pdir.joinpath("package.json").unlink()
        self.assertEqual(t.run(), 0)
        last = self.lines()[-1]
        self.assertEqual((last["key"], last["state"]), ("streetview", "blocked"))
        self.assertIn("room for 50", last["detail"])  # 50 by dynamic, no tiles or static room: 100 do not fit
        self.assertEqual(t.calls, [])

    def test_the_pools_cover_what_dynamic_cannot(self):
        t = self.tour(to_capture=100, loads=(3950, 4000), pool_room=(40, 20))
        t.pdir.joinpath("package.json").unlink()
        t.pkg = lambda: {"rail": rail(), "panos": [{"s": s} for s in t._pano_s]}
        t.run()
        self.assertEqual(t.calls[0], "capture")
        sv = [x for x in self.lines() if x["key"] == "streetview" and "by dynamic" in x["detail"]][0]
        self.assertIn("50 by dynamic, 40 by tiles, 10 by static", sv["detail"])

    def test_capture_under_budget_runs(self):
        t = self.tour(to_capture=100, loads=(100, 4000))
        t.pdir.joinpath("package.json").unlink()
        t.pkg = lambda: {"rail": rail(), "panos": [{"s": s} for s in t._pano_s]}
        t.run()
        self.assertEqual(t.calls[0], "capture")

    def test_cancel_at_a_stage_boundary(self):
        t = self.tour(job=self.job(cancel=True))
        self.assertEqual(t.run(), 0)
        self.assertTrue(all(x["state"] == "skipped" for x in self.lines()[1:]))
        self.assertEqual(len(self.lines()), 1 + len(TG.KEYS))

    def test_drone_done_once_the_film_is_in(self):
        t = self.tour()
        t.drone = {"film": "f.mp4", "csv": "c.csv", "hfovDeg": 72.04}
        t.run()
        self.assertIn(("export", False, True), t.calls)
        self.assertNotIn("chase", t.calls)

    def test_drone_error_does_not_stop_the_tour(self):
        t = self.tour(job=self.job(approvals={"droneUsd": 1.0}))
        t.chase_path = lambda: (_ for _ in ()).throw(RuntimeError("no buildings"))
        self.assertEqual(t.run(), 0)
        st = {x["key"]: x["state"] for x in self.lines()}
        self.assertEqual((st["drone"], st["library"]), ("error", "done"))

    def test_estimate_only(self):
        t = self.tour()
        self.assertEqual(t.run(estimate_only=True), 0)
        self.assertEqual([x["key"] for x in self.lines()], ["estimate"])
        self.assertEqual(t.calls, [])


class Revision2(Base):
    def test_result_line(self):
        self.tour().run()
        last = self.lines()[-1]
        self.assertEqual((last["key"], last["slug"], last["title"]), ("result", "a-to-b", "Alpha Street to Beta Park"))

    def test_estimate_line(self):
        self.tour().run(estimate_only=True)
        e = self.lines()[0]["estimate"]
        self.assertTrue({"panos", "streetViewLoads", "loadsLeftThisMonth", "clips", "clipsUsd", "droneUsd", "minutes",
                         "notes"} <= set(e))

    def test_work_dir_inside_data_only(self):
        wd = self.root / "tourd" / "req1"
        self.assertEqual(TG.work_dir(str(wd), "req1"), wd.resolve() / "tourgen")
        self.assertEqual(TG.work_dir("C:/Windows", "req1"), TG.WORK / "req1")
        self.assertEqual(TG.work_dir(None, "req1"), TG.WORK / "req1")
        t = self.tour(job=self.job(workDir=str(wd)))
        self.assertEqual(t.dir, wd.resolve() / "tourgen")

    def test_narration_wavs_reads_paths_and_tourd_records(self):
        self.assertIsNone(TG.narration_wavs(None))
        self.assertIsNone(TG.narration_wavs([]))
        self.assertEqual(TG.narration_wavs(["a.wav", None]), ["a.wav", ""])
        self.assertEqual(TG.narration_wavs([{"stopId": "x", "wav": "a.wav", "seconds": 3.0}, {"stopId": "y"}]),
                         ["a.wav", ""])

    def test_place_rail(self):
        rails = self.root / "rails"
        src = self.root / "tourd-rail.json"
        src.write_text(json.dumps(rail()))
        dst = TG.place_rail(src, "a-to-b", rails)
        self.assertEqual(json.loads(dst.read_text()), rail())
        TG.place_rail(src, "a-to-b", rails)  # the same Rail again: fine
        src.write_text(json.dumps(dict(rail(), createdAt="2099-01-01T00:00:00+00:00")))
        TG.place_rail(src, "a-to-b", rails)  # a Go pressed again rewrites it with a new createdAt: the same Rail
        self.assertEqual(json.loads(dst.read_text()), rail())  # the first one is kept
        src.write_text(json.dumps(dict(rail(), title="Another tour")))
        with self.assertRaises(RuntimeError):
            TG.place_rail(src, "a-to-b", rails)  # never overwrites another tour's Rail
        self.assertEqual(json.loads(dst.read_text()), rail())
        with self.assertRaises(RuntimeError):
            TG.place_rail(src, "c-to-d", rails)  # the Rail is for a-to-b

    def test_no_drone(self):
        t = Fake(self.job(), TG.Status(self.status), no_drone=True)
        t.run()
        st = {x["key"]: x["state"] for x in self.lines()}
        self.assertEqual(st["drone"], "skipped")
        self.assertNotIn("chase", t.calls)


class ApprovalGate(Base):
    def test_no_approval(self):
        go, why = TG.clips_gate(0.15, {})
        self.assertFalse(go)
        self.assertIn("$0.15", why)

    def test_partial(self):
        go, why = TG.clips_gate(0.15, {"clipsUsd": 0.10})
        self.assertFalse(go)
        self.assertIn("$0.10 left for $0.15", why)
        self.assertIn("needs $0.05 more", why)

    def test_enough(self):
        self.assertTrue(TG.clips_gate(0.15, {"clipsUsd": 0.15})[0])
        self.assertTrue(TG.clips_gate(0.15, {"clipsUsd": 1})[0])

    def test_no_spend_overrides(self):
        self.assertFalse(TG.clips_gate(0.15, {"clipsUsd": 1}, no_spend=True)[0])

    def test_run_spends_the_estimate_not_the_approval(self):
        t = self.tour(job=self.job(approvals={"clipsUsd": 5}))
        t.run()
        self.assertIn(("clips", 0.15), t.calls)  # three clip steps at $0.05
        self.assertIn(("export", True, False), t.calls)

    def test_partial_approval_goes_on_without_clips(self):
        t = self.tour(job=self.job(approvals={"clipsUsd": 0.1}))
        self.assertEqual(t.run(), 0)
        self.assertFalse(any(isinstance(c, tuple) and c[0] == "clips" for c in t.calls))
        self.assertIn(("export", False, False), t.calls)

    def test_approval_read_again_on_rerun_and_the_tour_repackaged(self):
        self.tour().run()
        t = self.tour(job=self.job(approvals={"clipsUsd": 0.15}))
        self.assertEqual(t.run(), 0)
        self.assertIn(("clips", 0.15), t.calls)
        self.assertIn(("export", True, False), t.calls)
        self.assertEqual([c[0] for c in t.calls if isinstance(c, tuple)], ["clips", "export", "upload", "library"])
        st = {x["key"]: x["state"] for x in self.lines()}
        self.assertEqual(st["library"], "done")


class Estimate(unittest.TestCase):
    def test_maths(self):
        # gaps 1, 4, 10, 25 m: three steps of 2.5 m or more get a clip.
        e = TG.estimate_from([0.0, 1.0, 5.0, 15.0, 40.0], 3, 3990, 4000)
        self.assertEqual((e["panos"], e["streetViewLoads"], e["loadsLeftThisMonth"]), (5, 3, 10))
        self.assertEqual((e["clips"], e["clipsUsd"], e["droneUsd"]), (3, 0.15, 1.0))
        self.assertAlmostEqual(e["minutesByStage"]["streetview"], round(3 * TG.RATES["capturePanoS"] / 60, 1))
        self.assertAlmostEqual(e["minutes"], round(sum(v for k, v in e["minutesByStage"].items() if k != "drone"), 1))
        self.assertTrue(any("approval of $0.15" in n for n in e["notes"]))

    def test_loads_left_never_negative_and_blocked_note(self):
        e = TG.estimate_from([0.0, 5.0], 50, 4100, 4000)
        self.assertEqual(e["loadsLeftThisMonth"], 0)
        self.assertTrue(any("blocked" in n for n in e["notes"]))

    def test_clips_already_made_are_not_charged(self):
        self.assertEqual(TG.estimate_from([0.0, 5.0, 10.0], 0, 0, 4000, have_clips=1)["clipsUsd"], 0.05)

    def test_clip_price_matches_the_runner(self):
        from engine import wan_fast_replicate
        self.assertEqual(TG.CLIP_USD, wan_fast_replicate.USD_PER_VIDEO)


class StatusLines(unittest.TestCase):
    def test_lines(self):
        with tempfile.TemporaryDirectory() as d:
            st = TG.Status(Path(d) / "s" / "status.jsonl")
            st.emit("clips", "running", "x", 0.33333)
            st.emit("clips", "done", "y")
            ls = [json.loads(x) for x in (Path(d) / "s" / "status.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(ls[0]["progress"], 0.333)
        self.assertNotIn("progress", ls[1])
        self.assertEqual(set(ls[1]), {"key", "state", "detail", "at"})

    def test_bad_state(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError):
                TG.Status(Path(d) / "s.jsonl").emit("clips", "finished")


class Safety(Base):
    def test_slugify(self):
        self.assertEqual(TG.slugify("../../Windows/System32"), "windows-system32")
        self.assertEqual(TG.slugify("Fell's Point; rm -rf /"), "fell-s-point-rm-rf")
        self.assertEqual(TG.slugify(""), "x")

    def test_hostile_ids_stay_under_the_work_dir(self):
        t = self.tour(job=self.job(id="../../evil", slug="..\\..\\x"))
        self.assertEqual(t.dir.parent, TG.WORK)
        self.assertEqual(t.package, "x-streetview")

    def test_library_doc(self):
        t = self.tour()
        t.run()
        doc = [c for c in t.calls if isinstance(c, tuple) and c[0] == "library"][0][1]
        self.assertEqual({k: doc[k] for k in ("slug", "stops", "hasClips", "hasDrone", "from", "to", "requestId")},
                         {"slug": "a-to-b", "stops": 0, "hasClips": False, "hasDrone": False, "from": "Alpha Street",
                          "to": "Beta Park", "requestId": "req1"})
        self.assertEqual(doc["thumb"], "tours/a-to-b/thumb.jpg")

    def test_fs_value(self):
        self.assertEqual(TG.fs_value({"a": 1, "b": True, "c": 2.5, "d": None, "e": ["x"]}),
                         {"mapValue": {"fields": {"a": {"integerValue": "1"}, "b": {"booleanValue": True},
                                                  "c": {"doubleValue": 2.5}, "d": {"nullValue": None},
                                                  "e": {"arrayValue": {"values": [{"stringValue": "x"}]}}}}})


class CliplessManifest(unittest.TestCase):
    def test_no_clips_no_drone(self):
        with tempfile.TemporaryDirectory() as d:
            data = Path(d)
            pdir = data / "packages" / "a-to-b-streetview"
            (pdir / "panos").mkdir(parents=True)
            r = rail()
            panos = []
            for i, s in enumerate([0.0, 6.0, 12.0]):
                cv2.imwrite(str(pdir / "panos" / f"p{i}.jpg"), np.full((64, 128, 3), 40 * i, np.uint8))
                panos.append({"id": f"p{i}", "file": f"panos/p{i}.jpg", "s": s, "lat": 39.29, "lon": -76.6,
                              "capturedAt": "2024-05", "width": 128})
            (pdir / "package.json").write_text(json.dumps({"rail": r, "panos": panos}))
            wav = data / "n0.wav"
            import wave
            with wave.open(str(wav), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(48000)
                w.writeframes(b"\0\0" * 48000)
            r["stops"] = [{"title": "Corner", "s": 6.0, "lat": 39.29, "lon": -76.6}]
            (pdir / "package.json").write_text(json.dumps({"rail": r, "panos": panos}))
            with mock.patch("engine.audio.tts") as tts:
                out = webexport.export("a-to-b-streetview", data, None, set(webexport.PARTS) - {"narration", "terrain"}, drone=False,
                                       narration_wavs=[str(wav)])
            tts.assert_not_called()
            man = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual((man["stops"][0]["narration"], man["stops"][0]["narrationS"]), ("narration/0.m4a", 1.0))
        self.assertIs(man["hasClips"], False)
        self.assertIs(man["hasDrone"], False)
        self.assertIsNone(man["drone"])
        self.assertIsNone(man["minimap"])
        self.assertEqual([(s["a"], s["b"], s["clip"], s["rev"]) for s in man["steps"]], [(0, 1, None, None), (1, 2, None, None)])
        self.assertEqual(man["steps"][0]["key"], "000_0.0-6.0")
        self.assertFalse(any("Wan" in a or "Flight" in a for a in man["attribution"]))


class CpuLock(unittest.TestCase):
    def test_take_release_stale_and_busy(self):
        import os
        from engine import locks
        with tempfile.TemporaryDirectory() as d:
            lock = Path(d) / "cpu.lock"
            with mock.patch.object(locks, "LOCKS", Path(d)), mock.patch.object(locks, "CPU_LOCK", lock):
                with locks.cpu("test", "unit"):
                    h = json.loads(lock.read_text())
                    self.assertEqual((h["owner"], h["pid"], h["purpose"]), ("test", os.getpid(), "unit"))
                self.assertFalse(lock.exists())
                lock.write_text(json.dumps({"owner": "gone", "pid": 999999, "purpose": "x", "started": "t"}))
                with mock.patch.object(locks, "_alive", return_value=False):
                    with locks.cpu("test", "after a stale lock"):
                        self.assertEqual(json.loads(lock.read_text())["owner"], "test")
                lock.write_text(json.dumps({"owner": "other", "pid": 1, "purpose": "x", "started": "t"}))
                with mock.patch.object(locks, "_alive", return_value=True):
                    with self.assertRaises(locks.CpuBusy):
                        with locks.cpu("test", "busy", wait=False):
                            pass
                self.assertEqual(json.loads(lock.read_text())["owner"], "other")


FAKE_CAPTURE = r"""
import sys, time
n = int(sys.argv[1]); pause_after = int(sys.argv[2]); pause = float(sys.argv[3])
print("graph: 12 panos, 0 new metadata calls", flush=True)
for k in range(1, n + 1):
    print(f"{k}/{n} pano{k:03d} OK 4{k:02d}0 ms", flush=True)
    time.sleep(pause if k == pause_after else 0.02)
print("[package] stitched", flush=True)
sys.exit(int(sys.argv[4]) if len(sys.argv) > 4 else 0)
"""


class Live(TG.Tour):
    """The real stage code with the capture and the upload replaced by fake scripts that print slowly."""
    capture_args = ["12", "6", "1.5"]  # a 1.5 s pause after pano 6: room for clock-only lines at any load
    upload_lines = 20

    def capture_cmd(self):
        return [sys.executable, "-u", "-c", FAKE_CAPTURE, *self.capture_args]

    def upload_cmd(self, slug):
        return [sys.executable, "-u", "-c",
                "import time\nfor k in range(1, 21):\n    print(f'[webupload] progress {k}/20', flush=True)\n"
                "    time.sleep(0.01)\nprint('[webupload] done: 20 uploaded (0 MB) and 0 already there in 0 s')"]


class Progress(Base):
    def setUp(self):
        super().setUp()
        self.p2 = [mock.patch.object(TG, "PROGRESS_S", 0.3), mock.patch.object(TG, "POLL_S", 0.05),
                   mock.patch("engine.journey.ensure_player")]
        for p in self.p2:
            p.start()

    def tearDown(self):
        for p in self.p2:
            p.stop()
        super().tearDown()

    def live(self):
        t = Live(self.job(), TG.Status(self.status))
        t.rail_path = None
        self.times = []
        emit = t.status.emit

        def timed(*a, **k):
            self.times.append((time.monotonic(), a[0], a[2] if len(a) > 2 else k.get("detail")))
            return emit(*a, **k)
        t.status.emit = timed
        return t

    def test_ticker_every_n(self):
        st = TG.Status(self.status)
        with mock.patch.object(TG, "PROGRESS_S", 60):
            t = TG.Ticker(st, "streetview", "captured")
            for k in range(1, 13):
                t.update(k, 12)
        got = [(x["detail"], x["progress"]) for x in self.lines()]
        self.assertEqual(got, [("captured 1 of 12", 0.083), ("captured 6 of 12", 0.5), ("captured 11 of 12", 0.917),
                               ("captured 12 of 12", 1.0)])
        self.assertTrue(all(x["key"] == "streetview" and x["state"] == "running" for x in self.lines()))

    def test_capture_reports_while_it_runs(self):
        t = self.live()
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            t.capture()
        end = time.monotonic()
        details = [d for _, k, d in self.times if k == "streetview"]
        self.assertEqual(details[0], "captured 1 of 12")
        self.assertIn("captured 6 of 12", details)
        # During the 1.5 s pause after pano 6 the clock alone reports (every PROGRESS_S = 0.3 s).
        self.assertGreaterEqual(details.count("captured 6 of 12"), 2)
        self.assertEqual(details[-1], "captured 12 of 12, stitching")
        six = next(tm for tm, k, d in self.times if d == "captured 6 of 12")
        self.assertLess(six, end - 1.0)  # reported long before the capture ended, not at the end
        lines = [x for x in self.lines() if x["key"] == "streetview"]
        self.assertEqual(lines[-1]["progress"], 1.0)
        self.assertIn("6/12 pano006 OK", out.getvalue())  # the capture's own lines still reach tourd's log

    def test_failed_capture_raises_with_its_last_lines(self):
        t = self.live()
        t.capture_args = ["3", "1", "0", "4"]
        with mock.patch("sys.stdout", io.StringIO()), self.assertRaisesRegex(RuntimeError, "exit 4.*stitched"):
            t.capture()

    def test_upload_reports_objects_sent(self):
        t = self.live()
        web = TG.DATA / "web" / "a-to-b"
        web.mkdir(parents=True)
        (web / "manifest.json").write_text("{}")
        with mock.patch.object(TG, "PROGRESS_S", 60):  # the count alone decides here, however slowly the fake runs
            r = t.upload("a-to-b")
        details = [d for _, k, d in self.times if k == "upload"]
        self.assertEqual(details, ["1 of 20 objects", "6 of 20 objects", "11 of 20 objects", "16 of 20 objects",
                                   "20 of 20 objects"])
        self.assertIn("progress 20/20", (t.dir / "upload.log").read_text(encoding="utf-8"))
        self.assertEqual(r["objects"], 1)

    def test_upload_prunes_older_insets_once_the_live_manifest_names_the_new_list(self):
        # As republish --inset does (2026-11-24): a tour packaged again leaves its earlier inset version in the bucket
        # otherwise. Nothing goes while the live manifest still names another list, and a failure never fails the upload.
        v = "20261125T080000"
        base = "tours/a-to-b/"
        for live_list, boom in ((f"inset-{v}.json", None), ("inset.json", None), (None, OSError("offline"))):
            t = self.live()
            web = TG.DATA / "web" / "a-to-b"
            if web.exists():
                import shutil
                shutil.rmtree(web)
            (web / f"inset-{v}").mkdir(parents=True)
            (web / f"inset-lo-{v}").mkdir()
            (web / f"inset-{v}.json").write_text(json.dumps({"panos": [
                {"file": f"inset-{v}/0000.jpg", "lo": f"inset-lo-{v}/0000.jpg"}]}), encoding="utf-8")
            (web / "manifest.json").write_text(json.dumps({"inset": {"file": f"inset-{v}.json"}}), encoding="utf-8")
            objects = {base + n for n in ("inset/0000.jpg", "inset-lo/0000.jpg", "inset.json",
                                          "inset-20261120T000000/0000.jpg", "inset-20261120T000000.json",
                                          f"inset-{v}/0000.jpg", f"inset-lo-{v}/0000.jpg", f"inset-{v}.json",
                                          "manifest.json")}
            g = mock.Mock()
            if boom:
                g.get.side_effect = boom
            else:
                g.get.return_value = json.dumps({"inset": {"file": live_list}}).encode()
            g.list.side_effect = lambda prefix: sorted(o for o in objects if o.startswith(prefix))
            g.delete.side_effect = objects.discard
            with mock.patch.object(TG, "PROGRESS_S", 60), mock.patch("engine.webupload.Gcs", return_value=g):
                r = t.upload("a-to-b")
            if live_list == f"inset-{v}.json":
                self.assertEqual(sorted(objects), [base + n for n in (f"inset-{v}.json", f"inset-{v}/0000.jpg",
                                                                      f"inset-lo-{v}/0000.jpg", "manifest.json")])
                self.assertIn("5 objects of older inset files deleted", r["insetPrune"])
            elif boom:
                g.delete.assert_not_called()
                self.assertIn("not pruned: OSError", r["insetPrune"])
            else:
                g.delete.assert_not_called()
                self.assertIn("left in place", r["insetPrune"])
            self.assertEqual(len([x for x in self.times if x[1] == "upload"]) > 0, True)
        self.assertIn("[prune]", (t.dir / "upload.log").read_text(encoding="utf-8"))

    def test_webexport_progress_callback(self):
        data = self.root / "wx"
        pdir = data / "packages" / "a-to-b-streetview"
        (pdir / "panos").mkdir(parents=True)
        panos = []
        for i, s in enumerate([0.0, 6.0, 12.0]):
            cv2.imwrite(str(pdir / "panos" / f"p{i}.jpg"), np.zeros((64, 128, 3), np.uint8))
            panos.append({"id": f"p{i}", "file": f"panos/p{i}.jpg", "s": s, "lat": 39.29, "lon": -76.6, "width": 128})
        (pdir / "package.json").write_text(json.dumps({"rail": rail(), "panos": panos}))
        calls = []
        webexport.export("a-to-b-streetview", data, None, {"panos", "steps"}, drone=False,
                         progress=lambda part, k, n: calls.append((part, k, n)))
        self.assertEqual(calls, [("panos", 1, 3), ("panos", 2, 3), ("panos", 3, 3)])  # no clips: no clip calls


class Partial(Fake):
    """A clip run that comes back short (steps skipped after retries), and a ledger that already spent."""
    spent = 0.0
    makes = 1

    def clips_spent(self):
        return self.spent

    def run_clips(self, budget):
        self.calls.append(("clips", budget))
        self._clips += self.makes
        return {"clips": self._clips, "of": 3, "usd": self.spent + 0.05 * self.makes}


class ClipResume(Base):
    def partial(self, **kw):
        return Partial(self.job(**kw), TG.Status(self.status))

    def test_a_short_run_is_blocked_and_the_package_has_what_was_made(self):
        t = self.partial(approvals={"clipsUsd": 0.15})
        self.assertEqual(t.run(), 0)
        st = {x["key"]: (x["state"], x["detail"]) for x in self.lines() if x["state"] != "running"}
        self.assertEqual(st["clips"][0], "blocked")
        self.assertIn("1 of 3 clips", st["clips"][1])
        self.assertIn(("export", True, False), t.calls)  # the one clip goes into the tour
        self.assertEqual(st["library"][0], "done")

    def test_a_rerun_makes_only_the_missing_ones_under_what_is_left(self):
        t = self.partial(approvals={"clipsUsd": 0.15})
        t.run()
        # Rerun: 1 of 3 made, $0.05 spent; 2 to go at $0.10 within the $0.15 approval. The runner's cap is the
        # ledger total: spent + to go.
        t2 = self.partial(approvals={"clipsUsd": 0.15})
        t2._clips, t2.spent, t2.makes = 1, 0.05, 2
        n = len(self.lines())
        self.assertEqual(t2.run(), 0)
        self.assertEqual(t2.calls[0], ("clips", 0.15))
        st = {x["key"]: x["state"] for x in self.lines()[n:] if x["state"] not in ("running", "pending")}
        self.assertEqual(st["clips"], "done")
        # More clips than the package had: package, upload and library again.
        self.assertEqual([c[0] for c in t2.calls if isinstance(c, tuple)], ["clips", "export", "upload", "library"])

    def test_spent_counts_against_the_approval(self):
        # The owner's request: 148 clip steps, 26 made, $1.35 spent (27 runs: one step was billed twice).
        go, why = TG.clips_gate(122 * 0.05, {"clipsUsd": 7.40}, spent_usd=1.35)
        self.assertFalse(go)
        self.assertIn("needs $0.05 more", why)
        go, why = TG.clips_gate(122 * 0.05, {"clipsUsd": 8.60}, spent_usd=1.35)
        self.assertTrue(go, why)

    def test_a_clips_stage_done_short_of_its_clips_runs_again(self):
        t = self.partial(approvals={"clipsUsd": 0.15})
        t.state["stages"]["clips"] = {"state": "done", "detail": "1 of 3 clips (ledger $0.05)"}  # as before Nov 17
        t._clips, t.spent, t.makes = 1, 0.05, 2
        t.run()
        self.assertEqual(t.calls[0], ("clips", 0.15))

    def test_another_tourgen_on_the_same_clips_blocks_instead_of_double_charging(self):
        from engine.wan_fast_replicate import Busy
        t = self.partial(approvals={"clipsUsd": 0.15})
        t.run_clips = lambda budget: (_ for _ in ()).throw(Busy("pid 4242"))
        self.assertEqual(t.run(), 0)
        clips = [x for x in self.lines() if x["key"] == "clips"][-1]
        self.assertEqual(clips["state"], "blocked")
        self.assertIn("another tourgen", clips["detail"])


class DroneSteps(Base):
    WALK = ["--export", "msfs", "--cruise", "3", "--accel", "0.6", "--fps", "60", "--no-audio"]  # walkable: 3 m/s at 60 fps
    RIDE = ["--export", "msfs", "--cruise", "10", "--accel", "1", "--fps", "60", "--no-audio"]

    @staticmethod
    def bridge(t):
        return ["--export", "msfs-bridge", "--expect-min", f"{t.flight_estimate_min():g}"]

    @staticmethod
    def base(jdir, cruise, accel, fps, rule="panoramas", version=None):
        from engine.timeline import TIMELINE_RULE_VERSION
        (jdir / "camera-msfs.json").write_text(json.dumps({"camera": {
            "cruiseMps": cruise, "accelMps2": accel,
            "timeline": {"rule": rule, "version": TIMELINE_RULE_VERSION if version is None else version}},
            "clock": {"fps": fps}}))

    def test_a_new_slug_gets_the_base_clock_first(self):
        t = self.tour()
        jdir = self.root / "journeys" / "x"
        jdir.mkdir(parents=True)
        self.assertEqual(t.chase_steps(jdir), [self.WALK, ["--export", "msfs-chase"],
                                               ["--export", "msfs-chase", "--chase-version", "2"],
                                               self.bridge(t)])
        self.base(jdir, 3.0, 0.6, 60)
        (jdir / "camera-msfs-chase.json").write_text("{}")
        self.assertEqual(t.chase_steps(jdir), [["--export", "msfs-chase", "--chase-version", "2"],
                                               self.bridge(t)])
        (jdir / "chase-v2-report.json").write_text("{}")  # chase-v2 finished: its report is its last file
        self.assertEqual(t.chase_steps(jdir), [self.bridge(t)])

    def test_a_ride_flies_its_own_clock_and_a_walk_clock_is_made_again(self):
        t = self.tour(self.job(mode="ride"))
        t.rail_path = None  # a 180 km ride: its length sets the pace at the 10 m/s cap
        t.pkg = lambda: {"rail": {"samples": [{"s": 0.0}, {"s": 180670.0}], "stops": [{}] * 7}}
        self.assertEqual(t.drone_clock(), {"mode": "ride", "cruiseMps": 10.0, "accelMps2": 1.0, "fps": 60,
                                           "from": "the tour's length (about 45 min of flight, 3-10 m/s)"})
        jdir = self.root / "journeys" / "x"
        jdir.mkdir(parents=True)
        self.base(jdir, 3.0, 0.6, 30)  # exported on the walk's clock before
        for f in ("camera-msfs-chase.json", "chase-v2-report.json"):
            (jdir / f).write_text("{}")
        self.assertEqual(t.chase_steps(jdir), [self.RIDE, ["--export", "msfs-chase"],
                                               ["--export", "msfs-chase", "--chase-version", "2"],
                                               self.bridge(t)])
        self.base(jdir, 10.0, 1.0, 60)
        self.assertEqual(t.chase_steps(jdir), [self.bridge(t)])
        self.base(jdir, 10.0, 1.0, 60, version=1)  # made by an older rule (a drone-led tour hopping its gaps)
        self.assertEqual(t.chase_steps(jdir)[0], self.RIDE)
        self.base(jdir, 10.0, 1.0, 60, rule="route")  # the route's clock, but this tour is not drone-led
        self.assertEqual(t.chase_steps(jdir)[0], self.RIDE)

    def test_a_walkable_tour_flies_at_walking_pace_at_60_fps(self):
        # The owner, 2026-11-22: a route that walks within 4 h (about 20 km) flies at 3 m/s and 60 fps, so walking
        # (0.46x) plays smoothly; a longer one keeps the 45-min pace (capped at 10 m/s) and its clock's fps.
        t = self.tour(self.job(mode="ride"))
        t.rail_path = None
        t.pkg = lambda: {"rail": {"samples": [{"s": 0.0}, {"s": 19900.0}], "stops": [{}] * 5}}
        self.assertEqual(t.drone_clock(), {"mode": "ride", "cruiseMps": 3.0, "accelMps2": 0.6, "fps": 60,
                                           "from": "the tour's length (walkable within 4 h: walking pace at 60 fps)"})
        t.pkg = lambda: {"rail": {"samples": [{"s": 0.0}, {"s": 21000.0}], "stops": [{}] * 5}}
        ck = t.drone_clock()
        self.assertTrue(3.0 < ck["cruiseMps"] <= 10.0, ck)
        self.assertEqual(ck["from"], "the tour's length (about 45 min of flight, 3-10 m/s)")

    def test_options_set_the_cruise_and_the_review_figure_follows_it(self):
        t = self.tour(self.job(mode="ride", options={"droneCruiseMps": 25},
                               review={"drone": {"usd": 3.0, "cruiseMps": 10.0}}))
        ck = t.drone_clock()
        self.assertEqual((ck["cruiseMps"], ck["accelMps2"], ck["fps"]), (25.0, 6.25, 60))
        t.rail_path = None
        t.pkg = lambda: {"rail": {"samples": [{"s": 0.0}, {"s": 180670.0}], "stops": []}}
        from engine.tourreview import drone_estimate
        self.assertEqual(t.drone_usd(), drone_estimate(180670.0, 0, "ride", 25.0)["usd"])
        t2 = self.tour(self.job(mode="ride", review={"drone": {"usd": 3.0, "cruiseMps": 10.0}}))
        t2.rail_path = None  # the review's 180 km route: its pace (10 m/s) is the one the review used
        t2.pkg = lambda: {"rail": {"samples": [{"s": 0.0}, {"s": 180670.0}], "stops": [{}] * 7}}
        self.assertEqual(t2.drone_usd(), 3.0, "the review's own figure when the speed is the one it used")
        t3 = self.tour(self.job(mode="ride", options={"droneCruiseMps": 20},
                                review={"drone": {"usd": 3.0, "cruiseMps": 10.0, "cruiseChoices": [
                                    {"cruiseMps": 10.0, "usd": 3.0}, {"cruiseMps": 20.0, "usd": 1.75}]}}))
        self.assertEqual(t3.drone_usd(), 1.75, "the figure the screen showed for the speed chosen")

    def test_the_upload_limit_counts_the_speed_films(self):
        t = self.tour(self.job(mode="ride", review={"drone": {"filmGb": 1.65, "speedFilmsGb": 1.55}}))
        self.assertEqual(t.upload_limit_gb(), round((1.65 + 1.55 + 0.5) * 1.2, 2))
        old = self.tour(self.job(mode="ride", review={"drone": {"filmGb": 1.65}}))  # reviewed before the speed films
        self.assertEqual(old.upload_limit_gb(), round((1.65 * 1.95 + 0.5) * 1.2, 2))

    def test_the_exports_run_in_order_under_the_cpu_lock(self):
        t = TG.Tour(self.job(approvals={"droneUsd": 1}), TG.Status(self.status))
        t.slug = lambda: "x"
        t.pkg = lambda: {"rail": {"samples": [{"s": 0.0}, {"s": 5000.0}], "stops": []}}
        ran = []

        def fake_run(cmd, **kw):
            ran.append(cmd[3:])
            return mock.Mock(returncode=0)
        with mock.patch.object(TG.subprocess, "run", side_effect=fake_run), \
                mock.patch("engine.locks.cpu") as cpu:
            self.assertEqual(t.chase_path(), "camera-msfs-chase-v2.bridge.json")
        self.assertEqual(ran[0], ["render", t.package, *DroneSteps.WALK])
        self.assertEqual(ran[-1][:4], ["render", t.package, "--export", "msfs-bridge"])
        self.assertEqual(ran[-1][4], "--expect-min")
        cpu.assert_called_once()


class NeedUsdAndRerunLines(Base):
    def test_clips_blocked_for_approval_carry_the_total_to_approve(self):
        t = Partial(self.job(approvals={"clipsUsd": 0.10}), TG.Status(self.status))
        t._clips, t.spent = 1, 0.05  # 1 of 3 made, $0.05 spent: 2 to go = $0.10, total $0.15
        t.run()
        clips = [x for x in self.lines() if x["key"] == "clips" and x["state"] == "blocked"][-1]
        self.assertEqual(clips["needUsd"], 0.15)

    def test_drone_blocked_for_approval_carries_its_flat_amount(self):
        self.tour().run()
        drone = [x for x in self.lines() if x["key"] == "drone" and x["state"] == "blocked"][-1]
        self.assertEqual(drone["needUsd"], 1.0)

    def test_a_block_that_is_not_about_money_has_no_need(self):
        t = Partial(self.job(approvals={"clipsUsd": 0.15}), TG.Status(self.status))
        t.run()  # the run comes back short: blocked, but not for approval
        clips = [x for x in self.lines() if x["key"] == "clips" and x["state"] == "blocked"][-1]
        self.assertNotIn("needUsd", clips)

    def test_a_rerun_reports_finished_stages_with_their_detail(self):
        self.tour(job=self.job(approvals={"clipsUsd": 1, "droneUsd": 1})).run()
        n = len(self.lines())
        self.tour(job=self.job(approvals={"clipsUsd": 1, "droneUsd": 1})).run()
        again = {x["key"]: x for x in self.lines()[n:] if x["key"] in TG.KEYS}
        self.assertEqual(again["streetview"]["state"], "done")
        self.assertTrue(again["streetview"]["detail"])
        self.assertEqual(again["package"]["state"], "done")
        self.assertEqual(again["package"]["progress"], 1.0)


if __name__ == "__main__":
    unittest.main()
