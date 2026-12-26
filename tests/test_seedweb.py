"""engine/seedweb.py: the Atlas Obscura listing's parse and matching, the search stage's naming signal, the
plan's web criteria; with fake lookups and a fake geocoder (nothing sent)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import seedarea as SA  # noqa: E402
from engine import seedweb as SW  # noqa: E402

LISTING = """PLACES
The Atlas Obscura Guide To
Pasadena
Unusual Attractions in Pasadena
Been Here?
PASADENA, CALIFORNIA
Fork in the Road
A bigger-than-life pun that has become a beacon of altruism.
Been Here?
Want to Visit?
PASADENA, CALIFORNIA
Mount Wilson Observatory
This former stomping grounds of eminent astronomers.
Add to List
PASADENA, CALIFORNIA
The Bubble House
A house made of sprayed concrete.
SIERRA MADRE, CALIFORNIA
Sierra Madre Wistaria
The world's largest blossoming plant.
© 2026 Atlas Obscura. All Rights Reserved."""

E, _ = SA.search_area((34.105388, -117.709882), (34.1117266, -118.1859477), 50194.8, "ride")
TOWNS = {"Pasadena, California": {"lat": 34.1478, "lon": -118.1445, "source": "Nominatim"},
         "Fork in the Road, Pasadena, California": {"lat": 34.1302, "lon": -118.1478, "source": "Nominatim"},
         "The Bubble House, Pasadena, California": {"lat": 34.17, "lon": -118.12, "source": "Nominatim"}}


def cand(cid, title, lat, lon, **kw):
    return {"id": cid, "title": title, "lat": lat, "lon": lon, "source": "Wikipedia", "sourceUrl": "u",
            "sitelinks": 3, "atlasObscura": False, **kw}


class Lookup:
    def __init__(self, fetches=None, searches=None):
        self.fetches, self.searches = list(fetches or []), list(searches or [])
        self.stoppedBy = None
        self.sent = []

    def fetch(self, url, settle="idle", capture=("text", "title"), require=None):
        self.sent.append(("fetch", url, settle))
        env = self.fetches.pop(0)
        if (env.get("error") or {}).get("code") in ("challenge", "auth_required"):
            self.stoppedBy = env["error"]["code"]
        return env

    def search(self, q):
        self.sent.append(("search", q))
        env = self.searches.pop(0) if self.searches else {"ok": True, "results": []}
        if (env.get("error") or {}).get("code") in ("challenge", "auth_required"):
            self.stoppedBy = env["error"]["code"]
        return env


class Atlas(unittest.TestCase):
    def test_parse(self):
        items = SW.parse_ao_listing(LISTING)
        self.assertEqual([i["name"] for i in items], ["Fork in the Road", "Mount Wilson Observatory", "The Bubble House",
                                                      "Sierra Madre Wistaria"])
        self.assertEqual(items[3]["town"], "Sierra Madre")
        self.assertEqual(items[0]["line"], "A bigger-than-life pun that has become a beacon of altruism.")
        self.assertEqual(SW.ao_slug("Los Angeles"), "los-angeles-california")

    def test_match_add_and_evidence_without_their_text(self):
        cands = [cand("wd-Q1", "Mount Wilson Observatory", 34.2247, -118.0572),
                 cand("wd-Q2", "Sierra Madre Wistaria", 34.1640, -118.0526),
                 cand("osm-n9", "Fork in the Road", 34.1300, -118.1480, source="OpenStreetMap")]
        lk = Lookup(fetches=[{"ok": True, "finalUrl": "https://www.atlasobscura.com/things-to-do/pasadena-california",
                              "title": "44 Cool and Unusual Things to Do in Pasadena", "text": LISTING},
                             {"ok": False, "error": {"code": "challenge"}}])
        notes = {}
        added = SW.atlas_stage(cands, E, ["Pasadena", "Los Angeles", "Pomona"], lk, lambda t: TOWNS.get(t), notes)
        st = notes["atlasObscura"]
        self.assertEqual((st["listed"], st["matched"], st["added"]), (4, 3, 1))
        self.assertEqual([s[2] for s in lk.sent], ["idle", "idle"])            # stopped at the challenge: no third
        self.assertEqual(st["pages"][1]["error"], "challenge")
        by = {c["id"]: c for c in cands + added}
        for k in ("wd-Q1", "wd-Q2", "osm-n9"):
            self.assertTrue(by[k]["atlasObscuraListed"] and by[k]["atlasObscura"])
            self.assertEqual(by[k]["web"][0]["kind"], "listing")
        new = added[0]
        self.assertEqual((new["title"], new["source"]), ("The Bubble House", "web"))
        self.assertEqual(new["blurb"], "Listed by Atlas Obscura.")              # never their description
        row = SA.row(dict(new, freeRank=1, rank=1))
        self.assertNotIn("sprayed concrete", str(row))
        self.assertNotIn("_judgeText", row)
        self.assertIn("sprayed concrete", new["_judgeText"])                    # for the grader's judging only
        self.assertEqual(row["web"][0]["url"], "https://www.atlasobscura.com/things-to-do/pasadena-california")

    def test_a_town_with_no_listing_is_skipped(self):
        lk = Lookup(fetches=[{"ok": True, "status": 404, "finalUrl": "u", "title": "Not Found", "text": "nothing"},
                             {"ok": True, "status": 200, "finalUrl": "https://www.atlasobscura.com/things-to-do/pasadena-california", "title": "t",
                              "text": "PASADENA, CALIFORNIA\nMount Wilson Observatory\nA line."}])
        cands = [cand("wd-Q1", "Mount Wilson Observatory", 34.2247, -118.0572)]
        notes = {}
        SW.atlas_stage(cands, E, ["Nowhere", "Pasadena"], lk, lambda t: TOWNS.get(t), notes)
        p0, p1 = notes["atlasObscura"]["pages"]
        self.assertEqual((p0["town"], p0["status"], p0["items"]), ("Nowhere", 404, 0))
        self.assertEqual((p1["items"], p1["matched"], p1["added"]), (1, 1, 0))
        self.assertEqual(len(lk.sent), 2)                                       # no other URL guessed

    def test_a_listing_that_redirects_home_is_no_listing(self):
        lk = Lookup(fetches=[{"ok": True, "status": 200, "finalUrl": "https://www.atlasobscura.com/", "title": "Home",
                              "text": "PASADENA, CALIFORNIA\nSomething Else\nA line."}])
        notes = {}
        SW.atlas_stage([], E, ["Sierra Madre"], lk, lambda t: TOWNS.get(t), notes)
        p0 = notes["atlasObscura"]["pages"][0]
        self.assertEqual((p0["items"], p0["note"]), (0, "no listing (redirected)"))
        self.assertEqual(notes["atlasObscura"]["listed"], 0)

    def test_a_place_outside_the_area_is_not_added(self):
        lk = Lookup(fetches=[{"ok": True, "finalUrl": "https://www.atlasobscura.com/things-to-do/pasadena-california", "title": "t",
                              "text": "PASADENA, CALIFORNIA\nFar Thing\nA line."}])
        geo = dict(TOWNS, **{"Far Thing, Pasadena, California": {"lat": 35.5, "lon": -118.1, "source": "N"}})
        notes = {}
        self.assertEqual(SW.atlas_stage([], E, ["Pasadena"], lk, lambda t: geo.get(t), notes), [])
        self.assertEqual(notes["atlasObscura"]["outside"], 1)


class Search(unittest.TestCase):
    def test_named_by_independent_sites(self):
        cands = [cand("osm-a", "Tam O'Shanter", 34.14, -118.15, source="OpenStreetMap"),
                 cand("osm-b", "Phoenix Kitchen", 34.15, -118.14, source="OpenStreetMap"),
                 cand("osm-c", "Bistro", 34.15, -118.14, source="OpenStreetMap"),        # generic: never counts
                 cand("osm-d", "Tam O'Shanter", 34.80, -118.15, source="OpenStreetMap")]  # another town
        res = {"ok": True, "results": [
            {"url": "https://www.eater.com/x", "title": "Best cheap eats", "snippet": "Tam O'Shanter and a bistro"},
            {"url": "https://la.eater.com/y", "title": "Tam O'Shanter review", "snippet": ""},
            {"url": "https://www.reddit.com/r/z", "title": "Dinner", "snippet": "Phoenix Kitchen, Tam O'Shanter"},
            {"url": "https://x.org", "title": "Phoenix Kitchen", "snippet": "", "missingTerms": ["cheap"]},
            # linkless (accept_unlinked): the site from the breadcrumb; the same site as above counts once
            {"url": None, "displayedUrl": "www.reddit.com › r › FoodLosAngeles", "resolveToken": "t1",
             "title": "Tam O'Shanter again", "snippet": ""}]}
        lk = Lookup(searches=[res, {"ok": False, "error": {"code": "parse_failed"}}, res])
        notes = {}
        SW.search_stage(cands, ["Pasadena", "Monrovia", "Arcadia"], "cheap dinners", lk,
                        lambda t: {"lat": 34.1478, "lon": -118.1445}, notes)
        by = {c["id"]: c for c in cands}
        self.assertEqual(by["osm-a"]["webNamed"], 3)          # eater.com, la.eater.com, reddit.com
        self.assertEqual(by["osm-b"]["webNamed"], 1)          # the result missing a term is not shown, not counted
        self.assertNotIn("webNamed", by["osm-c"])
        self.assertNotIn("webNamed", by["osm-d"])
        self.assertEqual(notes["search"]["stopped"], "parse_failed")
        self.assertEqual(len(lk.sent), 2)                      # no search after the parse failure
        self.assertEqual(lk.sent[0][1], "cheap dinners Pasadena CA")
        ev = [x for x in by["osm-a"]["web"] if x["url"] is None][0]
        self.assertEqual((ev["site"], ev["displayedUrl"]), ("reddit.com", "www.reddit.com › r › FoodLosAngeles"))
        self.assertEqual(notes["search"]["queries"][0]["linkless"], 1)

    def test_both_result_shapes(self):
        # signed in, a result may carry a real url again; linkless ones keep their breadcrumb and token
        cands = [cand("osm-a", "Tam O'Shanter", 34.14, -118.15, source="OpenStreetMap")]
        res = {"ok": True, "results": [
            {"url": "https://la.eater.com/maps/best", "displayedUrl": "la.eater.com › maps", "title": "Tam O'Shanter", "snippet": ""},
            {"url": None, "displayedUrl": "www.latimes.com › food", "resolveToken": "t9", "title": "Tam O'Shanter at 100", "snippet": ""}]}
        lk = Lookup(searches=[res])
        SW.search_stage(cands, ["Pasadena"], "dinner", lk, lambda t: {"lat": 34.1478, "lon": -118.1445}, {})
        ev = {e["site"]: e for e in cands[0]["web"]}
        self.assertEqual(ev["la.eater.com"]["url"], "https://la.eater.com/maps/best")   # needs no resolve
        self.assertIsNone(ev["latimes.com"]["url"])
        self.assertEqual(cands[0]["webNamed"], 2)

    def test_the_place_s_own_site_does_not_count(self):
        cands = [cand("osm-p", "Plate 38", 34.15, -118.14, source="OpenStreetMap", tags={"website": "https://plate38.com/"})]
        res = {"ok": True, "results": [{"url": None, "displayedUrl": "plate38.com", "title": "Plate 38 - Pasadena, CA", "snippet": ""},
                                       {"url": None, "displayedUrl": "www.latimes.com › food", "title": "Plate 38 and more", "snippet": ""}]}
        lk = Lookup(searches=[res])
        SW.search_stage(cands, ["Pasadena"], "cheap dinners", lk, lambda t: {"lat": 34.1478, "lon": -118.1445}, {})
        self.assertEqual(cands[0]["webNamed"], 1)                                  # latimes.com only

    def test_web_criteria_for_the_named_places_only(self):
        plan = SA.parse_plan({"criteria": [{"asks": "cheap", "judgedBy": []},
                                           {"asks": "one-of-a-kind", "judgedBy": ["OSM brand tag"]}]}, "p")
        self.assertIs(SW.web_criteria(plan, [{"id": "a"}]), plan)
        p = SW.web_criteria(plan, [{"id": "a", "webNamed": 2}, {"id": "b"}])
        self.assertEqual(p["criteria"][0]["judgedByWeb"], SW.WEB_FIELD)
        self.assertEqual(p["criteria"][0]["webPlaces"], 1)
        self.assertNotIn("judgedByWeb", p["criteria"][1])
        self.assertIn("Web results name 1 candidates", p["warning"])

    def test_names_in(self):
        self.assertTrue(SW.names_in("Dinner at Tam O'Shanter tonight", "Tam O'Shanter"))
        self.assertFalse(SW.names_in("Tam O'Shanters of the world", "Tam O'Shanter"))
        self.assertFalse(SW.names_in("a great Cafe", "Cafe"))


if __name__ == "__main__":
    unittest.main()
