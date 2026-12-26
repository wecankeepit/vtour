"""engine/decisionrank.py against a fake Decisions API: the request shape, the caps, the fallback, no key in errors.

    .venv\\Scripts\\python -m unittest tests.test_decisionrank -v
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import decisionrank as D  # noqa: E402
from engine import tourrank as K  # noqa: E402
from engine import net as N  # noqa: E402
from engine import tourstops as S  # noqa: E402
from engine import wikitext as W  # noqa: E402

KEY = "DEC-SECRET-KEY"


class TmpCache(unittest.TestCase):
    """A temporary ledger and answer cache: tests never touch data/cache."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = D.DayLedger(Path(self.tmp.name) / "ledger.json")
        self.p = mock.patch.object(D, "CACHE", Path(self.tmp.name) / "answers")
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()


KW = ("keyword", K.keyword_relevance, "keyword (test)")


def no_model(prefer=None):
    """get_ranker without MiniLM: the keyword ranker stands in for "embed"."""
    return KW if prefer == "embed" else K.get_ranker(prefer)


class FakeHTTP:
    """Answers each question from `script(text)` -> {a, b, c}; records every call."""

    def __init__(self, script=None, status=200, tokens=1000):
        self.script, self.status, self.tokens, self.calls = script, status, tokens, []

    def __call__(self, url, body, headers):
        self.calls.append((url, body, headers))
        if self.status != 200:
            return self.status, {"error": {"code": "content_blocked", "message": "no"}}
        text = body["input"][0]["text"]
        a, b, c = (self.script or (lambda t: (2.0, "person", 2.0)))(text)
        ans = {"c": {"type": "score", "score": c, "confidence": 0.7}}
        if "a" in body["questions"]:
            ans["a"] = {"type": "score", "score": a, "confidence": 0.8}
            ans["b"] = {"type": "choice", "choice": b, "probabilities": {b: 0.9, "none": 0.1}, "confidence": 0.9}
        return 200, {"answers": ans, "usage": {"total_input_tokens": self.tokens, "total_output_tokens": 0}}


def cand(i, title, source="Wikipedia", off=10.0, s=100.0):
    pre = {"Wikipedia": "wp", "Explore Baltimore Heritage": "ebh", "OpenStreetMap": "osm-n"}[source]
    return {"id": f"{pre}-{i}" if pre != "osm-n" else f"osm-n{i}", "title": title, "kind": "building", "source": source,
            "sourceUrl": "x", "blurb": f"{title} blurb.", "text": f"{title} text.", "description": "", "offRouteM": off,
            "s": s, "lat": 39.3, "lon": -76.6, "tags": {}}


def texts(c):
    return (f"Place: {c['title']}\n\n{c['title']} has a long story " * 3, "article")


class Shape(unittest.TestCase):
    def test_request(self):
        http = FakeHTTP()
        api = D.Decisions(key=KEY, http=http)
        ans, tokens = api.ask("Place: X\n\ntext", D.questions("Feminism"))
        url, body, headers = http.calls[0]
        self.assertEqual(url, "https://generativelanguage.googleapis.com/v1beta/decisions")
        self.assertNotIn(KEY, url)
        self.assertEqual(headers["x-goog-api-key"], KEY)
        self.assertEqual(body["model"], "gemini-decision-1")
        self.assertEqual(body["input"], [{"type": "text", "text": "Place: X\n\ntext"}])
        q = body["questions"]
        self.assertEqual(sorted(q), ["a", "b", "c"])
        self.assertEqual((q["a"]["type"], len(q["a"]["criteria"])), ("score", 5))
        self.assertEqual((q["b"]["type"], sorted(q["b"]["criteria"])),
                         ("choice", ["architecture", "event", "none", "organisation", "person", "place_itself"]))
        self.assertEqual((q["c"]["type"], len(q["c"]["criteria"])), ("score", 4))
        self.assertIn("Feminism", q["a"]["instructions"])
        self.assertEqual(tokens, 1000)

    def test_no_theme_asks_only_c(self):
        self.assertEqual(sorted(D.questions(None)), ["c"])

    def test_error_has_no_key(self):
        api = D.Decisions(key=KEY, http=FakeHTTP(status=400))
        with self.assertRaises(RuntimeError) as e:
            api.ask("x", D.questions("t"))
        self.assertNotIn(KEY, str(e.exception))
        self.assertIn("400", str(e.exception))


