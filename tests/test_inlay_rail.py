"""The minimap for a tour without a film (engine/inlay.py write_from_rail, tourgen's ensure_minimap, webexport's
minimap part): python -m unittest tests.test_inlay_rail. No network: the Overpass fetch is a fake."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

from engine import inlay as IN
from engine import webexport


def rail():
    return {"slug": "a-to-b", "title": "A to B", "stats": {"lengthM": 300.0},
            "samples": [{"s": float(i * 10), "lat": 39.33 + i * 1e-4, "lon": -76.63 + i * 5e-5, "heading": 20.0}
                        for i in range(31)],
            "stops": [{"title": "Corner shop", "s": 120.0, "lat": 39.2812, "lon": -76.5794},
                      {"title": "Park gate", "s": 280.0, "lat": 39.2828, "lon": -76.5786}]}


def fake_fetch(road=True):
    def fetch(bbox, cache):
        s, w, n, e = bbox
        ctx = {"version": IN.CONTEXT_VERSION, "bbox": [round(x, 6) for x in bbox], "source": "test",
               "roads": [{"cls": "major", "g": [[s, w], [n, e]]}] if road else [], "water": [], "parks": [],
               "coastline": []}
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(ctx), encoding="utf-8")
        return ctx
    return fetch


class FromRail(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def package(self):
        r = rail()
        pdir = self.data / "packages" / "a-to-b-streetview"
        (pdir / "panos").mkdir(parents=True)
        panos = []
        for i, sm in enumerate(r["samples"][::10]):
            cv2.imwrite(str(pdir / "panos" / f"p{i}.jpg"), np.zeros((64, 128, 3), np.uint8))
            panos.append({"id": f"p{i}", "file": f"panos/p{i}.jpg", "s": sm["s"], "lat": sm["lat"], "lon": sm["lon"],
                          "width": 128})
        (pdir / "package.json").write_text(json.dumps({"rail": r, "panos": panos}))
        return r, panos

    def test_inlay_json_the_player_reads(self):
        r, panos = self.package()
        jdir = self.data / "journeys" / "a-to-b"
        info = IN.write_from_rail(r, jdir, [[p["lat"], p["lon"]] for p in panos], fetch=fake_fetch())
        doc = json.loads((jdir / "inlay.json").read_text(encoding="utf-8"))
        self.assertEqual(doc["format"], "journey-inlay/1")
        self.assertEqual(set(doc["map"]), {"w", "h", "x0", "y0", "lat0", "lon0", "m_per_px", "cx_m", "cy_m"})
        self.assertEqual(doc["map"]["w"], round(1920 * IN.WIDTH))  # the same size as a film's inlay
        self.assertEqual(len(doc["route"]), len(r["samples"]))
        self.assertEqual([s["title"] for s in doc["stops"]], ["Corner shop", "Park gate"])
        self.assertEqual((doc["frames"], doc["frameCount"]), ([], 0))
        self.assertEqual(doc["style"], IN.STYLE)
        self.assertIsNone(info["note"])
        # Every point is inside the frame.
        mf = IN.MapFrame(**doc["map"])
        px = mf.px([[p["lat"], p["lon"]] for p in r["samples"]] + [[s["lat"], s["lon"]] for s in r["stops"]])
        self.assertTrue(((px[:, 0] >= 0) & (px[:, 0] <= mf.w) & (px[:, 1] >= 0) & (px[:, 1] <= mf.h)).all())

    def test_webexport_draws_the_minimap_and_sets_the_manifest(self):
        r, panos = self.package()
        IN.write_from_rail(r, self.data / "journeys" / "a-to-b", [[p["lat"], p["lon"]] for p in panos], fetch=fake_fetch())
        with mock.patch("engine.audio.tts"):
            out = webexport.export("a-to-b-streetview", self.data, None, {"panos", "minimap", "manifest"}, drone=False,
                                   narration_wavs=[])
        man = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(man["minimap"], {"base": "minimap.png", "inlay": "inlay.json", "supersample": 2})
        base = cv2.imread(str(out / "minimap.png"))
        doc = json.loads((out / "inlay.json").read_text(encoding="utf-8"))
        self.assertEqual(base.shape[:2], (doc["map"]["h"] * 2, doc["map"]["w"] * 2))
        self.assertIn("Map data © OpenStreetMap contributors (ODbL)", man["attribution"])

    def test_without_the_overpass_the_route_is_still_drawn(self):
        r, panos = self.package()
        jdir = self.data / "journeys" / "a-to-b"

        def down(bbox, cache):
            raise ConnectionRefusedError("no Overpass")
        info = IN.write_from_rail(r, jdir, fetch=down)
        self.assertIn("no context layers", info["note"])
        ctx = json.loads((jdir / "inlay-context.json").read_text(encoding="utf-8"))
        self.assertEqual(ctx["roads"], [])
        out = webexport.export("a-to-b-streetview", self.data, None, {"minimap"}, drone=False)
        self.assertTrue((out / "minimap.png").exists())

    def test_tourgen_makes_it_once(self):
        from engine import tourgen as TG
        self.package()
        with mock.patch.object(TG, "DATA", self.data), mock.patch.object(TG, "WORK", self.data / "tourgen"), \
                mock.patch.object(IN, "context", side_effect=fake_fetch()) as ctx:
            t = TG.Tour(None, TG.Status(self.data / "s.jsonl"), package="a-to-b-streetview")
            info = t.ensure_minimap()
            self.assertEqual(info["stops"], 2)
            self.assertTrue((self.data / "journeys" / "a-to-b" / "inlay.json").exists())
            self.assertIsNone(t.ensure_minimap())  # a tour that has one (a hand-built film's) keeps it
            self.assertEqual(ctx.call_count, 1)


class FakeAnswer:
    """urlopen's answer: `body` bytes, read up to n."""
    def __init__(self, body: bytes):
        self.body = body

    def read(self, n=-1):
        return self.body if n is None or n < 0 else self.body[:n]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def overpass_answer(n_minor=2):
    els = [{"type": "way", "tags": {"highway": "primary"}, "geometry": [{"lat": 39.28, "lon": -76.58}, {"lat": 39.34, "lon": -76.62}]}]
    els += [{"type": "way", "tags": {"highway": "residential"},
             "geometry": [{"lat": 39.33 + i * 1e-4, "lon": -76.63}, {"lat": 39.33 + i * 1e-4, "lon": -76.62}]}
            for i in range(n_minor)]
    return json.dumps({"elements": els}).encode()


