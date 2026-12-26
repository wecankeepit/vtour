"""engine/seedarea.py: the search area, the plan's parsing, the free scoring and ranking, the merge."""
import json
import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import seedarea as SA  # noqa: E402

LA_A, LA_B, LA_ROAD = (34.105388, -117.709882), (34.1117266, -118.1859477), 50194.8


class Area(unittest.TestCase):
    def test_the_ellipse_follows_the_budget(self):
        e, a = SA.search_area(LA_A, LA_B, LA_ROAD, "ride")
        self.assertEqual(a["majorM"], round(1.4 * LA_ROAD / 1.2))      # |AP| + |PB| = 2a
        self.assertTrue(e.contains(*LA_A) and e.contains(*LA_B))
        b = a["halfWidthM"]
        self.assertAlmostEqual(b, math.sqrt((a["majorM"] / 2) ** 2 - (a["straightM"] / 2) ** 2), delta=2)
        # every outline point sums to the major axis (within the local projection's error)
        for lon, lat in a["outline"][::9]:
            s = SA.haversine(LA_A, (lat, lon)) + SA.haversine((lat, lon), LA_B)
            self.assertAlmostEqual(s / a["majorM"], 1.0, delta=0.003)
        self.assertEqual(a["outline"][0], a["outline"][-1])            # closed

    def test_a_place_beyond_the_budget_is_outside(self):
        e, a = SA.search_area(LA_A, LA_B, LA_ROAD, "ride")
        mid = ((LA_A[0] + LA_B[0]) / 2, (LA_A[1] + LA_B[1]) / 2)
        just_in = (mid[0] + 0.95 * a["halfWidthM"] / 111195, mid[1])  # roughly perpendicular to A-B here
        just_out = (mid[0] + 1.05 * a["halfWidthM"] / 111195, mid[1])
        self.assertTrue(e.contains(*just_in))
        self.assertFalse(e.contains(*just_out))
        self.assertFalse(e.contains(LA_A[0], LA_A[1] + 0.5))           # 46 km east of A

    def test_a_short_straight_trip_keeps_the_minimum_half_width(self):
        a_pt, b_pt = (39.29, -76.61), (39.30, -76.61)                   # 1.1 km
        e, a = SA.search_area(a_pt, b_pt, 1000.0, "walk")   # the budget alone: 175 m either side
        self.assertEqual(a["halfWidthM"], 300)
        self.assertGreater(a["majorM"], a["straightM"])
        e, a = SA.search_area(a_pt, b_pt, 1000.0, "ride")
        self.assertEqual(a["halfWidthM"], 2000)
        # a road far longer than the line (a winding road): the axis is never shorter than A-B
        e, a = SA.search_area(a_pt, b_pt, 400.0, "ride")
        self.assertGreaterEqual(a["majorM"], a["straightM"])

    def test_tiles_cover_the_area_and_skip_the_far_corners(self):
        e, _ = SA.search_area(LA_A, LA_B, LA_ROAD, "ride")
        ts = SA.tiles(e)
        s, w, n, ea = e.bbox()
        every = math.ceil((n - s) / 0.1 + 1) * math.ceil((ea - w) / 0.1 + 1)
        self.assertLess(len(ts), every)
        for lat, lon in [LA_A, LA_B, ((LA_A[0] + LA_B[0]) / 2, (LA_A[1] + LA_B[1]) / 2)]:
            self.assertTrue(any(t[0] <= lat <= t[2] and t[1] <= lon <= t[3] for t in ts))

    def test_detour_is_half_the_extra_straight_line(self):
        e, _ = SA.search_area(LA_A, LA_B, LA_ROAD, "ride")
        self.assertAlmostEqual(e.detour_m(*LA_A), 0.0, delta=1)


