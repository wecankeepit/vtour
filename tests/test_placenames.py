"""Place names in the viewer's language (engine/placenames.py, tourstops' sources and dedupe, graderank's name in
the "what" call, the request's lang, the stop videos' titles, the manifest fields, tourd --relang). No network.

    .venv\\Scripts\\python -m unittest tests.test_placenames -v
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import decisionrank as D  # noqa: E402
from engine import graderank as G  # noqa: E402
from engine import net as N  # noqa: E402
from engine import placenames as P  # noqa: E402
from engine import relang as RL  # noqa: E402
from engine import stopvideos as SV  # noqa: E402
from engine import tourd as T  # noqa: E402
from engine import tourstops as S  # noqa: E402

MOURTZINOS = "Πύργος Μούρτζινου"
FERMOR = "Οικία Patrick Leigh Fermor Μουσείο Μπενάκη"
FOLKLORE = "Λαογραφική Συλλογή Μάνης"


def osm(i, title, tags=None, lat=36.8912, lon=22.2347, blurb=""):
    return {"id": f"osm-n{i}", "title": title, "lat": lat, "lon": lon, "s": 100.0, "offRouteM": 5.0,
            "source": "OpenStreetMap", "sourceUrl": f"https://www.openstreetmap.org/node/{i}", "text": "",
            "description": "", "kind": "castle", "blurb": blurb, "tags": {"name": title, **(tags or {})}}


def wp(i, title, lat=36.8912, lon=22.2347, wikidata=None):
    return {"id": f"wp-{i}", "title": title, "lat": lat, "lon": lon, "s": 100.0, "offRouteM": 5.0,
            "source": "Wikipedia", "sourceUrl": f"https://en.wikipedia.org/wiki/{title.replace(' ', '_')}",
            "text": f"{title} is a tower.", "description": "", "kind": None, "tags": {}, "wikidata": wikidata}


class Caches(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = [mock.patch.object(N, "SHARED_CACHE", Path(self.tmp.name) / "shared"),
                  mock.patch.object(N, "DATA", Path(self.tmp.name) / "data"),
                  mock.patch.object(G, "CACHE", Path(self.tmp.name) / "grades")]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in self.p:
            p.stop()
        self.tmp.cleanup()


# --- placenames ---------------------------------------------------------------------------------------------

class Names(unittest.TestCase):
    def test_scripts_and_need(self):
        self.assertTrue(P.needs_translation(MOURTZINOS, "en"))
        self.assertFalse(P.needs_translation("Leuktron Castle", "en"))
        self.assertFalse(P.needs_translation(MOURTZINOS, "el"))
        self.assertTrue(P.needs_translation("Leuktron Castle", "el"))
        self.assertEqual(P.guess_lang(MOURTZINOS), "el")
        self.assertEqual(P.norm_lang("en-US"), "en")
        self.assertEqual(P.norm_lang(None), "en")

    def test_transliteration_and_fallback(self):
        self.assertEqual(P.transliterate(MOURTZINOS), "Pyrgos Mourtzinou")
        self.assertEqual(P.fallback_name(MOURTZINOS), "Mourtzinou Tower")
        self.assertEqual(P.fallback_name(FOLKLORE), "Manis Folklore Collection")
        self.assertEqual(P.fallback_name(FERMOR), "Patrick Leigh Fermor Benaki House Museum")
        self.assertEqual(P.fallback_name("Красная площадь"), "Krasnaya Square")
        for n in (MOURTZINOS, FOLKLORE, FERMOR):
            self.assertTrue(P.check_name(P.fallback_name(n), n, "en"), n)

    def test_the_checks(self):
        self.assertTrue(P.check_name("Mourtzinos Tower", MOURTZINOS, "en"))
        self.assertFalse(P.check_name("", MOURTZINOS, "en"))                         # empty
        self.assertFalse(P.check_name("Πύργος Mourtzinos", MOURTZINOS, "en"))         # not in the target script
        self.assertTrue(P.check_name("Patrick Leigh Fermor House, Benaki Museum", FERMOR, "en"))
        self.assertFalse(P.check_name("Benaki House", FERMOR, "en"))                  # a Latin proper noun dropped
        self.assertTrue(P.check_name("Πύργος Μούρτζινου", "Mourtzinos Tower", "el"))

    def test_osm_tags_in_order(self):
        self.assertEqual(P.from_tags({"name": MOURTZINOS, "name:en": "Mourtzinos Tower", "int_name": "Mourtzinou"}, "en"),
                         "Mourtzinos Tower")
        self.assertEqual(P.from_tags({"name": MOURTZINOS, "int_name": "Mourtzinou Tower"}, "en"), "Mourtzinou Tower")
        self.assertIsNone(P.from_tags({"name": MOURTZINOS, "int_name": "Πύργος"}, "en"))  # not in the viewer's script
        self.assertIsNone(P.from_tags({"name": MOURTZINOS}, "en"))

    def test_same_across_scripts(self):
        self.assertTrue(P.same_across_scripts(MOURTZINOS, "Mourtzinos"))
        self.assertTrue(P.same_across_scripts(MOURTZINOS, "Mourtzinos Tower"))
        self.assertFalse(P.same_across_scripts(MOURTZINOS, "Leuktron Castle"))
        self.assertFalse(P.same_across_scripts(FOLKLORE, MOURTZINOS))


# --- the sources, in order, and dedupe ---------------------------------------------------------------------------

class Sources(Caches):
    def test_osm_name_lang_first(self):
        c = osm(1, MOURTZINOS, {"name:en": "Mourtzinos Tower", "int_name": "Pyrgos"}, blurb=f"{MOURTZINOS} is a castle.")
        c["_wdLabel"] = "Mourtzinos Castle"
        S.localize_sources([c], "en")
        self.assertEqual((c["title"], c["titleOriginal"], c["titleLang"]), ("Mourtzinos Tower", MOURTZINOS, "el"))
        self.assertEqual(c["blurb"], "Mourtzinos Tower is a castle.")

    def test_int_name_then_wikidata(self):
        c = osm(1, MOURTZINOS, {"int_name": "Mourtzinou Tower"})
        S.localize_sources([c], "en")
        self.assertEqual(c["title"], "Mourtzinou Tower")
        c = osm(2, MOURTZINOS)
        c["_wdLabel"] = "Mourtzinos Castle"
        S.localize_sources([c], "en")
        self.assertEqual(c["title"], "Mourtzinos Castle")

    def test_wikidata_label_in_the_viewers_language(self):
        c = osm(1, MOURTZINOS, {"wikidata": "Q1"})
        c["wikidata"] = "Q1"

        def gj(kind, url, params, **kw):
            assert params["languages"] == "en"
            return {"entities": {"Q1": {"claims": {"P31": []}, "labels": {"en": {"value": "Mourtzinos Tower"}},
                                        "descriptions": {}}}}
        with mock.patch.object(S, "_get_json", side_effect=gj):
            S.wikidata_kinds([c], "en")
        self.assertEqual(c["_wdLabel"], "Mourtzinos Tower")

    def test_wikipedia_langlinks_title_and_blurb(self):
        c = osm(1, MOURTZINOS, {"wikipedia": f"el:{MOURTZINOS}"})
        asked = []

        def gj(kind, url, params, **kw):
            asked.append((url, params.get("prop")))
            if params.get("prop") == "langlinks":
                return {"query": {"pages": [{"title": MOURTZINOS, "langlinks": [{"lang": "en", "title": "Mourtzinos Tower"}]}]}}
            return {"query": {"pages": [{"title": "Mourtzinos Tower", "extract": "Mourtzinos Tower is a tower house in "
                                         "Kardamyli. It was built in 1807. More."}]}}
        with mock.patch.object(S, "_get_json", side_effect=gj):
            S.localize_sources([c], "en")
        self.assertEqual(c["title"], "Mourtzinos Tower")
        self.assertIn("tower house in Kardamyli", c["blurb"])
        self.assertEqual(asked[0], ("https://el.wikipedia.org/w/api.php", "langlinks"))
        self.assertEqual(asked[1], ("https://en.wikipedia.org/w/api.php", "extracts"))

    def test_no_source_left_for_finish(self):
        c = osm(1, FOLKLORE, blurb=f"{FOLKLORE} is a museum.")
        S.localize_sources([c], "en")
        self.assertEqual(c["title"], FOLKLORE)
        self.assertEqual(S.localize_final([c], "en"), 1)
        self.assertEqual((c["title"], c["titleOriginal"], c["_nameBy"]), ("Manis Folklore Collection", FOLKLORE, "transliteration"))
        self.assertEqual(c["blurb"], "Manis Folklore Collection is a museum.")

    def test_final_takes_a_checked_model_name(self):
        c = osm(1, FOLKLORE)
        c["_grade"] = {"name": "Mani Folklore Collection", "what": f"{FOLKLORE} shows local life."}
        S.localize_final([c], "en")
        self.assertEqual((c["title"], c["_nameBy"]), ("Mani Folklore Collection", "model"))
        self.assertEqual(c["_grade"]["what"], "Mani Folklore Collection shows local life.")
        for bad in ("", "Λαογραφική Collection"):
            c = osm(1, FOLKLORE)
            c["_grade"] = {"name": bad}
            S.localize_final([c], "en")
            self.assertEqual((c["title"], c["_nameBy"]), ("Manis Folklore Collection", "transliteration"))
        c = osm(2, FERMOR)
        c["_modelName"] = "Benaki House"   # dropped "Patrick Leigh Fermor": refused
        S.localize_final([c], "en")
        self.assertEqual(c["title"], "Patrick Leigh Fermor Benaki House Museum")

    def test_english_viewer_english_names_untouched(self):
        c = wp(1, "Leuktron Castle")
        self.assertEqual(S.localize_sources([c], "en"), "")
        self.assertEqual(S.localize_final([c], "en"), 0)
        self.assertNotIn("titleOriginal", c)


class Build(Caches):
    def test_candidate_rows_carry_the_original(self):
        from tests.test_tourd import KEYWORD, ROUTE

        def src(route, width):
            lat, lon = ROUTE[len(ROUTE) // 2]
            return [osm(1, MOURTZINOS, {"name:en": "Mourtzinos Tower"}, lat=lat, lon=lon, blurb="A castle from 1807."),
                    osm(2, FOLKLORE, lat=lat + 300 / 111195.0, lon=lon, blurb=f"{FOLKLORE} is a museum."),
                    {**wp(3, "Mourtzinos", lat=lat + 16 / 111195.0, lon=lon), "text": "Mourtzinos tower house."}], "greek"
        res = S.build(ROUTE, "walk", "", 3, sources=[("greek", src)], ranker=KEYWORD, lang="en")
        rows = {r["title"]: r for r in res["candidates"]}
        self.assertEqual(len(res["candidates"]), 2, rows.keys())        # the Greek and the Latin Mourtzinos merged
        m = rows.get("Mourtzinos Tower") or rows.get("Mourtzinos")
        self.assertEqual(m["alsoIn"][0]["source"], "OpenStreetMap")
        f = rows["Manis Folklore Collection"]
        self.assertEqual((f["titleOriginal"], f["titleLang"], f["blurb"]),
                         (FOLKLORE, "el", "Manis Folklore Collection is a museum."))
        self.assertIn("names put in English", res["note"])


class AcrossScripts(unittest.TestCase):
    def test_greek_and_latin_16_m_apart_merge(self):
        a = osm(1, MOURTZINOS, {"name:en": "Mourtzinos Tower"})
        S.localize_sources([a], "en")
        b = wp(2, "Mourtzinos", lat=36.8912 + 16 / 111195.0)
        kept = S.dedupe([a, b])
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["source"], "Wikipedia")
        self.assertEqual(kept[0]["alsoIn"][0]["source"], "OpenStreetMap")

    def test_original_only_still_merges(self):
        a = osm(1, MOURTZINOS)  # no other name: the transliteration is compared
        b = wp(2, "Mourtzinos", lat=36.8912 + 16 / 111195.0)
        self.assertEqual(len(S.dedupe([a, b])), 1)

    def test_far_or_different_stay_apart(self):
        a = osm(1, MOURTZINOS)
        self.assertEqual(len(S.dedupe([a, wp(2, "Mourtzinos", lat=36.8912 + 200 / 111195.0)])), 2)
        self.assertEqual(len(S.dedupe([osm(1, MOURTZINOS), wp(3, "Leuktron Castle")])), 2)
        self.assertEqual(len(S.dedupe([osm(1, MOURTZINOS), osm(4, FOLKLORE, lon=22.23471)])), 2)


# --- the grader's name, in the call that writes the "what" -------------------------------------------------------

class FakeApi:
    model = "gemini-3.5-flash-lite"

    def __init__(self, name="Mani Folklore Collection"):
        self.name, self.prompts = name, []

    def ask(self, prompt, schema=None, max_out=0):
        self.prompts.append((prompt, schema))
        named = schema is not None and "name" in schema["properties"]
        return json.dumps({"what": "Mani Folklore Collection is a museum of local life.",
                           **({"name": self.name} if named else {})}), 500, 50


class GraderName(Caches):
    def whats(self, c, api):
        spend = G.Spend(D.DayLedger(Path(self.tmp.name) / "ledger.json"), model=api.model)
        text = (f"{FOLKLORE} is a museum of local life in Mani.", "tags")
        return G.whats([c], [text], "history", api, spend, G.Store())

    def test_name_asked_checked_and_kept(self):
        c = {**osm(1, FOLKLORE), "_lang": "en"}
        api = FakeApi()
        got, st = self.whats(c, api)
        self.assertEqual(c["_modelName"], "Mani Folklore Collection")
        self.assertIn("name", api.prompts[0][1]["properties"])
        self.assertIn("Mourtzinos Tower", api.prompts[0][0])
        # "Mani" is not in the Greek text, but in its transliteration: the summary is kept
        self.assertEqual(got[c["id"]], "Mani Folklore Collection is a museum of local life.")
        api2 = FakeApi()
        c2 = {**osm(1, FOLKLORE), "_lang": "en"}
        self.whats(c2, api2)            # cached with its name: no second call
        self.assertEqual(api2.prompts, [])
        self.assertEqual(c2["_modelName"], "Mani Folklore Collection")

    def test_bad_name_refused(self):
        c = {**osm(1, FOLKLORE), "_lang": "en"}
        got, st = self.whats(c, FakeApi(name="Λαογραφική"))
        self.assertNotIn("_modelName", c)
        self.assertEqual(st["badName"], 1)

    def test_english_name_no_name_asked_same_cache_key(self):
        c = {**wp(1, "Leuktron Castle"), "_lang": "en"}
        api = FakeApi()
        self.whats(c, api)
        self.assertNotIn("name", api.prompts[0][1]["properties"])
        self.assertNotIn("Write in", api.prompts[0][0])
        text = (f"{FOLKLORE} is a museum of local life in Mani.", "tags")
        self.assertIsNotNone(G.Store().get(G._key("what", G.WHAT_VERSION, api.model, "history", G.text_hash(text[0]))))

    def test_other_language_asks_in_it(self):
        c = {**wp(1, "Leuktron Castle"), "_lang": "el"}
        api = FakeApi(name="Κάστρο Λεύκτρου")
        self.whats(c, api)
        self.assertIn("Write in Greek.", api.prompts[0][0])
        self.assertEqual(c["_modelName"], "Κάστρο Λεύκτρου")
        self.assertIn("Write every rationale and summary in Greek", G.grade_prompt("history", ["C001"], "", "el"))
        self.assertFalse(G.grade_prompt("history", ["C001"], "", "en").startswith("Write every"))


# --- the request, the narration, the manifest ------------------------------------------------------------------

class Request(unittest.TestCase):
    base = {"mode": "walk", "from": {"text": "A", "lat": 36.9, "lon": 22.2}, "to": {"text": "B", "lat": 36.8, "lon": 22.3}}

    def test_lang_default_and_checks(self):
        self.assertEqual(T.clean(dict(self.base))["lang"], "en")
        self.assertEqual(T.clean({**self.base, "lang": "el"})["lang"], "el")
        self.assertEqual(T.clean({**self.base, "lang": "en-GB"})["lang"], "en-GB")
        for bad in (3, "english please", "e"):
            with self.assertRaises(T.BadRequest):
                T.clean({**self.base, "lang": bad})

    def test_tour_title_in_the_viewers_script(self):
        self.assertEqual(T.tour_title("Καρδαμύλη, Greece", "Θαλάμες, Greece", lang="en"), "Kardamyli to Thalames")
        self.assertEqual(T.tour_title("Καρδαμύλη, Greece", "Θαλάμες, Greece", lang="el"), "Καρδαμύλη to Θαλάμες")

    def test_narration_speaks_the_translated_name(self):
        from engine import audio
        spoken = []
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "x.wav"
            audio.write_wav(wav, __import__("numpy").zeros(audio.SR, "float32")) if hasattr(audio, "write_wav") else None
            with mock.patch.object(audio, "WINDOWS", True), mock.patch.object(audio, "tts", side_effect=lambda text, voice=None: spoken.append((text, voice)) or wav), \
                    mock.patch.object(audio, "read_wav", return_value=[0.0] * audio.SR), \
                    mock.patch.object(T.shutil, "copyfile"):
                out = T.narrate([{"id": "a", "title": "Mourtzinos Tower", "titleOriginal": MOURTZINOS,
                                  "blurb": "A castle from 1807."}], Path(tmp) / "n", "en")
        self.assertEqual(spoken, [("Mourtzinos Tower. A castle from 1807.", audio.VOICE)])
        self.assertEqual((out[0]["lang"], out[0]["voice"]), ("en", audio.VOICE))

    def test_voice_for(self):
        from engine import audio
        with mock.patch.object(audio, "WINDOWS", True), mock.patch.object(audio, "_VOICES", [("Microsoft Zira Desktop", "en-US"), ("Microsoft Stefanos", "el-GR")]):
            self.assertEqual(audio.voice_for("el"), ("Microsoft Stefanos", True))
            self.assertEqual(audio.voice_for("de"), (audio.VOICE, False))
            self.assertEqual(audio.voice_for("en-GB"), (audio.VOICE, True))


# --- stop videos ---------------------------------------------------------------------------------------------

class Videos(unittest.TestCase):
    stop = {"id": "osm-n1", "title": "Mourtzinos Tower", "titleOriginal": MOURTZINOS, "lat": 36.89, "lon": 22.23,
            "sourceUrl": "https://www.openstreetmap.org/node/1"}

    def test_queries_use_both_names(self):
        qs = SV.queries(self.stop, "Kardamyli")
        self.assertEqual(qs[:2], ["Mourtzinos Tower Kardamyli", f"{MOURTZINOS} Kardamyli"])
        self.assertEqual(SV.queries({"title": "Leuktron Castle"}, "Kardamyli"),
                         ["Leuktron Castle Kardamyli", "Leuktron Castle history tour"])

    def test_judge_asks_title_and_language(self):
        p = SV.judge_prompt(self.stop, "Kardamyli", "Πύργος Μούρτζινου ξενάγηση", "en")
        self.assertIn(f"Mourtzinos Tower ({MOURTZINOS})", p)
        self.assertIn("titleTranslated", p)
        self.assertIn("spokenLang", p)
        self.assertIn("titleTranslated", SV.JUDGE_SCHEMA["properties"])
        self.assertNotIn("titleTranslated", SV.JUDGE_SCHEMA["required"])

    def test_video_title(self):
        t = "Πύργος Μούρτζινου ξενάγηση"
        self.assertEqual(SV.video_title(t, {"titleTranslated": "Mourtzinos Tower tour"}), ("Mourtzinos Tower tour", t))
        self.assertEqual(SV.video_title(t, {"titleTranslated": "Πύργος tour"}), ("Pyrgos Mourtzinou xenagisi", t))
        self.assertEqual(SV.video_title(t, None), ("Pyrgos Mourtzinou xenagisi", t))
        self.assertEqual(SV.video_title("Leuktron castle walk", None), ("Leuktron castle walk", None))

    def test_manifest_keeps_original_and_language(self):
        v = SV.clean_video({"id": "abcdefghijk", "title": "Mourtzinos Tower tour", "titleOriginal": "Πύργος", "lang": "el"}, 1)
        self.assertEqual((v["title"], v["titleOriginal"], v["lang"]), ("Mourtzinos Tower tour", "Πύργος", "el"))
        self.assertNotIn("titleOriginal", SV.clean_video({"id": "abcdefghijk", "title": "x"}, 1))

    def test_cache_kept_across_a_retitle(self):
        a = SV.stop_cache_path(Path("d"), {"id": "osm-n1", "title": MOURTZINOS, "lat": 1, "lon": 2})
        b = SV.stop_cache_path(Path("d"), {"id": "osm-n1", "title": "Mourtzinos Tower", "titleOriginal": MOURTZINOS, "lat": 1, "lon": 2})
        self.assertEqual(a, b)

    def test_manifest_match_by_original(self):
        doc = {"stops": [{"stopId": "other", "title": MOURTZINOS, "videos": [{"id": "abcdefghijk", "title": "x"}],
                          "videoDefault": 0}]}
        self.assertEqual(len(SV.manifest_fields(doc, {"title": "Mourtzinos Tower", "titleOriginal": MOURTZINOS}, 0)["videos"]), 1)


class Manifest(unittest.TestCase):
    def test_rail_stage_and_manifest_fields(self):
        src = Path(T.__file__).read_text(encoding="utf-8")
        self.assertIn('"titleOriginal": s["titleOriginal"], "titleLang": s.get("titleLang")', src)  # rail_stage keeps them
        from engine import webexport as W
        self.assertIn('"titleOriginal": st["titleOriginal"], "titleLang": st.get("titleLang")',
                      Path(W.__file__).read_text(encoding="utf-8"))


# --- tourd --relang -----------------------------------------------------------------------------------------------

def tour_files(tmp: Path, slug: str):
    w, shared = tmp / "work" / "req1", tmp / "shared"
    stops = [{"id": "osm-n8954902794", "title": MOURTZINOS, "blurb": "A castle from 1807.", "kind": "castle", "s": 580.0,
              "sourceUrl": "https://www.openstreetmap.org/node/8954902794"},
             {"id": "wp-1", "title": "Leuktron Castle", "blurb": "A castle.", "kind": "castle", "s": 900.0, "sourceUrl": "https://en.wikipedia.org/wiki/Leuktron"},
             {"id": "osm-n9484124075", "title": FOLKLORE, "blurb": f"{FOLKLORE} is a museum.", "kind": "museum", "s": 1200.0,
              "sourceUrl": "https://www.openstreetmap.org/node/9484124075"}]
    rail_stops = [{"id": s["id"], "title": s["title"], "caption": s["blurb"], "spoken": {"text": f"{s['title']}. {s['blurb']}"},
                   "s": s["s"]} for s in stops]
    vids = [{"provider": "youtube", "id": "NA7lQFkkhAg", "url": "https://www.youtube.com/watch?v=NA7lQFkkhAg",
             "title": "Πύργος Μούρτζινου ξενάγηση", "why": "A walk through Mourtzinos Tower."}]
    man_stops = [{"i": i, "title": s["title"], "caption": s["blurb"], "narration": f"narration/{i}.m4a", "narrationS": 5.0,
                  "videos": vids if i == 0 else []} for i, s in enumerate(stops)]
    files = {w / "stops.json": stops, w / "rail.json": {"stops": rail_stops, "provenance": {"seeds": [
                 {"name": MOURTZINOS, "role": "stop"}]}},
             shared / "rails" / f"{slug}.json": {"stops": rail_stops},
             shared / "data" / "web" / slug / "manifest.json": {"title": "Kardamyli to Thalames", "stops": man_stops},
             shared / "data" / "videos" / f"{slug}.json": {"stops": [{"stopId": "osm-n8954902794", "title": MOURTZINOS, "videos": vids}]}}
    for f, v in files.items():
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(v, ensure_ascii=False, indent=1 if f.name == "manifest.json" else None), encoding="utf-8")
    return files, shared


class Relang(Caches):
    def tags(self, kind, i):
        return {8954902794: {"name": MOURTZINOS, "name:en": "Mourtzinos Tower"}}.get(i, {"name": FOLKLORE})

    def test_plan_in_order(self):
        stops = [{"id": "osm-n8954902794", "title": MOURTZINOS}, {"id": "osm-n9484124075", "title": FOLKLORE},
                 {"id": "osm-n5", "title": FERMOR}, {"id": "wp-1", "title": "Leuktron Castle"}]
        asked = []

        def model(places, vids, lang):
            asked.append(([p["title"] for p in places], [v["id"] for v in vids]))
            return {"osm-n9484124075": "Mani Folklore Collection", "osm-n5": "Benaki House"}, {"v1": "Tower tour"}, {"calls": 1}
        p = RL.plan(stops, {"stops": [{"videos": [{"id": "v1", "title": "Πύργος ξενάγηση"}, {"id": "v2", "title": "Tower"}]}]},
                    "en", self.tags, model)
        self.assertEqual(asked, [([FOLKLORE, FERMOR], ["v1"])])        # one call; the OSM name:en needed none
        by = {k: (e["title"], e["by"]) for k, e in p["stops"].items()}
        self.assertEqual(by[MOURTZINOS], ("Mourtzinos Tower", "OSM name:en"))
        self.assertEqual(by[FOLKLORE], ("Mani Folklore Collection", "model"))
        self.assertEqual(by[FERMOR][1], "model")                         # the fake bypasses model_names' check
        self.assertNotIn("Leuktron Castle", p["stops"])
        self.assertEqual(p["videos"]["v1"]["title"], "Tower tour")

    def test_model_names_checks(self):
        class Api:
            model = "gemini-3.5-flash-lite"

            def ask(self, prompt, schema=None, max_out=0):
                return json.dumps({"places": [{"id": "a", "name": "Mani Folklore Collection"}, {"id": "b", "name": "Benaki House"}],
                                   "videos": [{"id": "v1", "title": "Mourtzinos Tower tour"}, {"id": "v2", "title": "Πύργος"}]}), 300, 40
        spend = G.Spend(D.DayLedger(Path(self.tmp.name) / "ledger.json"), model=Api.model)
        names, titles, info = RL.model_names([{"id": "a", "title": FOLKLORE}, {"id": "b", "title": FERMOR}],
                                             [{"id": "v1", "title": "x"}, {"id": "v2", "title": "y"}], "en", Api(), spend)
        self.assertEqual(names, {"a": "Mani Folklore Collection"})
        self.assertEqual(titles, {"v1": "Mourtzinos Tower tour"})
        self.assertEqual(info["badNames"], ["b"])
        self.assertGreater(spend.ledger.used(), 0)

    def test_runner_relang_end_to_end(self):
        from tests.test_tourd import FakeFirestore, new_request, runner
        with tempfile.TemporaryDirectory() as tmp:
            slug = "kardamyli-to-thalames-req1"
            fs = FakeFirestore()
            new_request(fs, status="done", result={"slug": slug, "title": "Kardamyli to Thalames"},
                        candidates=[{"id": "osm-n9484124075", "title": FOLKLORE, "blurb": f"{FOLKLORE} is a museum."}])
            files, shared = tour_files(Path(tmp), slug)
            ups, enc, spoken = [], [], []

            def narr(stops, d):
                spoken.extend(f"{s['title']}. {s['blurb']}" for s in stops)
                return [{"stopId": s["id"], "text": s["title"], "wav": f"{k}.wav", "seconds": 4.25} for k, s in enumerate(stops)]
            r = runner(fs, tmp, shared=shared, upload_fn=lambda sl: ups.append(sl) or {"rc": 0}, narr_fn=narr)
            dry = r.relang("req1", "en", dry_run=True, tags_fn=self.tags)
            self.assertEqual([n["after"] for n in dry["names"]], ["Mourtzinos Tower", "Manis Folklore Collection"])
            self.assertEqual(ups, [])
            self.assertIn(MOURTZINOS, (shared / "data" / "web" / slug / "manifest.json").read_text(encoding="utf-8").split('"title"')[2])
            out = r.relang("req1", "en", tags_fn=self.tags, encode_fn=lambda wav, dst: enc.append((str(wav), dst.name)),
                           model_fn=lambda pl, vi, lg: ({"osm-n9484124075": "Mani Folklore Collection"},
                                                        {"NA7lQFkkhAg": "Mourtzinos Tower tour"}, {"calls": 1, "usd": 0.0001}))
            self.assertEqual([(n["before"], n["after"]) for n in out["names"]],
                             [(MOURTZINOS, "Mourtzinos Tower"), (FOLKLORE, "Mani Folklore Collection")])
            man = json.loads((shared / "data" / "web" / slug / "manifest.json").read_text(encoding="utf-8"))
            m0, m2 = man["stops"][0], man["stops"][2]
            self.assertEqual((m0["title"], m0["titleOriginal"], m0["titleLang"]), ("Mourtzinos Tower", MOURTZINOS, "el"))
            self.assertEqual((m0["videos"][0]["title"], m0["videos"][0]["titleOriginal"]),
                             ("Mourtzinos Tower tour", "Πύργος Μούρτζινου ξενάγηση"))
            self.assertEqual(m2["caption"], "Mani Folklore Collection is a museum.")
            self.assertEqual(man["stops"][1]["title"], "Leuktron Castle")
            self.assertNotIn("titleOriginal", man["stops"][1])
            self.assertEqual(sorted(d for _, d in enc), ["0.m4a", "2.m4a"])   # Leuktron's narration did not change
            self.assertEqual((m0["narrationS"], man["stops"][1]["narrationS"]), (4.25, 5.0))
            self.assertIn("Mourtzinos Tower. A castle from 1807.", spoken)
            self.assertEqual(ups, [slug])
            rail = json.loads((Path(tmp) / "work" / "req1" / "rail.json").read_text(encoding="utf-8"))
            self.assertEqual(rail["stops"][0]["spoken"]["text"], "Mourtzinos Tower. A castle from 1807.")
            self.assertEqual(rail["provenance"]["seeds"][0]["name"], "Mourtzinos Tower")
            self.assertEqual(rail, json.loads((shared / "rails" / f"{slug}.json").read_text(encoding="utf-8")) | {"provenance": rail["provenance"]})
            vf = json.loads((shared / "data" / "videos" / f"{slug}.json").read_text(encoding="utf-8"))
            self.assertEqual((vf["stops"][0]["title"], vf["stops"][0]["videos"][0]["title"]), ("Mourtzinos Tower", "Mourtzinos Tower tour"))
            cand = fs.docs["tourRequests/req1"]["data"]["candidates"][0]
            self.assertEqual((cand["title"], cand["titleOriginal"]), ("Mani Folklore Collection", FOLKLORE))
            self.assertTrue((shared / "data" / "web" / slug / "manifest.json").read_text(encoding="utf-8").startswith("{\n"))
            again = r.relang("req1", "en", tags_fn=self.tags, model_fn=lambda *a: self.fail("no model call again"))
            self.assertEqual((again["names"], again["files"]), ([], []))  # idempotent


class FollowUps(Caches):
    """The video's spoken language from its title's script; the inlay's labels; the why lines and kinds."""

    def test_video_lang_from_the_title_script(self):
        tree = {"stops": [{"stopId": "a", "videos": [
            {"provider": "youtube", "id": "v1", "url": "https://www.youtube.com/watch?v=v1", "title": "Mourtzinos tour",
             "titleOriginal": "Πύργος Μούρτζινου ξενάγηση"},
            {"provider": "youtube", "id": "v2", "url": "u", "title": "Leuktron walk"},
            {"provider": "youtube", "id": "v3", "url": "u", "title": "Πύργος", "lang": "en"}]}]}
        self.assertEqual(RL.apply(tree, {"stops": {}, "videos": {}}), 1)
        vs = tree["stops"][0]["videos"]
        self.assertEqual([v.get("lang") for v in vs], ["el", None, "en"])   # Latin says nothing; a judge's answer stays

    def test_inlay_labels_carry_the_original(self):
        from engine import inlay as IN
        src = Path(IN.__file__).read_text(encoding="utf-8")
        self.assertIn('**({"titleOriginal": s["titleOriginal"], "titleLang": s.get("titleLang")} if s.get("titleOriginal") else {})', src)

    def test_kept_names_reach_an_older_inlay(self):
        stops = [{"id": "osm-n1", "title": "Mourtzinos Tower", "titleOriginal": MOURTZINOS, "titleLang": "el"}]
        p = RL.plan(stops, None, "en", lambda *a: self.fail("no lookup"), lambda *a: self.fail("no model"))
        self.assertEqual(p["stops"][MOURTZINOS]["by"], "kept")
        inlay = {"stops": [{"title": MOURTZINOS, "lat": 1, "lon": 2, "s": 5}]}
        RL.apply(inlay, p)
        self.assertEqual(inlay["stops"][0], {"title": "Mourtzinos Tower", "titleOriginal": MOURTZINOS, "titleLang": "el",
                                             "lat": 1, "lon": 2, "s": 5})
        self.assertEqual(RL.apply(inlay, p), 0)

    def test_why_lines_and_kinds(self):
        rows = [{"why": "A castle 375 m off the route, from OpenStreetMap.", "kind": "castle"},
                {"why": "A museum on the route.", "kind": "museum"}]
        self.assertIn("stay in English", S.translate_rows([dict(r) for r in rows], "el", None))

        class Api:
            def ask(self, prompt, schema=None, max_out=0):
                self.prompt = prompt
                return json.dumps({"texts": [{"i": 0, "text": "Ένα κάστρο 375 m εκτός διαδρομής, από το OpenStreetMap."},
                                             {"i": 1, "text": "κάστρο"}, {"i": 2, "text": "A museum on the route."},
                                             {"i": 3, "text": "μουσείο"}]}), 400, 80
        spend = G.Spend(D.DayLedger(Path(self.tmp.name) / "ledger.json"), model="gemini-3.5-flash-lite")
        api = Api()
        out = [dict(r) for r in rows]
        note = S.translate_rows(out, "el", spend, api)
        self.assertIn("into Greek", api.prompt)
        self.assertEqual(note, "3 of 4 why lines and kinds put in Greek")       # the untranslated one refused
        self.assertEqual((out[0]["why"], out[0]["kind"], out[0]["kindOriginal"]),
                         ("Ένα κάστρο 375 m εκτός διαδρομής, από το OpenStreetMap.", "κάστρο", "castle"))
        self.assertEqual(out[1]["why"], "A museum on the route.")
        self.assertGreater(spend.ledger.used(), 0)


