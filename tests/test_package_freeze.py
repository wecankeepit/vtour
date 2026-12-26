"""A tour that already has its panoramas keeps its selection (engine/package.py, the run rule): no links walk,
no probes, no metadata, the same picks; a re-pick only with JE_PANO_REPICK=1.

    .venv\\Scripts\\python -m unittest tests.test_package_freeze -v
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

from engine import imagery as I  # noqa: E402
from engine import package as K  # noqa: E402
from engine import svlinks as SL  # noqa: E402

SLUG = "a-to-b-test1234"
LAT0, LON0 = 39.29, -76.62


def rail():
    samples = [{"s": 5.0 * i, "lat": LAT0 + 5.0 * i / 111195.0, "lon": LON0} for i in range(41)]
    stops = [{"id": "st1", "title": "Stop", "s": 100.0, "lat": samples[20]["lat"], "lon": LON0 + 0.00005}]
    return {"version": 1, "slug": SLUG, "title": "A to B", "samples": samples, "stops": stops}


def boom(*a, **k):
    raise AssertionError("a frozen selection must not ask Google anything")


class Freeze(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "rails").mkdir()
        (root / "rails" / f"{SLUG}.json").write_text(json.dumps(rail()), encoding="utf-8")
        self.pkg_dir = root / "data" / "packages" / f"{SLUG}-streetview"
        (self.pkg_dir / "panos").mkdir(parents=True)
        r = rail()
        self.panos = [{"id": f"p{i}", "file": f"panos/p{i}.jpg", "lat": LAT0 + 10.0 * i / 111195.0, "lon": LON0 + 0.00002,
                       "s": 10.0 * i, "capturedAt": "2026-08", "credit": "© Google"} for i in range(20)]
        r["stops"][0]["dwellPano"] = {"panoId": "p10", "s": 100.0, "lat": self.panos[10]["lat"], "lon": self.panos[10]["lon"],
                                      "heading": 90.0, "date": "2026-08"}
        (self.pkg_dir / "package.json").write_text(json.dumps({"panos": list(reversed(self.panos)), "rail": r}), encoding="utf-8")
        self.patches = [mock.patch.object(K, "ROOT", root), mock.patch.object(K, "PACKAGES", root / "data" / "packages"),
                        mock.patch.object(K, "LOGS", root / "data" / "passes"), mock.patch.object(K, "_PKG_DIRS", []),
                        mock.patch.object(SL, "Tiles", boom), mock.patch.object(I, "_sv_meta", boom),
                        mock.patch.object(I, "sv_meta_fast", boom), mock.patch.object(K, "_sv_meta_pano", boom),
                        mock.patch.object(K, "env", lambda name: "test-key")]
        for p in self.patches:
            p.start()
        self.root = root

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()
        os.environ.pop("JE_PANO_REPICK", None)

    def test_existing_package_keeps_its_picks(self):
        with mock.patch.object(K, "_streetview_candidates", boom), mock.patch.object(K, "_runs_select", boom), \
                mock.patch.object(K, "_dwell_panos", boom):
            r = K.build_streetview(SLUG, dry_run=True, runs=True)
        self.assertEqual([p["panoId"] for p in r["panos"]], [f"p{i}" for i in range(20)])  # the same picks, route order
        self.assertEqual(r["vsPackage"]["added"], [])
        self.assertEqual(r["vsPackage"]["removed"], [])
        self.assertTrue(r["runs"]["frozen"])
        self.assertEqual(r["metadataProbes"], 0)
        self.assertEqual(r["dwellPanos"]["st1"]["panoId"], "p10")

    def test_repick_only_on_purpose(self):
        os.environ["JE_PANO_REPICK"] = "1"
        calls = []
        cands = [{"panoId": f"q{i}", "firstS": 10.0 * i, "date": "2026-09", "lat": LAT0 + 10.0 * i / 111195.0, "lon": LON0}
                 for i in range(5)]
        with mock.patch.object(K, "_streetview_candidates", lambda rail, newer: (list(cands), 0, [])), \
                mock.patch.object(K, "_runs_select", lambda c, rail, slug: calls.append(slug) or (c, {"source": "test"})), \
                mock.patch.object(K, "_dwell_panos", lambda rail, c, prev=None: {}):
            r = K.build_streetview(SLUG, dry_run=True, runs=True)
        self.assertEqual(calls, [SLUG])
        self.assertEqual([p["panoId"] for p in r["panos"]], [f"q{i}" for i in range(5)])

    def test_default_rule_is_untouched(self):
        cands = [{"panoId": "p1", "firstS": 10.0, "date": "2026-08", "lat": LAT0, "lon": LON0}]
        with mock.patch.object(K, "_streetview_candidates", lambda rail, newer: (list(cands), 0, [])), \
                mock.patch.object(K, "_dwell_panos", lambda rail, c, prev=None: {}):
            r = K.build_streetview(SLUG, dry_run=True, runs=False)
        self.assertEqual([p["panoId"] for p in r["panos"]], ["p1"])
        self.assertIsNone(r["runs"])

    def test_a_probe_selection_is_not_re_made_from_links(self):
        # Selected from the probes (the capture may have begun) but no package yet: the probes are used again.
        (self.pkg_dir / "package.json").unlink()
        logs = self.root / "data" / "passes" / SLUG
        logs.mkdir(parents=True)
        (logs / "probe-records.json").write_text("{}", encoding="utf-8")
        used = []
        cands = [{"panoId": f"q{i}", "firstS": 10.0 * i, "date": "2026-09", "lat": LAT0 + 10.0 * i / 111195.0, "lon": LON0}
                 for i in range(5)]
        with mock.patch.object(K, "_probe_records", lambda *a: used.append("probes") or ({}, 0, {"seconds": 0})), \
                mock.patch.object(K, "_links_records", boom):
            out, info = K._runs_select(cands, rail(), SLUG)
        self.assertEqual(used, ["probes"])
        self.assertTrue(info["source"].startswith("metadata probes"))
        os.environ["JE_PANO_REPICK"] = "1"
        with mock.patch.object(K, "_probe_records", boom), \
                mock.patch.object(K, "_links_records", lambda *a: used.append("links") or ({}, {"requests": {"metadata": 0}, "seconds": 0})):
            K._runs_select(cands, rail(), SLUG)
        self.assertEqual(used, ["probes", "links"])


if __name__ == "__main__":
    unittest.main()