class Ranker(TmpCache):
    def rel(self, cands, topic="Feminism", http=None, **kw):
        http = http or FakeHTTP(lambda t: (4.0, "person", 3.0) if "Suffrage" in t else (0.2, "none", 1.0))
        return D.relevance(topic, cands, api=D.Decisions(key=KEY, http=http), ledger=self.ledger, texts=texts, **kw), http

    def test_relevance_and_ledger(self):
        cs = [cand(1, "Suffrage House"), cand(2, "A Church")]
        (rel, info), http = self.rel(cs)
        self.assertEqual(rel, [1.0, 0.05])
        self.assertEqual((cs[0]["_dec"]["b"], cs[0]["_dec"]["a"]), ("person", 4.0))
        self.assertEqual(info["calls"], 2)
        self.assertEqual(info["tokens"], 2000)
        self.assertAlmostEqual(info["usd"], 0.0002)
        self.assertAlmostEqual(self.ledger.used(), 0.0002)

    def test_no_theme_uses_c(self):
        cs = [cand(1, "Suffrage House")]
        (rel, _), http = self.rel(cs, topic=None)
        self.assertEqual(rel, [1.0])
        self.assertEqual(sorted(http.calls[0][1]["questions"]), ["c"])

    def test_request_cap_before_any_call(self):
        http = FakeHTTP()
        with self.assertRaises(D.Fallback) as e:
            D.relevance("t", [cand(i, "X") for i in range(5)], api=D.Decisions(key=KEY, http=http), ledger=self.ledger,
                        texts=lambda c: ("x" * 3_000_000, "article"))  # ~1M tokens each: 5 x $0.10 > $0.25
        self.assertIn("cap", str(e.exception))
        self.assertEqual(http.calls, [])

    def test_day_cap_before_any_call(self):
        self.ledger.add(D.DAY_CAP_USD - 0.00001, 9_999_900)  # a few hundred tokens more would pass the day cap
        http = FakeHTTP()
        with self.assertRaises(D.Fallback):
            D.relevance("t", [cand(1, "X")], api=D.Decisions(key=KEY, http=http), ledger=self.ledger, texts=texts)
        self.assertEqual(http.calls, [])

    def test_unreadable_ledger_is_not_used(self):
        self.ledger.path.write_text("{not json", encoding="utf-8")
        http = FakeHTTP()
        with self.assertRaises(D.Fallback) as e:
            D.relevance("t", [cand(1, "X")], api=D.Decisions(key=KEY, http=http), ledger=self.ledger, texts=texts)
        self.assertIn("ledger", str(e.exception))
        self.assertEqual(http.calls, [])

    def test_no_spend(self):
        http = FakeHTTP()
        with self.assertRaises(D.Fallback):
            D.relevance("t", [cand(1, "X")], no_spend=True, api=D.Decisions(key=KEY, http=http), ledger=self.ledger, texts=texts)
        self.assertEqual(http.calls, [])

    def test_api_error_falls_back(self):
        with self.assertRaises(D.Fallback) as e:
            self.rel([cand(1, "X"), cand(2, "Y")], http=FakeHTTP(status=400))
        self.assertNotIn(KEY, str(e.exception))


