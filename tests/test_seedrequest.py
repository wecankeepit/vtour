"""tourd's area-first candidates stage (engine/seedrequest.py, JE_SEED_MODE=area) with every outside call stubbed:
no Gemini, no Overpass, no Wikidata, no onebrowser, no Parallel, no bucket, no OSRM.

    .venv\\Scripts\\python -m unittest tests.test_seedrequest -v
"""
from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import seedarea as SA  # noqa: E402
from engine import seedrequest as SR  # noqa: E402
from engine import seedstage as SST  # noqa: E402
from engine import tourd as T  # noqa: E402
from tests import test_tourd as TT  # noqa: E402

AREA = {"JE_SEED_MODE": "area"}


def row(k: int, text: int = 120) -> dict:
    """A candidates-file row (SA.row's shape) along the test route."""
    return {"id": f"wd-Q{k}", "name": f"Place {k}", "lat": TT.north(20 + k % 50), "lon": TT.east(10 * (k % 100)),
            "s": float(10 * (k % 100)), "offRouteM": float(20 + k % 50), "kind": "museum", "source": "Wikipedia",
            "sourceUrl": f"https://en.wikipedia.org/wiki/Place_{k}", "blurb": "b" * text, "score": 0.5,
            "why": "w" * text, "rank": k + 1, "order": round(0.6 - k / 10000, 4), "grade": "B" if k < 80 else None,
            "judgedOn": ["history"], "notJudgedOn": [], "parts": {"relevance": 0.5, "notability": 0.2},
            "web": [{"url": f"https://example.org/{k}/{j}", "site": "example.org", "title": "t" * 300,
                     "kind": "search", "snippet": "not carried"} for j in range(3)],
            "parallel": {"priceLevel": 2, "rating": None, "description": "never carried"}}


def seed_out(n: int, text: int = 120, warnings=None) -> dict:
    return {"mode": "walk", "prompt": "history", "noGradeValue": SA.NO_GRADE_VALUE,
            "area": {"factor": 1.4, "halfWidthM": 300, "outline": [[TT.east(i), TT.north(i % 7)] for i in range(181)]},
            "plan": {**SA.default_plan(), "source": "gemini", "prompt": "history", "stopsWanted": None},
            "sources": {"osm": {"count": n, "list": [1, 2]}, "merge": {"candidates": n}, "web": {"rows": [[1, 2]]}},
            "lookups": {"provider": "onebrowser", "searches": 6, "held": 0, "list": ["q"]},
            "warnings": list(warnings or []), "candidates": [row(k, text) for k in range(n)]}


def routes_for(out: dict, picks=(0, 3, 7), extra=None) -> dict:
    by = {r["id"]: r for r in out["candidates"]}
    ids = [out["candidates"][i]["id"] for i in picks] + list(extra or [])
    line = [[TT.east(i), TT.north(0)] for i in range(2000)]
    return {"alternatives": [
        {"key": "interesting", "label": "Most interesting", "rule": "1.4x", "driveS": 900, "driveM": 1200,
         "interest": 2.1, "line": line, "estimates": {"routeKm": 1.2}, "stops": [dict(by[i], id=i) for i in ids]},
        {"key": "interestingN", "label": "Most interesting, 3 stops", "rule": "exactly 3", "driveS": 950, "driveM": 1250,
         "interest": 2.0, "line": line[:50], "estimates": {"routeKm": 1.25}, "stops": [dict(by[i], id=i) for i in ids[:3]],
         "sameAs": None},
        {"key": "quick", "label": "Quick", "rule": "1.1x", "driveS": 800, "driveM": 1100, "interest": 1.0, "line": [],
         "estimates": None, "stops": []}]}


class Spend:
    model = "test"

    def __init__(self, usd=0.0):
        self.usd = self.start = usd
        self.calls = self.tin = self.tout = 0