class Plan(unittest.TestCase):
    def test_a_good_answer(self):
        p = SA.parse_plan(json.dumps({"fame": "against", "favourKinds": ["oddity", "folk art"], "avoidKinds": [],
                                      "signals": ["atlasObscura"], "variety": True,
                                      "description": "curious, unusual, hidden places", "kindsNeeded": [],
                                      "criteria": [{"asks": "unusual", "judgedBy": ["Atlas Obscura flag"]}],
                                      "stopsWanted": 6, "why": "offbeat"}),
                          "points of interest along the lines of Atlas Obscura")
        self.assertEqual(p["fame"], "against")
        self.assertEqual(p["signals"], ["atlasObscura"])
        self.assertEqual(p["favourKinds"], ["oddity", "folk art"])
        self.assertNotIn("fixed", p)
        self.assertAlmostEqual(sum(p["weights"].values()), 1.0, places=3)
        self.assertIn("atlasObscura", p["weights"])
        self.assertIn("kinds", p["weights"])

    def test_a_malformed_answer_falls_back_field_by_field(self):
        p = SA.parse_plan({"fame": "very", "favourKinds": "museums", "signals": ["atlasObscura", "stars", 3],
                           "description": "  "}, "old mills")
        self.assertEqual(p["fame"], "for")
        self.assertEqual(p["favourKinds"], [])
        self.assertEqual(p["signals"], ["atlasObscura"])       # an unknown signal is dropped
        self.assertEqual(p["description"], "old mills")        # the prompt as written
        self.assertTrue({"fame", "favourKinds", "description"} <= set(p["fixed"]))
        self.assertEqual(SA.parse_plan("not json", "x")["fame"], "for")

    def test_dinners_say_what_nothing_judges(self):
        p = SA.parse_plan({"fame": "neutral", "favourKinds": ["restaurant"], "avoidKinds": [],
                           "signals": ["oneOfAKind", "michelin"], "variety": True,
                           "description": "independent restaurants for an evening meal",
                           "kindsNeeded": [{"kind": "restaurant", "osmKey": "amenity",
                                            "osmValues": ["restaurant", "fast_food", "Food Court", "x;y"]},
                                           {"kind": "bar", "osmKey": "nightlife", "osmValues": ["bar"]}],
                           "criteria": [{"asks": "cheap", "judgedBy": []},
                                        {"asks": "delicious", "judgedBy": ["Yelp stars"]},
                                        {"asks": "one-of-a-kind", "judgedBy": ["OSM brand tag",
                                                                               "name repeated elsewhere in the area"]}],
                           "stopsWanted": 40, "why": "dinner"}, "cheap and delicious one-of-a-kind dinners")
        self.assertEqual(p["kindsNeeded"], [{"kind": "restaurant", "osmKey": "amenity", "osmValues": ["restaurant", "fast_food"]}])
        self.assertEqual(p["criteria"][0], {"asks": "cheap", "judgedBy": None})
        self.assertEqual(p["criteria"][1], {"asks": "delicious", "judgedBy": None})   # data we do not hold
        self.assertEqual(p["criteria"][2]["judgedBy"], ["OSM brand tag", "name repeated elsewhere in the area"])
        self.assertEqual(p["unjudged"], ["cheap", "delicious"])
        self.assertIsNone(p["stopsWanted"])                                    # 40, with no words of the prompt
        self.assertIn("without words of the prompt", p["stopsWantedDropped"])
        self.assertEqual(p["signals"], ["oneOfAKind"])
        self.assertEqual(SA.selectors_for(p), ('nwr["amenity"~"^(restaurant|fast_food)$"]' + SA.TS.OSM_NAMED,))
        self.assertEqual(SA.selectors_for(SA.default_plan()), SA.TS.OSM_SELECTORS)
        theme = SA.grade_theme(p)
        self.assertIn("Judge each place on: cheap, delicious and one-of-a-kind", theme)
        self.assertIn(SA.EVIDENCE_RULE, theme)
        self.assertIn("nothing about distance, closeness or the route", theme)
        self.assertTrue(p["warning"].startswith("NOT JUDGED: cheap, delicious."))
        self.assertIn("on one-of-a-kind alone", p["warning"])
        self.assertEqual(SA.short_topic(p), "one-of-a-kind")
        self.assertIsNone(SA.grade_theme(SA.default_plan()))
        # nothing judged at all: the prompt with the warning not to invent
        q = SA.parse_plan({"criteria": [{"asks": "cheap", "judgedBy": []}]}, "cheap eats")
        self.assertIn("A place with no evidence on one of the criteria is a B at most", SA.grade_theme(q))
        self.assertIsNone(SA.default_plan().get("warning"))

    def test_coverage_decides_what_is_judged(self):
        # the model claimed "cheap" is judged by a description tag; 1 of 20 places has one
        plan = SA.parse_plan({"fame": "neutral", "signals": ["oneOfAKind"], "description": "d", "kindsNeeded": [],
                              "criteria": [{"asks": "cheap", "judgedBy": ["OSM description tag"]},
                                           {"asks": "one-of-a-kind", "judgedBy": ["OSM brand tag", "OSM start_date tag"]}]},
                             "cheap one-of-a-kind dinners")
        self.assertEqual(plan["unjudged"], [])
        cands = [{"id": f"o{i}", "title": f"Place {i}", "source": "OpenStreetMap",
                  "tags": {"description": "cheap eats"} if i == 0 else {}} for i in range(20)]
        p = SA.refine_plan(plan, cands)
        self.assertEqual(p["criteria"][0], {"asks": "cheap", "judgedBy": None, "dropped": ["OSM description tag"]})
        self.assertEqual(p["criteria"][1]["judgedBy"], ["OSM brand tag"])          # start_date: on none of them
        self.assertEqual(p["coverage"]["OSM description tag"], 0.05)
        self.assertEqual(p["unjudged"], ["cheap"])
        self.assertTrue(p["warning"].startswith("NOT JUDGED: cheap."))
        self.assertIn("absence of evidence never earns an A", SA.grade_theme(p))
        self.assertEqual(plan["unjudged"], [])                                     # the original is left as it was

    def test_a_field_judges_only_what_it_states(self):
        plan = SA.parse_plan({"criteria": [{"asks": "cheap", "judgedBy": ["OSM website tag"]},
                                           {"asks": "dinner", "judgedBy": ["OSM opening_hours tag", "OSM kind of place"]},
                                           {"asks": "one-of-a-kind", "judgedBy": ["OSM brand tag", "OSM start_date tag"]}]},
                             "cheap one-of-a-kind dinners")
        cands = [{"id": f"o{i}", "title": f"P{i}", "source": "OpenStreetMap",
                  "tags": {"website": "w", "opening_hours": "17:00-22:00", "start_date": "1950"}} for i in range(5)]
        p = SA.refine_plan(plan, cands)
        self.assertIsNone(p["criteria"][0]["judgedBy"])                  # a website says nothing about price
        self.assertEqual(p["criteria"][1]["judgedBy"], ["OSM brand tag", "OSM start_date tag"])
        self.assertEqual([f["asks"] for f in p["filters"]], ["dinner"])   # a meal is a filter, not a criterion
        self.assertEqual(len(p["criteria"]), 2)
        self.assertEqual(p["unjudged"], ["cheap"])
        self.assertTrue(SA.field_can_judge("Wikipedia text", "delicious"))

    def test_greek_names_in_english(self):
        self.assertEqual(SA.fallback_english("Άγιος Δημήτριος"), "Saint Dimitrios")
        self.assertTrue(SA.names_agree("Saint Demetrius", "Άγιος Δημήτριος"))
        self.assertTrue(SA.names_agree("Church of Saint Nicholas", "Εκκλησία Αγίου Νικολάου"))
        self.assertFalse(SA.names_agree("A lovely place", "Γραφεία ορυχείων Νίκου Καζαντζάκη"))

    def test_one_of_a_kind_is_no_brand_and_an_unrepeated_name(self):
        cs = [{"id": f"o{i}", "title": t, "source": "OpenStreetMap", "tags": tags} for i, (t, tags) in enumerate([
            ("Taco Bell", {"brand": "Taco Bell"}), ("El Tepeyac Cafe", {}), ("Pho 79", {}), ("Pho 79", {}),
            ("Philippe the Original", {"cuisine": "sandwich"})])]
        self.assertEqual(SA.mark_one_of_a_kind(cs), 2)
        ch = [{"id": f"p{i}", "title": t, "source": "OpenStreetMap", "tags": {}} for i, t in
              enumerate(["Pizza Hut / WingStreet", "Pizza Hut", "Pho 79 - Alhambra", "Pho 79", "Tam O'Shanter"])]
        SA.mark_one_of_a_kind(ch)
        self.assertEqual([c["oneOfAKind"] for c in ch], [False, False, False, False, True])
        self.assertEqual([c["oneOfAKind"] for c in cs], [False, True, False, False, True])
        self.assertEqual(SA.facts_line(cs[3]), "Map entry: no brand tag; 1 other place shares this name in the area.")
        self.assertEqual(SA.facts_line(cs[0]), "Map entry: brand=Taco Bell; no other place in the area has this name.")
        self.assertEqual(SA.facts_line(cs[4]), "Map entry: cuisine=sandwich; no brand tag; no other place in the area has this name.")
        self.assertEqual(SA.osm_blurb({"cuisine": "mexican;burger", "start_date": "1955"}, "restaurant"),
                         "A restaurant serving mexican, burger food since 1955.")

    def test_stops_wanted_only_when_the_prompt_implies_a_count(self):
        atlas = "points of interest along the lines of Atlas Obscura"
        p = SA.parse_plan({"stopsWanted": 5, "description": "d"}, atlas)                 # a number, no why
        self.assertIsNone(p["stopsWanted"])
        p = SA.parse_plan({"stopsWanted": 5, "stopsWantedWhy": "five odd places", "description": "d"}, atlas)
        self.assertIsNone(p["stopsWanted"])                                              # words not in the prompt
        p = SA.parse_plan({"stopsWanted": 1, "stopsWantedWhy": "dinner", "description": "d"}, "a cheap Dinner, please")
        self.assertEqual((p["stopsWanted"], p["stopsWantedWhy"]), (1, "dinner"))
        p = SA.parse_plan({"stopsWanted": 3, "stopsWantedWhy": "three viewpoints", "description": "d"},
                          "three viewpoints over the valley")
        self.assertEqual(p["stopsWanted"], 3)
        p = SA.parse_plan({"stopsWanted": 30, "stopsWantedWhy": "thirty bakeries", "description": "d"}, "thirty bakeries")
        self.assertEqual(p["stopsWanted"], SA.MAX_STOPS)                                 # clamped
        p = SA.parse_plan({"description": "d"}, atlas)
        self.assertIsNone(p["stopsWanted"])
        self.assertNotIn("stopsWantedDropped", p)
        self.assertEqual(SA.PLAN_VERSION, "p5")                                          # the cached plans asked again

    def test_position_only_with_the_prompt_s_words(self):
        p = SA.parse_plan({"position": "end", "positionWhy": "dinner", "description": "d"}, "a cheap dinner on the way")
        self.assertEqual((p["position"], p["positionWhy"]), ("end", "dinner"))
        p = SA.parse_plan({"position": "start", "positionWhy": "to start", "description": "d"}, "coffee to start the day")
        self.assertEqual(p["position"], "start")
        p = SA.parse_plan({"position": "end", "description": "d"}, "points of interest along the lines of Atlas Obscura")
        self.assertIsNone(p["position"])                                                 # no words: no value
        self.assertIn("without words of the prompt", p["positionDropped"])
        p = SA.parse_plan({"position": "evening", "positionWhy": "dinner", "description": "d"}, "dinner")
        self.assertIsNone(p["position"])
        self.assertIsNone(SA.default_plan()["position"])

    def test_the_best_near_the_direct_route_are_graded_too(self):
        far = [{"id": f"f{i:03d}", "score": 0.9 - i * 0.001, "offRouteM": 5000.0} for i in range(120)]
        near = [{"id": f"n{i:02d}", "score": 0.2 - i * 0.001, "offRouteM": 300.0} for i in range(60)]
        pick = {c["id"] for c in SA.grade_pick(far + near, 80)}
        self.assertEqual(sum(1 for i in pick if i.startswith("f")), 80)
        self.assertEqual(sum(1 for i in pick if i.startswith("n")), SA.NEAR_ROUTE_TOP)   # the best 40 of the 60 near
        self.assertIn("n00", pick)
        self.assertNotIn("n59", pick)

    def test_neutral_fame_has_no_notability_weight(self):
        w = SA.weights_for("neutral", [], [])
        self.assertEqual(w["notability"], 0.0)
        self.assertEqual(w["relevance"], round(0.6 / 0.7, 4))
        self.assertEqual(SA.weights_for("neutral", [], [], 0.0)["relevance"], 1.0)

    def test_the_default_plan_and_the_one_call(self):
        self.assertEqual(SA.plan_from_prompt("")["source"], "default")

        class Api:
            calls = 0

            def ask(self, prompt, schema=None, max_out=0):
                Api.calls += 1
                assert "Atlas Obscura" in prompt and schema is SA.PLAN_SCHEMA
                return json.dumps({"fame": "against", "favourKinds": [], "avoidKinds": [], "signals": ["atlasObscura"],
                                   "variety": True, "description": "odd places", "why": "w"}), 300, 60

        class Spend:
            usd = 0.0

            def check(self, est, what):
                assert est < 0.01

            def add(self, tin, tout):
                self.tin = tin

        p = SA.plan_from_prompt("points of interest along the lines of Atlas Obscura", api=Api(), spend=Spend(), cache=False)
        self.assertEqual((Api.calls, p["source"], p["fame"]), (1, "grader", "against"))

        class Broken:
            def ask(self, *a, **k):
                raise RuntimeError("Gemini 503")
        p = SA.plan_from_prompt("old mills", api=Broken(), spend=Spend(), cache=False)
        self.assertEqual((p["source"], p["description"]), ("fallback", "old mills"))


