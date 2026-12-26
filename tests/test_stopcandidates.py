"""Stop candidates: what is not a place to stop, which names are the same place, and gather's batched Wikimedia
requests (engine/tourstops.py, engine/wikitext.py). No network.

    .venv\\Scripts\\python -m unittest tests.test_stopcandidates -v
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import net as N  # noqa: E402
from engine import tourstops as S  # noqa: E402
from engine import wikitext as W  # noqa: E402


def cand(i, title, kinds=None, source="Wikipedia", lat=39.3, s=100.0):
    return {"id": f"wp-{i}" if source == "Wikipedia" else f"ebh-{i}", "title": title, "lat": lat, "lon": -76.6,
            "s": s, "offRouteM": 10.0, "source": source, "sourceUrl": f"u{i}", "text": f"{title} text.",
            "description": "", "wikidata": None, "kind": None, "tags": {}, "kinds": kinds or []}


class TmpCaches(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = [mock.patch.object(N, "SHARED_CACHE", Path(self.tmp.name) / "shared"),
                  mock.patch.object(N, "DATA", Path(self.tmp.name) / "data")]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in self.p:
            p.stop()
        self.tmp.cleanup()


class NotAPlace(unittest.TestCase):
    def check(self, kinds, want, title="X"):
        self.assertEqual(S.not_a_place({"title": title, "kinds": kinds}), want, kinds)

    def test_settlements_lists_events_organisations_go(self):
        self.check(["city of Pennsylvania", "county seat", "consolidated city-county"], "a settlement or administrative area")
        self.check(["neighborhood"], "a settlement or administrative area")            # Greenmount West
        self.check(["school district in the United States"], "a settlement or administrative area")
        self.check(["incorporated district of Pennsylvania"], "a settlement or administrative area")
        self.check(["timeline", "Wikimedia timeline"], "a timeline or a list")
        self.check(["State of the Union address"], "an event, speech, work or document")
        self.check(["oration", "joint session of the United States Congress"], "an event, speech, work or document")
        self.check(["television series season"], "an event, speech, work or document")
        self.check(["protest march"], "an event, speech, work or document")
        self.check(["institution", "organization"], "an organisation with no site of its own")
        self.check(["stock market", "futures exchange", "organization"], "an organisation with no site of its own")
        self.assertEqual(S.not_a_place({"title": "Timeline of Philadelphia", "kinds": []}), "a timeline or a list")
        self.assertEqual(S.not_a_place({"title": "History of Baltimore", "kinds": []}), "an overview article")

    def test_places_one_visits_stay(self):
        for kinds in (["historic district"], ["neighborhood", "historic district"], ["city hall", "Rathaus"],
                      ["organization", "building"], ["war memorial"], ["memorial", "museum", "nonprofit organization"],
                      ["department store"], ["nightclub", "defunct organization"], ["park"], ["square"], []):
            self.check(kinds, None)

    def test_gather_drops_and_counts(self):
        rows = [cand(1, "Philadelphia", ["city of Pennsylvania"], s=10), cand(2, "Betsy Ross House", ["house museum"], s=500),
                cand(3, "Timeline of Philadelphia", ["timeline"], s=900), cand(4, "Philly Beer Week", ["food festival"], s=1300)]
        merged, notes, timing, raw = S.gather(S.Route([(39.95, -75.15), (39.95, -75.17)]), 150,
                                              sources=[("test", lambda r, w: (rows, "test: 4"))])
        self.assertEqual([c["title"] for c in merged], ["Betsy Ross House"])
        self.assertEqual(raw, 4)
        self.assertIn("3 dropped as not places to stop (", notes[-1])
        self.assertIn("a settlement or administrative area 1", notes[-1])
        self.assertIn("a timeline or a list 1", notes[-1])
        self.assertEqual({c["title"] for c in S.LAST_DROPPED}, {"Philadelphia", "Timeline of Philadelphia", "Philly Beer Week"})

    def test_a_place_is_not_lost_with_a_non_place_it_would_merge_into(self):
        rows = [cand(1, "United States Department of Agriculture", ["executive department", "government agency"], s=300),
                cand(2, "United States Department of Agriculture Building", source="Explore Baltimore Heritage", s=300)]
        merged, notes, _, _ = S.gather(S.Route([(39.95, -75.15), (39.95, -75.17)]), 150,
                                       sources=[("test", lambda r, w: (rows, "test: 2"))])
        self.assertEqual([c["title"] for c in merged], ["United States Department of Agriculture Building"])
        self.assertIn("1 dropped as not places to stop (an organisation with no site of its own 1)", notes[-1])


class SameName(unittest.TestCase):
    def test_pairs(self):
        same = [("Washington Monument", "Washington Monument (Baltimore)"),
                ("Saint Ignatius Church", "St. Ignatius Church (Baltimore)"),
                ("Alex. Brown & Sons Company Building", "Alex. Brown & Sons Building"),
                ("Stieff Silver", "Stieff Silver Building"), ("USS Constellation", "USS Constellation (1854)")]
        apart = [("War", "Terminal Warehouse"), ("Order", "The Grand United Order of Odd Fellows Lodge"),
                 ("George Peabody Monument", "George Peabody Library"), ("Lincoln Memorial", "Lincoln Memorial Reflecting Pool"),
                 ("Mount Vernon Mill No. 1", "Mount Vernon Mill No. 2"), ("Abraham Lincoln", "Lincoln Memorial"),
                 ("Clifton Park", "Clifton Park Valve House"), ("National Statuary Hall", "National Statuary Hall Collection"),
                 ("Building", "The Building Company")]
        for a, b in same:
            self.assertTrue(S.same_name(a, b), (a, b))
        for a, b in apart:
            self.assertFalse(S.same_name(a, b), (a, b))

    def two(self, a, b, metres):
        x, y = cand(1, a), cand(2, b, source="Explore Baltimore Heritage")
        y["lat"] = x["lat"] + metres / 111_320.0
        return S.dedupe([x, y])

    def test_dedupe(self):
        self.assertEqual(len(self.two("Washington Monument", "Washington Monument (Baltimore)", 120)), 1)  # name, <150 m
        self.assertEqual(len(self.two("Washington Monument", "Washington Monument (Baltimore)", 200)), 2)
        self.assertEqual(len(self.two("George Peabody Monument", "George Peabody Library", 20)), 2)
        self.assertEqual(len(self.two("Lincoln Memorial", "Lincoln Memorial Reflecting Pool", 30)), 2)
        self.assertEqual(len(self.two("Stieff Silver Company Factory", "Stieff Silver Building", 19)), 1)  # 60 m rule
        x, y = cand(1, "A", s=1), cand(2, "Completely Different", source="Explore Baltimore Heritage")
        x["wikidata"] = y["wikidata"] = "Q1"
        self.assertEqual(len(S.dedupe([x, y])), 1)  # the same Wikidata item


class GatherRequests(TmpCaches):
    def test_fetch_meta_and_lead(self):
        calls = []

        def http(params, timeout):
            calls.append(dict(params))
            ids = [int(x) for x in params["pageids"].split("|")]
            return 200, {}, {"query": {"pages": [
                {"pageid": i, "title": f"P{i}", "description": f"d{i}", "length": 1000 * i,
                 "pageprops": {"wikibase_item": f"Q{i}"},
                 "revisions": [{"revid": i, "slots": {"main": {"content":
                                "{{Infobox}}'''P''' ({{IPAc-en|x}}) is a [[hall]].\n== History ==\nLater."}}}]}
                for i in ids]}}

        got, st = W.fetch(list(range(1, 61)), 1e12, http=http, meta=True)
        self.assertEqual([len(c["pageids"].split("|")) for c in calls], [50, 10])
        self.assertEqual(calls[0]["prop"], "revisions|description|pageprops|info")
        self.assertEqual(calls[0]["ppprop"], "wikibase_item")
        r = got[3]
        self.assertEqual((r["description"], r["wikidata"], r["length"], r["meta"]), ("d3", "Q3", 3000, True))
        self.assertEqual(W.lead(r["wikitext"]), "P is a hall.")
        calls.clear()
        W.fetch([3], 1e12, http=http)                     # the ranker's fetch: the gather record serves it
        self.assertEqual(calls, [])

    def test_plain_record_is_refetched_for_gather(self):
        N.write_atomic(W._cache(5), '{"title": "P5", "revid": 1, "wikitext": "x"}')
        calls = []

        def http(params, timeout):
            calls.append(params)
            return 200, {}, {"query": {"pages": [{"pageid": 5, "title": "P5", "description": "d",
                                                  "revisions": [{"revid": 2, "slots": {"main": {"content": "y"}}}]}]}}
        got, _ = W.fetch([5], 1e12, http=http, meta=True)
        self.assertEqual((len(calls), got[5]["description"]), (1, "d"))

    def test_continuation_merges_props(self):
        def http(params, timeout):
            if "rvcontinue" not in params:
                return 200, {}, {"query": {"pages": [
                    {"pageid": 1, "title": "A", "description": "da", "revisions": [{"revid": 1, "slots": {"main": {"content": "a"}}}]},
                    {"pageid": 2, "title": "B", "description": "db"}]}, "continue": {"rvcontinue": "2|0", "continue": "||"}}
            return 200, {}, {"query": {"pages": [{"pageid": 2, "title": "B",
                                                  "revisions": [{"revid": 2, "slots": {"main": {"content": "b"}}}]}]}}
        got, _ = W.fetch([1, 2], 1e12, http=http, meta=True)
        self.assertEqual((got[2]["description"], got[2]["wikitext"]), ("db", "b"))

    def test_wikipedia_uses_one_request_per_fifty(self):
        geo = {"query": {"geosearch": [{"pageid": i, "title": f"P{i}", "lat": 39.95, "lon": -75.15 - i * 1e-4}
                                       for i in range(1, 4)]}}
        fetched = {i: {"title": f"P{i}", "revid": i, "wikitext": f"'''P{i}''' is a place.\n== H ==\nmore",
                       "description": f"d{i}", "wikidata": f"Q{i}", "length": 5000, "meta": True} for i in range(1, 4)}
        with mock.patch.object(S, "_get_json", return_value=geo) as gj, \
                mock.patch.object(W, "fetch", return_value=(fetched, {})) as wf:
            out, note = S.wikipedia(S.Route([(39.95, -75.15), (39.95, -75.16)]), 150)
        self.assertTrue(all(c[0][2].get("list") == "geosearch" for c in gj.call_args_list))  # no extract requests
        self.assertTrue(wf.call_args.kwargs["meta"])
        c = out[0]
        self.assertEqual((c["text"], c["description"], c["wikidata"], c["pageBytes"]), ("P1 is a place.", "d1", "Q1", 5000))

    def test_wikidata_items_and_labels_cached_one_by_one(self):
        reqs = []

        def gj(kind, url, params, max_age_days=14, timeout=40):
            ids = params["ids"].split("|")
            reqs.append((params["props"], len(ids)))
            if params["props"] == "labels":
                return {"entities": {q: {"labels": {"en": {"value": f"kind {q}"}}} for q in ids}}
            return {"entities": {q: {"claims": {"P31": [{"mainsnak": {"datavalue": {"value": {"id": "Q500"}}}}]},
                                     "descriptions": {"en": {"value": f"desc {q}"}}} for q in ids}}

        cs = [dict(cand(i, f"P{i}"), wikidata=f"Q{i}") for i in range(1, 61)]
        with mock.patch.object(S, "_get_json", side_effect=gj):
            S.wikidata_kinds(cs)
            self.assertEqual(reqs, [("claims|descriptions|labels", 50), ("claims|descriptions|labels", 10), ("labels", 1)])
            self.assertEqual((cs[0]["kind"], cs[0]["kinds"]), ("kind Q500", ["kind Q500"]))
            reqs.clear()
            cs2 = [dict(cand(i, f"P{i}"), wikidata=f"Q{i}") for i in range(55, 70)]  # 6 shared with the first route
            S.wikidata_kinds(cs2)
        self.assertEqual(reqs, [("claims|descriptions|labels", 9)])  # the 6 items and the label come from the cache


class OnePlaceTwoEntries(unittest.TestCase):
    """The duplicates the grader's lists showed: rules at merge time, a guard at tick time."""

    def pair(self, a, sa, b, sb, metres, text_b=""):
        x = cand(1, a, source=sa)
        y = cand(2, b, source=sb)
        y["lat"] = x["lat"] + metres / 111_320.0
        y["text"] = text_b or y["text"]
        return S.dedupe([x, y])

    def test_one_name_inside_the_other_from_two_sources(self):
        self.assertEqual(len(self.pair("Mount Vernon Place United Methodist Church and Asbury House", "Wikipedia",
                                       "Mount Vernon Place United Methodist Church", "Explore Baltimore Heritage", 3)), 1)
        self.assertEqual(len(self.pair("Octavius V. Catto Memorial", "Wikipedia",
                                       "A Quest for Parity: The Octavius V. Catto Memorial", "OpenStreetMap", 8)), 1)
        # a named part stays apart, so do two entries from one source, and anything past 30 m
        self.assertEqual(len(self.pair("Harborplace", "Wikipedia", "Harborplace Amphetheatre", "OpenStreetMap", 22)), 2)
        self.assertEqual(len(self.pair("United States Capitol", "Wikipedia", "United States Capitol rotunda",
                                       "OpenStreetMap", 21)), 2)
        self.assertEqual(len(self.pair("United States Capitol", "Wikipedia", "United States Capitol subway system",
                                       "Wikipedia", 0)), 2)
        self.assertEqual(len(self.pair("Dilworth Park", "Wikipedia", "Dilworth Park Farmer's Market", "OpenStreetMap", 25)), 2)
        self.assertEqual(len(self.pair("Octavius V. Catto Memorial", "Wikipedia",
                                       "A Quest for Parity: The Octavius V. Catto Memorial", "OpenStreetMap", 45)), 2)

    def test_a_heritage_story_the_article_names(self):
        lead = ("One Calvert Plaza, formerly the Continental Trust Company Building, is a historic 16-story "
                "skyscraper in Baltimore, Maryland.")
        x = cand(1, "Dashiell Hammett and the Continental Trust Company Building", source="Explore Baltimore Heritage")
        y = cand(2, "One Calvert Plaza")
        y["text"], y["lat"] = lead, x["lat"] + 32 / 111_320.0
        self.assertEqual([c["title"] for c in S.dedupe([x, y])], ["One Calvert Plaza"])
        y["lat"] = x["lat"] + 90 / 111_320.0                     # past 60 m: two places
        self.assertEqual(len(S.dedupe([x, y])), 2)
        y["lat"], y["text"] = x["lat"], "One Calvert Plaza is a skyscraper."   # the article does not name the story
        self.assertEqual(len(S.dedupe([x, y])), 2)

    def test_never_two_ticks_on_one_spot(self):
        a, b, c = cand(1, "Church", s=1000), cand(2, "Church Story", s=1020), cand(3, "Far", s=2500)
        b["lat"] = a["lat"] + 20 / 111_320.0
        for x in (a, b, c):
            x["score"] = 1.0
        self.assertEqual([x["title"] for x in S.select([a, b, c], 3, 600.0)], ["Church", "Far"])
        g = cand(4, "Benjamin Franklin Grave", s=1060)             # inside a ticked stop whose text names it
        g["lat"], g["score"] = a["lat"] + 70 / 111_320.0, 1.0
        a["text"] = "Christ Church Burial Ground holds the graves of Benjamin Franklin and four signers."
        self.assertEqual([x["title"] for x in S.select([a, g, c], 3, 600.0)], ["Church", "Far"])
        a["text"] = "A church."
        self.assertEqual({x["title"] for x in S.select([a, g, c], 3, 600.0)}, {"Church", "Benjamin Franklin Grave", "Far"})
        b["lat"] = a["lat"] + 60 / 111_320.0                      # 60 m on the ground: two stops
        self.assertEqual({x["title"] for x in S.select([a, b, c], 3, 600.0)}, {"Church", "Church Story", "Far"})