class InTourstops(TmpCache):
    """rank() with the Decisions ranker, and its fallback to the local ranker for the whole request."""

    def setUp(self):
        super().setUp()
        self.g = mock.patch.object(S, "get_ranker", side_effect=no_model)
        self.g.start()

    def tearDown(self):
        self.g.stop()
        super().tearDown()

    def decisions(self, http):
        def fn(topic, cands, no_spend=False):
            return D.relevance(topic, cands, no_spend=no_spend, api=D.Decisions(key=KEY, http=http), ledger=self.ledger,
                               texts=texts)
        return ("decisions", fn, "the Gemini Decisions API (test)")

    def test_ranked_by_decisions(self):
        cs = [cand(1, "A Church", off=5), cand(2, "Suffrage House", off=90)]
        http = FakeHTTP(lambda t: (4.0, "person", 3.0) if "Suffrage" in t else (0.1, "none", 1.0))
        out, note = S.rank(cs, S.parse_prompt("Feminism"), 150, self.decisions(http))
        self.assertEqual(out[0]["title"], "Suffrage House")
        self.assertIn("2 places, 2 asked and 0 from the cache, 2,000 tokens, $0.0002", note)
        w = S.why(out[0], "Feminism", False)
        self.assertTrue(w.startswith("Its article ties it to “Feminism” through a person associated with it (90% sure)"), w)
        self.assertTrue(S.why(out[1], "Feminism", False).startswith("Nothing in its article relates to “Feminism”"))

    def test_fallback_ranks_the_whole_request_locally(self):
        cs = [cand(1, "A Church"), cand(2, "Suffrage House")]
        out, note = S.rank(cs, S.parse_prompt("Feminism"), 150, self.decisions(FakeHTTP(status=500)))
        self.assertIn("the Decisions ranker was not used", note)
        self.assertTrue(all("_dec" not in c for c in out))
        self.assertTrue(all(not S.why(c, "Feminism", False).startswith("Its article ties") for c in out))

    def test_no_spend_reaches_it(self):
        http = FakeHTTP()
        out, note = S.rank([cand(1, "X")], S.parse_prompt("Feminism"), 150, self.decisions(http), no_spend=True)
        self.assertEqual(http.calls, [])
        self.assertIn("--no-spend", note)


class CacheAndPace(TmpCache):
    """Answers cached by (text, theme); 8 calls in flight, 4 after a 429."""

    def call(self, cands, topic="Feminism", http=None, **kw):
        http = http or FakeHTTP()
        return D.relevance(topic, cands, api=D.Decisions(key=KEY, http=http), ledger=self.ledger, texts=texts, **kw), http

    def test_cached_answers_cost_nothing(self):
        cs = [cand(1, "Suffrage House"), cand(2, "A Church")]
        (_, info), _ = self.call(cs)
        self.assertEqual((info["calls"], info["cached"]), (2, 0))
        spent = self.ledger.used()
        (rel, info), http = self.call([cand(1, "Suffrage House"), cand(2, "A Church")])
        self.assertEqual(http.calls, [])
        self.assertEqual((info["calls"], info["cached"], info["usd"]), (0, 2, 0.0))
        self.assertEqual(rel, [0.5, 0.5])
        self.assertEqual(self.ledger.used(), spent)
        (_, info), http = self.call([cand(1, "Suffrage House")], topic="Architecture")  # another theme: asked again
        self.assertEqual(len(http.calls), 1)

    def test_eight_in_flight(self):
        import threading
        import time as _t
        state = {"now": 0, "max": 0}
        lock = threading.Lock()
        inner = FakeHTTP()

        def http(url, body, headers):
            with lock:
                state["now"] += 1
                state["max"] = max(state["max"], state["now"])
            _t.sleep(0.05)
            with lock:
                state["now"] -= 1
            return inner(url, body, headers)

        (_, info), _ = self.call([cand(i, f"Place {i}") for i in range(24)], http=http)
        self.assertEqual(state["max"], 8)
        self.assertEqual((info["workers"], info["rate429"]), (8, 0))

    def test_429_backs_off_to_four(self):
        import threading
        import time as _t
        state = {"now": 0, "late_max": 0, "hit": False}
        lock = threading.Lock()
        inner = FakeHTTP()

        def http(url, body, headers):
            with lock:
                if not state["hit"]:
                    state["hit"] = True
                    return 429, {"error": {"code": "RESOURCE_EXHAUSTED", "message": "slow down"}}
                state["now"] += 1
                late = state["now"]
            _t.sleep(0.05)
            with lock:
                state["now"] -= 1
                state["late_max"] = max(state["late_max"], late) if state.get("settled") else state["late_max"]
            return inner(url, body, headers)

        slept = []

        def sleep(s):
            slept.append(s)
            state["settled"] = True  # from here on the gate allows 4

        (_, info), _ = self.call([cand(i, f"Place {i}") for i in range(30)], http=http, sleep=sleep)
        self.assertEqual(info["calls"], 30)
        self.assertEqual((info["rate429"], info["workers"]), (1, 4))
        self.assertEqual(slept, [2])
        self.assertLessEqual(state["late_max"], 8)  # calls already in flight finish; new ones wait for the gate

    def test_429_note_and_repeated_429_falls_back(self):
        with self.assertRaises(D.Fallback) as e:
            self.call([cand(1, "X")], http=FakeHTTP(status=429), sleep=lambda s: None)
        self.assertIn("429", str(e.exception))


