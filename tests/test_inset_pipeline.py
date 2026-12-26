"""The place labels and the dense Street View inset of every drone-led tour, with no one in the loop (2026-11-23):
the queue's arithmetic (engine/insetq.py: Tiles, then Dynamic above a 1,000 reserve, never Static), the review's
plan.inset, tourd's Place labels stage and queue at the one Go's finish, and the idle loop's capture runs,
republish and notes. A fake tourgen and fake commands; no network.

    .venv\\Scripts\\python -m unittest tests.test_inset_pipeline -v
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import insetq as Q  # noqa: E402
from engine import tourd as T  # noqa: E402
from tests.test_one_go import LED, Base, approval  # noqa: E402
from tests.test_tourd import FakeFirestore  # noqa: E402

SLUG = "a-to-b-req1"


def pools(dyn_left=2849, tiles_month=2388, tiles_today=421, static=1499):
    return {"dynamic": {"freeLeft": dyn_left, "freePanos": dyn_left},
            "tiles": {"freePanos": tiles_month, "freePanosToday": tiles_today},
            "static": {"freePanos": static}}


class Plan(unittest.TestCase):
    def test_la_is_two_days_of_tiles_and_dynamic_at_no_cost(self):
        p = Q.plan(56000, pools())
        self.assertEqual(p["panos"], 2408)                        # 43 a km
        self.assertEqual(p["pools"], [{"pool": "tiles", "panos": 559}, {"pool": "dynamic", "panos": 1849}])
        self.assertEqual((p["days"], p["nextMonth"], p["usd"]), (2, 0, 0))
        self.assertNotIn("static", json.dumps(p["pools"]))

    def test_kardamyli_fits_today(self):
        p = Q.plan(23800, pools())
        self.assertEqual(p["panos"], 1023)
        self.assertEqual(p["pools"], [{"pool": "tiles", "panos": 421}, {"pool": "dynamic", "panos": 602}])
        self.assertEqual(p["days"], 1)

    def test_what_the_month_cannot_take_waits(self):
        p = Q.plan(56000, pools(dyn_left=1200, tiles_month=500, tiles_today=421))
        self.assertEqual(p["pools"], [{"pool": "tiles", "panos": 500}, {"pool": "dynamic", "panos": 200}])
        self.assertEqual(p["nextMonth"], 2408 - 700)
        self.assertIn("1708 panoramas wait for next month", p["note"])

    def test_the_reserve_is_kept(self):
        self.assertEqual(Q.room(pools(dyn_left=900))["dynamic"], 0)
        self.assertEqual(Q.next_batch(pools(dyn_left=900, tiles_today=0)), 0)
        self.assertEqual(Q.next_batch(pools(dyn_left=1030, tiles_today=0)), 30)
        self.assertEqual(Q.next_batch(pools()), Q.RUN_MAX)            # Tiles first, a run at most RUN_MAX
        self.assertEqual(Q.next_batch(pools(tiles_today=20)), 20)
        self.assertEqual(Q.next_batch(pools(tiles_today=0)), Q.RUN_MAX)
        self.assertEqual(Q.RUN_MAX, 50)                               # 0.7 GB of raw views on C: at most

    def test_review_plan_carries_it_outside_the_totals(self):
        review = {"drone": {"usd": 5.47}, "streetview": [{"key": "stops", "newLoads": 89, "overUsd": 0}]}
        plan = T.review_plan(review, 0.01, Q.plan(56000, pools()))
        self.assertEqual(plan["inset"]["onlyWith"], ["stops"])
        self.assertEqual(plan["inset"]["usd"], 0)
        self.assertEqual(plan["totalUsd"], T.review_plan(review, 0.01)["totalUsd"])
        self.assertNotIn("inset", T.review_plan(review, 0.01))


class AfterRun(unittest.TestCase):
    E = {"request": "r", "slug": "s", "estPanos": 100, "state": "capturing", "panos": 0, "runs": []}

    def test_a_full_batch_goes_on(self):
        e = Q.after_run(self.E, {"panos": 50, "new": 50, "seconds": 100}, 50, room_now=150)
        self.assertEqual((e["state"], e["panos"]), ("capturing", 50))
        self.assertNotIn("waitUntil", e)

    def test_a_short_batch_completes(self):
        e = Q.after_run(self.E, {"panos": 98, "new": 48, "seconds": 90}, 50, room_now=150)
        self.assertEqual(e["state"], "complete")
        self.assertIn("completedAt", e)
        self.assertIsNone(Q.note_for(e))

    def test_exhausted_with_no_room_waits_for_tomorrow(self):
        e = Q.after_run(self.E, {"panos": 50, "new": 50, "exhausted": True}, 421, room_now=0)
        self.assertEqual(e["state"], "capturing")
        self.assertGreater(e["waitUntil"], Q.now_iso())

    def test_exhausted_with_room_goes_on_now(self):
        e = Q.after_run(self.E, {"panos": 40, "new": 40, "exhausted": True}, 421, room_now=150)  # a few Tiles misses
        self.assertNotIn("waitUntil", e)

    def test_two_empty_runs_with_room_complete_never_loop(self):
        e = Q.after_run(self.E, {"panos": 90, "new": 0, "exhausted": True}, 150, room_now=150)
        self.assertEqual(e["state"], "capturing")
        e = Q.after_run(e, {"panos": 90, "new": 0, "exhausted": True}, 150, room_now=150)
        self.assertEqual(e["state"], "complete")
        self.assertIn("no free pool", e["reason"])

    def test_an_error_waits_a_day(self):
        e = Q.after_run(self.E, {"error": "only 1.2 GB of RAM free"}, 421, room_now=421)
        self.assertEqual(e["state"], "capturing")
        self.assertIn("RAM", e["reason"])
        self.assertGreater(e["waitUntil"], Q.now_iso())

    def test_next_day_is_pacific_midnight(self):
        self.assertEqual(Q.next_day(datetime(2026, 11, 23, 20, 0, tzinfo=timezone.utc)), "2026-11-24T08:00:00Z")
        self.assertEqual(Q.next_day(datetime(2026, 11, 24, 5, 13, tzinfo=timezone.utc)), "2026-11-24T08:00:00Z")  # 00:13 EST
        self.assertEqual(Q.next_day(datetime(2026, 11, 24, 8, 0, tzinfo=timezone.utc)), "2026-11-25T08:00:00Z")
        self.assertEqual(Q.next_day(datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc)), "2026-07-02T07:00:00Z")    # PDT
        self.assertEqual(Q.next_day(datetime(2026, 11, 1, 6, 0, tzinfo=timezone.utc)), "2026-11-01T07:00:00Z")    # 23:00 PDT
        self.assertEqual(Q.next_day(datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)), "2026-11-02T08:00:00Z")   # PST again

    def test_queue_is_written_once_and_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            e = Q.queue(Path(tmp), "r1", "s1", "S", 56000)
            self.assertEqual((e["state"], e["estPanos"], e["km"]), ("queued", 2408, 56.0))
            Q.write(Path(tmp), "r1", {**e, "state": "held", "reason": "the manager"})
            self.assertEqual(Q.queue(Path(tmp), "r1", "s1", "S", 1000)["state"], "held")   # never overwritten
            self.assertIsNone(Q.pick(Path(tmp)))                                         # a hold is left alone
            self.assertIn("held", Q.line(Q.read(Path(tmp), "r1")))
            self.assertEqual(Q.note_for(Q.read(Path(tmp), "r1")), "street inset held: the manager")


def write_package(tmp, length=5600.0):
    d = Path(tmp) / "shared" / "data" / "packages" / f"{SLUG}-streetview"
    d.mkdir(parents=True, exist_ok=True)
    (d / "package.json").write_text(json.dumps({"rail": {"stats": {"lengthM": length}, "samples": [{"s": 0}, {"s": length}]},
                                                "panos": []}), encoding="utf-8")


class Pipeline(Base):
    def go_led(self, tmp, fs, places=None, **kw):
        write_package(tmp)
        from tests.test_one_go import ready_for_go
        ready_for_go(fs, tmp)
        fs.docs["tourRequests/req1"]["data"].update(options=LED, approval=approval(), **kw)
        r = self.mk(fs, tmp)
        calls = []
        r.places_fn = places or (lambda slug, req: calls.append(slug) or {"places": [{"id": "a"}, {"id": "b"}]})
        r.poll_once()
        d = fs.docs["tourRequests/req1"]["data"]
        return r, d, {s["key"]: s for s in d["stages"]}, calls

    def test_the_go_gathers_the_labels_and_queues_the_inset(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            r, d, st, calls = self.go_led(tmp, fs)
            self.assertEqual(d["status"], "waiting_for_flight")                   # the flight is not held up
            self.assertEqual((st["places"]["state"], st["places"]["detail"]), ("done", "2 places"))
            self.assertEqual(calls, [SLUG])
            amb = json.loads((Path(tmp) / "shared" / "data" / "ambient" / f"{SLUG}.json").read_text(encoding="utf-8"))
            self.assertEqual(len(amb["places"]), 2)
            e = Q.read(Path(tmp) / "work", "req1")
            self.assertEqual((e["state"], e["slug"], e["estPanos"]), ("queued", SLUG, 241))
            self.assertIn("street inset: 0 of about 241 panoramas, more daily", d["notes"])
            labels = [s["key"] for s in d["stages"]]
            self.assertEqual(labels.index("places"), labels.index("streetview") + 1)

    def test_labels_already_gathered_are_kept_and_a_failure_never_stops_the_tour(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            amb = Path(tmp) / "shared" / "data" / "ambient" / f"{SLUG}.json"
            amb.parent.mkdir(parents=True)
            amb.write_text(json.dumps({"places": [{"id": "x"}]}), encoding="utf-8")
            r, d, st, calls = self.go_led(tmp, fs)
            self.assertEqual(st["places"]["detail"], "1 places (already gathered)")
            self.assertEqual(calls, [])
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()

            def boom(slug, req):
                raise RuntimeError("Wikipedia down")
            r, d, st, _ = self.go_led(tmp, fs, places=boom)
            self.assertEqual(d["status"], "waiting_for_flight")
            self.assertEqual(st["places"]["state"], "skipped")
            self.assertIn("Wikipedia down", st["places"]["detail"])

    def test_a_street_tour_has_neither(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            r, d, st, calls = self.go_led(tmp, fs)
            # the same request as a full Street View tour without the drone
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            write_package(tmp)
            from tests.test_one_go import ready_for_go
            ready_for_go(fs, tmp)
            fs.docs["tourRequests/req1"]["data"].update(options={"streetview": "full", "drone": False, "clips": False},
                                                         approval=approval())
            r = self.mk(fs, tmp)
            r.places_fn = lambda slug, req: self.fail("no labels for a street tour")
            r.poll_once()
            d = fs.docs["tourRequests/req1"]["data"]
            st = {s["key"]: s for s in d["stages"]}
            self.assertEqual((st["places"]["state"], st["places"]["detail"]), ("skipped", "only for a drone-led tour"))
            self.assertIsNone(Q.read(Path(tmp) / "work", "req1"))


def cmd(result=None, code=0):
    body = json.dumps(result) if result is not None else ""
    return [sys.executable, "-c", f"import sys; print({body!r}); sys.exit({code})"]


class Drainer(unittest.TestCase):
    def mk(self, tmp, fs, results, busy=False, free=4.0, pool=None, disk=40.0):
        r = T.Runner(fs, work=Path(tmp) / "work", shared=Path(tmp) / "shared", host="pc-test",
                     tourgen_root=Path(tmp) / "none", scan_fn=lambda jf: [])
        r.pools_fn = lambda: pool or pools()
        r.free_gb_fn = lambda: free
        r.disk_free_fn = lambda: disk
        r.cpu_busy_fn = lambda: busy
        r.INSET_TRY_S = 0.0
        seen = []

        def argv(kind, e, arg):
            seen.append((kind, arg))
            return cmd(*results.pop(0))
        r.inset_cmd_fn = argv
        return r, seen

    def wait(self, r):
        import time
        for _ in range(200):
            if not r.inset_job:
                return
            if r.inset_job["proc"].poll() is not None:
                r.inset_tick()
                return
            time.sleep(0.05)
        self.fail("the inset run did not end")

    def doc(self, fs, status="waiting_for_flight", notes=()):
        fs.put("tourRequests/req1", {"status": status, "notes": list(notes)})
        fs.put(f"tours/{SLUG}", {"notes": []})

    def test_runs_capture_then_completes_then_republishes_and_clears_the_note(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            self.doc(fs, notes=["street inset: 0 of about 2408 panoramas, more daily", "other"])
            work = Path(tmp) / "work"
            Q.queue(work, "req1", SLUG, "A to B", 56000)
            r, seen = self.mk(tmp, fs, [({"panos": 50, "new": 50, "seconds": 950.0, "exhausted": False},),
                                        ({"panos": 80, "new": 30, "seconds": 570.0, "exhausted": False},),
                                        (None, 0), (None, 0)])
            # an amb file makes the republish do the labels' view too
            amb = Path(tmp) / "shared" / "data" / "ambient" / f"{SLUG}.json"
            amb.parent.mkdir(parents=True)
            amb.write_text("{}", encoding="utf-8")
            r.inset_tick()
            self.assertEqual(seen, [("capture", 50)])
            self.assertEqual(Q.read(work, "req1")["state"], "capturing")
            self.wait(r)
            e = Q.read(work, "req1")
            self.assertEqual((e["state"], e["panos"]), ("capturing", 50))
            self.assertIn("street inset: 50 of about 2408 panoramas, more daily", fs.docs["tourRequests/req1"]["data"]["notes"])
            self.assertIn("other", fs.docs["tourRequests/req1"]["data"]["notes"])
            r.inset_tick()
            self.wait(r)
            self.assertEqual(Q.read(work, "req1")["state"], "complete")
            self.assertEqual(fs.docs["tourRequests/req1"]["data"]["notes"], ["other"])
            r.inset_tick()                                    # the tour is not in the library yet: no republish
            self.assertIsNone(r.inset_job)
            fs.docs["tourRequests/req1"]["data"]["status"] = "done"
            r.inset_tick()
            self.assertEqual(seen[-1], ("republish", "--inset"))
            self.wait(r)
            self.assertEqual(seen[-1], ("republish", "--ambient"))   # then the labels' view on the new inset
            self.wait(r)
            e = Q.read(work, "req1")
            self.assertEqual(e["state"], "republished")
            self.assertEqual(fs.docs[f"tours/{SLUG}"]["data"]["notes"], ["other"])
            self.assertIn("--- ", (work / "insets" / "req1.log").read_text(encoding="utf-8"))   # each run's output kept

    def test_waits_for_the_lock_ram_and_room(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            self.doc(fs)
            work = Path(tmp) / "work"
            Q.queue(work, "req1", SLUG, "A to B", 5600)
            r, seen = self.mk(tmp, fs, [], free=1.5)
            r.inset_tick()
            self.assertEqual(seen, [])                                   # under the 2 GB headless floor
            r, seen = self.mk(tmp, fs, [], disk=16.9)
            with mock.patch.object(T, "log") as said:
                r.inset_tick()
                r.inset_tick()
            self.assertEqual(seen, [])                                   # under 17 GB free on the data drive
            self.assertEqual(said.call_count, 1)                         # said once, not every try
            self.assertIn("16.9 GB free on the data drive", said.call_args[0][0])
            self.assertEqual(Q.read(work, "req1").get("waitUntil"), None)   # tried again on the next tick, not tomorrow
            r.disk_free_fn = lambda: 17.0
            r.inset_cmd_fn = lambda kind, e, arg: (seen.append((kind, arg)), cmd({"panos": 50, "new": 50, "seconds": 1.0}))[1]
            r.inset_tick()
            self.assertEqual(seen, [("capture", 50)])                    # 17 GB is enough
            self.wait(r)
            Q.write(work, "req1", {**Q.read(work, "req1"), "state": "queued", "waitUntil": None})
            r, seen = self.mk(tmp, fs, [], pool=pools(dyn_left=900, tiles_today=0))
            r.inset_tick()
            self.assertEqual(seen, [])
            self.assertGreater(Q.read(work, "req1")["waitUntil"], Q.now_iso())   # no room: tomorrow
            Q.write(work, "req1", {**Q.read(work, "req1"), "waitUntil": None})
            r, seen = self.mk(tmp, fs, [], busy=True)                     # a package or an export has the CPU
            r.inset_tick()
            self.assertEqual(seen, [])
            self.assertTrue(T.cpu_busy() in (True, False))

    def test_a_gap_after_every_run_lets_the_lock_waiters_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            self.doc(fs)
            work = Path(tmp) / "work"
            Q.queue(work, "req1", SLUG, "A to B", 56000)
            r, seen = self.mk(tmp, fs, [({"panos": 50, "new": 50, "seconds": 950.0},),
                                        ({"panos": 100, "new": 50, "seconds": 950.0},)])
            now = [1000.0]
            r.clock = lambda: now[0]
            r.INSET_TRY_S = 120.0
            r.inset_tick()
            self.assertEqual(len(seen), 1)
            self.wait(r)                                   # the run ends and is read back
            r.inset_tick()
            self.assertEqual(len(seen), 1)                 # not straight away: a waiter on cpu.lock goes first
            now[0] += 121
            r.inset_tick()
            self.assertEqual(len(seen), 2)
            self.wait(r)

    def test_a_failed_run_waits_a_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            self.doc(fs)
            work = Path(tmp) / "work"
            Q.queue(work, "req1", SLUG, "A to B", 5600)
            r, seen = self.mk(tmp, fs, [(None, 1)])
            r.inset_tick()
            self.wait(r)
            e = Q.read(work, "req1")
            self.assertIn("without a result", e["reason"])
            self.assertGreater(e["waitUntil"], Q.now_iso())


class Capture(unittest.TestCase):
    """engine/insetcapture.py's pool rule and package.spread_order, on fakes."""

    def fake_sp(self):
        import types

        class PoolClosed(RuntimeError):
            pass
        sp = types.SimpleNamespace(ORDER=("dynamic", "tiles", "static"), PoolClosed=PoolClosed, calls=[])
        sp.allowance = lambda: {"dynamic": {"freeLeft": 2849, "freePanos": 2849}, "tiles": {"freePanos": 2388},
                                "static": {"freePanos": 1499}}
        sp.fetch_tiles = lambda *a, **k: "tiles"
        sp.fetch_static = lambda *a, **k: "static"

        def fetch_into(cands, pool, *a, **kw):
            sp.calls.append((pool, kw.get("fetch")))
            return [], []
        sp.fetch_into = fetch_into
        return sp

    def test_tiles_then_dynamic_over_the_reserve_never_static(self):
        from engine import insetcapture as IC
        sp = self.fake_sp()
        IC.inset_pools(sp, 1000)
        self.assertEqual(sp.ORDER[:2], ("tiles", "dynamic"))
        a = sp.allowance()
        self.assertEqual((a["dynamic"]["freePanos"], a["static"]["freePanos"]), (1849, 0))
        with self.assertRaises(sp.PoolClosed):
            sp.fetch_static()
        sp.fetch_into([], "tiles")
        pool, fetch = sp.calls[-1]
        with self.assertRaises(sp.PoolClosed):
            fetch["static"]()                                    # the Tiles' fallback to Static is refused too

    def test_ram_checked_again_once_the_lock_is_ours(self):
        """3.0 GB free at the start, 0.9 GB once the lock comes (LA, 2026-11-23): no capture, an error, the lock
        given back."""
        import contextlib
        import io
        import os
        from unittest import mock
        from engine import insetcapture as IC, locks, package as PK
        held = []

        @contextlib.contextmanager
        def cpu(owner, purpose, **kw):
            held.append("in")
            try:
                yield
            finally:
                held.append("out")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "rails").mkdir()
            (root / "rails" / f"{SLUG}.json").write_text(json.dumps({"metricCrs": "EPSG:32611"}), encoding="utf-8")
            ram = iter([3.0, 0.9, 0.9])
            build = mock.Mock()
            out = io.StringIO()
            with mock.patch.object(IC, "free_gb", lambda: next(ram)), mock.patch.object(IC, "below_normal", lambda: None), \
                    mock.patch.object(IC, "inset_pools", lambda *a: None), mock.patch.object(IC, "retried_meta", lambda *a: None), \
                    mock.patch.object(locks, "cpu", cpu), mock.patch.object(PK, "ROOT", root), \
                    mock.patch.object(PK, "PACKAGES", root / "packages"), mock.patch.object(PK, "build_streetview", build), \
                    mock.patch.dict(os.environ), contextlib.redirect_stdout(out):
                rc = IC.main([SLUG, "--batch", "50"])
        last = json.loads(out.getvalue().strip().splitlines()[-1])
        self.assertEqual(rc, 3)
        build.assert_not_called()
        self.assertEqual(held, ["in", "out"])
        self.assertIn("once the lock was ours", last["error"])
        self.assertEqual(last["new"], 0)

    def test_coarse_to_fine(self):
        from engine.package import spread_order
        cands = [{"panoId": f"p{i}"} for i in range(10)]
        got = [c["panoId"] for c in spread_order(cands, cands[1:])]
        self.assertEqual(got, ["p4", "p8", "p2", "p6", "p1", "p3", "p5", "p7", "p9"])

    def test_sparql_is_tried_again_on_a_server_error(self):
        import requests
        from unittest import mock
        from engine import ambient as A
        resp = mock.Mock(status_code=502)
        calls, waits = [], []

        def get_json(*a, **k):
            calls.append(1)
            if len(calls) < 3:
                raise requests.HTTPError("502", response=resp)
            return {"results": {"bindings": []}}
        with mock.patch.object(A.TS, "_get_json", get_json):
            self.assertEqual(A.sparql_retried("q", sleep=waits.append), {"results": {"bindings": []}})
        self.assertEqual((len(calls), waits), (3, [10, 30]))
        bad = mock.Mock(status_code=400)
        with mock.patch.object(A.TS, "_get_json", mock.Mock(side_effect=requests.HTTPError("400", response=bad))):
            with self.assertRaises(requests.HTTPError):
                A.sparql_retried("q", sleep=waits.append)        # a bad query is not asked again


if __name__ == "__main__":
    unittest.main()