class LongRoutes(unittest.TestCase):
    """A 172 km ride: few GeoSearch circles that still cover it, at most 40 Overpass queries, progress all along."""

    LONG = [(37.5, 21.0 + 1.95 * i / 50) for i in range(51)]   # about 172 km due east

    def test_circles_cover_a_long_route(self):
        route = S.Route(self.LONG)
        r, spots = S.geo_circles(route.length, 400)
        self.assertGreater(route.length, 170_000)
        self.assertLessEqual(r, S.GEO_R_MAX)
        self.assertLessEqual(len(spots), S.GEO_TARGET_CIRCLES + 1)
        self.assertGreaterEqual(S._geo_step(r, 400) * (len(spots) - 1), route.length - 1)   # no gaps
        r3, spots3 = S.geo_circles(3000, 150)                          # a short walk: as before
        self.assertEqual((r3, len(spots3)), (S.GEO_R, 3))

    def test_a_full_circle_is_searched_again_smaller(self):
        calls, notes = [], []

        def gj(kind, url, params, **kw):
            calls.append(int(params["gsradius"]))
            n = 500 if len(calls) == 1 else 3                          # the first circle comes back full
            return {"query": {"geosearch": [{"pageid": len(calls) * 1000 + i, "title": f"P{len(calls)}-{i}",
                                             "lat": 37.5, "lon": 21.0 + 0.0001 * i} for i in range(n)]}}
        with mock.patch.object(S, "_get_json", side_effect=gj), \
                mock.patch.object(W, "fetch", return_value=({}, {})):
            out, note = S.wikipedia(S.Route(self.LONG), 400, progress=lambda *a: notes.append(a))
        big = calls[0]
        self.assertGreater(big, 5000)
        self.assertTrue(any(r < big for r in calls[1:]))
        self.assertIn("searched again in smaller circles", note)
        self.assertEqual([n[0] for n in notes][0], "wikipedia")
        dones = [n[1] for n in notes if n[3].startswith("Wikipedia ") and " of " in n[3]]
        self.assertEqual(dones, sorted(dones))

    def test_overpass_one_union_query_per_chunk(self):
        posts, notes = [], []

        class R:
            status_code = 200

            def json(self):
                return {"elements": [{"type": "node", "id": len(posts), "lat": 37.5, "lon": 21.5,
                                      "tags": {"name": f"Ruin {len(posts)}", "historic": "ruins"}}]}

        def post(url, data=None, **kw):
            posts.append(data["data"])
            return R()
        with mock.patch.object(S.requests, "post", side_effect=post):
            out, note = S.overpass(S.Route(self.LONG), 400, progress=lambda *a: notes.append(a))
        self.assertLessEqual(len(posts), S.OVERPASS_MAX_CHUNKS + 1)
        q = posts[0]
        self.assertIn(';(nwr[tourism][~"^(name|name:en|int_name)$"~"."](', q)
        self.assertIn('nwr[historic][~"^(name|name:en|int_name)$"~"."](', q)
        self.assertIn("nwr[amenity~", q)
        self.assertEqual(q.count("out tags center"), 1)
        self.assertEqual(notes[-1][:3], ("osm", len(posts), len(posts)))
        self.assertEqual(S.overpass_chunk_m(3000), S.OVERPASS_CHUNK_M)  # short routes: 1.5 km chunks as before

    def test_wikimedia_pacing(self):
        t = [100.0]
        slept = []

        def sleep(s):
            slept.append(round(s, 3))
            t[0] += s
        with mock.patch.object(N, "_wm_times", __import__("collections").deque()),                 mock.patch.object(N, "WIKIMEDIA_WINDOW", (60.0, 8)):
            for i in range(9):
                N._wikimedia_pace(sleep=sleep, clock=lambda: t[0])
                t[0] += 1.0
        self.assertEqual(slept, [52.0])          # the 9th waits until the first is 60 s old


