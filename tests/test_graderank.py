"""engine/graderank.py against a fake Gemini: the request, shuffle then label, packing, parsing and salvage, the
retry, round 2, the majority-judgment order, the name check, the caps, the cache, the fallback, the fill and the
"what" in tourstops. No network.

    .venv\\Scripts\\python -m unittest tests.test_graderank -v
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import decisionrank as D  # noqa: E402
from engine import graderank as G  # noqa: E402
from engine import tourrank as K  # noqa: E402
from engine import tourstops as S  # noqa: E402

KEY = "GEM-SECRET-KEY"
REAL_GEMINI, REAL_SPEND = G.Gemini, G.Spend


class FakeGemini:
    """Reads the prompt and answers as googlong's model would be asked to. grade(title, theme, rnd, n) ->
    (letter, rationale) or None (no verdict); n counts how often that title was graded in that round and theme.
    what(title, theme) -> the summary. Records every call."""

    def __init__(self, grade=None, what=None, status=200, mangle=None, fail_first=0):
        self.grade = grade or (lambda title, theme, rnd, n: ("D", "A building with no bearing"))
        self.what = what or (lambda title, theme: f"{title} is a building built in 1890.")
        self.status, self.mangle, self.fail_first = status, mangle, fail_first
        self.calls, self.seen = [], {}

    @staticmethod
    def kind(prompt):
        return "what" if "You annotate one place" in prompt else "r2" if "a second time" in prompt else "r1"

    def prompt_of(self, call):
        return call[1]["contents"][0]["parts"][0]["text"]

    def __call__(self, url, body, headers):
        self.calls.append((url, body, headers))
        prompt = body["contents"][0]["parts"][0]["text"]
        if self.status != 200:
            return self.status, {"error": {"status": "UNAVAILABLE", "message": "down"}}
        if len(self.calls) <= self.fail_first:
            return 503, {"error": {"status": "UNAVAILABLE", "message": "down"}}
        k = self.kind(prompt)
        if k == "what":
            theme = re.search(r'asked for: "(.*)"', prompt).group(1)
            title = re.search(r'\(title: "(.*)"\)', prompt).group(1)
            text = json.dumps({"what": self.what(title, theme)})
        else:
            m = re.search(r"asked for: (.*)", prompt)
            theme = m.group(1).strip() if m else ""
            verdicts = []
            for lab, title in re.findall(r"^# (C\d{3})\n\[[^\]]*\] (.*)$", prompt, flags=re.M):
                key = (title, theme, k)
                self.seen[key] = self.seen.get(key, 0) + 1
                v = self.grade(title, theme, k, self.seen[key])
                if v:
                    verdicts.append({"candidate_id": lab, "rationale": v[1], "grade": v[0]})
            text = json.dumps({"visitor_wants": f"Places about {theme}.", "verdicts": verdicts})
            if self.mangle:
                text = self.mangle(text)
        return 200, {"candidates": [{"content": {"parts": [{"text": text}]}}],
                     "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 100}}

    def of_kind(self, kind):
        return [c for c in self.calls if self.kind(self.prompt_of(c)) == kind]


def cand(i, title, s=100.0, off=10.0, source="Wikipedia"):
    return {"id": f"wp-{i}", "title": title, "kind": "building", "source": source, "sourceUrl": f"https://x/{i}",
            "blurb": f"{title} blurb.", "text": f"{title} text.", "description": "", "offRouteM": off, "s": s,
            "lat": 39.3, "lon": -76.6, "tags": {}}


def texts(c):
    return (f"Place: {c['title']}\nKind: building\nSource: Wikipedia article\n\n{c['title']} was built in 1890 by "
            f"Mary Smith for the Women's Club. " * 3, "article")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = D.DayLedger(Path(self.tmp.name) / "ledger.json")
        self.p = mock.patch.object(G, "CACHE", Path(self.tmp.name) / "grades")
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()

    def rel(self, cands, topic="Feminism", http=None, **kw):
        http = http or FakeGemini()
        api = REAL_GEMINI(key=KEY, http=http)
        return G.relevance(topic, cands, api=api, ledger=self.ledger, texts=kw.pop("texts", texts), **kw), http


class Request(Base):
    def test_shape(self):
        http = FakeGemini()
        REAL_GEMINI(key=KEY, http=http, model="gemini-2.5-flash-lite").ask("hello")
        url, body, headers = http.calls[0]
        self.assertEqual(url, "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash-lite:generateContent")
        self.assertNotIn(KEY, url)
        self.assertEqual(headers["x-goog-api-key"], KEY)
        cfg = body["generationConfig"]
        self.assertEqual((cfg["thinkingConfig"], cfg["temperature"], cfg["responseMimeType"], cfg["maxOutputTokens"]),
                         ({"thinkingBudget": 0}, 0, "application/json", 16384))
        self.assertNotIn("systemInstruction", body)
        self.assertEqual(G.thinking("gemini-3.5-flash-lite"), {"thinkingLevel": "minimal"})
        REAL_GEMINI(key=KEY, http=http).ask("hello")                     # the default model
        self.assertIn("/models/gemini-3.5-flash-lite:generateContent", http.calls[1][0])
        self.assertEqual(http.calls[1][1]["generationConfig"]["thinkingConfig"], {"thinkingLevel": "minimal"})

    def test_error_has_no_key(self):
        with self.assertRaises(RuntimeError) as e:
            REAL_GEMINI(key=KEY, http=FakeGemini(status=503)).ask("x")
        self.assertNotIn(KEY, str(e.exception))
        self.assertIn("503", str(e.exception))

    def test_prompt_and_body(self):
        c = cand(1, "Suffrage House", off=37)
        b = G.body_of(c, *texts(c))
        self.assertTrue(b.startswith("[building · Wikipedia · 37 m off the route · "), b)
        self.assertIn(" words] Suffrage House\nhttps://x/1\n", b)
        self.assertTrue(G.body_of(c, "Place: X\n\namenity=fountain", "map entry").endswith("(no text beyond these tags)"))
        long = G.body_of(c, "h\n\n" + "w " * 5000, "article")
        self.assertLessEqual(len(long.split("\n", 2)[2].split()), G.BODY_WORDS + 1)
        p = G.grade_prompt("Feminism", ["C001", "C002"], "# C001\n...\n\n# C002\n...")
        self.assertIn("for someone who asked for: Feminism", p)
        self.assertIn("Manifest: C001, C002", p)
        self.assertIn('"candidate_id"', p)
        self.assertIn("how famous or worth visiting the place is", p)
        self.assertIn("Most places are usually D or F", p)


class Shuffle(Base):
    def test_matches_googlong(self):
        # googlong's seededShuffle, run under node on the same inputs, gave these orders
        self.assertEqual(G.seeded_shuffle(list(range(12)), "abc"), [4, 9, 1, 2, 11, 10, 3, 5, 8, 0, 7, 6])
        self.assertEqual(G.seeded_shuffle(list(range(80)), "d41d8cd98f00b204e9800998ecf8427e")[:10],
                         [38, 76, 24, 73, 2, 26, 60, 71, 15, 59])

    def test_pack(self):
        e = lambda n, size=10: [{"id": f"C{i:03d}", "body": "x" * size} for i in range(n)]  # noqa: E731
        self.assertEqual([len(b) for b in G.pack_binders(e(80))], [40, 40])
        self.assertEqual([len(b) for b in G.pack_binders(e(50))], [40, 10])
        self.assertEqual([len(b) for b in G.pack_binders(e(3, 200_000))], [2, 1])   # the character budget
        self.assertEqual([len(b) for b in G.pack_binders(e(1, 900_000))], [1])       # too long: a binder of its own

    def test_shuffle_then_label(self):
        http = FakeGemini()
        cs = [cand(i, f"Place {i:02d}") for i in range(50)]
        self.rel(cs, http=http)
        r1 = http.of_kind("r1")
        labs = re.findall(r"^# (C\d{3})\n\[[^\]]*\] (.*)$", http.prompt_of(r1[0]), flags=re.M)
        self.assertEqual([lab for lab, _ in labs], [f"C{k:03d}" for k in range(1, 41)])   # labels in binder order
        self.assertNotEqual([t for _, t in labs], [f"Place {i:02d}" for i in range(40)])  # ... after a shuffle
        self.assertEqual(len(r1), 2)                                                     # 40 + 10


class Parse(Base):
    def test_direct_fenced_salvaged(self):
        good = '{"visitor_wants": "W", "verdicts": [{"candidate_id": "c001", "rationale": "r", "grade": "b"}]}'
        p = G.parse_reply(good)
        self.assertEqual((p["wants"], p["verdicts"], p["salvaged"]), ("W", [{"id": "C001", "grade": "B", "why": "r"}], False))
        p = G.parse_reply("Here you go:\n```json\n" + good + "\n```")
        self.assertFalse(p["salvaged"])
        self.assertEqual(p["verdicts"][0]["id"], "C001")
        broken = ('{"visitor_wants": "W", "verdicts": [{"candidate_id": "C001", "rationale": "the "old" mill", '
                  '"grade": "A"}, {"candidate_id": "C002", "rationale": "ok", "grade": "C"}')
        p = G.parse_reply(broken)
        self.assertTrue(p["salvaged"])
        self.assertEqual([(v["id"], v["grade"]) for v in p["verdicts"]], [("C001", "A"), ("C002", "C")])
        self.assertIsNone(G.parse_reply("no verdicts at all"))

    def test_invented_ids_and_bad_letters_are_dropped(self):
        def mangle(text):
            d = json.loads(text)
            d["verdicts"].append({"candidate_id": "C999", "rationale": "made up", "grade": "A"})
            if d["verdicts"]:
                d["verdicts"][0]["grade"] = "E"
            return json.dumps(d)
        (rel, info), _ = self.rel([cand(1, "One"), cand(2, "Two")], http=FakeGemini(mangle=mangle))
        self.assertGreaterEqual(info["invented"], 1)
        self.assertGreaterEqual(info["badGrade"], 1)


class Rounds(Base):
    def test_retry_then_ungraded(self):
        http = FakeGemini(lambda title, theme, rnd, n: None if title == "Ghost" or (title == "Late" and n == 1)
                          else ("C", "minor"))
        cs = [cand(1, "Late"), cand(2, "Ghost"), cand(3, "Fine")]
        (rel, info), _ = self.rel(cs, http=http)
        self.assertEqual(cs[0]["_grade"]["g1"], "C")            # graded on the retry
        self.assertIsNone(cs[1]["_grade"]["g1"])
        self.assertEqual(cs[1]["_gkey"], (2, G.UNGRADED, G.UNGRADED))
        self.assertGreaterEqual(info["retried"], 2)
        self.assertEqual(info["ungraded"], 1)
        self.assertTrue(G.why(cs[1], "Feminism", "a building", "on the route").startswith("Not graded"))

    def test_round2_reads_the_summaries_and_orders_by_couplet(self):
        r1 = {"AA": "A", "AB": "A", "BB": "B", "AC": "A", "BC": "B", "CC": "C", "FF": "F"}
        r2 = {"AA": "A", "AB": "B", "BB": "B", "AC": "C", "BC": "C", "CC": "C", "FF": "F"}
        http = FakeGemini(lambda title, theme, rnd, n: ((r1 if rnd == "r1" else r2)[title], f"{title} built in 1890"))
        cs = [cand(i, t) for i, t in enumerate(["FF", "CC", "BC", "AC", "BB", "AB", "AA"])]
        (rel, info), _ = self.rel(cs, http=http)
        r2p = http.of_kind("r2")
        self.assertEqual(len(r2p), 1)
        self.assertIn("WHAT: AA is a building built in 1890.", http.prompt_of(r2p[0]))
        self.assertEqual(info["round2"], 7)
        ordered = sorted(cs, key=lambda c: c["_gkey"])
        self.assertEqual([c["title"] for c in ordered], ["AA", "AB", "BB", "AC", "BC", "CC", "FF"])
        self.assertEqual(info["disagree"], 1)                   # A then C; B then C is one letter apart

    def test_couplet_and_tiers(self):
        self.assertEqual(G.couplet_key("A", "C"), (2, 0))
        self.assertEqual(G.couplet_key("B", None), (1, 1))      # one judge: both
        self.assertEqual(G.couplet_key(None, None), (G.UNGRADED, G.UNGRADED))
        self.assertLess(G.couplet_key("B", "B"), G.couplet_key("A", "C"))   # a consensus B beats a split A/C
        self.assertLess(G.graded_key({"g1": "F", "g2": "F"}), G.graded_key({"g1": "A", "g2": None}))  # tiers

    def test_select_round2(self):
        items = [(i, x) for i, x in enumerate("AABBBCCDF")]
        self.assertEqual(G.select_round2(items, size=4, pick=lambda g, k: sorted(g, reverse=True)[:k]), [0, 1, 4, 3])
        self.assertEqual(G.select_round2(items, size=40), list(range(9)))

    def test_name_check_and_why(self):
        text = "Place: Hall\n\nThe hall was built in 1890 by Mary Smith for the Women's Club of Baltimore."
        self.assertTrue(G.name_check("Built by Mary Smith in 1890 for the Women's Club", text))
        self.assertFalse(G.name_check("Home of suffragist Alice Paul", text))
        self.assertFalse(G.name_check("Built 1912 for the club", text))
        self.assertTrue(G.name_check("Women's club founded here", text))
        # word forms are not inventions; outside knowledge on a tag-only entry is
        th = "the American Revolution"
        self.assertEqual(G.missing_names("Pavilion of the Liberty Bell from the Revolutionary era.", "The Liberty Bell", th), [])
        self.assertEqual(G.missing_names("Built in 1783 for Free Quakers.", "built 1783 by the Free Quaker society", th), [])
        self.assertEqual(G.missing_names("Meeting house of Revolutionary-era figures.", "meeting house", th), [])
        self.assertEqual(G.missing_names("A 1980s office tower in Center City.", "completed in 1982 in center city", th), [])
        self.assertEqual(G.missing_names("Statue of Civil War General George McClellan.", "statue of general George McClellan", th),
                         ["Civil", "War"])
        http = FakeGemini(lambda title, theme, rnd, n: ("A", "Built by Mary Smith for the Women's Club")
                          if title == "Good" else ("A", "Home of suffragist Alice Paul"))
        cs = [cand(1, "Good", off=37), cand(2, "Invented")]
        (rel, info), _ = self.rel(cs, http=http)
        self.assertEqual(G.why(cs[0], "Feminism", "a building", "37 m off the route"),
                         "Built by Mary Smith for the Women's Club (37 m off the route).")
        w = G.why(cs[1], "Feminism", "a building", "on the route")
        self.assertTrue(w.startswith("Graded A/A for “Feminism” from its article"), w)
        self.assertNotIn("Alice Paul", w)
        self.assertEqual(info["nameFail"], 2)                   # both rounds' rationales for "Invented"

    def test_a_failing_binder_leaves_its_places_for_the_retry_but_all_failing_falls_back(self):
        (rel, info), http = self.rel([cand(1, "X"), cand(2, "Y")], http=FakeGemini(fail_first=1))
        self.assertEqual(info["binderErrors"], 1)
        self.assertEqual(info["ungraded"], 0)                   # the retry graded them
        with self.assertRaises(D.Fallback) as e:
            self.rel([cand(3, "Z")], http=FakeGemini(status=500))
        self.assertIn("Gemini 500", str(e.exception))
        self.assertNotIn(KEY, str(e.exception))


class Spend(Base):
    def test_request_cap_before_any_call(self):
        http = FakeGemini()
        with self.assertRaises(D.Fallback) as e:
            self.rel([cand(i, f"P{i}") for i in range(5)], http=http,
                     texts=lambda c: ("h\n\n" + "word " * 1200, "article"), request_cap=0.0001)
        self.assertIn("cap", str(e.exception))
        self.assertEqual(http.calls, [])

    def test_day_cap_shared_with_decisions(self):
        self.assertEqual(G.LEDGER, D.LEDGER)
        self.ledger.add(D.DAY_CAP_USD - 0.00001, 1)
        http = FakeGemini()
        with self.assertRaises(D.Fallback):
            self.rel([cand(1, "X")], http=http)
        self.assertEqual(http.calls, [])

    def test_no_spend_and_unreadable_ledger(self):
        http = FakeGemini()
        with self.assertRaises(D.Fallback):
            self.rel([cand(1, "X")], http=http, no_spend=True)
        self.ledger.path.write_text("{bad", encoding="utf-8")
        with self.assertRaises(D.Fallback):
            self.rel([cand(1, "X")], http=http)
        self.assertEqual(http.calls, [])

    def test_ledger_and_cost(self):
        (rel, info), http = self.rel([cand(1, "X"), cand(2, "Y")])
        self.assertEqual(len(http.calls), 4)                     # round 1, two summaries, round 2
        self.assertEqual(info["calls"], 4)
        self.assertAlmostEqual(info["usd"], 4 * (1000 * 0.30 + 100 * 2.50) / 1e6)   # gemini-3.5-flash-lite
        self.assertAlmostEqual(self.ledger.used(), info["usd"])

    def test_cache_per_place_and_experiments(self):
        self.rel([cand(1, "X"), cand(2, "Y")])
        (_, info2), http2 = self.rel([cand(1, "X"), cand(2, "Y")])
        self.assertEqual((len(http2.calls), info2["cached"]), (0, 2))
        (_, info3), http3 = self.rel([cand(1, "X"), cand(2, "Y"), cand(3, "Z")])
        r1 = http3.of_kind("r1")
        self.assertEqual(len(re.findall(r"^# C\d{3}", http3.prompt_of(r1[0]), flags=re.M)), 1)  # only the new one
        cache = Path(self.tmp.name) / "grades"
        before = sorted(p.name for p in cache.rglob("*.json"))
        (_, info4), http4 = self.rel([cand(1, "X"), cand(2, "Y")], topic="architecture", ignore_cache=True)
        self.assertGreater(len(http4.calls), 0)
        self.assertEqual(sorted(p.name for p in cache.rglob("*.json")), before)   # nothing written


class InTourstops(Base):
    def setUp(self):
        super().setUp()
        self.http = None
        self.g = [mock.patch.object(S, "get_ranker", side_effect=lambda prefer=None: ("keyword", K.keyword_relevance, "kw")),
                  mock.patch.object(G, "Gemini", side_effect=lambda *a, **k: REAL_GEMINI(key=KEY, http=self.http)),
                  mock.patch.object(G, "Spend", side_effect=lambda *a, **k: REAL_SPEND(self.ledger))]
        for p in self.g:
            p.start()

    def tearDown(self):
        for p in self.g:
            p.stop()
        super().tearDown()

    def ranker(self):
        def fn(topic, cands, no_spend=False):
            return G.relevance(topic, cands, no_spend=no_spend, ledger=self.ledger, texts=texts)
        return ("grades", fn, "grades (test)")

    def test_order_ticks_fill_why_and_what(self):
        grades = {"Suffrage House": "A", "Women's Club": "B", "Valve House": "F", "Mansion": "F", "School": "C"}
        worth = {"Valve House": "A", "Mansion": "B", "School": "D", "Suffrage House": "B", "Women's Club": "C"}

        def grade(title, theme, rnd, n):
            if theme == G.DEFAULT_TOPIC:
                return worth[title], f"{title} built in 1890"
            return grades[title], "Built by Mary Smith for the Women's Club"
        self.http = FakeGemini(grade)
        rows = [cand(1, "Suffrage House", s=100), cand(2, "Women's Club", s=1500), cand(3, "Valve House", s=2400),
                cand(4, "Mansion", s=2900), cand(5, "School", s=700)]
        res = S.finish(rows, types.SimpleNamespace(length=3000.0), 150, "Feminism", 4, [], {}, 5, self.ranker())
        ticked = [c for c in res["candidates"] if c["selected"]]
        self.assertEqual([c["title"] for c in ticked][:2], ["Suffrage House", "Women's Club"])
        # the fill follows the grade order (School's C/C before the F/Fs), worth only breaking ties among equal
        # letters (the Valve House's A for general worth beats the Mansion's B)
        self.assertEqual({c["title"] for c in ticked}, {"Suffrage House", "Women's Club", "School", "Valve House"})
        self.assertIn("2 of 4 stops match “Feminism”", res["note"])
        self.assertIn("again against each other", res["note"])
        minor = next(c for c in ticked if c["title"] == "School")
        self.assertEqual(minor["why"], "Only a minor link to “Feminism”: Built by Mary Smith for the Women's Club "
                                       "(on the route).")
        fill = next(c for c in ticked if c["title"] == "Valve House")
        self.assertTrue(fill["why"].startswith("No real link to “Feminism” in its article (graded F/F); ticked as one "
                                               "of the most notable places on the route: Valve House built in 1890"),
                        fill["why"])
        top = ticked[0]
        self.assertEqual(top["why"], "Built by Mary Smith for the Women's Club (on the route).")
        self.assertEqual(top["grades"], "AA")
        self.assertEqual(top["blurb"], "Suffrage House is a building built in 1890.")
        self.assertEqual(top["sourceBlurb"], "Suffrage House blurb.")

    def test_fallback_to_minilm(self):
        self.http = FakeGemini(status=500)
        res = S.finish([cand(1, "A"), cand(2, "B")], types.SimpleNamespace(length=3000.0), 150, "Feminism", 2,
                       [], {}, 2, self.ranker())
        self.assertIn("(the grader was not used: Gemini 500", res["note"])
        self.assertNotIn(KEY, res["note"])
        self.assertTrue(all("grades" not in c for c in res["candidates"]))

    def test_switch(self):
        with mock.patch.dict(os.environ, {"JE_STOP_RANKER": "grades"}):
            self.assertEqual(K.get_ranker()[0], "grades")
        with mock.patch.dict(os.environ, {"JE_STOP_RANKER": ""}):
            self.assertNotIn(K.get_ranker()[0], ("grades", "decisions"))


class Keep(Base):
    def test_an_a_a_place_keeps_its_tick_ahead_of_a_spaced_b_b(self):
        def judged(i, title, s, g1, g2):
            c = cand(i, title, s=s)
            c["_grade"] = {"g1": g1, "g2": g2, "worse": max("ABCDF".index(g1), "ABCDF".index(g2)), "doc": "article",
                           "r1": "r", "r2": "r", "ok1": True, "ok2": True, "theme": "t", "text": "x"}
            c["_gkey"] = G.graded_key(c["_grade"])
            c["score"] = 0.5
            c["lat"] += s / 111_320.0
            return c
        # 2,843 m and 4 stops: a gap of 284 m, a quarter of it 71 m (the Philadelphia case)
        ranked = sorted([judged(1, "President's House", 1000, "A", "A"), judged(2, "Betsy Ross House", 100, "A", "A"),
                         judged(3, "Christ Church Burial Ground", 1176, "A", "A"),
                         judged(4, "Broad Street", 2400, "B", "B"), judged(5, "Ninth Street", 1900, "B", "B")],
                        key=lambda c: c["_gkey"])
        chosen, k = S.select_decisions(ranked, 4, 2843.0)
        self.assertEqual({c["title"] for c in chosen},
                         {"President's House", "Betsy Ross House", "Christ Church Burial Ground", "Broad Street"})
        cc = next(c for c in chosen if c["title"] == "Christ Church Burial Ground")
        self.assertEqual(cc["_close"]["title"], "President's House")
        self.assertIn("Kept 176 m from President's House as a strong match.",
                      G.why(cc, "the American Revolution", "a cemetery", "48 m off the route"))

    def test_the_what_mentions_the_theme_only_when_the_text_does(self):
        p = G.what_prompt("Feminism", cand(1, "X"), *texts(cand(1, "X")))
        self.assertIn("Mention the request ONLY when the text itself shows the link", p)
        self.assertIn("Never write that the text lacks something", p)
        self.assertEqual(G.drop_lack("Friends Burial Ground is a Quaker cemetery from 1713. The text does not mention "
                                     "feminism or any related figures."), "Friends Burial Ground is a Quaker cemetery from 1713.")
        self.assertEqual(G.drop_lack("A gatehouse. The provided text contains no information regarding feminism."), "A gatehouse.")
        self.assertEqual(G.drop_lack("No information about it is given."), "")
        self.assertEqual(G.drop_lack("A mill where women organised a strike in 1923."), "A mill where women organised a strike in 1923.")


if __name__ == "__main__":
    unittest.main()