class Fields(unittest.TestCase):
    """request_fields: the contract's shape, Firestore's no-nested-arrays rule, the size rule."""

    def test_contract_shape(self):
        out = seed_out(400)
        f = SR.request_fields(out, routes_for(out), {"candidates": "requests/r/seed/candidates.json"}, 0.012, 0.0)
        self.assertEqual(set(f), {"seed", "candidates", "alternatives", "defaultKey"})
        seed = f["seed"]
        self.assertEqual(seed["mode"], "area")
        for k in ("plan", "area", "sources", "lookups", "spend", "noGradeValue", "warnings", "files"):
            self.assertIn(k, seed)
        self.assertNotIn("weights", seed["plan"])
        self.assertNotIn("web", seed["sources"])
        self.assertNotIn("list", seed["lookups"])
        self.assertLessEqual(len(seed["area"]["outline"]), SR.OUTLINE_MAX)
        self.assertEqual(set(seed["area"]["outline"][0]), {"lat", "lon"})
        self.assertEqual(seed["spend"], {"geminiUsd": 0.012, "parallelUsd": 0.0})
        self.assertEqual(len(f["candidates"]), SR.REQUEST_ROWS)
        c = f["candidates"][0]
        for k in ("id", "title", "lat", "lon", "s", "offRouteM", "kind", "source", "sourceUrl", "blurb", "score", "why",
                  "selected", "alsoIn", "rank", "order", "grade", "judgedOn", "parts", "evidence", "parallel"):
            self.assertIn(k, c)
        self.assertEqual(c["parallel"], {"priceLevel": 2})                     # facts only, never a description
        self.assertEqual(set(c["evidence"][0]), {"url", "site", "title", "kind"})   # links, never a snippet
        self.assertLessEqual(len(c["evidence"][0]["title"]), 200)
        self.assertEqual(f["defaultKey"], "interestingN")
        alt = f["alternatives"][0]
        self.assertEqual(alt["stops"], ["wd-Q0", "wd-Q3", "wd-Q7"])
        self.assertLessEqual(len(alt["line"]), SR.LINE_MAX)
        self.assertEqual(set(alt["line"][0]), {"lat", "lon"})
        self.assertEqual({c["id"] for c in f["candidates"] if c["selected"]}, {"wd-Q0", "wd-Q3", "wd-Q7"})
        T.enc(f)   # Firestore's rules: no array inside an array

    def test_alternative_stops_outside_the_top_are_carried(self):
        out = seed_out(400)
        f = SR.request_fields(out, routes_for(out, extra=["wd-Q399"]), {}, 0.0, 0.0)
        ids = [c["id"] for c in f["candidates"]]
        self.assertIn("wd-Q399", ids)
        self.assertEqual(len(ids), SR.REQUEST_ROWS + 1)

    def test_selected_alternative_is_recorded_never_refused(self):
        base = {"from": {"text": "A"}, "to": {"text": "B"}, "mode": "walk", "stopCount": 4}
        self.assertEqual(T.clean({**base, "selectedAlternative": "interestingN"})["selectedAlternative"], "interestingN")
        for bad in ("../x", "x" * 41, 7, None, ""):
            self.assertIsNone(T.clean({**base, "selectedAlternative": bad})["selectedAlternative"])

    def test_lines_in_either_shape(self):
        pairs = [[-76.62, 39.29], [-76.61, 39.30]]
        maps = [{"lat": 39.29, "lon": -76.62}, {"lat": 39.30, "lng": -76.61}]
        self.assertEqual(SR.latlon(pairs, 200), SR.latlon(maps, 200))
        self.assertEqual(SR.latlon(maps, 200)[1], {"lat": 39.3, "lon": -76.61})

    def test_default_key(self):
        self.assertEqual(SR.default_key({"defaultKey": "quick", "alternatives": [{"key": "quick", "stops": []}]}), "quick")
        self.assertEqual(SR.default_key({"alternatives": [{"key": "quick", "stops": []},
                                                          {"key": "interesting", "stops": ["a"]}]}), "interesting")
        self.assertIsNone(SR.default_key({"alternatives": [{"key": "quick", "stops": []}]}))

    def test_no_nested_arrays_anywhere(self):
        v = SR.no_nested_arrays({"a": [[1, 2], {"b": [[3]]}], "c": [1, 2]})
        self.assertEqual(v, {"a": [{"items": [1, 2]}, {"b": [{"items": [3]}]}], "c": [1, 2]})
        T.enc(v)

    def test_size_with_3400_candidates(self):
        out = seed_out(3400, text=2000)
        f = SR.request_fields(out, routes_for(out, extra=["wd-Q3399"]), {}, 0.2, 0.1)
        self.assertLess(SR.size_of(f), SR.DOC_BUDGET_BYTES)
        self.assertTrue(all(len(c["why"]) <= SR.TEXT_MAX and len(c["blurb"]) <= SR.TEXT_MAX for c in f["candidates"]))
        ids = {c["id"] for c in f["candidates"]}
        self.assertTrue(all(i in ids for a in f["alternatives"] for i in a["stops"]))
        T.enc(f)

    def test_size_cuts_rows_but_never_alternative_stops(self):
        out = seed_out(3400)
        for r in out["candidates"]:
            r["parts"] = {f"part{j}": 0.123456 for j in range(400)}   # rows far too big for 150 of them
        f = SR.request_fields(out, routes_for(out, extra=["wd-Q3399"]), {}, 0.0, 0.0)
        self.assertLess(SR.size_of(f), SR.DOC_BUDGET_BYTES)
        self.assertLess(len(f["candidates"]), SR.REQUEST_ROWS)
        self.assertTrue(any("candidates (size)" in w for w in f["seed"]["warnings"]))
        ids = {c["id"] for c in f["candidates"]}
        self.assertTrue(all(i in ids for a in f["alternatives"] for i in a["stops"]))