def cand(cid, title, sitelinks=0, kind="museum", ao=False, her=False, desc=""):
    return {"id": cid, "title": title, "lat": 34.1, "lon": -118.0, "source": "Wikipedia", "sourceUrl": "u",
            "sitelinks": sitelinks, "kind": kind, "kinds": [kind], "atlasObscura": ao, "heritage": her,
            "description": desc}


class Scoring(unittest.TestCase):
    def rel(self, table):
        return lambda text, texts: [table.get(t.split(".")[0], 0.0) for t in texts]

    def test_notability_weighs_but_never_cuts(self):
        cs = [cand("a", "Famous Hall", 60), cand("b", "Tiny Odd Museum", 1)]
        SA.score_all(cs, SA.default_plan(), relevance=self.rel({"Famous Hall": 0.2, "Tiny Odd Museum": 0.9}))
        a, b = cs
        self.assertGreater(b["score"], a["score"])             # one sitelink, but what was asked for
        self.assertEqual(SA.notability(0), 0.0)
        self.assertEqual(SA.notability(SA.NOTABLE_SITELINKS), 1.0)
        self.assertEqual(SA.notability(10_000), 1.0)
        for c in cs:
            self.assertTrue(0.0 <= c["score"] <= 1.0)
            self.assertIn("freeRank", c)

    def test_fame_against_prefers_the_lesser_known(self):
        cs = [dict(cand("a", "Famous Hall", 64), wikidata="Q1"), dict(cand("b", "Small Hall", 1), wikidata="Q2")]
        plan = SA.parse_plan({"fame": "against", "favourKinds": [], "avoidKinds": [], "signals": [],
                              "variety": False, "description": "d", "why": ""}, "p")
        SA.score_all(cs, plan, relevance=self.rel({"Famous Hall": 0.5, "Small Hall": 0.5}))
        self.assertGreater(cs[1]["score"], cs[0]["score"])
        self.assertEqual(cs[0]["notability"], 1.0)              # the field keeps the plain notability
        self.assertEqual(cs[0]["parts"]["notability"], 0.0)     # the part is what the plan made of it
        # a map entry with no Wikidata item is unknown, not obscure: half the part, not all of it
        osm = dict(cand("o", "Small Hall", 0), source="OpenStreetMap")
        wd = dict(cand("w", "Small Hall", 0), wikidata="Q9")
        SA.score_all([osm, wd], plan, relevance=self.rel({"Small Hall": 0.5}))
        self.assertEqual((osm["parts"]["notability"], wd["parts"]["notability"]), (0.5, 1.0))

    def test_the_atlas_obscura_signal_and_kinds(self):
        cs = [cand("a", "Plain Place", 5), cand("b", "Odd Place", 5, ao=True), cand("c", "Mill", 5, kind="watermill")]
        plan = SA.parse_plan({"fame": "neutral", "favourKinds": ["watermill"], "avoidKinds": [],
                              "signals": ["atlasObscura"], "variety": False, "description": "d", "why": ""}, "p")
        SA.score_all(cs, plan, relevance=self.rel({}))
        by = {c["id"]: c for c in cs}
        self.assertEqual(by["b"]["parts"]["atlasObscura"], 1.0)
        self.assertGreater(by["b"]["score"], by["a"]["score"])
        self.assertEqual(by["c"]["parts"]["kinds"], 1.0)
        self.assertGreater(by["c"]["score"], by["a"]["score"])

    def test_an_avoided_kind_sinks(self):
        cs = [cand("a", "St Mary", 20, kind="church"), cand("b", "Old Fort", 20, kind="fort")]
        plan = SA.parse_plan({"fame": "for", "favourKinds": [], "avoidKinds": ["church"], "signals": [],
                              "variety": False, "description": "d", "why": ""}, "p")
        SA.score_all(cs, plan, relevance=self.rel({"St Mary": 0.8, "Old Fort": 0.6}))
        self.assertTrue(cs[0]["parts"]["avoided"])
        self.assertLess(cs[0]["score"], cs[1]["score"])

    def test_variety_spreads_the_kinds_in_the_free_order(self):
        cs = [cand(f"c{i}", f"Church {i}", 10, kind="church") for i in range(5)] + [cand("m", "Museum", 10)]
        rel = {f"Church {i}": 0.80 - 0.01 * i for i in range(5)}
        rel["Museum"] = 0.70
        plan = SA.default_plan()
        SA.score_all(cs, plan, relevance=self.rel(rel))
        order = [c["id"] for c in sorted(cs, key=lambda c: c["freeRank"])]
        self.assertLess(order.index("m"), 5)                    # the museum is not last behind five churches
        self.assertEqual(order[0], "c0")
        self.assertEqual(sorted(c["freeRank"] for c in cs), list(range(1, 7)))
        plan["variety"] = False
        SA.score_all(cs, plan, relevance=self.rel(rel))
        self.assertEqual([c["id"] for c in sorted(cs, key=lambda c: c["freeRank"])][-1], "m")

    def test_final_rank_by_one_number(self):
        cs = [cand(x, x, 5) for x in "abcd"]
        SA.score_all(cs, SA.default_plan(), relevance=self.rel({"a": 0.9, "b": 0.8, "c": 0.7, "d": 0.6}))
        cs[1]["_grade"] = {"g1": "A", "g2": "A"}     # b: A twice
        cs[0]["_grade"] = {"g1": "C"}                # a: C once
        SA.final_rank(cs)
        by = {c["id"]: c for c in cs}
        self.assertEqual(by["b"]["order"], round(0.7 * 1.0 + 0.3 * by["b"]["score"], 4))
        self.assertEqual(by["c"]["order"], round(0.7 * SA.NO_GRADE_VALUE + 0.3 * by["c"]["score"], 4))
        self.assertEqual([c["id"] for c in sorted(cs, key=lambda c: c["rank"])], ["b", "a", "c", "d"])   # no letter < C
        self.assertEqual(SA.row(dict(by["b"], freeRank=1))["order"], by["b"]["order"])


