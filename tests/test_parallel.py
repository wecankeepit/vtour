"""engine/weblookup.py's Parallel provider against a fake HTTP layer: the switch, the key (missing: "not available",
never its value), the spend caps and the ledger, the cache (a hit sends nothing), the privacy guard, the request
shapes, and the provider choice."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import weblookup as W  # noqa: E402

KEY = "test-key-not-real-0123456789"
PLACE = {"name": "The Derby", "latitude": 34.1393, "longitude": -118.0353, "rating": "excellent",
         "price_level": 3, "url": "https://thederbyarcadia.com/", "description": "A steakhouse."}


class FakeHttp:
    def __init__(self, answers=None):
        self.calls: list[tuple[str, dict, str]] = []
        self.answers = list(answers or [])

    def __call__(self, url, body, key):
        self.calls.append((url, body, key))
        return self.answers.pop(0) if self.answers else (200, {"search_id": "s1", "results": [PLACE]})


class Base(unittest.TestCase):
    def make(self, d, answers=None, **kw):
        t = [1_800_000_000.0]
        http = FakeHttp(answers)
        kw.setdefault("key", KEY)
        lk = W.ParallelLookup(Path(d), http=http, on=kw.pop("on", True), clock=lambda: t[0], run_id=kw.pop("run_id", "r1"), **kw)
        return lk, http, t


class Switch(Base):
    def test_off_sends_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            lk, http, _ = self.make(d, on=False)
            self.assertEqual(lk.places("restaurant", "Pasadena, CA")["error"]["code"], "off")
            self.assertEqual(http.calls, [])
            with mock.patch.dict("os.environ", {"JE_PARALLEL": "", "JE_WEBLOOKUP": "1"}):
                self.assertFalse(W.ParallelLookup(Path(d)).on)       # onebrowser's switch does not turn this on

    def test_a_missing_key_is_not_available_and_never_named_by_value(self):
        with tempfile.TemporaryDirectory() as d:
            envf = Path(d) / ".env"
            envf.write_text("OTHER_KEY=abc\n", encoding="utf-8")
            with mock.patch.dict("os.environ", {"PARALLEL_API_KEY": "", "JE_SHARED_ROOT": d}):
                lk = W.ParallelLookup(Path(d), http=FakeHttp(), on=True)
                env = lk.places("restaurant", "Pasadena, CA")
            self.assertEqual(env["error"]["code"], "no_key")
            self.assertIn("not available", env["error"]["message"])
            self.assertEqual(lk.http.calls, [])
            envf.write_text(f"PARALLEL_API_KEY={KEY}\n", encoding="utf-8")
            with mock.patch.dict("os.environ", {"PARALLEL_API_KEY": "", "JE_SHARED_ROOT": d}):
                self.assertEqual(W.read_key("PARALLEL_API_KEY"), KEY)
                lk = W.ParallelLookup(Path(d), http=FakeHttp([(401, {"error": {"message": "bad key"}})]), on=True)
                env = lk.places("restaurant", "Pasadena, CA")
            self.assertEqual(env["error"]["code"], "unauthorized")
            self.assertNotIn(KEY, json.dumps(env) + json.dumps(lk.summary()))   # the value is in no answer or log
            self.assertEqual(lk.stoppedBy, "unauthorized")


class Spend(Base):
    def test_the_ledger_and_the_run_cap(self):
        with tempfile.TemporaryDirectory() as d:
            lk, http, _ = self.make(d)
            n = 0
            while True:
                env = lk.places(f"restaurant {n}", "Pasadena, CA", mode="advanced")
                if not env.get("ok"):
                    break
                n += 1
            self.assertEqual(n, 50)                                   # 50 x $0.005 = $0.25, the run's cap
            self.assertEqual(env["error"]["code"], "capped")
            self.assertIn("this run", env["error"]["message"])
            self.assertEqual(len(http.calls), 50)                     # the capped one was not sent
            self.assertAlmostEqual(lk.spent()["run"], 0.25, places=6)
            led = json.loads((Path(d) / "cache" / "parallel-spend.json").read_text(encoding="utf-8"))
            self.assertEqual(led["days"]["2027-01-15"]["calls"], 50)

    def test_the_day_cap_across_runs(self):
        with tempfile.TemporaryDirectory() as d:
            t = [1_800_000_000.0]
            sent = 0
            for r in range(5):
                lk = W.ParallelLookup(Path(d), http=FakeHttp(), on=True, clock=lambda: t[0], run_id=f"r{r}", key=KEY)
                while lk.places(f"cafe {r}-{sent}", "Arcadia, CA").get("ok"):
                    sent += 1
            self.assertEqual(sent, 200)                               # 200 x $0.005 = $1.00 a day
            lk = W.ParallelLookup(Path(d), http=FakeHttp(), on=True, clock=lambda: t[0], run_id="r9", key=KEY)
            self.assertIn("today", lk.places("cafe x", "Arcadia, CA")["error"]["message"])
            t[0] += 86400                                             # the next UTC day starts afresh
            self.assertTrue(lk.places("cafe y", "Arcadia, CA")["ok"])

    def test_prices(self):
        with tempfile.TemporaryDirectory() as d:
            lk, http, _ = self.make(d)
            lk.places("bakery", "Monrovia, CA", mode="fast")
            lk.search("find independent diners", ["diner Pomona"], mode="fast")
            lk.search("find independent diners", ["diner Claremont"], mode="advanced", max_results=12)
            lk.extract(["https://a.example/", "https://b.example/"])
            lk.decisions({"places": ["The Derby"]}, {"q": {"type": "noul", "instructions": "x"}})
            self.assertEqual([e["usd"] for e in lk.log], [0.001, 0.001, 0.007, 0.002, 0.001])


class CacheAndShapes(Base):
    def test_a_cache_hit_sends_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            lk, http, t = self.make(d)
            self.assertTrue(lk.places("restaurant", "Pasadena, CA")["ok"])
            again = lk.places("restaurant", "Pasadena, CA")
            self.assertTrue(again["fromCache"])
            self.assertEqual(len(http.calls), 1)
            self.assertAlmostEqual(lk.spent()["run"], 0.005)           # a hit costs nothing
            t[0] += W.PARALLEL_CACHE_DAYS * 86400 + 1                  # kept for the day only (their terms)
            lk.places("restaurant", "Pasadena, CA")
            self.assertEqual(len(http.calls), 2)

    def test_their_text_is_not_kept(self):
        with tempfile.TemporaryDirectory() as d:
            dec = (200, {"answers": {"q": {"type": "noul", "noul": 0.9}},
                         "citations": [{"url": "https://e.org/x", "title": "T", "excerpts": ["THEIR EXCERPT"]}]})
            lk, http, _ = self.make(d, [(200, {"results": [dict(PLACE, description="THEIR DESCRIPTION")]}), dec])
            env = lk.places("restaurant", "Arcadia, CA")
            self.assertNotIn("description", env["results"][0])
            self.assertEqual(env["results"][0]["rating"], "excellent")                # the facts stay
            env = lk.decisions({"places": ["The Derby"]}, {"q": {"type": "noul", "instructions": "x"}})
            self.assertEqual(env["citations"], [{"url": "https://e.org/x", "title": "T"}])
            on_disk = "".join(p.read_text(encoding="utf-8") for p in (Path(d) / "cache" / "parallel").rglob("*.json"))
            self.assertNotIn("THEIR DESCRIPTION", on_disk)
            self.assertNotIn("THEIR EXCERPT", on_disk)

    def test_cache_only_holds(self):
        with tempfile.TemporaryDirectory() as d:
            lk, http, _ = self.make(d, cache_only=True)
            self.assertEqual(lk.places("restaurant", "Pasadena, CA")["error"]["code"], "held")
            self.assertEqual(http.calls, [])

    def test_request_shapes(self):
        with tempfile.TemporaryDirectory() as d:
            lk, http, _ = self.make(d)
            lk.places("diner", "Pomona, CA", lat=34.0551, lon=-117.7500, max_distance_km=8, max_results=40)
            url, body, key = http.calls[0]
            self.assertEqual(url, "https://api.parallel.ai/v1/places/search")
            self.assertEqual(body, {"query": "diner", "mode": "advanced", "advanced_settings": {"max_results": 20},
                                    "location": "Pomona, CA", "latitude": 34.0551, "longitude": -117.75,
                                    "max_distance_km": 8.0})
            self.assertEqual(key, KEY)
            lk.search("independent diners", ["diner Pomona"])
            self.assertEqual(http.calls[1][1]["advanced_settings"], {"max_results": 10})
            self.assertEqual(http.calls[1][0], "https://api.parallel.ai/v1/search")


class Privacy(Base):
    def test_addresses_names_and_endpoints_are_refused(self):
        with tempfile.TemporaryDirectory() as d:
            lk, http, _ = self.make(d, forbid=["301 Platt Blvd", "6222 Bertha St"],
                                    forbid_points=[(34.105388, -117.709882), (34.1117266, -118.1859477)])
            for env in (lk.places("restaurant", "301 Platt Blvd, Claremont, CA"),
                        lk.places("restaurant near 6222 Bertha St", "Los Angeles, CA"),
                        lk.places("restaurant", "Claremont, CA", lat=34.1055, lon=-117.7100),   # A itself
                        lk.search("dinner for someone@example.com", ["dinner"])):
                self.assertEqual(env["error"]["code"], "refused")
            self.assertEqual(http.calls, [])
            self.assertTrue(lk.places("restaurant", "Claremont, CA", lat=34.0967, lon=-117.7198).get("ok"))  # a town tile


class Stage(unittest.TestCase):
    """engine/seedweb.py's Parallel stage: Places matched or added, the facts as score parts and criteria, one
    Decisions request, the plain why with facts and never Parallel's description."""

    def test_places_decisions_and_the_why(self):
        from engine import seedarea as SA
        from engine import seedweb as SW
        e, _ = SA.search_area((34.105388, -117.709882), (34.1117266, -118.1859477), 50194.8, "ride")
        derby = {"id": "osm-n1", "title": "The Derby", "lat": 34.1394, "lon": -118.0352, "source": "OpenStreetMap",
                 "sourceUrl": "o", "kind": "restaurant", "kinds": ["restaurant"], "tags": {"cuisine": "steak_house"},
                 "sitelinks": 0, "atlasObscura": False, "nameCount": 1}
        cands = [derby]
        places = [{"name": "The Derby", "latitude": 34.1393, "longitude": -118.0353, "price_level": 3, "rating": "excellent",
                   "description": "SECRET DESCRIPTION WORDS"},
                  {"name": "Noodle Corner", "latitude": 34.1400, "longitude": -118.0400, "price": "$", "rating": "great"},
                  {"name": "Far Away Diner", "latitude": 35.5, "longitude": -118.0}]

        class Lk:
            stoppedBy = None

            def __init__(self):
                self.sent = []

            def places(self, query, location=None, **kw):
                self.sent.append(("places", query, location))
                return {"ok": True, "results": places}

            def decisions(self, state, questions):
                self.sent.append(("decisions", len(questions)))
                return {"ok": True, "answers": {"p0_independent": {"type": "noul", "noul": 0.93},
                                                "p0_inexpensive": {"type": "noul", "noul": 0.12},
                                                "p1_independent": {"type": "refusal"}},
                        "citations": [{"url": "https://example.org/derby"}]}
        lk = Lk()
        notes = {}
        plan = SA.parse_plan({"favourKinds": ["cheap restaurant", "diner"], "description": "d",
                              "criteria": [{"asks": "cheap", "judgedBy": []}, {"asks": "delicious", "judgedBy": []},
                                           {"asks": "one-of-a-kind", "judgedBy": ["OSM brand tag"]}]}, "cheap dinners")
        added = SW.parallel_stage(cands, e, plan, ["Arcadia"], lk, notes)
        self.assertEqual([s[1] for s in lk.sent], ["restaurant", "diner"])      # "cheap" left out of the query
        self.assertEqual(lk.sent[0][2], "Arcadia, CA")                          # where in location
        st = notes["parallelPlaces"]
        self.assertEqual((st["matched"], st["added"], st["outside"]), (1, 1, 2))
        self.assertEqual(derby["parallel"]["priceLevel"], 3)
        self.assertEqual(added[0]["parallel"]["priceLevel"], 1)                 # "$"
        cands += added
        plan = SW.parallel_criteria(plan, cands)
        self.assertEqual(plan["criteria"][0]["judgedByParallel"], SW.PARALLEL_FIELD_PRICE)
        self.assertEqual(plan["criteria"][1]["judgedByParallel"], SW.PARALLEL_FIELD_RATING)
        self.assertIn("price level for 2 candidates", plan["warning"])
        plan["weights"] = {**plan["weights"], "cheap": 0.15, "rated": 0.15}
        SA.score_all(cands, plan, relevance=lambda d, t: [0.5] * len(t))
        self.assertEqual((derby["parts"]["cheap"], derby["parts"]["rated"]), (round(1 / 3, 4), 1.0))
        self.assertEqual(added[0]["parts"]["cheap"], 1.0)
        SW.decisions_stage(cands, lk, notes)
        self.assertEqual(lk.sent[-1], ("decisions", 4))                         # ONE request, two questions a place
        top = sorted(cands, key=lambda c: -c["score"])[0]
        self.assertIn("independent", top["decisions"])
        self.assertEqual(notes["parallelDecisions"]["refusals"], 2)              # the second place: none answered
        why = SA.plain_why(derby, plan, "A/A")
        self.assertIn("Price level 3 of 4, rating tier excellent (Parallel Places)", why)
        self.assertNotIn("SECRET", why + json.dumps(SA.row(dict(derby, freeRank=1, rank=1))))
        self.assertNotIn("Cheap and delicious not judged", why)                 # judged for this place by its facts
        theme = SA.grade_theme(plan)
        self.assertIn("Where the text gives a price level, use it for cheap", theme)