def area_runner(fs, tmp, seeder=None, chooser=None, uploads=None, **kw):
    kw.setdefault("seed_mode", None)
    r = TT.runner(fs, tmp, shared=Path(tmp) / "shared", **kw)
    r.grades_spend = lambda prev: Spend(prev)
    r.seed_fn = seeder
    r.seed_choose_fn = chooser
    r.seed_upload_fn = (lambda ps: uploads.update({k: str(v) for k, v in ps.items()}) or
                        {k: f"requests/req1/seed/{k}.json" for k in ps}) if uploads is not None else (lambda ps: {})
    return r


class Runner(unittest.TestCase):
    def test_area_mode_writes_the_contract(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, AREA):
            fs = TT.FakeFirestore()
            TT.new_request(fs)
            seen, uploads, notes = {}, {}, []

            def seeder(**kw):
                seen.update(kw)
                kw["progress"]("gather")
                kw["progress"]("score", "400")
                kw["spend"].usd += 0.01
                return seed_out(400)
            r = area_runner(fs, tmp, seeder=seeder, chooser=lambda out: routes_for(out), uploads=uploads)
            orig = fs.patch

            def patch(path, fields, **kw):
                if "progress" in fields and fields["progress"]:
                    notes.append(fields["progress"]["note"])
                return orig(path, fields, **kw)
            fs.patch = patch
            self.assertEqual(r.poll_once(), 1)
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual(d["status"], "candidates_ready")
            self.assertIsNone(d["progress"])
            self.assertEqual(d["seed"]["mode"], "area")
            self.assertEqual(d["defaultKey"], "interestingN")
            self.assertEqual(len(d["alternatives"]), 3)
            self.assertEqual(sum(c["selected"] for c in d["candidates"]), 3)
            self.assertEqual(d["seed"]["files"], {"candidates": "requests/req1/seed/candidates.json",
                                                  "routes": "requests/req1/seed/routes.json"})
            self.assertEqual(set(uploads), {"candidates", "routes"})
            self.assertTrue(Path(uploads["routes"]).exists())
            self.assertEqual(d["rankerInfo"]["used"], "grades")
            self.assertAlmostEqual(d["rankerInfo"]["usd"], 0.01)
            self.assertAlmostEqual(d["seed"]["spend"]["geminiUsd"], 0.01)
            self.assertIn("Gathering places (OpenStreetMap, Wikidata)", notes)
            self.assertIn("Scoring 400 places", notes)
            self.assertIn("Choosing routes", notes)
            self.assertEqual(seen["forbid"], ["A", "B"])
            self.assertEqual(seen["mode"], "walk")
            self.assertTrue(seen["grade"])
            self.assertEqual(seen["web"], "auto")
            self.assertEqual(seen["on_held"], "warn")
            self.assertEqual(d["route"]["engine"], "fake")       # the direct route, as before
            for c in d["candidates"]:
                self.assertRegex(c["id"], T.STOP_ID_RE.pattern if hasattr(T, "STOP_ID_RE") else r"^[A-Za-z0-9_-]{1,40}$")
            # the spend carries into the next ask of the same request (the request cap counts it)
            self.assertAlmostEqual(json.loads((Path(tmp) / "work" / "req1" / "ranker-spend.json").read_text())["usd"], 0.01)

    def test_corridor_mode_fallback_and_area_default(self):
        with mock.patch.dict(os.environ, {"JE_SEED_MODE": ""}):
            self.assertEqual(SR.seed_mode(), "area")
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"JE_SEED_MODE": "corridor"}):
            fs = TT.FakeFirestore()
            TT.new_request(fs)
            called = []
            r = area_runner(fs, tmp, seeder=lambda **kw: called.append(1))
            self.assertEqual(r.poll_once(), 1)
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual(d["status"], "candidates_ready")
            self.assertEqual(called, [])
            for k in ("seed", "alternatives", "defaultKey"):
                self.assertNotIn(k, d)
            self.assertEqual(sum(c["selected"] for c in d["candidates"]), 4)  # "four stops" beats stopCount 3
            for c in d["candidates"]:
                self.assertEqual(set(c) - {"alsoIn"}, {"id", "title", "lat", "lon", "s", "offRouteM", "kind", "source",
                                                       "sourceUrl", "blurb", "score", "why", "selected"})
            self.assertEqual(SR.seed_mode(), "corridor")

    def test_free_ranker_asks_no_gemini(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, AREA):
            fs = TT.FakeFirestore()
            TT.new_request(fs, ranker="minilm")
            seen = {}
            r = area_runner(fs, tmp, seeder=lambda **kw: seen.update(kw) or seed_out(30),
                            chooser=lambda out: routes_for(out))
            r.poll_once()
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual(d["status"], "candidates_ready")
            self.assertFalse(seen["grade"])
            self.assertEqual(d["rankerInfo"]["used"], "minilm")

    def test_chooser_failure_still_ready(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, AREA):
            fs = TT.FakeFirestore()
            TT.new_request(fs)

            def chooser(out):
                raise RuntimeError("OSRM table refused")

            def upload(ps):
                raise OSError("bucket unreachable")
            r = area_runner(fs, tmp, seeder=lambda **kw: seed_out(60, warnings=["web lookups (search) cut short"]),
                            chooser=chooser)
            r.seed_upload_fn = upload
            r.poll_once()
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual(d["status"], "candidates_ready")
            self.assertEqual(d["alternatives"], [])
            self.assertIsNone(d["defaultKey"])
            ws = " | ".join(d["seed"]["warnings"])
            self.assertIn("cut short", ws)
            self.assertIn("route chooser failed (RuntimeError", ws)
            self.assertIn("could not be uploaded", ws)
            self.assertEqual(d["seed"]["files"], {})
            self.assertIn("warnings", d["candidatesNote"])

    def test_area_failure_falls_back_to_the_corridor(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, AREA):
            fs = TT.FakeFirestore()
            TT.new_request(fs)

            def seeder(**kw):
                raise ConnectionError("local Overpass down")
            r = area_runner(fs, tmp, seeder=seeder)
            r.poll_once()
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual(d["status"], "candidates_ready")
            self.assertEqual(d["seed"]["mode"], "corridor")
            self.assertIn("area-first seeding failed (ConnectionError", d["seed"]["warnings"][0])
            self.assertTrue(d["candidatesNote"].startswith("area-first seeding failed"))
            self.assertEqual(sum(c["selected"] for c in d["candidates"]), 4)


