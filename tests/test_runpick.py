"""engine/runpick.py on synthetic routes: parallel runs, a corner, a gap in the better run.

    .venv\\Scripts\\python -m unittest tests.test_runpick -v
"""
from __future__ import annotations

import math
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import runpick as R  # noqa: E402


def straight(length=200.0):
    return R.RouteFrame(np.array([[0.0, 0.0], [0.0, length]]))  # north along +y


def cand(frame, cid, x, y, month="2026-08", run=None, links=(), captured=True, fixed=False):
    s, off, _ = frame.place(x, y)
    return R.Cand(id=cid, s=s, off=off, x=x, y=y, month=month, run=run, links=set(links), captured=captured, fixed=fixed)


def run_along(frame, prefix, pts, month, captured=True):
    """A linked run through pts [(x, y)]."""
    ids = [f"{prefix}{i}" for i in range(len(pts))]
    out = []
    for i, (x, y) in enumerate(pts):
        links = {ids[j] for j in (i - 1, i + 1) if 0 <= j < len(ids)}
        out.append(cand(frame, ids[i], x, y, month, links=links, captured=captured))
    R.link_runs(out)
    return out


def nearest_rule(cands, frame, length, step=10.0):
    """The package's rule, roughly: at every step along the route, the candidate nearest that point."""
    picks = []
    for k in range(int(min(length, frame.line.length) // step) + 1):
        q = frame.line.interpolate(k * step)
        c = min(cands, key=lambda c: math.hypot(c.x - q.x, c.y - q.y))
        if not picks or picks[-1].id != c.id:
            picks.append(c)
    return sorted({c.id: c for c in picks}.values(), key=lambda c: c.s)


class ParallelRuns(unittest.TestCase):
    def setUp(self):
        self.f = straight(200)
        # Two runs 10 m apart either side of the walking line, with a metre of wobble each: the
        # nearest-pano rule flips between them.
        a = run_along(self.f, "a", [(5 + math.sin(i * 1.7), 10.0 * i) for i in range(21)], "2026-08")
        b = run_along(self.f, "b", [(-5 + math.cos(i * 1.3), 10.0 * i + 2) for i in range(20)], "2019-07")
        self.cands = a + b

    def test_nearest_rule_weaves(self):
        old = nearest_rule(self.cands, self.f, 200)
        m = R.measures(old, self.f)
        self.assertGreater(m["runChanges"], 5)
        self.assertGreater(m["lateralOver4m"], 3)

    def test_runs_rule_stays_on_one(self):
        new = R.select(self.cands, self.f)
        m = R.measures(new, self.f)
        self.assertEqual(m["runChanges"], 0)
        self.assertEqual(m["lateralOver2m"], 0)
        self.assertEqual(m["dateChanges"], 0)
        self.assertLessEqual(m["maxSGapM"], 12.5)
        self.assertEqual({c.id[0] for c in new}, {"a"})  # the newer of two equal runs (it is nearer the ends)

    def test_close_picks_are_one_place(self):
        extra = cand(self.f, "dup", 5.2, 31.0, "2026-08", links={"a3"})
        new = R.select(self.cands + [extra], self.f)
        s = [c.s for c in new]
        self.assertTrue(all(b - a >= R.MIN_STEP_M for a, b in zip(s, s[1:])))


class Corner(unittest.TestCase):
    def test_no_hop_onto_the_cross_street(self):
        # Route east 100 m, then north 100 m. Run A follows it 2 m to the left; run C is the cross
        # street's own drive, continuing east past the corner and crossing the route there.
        f = R.RouteFrame(np.array([[0.0, 0.0], [100.0, 0.0], [100.0, 100.0]]))
        pts = [(x, 2.0) for x in range(0, 100, 10)] + [(98.0, y) for y in range(10, 101, 10)]
        a = run_along(f, "a", pts, "2026-08")
        c = run_along(f, "c", [(x, -1.0) for x in range(60, 160, 10)], "2007-10")
        new = R.select(a + c, f)
        m = R.measures(new, f)
        self.assertEqual({p.id[0] for p in new}, {"a"})
        self.assertEqual(m["runChanges"], 0)
        old = nearest_rule(a + c, f, 200)
        self.assertGreater(R.measures(old, f)["runChanges"], 0)


class GapInTheBetterRun(unittest.TestCase):
    def test_gap_is_filled_and_not_hopped_back_and_forth(self):
        f = straight(200)
        a = run_along(f, "a", [(1.0, 10.0 * i) for i in range(21) if not 8 <= i <= 13], "2026-08")
        b = run_along(f, "b", [(-6.0, 10.0 * i + 3) for i in range(20)], "2019-07")
        new = R.select(a + b, f)
        m = R.measures(new, f)
        self.assertLessEqual(m["maxSGapM"], 20.0)       # the 70 m hole in run A is filled
        self.assertLessEqual(m["runChanges"], 2)        # at most: onto B and back, once
        old = nearest_rule(a + b, f, 200)
        self.assertGreaterEqual(R.measures(old, f)["runChanges"], m["runChanges"])

    def test_short_gap_is_bridged_on_the_same_run(self):
        f = straight(200)
        a = run_along(f, "a", [(1.0, 10.0 * i) for i in range(21) if i != 9], "2026-08")  # one pano missing: a 20 m step
        b = run_along(f, "b", [(-6.0, 10.0 * i + 3) for i in range(20)], "2019-07")
        new = R.select(a + b, f)
        self.assertEqual({p.id[0] for p in new}, {"a"})


class Rules(unittest.TestCase):
    def test_fixed_pick_is_kept(self):
        f = straight(200)
        a = run_along(f, "a", [(4.0, 10.0 * i) for i in range(21)], "2026-08")
        dwell = cand(f, "dwell", -7.0, 101.0, "2019-07", fixed=True)
        new = R.select(a + [dwell], f)
        self.assertIn("dwell", [c.id for c in new])
        i = [c.id for c in new].index("dwell")
        self.assertTrue(new[i - 1].id.startswith("a") and new[i + 1].id.startswith("a"))

    def test_pre_2015_avoided(self):
        f = straight(100)
        a = run_along(f, "a", [(1.0, 10.0 * i) for i in range(11)], "2007-10")
        b = run_along(f, "b", [(-3.0, 10.0 * i + 1) for i in range(10)], "2026-09")
        new = R.select(a + b, f)
        self.assertEqual(R.measures(new, f)["pre2015"], 0)

    def test_signed_offsets(self):
        f = straight(100)
        self.assertGreater(f.place(-3.0, 50.0)[1], 0)   # left of travel (north): west
        self.assertLess(f.place(3.0, 50.0)[1], 0)
        self.assertAlmostEqual(f.place(3.0, 50.0)[0], 50.0)

    def test_chain_runs_without_links(self):
        f = straight(100)
        cs = [cand(f, f"p{i}", 2.0, 10.0 * i, "2026-08") for i in range(5)] + \
             [cand(f, f"q{i}", -6.0, 10.0 * i + 5, "2026-08") for i in range(5)]
        R.chain_runs(cs)
        self.assertEqual(len({c.run for c in cs if c.id[0] == "p"}), 1)
        self.assertNotEqual(cs[0].run, cs[5].run)  # same month, 8 m across: not one run


class Probes(unittest.TestCase):
    """runpick.probe_records with a fake metadata function: counted calls, threads, thinning."""

    def make(self, runs, delay=0.03):  # long enough that 6 workers surely overlap on a busy PC
        """runs: [(x offset, month, [y, ...])]; the fake answers the nearest pano within the radius."""
        panos = [(f"{m}-{x}-{y}", x, y, m) for x, m, ys in runs for y in ys]
        lock = threading.Lock()
        state = {"calls": 0, "now": 0, "max": 0, "threads": set()}

        def meta(lat, lon, radius):
            with lock:
                state["calls"] += 1
                state["now"] += 1
                state["max"] = max(state["max"], state["now"])
                state["threads"].add(threading.get_ident())
            time.sleep(delay)
            best = min(panos, key=lambda p: math.hypot(p[1] - lon, p[2] - lat))
            with lock:
                state["now"] -= 1
            if math.hypot(best[1] - lon, best[2] - lat) > radius:
                return {"status": "ZERO_RESULTS"}
            return {"status": "OK", "pano_id": best[0], "copyright": "© Google", "date": best[3],
                    "location": {"lat": best[2], "lng": best[1]}}
        return meta, state

    def run_probe(self, runs, workers=8):
        f = straight(300)
        meta, state = self.make(runs)
        recs, n, info = R.probe_records(f, lambda x, y: (x, y), lambda lon, lat: (lon, lat), meta, workers=workers)
        return recs, n, info, state

    def test_one_run_needs_no_fan(self):
        recs, n, info, st = self.run_probe([(-1.0, "2026-08", range(0, 301, 10))])
        self.assertEqual(info["fanned"], 0)
        self.assertEqual(n, info["stations"])
        self.assertEqual(st["calls"], info["stations"])
        self.assertEqual(len(recs), 31)

    def test_parallel_within_the_worker_cap(self):
        _, _, _, st = self.run_probe([(-1.0, "2026-08", range(0, 301, 10))], workers=6)
        self.assertGreater(st["max"], 1)
        self.assertLessEqual(st["max"], 6)
        self.assertGreater(len(st["threads"]), 1)

    def test_fan_only_where_runs_mix(self):
        # One run all along; between y 100 and 150 a second run 4 m to the other side, the nearest
        # at alternate stations: there (and FAN_WINDOW stations around) the fan is probed.
        runs = [(-3.0, "2026-08", range(0, 301, 10)), (2.0, "2018-07", range(105, 150, 10))]
        recs, n, info, st = self.run_probe(runs)
        self.assertGreater(info["fanned"], 0)
        self.assertLess(info["fanned"], info["stations"] / 2)
        self.assertEqual(n, info["stations"] + info["fanned"] * (len(R.PROBE_OFFSETS) - 1))
        self.assertEqual(st["calls"], n)
        self.assertTrue(any(k.startswith("2018-07") for k in recs))

    def test_backoff_on_429(self):
        from engine import imagery as I

        class Resp:
            def __init__(self, code, body):
                self.status_code, self._b = code, body

            def json(self):
                return self._b

        answers = [Resp(429, {}), Resp(200, {"status": "OVER_QUERY_LIMIT"}),
                   Resp(200, {"status": "OK", "pano_id": "p1", "copyright": "© Google"})]

        class Session:
            headers = {}

            def get(self, *a, **k):
                return answers.pop(0)
        with tempfile.TemporaryDirectory() as tmp:
            I._tls.session = Session()
            try:
                with mock.patch.object(I, "stale", return_value=True), \
                        mock.patch.object(I.net, "cache_path", return_value=Path(tmp) / "x.json"):
                    d = I.sv_meta_fast("k", 1.0, 2.0, 5, "outdoor", sleeps=(0, 0, 0))
            finally:
                I._tls.session = None
            self.assertEqual(d["pano_id"], "p1")
            self.assertEqual(answers, [])
            self.assertTrue((Path(tmp) / "x.json").exists())

    def test_candidates_ignores_integer_timestamps_on_extra_entries(self):
        f = straight(100)
        extra = [{"id": "mly-123", "lat": 50.0, "lon": 0.0, "month": 1715012345000}]
        cs = R.candidates({}, f, lambda lon, lat: (lon, lat), extra, set(), lambda pid: True)
        self.assertEqual(len(cs), 1)
        self.assertIsNone(cs[0].month)


if __name__ == "__main__":
    unittest.main()