class NameRuleOverEverything(unittest.TestCase):
    def test_added_places_get_the_name_rule_and_are_graded(self):
        from engine import seedarea as SA
        osm = [{"id": "o1", "title": "Taco Bell", "source": "OpenStreetMap", "tags": {"brand": "Taco Bell"}},
               {"id": "o2", "title": "Delia's Restaurant", "source": "OpenStreetMap", "tags": {"cuisine": "mexican"}}]
        par = [{"id": "par-1", "title": "Taco Bell Cantina", "source": "parallel"},        # a known chain's name
               {"id": "par-2", "title": "Villa's Tacos", "source": "parallel"},
               {"id": "par-3", "title": "Pho 79", "source": "parallel"}, {"id": "par-4", "title": "Pho 79", "source": "parallel"}]
        SA.mark_one_of_a_kind(osm + par)
        by = {c["id"]: c for c in osm + par}
        self.assertEqual([by[k]["oneOfAKind"] for k in ("o1", "o2", "par-1", "par-2", "par-3")], [False, True, False, True, False])
        self.assertTrue(by["par-2"]["brandUnknown"])
        self.assertFalse(by["o2"]["brandUnknown"])
        self.assertTrue(by["par-1"]["knownChain"])
        self.assertFalse(by["o1"]["knownChain"])                                 # its own brand tag, not a guess
        self.assertEqual(SA.facts_line(by["par-2"]), "no map entry: brand unknown; no other place in the area has this name.")
        plan = SA.parse_plan({"signals": ["oneOfAKind"], "description": "d"}, "one-of-a-kind dinners")
        why = SA.plain_why(dict(by["par-2"], kind="restaurant"), plan, "B/B")
        self.assertTrue(why.startswith("A restaurant (found by Parallel Places). Brand unknown: no map entry; no other place"), why)
        self.assertTrue(SA.carries_signal(by["par-2"]))                          # graded like any signal place
        self.assertFalse(SA.carries_signal(by["o2"]))