# --- the real pipeline (seedstage.seed) with its outside calls stubbed ---------------------------------------------

def pipeline_cands() -> list[dict]:
    out = []
    for k in range(60):
        out.append({"id": f"wd-Q{100 + k}", "title": f"Old Hall {k}", "lat": TT.north(30 + (k % 9) * 20),
                    "lon": TT.east(15 * k), "source": "Wikipedia", "sourceUrl": f"https://en.wikipedia.org/wiki/H{k}",
                    "sitelinks": k % 7, "kind": "museum", "kinds": ["museum"], "atlasObscura": False,
                    "heritage": k % 3 == 0, "description": "an old hall of the town's history", "text": "History."})
    out.append({"id": "osm-node-" + "9" * 50, "title": "Long Id Place", "lat": TT.north(10), "lon": TT.east(500),
                "source": "OpenStreetMap", "sourceUrl": "https://www.openstreetmap.org/node/9", "sitelinks": 0,
                "kind": "monument", "kinds": ["monument"], "atlasObscura": False, "heritage": False, "description": ""})
    return out


PLAN = {**SA.default_plan(), "source": "gemini", "prompt": "quiet old halls", "description": "quiet old halls",
        "criteria": [{"asks": "quiet", "judgedBy": None}], "fame": "neutral"}


