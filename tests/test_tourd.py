"""engine/tourd.py, tourstops.py and tourrank.py without the network: a fake Firestore with
updateTime preconditions, fake sources and router, and a fake tourgen package.

    .venv\\Scripts\\python -m unittest tests.test_tourd -v
"""
from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import threading
import time
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import tourd as T  # noqa: E402
from engine import tourrank as K  # noqa: E402
from engine import tourstops as S  # noqa: E402

KEYWORD = ("keyword", K.keyword_relevance, "keyword match (test)")


def setUpModule():
    """These tests are about the rented flight, which only JE_DRONE_BACKEND=airgpu asks for (the film from 3D tiles is the default)."""
    p = mock.patch.dict(os.environ, {"JE_DRONE_BACKEND": "airgpu"})
    p.start()
    unittest.addModuleCleanup(p.stop)


class FakeFirestore:
    def __init__(self):
        self.docs: dict[str, dict] = {}
        self.n = 0
        self.reads = self.writes = 0
        self.after_write = None  # hook(path, fields) for tests that change a doc mid-run

    def _ut(self):
        self.n += 1
        return f"2026-11-12T00:00:00.{self.n:06d}Z"

    def put(self, path, data):
        self.docs[path] = {"data": copy.deepcopy(data), "ut": self._ut()}
        return self.doc(path)

    def doc(self, path):
        d = self.docs[path]
        return {"id": path.rsplit("/", 1)[1], "name": path, "updateTime": d["ut"], "data": copy.deepcopy(d["data"])}

    def get(self, path):
        self.reads += 1
        return self.doc(path) if path in self.docs else None

    def patch(self, path, fields, mask=None, update_time=None, exists=None):
        self.writes += 1
        for v in fields.values():
            T.enc(v)  # what Firestore would reject, the fake rejects too
        if update_time and (path not in self.docs or self.docs[path]["ut"] != update_time):
            raise T.Conflict("FAILED_PRECONDITION")
        if mask is None or path not in self.docs:
            self.docs[path] = {"data": copy.deepcopy(fields), "ut": None}
        else:
            for k in mask:
                if k in fields:
                    self.docs[path]["data"][k] = copy.deepcopy(fields[k])
                else:
                    self.docs[path]["data"].pop(k, None)
        self.docs[path]["ut"] = self._ut()
        out = self.doc(path)
        if self.after_write:
            self.after_write(path, fields)
        return out

    def batch_get(self, paths, fields):
        self.reads += len(paths)
        return {p: ({k: copy.deepcopy(v) for k, v in self.docs[p]["data"].items() if k in fields} if p in self.docs else None)
                for p in paths}

    def query(self, collection, statuses):
        self.reads += 1
        return [self.doc(p) for p, d in sorted(self.docs.items())
                if p.startswith(collection + "/") and d["data"].get("status") in statuses]


# A straight 1 km route due east at the equator-ish latitude of Baltimore.
LAT0, LON0 = 39.29, -76.62
KX = 1 / (111195.0 * 0.7741)  # degrees of longitude per metre at 39.29 N (approx)


def east(m):
    return LON0 + m * KX


def north(m):
    return LAT0 + m / 111195.0


ROUTE = [(LAT0, east(x)) for x in range(0, 1001, 100)]


def fake_router(points, mode):
    coords = [[lo, la] for la, lo in ROUTE]
    if len(points) > 2:  # through vias: a little longer
        coords = [[lo, la + 0.0001] for la, lo in ROUTE]
        return {"distance": 1100.0, "time": 800000, "points": {"coordinates": coords}, "details": {}}, "fake-via"
    return {"distance": 1000.0, "time": 720000, "points": {"coordinates": coords}, "details": {}}, "fake"


def cand(cid, title, x, y, source="Wikipedia", text="", kind=None, wikidata=None):
    route = S.Route(ROUTE)
    s, off = route.locate(north(y), east(x))
    return {"id": cid, "title": title, "lat": north(y), "lon": east(x), "s": s, "offRouteM": off, "source": source,
            "sourceUrl": f"https://example.org/{cid}", "text": text, "description": "", "wikidata": wikidata,
            "kind": kind, "tags": {}}


FIXTURE = [
    cand("wp-1", "Washington Monument (Baltimore)", 100, 20, text="The Washington Monument is a monument to George Washington. It was the first.", kind="monument"),
    cand("wp-2", "Peabody Library", 300, -30, text="The George Peabody Library is a library known for its literary collection.", kind="library"),
    cand("wp-3", "Edgar Allan Poe statue", 520, 10, text="A statue of the poet and writer Edgar Allan Poe, a literary figure.", kind="statue"),
    cand("wp-4", "Grace Church", 700, 40, text="Grace Church is an Episcopal church.", kind="church"),
    cand("osm-n5", "Joe's Parking", 800, 5, source="OpenStreetMap", kind="parking"),
    cand("wp-6", "Battle Monument", 950, -60, text="The Battle Monument commemorates the battle of North Point and the war of 1812, a history landmark.", kind="monument"),
    cand("wp-7", "Far Away Museum", 500, 900, text="A museum of history.", kind="museum"),
]


def fixture_source(route, width):
    out = [dict(c) for c in FIXTURE]
    return [c for c in out if c["offRouteM"] <= width], "fixture"


def new_request(fs, rid="req1", **kw):
    data = {"v": 1, "createdAt": "2026-11-12T00:00:00Z", "updatedAt": "2026-11-12T00:00:00Z",
            "from": {"text": "A", "lat": LAT0, "lon": east(0)}, "to": {"text": "B", "lat": LAT0, "lon": east(1000)},
            "mode": "walk", "prompt": "literary history and monuments, four stops", "stopCount": 3,
            "status": "candidates_requested"}
    data.update(kw)
    return fs.put(f"tourRequests/{rid}", data)


def runner(fs, tmp, **kw):
    kw.setdefault("tourgen_root", Path(tmp) / "no-tourgen")
    kw.setdefault("host", "pc-test")
    kw.setdefault("seed_mode", "corridor")
    # No real process scan (PowerShell CIM, up to 60 s on a busy PC) in unit tests: a plausible cause of the one
    # full-suite run that stalled past 900 s (2026-11-17); the tests that scan pass their own scan_fn.
    kw.setdefault("scan_fn", lambda jobfile: [])
    kw.setdefault("rail_fn", lambda d, inp: str(Path(d) / "rail.json"))
    kw.setdefault("ranker", KEYWORD)   # a handed-in ranker is the runner's default (RankerOptIn passes None)
    kw.setdefault("sources", [("fixture", fixture_source)])
    kw.setdefault("narr_fn", lambda stops, d: [{"stopId": s["id"], "wav": "x.wav", "seconds": 3.0} for s in stops])
    kw.setdefault("budget_fn", lambda: {"loads": 364})
    return T.Runner(fs, work=Path(tmp) / "work", router=fake_router, **kw)


class Values(unittest.TestCase):
    def test_roundtrip(self):
        v = {"a": 1, "b": 2.5, "c": "x", "d": True, "e": None, "f": [1, {"g": "h"}], "line": [{"lat": 1.0, "lon": 2.0}]}
        self.assertEqual(T.dec(T.enc(v)), v)

    def test_nested_arrays_rejected(self):
        with self.assertRaises(ValueError):
            T.enc({"line": [[1.0, 2.0]]})


class Validation(unittest.TestCase):
    base = {"from": {"text": "A"}, "to": {"text": "B"}, "mode": "walk", "stopCount": 4}

    def test_caps_and_ranges(self):
        r = T.clean({**self.base, "prompt": "x" * 5000, "from": {"text": "y" * 900},
                     "selectedStopIds": [f"wd-Q{i}" for i in range(50)]})
        self.assertEqual(len(r["prompt"]), T.MAX_PROMPT)
        self.assertEqual(len(r["from"]["text"]), T.MAX_TEXT)
        self.assertEqual(len(r["selectedStopIds"]), 50)
        for bad in ({"mode": "fly"}, {"stopCount": 13}, {"stopCount": -1}, {"stopCount": "4"}, {"stopCount": True},
                    {"from": {"text": "A", "lat": 91, "lon": 0}}, {"from": {"text": "A", "lat": 1}},
                    {"selectedStopIds": ["../etc"]}, {"selectedStopIds": [f"wd-Q{i}" for i in range(51)]},
                    {"approvals": {"clipsUsd": -5}}, {"approvals": {"clipsUsd": float("nan")}}):
            with self.assertRaises(T.BadRequest, msg=bad):
                T.clean({**self.base, **bad})

    def test_skip_stages_names_only_paid_stages(self):
        self.assertEqual(T.clean(self.base)["skipStages"], [])
        self.assertEqual(T.clean({**self.base, "skipStages": ["drone", "clips", "drone"]})["skipStages"], ["clips", "drone"])
        for bad in ({"skipStages": ["streetview"]}, {"skipStages": "clips"}, {"skipStages": [1]}):
            with self.assertRaises(T.BadRequest, msg=bad):
                T.clean({**self.base, **bad})

    def test_job_dir_needs_a_safe_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = runner(FakeFirestore(), tmp)
            with self.assertRaises(T.BadRequest):
                r.jobdir("../../x")