class LongRoute(unittest.TestCase):
    """A long route's minimap (2026-11-23: the LA ride's frame was 39 x 52 km at 128 m/px, and every residential street
    in it was one Overpass answer read whole): the major roads only past MINOR_MAX_M_PER_PX, an answer over
    CONTEXT_MAX_BYTES refused (the map keeps the route and the stops)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.jdir = Path(self.tmp.name) / "journeys" / "x"

    def tearDown(self):
        self.tmp.cleanup()

    def long_rail(self, km):
        n = 200
        return {"slug": "x", "title": "X", "samples": [{"s": km * 1000 * i / (n - 1), "lat": 34.0 + km / 111 * i / (n - 1),
                                                         "lon": -118.0} for i in range(n)], "stops": []}

    def queries(self, rail, body=None):
        seen = []

        def urlopen(req, timeout=None):
            seen.append(req.data.decode())
            return FakeAnswer(body if body is not None else overpass_answer())
        with mock.patch.object(IN.urllib.request, "urlopen", urlopen):
            info = IN.write_from_rail(rail, self.jdir)
        return info, seen

    def test_a_short_route_keeps_its_streets(self):
        info, seen = self.queries(rail())
        self.assertIn("residential", seen[0])
        ctx = json.loads((self.jdir / "inlay-context.json").read_text(encoding="utf-8"))
        self.assertNotIn("minor", ctx)
        self.assertEqual(info["roads"], 3)

    def test_a_long_route_asks_for_the_major_roads_only(self):
        info, seen = self.queries(self.long_rail(50))
        self.assertGreater(json.loads((self.jdir / "inlay.json").read_text(encoding="utf-8"))["map"]["m_per_px"],
                           IN.MINOR_MAX_M_PER_PX)
        self.assertNotIn("residential", seen[0])
        self.assertIn("primary", seen[0])
        ctx = json.loads((self.jdir / "inlay-context.json").read_text(encoding="utf-8"))
        self.assertIs(ctx["minor"], False)
        self.assertIsNone(info["note"])

    def test_a_cache_without_minor_roads_does_not_serve_a_short_route(self):
        bbox = (39.0, -77.0, 39.1, -76.9)
        cache = self.jdir / "inlay-context.json"
        with mock.patch.object(IN.urllib.request, "urlopen", lambda req, timeout=None: FakeAnswer(overpass_answer())):
            IN.context(bbox, cache, minor=False)
            self.assertIs(IN.context(bbox, cache, minor=False)["minor"], False)   # from the cache
            full = IN.context(bbox, cache)                                         # fetched again, with the streets
        self.assertNotIn("minor", full)
        self.assertNotIn("minor", IN.context(bbox, cache, minor=False))            # the full one serves both

    def test_an_answer_too_big_leaves_the_route_alone(self):
        with mock.patch.object(IN, "CONTEXT_MAX_BYTES", 100):
            info, _ = self.queries(rail(), body=overpass_answer(50))
        self.assertIn("over", info["note"])
        ctx = json.loads((self.jdir / "inlay-context.json").read_text(encoding="utf-8"))
        self.assertEqual(ctx["roads"], [])
        self.assertTrue((self.jdir / "inlay.json").exists())


if __name__ == "__main__":
    unittest.main()