class FakeLookup:
    on = True

    def __init__(self, data):
        pass

    def summary(self):
        return {"searches": 0, "held": 0}


class OffLookup(FakeLookup):
    on = False


@contextlib.contextmanager
def stubbed(lookup=FakeLookup, search=None, grade=None):
    from engine import seedweb as SW
    from engine import weblookup as WL
    towns = [{"name": "Town", "region": "Maryland", "abbr": "MD", "lat": TT.LAT0, "lon": TT.east(500)}]

    def nocpu(owner, purpose):
        return contextlib.nullcontext()
    with contextlib.ExitStack() as st:
        st.enter_context(mock.patch.object(SA, "plan_from_prompt", lambda prompt, spend=None: dict(PLAN)))
        st.enter_context(mock.patch.object(SST, "gather", lambda e, notes, plan: (pipeline_cands(), "en")))
        st.enter_context(mock.patch.object(SA, "english_names", lambda cands, spend=None: {"asked": 0}))
        st.enter_context(mock.patch.object(SA, "mean_relevance", lambda topics, texts: [0.5] * len(texts)))
        st.enter_context(mock.patch("engine.tourrank.release", lambda: None))
        st.enter_context(mock.patch.object(SST, "area_towns", lambda *a, **k: towns))
        st.enter_context(mock.patch.object(WL, "Lookup", lookup))
        st.enter_context(mock.patch.object(SW, "search_stage", search or (lambda *a, **k: None)))
        st.enter_context(mock.patch.object(SA, "grade_top", grade or (lambda cands, plan, spend=None, case_key=None: {})))
        st.enter_context(mock.patch.object(SR, "request_cpu", nocpu))
        yield


