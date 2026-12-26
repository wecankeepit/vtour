"""engine/wan_fast_replicate.py against a fake Replicate client (no network, no spend):
python -m unittest tests.test_wan_fast_replicate

Transient create failures are retried and never double-created, a refusal stops all starts, a step that keeps
failing is skipped while the rest go on, the ledger cap stays exact, JSON writes are atomic and reads tolerate
a torn file, and one runner holds a steps root at a time."""
import itertools
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
from replicate.exceptions import ReplicateError

from engine import wan_fast_replicate as WF

VERSION = "v-test"
_ids = itertools.count(1)


class Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class FakePred:
    def __init__(self, inp):
        self.id = f"pred{next(_ids)}"
        self.version = VERSION
        self.input = inp
        self.status = "succeeded"
        self.output = "https://example.invalid/out.mp4"
        self.metrics = {"predict_time": 24.0}
        self.error = None

    def reload(self):
        pass


class FakeClient:
    """create_script: one entry per create call, an exception to raise or "ok"; reached: the indexes of
    raising calls whose prediction was created anyway (Replicate made it, the answer was lost)."""

    def __init__(self, create_script=(), reached=(), list_fails=False):
        self.script = list(create_script)
        self.reached = set(reached)
        self.list_fails = list_fails
        self.created, self.made, self.deleted, self.uploads = 0, [], [], 0
        client = self

        class Files:
            def create(self, path):
                client.uploads += 1
                n = client.uploads
                return Obj(id=f"up{n}", urls={"get": f"https://files.invalid/{n}"})

            def delete(self, fid):
                client.deleted.append(fid)

        class Preds:
            def create(self, version, input):
                k = client.created
                client.created += 1
                todo = client.script[k] if k < len(client.script) else "ok"
                if todo == "ok" or k in client.reached:
                    p = FakePred(input)
                    client.made.append(p)
                if todo != "ok":
                    raise todo
                return p

            def list(self, cursor=None):
                if client.list_fails:
                    raise ReplicateError(status=503, detail="list down")
                return Obj(results=list(reversed(client.made)), next=None)

            def get(self, pid):
                return next(p for p in client.made if p.id == pid)

        class Models:
            def get(self, name):
                return Obj(latest_version=Obj(id=VERSION))

        self.files, self.predictions, self.models = Files(), Preds(), Models()


def e500():
    return ReplicateError(status=500, detail="An unexpected error ocurred")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.old = (WF.G19, WF.STEPS, WF.LEDGER)
        WF.configure(self.root)
        WF._stop.clear()
        WF._inflight.clear()
        self.sleeps = []
        self.p = [mock.patch.object(WF.time, "sleep", side_effect=lambda s: self.sleeps.append(s)),
                  mock.patch.object(WF, "split", side_effect=self.fake_split),
                  mock.patch.object(WF.urllib.request, "urlopen", side_effect=self.fake_urlopen),
                  mock.patch.object(WF, "log")]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in self.p:
            p.stop()
        WF.G19, WF.STEPS, WF.LEDGER = self.old
        self.tmp.cleanup()

    def fake_split(self, key):
        o = WF.STEPS / key / "out"
        o.mkdir(exist_ok=True)
        (o / f"{WF.N - 1:03d}.png").write_bytes(b"png")

    def fake_urlopen(self, url, timeout=0):
        r = mock.MagicMock()
        r.__enter__.return_value.read.return_value = b"mp4"
        return r

    def step(self, key):
        d = WF.STEPS / key
        d.mkdir(parents=True)
        for e in "AB":
            cv2.imwrite(str(d / f"{e}.png"), np.zeros((WF.H, WF.W, 3), np.uint8))
        (d / "request.json").write_text(json.dumps({"input": {"prompt": "street", **WF.FIXED}}))
        return key


