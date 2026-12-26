"""The stop finder with the label pipeline's sources (engine/tourstops.py, 2026-11-22: the Kardamyli tour had no stop
in Thalames): the region's Wikipedia, Wikidata items as candidates, OSM features named only in name:en, the history
lookup for text-less pins, the origin and destination villages, foreign text kept off the shown blurb and given to
the grader. No network.

    .venv\\Scripts\\python -m unittest tests.test_stop_sources -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import decisionrank as D  # noqa: E402
from engine import tourstops as S  # noqa: E402

LAT0, LON0 = 36.85, 22.25
KX = 1 / (111195.0 * 0.8004)
ROUTE = [(LAT0, LON0 + x * KX) for x in range(0, 5001, 100)]


def at(x, y=0.0):
    return LAT0 + y / 111195.0, LON0 + x * KX


def pin(i, title, x, y=20, **kw):
    la, lo = at(x, y)
    return {"id": f"osm-n{i}", "title": title, "lat": la, "lon": lo, "s": float(x), "offRouteM": float(y),
            "source": "OpenStreetMap", "sourceUrl": f"https://www.openstreetmap.org/node/{i}", "text": "", "description": "",
            "wikidata": None, "kind": "church", "tags": {"name": title}, "kinds": [], **kw}


class RegionLangs(unittest.TestCase):
    def test_greek_names_say_el(self):
        cands = [pin(1, "Άγιος Νικόλαος", 100), pin(2, "Πύργος", 200), pin(3, "Ναός Αγίας Σοφίας", 300), pin(4, "Mani Museum", 400)]
        self.assertEqual(S.region_langs(cands, "en"), ["el"])
        self.assertEqual(S.region_langs(cands[:2], "en"), [])          # two are not enough
        self.assertEqual(S.region_langs(cands, "el"), [])              # the viewer's own language is asked anyway


class Sources(unittest.TestCase):
    def test_wikipedia_regional(self):
        la, lo = at(2500, 50)

        def gj(kind, url, params, **kw):
            self.assertTrue(url.startswith("https://el.wikipedia.org/"))
            if params.get("list") == "geosearch":
                return {"query": {"geosearch": [{"pageid": 7, "title": "Θαλάμες Μεσσηνίας", "lat": la, "lon": lo},
                                                {"pageid": 8, "title": "Far", "lat": la + 0.05, "lon": lo}]}}
            return {"query": {"pages": [{"pageid": 7, "length": 4000, "description": "χωριό",
                                         "pageprops": {"wikibase_item": "Q7"}, "extract": "Οι Θαλάμες είναι χωριό."}]}}
        with mock.patch.object(S, "_get_json", side_effect=gj):
            out = S.wikipedia_regional(S.Route(ROUTE), 400, "el")
        self.assertEqual(len(out), 1)
        c = out[0]
        self.assertEqual((c["id"], c["source"], c["wikidata"], c["textLang"]), ("wiki-el-7", "Wikipedia", "Q7", "el"))
        self.assertEqual(c["tags"], {"wikipedia": "el:Θαλάμες Μεσσηνίας"})   # localize_sources finds the English name
        self.assertEqual(c["sourceUrl"], "https://el.wikipedia.org/wiki/Θαλάμες_Μεσσηνίας")

    def test_wikidata_candidates(self):
        la, lo = at(1000, 30)
        around = lambda route, width: {"Q1": {"lat": la, "lon": lo, "sitelinks": 3}, "Q2": {"lat": la, "lon": lo, "sitelinks": 0}}  # noqa: E731
        det = lambda qids, langs: {"Q1": {"labels": {"el": "Ναός Μεταμόρφωσης", "en": "Church of the Transfiguration"},  # noqa: E731
                                          "descriptions": {"en": "church in Nomitsi"}, "sitelinks": {"elwiki": "Ναός Μεταμόρφωσης"}},
                                   "Q2": {"labels": {}, "descriptions": {}, "sitelinks": {}}}
        out = S.wikidata_candidates(S.Route(ROUTE), 400, "en", ["el"], around=around, details=det)
        self.assertEqual(len(out), 1)                                   # an item with no label in any language: left out
        c = out[0]
        self.assertEqual((c["id"], c["title"], c["source"], c["wikidata"]), ("wd-Q1", "Ναός Μεταμόρφωσης", "Wikidata", "Q1"))
        self.assertEqual((c["text"], c["descriptionLang"]), ("church in Nomitsi", "en"))
        self.assertEqual(c["tags"], {"wikidata": "Q1", "wikipedia": "el:Ναός Μεταμόρφωσης"})

    def test_history_texts(self):
        a = pin(1, "Ναός Αγίου Σπυρίδωνα", 100, wikidata="Q5")
        b = pin(2, "Πύργος Κουτσουνά", 200, wikidata="Q6")
        c = pin(3, "Nameless chapel", 300)                                # no Wikidata item: nothing to say
        d = pin(4, "Mani Museum", 400, wikidata="Q8", text="A museum of the Mani.")   # has text: untouched
        det = lambda qids, langs: {"Q5": {"descriptions": {"en": "church in Kardamyli"}, "sitelinks": {"elwiki": "Άγιος Σπυρίδων Καρδαμύλης"}},  # noqa: E731
                                   "Q6": {"descriptions": {"el": "πύργος στη Μάνη"}, "sitelinks": {}}}
        ext = lambda wl, titles: {"Άγιος Σπυρίδων Καρδαμύλης": "Ο ναός χτίστηκε το 1759."}  # noqa: E731
        n = S.history_texts([a, b, c, d], "en", ["el"], details=det, extracts=ext)
        self.assertEqual(n, 2)
        self.assertEqual((a["text"], a["textLang"], a["description"]), ("Ο ναός χτίστηκε το 1759.", "el", "church in Kardamyli"))
        self.assertEqual(a["tags"]["wikipedia"], "el:Άγιος Σπυρίδων Καρδαμύλης")
        self.assertEqual((b["text"], b["textLang"], b["descriptionLang"]), ("πύργος στη Μάνη", "el", "el"))
        self.assertEqual(c["text"], "")
        self.assertEqual(d["text"], "A museum of the Mani.")

    def test_grader_reads_the_text(self):
        a = pin(1, "Ναός Αγίου Σπυρίδωνα", 100, text="Ο ναός χτίστηκε το 1759.", textLang="el")
        t, doc = D.prepare_texts([a])[0][0]
        self.assertEqual(doc, "summary")
        self.assertIn("Ο ναός χτίστηκε το 1759.", t)
        w = {**pin(2, "x", 0), "id": "wd-Q1", "source": "Wikidata", "text": "church in Nomitsi"}
        self.assertIn("church in Nomitsi", D.prepare_texts([w])[0][0][0])


class Gather(unittest.TestCase):
    def test_end_villages_kept_others_dropped_foreign_text_not_shown(self):
        def src(route, width):
            end = at(5000, 30)
            mid = at(2500, 30)
            return [
                {**pin(1, "Θαλάμες", 5000, 30), "lat": end[0], "lon": end[1], "kinds": ["village"], "source": "Wikipedia",
                 "id": "wiki-el-7", "tags": {"wikipedia": "el:Θαλάμες"}, "text": "Οι Θαλάμες είναι χωριό.", "textLang": "el",
                 "description": "village in Messenia", "descriptionLang": "en"},
                {**pin(2, "Νομιτσί", 2500, 30), "lat": mid[0], "lon": mid[1], "kinds": ["village"], "source": "Wikipedia",
                 "id": "wiki-el-8", "tags": {"wikipedia": "el:Νομιτσί"}},
                {**pin(3, "Πλάτσα", 4900, 40), "kinds": ["village"]},              # near the end, but no article
            ], "fixture"
        keep, notes, _, _ = S.gather(S.Route(ROUTE), 400, sources=[("fixture", src)], lang="en")
        by = {c["id"]: c for c in keep}
        self.assertIn("wiki-el-7", by)
        self.assertTrue(by["wiki-el-7"]["endVillage"])
        self.assertNotIn("wiki-el-8", by)                                  # a village mid-route stays out
        self.assertNotIn("osm-n3", by)
        self.assertEqual(by["wiki-el-7"]["blurb"], "Village in messenia")   # never the Greek extract


if __name__ == "__main__":
    unittest.main()