class Pipeline(unittest.TestCase):
    def run_request(self, tmp, **stubs):
        fs = TT.FakeFirestore()
        TT.new_request(fs)
        with mock.patch.dict(os.environ, AREA), stubbed(**stubs):
            r = area_runner(fs, tmp, chooser=lambda out: routes_for(out, picks=(0, 1)))
            r.seed_fn = None   # the real seedstage.seed
            self.assertEqual(r.poll_once(), 1)
        return fs.docs["tourRequests/req1"]["data"]

    def test_real_pipeline_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = self.run_request(tmp)
            self.assertEqual(d["status"], "candidates_ready")
            self.assertEqual(d["seed"]["plan"]["unjudged"], ["quiet"])
            self.assertEqual(d["seed"]["lookups"]["provider"], "onebrowser")
            ids = [c["id"] for c in d["candidates"]]
            self.assertEqual(len(ids), 61)
            self.assertTrue(all(len(i) <= 40 for i in ids))                 # the long OSM id was shortened
            self.assertTrue(all(c["s"] >= 0 and c["offRouteM"] >= 0 for c in d["candidates"]))
            self.assertEqual(d["candidates"][0]["rank"], 1)
            T.enc(d)

    def test_failed_lookup_is_a_warning(self):
        def search(*a, **k):
            raise TimeoutError("onebrowser did not answer")
        with tempfile.TemporaryDirectory() as tmp:
            d = self.run_request(tmp, search=search)
            self.assertEqual(d["status"], "candidates_ready")
            self.assertTrue(any("web lookups (search) failed: TimeoutError" in w for w in d["seed"]["warnings"]))

    def test_switched_off_lookup_is_a_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = self.run_request(tmp, lookup=OffLookup)
            self.assertEqual(d["status"], "candidates_ready")
            self.assertTrue(any("switched off" in w for w in d["seed"]["warnings"]))

    def test_capped_grading_is_a_warning(self):
        def grade(cands, plan, spend=None, case_key=None):
            return {"error": "today's paid stop ranking would pass the $1.00 day cap"}
        with tempfile.TemporaryDirectory() as tmp:
            d = self.run_request(tmp, grade=grade)
            self.assertEqual(d["status"], "candidates_ready")
            self.assertTrue(any(w.startswith("grading cut short: today's paid") for w in d["seed"]["warnings"]))
            self.assertTrue(all(c["grade"] is None for c in d["candidates"]))

    def test_capped_parallel_is_a_warning(self):
        from engine import weblookup as WL

        class Capped:
            def __init__(self, *a, **k):
                pass

            def _gate(self):
                return {"error": {"code": "day_cap", "message": "Parallel's $1.00 day cap is reached"}}
        plan = {**PLAN, "kindsNeeded": ["restaurant"]}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(WL, "ParallelLookup", Capped):
            with mock.patch.object(SA, "refine_plan", lambda p, c: {**p, "unjudged": ["quiet"]}):
                fs = TT.FakeFirestore()
                TT.new_request(fs)
                with mock.patch.dict(os.environ, AREA), stubbed():
                    with mock.patch.object(SA, "plan_from_prompt", lambda prompt, spend=None: dict(plan)):
                        r = area_runner(fs, tmp, chooser=lambda out: routes_for(out, picks=(0,)))
                        r.poll_once()
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual(d["status"], "candidates_ready")
            self.assertIn("Parallel lookups skipped: Parallel's $1.00 day cap is reached", d["seed"]["warnings"])
            self.assertEqual(d["seed"]["lookups"]["stoppedBy"], "day_cap")


# --- the visiting order of an alternative taken unchanged (contract 1.1) --------------------------------------------

