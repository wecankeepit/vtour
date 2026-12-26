"""The speed films (engine/webexport.py speed_films, speeds_manifest; the owner, 2026-11-22): the drone film faster
than it was flown, frames dropped, every stop's dwell held at 1x, its own fMP4 segments and a time map from the base
film's time. python -m unittest tests.test_speed_films"""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from engine import webexport as WE
from engine.fmp4seg import probe_frames

FPS, N = 60, 420          # a 7 s base film
DWELL = (150, 240, 0)     # stop 0 held from frame 150 to 239 (1.5 s)


def make_base(data: Path, slug: str) -> None:
    """A tiny base film in web-aside/ and its package's track (one row a frame; phase 3 the dwell)."""
    base, stamp = WE.drone_aside(data, slug)
    base.parent.mkdir(parents=True)
    subprocess.run([WE.ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                    f"testsrc2=size=128x72:rate={FPS}", "-frames:v", str(N), "-c:v", "libx264", "-preset", "ultrafast",
                    "-g", str(WE.drone_gop(FPS)), "-keyint_min", str(WE.drone_gop(FPS)), "-sc_threshold", "0",
                    "-pix_fmt", "yuv420p", str(base)], check=True)
    stamp.write_text("msfs-chase-v2.mp4", encoding="utf-8")
    out = data / "web" / slug
    (out / "drone").mkdir(parents=True)
    rows = [[k / FPS, k * 10.0 / FPS, 0, 0, 0, 0, 0, 0, 3 if DWELL[0] <= k < DWELL[1] else 1,
             DWELL[2] if DWELL[0] <= k < DWELL[1] else -1, 0] for k in range(N)]
    (out / "drone" / "track.json").write_text(json.dumps({"fps": float(FPS), "frames": N, "rows": rows}), encoding="utf-8")
    jdir = data / "journeys" / slug
    jdir.mkdir(parents=True)
    (jdir / "camera-msfs.json").write_text(json.dumps({"camera": {"cruiseMps": 10.0}}), encoding="utf-8")


class Keep(unittest.TestCase):
    def test_one_frame_in_every_factor_and_the_dwells_whole(self):
        k = WE.speed_keep(N, [DWELL], 25.0)
        self.assertEqual([s[:2] for s in k["spans"]], [("move", 0), ("dwell", 150), ("move", 240)])
        self.assertEqual([s[4] for s in k["spans"]], [6, 90, 8])  # ceil(150/25), the dwell, ceil(180/25)
        k = WE.speed_keep(N, [DWELL], 2.7778)
        self.assertEqual(k["spans"][0][4], sum(1 for j in range(150) if WE._kept(j, 2.7778)))
        self.assertIn("between(n,150,239)+", k["select"])

    def test_the_time_map_and_the_holds(self):
        tmap, holds = WE.speed_time_map(WE.speed_keep(N, [DWELL], 25.0), FPS)
        self.assertEqual(tmap[0], [0.0, 0.0])
        self.assertEqual(tmap[-1], [N / FPS, round(104 / FPS, 6)])
        self.assertEqual([t[0] for t in tmap], [0.0, 2.5, 4.0, 7.0])  # knots at the dwell's start and end
        for (a0, b0), (a1, b1) in zip(tmap, tmap[1:]):
            self.assertLess(a0, a1)
            self.assertLess(b0, b1)
        self.assertEqual(holds, [[0.1, 1.6, 0]])  # 6 frames in, held 1.5 s at 1x

    def test_the_dwells_in_a_track(self):
        rows = [[0] * 8 + [p, s] for p, s in ((1, -1), (3, 0), (3, 0), (1, -1), (3, 1), (3, 2))]
        self.assertEqual(WE.dwell_runs(rows), [(1, 3, 0), (4, 5, 1), (5, 6, 2)])


class Films(unittest.TestCase):
    def test_a_10_mps_tour_gets_three_films_and_its_speeds(self):
        with tempfile.TemporaryDirectory() as d:
            data, slug = Path(d), "t"
            make_base(data, slug)
            out = data / "web" / slug
            films = WE.speed_films(data, slug, out, WE.flight_mps(data / "journeys" / slug), log=lambda m: None)
            self.assertEqual(sorted(films), ["fastDrive", "fastPlane", "slowPlane"])
            for key, rec in films.items():
                n, fps = probe_frames(WE.drone_aside(data, slug)[0].with_name(f"{slug}-speed-{key}.mp4"))
                self.assertEqual((n, fps), (rec["frames"], FPS), key)  # ffmpeg kept exactly the frames counted
                seg = json.loads((out / "drone" / "speed" / key / "segments.json").read_text(encoding="utf-8"))
                self.assertTrue(seg["init"].startswith(f"drone/speed/{key}/"))
                self.assertAlmostEqual(seg["durationS"], rec["frames"] / FPS, places=3)
                self.assertEqual(rec["holds"][0][1] - rec["holds"][0][0], 1.5)
            # Made once: a second run keeps them (same base film, factor and dwells).
            mtime = (data / "web-aside" / f"{slug}-speed-fastPlane.mp4").stat().st_mtime
            WE.speed_films(data, slug, out, 10.0, log=lambda m: None)
            self.assertEqual((data / "web-aside" / f"{slug}-speed-fastPlane.mp4").stat().st_mtime, mtime)

            speeds, mfilms = WE.speeds_manifest(out, 10.0)
            self.assertEqual([(s["key"], s["film"]) for s in speeds],
                             [("slowDrive", "base"), ("fastDrive", "fastDrive"), ("slowPlane", "slowPlane"),
                              ("fastPlane", "fastPlane")])
            self.assertEqual([s["key"] for s in speeds if s.get("default")], ["slowDrive"])
            self.assertEqual(speeds[0]["label"], "Slow drive")
            self.assertEqual(set(mfilms["fastPlane"]["segments"]), {"format", "mime", "init", "files", "starts", "durationS"})
            self.assertEqual(set(mfilms["fastPlane"]), {"factor", "fps", "frames", "durationS", "segments", "timeMap", "holds"})
            # A film made for another flight speed is not listed; nor is its speed.
            speeds3, films3 = WE.speeds_manifest(out, 3.0)
            self.assertEqual(films3, {})
            self.assertEqual([(s["key"], s.get("default")) for s in speeds3], [("walk", True)])


if __name__ == "__main__":
    unittest.main()