class TransliteratedTitles(Caches):
    """A video title that is only its Greek original in Latin letters is not in the viewer's language: relang
    translates it (the Mourtzinos and Christeas videos of kardamyli-to-thalames-tuqpwbtr, 2026-11-21)."""

    PAIRS = [  # (title shown, original)
        ("Pyrgos Mourtzinou Xenagisi- MOURTZINOS TOWER TOUR hlias mpr photography",
         "ΠΥΡΓΟΣ ΜΟΥΡΤΖΙΝΟΥ ΞΕΝΑΓΗΣΗ- MOURTZINOS TOWER TOUR hlias mpr photography"),
        ("Pyrgos Mourtzinou kai Kolokotronis. Ii #lygeros #tower #history #travel @NikosLygerosOpus",
         "Πύργος Μούρτζινου και Κολοκοτρώνης. ΙΙ #lygeros #tower #history #travel @NikosLygerosOpus"),
        ("Pyrgos Mourtzinou Palaia Kardamyli  Entyposiako amyntiko sygkrotima kai to xechoristo kampanario",
         "Πύργος Μούρτζινου Παλαιά Καρδαμύλη  Εντυπωσιακό αμυντικό συγκρότημα και το ξεχωριστό καμπαναριό"),
        ("Pyrgos kapetan Christea, Agios Dimitrios Messinias / Tower of capetan Christea, Messinia Greece",
         "Πύργος καπετάν Χριστέα, Άγιος Δημήτριος Μεσσηνίας / Tower of capetan Christea, Messinia Greece")]
    TRANSLATED = [  # the published syb9kdzp tour's model translations: not transliterations
        ("Mourtzinos Tower and Kolokotronis. II #lygeros #tower #history #travel @NikosLygerosOpus", PAIRS[1][1]),
        ("MOURTZINOS TOWER TOUR hlias mpr photography", PAIRS[0][1]),
        ("Mourtzinos Tower Old Kardamyli Impressive defensive complex and its distinct bell tower", PAIRS[2][1]),
        ("Tower of capetan Christea, Agios Dimitrios Messinias / Tower of capetan Christea, Messinia Greece", PAIRS[3][1])]

    def test_detects_transliterations_only(self):
        for t, o in self.PAIRS:
            self.assertTrue(P.is_transliteration(t, o), t)
        for t, o in self.TRANSLATED:
            self.assertFalse(P.is_transliteration(t, o), t)
        self.assertFalse(P.is_transliteration("Patrick Leigh Fermor House - Benaki Museum", "PATRCK  LEIGH FERMOR HOUSE-BENAKI MUSEUM"))
        self.assertFalse(P.is_transliteration("Leuktron walk", ""))

    def test_relang_translates_them(self):
        doc = {"stops": [{"stopId": "a", "videos": [
            {"provider": "youtube", "id": f"v{k}", "url": "u", "title": t, "titleOriginal": o} for k, (t, o) in enumerate(self.PAIRS)]
            + [{"provider": "youtube", "id": "v9", "url": "u", "title": self.TRANSLATED[1][0], "titleOriginal": self.TRANSLATED[1][1]}]}]}
        asked = []

        def model(places, vids, lang):
            asked.extend(v["id"] for v in vids)
            return {}, {v["id"]: f"English {v['id']}" for v in vids}, {"calls": 1, "usd": 0.0005}
        p = RL.plan([], doc, "en", lambda *a: {}, model)
        self.assertEqual(asked, ["v0", "v1", "v2", "v3"])                       # the translated one is left alone
        self.assertEqual(p["videos"]["v3"], {"title": "English v3", "titleOriginal": self.PAIRS[3][1], "by": "model"})
        RL.apply(doc, p)
        vs = doc["stops"][0]["videos"]
        self.assertEqual([v["title"] for v in vs[:4]], ["English v0", "English v1", "English v2", "English v3"])
        self.assertEqual(vs[0]["titleOriginal"], self.PAIRS[0][1])
        self.assertEqual(vs[4]["title"], self.TRANSLATED[1][0])
        self.assertEqual(RL.plan([], doc, "en", lambda *a: {}, lambda *a: self.fail("no call again"))["videos"], {})


if __name__ == "__main__":
    unittest.main()
