"""The seeding dry run's steadiness (the manager, 2026-11-25): one plan per prompt (cached), the graded set by raw
score plus every place carrying a signal, relevance as the mean of the prompt's and the description's, two runs of
the same prompt giving the same ranking with the grader stubbed; and the plain why for a map-entry place."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import net  # noqa: E402
from engine import seedarea as SA  # noqa: E402

PROMPT = "points of interest along the lines of Atlas Obscura"


class Api:
    """A plan model that words its answer differently every call."""

    def __init__(self):
        self.calls = 0

    def ask(self, prompt, schema=None, max_out=0):
        self.calls += 1
        return json.dumps({"fame": "against", "favourKinds": ["oddity"] if self.calls == 1 else ["hidden gem", "ruin"],
                           "avoidKinds": [], "signals": ["atlasObscura"], "variety": True,
                           "description": f"unusual places, wording {self.calls}", "kindsNeeded": [], "criteria": [],
                           "stopsWanted": 5, "why": "w"}), 100, 20


class Spend:
    model = "m"

    def check(self, est, what):
        pass

    def add(self, tin, tout):
        pass


def cands():
    out = []
    for i in range(120):
        out.append({"id": f"c{i:03d}", "title": f"Place {i}", "lat": 34.1, "lon": -118.0, "source": "Wikipedia",
                    "sourceUrl": "u", "sitelinks": i % 7, "kind": ["museum", "park", "statue"][i % 3],
                    "kinds": [], "atlasObscura": i in (5, 117), "heritage": False, "wikidata": f"Q{i}",
                    "text": "A paragraph. " * (i % 5)})
    return out


def rel_of(desc, texts):
    """A deterministic MiniLM stand-in."""
    return [((hash(t) % 1000) / 1000.0) for t in texts]


def run_once(api, spend):
    plan = SA.plan_from_prompt(PROMPT, api=api, spend=spend)
    cs = cands()
    SA.score_all(cs, plan, relevance=rel_of)
    pick = SA.grade_pick(cs, 80)
    for c in pick:            # the grader stubbed: a letter from the place itself, never from the run
        c["_grade"] = {"g1": "ABCDF"[int(c["id"][1:]) % 5]}
    SA.final_rank(cs)
    return plan, [c["id"] for c in sorted(cs, key=lambda c: c["rank"])], [c["id"] for c in pick]


class Steady(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = mock.patch.object(net, "SHARED_CACHE", Path(self.tmp.name))
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()

    def test_two_runs_of_one_prompt_rank_alike(self):
        api = Api()
        plan1, order1, pick1 = run_once(api, Spend())
        plan2, order2, pick2 = run_once(api, Spend())
        self.assertEqual(api.calls, 1)                              # the second run read the cached plan
        self.assertEqual(plan1["description"], plan2["description"])
        self.assertEqual(order1, order2)
        self.assertEqual(pick1, pick2)
        saved = json.loads(SA.plan_cache_path(PROMPT).read_text(encoding="utf-8"))
        self.assertEqual((saved["prompt"], saved["version"]), (PROMPT, SA.PLAN_VERSION))   # readable on disk
        # a new plan version asks again
        with mock.patch.object(SA, "PLAN_VERSION", "p-next"):
            plan3 = SA.plan_from_prompt(PROMPT, api=api, spend=Spend())
        self.assertEqual(api.calls, 2)
        self.assertNotEqual(plan3["description"], plan1["description"])

    def test_a_failed_plan_call_is_not_kept(self):
        class Broken:
            def ask(self, *a, **k):
                raise RuntimeError("Gemini 503")
        self.assertEqual(SA.plan_from_prompt("old mills", api=Broken(), spend=Spend())["source"], "fallback")
        self.assertFalse(SA.plan_cache_path("old mills").exists())

    def test_the_graded_set_is_by_raw_score_plus_every_signal(self):
        plan = SA.parse_plan({"fame": "for", "signals": [], "variety": True, "description": "d"}, "p")
        cs = cands()
        SA.score_all(cs, plan, relevance=rel_of)
        cs[117]["webNamed"] = 2
        cs[3]["atlasObscuraListed"] = True
        pick = SA.grade_pick(cs, 80)
        by_score = sorted(cs, key=lambda c: (-c["score"], c["id"]))
        self.assertEqual([c["id"] for c in pick[:80]], [c["id"] for c in by_score[:80]])   # no variety in the pick
        for i in (3, 5, 117):
            self.assertIn(f"c{i:03d}", [c["id"] for c in pick])                            # signals always graded

    def test_relevance_is_the_mean_of_prompt_and_description(self):
        plan = SA.parse_plan({"description": "unusual places"}, "odd things")
        self.assertEqual(SA.relevance_topics(plan), ["odd things", "unusual places"])
        self.assertEqual(SA.relevance_topics(SA.default_plan()), [SA.DEFAULT_DESCRIPTION])
        vecs = {"odd things": [1.0, 0.0], "unusual places": [0.0, 1.0], "t1": [0.65, 0.65], "t2": [1.0, 0.0]}
        got = SA.mean_relevance(["odd things", "unusual places"], ["t1", "t2"],
                                embed=lambda xs: np.array([vecs[x] for x in xs]))
        self.assertAlmostEqual(got[0], 1.0)                         # (0.65 - 0.05) / 0.6 = 1.0 against each
        self.assertAlmostEqual(got[1], 0.5 * (1.0 + 0.0))           # 1.0 against the prompt, 0 against the other


class SteadyOrder(unittest.TestCase):
    """The order is one number (grade blended with score); grading more places at the bottom moves none of the top 15
    by more than three places; round 2's field is fixed before grading and cached."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = mock.patch.object(net, "SHARED_CACHE", Path(self.tmp.name))
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()

    @staticmethod
    def field(n_graded_bottom: int):
        cs = []
        for i in range(60):                     # the graded top: fixed letters and scores
            cs.append({"id": f"t{i:02d}", "score": round(0.9 - i * 0.008, 4), "_grade": {"g1": "ABBCC"[i % 5],
                       **({"g2": "ABCBC"[i % 5]} if i % 2 else {})}})
        for i in range(200):                    # the bottom: low free scores, graded or not
            c = {"id": f"b{i:03d}", "score": round(0.30 - i * 0.001, 4)}
            if i < n_graded_bottom:
                c["_grade"] = {"g1": "BCDF"[i % 4], "g2": "BCDF"[(i + 1) % 4]}
            cs.append(c)
        return cs

    def test_grading_more_at_the_bottom_keeps_the_top_15(self):
        a, b = self.field(20), self.field(120)
        SA.final_rank(a)
        SA.final_rank(b)
        ra = {c["id"]: c["rank"] for c in a}
        rb = {c["id"]: c["rank"] for c in b}
        top = sorted(a, key=lambda c: c["rank"])[:15]
        moved = {c["id"]: rb[c["id"]] - ra[c["id"]] for c in top}
        self.assertTrue(all(abs(m) <= 3 for m in moved.values()), moved)
        # judged once or twice is no tier: a place graded once with A outranks one graded twice with B/C
        one = {"id": "x", "score": 0.5, "_grade": {"g1": "A"}}
        two = {"id": "y", "score": 0.5, "_grade": {"g1": "B", "g2": "C"}}
        SA.final_rank([one, two])
        self.assertLess(one["rank"], two["rank"])

    def test_round_2_field_is_fixed_and_cached(self):
        plan = SA.parse_plan({"description": "d"}, "cheap dinners")
        cs = [{"id": f"c{i:03d}", "score": round(0.9 - i * 0.002, 4)} for i in range(100)]
        cs[90]["webNamed"] = 2                                         # a signal place below the top 40
        f1 = SA.round2_field(cs, plan, "case-x")
        self.assertEqual(len(f1), SA.ROUND2_FIELD_TOP + 1)
        self.assertIn("c090", f1)
        more = cs + [{"id": f"z{i:03d}", "score": 0.95, "webNamed": 1} for i in range(5)]   # added later
        self.assertEqual(SA.round2_field(more, plan, "case-x"), f1)   # the cached field: unchanged
        self.assertNotEqual(SA.round2_field(more, plan, "case-y"), f1)   # another case chooses its own
        self.assertEqual(SA.round2_field(cs[:30], plan, "case-x"), {c["id"] for c in cs[:30]})   # gone ids drop out