class Take(unittest.TestCase):
    def test_precondition_lets_one_runner_take_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            doc = new_request(fs)
            a, b = runner(fs, tmp), runner(fs, tmp, host="other")
            self.assertIsNotNone(a.take(doc))
            self.assertIsNone(b.take(doc))  # same snapshot: its updateTime is stale now
            self.assertEqual(fs.docs["tourRequests/req1"]["data"]["runner"]["host"], "pc-test")

    def test_claimable(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            r = runner(fs, tmp, clock=lambda: T.parse_iso("2026-11-12T01:00:30Z"))
            doc = new_request(fs, updatedAt="2026-11-12T01:00:00Z", runner={"host": "other", "version": "x", "at": "2026-11-12T01:00:20Z"})
            self.assertFalse(r.claimable(doc))  # another runner, fresh, after the request
            doc["data"]["runner"]["at"] = "2026-11-12T00:50:00Z"
            self.assertTrue(r.claimable(doc))   # stale
            doc["data"]["runner"]["at"] = "2026-11-12T00:59:50Z"
            self.assertTrue(r.claimable(doc))   # the web app asked again after that runner's touch
            doc["data"]["runner"] = {"host": "pc-test", "at": "2026-11-12T01:00:20Z"}
            self.assertTrue(r.claimable(doc))   # our own


class Candidates(unittest.TestCase):
    def test_state_machine_to_candidates_ready(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            new_request(fs)
            r = runner(fs, tmp)
            self.assertEqual(r.poll_once(), 1)
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual(d["status"], "candidates_ready")
            self.assertEqual(d["route"]["engine"], "fake")
            self.assertTrue(all(set(p) == {"lat", "lon"} for p in d["route"]["line"]))
            self.assertLessEqual(len(d["route"]["line"]), 400)
            ids = [c["id"] for c in d["candidates"]]
            self.assertNotIn("wp-7", ids)  # 900 m off: outside the 150 m walk corridor
            self.assertEqual(sum(c["selected"] for c in d["candidates"]), 4)  # "four stops" beats stopCount 3
            self.assertIn("4 stops", d["candidatesNote"])
            for c in d["candidates"]:
                self.assertEqual(set(c) - {"alsoIn"}, {"id", "title", "lat", "lon", "s", "offRouteM", "kind", "source",
                                                       "sourceUrl", "blurb", "score", "why", "selected"})
            self.assertEqual(r.poll_once(), 0)  # candidates_ready is the web app's move

    def test_new_prompt_mid_run_is_redone(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            new_request(fs)
            changed = []

            def hook(path, fields):
                if "route" in fields and not changed:  # the web app sends a new prompt while stops are built
                    changed.append(1)
                    fs.docs[path]["data"].update(prompt="only churches", updatedAt="2026-11-12T00:00:05Z")
                    fs.docs[path]["ut"] = fs._ut()
            fs.after_write = hook
            r = runner(fs, tmp)
            r.poll_once()
            self.assertEqual(fs.docs["tourRequests/req1"]["data"]["status"], "candidates_requested")
            fs.after_write = None
            r.poll_once()
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual(d["status"], "candidates_ready")
            self.assertEqual([c["id"] for c in d["candidates"]], ["wp-4"])

    def test_bad_request_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            new_request(fs, mode="fly")
            runner(fs, tmp).poll_once()
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual((d["status"], d["error"]["stage"]), ("error", "candidates"))


class Corridor(unittest.TestCase):
    def test_wikipedia_keeps_only_the_corridor(self):
        route = S.Route(ROUTE)
        geo = {"query": {"geosearch": [
            {"pageid": 1, "title": "Near", "lat": north(50), "lon": east(400)},
            {"pageid": 2, "title": "Edge", "lat": north(-140), "lon": east(600)},
            {"pageid": 3, "title": "Out", "lat": north(300), "lon": east(600)}]}}
        pages = {1: {"title": "Near", "revid": 1, "wikitext": "'''Near''' is a place. It is near.",
                     "description": "a place", "wikidata": "Q1", "meta": True},
                 2: {"title": "Edge", "revid": 2, "wikitext": "Edge.", "meta": True}}
        from engine import wikitext

        def fake(kind, url, params, **kw):
            assert params.get("list") == "geosearch", params  # the page text comes from wikitext.fetch
            return geo
        with mock.patch.object(S, "_get_json", side_effect=fake), \
                mock.patch.object(wikitext, "fetch", return_value=(pages, {})) as wf:
            out, note = S.wikipedia(route, 150.0)
        self.assertEqual(sorted(wf.call_args[0][0]), [1, 2])
        self.assertEqual(next(c for c in out if c["title"] == "Near")["text"], "Near is a place. It is near.")
        self.assertEqual(sorted(c["title"] for c in out), ["Edge", "Near"])
        near = next(c for c in out if c["title"] == "Near")
        self.assertAlmostEqual(near["s"], 400, delta=3)
        self.assertAlmostEqual(near["offRouteM"], 50, delta=2)
        self.assertEqual(near["wikidata"], "Q1")

    def test_ride_corridor_is_wider(self):
        self.assertEqual((S.CORRIDOR_M["walk"], S.CORRIDOR_M["ride"]), (150.0, 400.0))
        res = S.build(ROUTE, "ride", "museums", 2, sources=[("fixture", fixture_source)], ranker=KEYWORD)
        self.assertNotIn("wp-7", [c["id"] for c in res["candidates"]])
        res = S.build(ROUTE, "walk", "", 2, sources=[("fixture", fixture_source)], ranker=KEYWORD)
        self.assertEqual(len(res["candidates"]), 6)

    def test_simplify_caps_points(self):
        line = [(LAT0 + 0.0001 * (i % 2), east(i)) for i in range(2000)]
        self.assertLessEqual(len(S.simplify_latlon(line, 400)), 400)


class Dedupe(unittest.TestCase):
    def test_same_wikidata_or_name_nearby(self):
        a = cand("wp-1", "Washington Monument", 100, 20, text="Long text here.", wikidata="Q42")
        b = cand("osm-w9", "Washington Monument", 110, 25, source="OpenStreetMap", kind="monument", wikidata="Q42")
        c = cand("ebh-3", "The Washington Monument", 105, 30, source="Explore Baltimore Heritage", text="Story.")
        d = cand("osm-n10", "Washington Monument", 100, 140, source="OpenStreetMap")  # same name, 120 m
        e = cand("osm-n11", "Washington Monument", 900, 0, source="OpenStreetMap")    # same name, 800 m away
        out = S.dedupe([b, c, a, d, e])
        self.assertEqual([x["id"] for x in out], ["wp-1", "osm-n11"])
        self.assertEqual({x["source"] for x in out[0]["alsoIn"]}, {"OpenStreetMap", "Explore Baltimore Heritage"})
        self.assertEqual(out[0]["kind"], "monument")  # filled from OSM

    def test_different_names_stay(self):
        a = cand("wp-1", "Grace Church", 100, 0)
        b = cand("wp-2", "Grace Hall", 105, 0)
        self.assertEqual(len(S.dedupe([a, b])), 2)


class Prompt(unittest.TestCase):
    def test_parse(self):
        p = S.parse_prompt("literary history and monuments, four stops")
        self.assertEqual((p.stop_count, p.avoid, p.only), (4, [], []))
        self.assertEqual(p.topic, "literary history and monuments")
        p = S.parse_prompt("architecture and Black history, 5 stops, keep to quiet streets, avoid churches")
        self.assertEqual(p.stop_count, 5)
        self.assertEqual(p.avoid, ["churches"])
        self.assertEqual(p.route_hints, ["quiet streets"])
        self.assertNotIn("church", p.topic)
        self.assertIn("architecture", p.topic)
        p = S.parse_prompt("only museums and no parking garages")
        self.assertEqual((p.only, p.avoid), (["museums"], ["parking garages"]))
        self.assertEqual(S.parse_prompt("twenty stops please").stop_count, None)
        self.assertEqual(S.parse_prompt("99 stops").stop_count, 12)
        self.assertEqual(S.parse_prompt("x" * 5000).topic, "x" * S.MAX_PROMPT)

    def test_avoid_and_only(self):
        pr = S.parse_prompt("history, avoid churches")
        out, note = S.rank([dict(c) for c in FIXTURE[:6]], pr, 150, KEYWORD)
        self.assertNotIn("wp-4", [c["id"] for c in out])
        self.assertIn("avoid", note)
        out, _ = S.rank([dict(c) for c in FIXTURE[:6]], S.parse_prompt("only monuments"), 150, KEYWORD)
        self.assertEqual(sorted(c["id"] for c in out), ["wp-1", "wp-6"])


class Ranking(unittest.TestCase):
    def test_order_keyword(self):
        out, _ = S.rank([dict(c) for c in FIXTURE[:6]], S.parse_prompt("literary history and monuments"), 150, KEYWORD)
        ids = [c["id"] for c in out]
        self.assertEqual(ids[-1], "osm-n5")  # the parking lot is last
        self.assertLess(ids.index("wp-6"), ids.index("wp-4"))
        self.assertLess(ids.index("wp-3"), ids.index("wp-4"))

    @unittest.skipUnless((K.MODEL_DIR / "model.onnx").exists(), "embedding model not downloaded")
    def test_order_embed(self):
        out, note = S.rank([dict(c) for c in FIXTURE[:6]], S.parse_prompt("literary history and monuments"), 150)
        ids = [c["id"] for c in out]
        self.assertIn("MiniLM", note)
        self.assertEqual(ids[-1], "osm-n5")
        self.assertLess(ids.index("wp-3"), ids.index("wp-4"))

    def test_why_names_the_match(self):
        res = S.build(ROUTE, "walk", "literary history and monuments", 3, sources=[("fixture", fixture_source)], ranker=KEYWORD)
        w = next(c for c in res["candidates"] if c["id"] == "wp-6")["why"]
        self.assertTrue(w.startswith("Its text mentions “"), w)
        self.assertIn("history", w)

    def test_fallback_when_model_missing(self):
        with mock.patch.object(K, "MODEL_DIR", Path(tempfile.gettempdir()) / "no-such-model"):
            name, _, note = K.get_ranker()
        self.assertEqual(name, "keyword")
        self.assertIn("unavailable", note)
        with mock.patch.object(K, "embed_relevance", side_effect=RuntimeError("onnx broke")):
            self.assertEqual(K._safe_embed("history", ["a history museum"]), [1.0])

    def test_model_released_after_ranking(self):
        if K.model_available():
            self.skipTest("embedding model not downloaded")
        S.build(ROUTE, "walk", "history", 2, sources=[("fixture", fixture_source)], ranker=None)
        self.assertIsNone(K._EMB)

    def test_wordpiece(self):
        if not (K.MODEL_DIR / "vocab.txt").exists():
            self.skipTest("vocab not downloaded")
        tok = K.WordPiece(K.MODEL_DIR / "vocab.txt")
        self.assertEqual(tok.encode("The Peabody Library, unaffordable!"), [101, 1996, 20004, 3075, 1010, 14477, 4246, 8551, 3085, 999, 102])


class Spacing(unittest.TestCase):
    def test_select_spaces_and_relaxes(self):
        ranked = [{"id": str(i), "s": s, "score": 1 - i / 10} for i, s in enumerate([100, 120, 140, 600, 900])]
        sel = S.select(ranked, 3, 1000)  # min gap 0.5 * 1000 / 4 = 125
        self.assertEqual([c["id"] for c in sel], ["0", "3", "4"])
        sel = S.select(ranked[:3], 3, 1000)  # 20 m apart: relaxed twice, still only two fit at 31 m
        self.assertEqual([c["id"] for c in sel], ["0", "2"])
        self.assertEqual(S.select(ranked, 0, 1000), [])


class Estimate(unittest.TestCase):
    def test_maths(self):
        e = T.estimate(1000.0, 4, 3990, 4000)
        self.assertEqual(e["panos"], 101 + 4)
        self.assertEqual(e["clips"], 104)
        self.assertAlmostEqual(e["clipsUsd"], 5.20)
        self.assertEqual(e["loadsLeftThisMonth"], 10)
        self.assertTrue(any("blocked" in n for n in e["notes"]))
        self.assertEqual(e["minutes"], int(-(-(105 * 11 + 104 * 40) // 60)))
        self.assertTrue(T.approvals_cover({"clipsUsd": 5.2}, {"clipsUsd": 5.2}, "clips"))
        self.assertFalse(T.approvals_cover({"clipsUsd": 5.2}, {"clipsUsd": 5.0}, "clips"))
        self.assertTrue(T.approvals_cover({"droneUsd": 0}, {}, "drone"))


TOURGEN = textwrap.dedent('''
    import json, sys
    job = json.load(open(sys.argv[1], encoding="utf-8"))
    st = sys.argv[sys.argv.index("--status") + 1]
    def put(**r):
        with open(st, "a", encoding="utf-8") as f:
            f.write(json.dumps(r) + "\\n")
    put(key="streetview", state="running", detail="capturing")
    put(key="streetview", state="done", detail="105 panos")
    ok = (job.get("approvals") or {}).get("clipsUsd", 0) >= job["estimate"]["clipsUsd"]
    if not ok:
        put(key="clips", state="pending", detail="needs approval")
        sys.exit(0)
    for k in ("clips", "drone", "package", "upload", "library"):
        put(key=k, state="skipped" if k == "drone" else "done", detail=k)
    put(key="result", slug=job["slug"], title=job["title"])
''')


def fake_tourgen(tmp) -> Path:
    root = Path(tmp) / "tourgen-root"
    (root / "engine").mkdir(parents=True)
    (root / "engine" / "__init__.py").write_text("", encoding="utf-8")
    (root / "engine" / "tourgen.py").write_text(TOURGEN, encoding="utf-8")
    return root


def ready_for_go(fs, tmp, **kw):
    new_request(fs, **kw)
    r = runner(fs, tmp)
    r.poll_once()
    d = fs.docs["tourRequests/req1"]["data"]
    sel = [c["id"] for c in sorted((c for c in d["candidates"] if c["selected"]), key=lambda c: c["s"])]
    d.update(status="go_requested", selectedStopIds=sel, updatedAt="2026-11-12T00:10:00Z")
    fs.docs["tourRequests/req1"]["ut"] = fs._ut()
    return sel


class Go(unittest.TestCase):
    def test_without_tourgen_later_stages_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            ready_for_go(fs, tmp)
            r = runner(fs, tmp)
            r.poll_once()
            d = fs.docs["tourRequests/req1"]["data"]
            st = {s["key"]: s["state"] for s in d["stages"]}
            self.assertEqual([s["key"] for s in d["stages"]], [k for k, _ in T.STAGES])
            self.assertEqual([st[k] for k in T.OWN_STAGES], ["done"] * 4 + ["skipped"])  # videos: no source yet
            self.assertTrue(all(st[k] == "blocked" for k in ("streetview", "clips", "drone", "package", "upload", "library")))
            self.assertEqual(d["status"], "rendering")
            # No tourgen answered: tourd's rough estimate, marked as such.
            self.assertEqual(set(d["estimate"]), {"panos", "streetViewLoads", "loadsLeftThisMonth", "clips", "clipsUsd",
                                                  "droneUsd", "minutes", "notes", "rough"})
            self.assertIs(d["estimate"]["rough"], True)
            self.assertEqual(d["estimate"]["loadsLeftThisMonth"], 4000 - 364)
            self.assertEqual(r.poll_once(), 0)  # not retried in a loop by the same runner

    def test_tourgen_approval_then_done(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            ready_for_go(fs, tmp)
            r = runner(fs, tmp, tourgen_root=fake_tourgen(tmp))
            r.poll_once()
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual(d["status"], "awaiting_approval")
            st = {s["key"]: s for s in d["stages"]}
            self.assertEqual(st["streetview"]["state"], "done")
            self.assertTrue(st["streetview"]["startedAt"] and st["streetview"]["finishedAt"])
            self.assertTrue(st["clips"]["detail"].startswith("waiting for approval"))
            self.assertEqual(r.poll_once(), 0)  # not approved yet
            d["approvals"] = {"clipsUsd": d["estimate"]["clipsUsd"], "droneUsd": d["estimate"]["droneUsd"]}
            fs.docs["tourRequests/req1"]["ut"] = fs._ut()
            self.assertEqual(r.poll_once(), 1)
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual(d["status"], "done")
            self.assertTrue(d["result"]["slug"].startswith("a-to-b-"))
            job = json.loads((Path(tmp) / "work" / "req1" / "job.json").read_text(encoding="utf-8"))
            self.assertEqual(job["id"], "req1")
            self.assertIn("railPath", job)

    def test_packaged_without_clips_waits_for_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            ready_for_go(fs, tmp)
            root = fake_tourgen(tmp)
            (root / "engine" / "tourgen.py").write_text(TOURGEN.replace(
                'put(key="clips", state="pending", detail="needs approval")',
                'put(key="clips", state="blocked", detail="needs approval")\n'
                '    [put(key=k, state="done", detail=k) for k in ("package", "upload", "library")]\n'
                '    put(key="result", slug=job["slug"], title=job["title"])'), encoding="utf-8")
            runner(fs, tmp, tourgen_root=root).poll_once()
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual(d["status"], "awaiting_approval")
            self.assertTrue(d["result"]["slug"])
            st = {s["key"]: s for s in d["stages"]}
            self.assertEqual(st["library"]["state"], "done")
            self.assertTrue(st["clips"]["detail"].startswith("waiting for approval"))

    def test_stages_an_earlier_run_finished_are_filled_from_the_status_file(self):
        # DYcMPaPmss5JMBrux9DA, 2026-11-17: the last Go rebuilt the stage list, its tourgen only redid drone to
        # library, and the done request kept streetview and clips "pending".
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            ready_for_go(fs, tmp, approvals={"clipsUsd": 100.0, "droneUsd": 10.0})
            w = Path(tmp) / "work" / "req1"
            w.mkdir(parents=True, exist_ok=True)
            earlier = [{"key": "streetview", "state": "done", "detail": "149 panos captured", "at": "2026-11-17T16:43:08Z"},
                       {"key": "clips", "state": "error", "detail": "JSONDecodeError"},
                       {"key": "clips", "state": "done", "detail": "148 of 148 clips", "at": "2026-11-17T20:06:56Z"}]
            (w / "status.jsonl").write_text("".join(json.dumps(r) + "\n" for r in earlier), encoding="utf-8")
            root = fake_tourgen(tmp)
            (root / "engine" / "tourgen.py").write_text(TOURGEN.replace(
                'put(key="streetview", state="running", detail="capturing")\n'
                'put(key="streetview", state="done", detail="105 panos")\n', ""), encoding="utf-8")
            runner(fs, tmp, tourgen_root=root).poll_once()
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual(d["status"], "done")
            st = {s["key"]: s for s in d["stages"]}
            self.assertEqual((st["streetview"]["state"], st["streetview"]["detail"], st["streetview"]["finishedAt"]),
                             ("done", "149 panos captured", "2026-11-17T16:43:08Z"))
            self.assertEqual((st["clips"]["state"], st["clips"]["detail"]), ("done", "clips"))  # this run's own line wins

    def test_fill_from_file_leaves_approval_and_unfinished_stages(self):
        stages = [{"key": "clips", "state": "pending", "detail": "waiting for approval of $7.40", "needUsd": 7.4},
                  {"key": "drone", "state": "pending", "detail": ""},
                  {"key": "package", "state": "pending", "detail": ""},
                  {"key": "upload", "state": "running", "detail": ""}]
        recs = [{"key": "clips", "state": "done", "detail": "old"}, {"key": "drone", "state": "error", "detail": "x"},
                {"key": "package", "state": "skipped", "detail": "s"}, {"key": "upload", "state": "done", "detail": "u"}]
        self.assertEqual(T.Runner.fill_from_file(stages, recs, ["clips", "drone", "package", "upload"]), ["package"])
        self.assertEqual([s["state"] for s in stages], ["pending", "pending", "skipped", "running"])

    def test_tourgen_error_names_its_stage(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            ready_for_go(fs, tmp)
            root = fake_tourgen(tmp)
            (root / "engine" / "tourgen.py").write_text(TOURGEN.replace(
                'put(key="streetview", state="done", detail="105 panos")',
                'put(key="streetview", state="error", detail="no .env")\nsys.exit(1)'), encoding="utf-8")
            runner(fs, tmp, tourgen_root=root).poll_once()
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual((d["status"], d["error"]["stage"]), ("error", "streetview"))
            self.assertIn("no .env", d["error"]["message"])
            self.assertEqual({s["key"]: s["state"] for s in d["stages"]}["streetview"], "error")

    def test_hold_never_starts_tourgen(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            ready_for_go(fs, tmp)
            runner(fs, tmp, tourgen_root=fake_tourgen(tmp), hold=True).poll_once()
            d = fs.docs["tourRequests/req1"]["data"]
            st = {s["key"]: s for s in d["stages"]}
            self.assertEqual(st["narration"]["state"], "done")
            self.assertEqual(st["streetview"]["state"], "blocked")
            self.assertIn("--hold", st["streetview"]["detail"])
            self.assertFalse((Path(tmp) / "work" / "req1" / "status.jsonl").exists())

    def test_cancel_at_stage_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            ready_for_go(fs, tmp)

            def hook(path, fields):
                stages = fields.get("stages") or []
                if any(s["key"] == "route" and s["state"] == "done" for s in stages):
                    fs.docs[path]["data"]["cancel"] = True
                    fs.docs[path]["ut"] = fs._ut()
                    fs.after_write = None
            fs.after_write = hook
            runner(fs, tmp).poll_once()
            d = fs.docs["tourRequests/req1"]["data"]
            st = {s["key"]: s["state"] for s in d["stages"]}
            self.assertEqual(d["status"], "cancelled")
            self.assertEqual(st["route"], "done")
            self.assertTrue(all(st[k] == "skipped" for k in ("rail", "narration", "streetview", "library")))

    def test_cancel_of_a_waiting_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            new_request(fs, status="awaiting_approval", cancel=True,
                        stages=[{"key": k, "label": k, "state": "pending", "detail": ""} for k, _ in T.STAGES])
            runner(fs, tmp).poll_once()
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual(d["status"], "cancelled")
            self.assertTrue(all(s["state"] == "skipped" for s in d["stages"]))

    def test_unknown_stop_id_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            ready_for_go(fs, tmp)
            fs.docs["tourRequests/req1"]["data"]["selectedStopIds"] = ["wp-999"]
            runner(fs, tmp).poll_once()
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual((d["status"], d["error"]["stage"]), ("error", "stops"))

    def test_heartbeat(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            r = runner(fs, tmp)
            r.busy = "req1"
            r.heartbeat()
            d = fs.docs["runners/pc"]["data"]
            self.assertEqual({k for k in d}, {"host", "version", "at", "busyWith", "graphhopper", "overpass"})


SLOW_TOURGEN = textwrap.dedent("""
    import json, sys, time
    st = sys.argv[sys.argv.index("--status") + 1]
    def put(**r):
        with open(st, "a", encoding="utf-8") as f:
            f.write(json.dumps(r) + "\\n")
    put(key="streetview", state="running", detail="capturing 30 panos", progress=0.0)
    for i in range(1, 31):
        time.sleep(0.1)
        put(key="streetview", state="running", detail=f"{i} of 30", progress=i / 30)
    put(key="streetview", state="done", detail="30 panos")
    sys.exit(0)
""")


class Heartbeat(unittest.TestCase):
    def setUp(self):
        from engine import tourroute
        self._saved = (T.RELAY_S, T.KEEPALIVE_S, T.POLL_STATUS_S)
        T.RELAY_S, T.KEEPALIVE_S, T.POLL_STATUS_S = 0.5, 60.0, 0.05
        self._ports = mock.patch.object(tourroute, "port_open", return_value=False)
        self._ports.start()

    def tearDown(self):
        T.RELAY_S, T.KEEPALIVE_S, T.POLL_STATUS_S = self._saved
        self._ports.stop()

    def test_beats_and_relays_while_tourgen_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs, hb = FakeFirestore(), FakeFirestore()
            ready_for_go(fs, tmp)
            root = fake_tourgen(tmp)
            (root / "engine" / "tourgen.py").write_text(SLOW_TOURGEN, encoding="utf-8")
            r = runner(fs, tmp, tourgen_root=root, hb_fs=hb)
            relay = []

            def hook(path, fields):
                st = {x["key"]: x for x in fields.get("stages") or []}
                if st.get("streetview", {}).get("state") in ("running", "done"):
                    relay.append((time.monotonic(), st["streetview"].get("progress"), st["streetview"]["state"]))
            fs.after_write = hook
            stop = r.start_heartbeat(interval=0.1, deadline=1.0)
            t0 = time.monotonic()
            try:
                r.poll_once()
            finally:
                stop.set()
            took = time.monotonic() - t0
            self.assertGreater(took, 3.0)                       # the fake capture took its 3 s
            # The heartbeat kept going all along: at least a quarter of the 0.1 s beats, even on a loaded PC
            # (a strict count failed once in six full-suite runs, 2026-11-17).
            self.assertGreaterEqual(hb.writes, max(5, int(took / 0.1 * 0.25)))
            self.assertEqual(hb.docs["runners/pc"]["data"]["busyWith"], "req1")
            gaps = [b[0] - a[0] for a, b in zip(relay, relay[1:])]
            self.assertTrue(all(g >= 0.45 for g in gaps[:-2]), gaps)  # one relay write per RELAY_S (then the exit flush and the closing write)
            self.assertLessEqual(len(relay), took / 0.5 + 3)
            self.assertTrue(any(0 < (p or 0) < 1 for _, p, _ in relay))    # progress reached the request mid-run
            self.assertEqual(relay[-1][2], "done")
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual({x["key"]: x["state"] for x in d["stages"]}["streetview"], "done")

    def test_a_hung_call_does_not_stop_the_beats(self):
        with tempfile.TemporaryDirectory() as tmp:
            hb = FakeFirestore()
            block = threading.Event()
            calls = []
            real = hb.patch

            def patch(path, fields, **kw):
                calls.append(path)
                if len(calls) == 1:
                    block.wait(10)  # the first call hangs (DNS, TLS, a token refresh)
                return real(path, fields, **kw)
            hb.patch = patch
            r = runner(FakeFirestore(), tmp, hb_fs=hb)
            stop = r.start_heartbeat(interval=0.05, deadline=0.1)
            time.sleep(2.0)  # generous: thread scheduling on a busy PC
            stop.set()
            block.set()
            self.assertGreaterEqual(hb.writes, 3)

    @unittest.skipUnless(os.name == "nt", "the hang is a Windows cmd.exe one")
    def test_gcloud_token_cannot_hang(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "slow-gcloud.cmd"
            exe.write_text("@echo off\r\nping -n 30 127.0.0.1 >nul\r\necho token\r\n", encoding="ascii")
            t0 = time.monotonic()
            tok, err, ok = T.gcloud_token(str(exe), timeout=1)
            self.assertFalse(ok)
            self.assertIn("timed out", err)
            self.assertLess(time.monotonic() - t0, 15)  # subprocess.run(shell=True) waited the full 30 s here


class StageList(unittest.TestCase):
    def test_a_request_from_before_the_videos_stage_keeps_its_stages(self):
        old = [{"key": k, "label": k, "state": "done", "detail": k} for k, _ in T.STAGES if k != "videos"]
        new = T.stage_list(old)
        self.assertEqual([x["key"] for x in new], [k for k, _ in T.STAGES])
        self.assertEqual({x["key"]: x["state"] for x in new}["videos"], "pending")
        self.assertEqual({x["key"]: x["detail"] for x in new}["library"], "library")
        self.assertIsNone(T.stage_list([{"key": "bogus"}]))
        self.assertIsNone(T.stage_list(None))


class Titles(unittest.TestCase):
    def test_short_titles(self):
        self.assertEqual(T.tour_title("100 Example Street, Baltimore, Maryland, United States",
                                      "Corner Gym, 200 Sample Street, Baltimore, Maryland, United States"),
                         "100 Example Street to Corner Gym")
        self.assertEqual(T.tour_title("Mount Vernon Place, Baltimore", "Inner Harbor, Baltimore"),
                         "Mount Vernon Place to Inner Harbor")
        self.assertEqual(T.tour_title("100, Example Street, Baltimore", "Inner Harbor"), "100 Example Street to Inner Harbor")
        self.assertEqual(T.tour_title("Main Street, Springfield, Illinois", "Main Street, Shelbyville, Illinois"),
                         "Main Street, Springfield to Main Street, Shelbyville")
        self.assertEqual(T.tour_title("", "Inner Harbor"), "Start to Inner Harbor")

    def test_never_mid_word(self):
        a = "The Very Long Name Of A Place That Goes On And On Forever And Ever, Baltimore"
        b = "Another Extraordinarily Long Destination Name With Many Words, Baltimore"
        t = T.tour_title(a, b)
        self.assertLessEqual(len(t), T.TITLE_CAP)
        for half, src in zip(t.split(" to ", 1), (a, b)):
            kept = half.rstrip("…")
            self.assertTrue(src.startswith(kept))
            self.assertTrue(len(kept) == len(src.split(",")[0]) or src[len(kept)] == " ", half)
        self.assertEqual(T.cut_words("abcdefghijklmnop", 5), "abcd…")  # one long word: cut, but marked

    def test_slug(self):
        sl = T.tour_slug("100 Example Street to Corner Gym", "DYcMPaPmss5JMBrux9DA")
        self.assertEqual(sl, "100-example-street-to-corner-gym-dycmpapm")
        long = T.tour_slug("word " * 40, "abc12345XYZ")
        self.assertLessEqual(len(long), T.SLUG_CAP + 9)
        self.assertTrue(long.endswith("-abc12345"))
        self.assertNotIn("--", long)
        self.assertTrue(all(w == "word" for w in long[:-9].split("-")))  # cut at a hyphen, never mid-word

    def test_go_keeps_an_earlier_slug(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            ready_for_go(fs, tmp)
            seen = []
            r = runner(fs, tmp, rail_fn=lambda d, inp: seen.append(inp) or str(Path(d) / "rail.json"))
            (Path(tmp) / "work" / "req1").mkdir(parents=True, exist_ok=True)
            (Path(tmp) / "work" / "req1" / "job.json").write_text(json.dumps({"slug": "old-long-slug-req1"}), encoding="utf-8")
            r.poll_once()
            self.assertEqual(seen[0]["slug"], "old-long-slug-req1")
            self.assertEqual(seen[0]["title"], "A to B")


ORPHAN_TOURGEN = textwrap.dedent("""
    import json, os, sys, time
    st = sys.argv[sys.argv.index("--status") + 1]
    with open(os.path.join(os.path.dirname(st), "starts.txt"), "a") as f:
        f.write(str(os.getpid()) + "\\n")
    def put(**r):
        with open(st, "a", encoding="utf-8") as f:
            f.write(json.dumps(r) + "\\n")
    put(key="estimate", state="done", detail="est")
    put(key="streetview", state="running", detail="capturing", progress=0.0)
    for i in range(1, 11):
        time.sleep(0.15)
        put(key="streetview", state="running", detail=f"{i} of 10", progress=i / 10)
    put(key="streetview", state="done", detail="10 panos")
    for k in ("clips", "drone", "package", "upload", "library"):
        put(key=k, state="skipped" if k == "drone" else "done", detail=k)
    put(key="result", state="done", detail="slug", slug="a-to-b-req1", title="A to B")
""")


class OneTourgen(unittest.TestCase):
    """One tourgen per request: a restarted runner adopts the run it finds instead of starting another."""

    def setUp(self):
        from engine import tourroute
        self._saved = (T.RELAY_S, T.POLL_STATUS_S)
        T.RELAY_S, T.POLL_STATUS_S = 0.2, 0.05
        self._ports = mock.patch.object(tourroute, "port_open", return_value=False)
        self._ports.start()

    def tearDown(self):
        T.RELAY_S, T.POLL_STATUS_S = self._saved
        self._ports.stop()

    def rendering(self, tmp):
        """A request in rendering whose own stages are done (as a runner leaves it when killed mid-tourgen)."""
        fs = FakeFirestore()
        ready_for_go(fs, tmp, approvals={"clipsUsd": 100.0, "droneUsd": 10.0})
        runner(fs, tmp, hold=True).poll_once()  # route, stops, rail, narration; the later stages held
        d = fs.docs["tourRequests/req1"]["data"]
        self.assertEqual(d["status"], "rendering")
        w = Path(tmp) / "work" / "req1"
        (w / "job.json").write_text(json.dumps({"id": "req1", "slug": "a-to-b-req1"}), encoding="utf-8")
        root = fake_tourgen(tmp)
        (root / "engine" / "tourgen.py").write_text(ORPHAN_TOURGEN, encoding="utf-8")
        return fs, w, root

    def orphan(self, w, root):
        """A tourgen whose tourd was killed: still running, not our child."""
        return subprocess.Popen([sys.executable, "-m", "engine.tourgen", str(w / "job.json"), "--status", str(w / "status.jsonl")],
                                cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def starts(self, w):
        f = w / "starts.txt"
        return f.read_text().split() if f.exists() else []

    def test_adopts_a_live_locked_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs, w, root = self.rendering(tmp)
            orphan = self.orphan(w, root)
            T.write_lock(w, {"pid": orphan.pid, "created": T.proc_created(orphan.pid), "offset": 0, "started": "test"})
            r = runner(fs, tmp, tourgen_root=root, scan_fn=lambda jf: [])
            self.assertEqual(r.poll_once(), 1)
            orphan.wait(30)
            self.assertEqual(len(self.starts(w)), 1)  # never a second tourgen
            d = fs.docs["tourRequests/req1"]["data"]
            st = {x["key"]: x for x in d["stages"]}
            self.assertEqual(st["streetview"]["state"], "done")
            self.assertEqual(st["library"]["state"], "done")
            self.assertEqual(d["status"], "done")
            self.assertEqual(d["result"]["slug"], "a-to-b-req1")
            self.assertFalse((w / T.LOCK_NAME).exists())

    def test_adopts_an_unlocked_run_found_by_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs, w, root = self.rendering(tmp)
            orphan = self.orphan(w, root)
            r = runner(fs, tmp, tourgen_root=root, scan_fn=lambda jf: [orphan.pid])
            r.poll_once()
            orphan.wait(30)
            self.assertEqual(len(self.starts(w)), 1)
            self.assertEqual(fs.docs["tourRequests/req1"]["data"]["status"], "done")

    def test_a_stale_lock_is_taken_over(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs, w, root = self.rendering(tmp)
            dead = subprocess.Popen([sys.executable, "-c", "pass"])
            dead.wait(30)
            T.write_lock(w, {"pid": dead.pid, "created": 1, "offset": 0, "started": "long ago"})
            r = runner(fs, tmp, tourgen_root=root, scan_fn=lambda jf: [])
            r.poll_once()
            self.assertEqual(len(self.starts(w)), 1)  # started anew
            self.assertEqual(fs.docs["tourRequests/req1"]["data"]["status"], "done")
            self.assertFalse((w / T.LOCK_NAME).exists())

    def test_check_says_what_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs, w, root = self.rendering(tmp)
            r = runner(fs, tmp, tourgen_root=root, scan_fn=lambda jf: [])
            idle, lines = r.check()
            self.assertTrue(idle, lines)
            # Each local request's status as Firestore has it, a rendering one with nothing running marked stale.
            self.assertIn("requests, as Firestore has them:", lines)
            self.assertTrue(any(ln.strip().startswith("req1: rendering") and "stale" in ln for ln in lines), lines)
            (Path(tmp) / "work" / "gone1").mkdir()
            fs.docs["tourRequests/req1"]["data"].update(status="done", result={"slug": "a-to-b-req1"})
            _, lines = r.check()
            self.assertTrue(any(ln.strip().startswith("req1: done, updated ") and ln.endswith(", a-to-b-req1")
                                for ln in lines), lines)
            self.assertTrue(any(ln.strip().startswith("gone1: no request") for ln in lines), lines)
            # tourd's own queues are folders in the work dir too, not requests: never listed as one
            for q in ("flights", "insets"):
                (Path(tmp) / "work" / q).mkdir(exist_ok=True)
            _, lines = r.check()
            self.assertFalse([ln for ln in lines if ln.strip().split(":")[0] in ("flights", "insets")], lines)
            self.assertTrue(any(ln.strip().startswith("gone1: no request") for ln in lines), lines)
            fs.docs["tourRequests/req1"]["data"]["status"] = "rendering"
            orphan = self.orphan(w, root)
            try:
                T.write_lock(w, {"pid": orphan.pid, "created": T.proc_created(orphan.pid), "offset": 0, "started": "test"})
                idle, lines = r.check()
                self.assertFalse(idle)
                self.assertTrue(any("adopts" in ln and str(orphan.pid) in ln for ln in lines), lines)
                self.assertTrue(any(ln.strip().startswith("req1: rendering") and "stale" not in ln for ln in lines), lines)
            finally:
                orphan.wait(30)


class Reconcile(unittest.TestCase):
    LINES = [
        {"key": "estimate", "state": "done", "detail": "est"},
        {"key": "streetview", "state": "done", "detail": "149 panos captured"},
        {"key": "clips", "state": "running", "detail": "clips", "progress": 0.1},
        {"key": "estimate", "state": "done", "detail": "est (the second run)"},
        {"key": "clips", "state": "error", "detail": "JSONDecodeError: Extra data"},   # the second run died
        {"key": "clips", "state": "done", "detail": "26 of 148 clips (ledger $1.35)", "progress": 1.0},  # the orphan went on
        {"key": "drone", "state": "error", "detail": "chase export failed"},
        {"key": "package", "state": "done", "detail": "149 panos, 26 clips"},
        {"key": "upload", "state": "done", "detail": "354 objects"},
        {"key": "library", "state": "done", "detail": "tours/a-to-b-req1"},
        {"key": "result", "state": "done", "detail": "a-to-b-req1", "slug": "a-to-b-req1", "title": "A to B"},
    ]

    def setup_doc(self, tmp, lines, **kw):
        fs = FakeFirestore()
        stages = [{"key": k, "label": k, "state": "done" if k in T.OWN_STAGES else "pending", "detail": ""} for k, _ in T.STAGES]
        stages[5].update(state="error", detail="tourgen exited 1 at clips")
        new_request(fs, status="error", stages=stages, estimate={"clipsUsd": 7.4, "droneUsd": 1.0},
                    error={"stage": "clips", "message": "tourgen exited 1"}, **kw)
        w = Path(tmp) / "work" / "req1"
        w.mkdir(parents=True)
        (w / "status.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
        return fs

    def test_error_with_a_finished_orphan_becomes_done(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = self.setup_doc(tmp, self.LINES, approvals={"clipsUsd": 8.6, "droneUsd": 1.0})
            r = runner(fs, tmp, scan_fn=lambda jf: [])
            self.assertEqual(r.reconcile(), 1)
            d = fs.docs["tourRequests/req1"]["data"]
            st = {x["key"]: x for x in d["stages"]}
            self.assertEqual(d["status"], "done")
            self.assertIsNone(d["error"])
            self.assertEqual(st["clips"]["state"], "done")
            self.assertIn("26 of 148", st["clips"]["detail"])
            self.assertEqual(st["drone"]["state"], "error")
            self.assertEqual(d["result"], {"slug": "a-to-b-req1", "title": "A to B"})
            self.assertEqual(r.poll_once(), 0)  # done: nothing is started
            self.assertEqual(r.reconcile(), 0)  # idempotent

    def test_unapproved_paid_stage_waits(self):
        with tempfile.TemporaryDirectory() as tmp:
            lines = [x for x in self.LINES if x["key"] != "drone"] + [{"key": "drone", "state": "blocked", "detail": "needs approval"}]
            fs = self.setup_doc(tmp, lines, approvals={"clipsUsd": 8.6})
            runner(fs, tmp, scan_fn=lambda jf: []).reconcile()
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual(d["status"], "awaiting_approval")
            self.assertTrue({x["key"]: x for x in d["stages"]}["drone"]["detail"].startswith("waiting for approval"))
            self.assertEqual(d["result"]["slug"], "a-to-b-req1")

    def test_no_result_no_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = self.setup_doc(tmp, self.LINES[:6])
            self.assertEqual(runner(fs, tmp, scan_fn=lambda jf: []).reconcile(), 0)
            self.assertEqual(fs.docs["tourRequests/req1"]["data"]["status"], "error")


class Retitle(unittest.TestCase):
    def test_everywhere_slug_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = "100 Example Street, Baltimore, Maryland, United States to Corner Gym, 200 Sample Street, Baltimore, Maryland, Uni"
            slug = "100-example-street-old-slug-req1"
            fs = FakeFirestore()
            new_request(fs, status="done", result={"slug": slug, "title": old},
                        **{"from": {"text": "100 Example Street, Baltimore, Maryland, United States", "lat": LAT0, "lon": east(0)},
                           "to": {"text": "Corner Gym, 200 Sample Street, Baltimore, Maryland, United States", "lat": LAT0, "lon": east(1000)}})
            fs.put(f"tours/{slug}", {"slug": slug, "title": old, "stops": 2})
            shared = Path(tmp) / "shared"
            w = Path(tmp) / "work" / "req1"
            files = {w / "rail.json": {"slug": slug, "title": old, "samples": []},
                     w / "job.json": {"slug": slug, "title": old},
                     shared / "rails" / f"{slug}.json": {"slug": slug, "title": old, "samples": []},
                     shared / "data" / "packages" / f"{slug}-streetview" / "package.json": {"rail": {"title": old}, "panos": []},
                     shared / "data" / "web" / slug / "manifest.json": {"slug": slug, "title": old},
                     w / "tourgen" / "state.json": {"manifest": {"title": old}, "result": {"slug": slug, "title": old}}}
            for f, v in files.items():
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(json.dumps(v, indent=1 if f.name == "manifest.json" else None), encoding="utf-8")
            ups = []
            r = runner(fs, tmp, shared=shared, upload_fn=lambda sl: ups.append(sl) or {"rc": 0})
            out = r.retitle("req1")
            new = "100 Example Street to Corner Gym"
            self.assertEqual(out["title"], new)
            self.assertEqual(out["slug"], slug)
            self.assertEqual(ups, [slug])
            self.assertEqual(fs.docs[f"tours/{slug}"]["data"]["title"], new)
            self.assertEqual(fs.docs["tourRequests/req1"]["data"]["result"], {"slug": slug, "title": new})
            for f in files:
                self.assertNotIn("Uni\"", f.read_text(encoding="utf-8"), f)
                self.assertIn(new, f.read_text(encoding="utf-8"), f)
            self.assertTrue((shared / "data" / "web" / slug / "manifest.json").read_text(encoding="utf-8").startswith("{\n"))
            # The Rail tourgen compares stays identical to tourd's (place_rail ignores only createdAt).
            self.assertEqual(json.loads((w / "rail.json").read_text(encoding="utf-8")),
                             json.loads((shared / "rails" / f"{slug}.json").read_text(encoding="utf-8")))
            self.assertEqual(r.retitle("req1")["files"], [])  # idempotent


class RankerOptIn(unittest.TestCase):
    """A request may opt in to the grades ranker (field ranker: "grades"); rankerInfo says what ranked it."""

    def setUp(self):
        import json as _json
        from engine import decisionrank as D
        from engine import graderank as G
        self.G, self.D, self.json = G, D, _json
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = D.DayLedger(Path(self.tmp.name) / "ledger.json")
        self.calls = []
        self.p = [mock.patch.object(G, "CACHE", Path(self.tmp.name) / "grades"),
                  mock.patch.object(S, "get_ranker", side_effect=lambda prefer=None: KEYWORD),
                  mock.patch.object(K, "get_ranker", side_effect=lambda prefer=None: KEYWORD)]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in self.p:
            p.stop()
        self.tmp.cleanup()

    def http(self, url, body, headers):
        import re
        self.calls.append(body)
        prompt = body["contents"][0]["parts"][0]["text"]
        if "You annotate one place" in prompt:
            title = re.search(r'\(title: "(.*)"\)', prompt).group(1)
            text = self.json.dumps({"what": f"{title} is a place."})
        else:
            v = [{"candidate_id": lab, "rationale": f"{t} bears on it", "grade": "A" if "Monument" in t else "D"}
                 for lab, t in re.findall(r"^# (C\d{3})\n\[[^\]]*\] (.*)$", prompt, flags=re.M)]
            text = self.json.dumps({"visitor_wants": "w", "verdicts": v})
        return 200, {"candidates": [{"content": {"parts": [{"text": text}]}}],
                     "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 100}}

    def run_req(self, fs, key="KEY", ranker=None, **kw):
        r = runner(fs, self.tmp.name, ranker=ranker)   # None: the runner's own default (grades)
        r.grades_api = lambda: self.G.Gemini(key=key, http=self.http)
        r.grades_spend = lambda prev: self.G.Spend(self.ledger, start_usd=prev)
        r.grades_texts = lambda c: (f"Place: {c['title']}\n\n{c.get('text') or c['title']}", "article")
        r.poll_once()
        return r, fs.docs["tourRequests/req1"]["data"]

    def test_opt_in_and_reask_from_the_cache(self):
        fs = FakeFirestore()
        new_request(fs, ranker="grades")
        stages = []
        fs.after_write = lambda path, f: stages.append(f["progress"]) if f.get("progress") else None
        r, d = self.run_req(fs)
        fs.after_write = None
        self.assertIn("grading", [x["stage"] for x in stages])
        self.assertRegex(next(x["note"] for x in stages if x["stage"] == "grading"), r"^grading \d+ places$")
        ri = d["rankerInfo"]
        self.assertEqual((ri["used"], ri["asked"], ri["fallback"], ri["model"]), ("grades", "grades", None, self.G.MODEL))
        self.assertGreater(ri["usd"], 0)
        top = d["candidates"][0]
        self.assertIn("Monument", top["title"])
        self.assertEqual(len(top["grades"]), 2)
        self.assertTrue(top["whyFromModel"])
        self.assertEqual(top["sourceBlurb"] != top["blurb"], True)
        n, spent = len(self.calls), self.ledger.used()
        fs.docs["tourRequests/req1"]["data"]["status"] = "candidates_requested"   # "Ask again", same theme
        r2, d2 = self.run_req(fs)
        self.assertEqual(len(self.calls), n)                                      # nothing asked again
        self.assertEqual(self.ledger.used(), spent)
        self.assertEqual(d2["rankerInfo"]["usd"], ri["usd"])                      # the request's total, unchanged

    def test_absent_or_unknown_is_the_default_now_grades(self):
        for asked in (None, "decisions", "GRADES"):
            fs = FakeFirestore()
            new_request(fs, **({"ranker": asked} if asked else {}))
            with mock.patch.dict(os.environ, {"JE_STOP_RANKER": ""}):
                r, d = self.run_req(fs)
            ri = d["rankerInfo"]
            self.assertEqual((ri["used"], ri["asked"], ri["fallback"], ri["model"]), ("grades", asked, None, self.G.MODEL))
            self.assertTrue(any("grades" in c for c in d["candidates"]))

    def test_env_turns_the_default_off_but_an_opt_in_still_grades(self):
        for env in ("embed", "minilm", "nonsense"):
            fs = FakeFirestore()
            new_request(fs)
            with mock.patch.dict(os.environ, {"JE_STOP_RANKER": env}):
                r, d = self.run_req(fs)
            self.assertEqual((d["rankerInfo"]["used"], d["rankerInfo"]["usd"], d["rankerInfo"]["model"]),
                             ("minilm", 0.0, None), env)
        self.assertEqual(self.calls, [])
        fs = FakeFirestore()
        new_request(fs, ranker="grades")
        with mock.patch.dict(os.environ, {"JE_STOP_RANKER": "embed"}):
            r, d = self.run_req(fs)
        self.assertEqual(d["rankerInfo"]["used"], "grades")

    def test_a_handed_in_ranker_is_the_default(self):
        fs = FakeFirestore()
        new_request(fs)
        with mock.patch.dict(os.environ, {"JE_STOP_RANKER": ""}):
            r, d = self.run_req(fs, ranker=KEYWORD)
        self.assertEqual((d["rankerInfo"]["used"], d["rankerInfo"]["usd"]), ("minilm", 0.0))
        self.assertEqual(self.calls, [])

    def test_minilm_asked_for(self):
        fs = FakeFirestore()
        new_request(fs, ranker="minilm")
        r, d = self.run_req(fs)
        self.assertEqual((d["rankerInfo"]["used"], d["rankerInfo"]["asked"]), ("minilm", "minilm"))

    def test_caps_fall_back_to_minilm(self):
        self.ledger.add(self.ledger.cap - 0.00001, 1)
        fs = FakeFirestore()
        new_request(fs, ranker="grades")
        r, d = self.run_req(fs)
        self.assertEqual((d["rankerInfo"]["used"], d["rankerInfo"]["fallback"]), ("minilm", "day-cap"))
        self.assertEqual(d["status"], "candidates_ready")                         # never blocks the suggestion
        self.assertEqual(self.calls, [])

    def test_the_request_cap_counts_earlier_asks(self):
        fs = FakeFirestore()
        new_request(fs, ranker="grades")
        r = runner(fs, self.tmp.name)
        (Path(self.tmp.name) / "work" / "req1").mkdir(parents=True)
        (Path(self.tmp.name) / "work" / "req1" / "ranker-spend.json").write_text('{"usd": 0.2499}', encoding="utf-8")
        r, d = self.run_req(fs)
        self.assertEqual((d["rankerInfo"]["used"], d["rankerInfo"]["fallback"]), ("minilm", "cap"))
        self.assertEqual(d["rankerInfo"]["usd"], 0.2499)
        self.assertEqual(self.calls, [])

    def test_no_key(self):
        fs = FakeFirestore()
        new_request(fs, ranker="grades")
        with mock.patch.object(self.G, "secret", side_effect=LookupError("GEMINI_API_KEY is not set")):
            r, d = self.run_req(fs, key=None)
        self.assertEqual((d["rankerInfo"]["used"], d["rankerInfo"]["fallback"]), ("minilm", "no-key"))


class Progress(unittest.TestCase):
    """request.progress {stage, done, total, note} while the candidates are built: at most every 5 s, a stage's
    first and last note always, cleared at candidates_ready; a changed request stops the gather."""

    def source(self, t, hook=None):
        def src(route, width, progress=None):
            for i in range(1, 11):
                t[0] += 1.0
                progress("osm", i, 10, f"OpenStreetMap {i} of 10 areas")
                if hook:
                    hook(i)
            return fixture_source(route, width)
        return src

    def test_written_throttled_and_cleared(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            new_request(fs)
            seen = []
            fs.after_write = lambda path, fields: seen.append(fields["progress"]) if "progress" in fields else None
            t = [0.0]
            r = runner(fs, tmp, clock=lambda: t[0], sources=[("fixture", self.source(t))])
            r.poll_once()
            d = fs.docs["tourRequests/req1"]["data"]
            notes = [x for x in seen if x]
            self.assertEqual([x["done"] for x in notes if x["stage"] == "osm"], [1, 6, 10])
            self.assertEqual(notes[0], {"stage": "osm", "done": 1, "total": 10, "note": "OpenStreetMap 1 of 10 areas"})
            self.assertEqual(notes[-1]["stage"], "osm")          # the free ranker takes a second: no note
            self.assertIsNone(seen[-1])                       # cleared with candidates_ready
            self.assertEqual((d["status"], d["progress"]), ("candidates_ready", None))

    def test_a_changed_request_stops_the_gather(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            new_request(fs)
            t, reached = [0.0], []

            def hook(i):
                reached.append(i)
                if i == 2:   # the web app sends a new prompt while OpenStreetMap is being read
                    fs.docs["tourRequests/req1"]["data"].update(prompt="only churches", updatedAt="2026-11-12T00:00:05Z")
                    fs.docs["tourRequests/req1"]["ut"] = fs._ut()
            r = runner(fs, tmp, clock=lambda: t[0], sources=[("fixture", self.source(t, hook))])
            r.poll_once()
            self.assertLess(max(reached), 10)                 # it stopped at the next progress write
            self.assertEqual(fs.docs["tourRequests/req1"]["data"]["status"], "candidates_requested")


RECORDING_TOURGEN = textwrap.dedent("""
    import json, os, sys, time
    d = os.path.dirname(sys.argv[sys.argv.index("--status") + 1])
    with open(os.path.join(d, "starts.txt"), "a") as f:
        f.write(json.dumps(sys.argv[1:]) + "\\n")
    if "--review-only" in sys.argv:
        out = sys.argv[sys.argv.index("--review-only") + 1]
        json.dump({"routeM": 1234, "streetview": [{"key": "full"}], "from": "tourgen"}, open(out, "w"))
        sys.exit(0)
    st = sys.argv[sys.argv.index("--status") + 1]
    def put(**r):
        with open(st, "a", encoding="utf-8") as f:
            f.write(json.dumps(r) + "\\n")
    for k in ("streetview", "clips", "drone", "package", "upload", "library"):
        put(key=k, state="skipped" if k == "drone" else "done", detail=k)
    put(key="result", slug="a-to-b-req1", title="A to B")
""")

# The estimate's metadata walk over a long route: no status line for minutes, and a child of its own.
WALKING_TOURGEN = textwrap.dedent("""
    import os, subprocess, sys, time
    d = os.path.dirname(sys.argv[sys.argv.index("--status") + 1])
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    open(os.path.join(d, "pids.txt"), "w").write(f"{os.getpid()} {child.pid}")
    time.sleep(120)
""")


def alive(pid):
    return T.proc_created(pid) is not None


class ReviewResume(unittest.TestCase):
    """review_requested -> review_ready computes only the estimate; Go carries the options; a cancel stops the
    request's tourgen and its children; resume_requested keeps every done stage and buys nothing again."""

    def setUp(self):
        from engine import tourroute
        self._saved = (T.RELAY_S, T.POLL_STATUS_S, T.CANCEL_CHECK_S, T.STOP_WAIT_S)
        T.RELAY_S, T.POLL_STATUS_S, T.CANCEL_CHECK_S, T.STOP_WAIT_S = 0.2, 0.05, 0.2, 15.0
        self._ports = mock.patch.object(tourroute, "port_open", return_value=False)
        self._ports.start()

    def tearDown(self):
        T.RELAY_S, T.POLL_STATUS_S, T.CANCEL_CHECK_S, T.STOP_WAIT_S = self._saved
        self._ports.stop()

    def root(self, tmp, src=RECORDING_TOURGEN):
        root = fake_tourgen(tmp)
        (root / "engine" / "tourgen.py").write_text(src, encoding="utf-8")
        return root

    def starts(self, tmp):
        p = Path(tmp) / "work" / "req1" / "starts.txt"
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []

    def at_review(self, fs, tmp):
        sel = ready_for_go(fs, tmp)
        fs.docs["tourRequests/req1"]["data"]["status"] = "review_requested"
        fs.docs["tourRequests/req1"]["ut"] = fs._ut()
        return sel

    def test_review_computes_the_estimate_and_nothing_else(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            self.at_review(fs, tmp)
            calls = []
            r = runner(fs, tmp, tourgen_root=self.root(tmp), rail_fn=lambda d, i: calls.append("rail"),
                       narr_fn=lambda s, d: calls.append("narration") or [])
            r.poll_once()
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual(d["status"], "review_ready")
            self.assertEqual({k: v for k, v in d["review"].items() if k not in ("routeBuilt", "stops", "plan")},
                             {"routeM": 1234, "streetview": [{"key": "full"}], "from": "tourgen"})
            self.assertEqual(d["review"]["routeBuilt"]["lengthM"], d["routeBuilt"]["lengthM"])  # the built route, shown
            self.assertEqual(calls, [])                                     # no Rail, no narration
            self.assertNotIn("stages", d)
            self.assertIsNone(d.get("progress"))
            starts = self.starts(tmp)
            self.assertEqual(len(starts), 1)
            self.assertIn("--review-only", starts[0])                       # the estimate only, never a run
            go = json.loads((Path(tmp) / "work" / "req1" / "route-go.json").read_text(encoding="utf-8"))
            self.assertEqual(go["stopIds"], sorted(d["selectedStopIds"]))
            self.assertFalse((Path(tmp) / "work" / "req1" / "tourgen.lock").exists())

    def test_review_stub_until_tourgen_has_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            self.at_review(fs, tmp)
            r = runner(fs, tmp, tourgen_root=fake_tourgen(tmp))             # its tourgen has no --review-only
            r.poll_once()
            rv = fs.docs["tourRequests/req1"]["data"]["review"]
            self.assertEqual(set(rv), {"routeM", "rough", "allowance", "streetview", "clips", "drone", "timeMin", "routeBuilt",
                                       "stops", "plan"})
            self.assertEqual([x["key"] for x in rv["streetview"]], ["full", "sparse", "stops"])
            self.assertEqual(set(rv["streetview"][0]), {"key", "spacingM", "panos", "newLoads", "withinFree", "overUsd"})
            self.assertTrue(rv["streetview"][2]["requiresDrone"])               # Stops only, drone-led: the Ride default
            self.assertIn("stops", rv["timeMin"])
            self.assertEqual(set(rv["allowance"]), {"used", "freeLeft", "stopAt", "resetsOn"})
            self.assertEqual(set(rv["drone"]), {"flightMin", "usd", "ratePerHourUsd", "note"})
            self.assertTrue(rv["rough"])
            self.assertEqual(self.starts(tmp), [])

    def test_review_from_tourreview_when_the_checkout_has_it(self):
        """With engine/tourreview.py in the tourgen checkout the review is worker2's (clipsExtra and droneExtra are
        its own timeMin keys), and still nothing is started."""
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            self.at_review(fs, tmp)
            root = fake_tourgen(tmp)
            (Path(root) / "engine").mkdir(parents=True, exist_ok=True)
            (Path(root) / "engine" / "tourreview.py").write_text("# present\n", encoding="utf-8")
            r = runner(fs, tmp, tourgen_root=root)
            r.poll_once()
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual(d["status"], "review_ready")
            rv = d["review"]
            self.assertEqual([x["key"] for x in rv["streetview"]], ["full", "sparse", "stops"])
            self.assertIn("clipsExtra", rv["timeMin"])
            self.assertIn("droneExtra", rv["timeMin"])
            self.assertEqual(rv["clips"]["onlyWith"], ["full"])
            self.assertEqual(self.starts(tmp), [])

    def test_go_with_options_and_without(self):
        for options, drone_flag in ((None, False), ({"streetview": "sparse", "clips": False, "drone": False}, True)):
            with tempfile.TemporaryDirectory() as tmp:
                fs = FakeFirestore()
                ready_for_go(fs, tmp, **({} if options is None else {}))
                if options:
                    fs.docs["tourRequests/req1"]["data"]["options"] = options
                r = runner(fs, tmp, tourgen_root=self.root(tmp))
                r.poll_once()
                job = json.loads((Path(tmp) / "work" / "req1" / "job.json").read_text(encoding="utf-8"))
                self.assertEqual(job["options"], options)
                self.assertEqual("--no-drone" in self.starts(tmp)[0], drone_flag)
                d = fs.docs["tourRequests/req1"]["data"]
                self.assertEqual(d["status"], "done")

    def test_a_ride_without_options_keeps_its_old_meaning(self):
        """A Ride is drone-led by default since 2026-11-21, but the app states it in every new Go's options; a
        request without options (made before options existed) stays a full tour, so an older Ride resumed or
        re-run is not turned drone-led under it."""
        ride = {"from": {"text": "A"}, "to": {"text": "B"}, "mode": "ride"}
        self.assertIsNone(T.clean(ride)["options"])
        self.assertEqual(T.clean({**ride, "options": {"streetview": "stops", "clips": False, "drone": True}})["options"],
                         {"streetview": "stops", "clips": False, "drone": True})
        with self.assertRaises(T.BadRequest):
            T.clean({**ride, "options": {"streetview": "stops", "drone": False}})  # drone-led needs its film

    def test_bad_options_are_an_error(self):
        for bad in ({"streetview": "dense"}, {"clips": "yes"}, ["full"], {"droneCruiseMps": 30}, {"droneCruiseMps": 2},
                    {"droneCruiseMps": "fast"}, {"droneCruiseMps": True}):
            with self.assertRaises(T.BadRequest, msg=bad):
                T.clean({"from": {"text": "A"}, "to": {"text": "B"}, "mode": "walk", "options": bad})

    def test_the_drone_cruise_option_passes_through(self):
        req = T.clean({"from": {"text": "A"}, "to": {"text": "B"}, "mode": "ride", "options": {"droneCruiseMps": 12}})
        self.assertEqual(req["options"], {"streetview": "full", "clips": True, "drone": True, "droneCruiseMps": 12.0})
        req = T.clean({"from": {"text": "A"}, "to": {"text": "B"}, "mode": "ride", "options": {"drone": True}})
        self.assertNotIn("droneCruiseMps", req["options"])

    def test_cancel_stops_a_tourgen_and_its_child(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            ready_for_go(fs, tmp)
            d = Path(tmp) / "work" / "req1"
            d.mkdir(parents=True, exist_ok=True)
            (d / "status.jsonl").write_text("", encoding="utf-8")
            root = self.root(tmp, WALKING_TOURGEN)
            proc = subprocess.Popen([sys.executable, "-m", "engine.tourgen", str(d / "job.json"), "--status",
                                     str(d / "status.jsonl")], cwd=root)
            T.write_lock(d, {"pid": proc.pid, "created": T.proc_created(proc.pid), "offset": 0})
            for _ in range(100):
                if (d / "pids.txt").exists() and (d / "pids.txt").read_text().strip():
                    break
                time.sleep(0.05)
            parent, child = map(int, (d / "pids.txt").read_text().split())
            # another runner's run, cancelled: this runner finds the lock and stops it before saying cancelled
            fs.docs["tourRequests/req1"]["data"].update(status="rendering", cancel=True,
                                                        runner={"host": "other", "at": "2026-11-12T00:00:00Z"})
            r = runner(fs, tmp, tourgen_root=root)
            r.poll_once()
            proc.wait(10)
            self.assertFalse(alive(parent))
            self.assertFalse(alive(child))
            self.assertFalse((d / T.LOCK_NAME).exists())
            self.assertEqual(fs.docs["tourRequests/req1"]["data"]["status"], "cancelled")

    def test_cancel_during_the_estimate_walk_stops_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            ready_for_go(fs, tmp)
            root = self.root(tmp, WALKING_TOURGEN)
            d = Path(tmp) / "work" / "req1"

            def hook(path, fields):  # the tap on Cancel once tourgen is walking
                if (d / "pids.txt").exists() and (d / "pids.txt").read_text().strip():
                    fs.docs[path]["data"]["cancel"] = True
                    fs.docs[path]["ut"] = fs._ut()
                    fs.after_write = None
            fs.after_write = hook
            r = runner(fs, tmp, tourgen_root=root)
            t0 = time.monotonic()
            with mock.patch.object(T, "KEEPALIVE_S", 0.1):              # writes keep coming while it walks
                r.poll_once()
            self.assertLess(time.monotonic() - t0, 30)
            parent, child = map(int, (d / "pids.txt").read_text().split())
            self.assertFalse(alive(parent))
            self.assertFalse(alive(child))
            self.assertFalse((d / T.LOCK_NAME).exists())
            self.assertEqual(fs.docs["tourRequests/req1"]["data"]["status"], "cancelled")

    def cancelled_mid_run(self, fs, tmp):
        sel = ready_for_go(fs, tmp)
        d = Path(tmp) / "work" / "req1"
        d.mkdir(parents=True, exist_ok=True)
        (d / "stops.json").write_text(json.dumps([{"id": i} for i in sel]), encoding="utf-8")
        done = ("route", "stops", "rail", "narration", "videos", "streetview")
        stages = [{"key": k, "label": lab, "state": "done" if k in done else "skipped",
                   "detail": "ok" if k in done else "cancelled"} for k, lab in T.STAGES]
        (d / "state.json").write_text(json.dumps({"id": "req1", "stages": {
            "streetview": {"state": "done", "detail": "105 panos"}, "clips": {"state": "skipped", "detail": "cancelled"},
            "package": {"state": "skipped", "detail": "cancelled"}}}), encoding="utf-8")
        fs.docs["tourRequests/req1"]["data"].update(status="cancelled", cancel=True, stages=stages)
        fs.docs["tourRequests/req1"]["ut"] = fs._ut()
        return d

    def resume(self, fs, cancel=True):
        fs.docs["tourRequests/req1"]["data"].update(status="resume_requested", cancel=cancel,
                                                    updatedAt="2026-11-12T01:00:00Z")
        fs.docs["tourRequests/req1"]["ut"] = fs._ut()

    def test_resume_keeps_done_stages_and_buys_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            d = self.cancelled_mid_run(fs, tmp)
            calls = []
            root = fake_tourgen(tmp)                                        # no --review-only yet: the stub
            r = runner(fs, tmp, tourgen_root=root, rail_fn=lambda d, i: calls.append("rail"),
                       narr_fn=lambda s, d: calls.append("narration") or [])
            self.resume(fs, cancel=True)                                    # the stale flag: cleared by the runner
            r.poll_once()
            data = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual((data["status"], data["cancel"]), ("review_ready", False))
            st = {s["key"]: s["state"] for s in data["stages"]}
            self.assertEqual([st[k] for k in ("route", "stops", "rail", "narration", "videos", "streetview")], ["done"] * 6)
            self.assertEqual([st[k] for k in ("clips", "drone", "package", "upload", "library")], ["pending"] * 5)
            tg = json.loads((d / "state.json").read_text(encoding="utf-8"))["stages"]
            self.assertEqual(set(tg), {"streetview"})                       # tourgen does the rest, keeps its panos
            self.assertEqual((calls, self.starts(tmp)), ([], []))
            # Go with the same stops: the done stages stay done; only tourgen's stages run
            data.update(status="go_requested", updatedAt="2026-11-12T01:05:00Z")
            fs.docs["tourRequests/req1"]["ut"] = fs._ut()
            (root / "engine" / "tourgen.py").write_text(RECORDING_TOURGEN, encoding="utf-8")
            r2 = runner(fs, tmp, tourgen_root=root, rail_fn=lambda d, i: calls.append("rail"),
                        narr_fn=lambda s, d: calls.append("narration") or [])
            r2.poll_once()
            self.assertEqual(calls, [])
            self.assertEqual(fs.docs["tourRequests/req1"]["data"]["status"], "done")

    def test_a_rail_made_by_an_older_stop_placement_is_made_again_on_the_go_after_a_resume(self):
        # engine/rail.py SNAP_RULE 2 (2026-11-19): a rail.json without it placed its stops up to 85 m short; the Go
        # after a resume writes the rail again (narration and videos, which do not read a stop's s, stay done).
        from engine.rail import SNAP_RULE
        for rule, rerun in ((None, True), (SNAP_RULE, False)):
            with tempfile.TemporaryDirectory() as tmp:
                fs = FakeFirestore()
                d = self.cancelled_mid_run(fs, tmp)
                (d / "rail.json").write_text(json.dumps({"stops": [], **({"snapRule": rule} if rule else {})}),
                                             encoding="utf-8")
                calls = []
                root = fake_tourgen(tmp)
                r = runner(fs, tmp, tourgen_root=root, rail_fn=lambda d_, i: calls.append("rail"),
                           narr_fn=lambda s_, d_: calls.append("narration") or [])
                self.resume(fs, cancel=True)
                r.poll_once()
                data = fs.docs["tourRequests/req1"]["data"]
                data.update(status="go_requested", updatedAt="2026-11-12T01:05:00Z")
                fs.docs["tourRequests/req1"]["ut"] = fs._ut()
                (root / "engine" / "tourgen.py").write_text(RECORDING_TOURGEN, encoding="utf-8")

                def rail(d_, i):
                    calls.append("rail")
                    (Path(d_) / "rail.json").write_text(json.dumps({"stops": [], "snapRule": SNAP_RULE}), encoding="utf-8")
                    return str(Path(d_) / "rail.json")
                r2 = runner(fs, tmp, tourgen_root=root, rail_fn=rail, narr_fn=lambda s_, d_: calls.append("narration") or [])
                r2.poll_once()
                self.assertEqual(calls, ["rail"] if rerun else [], rule)

    def test_resume_of_a_cancel_before_the_stops(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            new_request(fs)
            runner(fs, tmp).poll_once()
            cands = fs.docs["tourRequests/req1"]["data"]["candidates"]
            fs.docs["tourRequests/req1"]["data"].update(status="cancelled", cancel=True)
            self.resume(fs, cancel=False)                                   # the app cleared it this time
            runner(fs, tmp).poll_once()
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual((d["status"], d["cancel"]), ("candidates_ready", False))
            self.assertEqual(d["candidates"], cands)

    def test_cancel_and_resume_twice(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            self.cancelled_mid_run(fs, tmp)
            r = runner(fs, tmp, tourgen_root=fake_tourgen(tmp))
            self.resume(fs)
            r.poll_once()
            self.assertEqual(fs.docs["tourRequests/req1"]["data"]["status"], "review_ready")
            fs.docs["tourRequests/req1"]["data"]["cancel"] = True           # cancelled again at the review
            fs.docs["tourRequests/req1"]["ut"] = fs._ut()
            r.poll_once()
            self.assertEqual(fs.docs["tourRequests/req1"]["data"]["status"], "cancelled")
            self.resume(fs)
            r.poll_once()
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual((d["status"], d["cancel"]), ("review_ready", False))
            self.assertEqual({s["key"]: s["state"] for s in d["stages"]}["rail"], "done")


class NewSlug(unittest.TestCase):
    """Stops changed after a capture: a fresh slug and run folder; the old slug's folder, Rail and captures are left
    as they are. Stops unchanged: the same slug, the done stages kept."""

    def setUp(self):
        from engine import tourroute
        self._saved = (T.RELAY_S, T.POLL_STATUS_S)
        T.RELAY_S, T.POLL_STATUS_S = 0.2, 0.05
        self._ports = mock.patch.object(tourroute, "port_open", return_value=False)
        self._ports.start()

    def tearDown(self):
        T.RELAY_S, T.POLL_STATUS_S = self._saved
        self._ports.stop()

    def first_tour(self, fs, tmp, calls):
        ready_for_go(fs, tmp)
        root = fake_tourgen(tmp)
        (root / "engine" / "tourgen.py").write_text(RECORDING_TOURGEN, encoding="utf-8")
        shared = Path(tmp) / "shared"
        mk = lambda: runner(fs, tmp, tourgen_root=root, shared=shared,                      # noqa: E731
                            rail_fn=lambda d, i: calls.append(("rail", i["slug"])) or str(Path(d) / "rail.json"))
        mk().poll_once()
        d = Path(tmp) / "work" / "req1"
        slug = json.loads((d / "job.json").read_text(encoding="utf-8"))["slug"]
        self.assertEqual(fs.docs["tourRequests/req1"]["data"]["status"], "done")
        return d, shared, slug, mk

    def again(self, fs, sel):
        fs.docs["tourRequests/req1"]["data"].update(status="go_requested", selectedStopIds=sel,
                                                    updatedAt="2026-11-12T02:00:00Z")
        fs.docs["tourRequests/req1"]["ut"] = fs._ut()

    def test_stops_changed_after_a_capture_get_a_new_slug(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs, calls = FakeFirestore(), []
            d, shared, slug, mk = self.first_tour(fs, tmp, calls)
            (shared / "rails").mkdir(parents=True)
            (shared / "rails" / f"{slug}.json").write_text('{"slug": "%s"}' % slug, encoding="utf-8")   # captured
            before = {p.name: p.read_bytes() for p in d.iterdir() if p.is_file() and p.name not in ("slug.json",)}
            sel = fs.docs["tourRequests/req1"]["data"]["selectedStopIds"][:-1]                          # one stop fewer
            self.again(fs, sel)
            mk().poll_once()
            data = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual(data["status"], "done")                                                   # no error
            rec = json.loads((d / "slug.json").read_text(encoding="utf-8"))
            new = rec["slug"]
            self.assertNotEqual(new, slug)
            self.assertTrue(new.startswith(slug + "-"))                                                # same title
            self.assertEqual(rec["previous"][0]["slug"], slug)
            job = json.loads((d / "runs" / new / "job.json").read_text(encoding="utf-8"))
            self.assertEqual((job["slug"], job["workDir"]), (new, str(d / "runs" / new)))
            self.assertEqual(json.loads((d / "job.json").read_text(encoding="utf-8"))["slug"], slug)   # old run intact
            self.assertEqual((d / "status.jsonl").read_bytes(), before["status.jsonl"])
            self.assertEqual((shared / "rails" / f"{slug}.json").read_text(encoding="utf-8"), '{"slug": "%s"}' % slug)
            self.assertEqual(calls[-1], ("rail", new))                                                  # a Rail for the new stops
            self.assertEqual(T.Runner(fs, work=Path(tmp) / "work").known_slug("req1"), new)

    def test_stops_unchanged_keep_the_slug_and_the_done_stages(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs, calls = FakeFirestore(), []
            d, shared, slug, mk = self.first_tour(fs, tmp, calls)
            (shared / "rails").mkdir(parents=True)
            (shared / "rails" / f"{slug}.json").write_text('{"slug": "%s"}' % slug, encoding="utf-8")
            n = len(calls)
            self.again(fs, fs.docs["tourRequests/req1"]["data"]["selectedStopIds"])
            mk().poll_once()
            self.assertEqual(fs.docs["tourRequests/req1"]["data"]["status"], "done")
            self.assertEqual(len(calls), n)                                                             # no new Rail
            self.assertFalse((d / "runs").exists())
            self.assertEqual(json.loads((d / "job.json").read_text(encoding="utf-8"))["slug"], slug)

    def test_stops_changed_before_any_capture_keep_the_slug(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs, calls = FakeFirestore(), []
            d, shared, slug, mk = self.first_tour(fs, tmp, calls)                                       # no Rail placed
            (d / "state.json").unlink(missing_ok=True)
            sel = fs.docs["tourRequests/req1"]["data"]["selectedStopIds"][:-1]
            self.again(fs, sel)
            mk().poll_once()
            self.assertFalse((d / "runs").exists())
            self.assertEqual(json.loads((d / "job.json").read_text(encoding="utf-8"))["slug"], slug)


DRONE_LED_TOURGEN = textwrap.dedent("""
    import json, sys
    job = json.load(open(sys.argv[1], encoding="utf-8"))
    st = sys.argv[sys.argv.index("--status") + 1]
    def put(**r):
        with open(st, "a", encoding="utf-8") as f:
            f.write(json.dumps(r) + "\\n")
    put(key="streetview", state="done", detail="panoramas at 4 stops")
    put(key="clips", state="skipped", detail="no clips")
    got = float((job.get("approvals") or {}).get("droneUsd") or 0)
    if got < 1.0:
        put(key="drone", state="blocked", detail="needs approval of $1.00; queued for the manager", needUsd=1.0)
    else:
        put(key="drone", state="blocked", detail="chase path written; queued for the manager")
    for k in ("package", "upload", "library"):
        put(key=k, state="done", detail=k)
    put(key="result", slug=job["slug"], title=job["title"])
""")


class DroneLed(unittest.TestCase):
    """options.streetview "stops": panoramas only at the stops, the drone film between them."""

    BASE = {"from": {"text": "A"}, "to": {"text": "B"}, "mode": "walk"}

    def setUp(self):
        from engine import tourroute
        self._saved = (T.RELAY_S, T.POLL_STATUS_S)
        T.RELAY_S, T.POLL_STATUS_S = 0.2, 0.05
        self._ports = mock.patch.object(tourroute, "port_open", return_value=False)
        self._ports.start()

    def tearDown(self):
        T.RELAY_S, T.POLL_STATUS_S = self._saved
        self._ports.stop()

    def test_validation(self):
        o = T.clean({**self.BASE, "options": {"streetview": "stops", "drone": True}})["options"]
        self.assertEqual((o["streetview"], o["clips"], o["drone"]), ("stops", False, True))
        for bad, says in (({"streetview": "stops", "drone": False}, "A drone-led tour needs the drone film"),
                          ({"streetview": "stops", "drone": True, "clips": True}, "Clips need full Street View"),
                          ({"streetview": "sparse", "clips": True}, "Clips need full Street View"),
                          ({"streetview": "aerial"}, "full, sparse or stops")):
            with self.assertRaises(T.BadRequest) as e:
                T.clean({**self.BASE, "options": bad})
            self.assertIn(says, str(e.exception))
        self.assertFalse(T.clean({**self.BASE, "options": {"streetview": "sparse"}})["options"]["clips"])
        self.assertTrue(T.clean({**self.BASE, "options": {"streetview": "full"}})["options"]["clips"])
        o = T.clean({**self.BASE, "options": {"streetview": "stops", "drone": True, "droneCruiseMps": 12}})["options"]
        self.assertEqual(o["droneCruiseMps"], 12)

    def go(self, tmp, fs, options, approvals=None, skip=None):
        ready_for_go(fs, tmp)
        fs.docs["tourRequests/req1"]["data"].update(options=options, **({"approvals": approvals} if approvals else {}),
                                                    **({"skipStages": skip} if skip else {}))
        root = fake_tourgen(tmp)
        (root / "engine" / "tourgen.py").write_text(DRONE_LED_TOURGEN, encoding="utf-8")
        runner(fs, tmp, tourgen_root=root).poll_once()
        d = fs.docs["tourRequests/req1"]["data"]
        return d, {s["key"]: s for s in d["stages"]}

    def test_waits_for_the_flight_instead_of_finishing_without_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            d, st = self.go(tmp, fs, {"streetview": "stops", "drone": True}, approvals={"droneUsd": 1.0},
                            skip=["drone"])                                  # "Continue without" is not taken
            self.assertIs(d["droneRequired"], True)
            self.assertEqual(d["status"], "waiting_for_drone")
            self.assertEqual(st["drone"]["detail"], "waiting for the drone flight: the tour cannot finish without it")
            self.assertNotIn("result", d)                                    # never "done" without the film

    def test_waits_for_approval_of_the_flight(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            d, st = self.go(tmp, fs, {"streetview": "stops", "drone": True})
            self.assertEqual(d["status"], "awaiting_approval")
            self.assertEqual(st["drone"]["needUsd"], 1.0)
            self.assertIn("the tour cannot finish without the drone film", st["drone"]["detail"])
            self.assertTrue(st["drone"]["detail"].startswith("waiting for approval of $1.00"))  # Approve resumes it

    def test_a_full_or_sparse_tour_is_unchanged(self):
        for sv in ("full", "sparse"):
            with tempfile.TemporaryDirectory() as tmp:
                fs = FakeFirestore()
                d, st = self.go(tmp, fs, {"streetview": sv, "clips": False, "drone": True}, approvals={"droneUsd": 1.0})
                self.assertNotIn("droneRequired", d)
                self.assertEqual(d["status"], "done")                        # finished without a film, as before
                self.assertEqual(st["drone"]["state"], "blocked")


class VideosReopen(unittest.TestCase):
    """A videos stage skipped as "no video source" runs on the next Go once a source is configured (onebrowser
    was switched on after the request first ran); other skips are kept."""

    def setUp(self):
        from engine import tourroute
        self._ports = mock.patch.object(tourroute, "port_open", return_value=False)
        self._ports.start()

    def tearDown(self):
        self._ports.stop()

    def cancelled(self, fs, tmp, videos_detail):
        sel = ready_for_go(fs, tmp)
        d = Path(tmp) / "work" / "req1"
        d.mkdir(parents=True, exist_ok=True)
        (d / "stops.json").write_text(json.dumps([{"id": i} for i in sel]), encoding="utf-8")
        stages = []
        for k, lab in T.STAGES:
            if k in ("route", "stops", "rail", "narration"):
                stages.append({"key": k, "label": lab, "state": "done", "detail": "ok"})
            elif k == "videos":
                stages.append({"key": k, "label": lab, "state": "skipped", "detail": videos_detail})
            else:
                stages.append({"key": k, "label": lab, "state": "skipped", "detail": "cancelled"})
        fs.docs["tourRequests/req1"]["data"].update(status="resume_requested", cancel=False, stages=stages,
                                                    updatedAt="2026-11-12T01:00:00Z")
        fs.docs["tourRequests/req1"]["ut"] = fs._ut()

    def resumed_videos(self, tmp, detail, source):
        fs = FakeFirestore()
        self.cancelled(fs, tmp, detail)
        r = runner(fs, tmp)
        r.video_source_fn = lambda: source
        r.poll_once()
        d = fs.docs["tourRequests/req1"]["data"]
        self.assertEqual(d["status"], "review_ready")
        return {s["key"]: s for s in d["stages"]}["videos"], fs, r

    def test_resume_reopens_a_no_source_skip_once_there_is_a_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            v, fs, r = self.resumed_videos(tmp, "no video source", True)
            self.assertEqual((v["state"], v["detail"]), ("pending", ""))

    def test_still_no_source_keeps_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            v, fs, r = self.resumed_videos(tmp, "no video source", False)
            self.assertEqual((v["state"], v["detail"]), ("skipped", "no video source"))

    def test_other_skips_are_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            v, fs, r = self.resumed_videos(tmp, "not chosen", True)
            self.assertEqual((v["state"], v["detail"]), ("skipped", "not chosen"))

    def test_the_next_go_runs_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            self.cancelled(fs, tmp, "no video source")
            ran = []
            r = runner(fs, tmp, videos_fn=lambda stops, slug, **kw: ran.append(len(stops)) or ("done", "2 videos"),
                       rail_fn=lambda d, i: ran.append("rail") or str(Path(d) / "rail.json"))
            r.video_source_fn = lambda: True
            fs.docs["tourRequests/req1"]["data"].update(status="go_requested", updatedAt="2026-11-12T01:10:00Z")
            fs.docs["tourRequests/req1"]["ut"] = fs._ut()
            r.poll_once()
            st = {s["key"]: s for s in fs.docs["tourRequests/req1"]["data"]["stages"]}
            self.assertEqual(st["videos"]["state"], "done")
            self.assertEqual(ran, [len(fs.docs["tourRequests/req1"]["data"]["selectedStopIds"])])  # no Rail again
            self.assertEqual(st["rail"]["state"], "done")


if __name__ == "__main__":
    unittest.main()


class FirestoreToken(unittest.TestCase):
    """A 401 (gcloud's cached token ran out before the runner's 30-minute refresh) is retried once with a new token."""

    def test_401_fetches_a_new_token_and_retries_once(self):
        import io
        import urllib.error
        from unittest import mock

        from engine import tourd as TD
        fs = TD.Firestore("https://example.invalid/docs")
        tokens = iter(["old", "new", "newer"])
        fs.token = lambda: fs._tok or setattr(fs, "_tok", next(tokens)) or fs._tok
        seen = []

        class Ok:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b'{"ok": true}'

        def urlopen(rq, timeout=0):
            seen.append(rq.headers["Authorization"])
            if rq.headers["Authorization"] == "Bearer old":
                raise urllib.error.HTTPError(rq.full_url, 401, "Unauthorized", {}, io.BytesIO(b'{"error": "UNAUTHENTICATED"}'))
            return Ok()

        with mock.patch.object(TD.urllib.request, "urlopen", urlopen):
            self.assertEqual(fs._req("GET", "https://example.invalid/docs/x"), {"ok": True})
        self.assertEqual(seen, ["Bearer old", "Bearer new"])

        def always_401(rq, timeout=0):
            seen.append(rq.headers["Authorization"])
            raise urllib.error.HTTPError(rq.full_url, 401, "Unauthorized", {}, io.BytesIO(b"{}"))

        del seen[:]
        with mock.patch.object(TD.urllib.request, "urlopen", always_401):
            with self.assertRaises(RuntimeError):
                fs._req("GET", "https://example.invalid/docs/x")
        self.assertEqual(len(seen), 2)  # the first try and one retry, no loop


# tourgen as it behaves since Nov 17: its estimate first; clips blocked for approval with needUsd, the total the
# approval must cover ($0.05 already spent + $7.40 to go); everything else done once approved.
TOURGEN_EST = textwrap.dedent('''
    import json, sys
    job = json.load(open(sys.argv[1], encoding="utf-8"))
    st = sys.argv[sys.argv.index("--status") + 1]
    def put(**r):
        with open(st, "a", encoding="utf-8") as f:
            f.write(json.dumps(r) + "\\n")
    put(key="estimate", state="done", detail="149 panos", estimate={"panos": 149, "streetViewLoads": 0,
        "loadsLeftThisMonth": 3000, "clips": 148, "clipsUsd": 7.4, "droneUsd": 1.0, "minutes": 51.0,
        "minutesByStage": {"clips": 30.0}, "notes": ["tourgen's"]})
    put(key="streetview", state="done", detail="149 panos captured")
    if (job.get("approvals") or {}).get("clipsUsd", 0) < 7.45:
        put(key="clips", state="blocked", detail="needs approval", needUsd=7.45)
        sys.exit(0)
    for k in ("clips", "drone", "package", "upload", "library"):
        put(key=k, state="skipped" if k == "drone" else "done", detail=k)
    put(key="result", slug=job["slug"], title=job["title"])
''')


class EstimateAndNeed(unittest.TestCase):
    def go(self, tmp):
        fs = FakeFirestore()
        ready_for_go(fs, tmp)
        root = fake_tourgen(tmp)
        (root / "engine" / "tourgen.py").write_text(TOURGEN_EST, encoding="utf-8")
        r = runner(fs, tmp, tourgen_root=root)
        r.poll_once()
        return fs, r

    def test_tourgens_estimate_replaces_the_rough_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs, r = self.go(tmp)
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual(d["estimate"]["clipsUsd"], 7.4)
            self.assertEqual(d["estimate"]["notes"], ["tourgen's"])
            self.assertNotIn("rough", d["estimate"])
            self.assertIn("minutesByStage", d["estimate"])  # tourgen's whole estimate, not just tourd's keys
            clips = {s["key"]: s for s in d["stages"]}["clips"]
            self.assertEqual(d["status"], "awaiting_approval")
            self.assertEqual(clips["needUsd"], 7.45)
            self.assertEqual(clips["detail"], "waiting for approval of $7.45")

    def test_approval_is_checked_against_need_usd(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs, r = self.go(tmp)
            d = fs.docs["tourRequests/req1"]["data"]
            d["approvals"] = {"clipsUsd": 7.4, "droneUsd": 1.0}  # the estimate's amount: $0.05 short of the total
            fs.docs["tourRequests/req1"]["ut"] = fs._ut()
            self.assertEqual(r.poll_once(), 0)
            d["estimate"] = {**d["estimate"], "clipsUsd": 8.6, "rough": True}  # a stale rough estimate in the doc
            d["approvals"] = {"clipsUsd": 7.45, "droneUsd": 1.0}
            fs.docs["tourRequests/req1"]["ut"] = fs._ut()
            self.assertEqual(r.poll_once(), 1)
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual(d["status"], "done")
            clips = {s["key"]: s for s in d["stages"]}["clips"]
            self.assertEqual(clips["state"], "done")
            self.assertNotIn("needUsd", clips)
            self.assertNotIn("rough", d["estimate"])
            # The resume handed tourgen tourgen's own estimate (the status file's), not the doc's rough one.
            job = json.loads((Path(tmp) / "work" / "req1" / "job.json").read_text(encoding="utf-8"))
            self.assertEqual(job["estimate"]["clipsUsd"], 7.4)
            self.assertNotIn("rough", job["estimate"])

    def test_reconcile_puts_tourgens_estimate_in_place_of_a_rough_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            lines = [{"key": "estimate", "state": "done", "detail": "est",
                      "estimate": {"clips": 148, "clipsUsd": 7.4, "droneUsd": 1.0, "panos": 149}}] + \
                [x for x in Reconcile.LINES if x["key"] != "estimate"]
            fs = Reconcile().setup_doc(tmp, lines, approvals={"clipsUsd": 8.6, "droneUsd": 1.0})
            fs.docs["tourRequests/req1"]["data"]["estimate"] = {"clipsUsd": 8.6, "droneUsd": 1.0, "rough": True}
            runner(fs, tmp, scan_fn=lambda jf: []).reconcile()
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual(d["estimate"], {"clips": 148, "clipsUsd": 7.4, "droneUsd": 1.0, "panos": 149})

    def test_approvals_cover_with_need(self):
        self.assertFalse(T.approvals_cover({"clipsUsd": 6.1}, {"clipsUsd": 7.4}, "clips", need=7.45))
        self.assertTrue(T.approvals_cover({"clipsUsd": 6.1}, {"clipsUsd": 7.45}, "clips", need=7.45))
        self.assertEqual(T.stage_need([{"key": "clips", "needUsd": 7.45}], "clips"), 7.45)
        self.assertIsNone(T.stage_need([{"key": "clips"}], "clips"))