class WikimediaUserAgent(unittest.TestCase):
    """Wikimedia's hosts get the policy-form User-Agent with the owner's site as the contact; nobody else does."""

    def sent(self, url, headers=None):
        got = {}

        def fake(u, params=None, timeout=30, **kw):
            got.update(kw.get("headers") or {})
            return mock.Mock(status_code=200)
        with mock.patch.object(N._session, "get", side_effect=fake), mock.patch.object(N, "_wikimedia_pace"),                 mock.patch.object(N, "MIN_SPACING", {}), mock.patch.object(N, "_last_call", {}):
            N.get(url, headers=headers or {"User-Agent": S.UA})
        return got.get("User-Agent")

    def test_wikimedia_hosts_carry_the_contact(self):
        for url in ("https://en.wikipedia.org/w/api.php", "https://www.wikidata.org/w/api.php",
                    "https://commons.wikimedia.org/w/api.php", "https://de.wikipedia.org/w/api.php"):
            ua = self.sent(url)
            self.assertTrue(ua.startswith("vtour-stop-finder/1.0 (https://wecankeepit.org) python-requests/"), (url, ua))
        self.assertEqual(N.WIKIMEDIA_UA.count("@"), 0)              # no email, ever

    def test_other_hosts_keep_theirs(self):
        for url in ("https://routing.openstreetmap.de/routed-foot/route/v1/foot/1,2;3,4",
                    "https://explore.baltimoreheritage.org/items/show/1", "http://localhost:12345/api/interpreter",
                    "https://notwikipedia.org.example.com/x"):
            ua = self.sent(url)
            self.assertEqual(ua, S.UA, url)
            self.assertNotIn("wecankeepit", ua)


if __name__ == "__main__":
    unittest.main()