class CreateRetries(Base):
    def test_a_500_is_retried_with_backoff(self):
        c = FakeClient([e500(), e500()])
        r = WF.run_one(c, VERSION, self.step("000"), budget=1.0)
        self.assertEqual(r, "succeeded")
        self.assertEqual(c.created, 3)
        self.assertEqual(self.sleeps[:2], [5, 15])
        self.assertFalse(WF._stop.is_set())
        self.assertEqual(len(WF.ledger()["runs"]), 1)

    def test_a_create_that_reached_replicate_is_adopted_not_made_twice(self):
        c = FakeClient([e500()], reached={0})
        r = WF.run_one(c, VERSION, self.step("000"), budget=1.0)
        self.assertEqual(r, "succeeded")
        self.assertEqual((c.created, len(c.made)), (1, 1))  # no second create
        led = WF.ledger()
        self.assertEqual([x["id"] for x in led["runs"]], [c.made[0].id])
        self.assertEqual(led["usd"], 0.05)

    def test_a_step_that_keeps_failing_is_skipped_and_the_others_go_on(self):
        c = FakeClient([e500(), e500(), e500()])  # the first step's three creates; the second step's is fine
        res = WF._run([self.step("000"), self.step("001")], 1.0, 1, c=c)
        self.assertEqual(res, {"failed": ["000"], "succeeded": ["001"]})
        self.assertFalse(WF._stop.is_set())
        rec = json.loads((WF.STEPS / "000" / "run.json").read_text())
        self.assertEqual(rec["status"], "failed")
        self.assertEqual(len(c.deleted), 4)  # both steps' uploads deleted
        self.assertEqual(len(WF.ledger()["runs"]), 1)

    def test_connection_errors_and_429_are_transient(self):
        self.assertTrue(WF.transient(ConnectionError("reset")))
        self.assertTrue(WF.transient(TimeoutError()))
        self.assertTrue(WF.transient(ReplicateError(status=429)))
        self.assertTrue(WF.transient(ReplicateError(status=503)))
        import httpx
        self.assertTrue(WF.transient(httpx.ReadTimeout("slow")))
        for s in (400, 401, 402, 403, 404, 422):
            self.assertFalse(WF.transient(ReplicateError(status=s)), s)

    def test_a_refusal_stops_every_start(self):
        c = FakeClient([ReplicateError(status=402, detail="Insufficient credit")])
        res = WF._run([self.step("000"), self.step("001")], 1.0, 1, c=c)
        self.assertEqual(res["refused"], ["000"])
        self.assertEqual(res["stopped"], ["001"])
        self.assertEqual(c.created, 1)
        self.assertEqual(WF.ledger()["runs"], [])

    def test_when_the_lookup_fails_it_does_not_create_again(self):
        c = FakeClient([e500()], list_fails=True)
        r = WF.run_one(c, VERSION, self.step("000"), budget=1.0)
        self.assertEqual(r, "failed")
        self.assertEqual(c.created, 1)
        self.assertFalse(WF._stop.is_set())

    def test_the_cap_stays_exact(self):
        c = FakeClient()
        res = WF._run([self.step("000"), self.step("001"), self.step("002")], 0.10, 1, c=c)
        self.assertEqual(res["succeeded"], ["000", "001"])
        self.assertEqual(res["budget"], ["002"])
        self.assertEqual(WF.ledger()["usd"], 0.1)

    def test_next_run_starts_again_after_a_refusal(self):
        WF._stop.set()
        res = WF._run([self.step("000")], 1.0, 1, c=FakeClient())
        self.assertEqual(res, {"succeeded": ["000"]})