class Order(unittest.TestCase):
    CANDS = {i: {"id": i, "title": i, "lat": TT.LAT0, "lon": TT.east(k * 100), "s": float(k * 100)}
             for k, i in enumerate(["a", "b", "c", "d"])}
    DATA = {"alternatives": [{"key": "interesting", "stops": ["c", "a", "b"]}, {"key": "direct", "stops": ["d"]}]}

    def order(self, **req):
        return [c["id"] for c in T.ordered_stops(self.DATA, req, self.CANDS)]

    def test_unchanged_alternative_keeps_its_order(self):
        self.assertEqual(self.order(selectedAlternative="interesting", selectedStopIds=["a", "b", "c"]), ["c", "a", "b"])
        self.assertTrue(T.chosen_order(self.DATA, {"selectedAlternative": "interesting",
                                                   "selectedStopIds": ["b", "c", "a"]}))

    def test_hand_changes_fall_back_to_s(self):
        self.assertEqual(self.order(selectedAlternative="interesting", selectedStopIds=["a", "c"]), ["a", "c"])
        self.assertEqual(self.order(selectedAlternative="interesting", selectedStopIds=["a", "b", "c", "d"]),
                         ["a", "b", "c", "d"])
        self.assertEqual(self.order(selectedAlternative="interesting", selectedStopIds=["d", "b", "c"]), ["b", "c", "d"])
        self.assertEqual(self.order(selectedAlternative=None, selectedStopIds=["c", "a", "b"]), ["a", "b", "c"])
        self.assertEqual(self.order(selectedAlternative="nope", selectedStopIds=["c", "a", "b"]), ["a", "b", "c"])
        self.assertEqual([c["id"] for c in T.ordered_stops({}, {"selectedAlternative": "interesting",
                                                               "selectedStopIds": ["c", "a"]}, self.CANDS)], ["a", "c"])

    def review(self, tmp, alt_key, sel):
        """A corridor request taken to review with alternatives on the document; stopreach.build recorded."""
        from engine import stopreach
        fs = TT.FakeFirestore()
        TT.new_request(fs)
        r = TT.runner(fs, tmp)
        r.poll_once()
        d = fs.docs["tourRequests/req1"]["data"]
        ids = [c["id"] for c in sorted(d["candidates"], key=lambda c: c["s"])][:3]
        d.update(alternatives=[{"key": "interesting", "stops": list(reversed(ids))}], selectedAlternative=alt_key,
                 selectedStopIds=sel(ids), status="review_requested")
        fs.docs["tourRequests/req1"]["ut"] = fs._ut()
        calls = []

        def build(frm, to, stops, mode, router=None, direct_m=None, keep_order=False, snap=None):
            calls.append(([s["id"] for s in stops], keep_order))
            path, eng = TT.fake_router([frm, to], mode)
            return {"path": path, "engine": eng, "stops": [{"id": s["id"], "reachM": 0, "approach": "road"}
                                                          for s in stops],
                    "order": [s["id"] for s in stops], "orderNote": "by s", "directM": 1000.0, "addedM": 0.0}
        r.review_fn = lambda job, req, stops, go: {"routeM": 1000, "from": "test", "order": [s["id"] for s in stops]}
        with mock.patch.object(stopreach, "build", build):
            r.poll_once()
        d = fs.docs["tourRequests/req1"]["data"]
        go = json.loads((Path(tmp) / "work" / "req1" / "route-go.json").read_text(encoding="utf-8"))
        return ids, calls, d, go

    def test_review_routes_an_unchanged_alternative_in_its_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            ids, calls, d, go = self.review(tmp, "interesting", lambda ids: sorted(ids))
            self.assertEqual(d["status"], "review_ready")
            self.assertEqual(calls, [(list(reversed(ids)), True)])
            self.assertEqual(go["keptOrder"], list(reversed(ids)))
            self.assertEqual(go["orderNote"], "in the order of the chosen route (interesting)")
            self.assertEqual([x["id"] for x in d["review"]["stops"]], list(reversed(ids)))

    def test_review_after_a_hand_change_routes_by_s(self):
        with tempfile.TemporaryDirectory() as tmp:
            ids, calls, d, go = self.review(tmp, "interesting", lambda ids: ids[:2])
            self.assertEqual(d["status"], "review_ready")
            self.assertEqual(calls, [(ids[:2], False)])
            self.assertIsNone(go["keptOrder"])