class EvidenceRule(unittest.TestCase):
    """A letter says how well a place's own evidence supports the request: a bare independent restaurant cannot get
    an A; a level-1, top-tier, positively distinctive one can (the grader stubbed: every place handed an A)."""

    def test_caps(self):
        from engine import seedarea as SA
        plan = SA.parse_plan({"criteria": [{"asks": "cheap", "judgedBy": []}, {"asks": "delicious", "judgedBy": []},
                                           {"asks": "one-of-a-kind", "judgedBy": ["OSM brand tag"]},
                                           {"asks": "dinners", "judgedBy": ["OSM kind of place"]}],
                              "kindsNeeded": [{"kind": "restaurant", "osmKey": "amenity", "osmValues": ["restaurant"]}]},
                             "cheap and delicious one-of-a-kind dinners")
        bare = {"id": "a", "title": "Krispy Rice", "source": "OpenStreetMap", "tags": {"cuisine": "japanese"}, "nameCount": 1}
        best = {"id": "b", "title": "Villa's Tacos", "source": "OpenStreetMap", "tags": {"start_date": "2017"},
                "parallel": {"priceLevel": 1, "rating": "excellent"}, "webNamed": 2}
        half = {"id": "c", "title": "The Derby", "source": "OpenStreetMap", "tags": {"start_date": "1922"},
                "parallel": {"rating": "excellent"}}
        plan = SA.refine_plan(plan, [bare, best, half])
        self.assertEqual([f["asks"] for f in plan["filters"]], ["dinners"])
        for c in (bare, best, half):
            c["_grade"] = {"g1": "A", "g2": "A"}
        half["_grade"]["g2"] = None                                             # judged once: no second letter
        self.assertEqual(SA.apply_evidence_caps([bare, best, half], plan), 2)
        self.assertEqual((bare["_grade"]["g1"], bare["_grade"]["g2"], bare["cappedAt"]), ("C", "C", "C"))
        self.assertEqual(bare["gradeModel"], {"g1": "A", "g2": "A"})                # the model's own letters kept
        self.assertEqual((best["_grade"]["g1"], best.get("cappedAt")), ("A", None))
        self.assertEqual((half["_grade"]["g1"], half["_grade"]["g2"]), ("B", None))   # no price level: B at most
        self.assertEqual(half["notJudgedOn"], ["cheap"])
        self.assertIn("Judged on delicious and one-of-a-kind; not on cheap (no evidence); held to B", SA.judged_line(half))
        nothing = {"id": "d", "title": "Plain Place", "source": "OpenStreetMap", "tags": {}, "nameCount": 1, "score": 0.9}
        for c in (bare, best, half):
            c["score"] = 0.6
        SA.final_rank([bare, best, half, nothing], plan)
        self.assertLess(best["rank"], half["rank"])
        self.assertLess(half["rank"], bare["rank"])
        # ungraded with no evidence: held to C like the graded bare one, so its higher score is all that separates them
        self.assertEqual(nothing["order"], round(0.7 * SA.NO_GRADE_VALUE + 0.3 * 0.9, 4))
        self.assertLess(nothing["order"], half["order"])