class AtomicJson(Base):
    def test_readers_never_see_a_torn_ledger(self):
        """The promise: a reader never raises because a write is in progress (it waits up to READ_WAIT_S) and never
        sees part of a file. The writer here rewrites the ledger every 5 ms, thousands of times more often than the
        runner does (one booking per finished clip, about every 24 s with 4 in flight), and two readers spin."""
        f = self.root / "ledger.json"
        WF.write_json(f, {"runs": [], "usd": 0.0})
        errors, stop, reads = [], threading.Event(), []

        def write():
            try:
                for k in range(60):
                    WF.write_json(f, {"runs": [{"step": f"{j:03d}", "id": f"p{j}", "usd": 0.05} for j in range(k % 40)],
                                      "usd": round(0.05 * (k % 40), 2)})
                    time.sleep(0.005)
            except Exception as e:  # noqa: BLE001  a writer that gave up is a failure too, never a hang
                errors.append(e)
            finally:
                stop.set()

        def read():
            while not stop.is_set():
                try:
                    led = WF.read_json(f)
                    reads.append(led["usd"] == round(0.05 * len(led["runs"]), 2))  # a whole ledger, never part of one
                except Exception as e:  # noqa: BLE001
                    errors.append(e)
        # Real waits (time.sleep is not patched here): the retries are what keeps both sides whole on Windows.
        self.p[0].stop()
        try:
            ts = [threading.Thread(target=write), threading.Thread(target=read), threading.Thread(target=read)]
            for t in ts:
                t.start()
            for t in ts:
                t.join(timeout=60)
        finally:
            self.p[0].start()
        self.assertFalse(any(t.is_alive() for t in ts), "the race test hung")
        self.assertEqual(errors, [])
        self.assertTrue(reads and all(reads))
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_a_reader_waits_out_a_long_lock(self):
        f = self.root / "ledger.json"
        n = [0]

        def locked(*a, **k):
            n[0] += 1
            if n[0] <= 30:  # 30 refusals in a row: far longer than a replace takes, still well inside READ_WAIT_S
                raise PermissionError(13, "in use")
            return '{"runs": [], "usd": 0.0}'
        with mock.patch.object(Path, "read_text", side_effect=locked):
            self.assertEqual(WF.read_json(f), {"runs": [], "usd": 0.0})
        self.assertEqual(n[0], 31)

    def test_a_reader_raises_only_after_its_wait(self):
        f = self.root / "ledger.json"
        clock = [0.0]

        def tick():
            clock[0] += 0.25
            return clock[0]
        with mock.patch.object(Path, "read_text", side_effect=PermissionError(13, "in use")),                 mock.patch.object(WF.time, "monotonic", side_effect=tick):
            with self.assertRaises(PermissionError):
                WF.read_json(f)
        self.assertGreaterEqual(clock[0], WF.READ_WAIT_S)

    def test_a_writer_that_gives_up_leaves_no_temp_file(self):
        f = self.root / "steps.json"
        clock = [0.0]

        def tick():
            clock[0] += 1.0
            return clock[0]
        with mock.patch.object(WF.os, "replace", side_effect=PermissionError(13, "in use")),                 mock.patch.object(WF.time, "monotonic", side_effect=tick):
            with self.assertRaises(PermissionError):
                WF.write_json(f, {"ok": 1})
        self.assertGreaterEqual(clock[0], WF.WRITE_WAIT_S)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_replace_is_retried_while_windows_holds_the_file(self):
        f = self.root / "steps.json"
        real = os.replace
        calls = []

        def flaky(a, b):
            calls.append(1)
            if len(calls) < 3:
                raise PermissionError(13, "in use")
            return real(a, b)
        with mock.patch.object(WF.os, "replace", side_effect=flaky):
            WF.write_json(f, {"ok": 1})
        self.assertEqual(json.loads(f.read_text()), {"ok": 1})
        self.assertEqual(len(calls), 3)

    def test_a_torn_read_is_retried_once(self):
        f = self.root / "ledger.json"
        f.write_text('{"runs": [], "usd": 0.0}')
        reads = iter(['{"runs": [], "usd": 0.0}\n  "x"', '{"runs": [], "usd": 0.0}'])
        with mock.patch.object(Path, "read_text", side_effect=lambda *a, **k: next(reads)):
            self.assertEqual(WF.read_json(f), {"runs": [], "usd": 0.0})

    def test_book_dedups_by_prediction_id(self):
        p = FakePred({})
        WF.book("000", p)
        WF.book("000", p)
        self.assertEqual(len(WF.ledger()["runs"]), 1)

    def test_a_torn_run_json_does_not_stop_the_step(self):
        key = self.step("000")
        (WF.STEPS / key / "run.json").write_text('{"id": "x"}\n  "status": "succeeded"}')
        with mock.patch.object(WF, "READ_WAIT_S", 0.2):  # a torn file stays torn: no need to wait the full 3 s here
            self.assertEqual(WF.run_one(FakeClient(), VERSION, key, budget=1.0), "succeeded")