class LiveChooser(unittest.TestCase):
    """seedrequest.choose: worker2's routechoose.choose_for_request in-process, its "request" part copied."""

    def test_choose_for_request_wiring(self):
        from engine import routechoose as RC
        seen = {}

        def cfr(doc, router=None, table=None, *, line=True, time_limit_s=120.0, log=print):
            seen.update(doc=doc, line=line, limit=time_limit_s)
            ids = [r["id"] for r in doc["candidates"][:2]]
            return {"version": "choose-1", "defaultKey": "interesting", "notes": ["road times estimated from straight "
                                                                                 "lines: the table request failed"],
                    "alternatives": [{"key": "interesting", "stops": [{"id": i} for i in ids], "line": [[1, 2], [3, 4]]}],
                    "request": {"defaultKey": "interesting", "alternatives": [
                        {"key": "interesting", "label": "Most interesting", "rule": "1.4x", "stops": ids, "driveS": 900,
                         "driveM": 1200, "interest": 2.0, "line": [[TT.east(i), TT.north(0)] for i in range(500)],
                         "estimates": {"routeKm": 1.2}, "note": "Balanced comes to the same stops"}]}}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, AREA),                 mock.patch.object(RC, "choose_for_request", cfr):
            fs = TT.FakeFirestore()
            TT.new_request(fs)
            r = area_runner(fs, tmp, seeder=lambda **kw: seed_out(300), chooser=None)
            r.poll_once()
            d = fs.docs["tourRequests/req1"]["data"]
            routes = json.loads((Path(tmp) / "work" / "req1" / "seed" / "routes.json").read_text(encoding="utf-8"))
        doc = seen["doc"]
        self.assertEqual(len(doc["candidates"]), 300)                   # every row, not the 150 the document keeps
        self.assertEqual(doc["stopCount"], 3)
        self.assertEqual(doc["mode"], "walk")
        self.assertEqual(doc["seed"]["noGradeValue"], SA.NO_GRADE_VALUE)
        self.assertEqual(set(doc["fromResolved"]), {"lat", "lon"})
        self.assertEqual(set(doc["route"]["line"][0]), {"lat", "lon"})
        self.assertEqual((seen["line"], seen["limit"]), (True, SR.CHOOSE_LIMIT_S))
        self.assertEqual(d["status"], "candidates_ready")
        self.assertEqual(d["defaultKey"], "interesting")
        alt = d["alternatives"][0]
        self.assertEqual(alt["stops"], ["wd-Q0", "wd-Q1"])
        self.assertEqual(alt["note"], "Balanced comes to the same stops")
        self.assertLessEqual(len(alt["line"]), SR.LINE_MAX)
        self.assertEqual(set(alt["line"][0]), {"lat", "lon"})             # [lon, lat] made Firestore-safe
        self.assertAlmostEqual(alt["line"][0]["lon"], TT.east(0), places=6)
        self.assertEqual(sum(c["selected"] for c in d["candidates"]), 2)
        self.assertIn("route chooser: road times estimated from straight lines: the table request failed",
                      d["seed"]["warnings"])
        self.assertEqual(routes["version"], "choose-1")                  # the whole output, as the bucket gets it


class NarrationOrder(unittest.TestCase):
    def test_narration_follows_the_rails_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            rail = Path(tmp) / "rail.json"
            rail.write_text(json.dumps({"stops": [{"id": "b", "s": 900.0}, {"id": "c", "s": 100.0},
                                                  {"id": "a", "s": 400.0}]}), encoding="utf-8")
            narr = [{"stopId": x, "wav": f"{x}.wav"} for x in ("a", "b", "c")]
            self.assertEqual([n["stopId"] for n in T.narration_in_rail_order(narr, rail)], ["c", "a", "b"])
            self.assertEqual(T.narration_in_rail_order(["a.wav"], rail), ["a.wav"])         # plain paths: as given
            self.assertEqual(T.narration_in_rail_order(narr, Path(tmp) / "none.json"), narr)  # no Rail: as given


if __name__ == "__main__":
    unittest.main()
