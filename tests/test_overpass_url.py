"""The local Overpass is asked at 127.0.0.1, never "localhost" (2026-11-23): on Windows "localhost" tries ::1 first,
which Docker's published port refuses after about 2 s, so every query paid that before 127.0.0.1 answered (LA's
republish --ambient: 1,135 place queries, half of each one's time).

    .venv\\Scripts\\python -m unittest tests.test_overpass_url -v
"""
from __future__ import annotations

import os
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class OverpassUrl(unittest.TestCase):
    def test_defaults_use_the_ipv4_address(self):
        from engine import chase_los, hybrid, inlay, stop_panos, tourstops
        url = "http://127.0.0.1:12345/api/interpreter"
        self.assertEqual(stop_panos.OVERPASS, url)
        self.assertEqual(tourstops.OVERPASS_LOCAL, url)
        if os.environ.get("OVERPASS_URL"):
            self.skipTest("OVERPASS_URL is set: the modules' defaults are not in use")
        for m in (chase_los, hybrid, inlay):
            self.assertEqual(m.OVERPASS_URL, url, m.__name__)

    def test_no_localhost_overpass_left(self):
        bad = []
        for d in ("engine", "qa"):
            for f in (ROOT / d).rglob("*.py"):
                for i, line in enumerate(f.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                    if re.search(r"localhost:12345", line):
                        bad.append(f"{f.relative_to(ROOT)}:{i}")
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