class Cancel(Base):
    """Cancel: the runner writes cancel into the job file, then stops tourgen's process tree. Between predictions the
    runner reads it and creates no further one; a kill between a create and its record is recovered, not re-bought."""

    def test_cancel_after_step_k_creates_no_more(self):
        c = FakeClient()
        keys = [self.step(f"{i:03d}") for i in range(5)]
        with mock.patch.object(WF, "client", return_value=c):
            res = WF.run(keys, 1.0, 1, cancelled_fn=lambda: c.created >= 2)
        self.assertEqual(c.created, 2)  # no prediction 3
        self.assertEqual(res["succeeded"], ["000", "001"])
        self.assertEqual(res.get("cancelled"), ["002"])
        self.assertEqual(res.get("stopped"), ["003", "004"])
        for k in ("000", "001"):  # complete through k
            rec = json.loads((WF.STEPS / k / "run.json").read_text())
            self.assertEqual(rec["status"], "succeeded")
            self.assertTrue(rec["id"])
        for k in ("002", "003", "004"):
            self.assertFalse((WF.STEPS / k / "run.json").exists())
        self.assertEqual(len(WF.ledger()["runs"]), 2)
        self.assertEqual(len(c.deleted), 4)  # the two finished steps' uploads; none made for step 3

    def test_a_kill_between_create_and_its_record_is_adopted_not_rebought(self):
        key = self.step("000")
        c = FakeClient()
        real = c.predictions.create

        def create_then_killed(version, input):
            real(version=version, input=input)  # Replicate made it ...
            raise SystemExit("killed")          # ... and the process died before the record
        c.predictions.create = create_then_killed
        with self.assertRaises(SystemExit):
            WF.run_one(c, VERSION, key, budget=1.0)
        rec = json.loads((WF.STEPS / key / "run.json").read_text())
        self.assertEqual(rec["status"], "creating")
        self.assertEqual(c.created, 1)
        c.predictions.create = real
        WF._inflight.clear()
        self.assertEqual(WF.run_one(c, VERSION, key, budget=1.0), "succeeded")
        self.assertEqual(c.created, 1)  # found by its upload, never created again
        self.assertEqual(len(WF.ledger()["runs"]), 1)
        self.assertTrue(json.loads((WF.STEPS / key / "run.json").read_text())["adopted"])

    def test_a_create_that_never_reached_replicate_starts_afresh(self):
        key = self.step("000")
        (WF.STEPS / key / "run.json").write_text(json.dumps(
            {"step": key, "status": "creating", "image": "https://files.invalid/old", "uploads": ["old1", "old2"]}))
        c = FakeClient()
        self.assertEqual(WF.run_one(c, VERSION, key, budget=1.0), "succeeded")
        self.assertEqual(c.created, 1)
        self.assertIn("old1", c.deleted)  # the stale uploads are deleted

    def test_an_unreadable_cancel_answer_is_not_a_cancel(self):
        c = FakeClient()

        def broken():
            raise OSError("job file locked")
        with mock.patch.object(WF, "client", return_value=c):
            res = WF.run([self.step("000")], 1.0, 1, cancelled_fn=broken)
        self.assertEqual(res, {"succeeded": ["000"]})


class RunLock(Base):
    def test_one_runner_per_root(self):
        f = WF.run_lock("first")
        self.assertTrue(f.exists())
        f.write_text(json.dumps({"owner": "other tourgen", "pid": 4242, "started": "t"}))
        with mock.patch("engine.locks._alive", return_value=True):
            with self.assertRaises(WF.Busy):
                WF.run_lock("second")
        with mock.patch("engine.locks._alive", return_value=False):  # stale: its process is gone
            WF.run_lock("second")
        self.assertEqual(json.loads(f.read_text())["owner"], "second")

    def test_run_releases_the_lock(self):
        with mock.patch.object(WF, "client", return_value=FakeClient()):
            WF.run([self.step("000")], 1.0, 1)
        self.assertFalse((self.root / "run.lock").exists())


if __name__ == "__main__":
    unittest.main()