class Prefilter(TmpCache):
    def test_only_minilms_top_80_are_read(self):
        cs = [cand(i, ("Suffrage hall " if i < 5 else "Shop ") + str(i), off=float(i)) for i in range(100)]
        http = FakeHTTP(lambda t: (3.0, "person", 2.0) if "Suffrage" in t else (0.0, "none", 1.0))

        def fn(topic, cands, no_spend=False):
            return D.relevance(topic, cands, no_spend=no_spend, api=D.Decisions(key=KEY, http=http),
                               ledger=self.ledger, texts=texts)

        with mock.patch.object(S, "get_ranker", side_effect=no_model):
            out, note = S.rank(cs, S.parse_prompt("Suffrage"), 150, ("decisions", fn, "the Decisions API (test)"))
        self.assertEqual(len(http.calls), 80)
        self.assertIn("80 places (MiniLM's top 80 of 100)", note)
        un = [c for c in out if c.get("_unjudged")]
        self.assertEqual(len(un), 20)
        self.assertTrue(all("_dec" not in c for c in un))
        self.assertTrue(all("Suffrage" not in c["title"] for c in un))  # the matches were among the top 80
        self.assertTrue(S.why(un[0], "Suffrage", False).startswith("Not read by the Decisions ranker"))
        self.assertTrue(out[0]["title"].startswith("Suffrage"))


def judged(i, title, s, a, c, score=None, b="person"):
    x = cand(i, title, s=s)
    x["_dec"] = {"a": a, "aConf": 0.8, "b": b if a >= 1 else "none", "bConf": 0.9, "c": c, "cConf": 0.7, "doc": "article"}
    x["score"] = score if score is not None else round(0.6 * a / 4 + 0.2, 4)
    return x