class Citations(unittest.TestCase):
    def test_a_citation_that_singles_a_place_out_is_positive_evidence(self):
        from engine import seedarea as SA
        from engine import seedweb as SW
        villa = {"id": "v", "title": "Villa's Tacos", "source": "OpenStreetMap", "tags": {"website": "https://villastacos.com/"},
                 "parallel": {"priceLevel": 1, "rating": "excellent", "town": "Highland Park, Los Angeles"}, "score": 0.6}
        other = {"id": "o", "title": "Corner Diner", "source": "OpenStreetMap", "tags": {}, "score": 0.5}
        cits = [{"url": "https://www.latimes.com/food/story/2023-08-10/villas-tacos-highland-park-review", "title": "Review"},
                {"url": "https://guide.michelin.com/us/en/california/restaurant/villa-s-tacos", "title": "Villa's Tacos - Michelin Guide"},
                {"url": "https://www.villastacos.com/about", "title": "About Villa's Tacos"},             # its own site
                {"url": "https://www.timeout.com/los-angeles/restaurants/best-tacos", "title": "The best tacos in LA"}]
        self.assertEqual(SW.cited_by(villa, cits), ["latimes.com", "guide.michelin.com"])
        self.assertEqual(SW.cited_by(other, cits), [])

        class Lk:
            stoppedBy = None

            def decisions(self, state, questions):
                self.n = len(questions)
                return {"ok": True, "answers": {}, "citations": cits}
        lk, notes = Lk(), {}
        cands = [villa, other] + [{"id": f"x{i}", "title": f"Place {i}", "source": "OpenStreetMap", "score": 0.1} for i in range(60)]
        SW.decisions_stage(cands, lk, notes)
        self.assertEqual(lk.n, 100)                                              # the top 50, two questions each
        self.assertEqual(villa["citedBy"], ["latimes.com", "guide.michelin.com"])
        self.assertIn("singled out by latimes.com and guide.michelin.com, per Parallel Decisions' citations", SA.positive_unique(villa))
        self.assertTrue(SA.carries_signal(villa))                                # graded beside the top 80
        plan = SA.parse_plan({"criteria": [{"asks": "one-of-a-kind", "judgedBy": ["OSM brand tag"]}]}, "one-of-a-kind dinners")
        self.assertEqual(SA.evidence_cap(villa, plan)[0], None)                  # no longer held to C
        self.assertEqual(SA.evidence_cap(other, plan)[0], "C")

    def test_decisions_asks_for_no_excerpts(self):
        import tempfile
        from engine import weblookup as W
        with tempfile.TemporaryDirectory() as d:
            http = FakeHttp([(200, {"answers": {}})])
            lk = W.ParallelLookup(Path(d), http=http, on=True, key=KEY, run_id="r")
            lk.decisions({"places": []}, {"q": {"type": "noul", "instructions": "x"}})
            self.assertEqual(http.calls[0][1]["advanced_settings"], {"include_excerpts": False})


