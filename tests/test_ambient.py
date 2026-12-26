"""engine/ambient.py with fake sources: gathering, merging across sources, the tour's stops left out, kinds,
names in the viewer's language, the card's extract, heights, the importance order, the file's shape. No network.

    .venv\\Scripts\\python -m unittest tests.test_ambient -v
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import ambient as A  # noqa: E402

LAT0, LON0 = 36.85, 22.25
KY, KX = 1 / 111195.0, 1 / (111195.0 * 0.8004)


def at(x, y=0.0):
    return LAT0 + y * KY, LON0 + x * KX


SLUG = "a-to-b-test"
STOPS = [{"id": "wp-75008978", "title": "Leuktron Castle", "kind": "castle", "s": 3000.0, **dict(zip(("lat", "lon"), at(3000, 20)))},
         {"id": "osm-w1176593591", "title": "Patrick Leigh Fermor House Benaki Museum",
          "titleOriginal": "Οικία Patrick Leigh Fermor Μουσείο Μπενάκη", "titleLang": "el", "s": 6000.0,
          **dict(zip(("lat", "lon"), at(6000, 30)))}]


def pt(x, y):
    la, lo = at(x, y)
    return {"lat": la, "lon": lo}


def ov(i, name, basic, x, y, conf=0.9, website=None):
    la, lo = at(x, y)
    return {"id": f"pl:1:{i}:{i}", "name": name, "category": "x", "basic": basic, "source": "meta", "confidence": conf,
            "at": [lo, la], **({"website": website} if website else {})}


OVERTURE = {"places": [
    ov(1, "Foneas beach", "beach", 9100, 150),                        # OSM's Παραλία Φονέας is at (9000, 200)
    ov(2, "Παραλία Φονέα", "beach", 9050, 260),
    ov(3, "Φονεας Καρδαμυλης", "beach", 8950, 120),
    ov(4, "Φαράγγι Του Φονεα", "beach", 9200, 300),
    ov(5, "Kaminia beach", "beach", 1500, 400),
    ov(6, "Ιερός Ναός Μεταμορφώσεως του Σωτήρος", "christian_place_of_worship", 9600, 900, website="https://x.example/"),
    ov(7, "Finikes Apartments", "historic_site", 4000, 100),         # Meta's holiday flats as historic sites
    ov(8, "Βίλα Ελένη", "historic_site", 4100, 100),
    ov(9, "Δωμάτια Μαρία", "historic_site", 4200, 100),
    ov(10, "Some taverna", "restaurant", 4300, 100),                  # not an allowed category
    ov(14, "Zervas Ap", "historic_site", 4700, 100, website="http://zervas-apartments.business.site/"),
    ov(11, "Low confidence castle", "castle", 4400, 100, conf=0.5),
    ov(12, "Far museum", "museum", 4500, 2500),                       # outside the corridor
    ov(13, "Mosque of nowhere", "muslim_place_of_worship", 4600, 300),
]}


def fake_sources():
    wp = {"en": [{"lang": "en", "pageid": 75008978, "title": "Leuktron Castle", **pt(3000, 25), "qid": "Q900",
                  "description": "", "bytes": 4000},
                 {"lang": "en", "pageid": 11, "title": "Kardamyli", **pt(100, 50), "qid": "Q1", "description": "", "bytes": 20000}],
          "el": [{"lang": "el", "pageid": 22, "title": "Ρίγκλια", **pt(4000, 800), "qid": "Q2", "description": "", "bytes": 3000},
                 {"lang": "el", "pageid": 23, "title": "Καρδαμύλη (αρχαία πόλη)", **pt(150, 60), "qid": "Q3",
                  "description": "", "bytes": 2000}]}
    wd = {"Q1": {**pt(100, 40), "sitelinks": 15, "p31": ["Q532"]},
          "Q2": {**pt(4000, 790), "sitelinks": 4, "p31": ["Q532"]},
          "Q3": {**pt(160, 60), "sitelinks": 3, "p31": ["Q15661340"]},
          "Q4": {**pt(6010, 40), "sitelinks": 1, "p31": []},                 # "Leigh Fermor House": the stop
          "Q5": {**pt(8000, 1500), "sitelinks": 6, "p31": ["Q8502"]},         # a peak
          "Q900": {**pt(3000, 22), "sitelinks": 4, "p31": ["Q23413"]}}        # the stop's own castle
    det = {"Q1": {"labels": {"en": "Kardamyli", "el": "Καρδαμύλη"}, "descriptions": {"en": "village in Greece"},
                  "sitelinks": {"enwiki": "Kardamyli", "elwiki": "Καρδαμύλη"}, "ele": None},
           "Q2": {"labels": {"el": "Ρίγκλια", "en": "Rigklia Messinias"}, "descriptions": {"el": "χωριό της Μεσσηνίας"},
                  "sitelinks": {"elwiki": "Ρίγκλια"}, "ele": None},
           "Q3": {"labels": {"el": "Καρδαμύλη"}, "descriptions": {"en": "ancient town"}, "sitelinks": {"elwiki": "Καρδαμύλη (αρχαία πόλη)"}, "ele": None},
           "Q4": {"labels": {"en": "Leigh Fermor House"}, "descriptions": {}, "sitelinks": {}, "ele": None},
           "Q5": {"labels": {"en": "Profitis Ilias", "el": "Προφήτης Ηλίας"}, "descriptions": {"en": "mountain"},
                  "sitelinks": {}, "ele": 1250.0},
           "Q6": {"labels": {"en": "Taygetus", "el": "Ταΰγετος"}, "descriptions": {"en": "mountain range"},
                  "sitelinks": {"enwiki": "Taygetus"}, "ele": 2407.0},
           "Q900": {"labels": {"en": "Leuktron Castle"}, "descriptions": {}, "sitelinks": {"enwiki": "Leuktron Castle"}, "ele": None}}
    osm = [{"id": "osm-n1", "osm": "node/1", **pt(105, 45), "tags": {"name": "Καρδαμύλη", "place": "village", "wikidata": "Q1"}},
           {"id": "osm-n2", "osm": "node/2", **pt(5000, 300), "tags": {"name:en": "Mani Museum", "tourism": "museum"}},
           {"id": "osm-n3", "osm": "node/3", **pt(7000, 100), "tags": {"name": "Πύργος Κουτσουνά", "historic": "tower"}},
           {"id": "osm-n4", "osm": "node/4", **pt(3010, 30), "tags": {"name": "Castle of Beaufort", "historic": "castle"}},
           {"id": "osm-n5", "osm": "node/5", **pt(9000, 200), "tags": {"name": "Παραλία Φονέας", "natural": "beach"}}]
    extracts = {("en", "Kardamyli"): "Kardamyli is a village on the coast. " * 12,
                ("el", "Ρίγκλια"): "Τα Ρίγκλια είναι χωριό της Μεσσηνίας."}
    return {
        "wikipedia": lambda rail, w, lg: wp.get(lg, []),
        "wikidata": lambda rail, w: wd,
        "details": lambda qids, langs: {q: det[q] for q in qids if q in det},
        "p31": lambda ids: {"Q532": "village", "Q15661340": "ancient city", "Q8502": "mountain", "Q23413": "castle",
                            "Q46831": "mountain range"},
        "osm": lambda rail, w: osm,
        "overture": lambda rail, w: A.overture_places(rail, w, run=lambda q: OVERTURE),
        "osm_peaks": lambda rail, r: [  # 9 km out: beyond the corridor, inside the peaks' 15 km
            {"id": "osm-n7", "osm": "node/7", **pt(5000, 9000), "tags": {"name": "Προφήτης Ηλίας Ταϋγέτου", "natural": "peak",
                                                                        "ele": "2407"}},
            {"id": "osm-n5", "osm": "node/5", **pt(9000, 200), "tags": {"name": "Παραλία Φονέας", "natural": "beach"}},
           {"id": "osm-n6", "osm": "node/6", **pt(2000, 900), "tags": {"name": "Αγία Σοφία", "name:en": "Agios Sophia",
                                                                      "int_name": "Aghia Sofia", "place": "village"}},
           {"id": "osm-n8", "osm": "node/8", **pt(6000, 1800), "tags": {"name": "Ταΰγετος", "natural": "peak",
                                                                       "ele": "2404", "wikidata": "Q6"}}],
        "wikidata_peaks": lambda rail, r: {"Q6": {**pt(6000, 12000), "sitelinks": 30, "p31": ["Q46831"]}},
        "extracts": lambda lg, titles: {t: extracts[(lg, t)] for t in titles if (lg, t) in extracts},
        "heights": lambda pts: [{"elevation": 2390.0 if la > LAT0 + 8000 * KY else 100.0, "ellipsoid": 125.0, "geoid": 25.0}
                                for la, lo in pts],   # the far north rises to the summit
        "names": lambda places, lg: {p["id"]: {"Παραλία Φονέας": "Foneas Beach", "Ρίγκλια": "Riglia",
                                              "Προφήτης Ηλίας Ταϋγέτου": "Profitis Ilias (Taygetos)",
                                              "Αγία Σοφία": "Agia Sofia"}.get(p["title"])
                                     for p in places},
        "texts": lambda texts, lg: {"χωριό της Μεσσηνίας": "village in Messenia",
                                    "Τα Ρίγκλια είναι χωριό της Μεσσηνίας.": "Riglia is a village in Messenia."},
    }


def tour(tmp: Path):
    samples = [{"s": float(x), "lat": at(x)[0], "lon": at(x)[1], "heading": 90.0, "groundM": 10.0, "groundEllM": 35.0}
               for x in range(0, 10001, 50)]
    pkg = tmp / "packages" / f"{SLUG}-streetview"
    pkg.mkdir(parents=True)
    (pkg / "package.json").write_text(json.dumps({"rail": {"slug": SLUG, "samples": samples, "stops": STOPS}}), encoding="utf-8")
    td = tmp / "tourd" / "req1"
    td.mkdir(parents=True)
    (td / "candidates.json").write_text(json.dumps({"candidates": [
        {"id": "wp-75008978", "title": "Leuktron Castle", "selected": True, **pt(3000, 20)},
        {"id": "osm-n3", "title": "Kourtsounas Tower", "titleOriginal": "Πύργος Κουτσουνά", "selected": False,
         "grades": "AB", "kind": "tower", **pt(7000, 100)},
        {"id": "osm-n9", "title": "Nikos Kazantzakis house", "selected": False, "grades": "BC", "kind": "attraction",
         **pt(5500, 150)}]}), encoding="utf-8")
    (td / "slug.json").write_text(json.dumps({"slug": SLUG}), encoding="utf-8")


class Build(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        tour(self.data)
        self.doc = A.build(SLUG, self.data, "req1", "en", sources=fake_sources())
        self.by = {p["title"]: p for p in self.doc["places"]}
        self.ids = {p["id"]: p for p in self.doc["places"]}

    def tearDown(self):
        self.tmp.cleanup()

    def test_shape(self):
        d = self.doc
        self.assertEqual((d["format"], d["slug"], d["lang"], d["corridorM"]), ("vtour-ambient/1", SLUG, "en", 2000.0))
        imps = [p["importance"] for p in d["places"]]
        self.assertEqual(imps, sorted(imps, reverse=True))
        for p in d["places"]:
            for k in ("id", "kind", "kindLabel", "title", "lat", "lon", "groundM", "groundEllM", "s", "offRouteM",
                      "description", "wikipedia", "wikidata", "sitelinks", "osm", "sources", "importance"):
                self.assertIn(k, p, (p["title"], k))

    def test_stops_left_out(self):
        titles = set(self.by)
        for t in ("Leuktron Castle", "Castle of Beaufort", "Leigh Fermor House", "Patrick Leigh Fermor House Benaki Museum"):
            self.assertNotIn(t, titles)

    def test_merged_across_sources(self):
        k = self.ids["wd-Q1"]                                                  # stable: the Wikidata item first
        self.assertEqual(k["sources"], ["OpenStreetMap", "Wikidata", "Wikipedia (en)"])
        self.assertEqual((k["osm"], k["titleOriginal"], k["titleLang"]), ("node/1", "Καρδαμύλη", "el"))
        self.assertEqual(k["kind"], "settlement")
        self.assertTrue(k["area"])
        # the ancient town of the same Greek name, 60 m away, is another Wikidata item: another place
        anc = [p for p in self.doc["places"] if p["wikidata"] == "Q3"]
        self.assertEqual(len(anc), 1)
        self.assertEqual(anc[0]["kind"], "archaeological_site")
        self.assertEqual(anc[0]["title"], "Kardamyli")                        # its transliterated name, no "(αρχαία πόλη)"

    def test_names_and_texts_in_the_viewers_language(self):
        self.assertIn("Mani Museum", self.by)                                  # a name:en-only OSM feature
        self.assertEqual(self.by["Foneas Beach"]["titleOriginal"], "Παραλία Φονέας")   # by the model
        self.assertEqual(self.by["Kourtsounas Tower"]["titleOriginal"], "Πύργος Κουτσουνά")  # the candidate's own name
        r = self.by["Riglia"]
        self.assertEqual(r["description"], "village in Messenia")
        self.assertEqual(r["wikipedia"], {"lang": "el", "title": "Ρίγκλια", "url": "https://el.wikipedia.org/wiki/Ρίγκλια",
                                          "extract": "Riglia is a village in Messenia.", "machineTranslated": True})
        self.assertFalse(self.ids["wd-Q1"]["wikipedia"]["machineTranslated"])
        ex = self.ids["wd-Q1"]["wikipedia"]["extract"]
        self.assertLessEqual(len(ex), A.EXTRACT_CHARS)
        self.assertTrue(ex.endswith("…"))
        for p in self.doc["places"]:
            self.assertFalse(any("Ͱ" <= c <= "Ͽ" for c in p["title"]), p["title"])

    def test_no_model_means_no_foreign_text(self):
        src = fake_sources()
        src["texts"] = lambda texts, lg: {}
        src["names"] = lambda places, lg: {}
        doc = A.build(SLUG, self.data, "req1", "en", sources=src)
        r = {p["id"]: p for p in doc["places"]}["wd-Q2"]
        self.assertEqual(r["title"], "Rigklia Messinias")   # no model: Wikidata's own English label, as the fallback
        self.assertFalse(r["wikipedia"]["machineTranslated"])
        self.assertIsNone(r["description"])
        self.assertIsNone(r["wikipedia"]["extract"])
        self.assertEqual(r["wikipedia"]["title"], "Ρίγκλια")                    # the link stays

    def test_loose_names_go_to_the_model(self):
        self.assertEqual(self.ids["osm-n6"]["title"], "Agia Sofia")
        src = fake_sources()
        src["names"] = lambda places, lg: {}
        doc = A.build(SLUG, self.data, "req1", "en", sources=src)
        self.assertEqual({p["id"]: p for p in doc["places"]}["osm-n6"]["title"], "Agios Sophia")   # no model: the fallback

    def test_peak_lift_only_from_its_own_point(self):
        tay = self.ids["wd-Q6"]          # the OSM node "Ταΰγετος" (ele 2404) 1.8 km out, ground 100 m: not its summit
        self.assertEqual(tay["dotUpM"], 0.0)

    def test_peaks_beyond_the_corridor(self):
        peak = self.ids["osm-n7"]
        self.assertEqual((peak["kind"], peak["dotUpM"]), ("peak", 17.0))            # 2407 m summit, 2390 m DEM ground
        self.assertGreater(peak["offRouteM"], 8900)
        tay = self.ids["wd-Q6"]
        self.assertEqual((tay["title"], tay["kind"]), ("Taygetus", "peak"))       # the OSM peak node's kind wins
        self.assertTrue(any(n.startswith("peaks and ridges within 15 km: ") and n.endswith(", 1 from Wikidata")
                            for n in self.doc["notes"]), self.doc["notes"])
        self.assertEqual(sum(1 for p in self.doc["places"] if p["title"] == "Foneas Beach"), 1)   # not twice

    def test_kinds_heights_and_importance(self):
        peak = self.ids["wd-Q5"]
        self.assertEqual(peak["kind"], "peak")
        self.assertEqual(peak["dotUpM"], 0.0)            # 1250 m over 100 m ground: not this point's summit, no lift
        self.assertNotIn("area", peak)
        self.assertEqual(self.by["Kourtsounas Tower"]["dotUpM"], 10.0)
        self.assertEqual((self.by["Foneas Beach"]["kind"], self.by["Foneas Beach"].get("area")), ("beach", True))
        self.assertEqual(self.by["Mani Museum"]["kind"], "museum")
        self.assertGreater(self.ids["wd-Q1"]["importance"], self.by["Riglia"]["importance"])
        self.assertGreater(self.by["Kourtsounas Tower"]["importance"], A.KIND_WEIGHT["tower"])   # graded A
        self.assertEqual((self.ids["wd-Q1"]["groundM"], self.ids["wd-Q1"]["groundEllM"]), (100.0, 125.0))
        self.assertAlmostEqual(self.by["Riglia"]["s"], 4000, delta=50)
        self.assertAlmostEqual(self.by["Riglia"]["offRouteM"], 790, delta=15)

    def test_collapse_stacked_labels(self):
        def pl(i, title, x, y, kind="church", imp=0.4, orig=None):
            la, lo = at(x, y)
            return {"id": i, "title": title, "kind": kind, "lat": la, "lon": lo, "importance": imp, "sources": ["OpenStreetMap"],
                    "wikipedia": None, "description": None, **({"titleOriginal": orig} if orig else {})}
        places = [pl("wd-Q10", "Kardamyli", 0, 0, "settlement", 0.8),
                  pl("osm-w1", "Aghios Spyridon", 5000, 0, imp=0.45),
                  pl("osm-n2", "Church of Ayios Spyridon", 5003, 2, imp=0.35),
                  pl("wd-Q3", "Agios Spyridonas Church in Kardamyli", 5010, 10, imp=0.25),
                  pl("osm-n4", "Old Kardamyli", 5020, 5, "monument", 0.3),
                  pl("osm-n5", "Old Kardamyli", 5030, -20, "settlement", 0.12),
                  pl("wd-Q6", "Bust of Theodoros Kolokotronis, Kardamyli", 7000, 0, "monument", 0.3),
                  pl("wd-Q7", "Memorial to the Fallen, Kardamyli", 7010, 5, "monument", 0.3),
                  pl("wd-Q8", "Acropolis of Leuktra", 9000, 0, "archaeological_site", 0.5),
                  pl("wd-Q9", "Athena Sanctuary in acropolis of Leuktra", 9000, 0, "archaeological_site", 0.5),
                  pl("wd-Q13", "Bust of Panagiotis Mourtzinos in Kardamyli", 7020, 8, "monument", 0.3),
                  pl("wd-Q14", "Sanctuary of Athena at Kardamyle", 13000, 0, "archaeological_site", 0.5),
                  pl("wd-Q15", "Temenos of the Daughters of Nereus near Kardamyle", 13000, 0, "archaeological_site", 0.5),
                  pl("wd-Q16", "Temple of Apollo at Kardamyle", 13020, 0, "archaeological_site", 0.5),
                  pl("wd-Q11", "Agios Nikolaos", 11000, 0, "settlement", 0.7),
                  pl("osm-n12", "Agios Nikolaos", 11100, 0, "church", 0.3)]
        places += [pl("osm-w20", "Kalamitsi Beach", 15000, 0, "beach", 0.4), pl("wd-Q21", "Kalamitsi", 15500, 0, "settlement", 0.6),
                   pl("ov-22", "Kalamitsi Beach West Mani", 15020, 10, "beach", 0.3),
                   pl("osm-w23", "Delfinia Beach", 17000, 0, "beach", 0.35), pl("wd-Q24", "Delphinia beach", 17020, 15, "beach", 0.3),
                   pl("osm-w25", "Kalamitsi Bay", 15100, 0, "bay", 0.35),          # another kind: stays
                   pl("osm-w26", "Ritsa Beach", 19000, 0, "beach", 0.35, orig="Παραλία Ριτσά"),
                   pl("ov-27", "Elies Beach", 19100, 60, "beach", 0.3, orig="Παραλία Ελιές")]   # share only "Παραλία"
        places.sort(key=lambda p: -p["importance"])
        out, n = A.collapse(places)
        ids = [p["id"] for p in out]
        self.assertEqual([a["id"] for a in out[ids.index("osm-w20")]["alsoHere"]], ["ov-22"])
        self.assertEqual([a["id"] for a in out[ids.index("osm-w23")]["alsoHere"]], ["wd-Q24"])
        wd_host = {"id": "wd-Q30", "title": "Delphinia beach", "kind": "beach", "lat": 1.0, "lon": 1.0, "importance": 0.5,
                   "sources": ["Wikidata"], "osm": None}
        osm_twin = {"id": "osm-w31", "title": "Delfinia Beach", "kind": "beach", "lat": 1.0001, "lon": 1.0, "importance": 0.3,
                    "sources": ["OpenStreetMap"], "osm": "way/31", "s": 77.0}
        [h], _ = A.collapse([wd_host, osm_twin])
        self.assertEqual((h["id"], h["osm"], h["lat"], h["s"]), ("wd-Q30", "way/31", 1.0001, 77.0))   # OSM's geometry
        self.assertIn("osm-w25", ids)
        self.assertIn("ov-27", ids)
        self.assertTrue(A.same_word("delphinia", "delfinia"))
        self.assertFalse(A.same_word("delfinia", "kalamitsi"))
        n -= 2
        self.assertEqual(n, 5)
        self.assertIn("wd-Q13", ids)                        # busts side by side share only "bust": two labels
        self.assertEqual([a["id"] for a in out[ids.index("wd-Q14")]["alsoHere"]], ["wd-Q15"])   # the very same point
        self.assertIn("wd-Q16", ids)                        # 20 m off, sharing only the town and kind words
        self.assertEqual([a["id"] for a in out[ids.index("osm-w1")]["alsoHere"]], ["osm-n2", "wd-Q3"])   # one church, three entries
        self.assertEqual([a["id"] for a in out[ids.index("osm-n4")]["alsoHere"]], ["osm-n5"])
        self.assertNotIn("osm-n5", ids)                     # Old Kardamyli twice, 28 m apart
        self.assertIn("wd-Q6", ids)
        self.assertIn("wd-Q7", ids)                         # sharing only the town's name: two labels
        self.assertEqual([a["id"] for a in out[ids.index("wd-Q8")]["alsoHere"]], ["wd-Q9"])
        self.assertIn("osm-n12", ids)                       # a village and its church of the same name stay two

    def test_overture(self):
        ids = {p["id"]: p for p in self.doc["places"]}
        foneas = [p for p in self.doc["places"] if p["title"] == "Foneas Beach"]
        self.assertEqual(len(foneas), 1)                                       # four Overture copies folded in
        self.assertEqual(len(foneas[0]["alsoHere"]), 4)
        self.assertIn("Overture (Meta)", foneas[0]["sources"])
        mosque = self.by["Mosque of nowhere"]                                  # Overture only, by kind only
        self.assertEqual((mosque["sources"], mosque["importance"]), (["Overture (Meta)"], A.KIND_WEIGHT["church"]))
        ch = [p for p in self.doc["places"] if p.get("titleOriginal") == "Ιερός Ναός Μεταμορφώσεως του Σωτήρος"][0]
        self.assertEqual((ch["kind"], ch["website"]), ("church", "https://x.example/"))
        titles = " ".join(p["title"] for p in self.doc["places"])
        for gone in ("Finikes", "Βίλα", "Δωμάτια", "taverna", "Low confidence", "Far museum", "Zervas"):
            self.assertNotIn(gone, titles)
        self.assertEqual(self.by["Mosque of nowhere"]["kindLabel"], "place of worship")
        self.assertTrue(any(n.startswith("Overture places") and n.endswith(": 7") for n in self.doc["notes"]), self.doc["notes"])

    def test_overture_cleanups(self):
        self.assertTrue(A.same_word("eleiti", "eliti"))
        self.assertEqual(A.doubled_name("Kardamyli Mani - Kardamyli Mani", "Καρδαμύλη Μάνη - Kardamyli Mani"), "Kardamyli Mani")
        self.assertIsNone(A.doubled_name("Western Mani-Platsa Open Theatre"))
        self.assertIsNone(A.doubled_name("Stoupa - Kalogria"))

        def pl(i, title, x, y, kind, imp, orig=None, sources=("OpenStreetMap",)):
            la, lo = at(x, y)
            return {"id": i, "title": title, "kind": kind, "lat": la, "lon": lo, "importance": imp, "sources": list(sources),
                    "wikipedia": None, "description": None, **({"titleOriginal": orig} if orig else {})}
        places = [pl("wd-Q1", "Kardamyli", 0, 0, "settlement", 0.8, "Καρδαμύλη"),
                  pl("ov-2", "Kardamyli Mani - Kardamyli Mani", 10, 0, "historic", 0.3, "Καρδαμύλη Μάνη - Kardamyli Mani",
                     ("Overture (Meta)",)),
                  pl("ov-3", "Nowhere - Nowhere", 5000, 0, "historic", 0.3, sources=("Overture (Meta)",)),
                  pl("osm-n4", "Old Kardamyli", 300, 300, "monument", 0.3),
                  pl("ov-5", "Kardamyli Old Town", 300, -580, "historic", 0.3, "Καρδαμυλη Παλιά Πόλη", ("Overture (Meta)",))]
        out, folded, dropped = A.junk_doubles(places)
        self.assertEqual((folded, dropped), (1, 1))
        self.assertEqual(out[0]["alsoHere"][0]["id"], "ov-2")
        out, n = A.collapse(out)
        self.assertEqual([a["id"] for a in out[[p["id"] for p in out].index("osm-n4")]["alsoHere"]], ["ov-5"])

    def test_overture_only_beaches_stay(self):
        # Kaminia has no OSM beach near it: it stays, by kind only, and worker2's coastline rule decides whether it is
        # labelled; Foneas's copies folded into OSM's Παραλία Φονέας (within 500 m)
        kam = self.by["Kaminia beach"]
        self.assertEqual((kam["kind"], kam["sources"], kam.get("area")), ("beach", ["Overture (Meta)"], True))
        self.assertEqual(kam["importance"], A.KIND_WEIGHT["beach"])
        self.assertFalse(any("left out" in n and "beach" in n for n in self.doc["notes"]), self.doc["notes"])
        self.assertEqual(sum(1 for p in self.doc["places"] if "Foneas" in p["title"]), 1)

    def test_overture_missing_never_fails(self):
        src = fake_sources()

        def gone(rail, w):
            raise LookupError("no Overture places index under E:/gev-data/overture-cache")
        src["overture"] = gone
        doc = A.build(SLUG, self.data, "req1", "en", sources=src)
        self.assertIn("Overture skipped: no Overture places index under E:/gev-data/overture-cache", doc["notes"])
        self.assertGreater(len(doc["places"]), 5)

    def test_overture_kinds_and_lodging(self):
        self.assertEqual(A.overture_kind("christian_place_of_worship"), ("church", "church"))
        self.assertEqual(A.overture_kind("buddhist_place_of_worship"), ("church", "place of worship"))
        self.assertIsNone(A.overture_kind("hotel"))
        for n in ("Finikes Apartments", "Kannas Mani Luxury Suites", "Villa Anna", "Studios Eleni", "Rooms Maria",
                  "Βίλλα Ελένη", "Διαμερίσματα Νίκος", "Ενοικιαζόμενα Δωμάτια"):
            self.assertIsNotNone(A.LODGING_NAME.search(n), n)
        for n in ("Mourtzinos Tower", "Kaminia beach", "Μουσείο Μάνης"):
            self.assertIsNone(A.LODGING_NAME.search(n), n)

    def test_helpers(self):
        self.assertEqual(A.without_kind("Agia Sofia Village", "village"), "Agia Sofia")
        self.assertEqual(A.without_kind("Kardamyli Ancient City", "ancient city"), "Kardamyli")
        self.assertEqual(A.without_kind("Meropi Island", "islet"), "Meropi Island")
        self.assertEqual(A.without_kind("Village", "village"), "Village")
        self.assertEqual(A.without_kind("Foneas Beach", "beach"), "Foneas Beach")
        self.assertEqual(A.without_kind("Pyrgos Petrea Historic Site", "historic site"), "Pyrgos Petrea")
        self.assertEqual(A.without_kind("Metamorfosi tou Sotiros Church Building", "church building"), "Metamorfosi tou Sotiros")
        self.assertEqual(A.without_kind("Agia Triada Church", "church"), "Agia Triada Church")
        self.assertTrue(A.loose_transliteration("Agios Sophia", "Αγία Σοφία"))
        self.assertTrue(A.loose_transliteration("Aghia Sofia", "Αγία Σοφία"))
        self.assertFalse(A.loose_transliteration("Agia Sofia", "Αγία Σοφία"))         # exact
        self.assertFalse(A.loose_transliteration("Kalyves", "Καλύβες"))
        self.assertFalse(A.loose_transliteration("Meropi Island", "Μερόπη Δυτικής Μάνης Μεσσηνίας"))
        self.assertFalse(A.loose_transliteration("Saint Sophia Church", "Αγία Σοφία"))
        self.assertFalse(A.loose_transliteration("Stoupa", "Stoupa"))
        self.assertEqual(A.plain_title("Kalyves, Messinia", "Καλύβες"), "Kalyves")
        self.assertEqual(A.plain_title("Memorial to the Fallen, Kardamyli", "Μνημείο Πεσόντων, Καρδαμύλη"),
                         "Memorial to the Fallen, Kardamyli")
        self.assertEqual(A.plain_title("Leuctra (Laconia)", "Λεύκτρον (Λακωνία)"), "Leuctra")
        self.assertEqual(A.osm_kind({"natural": "peak"}), ("peak", "peak"))
        self.assertEqual(A.osm_kind({"place": "hamlet"}), ("settlement", "hamlet"))
        self.assertEqual(A.osm_kind({"amenity": "place_of_worship"}), ("church", "church"))
        self.assertEqual(A.wd_kind(["Temple of Kassandra/Alexandra in Leuktra"])[0], "archaeological_site")
        self.assertEqual(A.wd_kind(["Bust of Nikos Kazantzakis, Stoupa"])[0], "monument")
        self.assertEqual(A.wd_kind(["Western Mani Town Hall"])[0], "historic")
        self.assertIsNotNone(__import__("re").search(A.ADMIN_RX, "Δήμος Λεύκτρου"))
        self.assertIsNone(__import__("re").search(A.ADMIN_RX, "Λεύκτρο"))
        self.assertIn('nwr["natural"', A.osm_query("1,2,3,4"))
        self.assertIn('[~"^(name|name:en|int_name)$"~"."]', A.osm_query("1,2,3,4"))
        self.assertEqual(A.rid_for(SLUG, self.data), "req1")


if __name__ == "__main__":
    unittest.main()