class Merge(unittest.TestCase):
    def test_osm_joins_its_item_or_a_same_named_place_nearby(self):
        wd = [dict(cand("wd-Q1", "Griffith Observatory", 40), lat=34.1184, lon=-118.3004, wikidata="Q1"),
              dict(cand("wd-Q2", "Old Mill", 3), lat=34.13, lon=-118.10, wikidata="Q2")]
        osm = [{"id": "osm-w1", "title": "Griffith Observatory", "lat": 34.1185, "lon": -118.3003, "source": "OpenStreetMap",
                "sourceUrl": "o1", "kind": "museum", "wikidata": "Q1", "tags": {}},
               {"id": "osm-n2", "title": "The Old Mill", "lat": 34.1302, "lon": -118.1001, "source": "OpenStreetMap",
                "sourceUrl": "o2", "kind": "attraction", "wikidata": None, "tags": {}},
               {"id": "osm-n3", "title": "Old Mill", "lat": 34.20, "lon": -118.10, "source": "OpenStreetMap",
                "sourceUrl": "o3", "kind": "ruins", "wikidata": None, "tags": {}}]
        out, merged = SA.merge(wd, osm)
        self.assertEqual(merged, 2)
        self.assertEqual(len(out), 3)                            # the far Old Mill (8 km) is its own place
        g = next(c for c in out if c["id"] == "wd-Q1")
        self.assertEqual(g["alsoIn"], [{"source": "OpenStreetMap", "url": "o1"}])
        far = next(c for c in out if c["id"] == "osm-n3")
        self.assertEqual((far["sitelinks"], far["atlasObscura"]), (0, False))

    def test_the_same_place_in_two_scripts_is_one(self):
        wd = [dict(cand("wd-Q56476660", "Agia Paraskevi church, Platsa", 0, kind="church"), lat=36.80703, lon=22.31794,
                   wikidata="Q56476660")]
        osm = [{"id": "osm-n1", "title": "Αγία Παρασκευή", "lat": 36.8072, "lon": 22.3181, "source": "OpenStreetMap",
                "sourceUrl": "o1", "kind": "church", "wikidata": None, "tags": {}},
               {"id": "osm-n2", "title": "Λαογραφική Συλλογή Μάνης", "lat": 36.805579, "lon": 22.318372,
                "source": "OpenStreetMap", "sourceUrl": "o2", "kind": "museum", "wikidata": None, "tags": {}},
               {"id": "osm-n3", "title": "Mani Folklore Collection", "lat": 36.80560, "lon": 22.31840,
                "source": "OpenStreetMap", "sourceUrl": "o3", "kind": "museum", "wikidata": None, "tags": {}},
               {"id": "osm-n4", "title": "Αγία Παρασκευή", "lat": 36.8300, "lon": 22.3181, "source": "OpenStreetMap",
                "sourceUrl": "o4", "kind": "church", "wikidata": None, "tags": {}}]   # 2.5 km away: another church
        out, merged = SA.merge(wd, osm)
        self.assertEqual(merged, 2)
        self.assertEqual(sorted(c["id"] for c in out), ["osm-n2", "osm-n4", "wd-Q56476660"])
        self.assertFalse(SA.across_scripts({"title": "Old Mill"}, {"title": "Old Mill Road"}))  # Latin only: not this rule

    def test_english_names_keep_the_original(self):
        cs = [{"id": "a", "title": "Οικία Patrick Leigh Fermor Μουσείο Μπενάκη", "tags": {}},
              {"id": "b", "title": "Λαογραφική Συλλογή Μάνης", "tags": {"name:en": "Mani Folklore Collection"}},
              {"id": "c", "title": "Γραφεία ορυχείων Νίκου Καζαντζάκη", "tags": {}},
              {"id": "d", "title": "Leuktron Castle", "tags": {}}]

        class Api:
            def ask(self, prompt, schema=None, max_out=0):
                assert "0: Οικία Patrick" in prompt and "1: Γραφεία" in prompt and "Λαογραφική" not in prompt
                return json.dumps({"names": [{"i": 0, "name": "Patrick Leigh Fermor House, Benaki Museum"},
                                             {"i": 1, "name": "A lovely place"}]}), 200, 40

        class Spend:
            model = "m"

            def check(self, est, what):
                pass

            def add(self, tin, tout):
                pass
        st = SA.english_names(cs, spend=Spend(), api=Api(), cache=False)
        by = {c["id"]: c for c in cs}
        self.assertEqual(by["a"]["title"], "Patrick Leigh Fermor House, Benaki Museum")
        self.assertEqual(by["a"]["titleOriginal"], "Οικία Patrick Leigh Fermor Μουσείο Μπενάκη")
        self.assertEqual(by["b"]["title"], "Mani Folklore Collection")                 # OSM's own name:en
        self.assertEqual(by["c"]["nameBy"], "transliteration")                         # the model's answer failed the check
        self.assertNotIn("titleOriginal", by["d"])
        self.assertEqual((st["tags"], st["model"], st["transliterated"]), (1, 1, 1))
        row = SA.row(dict(by["a"], lat=1, lon=2, source="OpenStreetMap", sourceUrl="u"))
        self.assertEqual(row["nameOriginal"], "Οικία Patrick Leigh Fermor Μουσείο Μπενάκη")
        # no spend (--no-grade): transliterations only, no call
        cs2 = [{"id": "x", "title": "Σπίτι Νίκου Καζαντζάκη", "tags": {}}]
        SA.english_names(cs2, cache=False)
        self.assertEqual(cs2[0]["title"], "Nikou Kazantzaki House")

    def test_english_names_cache_reuses_translations_at_zero_spend(self):
        import tempfile
        from unittest import mock
        from engine import net as N
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(N, "SHARED_CACHE", Path(tmp) / "cache"):
                calls = []

                class Api:
                    def ask(self, prompt, schema=None, max_out=0):
                        calls.append(prompt)
                        return json.dumps({"names": [{"i": 0, "name": "Patrick Leigh Fermor House, Benaki Museum"},
                                                     {"i": 1, "name": "Bad unrelated text"}]}), 100, 20

                class Spend:
                    model = "gemini-3.5-flash-lite"
                    def check(self, est, what): pass
                    def add(self, tin, tout): pass

                # First run calls the model and caches only the accepted name.
                cs1 = [{"id": "a", "title": "Οικία Patrick Leigh Fermor Μουσείο Μπενάκη", "tags": {}},
                       {"id": "c", "title": "Γραφεία ορυχείων Νίκου Καζαντζάκη", "tags": {}}]
                st1 = SA.english_names(cs1, spend=Spend(), api=Api(), cache=True)
                self.assertEqual((len(calls), st1["cached"], st1["model"], st1["transliterated"]), (1, 0, 1, 1))

                # Second run with the cached place + zero spend reuses the cache without calling the model.
                cs2 = [{"id": "a", "title": "Οικία Patrick Leigh Fermor Μουσείο Μπενάκη", "tags": {}}]
                st2 = SA.english_names(cs2, spend=None, api=Api(), cache=True)
                self.assertEqual(len(calls), 1)
                self.assertEqual((st2["cached"], st2["model"], st2["transliterated"]), (1, 1, 0))
                self.assertEqual(cs2[0]["title"], "Patrick Leigh Fermor House, Benaki Museum")

    def test_wikidata_rows_inside_the_ellipse_only(self):
        e, _ = SA.search_area(LA_A, LA_B, LA_ROAD, "ride")

        def sparql(q):
            if "COUNT" in q:
                return {"results": {"bindings": [{"n": {"value": "3"}}]}}
            return {"results": {"bindings": [
                {"item": {"value": "http://www.wikidata.org/entity/Q5"}, "lat": {"value": "34.11"},
                 "lon": {"value": "-117.95"}, "sitelinks": {"value": "2"}, "ao": {"value": "x-y"},
                 "p31": {"value": "Q33506"}, "label": {"value": "Odd Museum"}},
                {"item": {"value": "http://www.wikidata.org/entity/Q6"}, "lat": {"value": "35.5"},
                 "lon": {"value": "-117.95"}, "sitelinks": {"value": "9"}}]}}
        items, st = SA.wikidata_area(e, sparql=sparql)
        self.assertEqual(set(items), {"Q5"})
        self.assertTrue(items["Q5"]["atlasObscura"])
        self.assertEqual(items["Q5"]["p31"], ["Q33506"])
        self.assertEqual(st["leftOut"], 3 * st["tiles"])
        wd, dropped = SA.wd_candidates(items, {"Q33506": "museum"})
        self.assertEqual((wd[0]["source"], wd[0]["kind"], wd[0]["title"]), ("Wikidata", "museum", "Odd Museum"))

    def test_a_failing_tile_is_split_then_given_up(self):
        e, _ = SA.search_area((39.29, -76.61), (39.30, -76.61), 1150.0, "walk")
        calls = []

        def sparql(q):
            calls.append(q)
            raise TimeoutError("504")
        items, st = SA.wikidata_area(e, sparql=sparql, count=False)
        self.assertEqual(items, {})
        self.assertGreater(st["split"], 0)
        self.assertGreater(st["failed"], 0)


if __name__ == "__main__":
    unittest.main()