class NotSinglingOut(unittest.TestCase):
    def test_the_named_list_and_both_rules(self):
        from engine import seedweb as SW
        for u in ("https://maps.apple.com/place?q=x", "https://www.google.com/maps/place/x", "https://www.yelp.com/biz/x",
                  "https://www.yelp.com/search?find_desc=Cheap", "https://www.tripadvisor.com/Restaurant_Review-x",
                  "https://www.opentable.com/features/x", "https://www.doordash.com/store/x",
                  "https://www.facebook.com/x", "https://www.instagram.com/x/"):
            self.assertFalse(SW.singles_out({"url": u}), u)
        self.assertFalse(SW.singles_out({"url": None, "displayedUrl": "www.yelp.com › search"}))   # a linkless result
        for u in ("https://www.latimes.com/food/x", "https://guide.michelin.com/x", "https://www.google.com/search?q=x",
                  "https://la.eater.com/maps/best"):
            self.assertTrue(SW.singles_out({"url": u}), u)
        self.assertIn("opentable.com", SW.NOT_SINGLING_OUT)
        c = {"id": "m", "title": "Maciel's Plant-Based Butcher Shop", "source": "OpenStreetMap", "tags": {}}
        cits = [{"url": "https://maps.apple.com/place?q=maciels-plant-based-butcher-shop", "title": "Maciel's Plant-Based Butcher Shop"}]
        self.assertEqual(SW.cited_by(c, cits), [])
        derby = {"id": "d", "title": "The Derby", "lat": 34.1393, "lon": -118.0353, "source": "OpenStreetMap", "tags": {}}
        res = {"ok": True, "results": [
            {"url": "https://www.opentable.com/features/worth-the-drive-monrovia", "title": "Worth the drive: The Derby", "snippet": ""},
            {"url": "https://wanderlog.com/list/x", "title": "Cheap eats in Arcadia: The Derby", "snippet": ""}]}

        class Lk:
            stoppedBy = None

            def search(self, q):
                return res
        notes = {}
        SW.search_stage([derby], ["Arcadia"], "cheap dinners", Lk(), lambda t: {"lat": 34.1397, "lon": -118.0353}, notes)
        self.assertEqual(derby["webNamed"], 1)                                   # wanderlog only, not opentable
        self.assertEqual(notes["search"]["notCounted"], 1)


