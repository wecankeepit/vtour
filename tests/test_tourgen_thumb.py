"""The library card's thumbnail when the first stop has no panorama of its own (LA, 2026-11-23: Scripps College,
reached on foot past the road's end, has pano None; thumb() indexed panos with None and failed the package stage
after the whole export)."""
import json
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

from engine.tourgen import Tour


def _write(out: Path, stops: list[dict]) -> None:
    for i, colour in enumerate((40, 200)):
        cv2.imwrite(str(out / f"p{i}.jpg"), np.full((64, 128, 3), colour, np.uint8))
    man = {"panos": [{"file": "p0.jpg", "heading": 0.0}, {"file": "p1.jpg", "heading": 90.0}], "stops": stops}
    (out / "manifest.json").write_text(json.dumps(man), encoding="utf-8")


class ThumbTest(unittest.TestCase):
    def thumb(self, stops: list[dict]) -> np.ndarray:
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            _write(out, stops)
            Tour.thumb(None, out)
            img = cv2.imread(str(out / "thumb.jpg"))
        self.assertEqual(img.shape[:2], (360, 640))
        return img

    def test_first_stop_without_pano_takes_the_next_stop(self):
        img = self.thumb([{"pano": None, "heading": None}, {"pano": 1, "heading": 45.0}])
        self.assertGreater(img.mean(), 150)  # pano 1 (light), not pano 0

    def test_no_stop_with_a_pano_takes_the_first_pano(self):
        img = self.thumb([{"pano": None, "heading": None}])
        self.assertLess(img.mean(), 90)

    def test_no_stops(self):
        self.thumb([])


if __name__ == "__main__":
    unittest.main()