class ThinThemes(unittest.TestCase):
    """L = 3000 m, 4 stops: the gap is 300 m, a quarter of it 75 m."""
    L = 3000.0

    def test_matches_first_then_the_most_notable(self):
        ranked = [judged(1, "Suffrage House", 100, 3.5, 2.0), judged(2, "Women's Club", 1500, 2.4, 1.0),
                  judged(3, "A School", 600, 1.0, 0.5, score=0.6), judged(4, "Clifton Mansion", 2200, 0.2, 3.0),
                  judged(5, "Valve House", 2700, 0.0, 2.6), judged(6, "Another School", 1000, 1.2, 0.4, score=0.6)]
        ranked.sort(key=lambda c: -c["score"])
        chosen, k = S.select_decisions(ranked, 4, self.L)
        self.assertEqual(k, 2)
        self.assertEqual([c["title"] for c in chosen], ["Suffrage House", "Women's Club", "Clifton Mansion", "Valve House"])
        self.assertTrue(chosen[2]["_fill"] and chosen[3]["_fill"])
        self.assertNotIn("_fill", chosen[0])
        w = S.why(chosen[2], "Feminism", False)
        self.assertTrue(w.startswith("No link to “Feminism” in its article; ticked as one of the most notable places "
                                     "on the route"), w)
        self.assertTrue(S.why(chosen[0], "Feminism", False).startswith("Its article ties it to “Feminism”"))

    def test_fill_is_spaced(self):
        ranked = [judged(1, "Match", 100, 3.0, 1.0), judged(2, "Notable next door", 150, 0.0, 3.0),
                  judged(3, "Notable far", 1500, 0.0, 2.5), judged(4, "Notable far too", 2500, 0.0, 2.0)]
        chosen, k = S.select_decisions(ranked, 3, self.L)
        self.assertEqual([c["title"] for c in chosen], ["Match", "Notable far", "Notable far too"])

    def test_note_counts_and_nothing_matches(self):
        import types
        route = types.SimpleNamespace(length=self.L)
        rows = [judged(1, "Suffrage House", 100, 3.5, 2.0), judged(2, "Clifton Mansion", 2200, 0.2, 3.0),
                judged(3, "Valve House", 1200, 0.0, 2.6), judged(4, "Pump", 2900, 0.0, 1.0)]
        dec = {c["id"]: c["_dec"] for c in rows}

        def fn(topic, cands, no_spend=False):
            for c in cands:
                c["_dec"] = dict(dec[c["id"]])
            return [c["_dec"]["a"] / 4 for c in cands], {"calls": len(cands), "tokens": 1, "usd": 0.0, "seconds": 0, "cached": 0}

        def run(rs, n):
            merged = [{k: v for k, v in c.items() if k not in ("_dec", "score")} for c in rs]
            with mock.patch.object(S, "get_ranker", side_effect=no_model):
                return S.finish(merged, route, 150, "Feminism", n, [], {}, len(merged), ("decisions", fn, "dec"))

        out = run(rows, 3)
        self.assertIn("1 of 3 stops match “Feminism”; the other 2 are the route's most notable places", out["note"])
        out = run(rows[1:], 2)
        self.assertIn("Nothing along this route has a real link to “Feminism”; the ticked stops are its most notable "
                      "places", out["note"])
        self.assertEqual({c["title"] for c in out["candidates"] if c["selected"]}, {"Clifton Mansion", "Valve House"})