class NamesAndWarnings(unittest.TestCase):
    def test_town_suffix_is_trimmed_and_the_limits_are_said(self):
        from engine import seedarea as SA
        from engine import seedweb as SW
        self.assertEqual(SW.place_name("Chubby Don | Arcadia"), "Chubby Don")
        self.assertEqual(SW.place_name("Hen&Heifer"), "Hen&Heifer")
        self.assertEqual(SW.place_name("A | B | Pasadena, CA"), "A")
        plan = SA.parse_plan({"criteria": [{"asks": "cheap", "judgedBy": []}]}, "cheap dinners")
        p = SW.parallel_criteria(plan, [{"id": "x", "parallel": {"priceLevel": 1, "rating": "great"}}])
        self.assertIn("The chain list is only as good as the map's brand tags", p["warning"])
        self.assertIn("The grade sorts before the score", p["warning"])


class Provider(unittest.TestCase):
    def test_choice_by_config(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsInstance(W.provider("onebrowser", Path(d)), W.Lookup)
            self.assertIsInstance(W.provider("parallel", Path(d)), W.ParallelLookup)
            with mock.patch.dict("os.environ", {"JE_LOOKUP_PROVIDER": "parallel"}):
                self.assertIsInstance(W.provider(data=Path(d)), W.ParallelLookup)
            with self.assertRaises(ValueError):
                W.provider("serper", Path(d))


if __name__ == "__main__":
    unittest.main()
