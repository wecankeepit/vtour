"""A capture folder whose pano id ends in "." (engine/capdir.py; the Kardamyli gap photospheres, 2026-11-21):
python -m unittest tests.test_capdir"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

from engine import package as PK
from engine.capdir import capture_dir, needs_prefix

DOTTED = "CAoSFkNJSE0wb2dLRUlDQWdJQ0Uzc1NYV3c."  # a contributor's photosphere id, as Street View gives it
VIEWS = ("h0p0", "h90p0", "h180p0", "h270p0", "h0p90", "h0p-90", "h45p-45", "h135p-45", "h225p-45", "h315p-45")


def write_views(d: Path, value: int = 128, size: int = 32) -> None:
    d.mkdir(parents=True, exist_ok=True)
    for v in VIEWS:
        Image.fromarray(np.full((size, size, 3), value, np.uint8)).save(d / f"{v}.png")


class CaptureDir(unittest.TestCase):
    def test_an_ordinary_id_is_the_plain_path(self):
        self.assertEqual(capture_dir(Path("caps"), "Rp18rR_y7ASms6OpROf5hA"), Path("caps") / "Rp18rR_y7ASms6OpROf5hA")
        self.assertFalse(needs_prefix("Rp18rR_y7ASms6OpROf5hA"))

    @unittest.skipUnless(os.name == "nt", "Windows drops a trailing dot from a folder name")
    def test_a_dotted_id_is_found_captured_stitched_and_set_aside(self):
        from engine.stitch import _views
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            cap = root / "data" / "captures" / "slug"
            cap.mkdir(parents=True)
            d = capture_dir(cap, DOTTED)
            write_views(d)
            self.assertTrue((d / "h315p-45.png").exists())
            self.assertFalse((cap / DOTTED / "h315p-45.png").exists(), "the plain path loses the dot (the old bug)")
            with mock.patch.object(PK, "ROOT", root), mock.patch.object(PK, "_PKG_DIRS", []):
                self.assertTrue(PK.has_capture("slug", DOTTED))
            self.assertEqual(len(_views(d)), len(VIEWS))  # what stitch reads
            # A blank capture (all black) is set aside under a name without the dot.
            write_views(d, value=0)
            out = root / "pkg"
            (out / "panos").mkdir(parents=True)
            moved = PK._set_aside_blank(cap, out, [DOTTED])
            self.assertFalse(d.exists())
            self.assertEqual(len(list((cap / "_blank").iterdir())), 1)
            self.assertEqual(moved, [DOTTED])  # (the ids it set aside, so the build captures them again)


if __name__ == "__main__":
    unittest.main()