class Spacing(unittest.TestCase):
    L = 3000.0  # 4 stops: gap 300 m, 2 stops: 500 m

    def test_strong_match_kept_close_instead_of_a_weak_fill(self):
        ranked = [judged(1, "Suffrage House", 1000, 3.8, 2.0), judged(2, "Suffrage Office", 1150, 3.2, 1.0),
                  judged(3, "Garage", 2500, 0.0, 1.0)]
        chosen, k = S.select_decisions(ranked, 4, self.L)
        self.assertEqual([c["title"] for c in chosen], ["Suffrage House", "Suffrage Office", "Garage"])
        self.assertEqual(k, 2)
        self.assertEqual(chosen[1]["_close"], {"title": "Suffrage House", "m": 150, "gap": 300})
        w = S.why(chosen[1], "Feminism", False)
        self.assertIn("Kept although it is 150 m along the route from Suffrage House, closer than the usual 300 m, "
                      "because it is a strong match.", w)

    def test_a_middling_match_is_not_kept_close(self):
        ranked = [judged(1, "Suffrage House", 1000, 3.8, 2.0), judged(2, "Book Shop", 1150, 2.5, 1.0),
                  judged(3, "Garage", 2500, 0.0, 1.0)]
        chosen, _ = S.select_decisions(ranked, 2, self.L)
        self.assertEqual([c["title"] for c in chosen], ["Suffrage House", "Garage"])

    def test_never_closer_than_a_quarter_gap(self):
        ranked = [judged(1, "Suffrage House", 1000, 3.8, 2.0), judged(2, "Its Annex", 1060, 3.6, 1.0),
                  judged(3, "Garage", 2500, 0.0, 1.0)]
        chosen, _ = S.select_decisions(ranked, 2, self.L)  # gap 500 m: 60 m < 125 m, the annex stays unticked
        self.assertEqual([c["title"] for c in chosen], ["Suffrage House", "Garage"])

    def test_no_theme_uses_the_plain_rule(self):
        import types
        rows = [judged(i, f"P{i}", 100 + 700 * i, 0.0, 3.0 - i * 0.5) for i in range(4)]
        for c in rows:
            del c["_dec"], c["score"]

        def fn(topic, cands, no_spend=False):
            self.assertIsNone(topic)
            for c in cands:
                c["_dec"] = {"c": 2.0, "cConf": 0.7, "doc": "article"}
            return [2 / 3] * len(cands), {"calls": len(cands), "tokens": 1, "usd": 0.0, "seconds": 0, "cached": 0}

        with mock.patch.object(S, "select_decisions") as sd, mock.patch.object(S, "get_ranker", side_effect=no_model):
            out = S.finish(rows, types.SimpleNamespace(length=3000.0), 150, "", 2, [], {}, 4, ("decisions", fn, "dec"))
        sd.assert_not_called()
        self.assertEqual(sum(c["selected"] for c in out["candidates"]), 2)


class Switch(unittest.TestCase):
    def test_off_by_default(self):
        with mock.patch.dict(os.environ, {"JE_STOP_RANKER": ""}):
            self.assertNotEqual(K.get_ranker()[0], "decisions")
        with mock.patch.dict(os.environ, {"JE_STOP_RANKER": "decisions"}):
            self.assertEqual(K.get_ranker()[0], "decisions")


