"""The inset's versioned files (engine/insetfiles.py): python -m unittest tests.test_insetfiles"""
import json
import tempfile
import unittest
from pathlib import Path

from engine import insetfiles as IF

V = "20261124T120000"


class Names(unittest.TestCase):
    def test_what_is_an_inset_path(self):
        for rel in ("inset/0000.jpg", "inset-lo/0000.jpg", "inset.json", f"inset-{V}/0001.jpg", f"inset-lo-{V}/0001.jpg",
                    f"inset-{V}.json"):
            self.assertTrue(IF.is_inset(rel), rel)
        for rel in ("manifest.json", "panos/000.jpg", "insetx/0.jpg", "inset", f"inset-{V}", "inset-view.json",
                    "drone/inset/0.jpg", "inset-2026.json"):
            self.assertFalse(IF.is_inset(rel), rel)

    def test_stale_is_every_other_version(self):
        keep = [f"inset-{V}/", f"inset-lo-{V}/", f"inset-{V}.json"]
        rels = ["inset/0000.jpg", "inset.json", "inset-lo/0000.jpg", "inset-20261120T000000/0000.jpg",
                "inset-20261120T000000.json", f"inset-{V}/0000.jpg", f"inset-lo-{V}/0000.jpg", f"inset-{V}.json",
                "manifest.json", "panos/000.jpg"]
        self.assertEqual(IF.stale(rels, keep), rels[:5])


class Current(unittest.TestCase):
    def test_the_manifests_list_else_the_newest_else_none(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            self.assertIsNone(IF.current(out))
            (out / "inset.json").write_text("{}", encoding="utf-8")
            self.assertEqual(IF.current(out).name, "inset.json")
            (out / "inset-20261120T000000.json").write_text("{}", encoding="utf-8")
            (out / f"inset-{V}.json").write_text(json.dumps({"panos": [
                {"file": f"inset-{V}/0000.jpg", "lo": f"inset-lo-{V}/0000.jpg"},
                {"file": f"inset-{V}/0001.jpg", "lo": f"inset-lo-{V}/0001.jpg"}]}), encoding="utf-8")
            self.assertEqual(IF.current(out).name, f"inset-{V}.json")  # no manifest: the newest version
            (out / "manifest.json").write_text(json.dumps({"inset": {"file": "inset-20261120T000000.json"}}),
                                               encoding="utf-8")
            self.assertEqual(IF.current(out).name, "inset-20261120T000000.json")  # the manifest's own
            self.assertEqual(IF.parts_of(out, f"inset-{V}.json"), [f"inset-{V}/", f"inset-lo-{V}/", f"inset-{V}.json"])


if __name__ == "__main__":
    unittest.main()
