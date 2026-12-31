"""engine/weblookup.py against a fake queue: the switch, pacing (the gap, the hour, the scroll share, the ledger
across runs), the cache, the stop at a challenge, incomplete as an error, the document's shape."""
import random
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import weblookup as W  # noqa: E402


class FakeQueue:
    """Answers each written document with the next envelope (status done for ok, else error)."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.writes: list[tuple[str, dict]] = []
        self.docs: dict[str, dict] = {}

    def patch(self, path, doc, exists=None, **kw):
        assert exists is False
        self.writes.append((path, doc))
        env = self.answers.pop(0) if self.answers else {"ok": True, "results": []}
        self.docs[path] = {**doc, "status": "done" if env.get("ok") else "error", "response": env}
        return {"id": path.rsplit("/", 1)[1], "data": doc}

    def get(self, path):
        return {"data": self.docs.get(path)}


def found(*urls):
    return {"ok": True, "engine": "google", "results": [{"position": i + 1, "url": u, "title": f"T{i}", "snippet": "s"}
                                                         for i, u in enumerate(urls)]}


PAGE = {"ok": True, "finalUrl": "https://example.org/", "status": 200, "title": "Example", "results": [], "text": "Hello"}


class Base(unittest.TestCase):
    def make(self, d, answers, on=True, max_wait=120.0):
        t = [1_800_000_000.0]
        q = FakeQueue(answers)
        lk = W.Lookup(Path(d), fs=q, on=on, clock=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s),
                      max_wait_s=max_wait)
        return lk, q, t


class Switch(Base):
    def test_off_sends_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            lk, q, _ = self.make(d, [found("https://a.org")], on=False)
            for env in (lk.search("Pasadena CA"), lk.fetch("https://example.org/"), lk.health()):
                self.assertEqual(env["error"]["code"], "off")
            self.assertEqual(q.writes, [])
            with mock.patch.dict("os.environ", {"JE_WEBLOOKUP": "", "JE_ONEBROWSER": "1"}):
                self.assertFalse(W.Lookup(Path(d)).on)          # the videos switch does not turn this on
            with mock.patch.dict("os.environ", {"JE_WEBLOOKUP": "1"}):
                self.assertTrue(W.Lookup(Path(d)).on)

    def test_document_shape(self):
        with tempfile.TemporaryDirectory() as d:
            lk, q, _ = self.make(d, [found("https://a.org"), PAGE])
            self.assertTrue(lk.search("cheap dinner Monrovia CA")["ok"])
            self.assertTrue(lk.fetch("https://example.org/", settle="scroll")["ok"])
            (p1, s), (p2, f) = q.writes
            self.assertTrue(p1.startswith("onebrowser/v1/requests/vtour_"))
            self.assertEqual((s["route"], s["status"], s["body"]["q"]), ("search", "pending", "cheap dinner Monrovia CA"))
            self.assertEqual(s["body"]["params"], {"accept_unlinked": True})
            self.assertEqual(s["requestId"], p1.rsplit("/", 1)[1])
            self.assertNotIn("client", s)
            self.assertEqual(f["route"], "fetch")
            self.assertEqual(f["body"]["profile"], "anonymous")
            self.assertEqual(f["body"]["capture"], ["text", "title"])
            self.assertEqual(f["body"]["settle"], "scroll")
            self.assertEqual([e["route"] for e in lk.log], ["search", "fetch"])

    def test_personal_queries_are_refused(self):
        with tempfile.TemporaryDirectory() as d:
            lk, q, _ = self.make(d, [])
            self.assertEqual(lk.search("dinner near someone@example.com")["error"]["code"], "refused")
            self.assertEqual(lk.search("call +1 (626) 555-0199 for dinner")["error"]["code"], "refused")
            self.assertEqual(q.writes, [])


class Pacing(Base):
    def test_search_gap_is_drawn_from_5_to_12_s(self):
        with tempfile.TemporaryDirectory() as d:
            lk, q, t = self.make(d, [found()] * 30)
            lk.rand = random.Random(7)
            sent = []
            for i in range(20):
                lk.search(f"place {i} CA")
                sent.append(t[0])
            gaps = [b - a for a, b in zip(sent, sent[1:])]
            self.assertTrue(all(5.0 <= g <= 12.0 + 1.0 for g in gaps), gaps)   # + the fake answer's poll time
            self.assertGreater(max(gaps) - min(gaps), 2.0)                       # not a fixed gap

    def test_search_hour_and_day(self):
        per_hour = W.LIMITS["search"]["perHour"]
        with tempfile.TemporaryDirectory() as d:
            lk, q, t = self.make(d, [found()] * (per_hour + 2), max_wait=7200)
            lk.rand = random.Random(1)
            t0 = t[0]
            for i in range(per_hour + 1):
                lk.search(f"place {i} CA")
            self.assertGreaterEqual(t[0] - t0, 3600)              # the 241st waited for the hour
            self.assertEqual(len(q.writes), per_hour + 1)

    def test_a_far_slot_is_not_waited_for(self):
        with tempfile.TemporaryDirectory() as d:
            lk, q, t = self.make(d, [found()] * 50, max_wait=120)
            led = {"search": [[t[0] - 100 + i * 0.3, ""] for i in range(W.LIMITS["search"]["perHour"])]}
            W._save(lk.pace_file, led)                            # the hour already full
            env = lk.search("place 40 CA")
            self.assertEqual(env["error"]["code"], "paced")
            self.assertEqual(len(q.writes), 0)

    def test_google_routes_share_the_google_com_lever(self):
        with tempfile.TemporaryDirectory() as d:
            lk, q, t = self.make(d, [found()] * 5, max_wait=7200)
            gl = W.LIMITS["google.com"]
            led = {"google.com": [[t[0] - 1000 + i, ""] for i in range(gl["perHour"])]}   # resolves and searches
            W._save(lk.pace_file, led)
            t0 = t[0]
            lk.search("Pasadena CA")
            self.assertGreaterEqual(t[0] - t0, 3600 - 1000)       # waited for google.com's hour, not the recipe's
            self.assertEqual(len(W._load(lk.pace_file, {})["google.com"]), gl["perHour"] + 1)   # a day is kept (perDay)
            self.assertEqual(lk._levers("fetch"), ("fetch",))     # fetch is not a Google route

    def test_the_scroll_share_and_the_ledger_survives_a_restart(self):
        sph = W.LIMITS["fetch"]["scrollPerHour"]
        per_hour = W.LIMITS["fetch"]["perHour"]
        with tempfile.TemporaryDirectory() as d:
            lk, q, t = self.make(d, [PAGE] * (sph + 5))
            for i in range(sph):
                self.assertTrue(lk.fetch(f"https://example.org/{i}", settle="scroll")["ok"])
            self.assertEqual(lk.slots_left("fetch", scroll=True), 0)
            self.assertEqual(lk.fetch("https://example.org/x", settle="scroll")["error"]["code"], "paced")
            self.assertTrue(lk.fetch("https://example.org/plain")["ok"])          # a plain fetch still goes
            # a new run (a restart) reads the same ledger
            lk2 = W.Lookup(Path(d), fs=q, on=True, clock=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s))
            self.assertEqual(lk2.fetch("https://example.org/y", settle="scroll")["error"]["code"], "paced")
            self.assertEqual(lk2.slots_left("fetch"), per_hour - sph - 1)
            t[0] += 3601
            self.assertTrue(lk2.fetch("https://example.org/z", settle="scroll")["ok"])

    def test_the_figures_of_section_6_as_live(self):
        # the ceilings of LIMITS
        self.assertEqual(W.LIMITS["search"], {"gapS": 5.0, "gapMaxS": 12.0, "perHour": 240, "perDay": 1500})
        self.assertEqual(W.LIMITS["google.com"], {"gapS": 2.0, "perHour": 300, "perDay": 2000})
        self.assertEqual(W.LIMITS["fetch"], {"gapS": 3.0, "perHour": 120, "perDay": 600, "scrollPerHour": 20,
                                             "scrollPerDay": 200})
        self.assertEqual(W.LIMITS["resolve"], {"gapS": 2.0, "perHour": 40, "perDay": 200})
        self.assertEqual(W.GOOGLE_ROUTES, ("search", "resolve"))


class CacheOnly(Base):
    def test_cache_only_serves_the_cache_and_sends_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            lk, q, t = self.make(d, [found("https://a.org"), PAGE])
            lk.search("Pasadena CA oddities")
            n = len(q.writes)
            lk2 = W.Lookup(Path(d), fs=q, on=True, clock=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s),
                           cache_only=True)
            self.assertTrue(lk2.search("Pasadena CA oddities")["fromCache"])
            self.assertEqual(lk2.search("Arcadia CA oddities")["error"]["code"], "held")
            self.assertEqual(lk2.fetch("https://example.org/")["error"]["code"], "held")
            self.assertEqual(lk2.health()["error"]["code"], "held")
            self.assertEqual(len(q.writes), n)                                   # nothing sent
            self.assertEqual(lk2.counts["held"], 3)
            self.assertEqual(W._load(lk2.pace_file, {}).get("fetch", []), [])     # no slot taken either


class Resolve(Base):
    def test_resolve_is_held_until_live_then_stored_in_our_cache(self):
        with tempfile.TemporaryDirectory() as d:
            linkless = {"ok": True, "results": [{"position": 1, "url": None, "displayedUrl": "www.eater.com › la",
                                                 "resolveToken": "tok1", "title": "T", "snippet": "s"}],
                        "warnings": ["1 of 1 results carry no link, as the page published none"]}
            lk, q, t = self.make(d, [linkless, {"ok": True, "results": [{"token": "tok1", "url": "https://la.eater.com/x"}]}])
            self.assertTrue(lk.search("cheap dinner Pasadena CA")["ok"])
            self.assertEqual(W.site_of(linkless["results"][0]), "eater.com")
            with mock.patch.object(W, "ROUTES_LIVE", W.ROUTES_LIVE - {"resolve"}):
                self.assertEqual(lk.resolve(["tok1"])["error"]["code"], "not_live")
            self.assertEqual(len(q.writes), 1)                                    # nothing sent
            self.assertEqual(lk.token_of("cheap dinner Pasadena CA", "T"), "tok1")
            env = lk.resolve(["tok1", "tok1", "tok2", "tok3", "tok4"])            # no q: every cached search
            self.assertTrue(env["ok"])
            self.assertEqual(q.writes[-1][1]["body"], {"tokens": ["tok1", "tok2", "tok3"]})   # at most 3, once each
            again = lk.search("cheap dinner Pasadena CA")
            self.assertTrue(again["fromCache"])
            self.assertEqual(again["results"][0]["url"], "https://la.eater.com/x")              # kept by us


class CacheAndStops(Base):
    def test_a_cache_hit_sends_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            lk, q, t = self.make(d, [found("https://a.org"), PAGE])
            lk.search("Pasadena CA oddities")
            lk.fetch("https://example.org/", settle="scroll")
            n = len(q.writes)
            self.assertTrue(lk.search("Pasadena  CA oddities")["fromCache"])     # the same query, spaced again
            self.assertTrue(lk.fetch("https://example.org/", settle="scroll")["fromCache"])
            self.assertEqual(len(q.writes), n)
            self.assertEqual(lk.counts["cached"], 2)
            t[0] += 31 * 86400                                                    # a search keeps 30 days
            lk.search("Pasadena CA oddities")
            self.assertEqual(len(q.writes), n + 1)
            self.assertTrue(lk.fetch("https://example.org/", settle="scroll")["fromCache"])   # a page 90

    def test_a_challenge_stops_the_run(self):
        with tempfile.TemporaryDirectory() as d:
            lk, q, _ = self.make(d, [{"ok": False, "error": {"code": "challenge", "retryAfterSec": 900}}, found()])
            self.assertEqual(lk.search("a CA")["error"]["code"], "challenge")
            self.assertEqual(lk.stoppedBy, "challenge")
            self.assertEqual(lk.search("b CA")["error"]["code"], "stopped")
            self.assertEqual(lk.fetch("https://example.org/")["error"]["code"], "stopped")
            self.assertEqual(len(q.writes), 1)                                    # never retried around

    def test_auth_required_stops_and_incomplete_is_an_error(self):
        with tempfile.TemporaryDirectory() as d:
            lk, q, _ = self.make(d, [{"ok": False, "error": {"code": "incomplete"}},
                                     {"ok": False, "error": {"code": "auth_required"}}])
            env = lk.fetch("https://example.org/", settle="scroll", require=["Experience"])
            self.assertEqual(env["error"]["code"], "incomplete")
            self.assertIsNone(lk.stoppedBy)
            self.assertIsNone(lk._cached("fetch", "scroll|https://example.org/|Experience"))   # not kept as a page
            lk.fetch("https://example.org/b")
            self.assertEqual(lk.stoppedBy, "auth_required")

    def test_unanswered_is_a_timeout(self):
        with tempfile.TemporaryDirectory() as d:
            lk, q, _ = self.make(d, [])
            q.patch = lambda path, doc, exists=None: q.writes.append((path, doc))   # nobody answers
            env = lk.search("a CA")
            self.assertEqual(env["error"]["code"], "timeout")
            self.assertEqual(lk.log[0]["status"], "timeout")


if __name__ == "__main__":
    unittest.main()