class SourceText(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = mock.patch.object(N, "SHARED_CACHE", Path(self.tmp.name))
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()

    def test_article_story_osm(self):
        def fetch(pids, deadline):
            return {7: {"title": "Some Hall", "revid": 1, "wikitext": "'''Some Hall''' is a [[hall]]. " + "word " * 7000}}, {}
        texts, st = D.prepare_texts([cand(7, "Some Hall")], fetch=fetch)
        t, doc = texts[0]
        self.assertEqual(doc, "article")
        self.assertIn("Some Hall is a hall.", t)
        self.assertLessEqual(len(t.split()), D.MAX_WORDS + 20)          # capped at 6,000 words
        from engine.seeds import heritage
        with mock.patch.object(heritage, "story", return_value={"caption": "Cap.", "text": "The story."}):
            texts, _ = D.prepare_texts([cand(22, "A Mansion", source="Explore Baltimore Heritage")], fetch=fetch)
        self.assertEqual(texts[0][1], "story")
        self.assertIn("The story.", texts[0][0])
        c = cand(5, "Ark Church", source="OpenStreetMap")
        c["tags"] = {"amenity": "place_of_worship"}
        t, doc = D.prepare_texts([c])[0][0]
        self.assertEqual(doc, "map entry")
        self.assertIn("amenity=place_of_worship", t)
        self.assertIn("tags only", t)

    def test_not_in_hand_is_judged_on_its_summary(self):
        def fetch(pids, deadline):  # the budget ran out after the first page
            return {1: {"title": "A", "revid": 1, "wikitext": "A long article. " * 40}}, {"late": True}
        cs = [cand(1, "A"), cand(2, "B")]
        texts, st = D.prepare_texts(cs, fetch=fetch)
        self.assertEqual([d for _, d in texts], ["article", "summary"])
        self.assertIn("B text.", texts[1][0])
        self.assertEqual(st["summaryOnly"], 1)
        c = cs[1]
        c["_dec"] = {"a": 3.0, "b": "person", "bConf": 0.8, "c": 2.0, "doc": "summary"}
        w = S.why(c, "Feminism", False)
        self.assertTrue(w.startswith("Its summary ties it to “Feminism”"), w)
        self.assertTrue(w.endswith("Judged on its summary only."), w)

    def test_note_counts_summaries(self):
        def fn(topic, cands, no_spend=False):
            for c in cands:
                c["_dec"] = {"a": 2.0, "b": "person", "bConf": 0.8, "c": 2.0, "cConf": 0.7, "doc": "summary"}
            return [0.5] * len(cands), {"calls": len(cands), "tokens": 1, "usd": 0.0, "seconds": 0, "cached": 0,
                                        "summaryOnly": len(cands)}
        with mock.patch.object(S, "get_ranker", side_effect=no_model):
            _, note = S.rank([cand(1, "A"), cand(2, "B")], S.parse_prompt("Feminism"), 150, ("decisions", fn, "dec"))
        self.assertIn("2 judged on their summary only (the article fetch passed its 20 s budget)", note)


class Wikitext(unittest.TestCase):
    """engine/wikitext.py: batches of 50, the cache, continuation, 429 / maxlag waits, the deadline."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = mock.patch.object(N, "SHARED_CACHE", Path(self.tmp.name))
        self.p.start()
        self.now = [0.0]

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()

    def clock(self):
        return self.now[0]

    def sleep(self, s):
        self.now[0] += s

    def page(self, pid):
        return {"pageid": pid, "title": f"P{pid}",
                "revisions": [{"revid": pid * 10, "slots": {"main": {"content": f"text {pid}"}}}]}

    def server(self, script=None):
        calls = []

        def http(params, timeout):
            calls.append(dict(params))
            self.now[0] += 1.0
            if script:
                r = script(len(calls), params)
                if r:
                    return r
            ids = [int(x) for x in params["pageids"].split("|")]
            return 200, {}, {"query": {"pages": [self.page(i) for i in ids]}}
        return http, calls

    def test_batches_of_fifty_and_the_cache(self):
        http, calls = self.server()
        got, st = W.fetch(list(range(1, 121)), 100.0, http=http, clock=self.clock, sleep=self.sleep)
        self.assertEqual(len(got), 120)
        self.assertEqual([len(c["pageids"].split("|")) for c in calls], [50, 50, 20])
        p = calls[0]
        self.assertEqual((p["prop"], p["rvprop"], p["rvslots"], p["maxlag"], p["formatversion"]),
                         ("revisions", "content|ids", "main", 5, 2))
        self.assertEqual(got[7], {"title": "P7", "revid": 70, "wikitext": "text 7"})
        http2, calls2 = self.server()
        got2, st2 = W.fetch([7, 8, 121], 200.0, http=http2, clock=self.clock, sleep=self.sleep)
        self.assertEqual([c["pageids"] for c in calls2], ["121"])           # 7 and 8 from the cache
        self.assertEqual(st2["cached"], 2)

    def test_continuation(self):
        def script(n, params):
            if n == 1:
                return 200, {}, {"query": {"pages": [self.page(1), {"pageid": 2, "title": "P2"}]},
                                 "continue": {"rvcontinue": "2|20", "continue": "||"}}
            if n == 2:
                assert params["rvcontinue"] == "2|20"
                return 200, {}, {"query": {"pages": [self.page(2)]}}
        http, calls = self.server(script)
        got, _ = W.fetch([1, 2], 100.0, http=http, clock=self.clock, sleep=self.sleep)
        self.assertEqual(sorted(got), [1, 2])
        self.assertEqual(len(calls), 2)

    def test_429_and_maxlag_wait(self):
        def script(n, params):
            if n == 1:
                return 429, {"Retry-After": "3"}, {}
            if n == 2:
                return 200, {"Retry-After": "2"}, {"error": {"code": "maxlag", "info": "Waiting for a database server"}}
        http, calls = self.server(script)
        slept = []

        def sleep(s):
            slept.append(s)
            self.sleep(s)
        got, st = W.fetch([1], 100.0, http=http, clock=self.clock, sleep=sleep)
        self.assertEqual(slept, [3.0, 2.0])
        self.assertEqual(sorted(got), [1])
        self.assertEqual(st["waits"], 2)

    def test_deadline(self):
        http, calls = self.server(lambda n, params: (429, {"Retry-After": "60"}, {}))  # waiting would pass it
        got, st = W.fetch([1, 2], 20.0, http=http, clock=self.clock, sleep=self.sleep)
        self.assertEqual(got, {})
        self.assertTrue(st["late"])
        self.assertLess(self.now[0], 20.0)
        http, calls = self.server()
        self.now[0] = 19.8
        got, st = W.fetch([3], 20.0, http=http, clock=self.clock, sleep=self.sleep)
        self.assertEqual((got, calls, st["late"]), ({}, [], True))

    def test_strip(self):
        wt = "\n".join([
            "{{Infobox building|name=X|architect={{nowrap|A. Smith}}}}",
            "'''Stieff Silver''' was a [[silver]]smith in [[Baltimore, Maryland|Baltimore]]."
            "<ref name=\"a\">{{cite web|url=x}}</ref> More.<ref name=b/>",
            "[[File:Stieff.jpg|thumb|The [[factory]] in 1930]]",
            "<!-- hidden -->",
            "== History ==",
            "* Founded by [[Charles Stieff]] in 1892, see [https://example.org the site].",
            "{| class=\"wikitable\"", "|-", "| a || b", "|}",
            "=== Later ===",
            "Closed in 1999.",
            "== References ==", "{{reflist}}", "* A book.",
            "== External links ==", "* [https://x.org X]",
            "[[Category:Silversmiths]]"])
        self.assertEqual(W.strip(wt), "Stieff Silver was a silversmith in Baltimore. More.\n\nHistory\n\n"
                                      "Founded by Charles Stieff in 1892, see the site.\n\nLater\n\nClosed in 1999.")


class Dedupe(unittest.TestCase):
    def two(self, a, b, metres):
        x = cand(1, a, source="Wikipedia")
        y = cand(2, b, source="Explore Baltimore Heritage")
        y["lat"] = x["lat"] + metres / 111_320.0
        x["wikidata"] = y["wikidata"] = None
        return S.dedupe([x, y])

    def test_same_distinctive_words_close_merge(self):
        self.assertEqual(len(self.two("Stieff Silver Company Factory", "Stieff Silver Building", 19)), 1)
        self.assertEqual(len(self.two("Mercantile Trust and Deposit Company", "Mercantile Trust and Deposit Building", 38)), 1)

    def test_different_places_stay_apart(self):
        # the new rule only (the older same_name rule, unchanged, merges these two pairs within 150 m)
        self.assertFalse(S.same_place_name("Clifton Park", "Clifton Park Valve House"))
        self.assertFalse(S.same_place_name("Mount Vernon Mill No. 1", "Mount Vernon Mill No. 2"))
        self.assertEqual(len(self.two("Stieff Silver Company Factory", "Stieff Silver Building", 90)), 2)  # over 60 m
        self.assertFalse(S.same_place_name("The Building", "Building Company"))  # nothing distinctive


class SharedCache(unittest.TestCase):
    def test_stop_caches_are_shared(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(N, "SHARED_CACHE", Path(d)):
                for kind in ("tour-wiki", "tour-wiki-full", "tour-wiki-text", "tour-wikidata", "heritage"):
                    self.assertEqual(N.cache_path(kind, "k").parent, Path(d) / kind)
                self.assertNotEqual(N.cache_path("tour-osrm", "k").parent.parent, Path(d))


if __name__ == "__main__":
    unittest.main()
