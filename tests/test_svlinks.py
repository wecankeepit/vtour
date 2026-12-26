"""engine/svlinks.py against a fake Map Tiles server: the walk, the corridor, the session, backoff.

    .venv\\Scripts\\python -m unittest tests.test_svlinks -v
"""
from __future__ import annotations

import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import runpick as R  # noqa: E402
from engine import svlinks as S  # noqa: E402

KEY = "K-secret-123"


def chain(prefix, pts, month):
    ids = [f"{prefix}{i}" for i in range(len(pts))]
    return {ids[i]: {"x": x, "y": y, "date": month, "links": [ids[j] for j in (i - 1, i + 1) if 0 <= j < len(ids)]}
            for i, (x, y) in enumerate(pts)}


class FakeTiles:
    """Panos in metric x/y (lon=x, lat=y in this fake). by position: the nearest within the radius."""

    def __init__(self, panos, session_status=200, fail_first=0):
        self.panos, self.session_status, self.fail_first = panos, session_status, fail_first
        self.calls = {"POST": 0, "GET": 0, "byId": [], "byPos": 0}
        self.urls = []

    def __call__(self, method, url, params, body, timeout):
        self.calls[method] += 1
        self.urls.append((url, dict(params)))
        if url.endswith("/createSession"):
            if self.session_status != 200:
                return self.session_status, {"error": {"message": "This API is not enabled for this key"}}
            assert body["mapType"] == "streetview"
            return 200, {"session": "S-token", "expiry": "9999999999"}
        assert url.endswith("/streetview/metadata") and params["key"] == KEY and params["session"] == "S-token"
        if self.fail_first > 0:
            self.fail_first -= 1
            return 429, {}
        if "panoId" in params:
            self.calls["byId"].append(params["panoId"])
            p = self.panos.get(params["panoId"])
            return (200, self.answer(params["panoId"], p)) if p else (404, {})
        self.calls["byPos"] += 1
        x, y, r = float(params["lng"]), float(params["lat"]), float(params["radius"])
        pid, p = min(self.panos.items(), key=lambda kv: math.hypot(kv[1]["x"] - x, kv[1]["y"] - y))
        if math.hypot(p["x"] - x, p["y"] - y) > r:
            return 404, {}
        return 200, self.answer(pid, p)

    def answer(self, pid, p):
        return {"panoId": pid, "lat": p["y"], "lng": p["x"], "date": p["date"], "copyright": "From the Owner, Google",
                "heading": 0.0, "links": [{"panoId": q, "heading": 0.0, "text": "Road"} for q in p["links"]]}


def frame(length=200.0):
    return R.RouteFrame(np.array([[0.0, 0.0], [0.0, length]]))


def run_walk(panos, **kw):
    f = frame()
    t = S.Tiles(KEY, http=FakeTiles(panos, **kw), sleeps=(0, 0, 0))
    recs, info = S.walk(f, lambda x, y: (x, y), lambda lon, lat: (lon, lat), t, workers=4)
    return recs, info, t


class Walk(unittest.TestCase):
    def panos(self):
        a = chain("a", [(2.0, 10.0 * i) for i in range(21)], "2026-08")                # the nearest run, linked end to end
        b = chain("b", [(-6.0, 10.0 * i + 5) for i in range(20)], "2019-07")           # a parallel run, 8 m away
        c = chain("c", [(10.0 + 10.0 * i, 100.0) for i in range(6)], "2022-05")        # the cross street, leaving the corridor
        a["a10"]["links"].append("b10")   # one crossing link at s 100 from run a to run b
        b["b10"]["links"].append("a10")
        a["a10"]["links"].append("c0")
        c["c0"]["links"].append("a10")
        return {**a, **b, **c}

    def test_follows_links_within_the_corridor(self):
        recs, info, t = run_walk(self.panos())
        self.assertTrue(all(f"a{i}" in recs for i in range(21)))
        self.assertTrue(all(f"b{i}" in recs for i in range(20)))  # reached through the crossing link only
        self.assertIn("c0", recs)          # 10 m out: inside
        self.assertIn("c1", recs)          # 20 m out: inside (the corridor's edge)
        self.assertNotIn("c2", recs)       # 30 m out: fetched once, not kept
        self.assertNotIn("c3", t.http.calls["byId"])  # and never expanded
        self.assertEqual(t.requests["createSession"], 1)
        self.assertEqual(info["requests"]["metadata"], t.http.calls["GET"])
        r = recs["a3"]
        self.assertEqual({ln["pano"] for ln in r["links"]}, {"a2", "a4"})
        self.assertEqual(r["status"], "OK")

    def test_runs_are_the_linked_chains(self):
        recs, _, _ = run_walk(self.panos())
        f = frame()
        cands = R.candidates(recs, f, lambda lon, lat: (lon, lat), [], set(), lambda pid: True)
        runs = {c.id[0]: set() for c in cands}
        for c in cands:
            runs[c.id[0]].add(c.run)
        self.assertEqual(len(runs["a"]), 1)
        self.assertEqual(len(runs["b"]), 1)
        self.assertNotEqual(runs["a"], runs["b"])
        new = R.select(cands, f)
        self.assertEqual(R.measures(new, f)["runChanges"], 0)

    def test_session_unavailable_is_a_clean_fallback(self):
        with self.assertRaises(S.LinksUnavailable) as e:
            run_walk(self.panos(), session_status=403)
        self.assertNotIn(KEY, str(e.exception))

    def test_backoff_and_no_key_in_errors(self):
        recs, _, t = run_walk(self.panos(), fail_first=2)
        self.assertIn("a0", recs)
        http = FakeTiles({}, fail_first=99)
        t2 = S.Tiles(KEY, http=http, sleeps=(0, 0))
        with self.assertRaises(RuntimeError) as e:
            t2.meta(1.0, 2.0)
        self.assertNotIn(KEY, str(e.exception))
        self.assertNotIn("S-token", str(e.exception))

    def test_session_is_cached(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "session.json"
            t1 = S.Tiles(KEY, session_file=f, http=FakeTiles(self.panos()))
            t1.session()
            t2 = S.Tiles(KEY, session_file=f, http=FakeTiles(self.panos()))
            self.assertEqual(t2.session(), "S-token")
            self.assertEqual(t2.requests["createSession"], 0)
            self.assertNotIn(KEY, f.read_text(encoding="utf-8"))

    def test_only_free_endpoints(self):
        _, _, t = run_walk(self.panos())
        paths = {u.rsplit("/v1/", 1)[1] for u, _ in t.http.urls}
        self.assertEqual(paths, {"createSession", "streetview/metadata"})


if __name__ == "__main__":
    unittest.main()
