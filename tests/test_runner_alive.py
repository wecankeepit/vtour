"""tourd keeps polling through Firestore or Google-login outages, backing off (2026-11-20: "Authentication backend
unavailable"), and leaves data/tourd/heartbeat.json so a stopped runner can be dated. No network.

    .venv\\Scripts\\python -m unittest tests.test_runner_alive -v
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import tourd as T  # noqa: E402


class Stop(BaseException):  # not an Exception: the loop must not swallow it
    pass


class Alive(unittest.TestCase):
    def test_backoff(self):
        self.assertEqual([T.poll_backoff(n) for n in (1, 2, 3, 4, 5, 6, 7, 20)], [10, 20, 40, 80, 160, 300, 300, 300])

    def test_heartbeat_file_even_when_firestore_fails(self):
        from tests.test_tourd import FakeFirestore, runner
        with tempfile.TemporaryDirectory() as tmp:
            hb = FakeFirestore()
            hb.patch = mock.Mock(side_effect=RuntimeError("Firestore PATCH 503: Authentication backend unavailable"))
            r = runner(FakeFirestore(), tmp, hb_fs=hb)
            with mock.patch("engine.tourroute.port_open", return_value=False):
                with self.assertRaises(RuntimeError):
                    r.heartbeat()
            d = json.loads((Path(tmp) / "work" / "heartbeat.json").read_text(encoding="utf-8"))
            self.assertEqual(d["beats"], 1)
            self.assertIn("at", d)
            self.assertEqual(d["pollFailures"], 0)

    def test_loop_keeps_polling_and_backs_off(self):
        from tests.test_tourd import FakeFirestore, runner
        with tempfile.TemporaryDirectory() as tmp:
            r = runner(FakeFirestore(), tmp)
            r.start_heartbeat = lambda *a, **k: mock.Mock()
            r.reconcile = lambda: 0
            calls, sleeps, said = [], [], []

            def poll(slow=False):
                calls.append(1)
                if len(calls) <= 4:
                    raise RuntimeError("Firestore POST 503: Authentication backend unavailable")
                if len(calls) >= 6:
                    raise Stop()
            r.poll_once = poll

            def sleep(s):
                sleeps.append(s)
            with mock.patch.object(T.time, "sleep", side_effect=sleep), mock.patch.object(T, "log", side_effect=said.append):
                with self.assertRaises(Stop):
                    r.loop(poll_s=2.0)
            backoffs = [s for s in sleeps if s >= 10]
            self.assertEqual(backoffs[:4], [10.0, 20.0, 40.0, 80.0])
            self.assertEqual(sum(1 for m in said if m.startswith("poll failed")), 3)   # 1st, 2nd, 3rd; not the 4th
            self.assertIn("poll failed (1 in a row; next try in 10 s): RuntimeError", said[1])
            self.assertIn("polling again after 4 failure(s) in a row", said)
            self.assertEqual(r.poll_failures, 0)


if __name__ == "__main__":
    unittest.main()
