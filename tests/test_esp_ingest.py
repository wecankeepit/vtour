"""Tests for engine/esp_ingest.py: part discovery, concat command, tour-drone.json handoff, and side-by-side compare."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import esp_ingest as EI  # noqa: E402


def _make_manifest(d: Path, parts: list[str], total_frames: int = 300) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    m = {
        "format": "vtour-esp-export/1",
        "name": "demo",
        "csv": "camera-msfs-chase-v2.csv",
        "srcFps": 30,
        "fps": 30,
        "step": 5,
        "maxFrames": 18000,
        "width": 1920,
        "height": 1080,
        "vfovDeg": 44.485,
        "hfovDeg": 72.04,
        "totalFrames": total_frames,
        "totalDurationS": round((total_frames - 1) / 30, 3),
        "parts": [{"file": f, "part": i + 1, "frames": total_frames // len(parts)} for i, f in enumerate(parts)],
    }
    p = d / "esp-manifest.json"
    p.write_text(json.dumps(m), encoding="utf-8")
    return p


class EspIngestTests(unittest.TestCase):
    def test_finds_exact_and_suffixed_mp4_in_renders_or_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "es"
            _make_manifest(d, ["demo-part01.esp", "demo-part02.esp"], total_frames=200)
            (d / "renders").mkdir(parents=True)
            (d / "renders" / "demo-part01.mp4").write_bytes(b"mp4-1")
            (d / "demo-part02_20261125.mp4").write_bytes(b"mp4-2")
            mf, mp4s = EI.resolve_parts(d)
            self.assertEqual(mf["hfovDeg"], 72.04)
            self.assertEqual([p.name for p in mp4s], ["demo-part01.mp4", "demo-part02_20261125.mp4"])

    def test_missing_part_raises_clear_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "es"
            _make_manifest(d, ["demo-part01.esp", "demo-part02.esp"], total_frames=200)
            (d / "demo-part01.mp4").write_bytes(b"mp4-1")
            with self.assertRaises(FileNotFoundError) as ctx:
                EI.resolve_parts(d)
            self.assertIn("demo-part02.mp4", str(ctx.exception))

    def test_ingest_multi_part_writes_concat_and_tour_drone(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            es = root / "es"
            _make_manifest(es, ["demo-part01.esp", "demo-part02.esp"], total_frames=240)
            (es / "renders").mkdir(parents=True)
            (es / "renders" / "demo-part01.mp4").write_bytes(b"a")
            (es / "renders" / "demo-part02.mp4").write_bytes(b"b")
            seen = []

            def fake_run(cmd):
                seen.append(cmd)
                Path(cmd[-1]).write_bytes(b"joined-mp4")

            res = EI.ingest(es, "my-tour", data_dir=root / "data", runner=fake_run)
            self.assertEqual(len(seen), 1)
            self.assertIn("concat", seen[0])
            self.assertIn("240", seen[0])
            film = Path(res["film"])
            self.assertTrue(film.is_file())
            td = json.loads((root / "data" / "journeys" / "my-tour" / "tour-drone.json").read_text(encoding="utf-8"))
            self.assertEqual(td, {"film": "earthstudio-chase-v2.mp4", "csv": "camera-msfs-chase-v2.csv",
                                  "hfovDeg": 72.04, "source": "earth-studio"})

    def test_compare_cmd_builds_hstack_with_labels(self):
        cmd = EI.compare_cmd(Path("a.mp4"), Path("b.mp4"), Path("out.mp4"),
                             left_label="Earth Studio", right_label="Cesium 3D: SSE 8")
        fc = cmd[cmd.index("-filter_complex") + 1]
        self.assertIn("hstack=inputs=2", fc)
        self.assertIn("Earth Studio", fc)
        self.assertIn("Cesium 3D\\: SSE 8", fc)


if __name__ == "__main__":
    unittest.main()