class PlainWhy(unittest.TestCase):
    def test_a_map_entry_place_says_what_it_is_and_what_was_found(self):
        plan = SA.parse_plan({"signals": ["atlasObscura"], "description": "d"}, PROMPT)
        c = {"id": "osm-n1", "title": "Denny's Windmill", "source": "OpenStreetMap", "kind": "building",
             "tags": {"start_date": "1960", "architect": "A. Person", "brand": "Denny's"}, "atlasObscuraListed": True,
             "web": [{"url": "u", "title": "t", "kind": "listing", "town": "Pomona"}]}
        why = SA.plain_why(c, plan, "A/A")
        self.assertEqual(why, "A building since 1960 designed by A. Person (map entry). Listed by Atlas Obscura "
                              "(Pomona listing). No text to read beyond its map entry. Graded A/A.")

    def test_a_restaurant_with_unjudged_criteria(self):
        plan = SA.parse_plan({"signals": ["oneOfAKind"], "description": "d",
                              "criteria": [{"asks": "cheap", "judgedBy": []},
                                           {"asks": "one-of-a-kind", "judgedBy": ["OSM brand tag"]}]}, "cheap dinners")
        c = {"id": "osm-n2", "title": "The Derby", "source": "OpenStreetMap", "kind": "restaurant",
             "tags": {"cuisine": "steak_house;american"}, "nameCount": 1, "webNamed": 2,
             "web": [{"url": None, "title": "t", "kind": "search result", "site": "eater.com"},
                     {"url": None, "title": "t2", "kind": "search result", "site": "reddit.com"}]}
        why = SA.plain_why(c, plan, "A/A")
        self.assertEqual(why, "A restaurant serving steak house and american food (map entry). No brand tag; no other "
                              "place in the area has its name. Named in this search's results by 2 sites (eater.com "
                              "and reddit.com). No text to read beyond its map entry. Cheap not judged. Graded A/A on "
                              "one-of-a-kind.")


if __name__ == "__main__":
    unittest.main()
