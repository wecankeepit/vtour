"""Tests for engine/dronefinish.py: the drone film's delivery assets made chunk by chunk while later chunks render.
Real local ffmpeg on tiny 160x90 clips (no network, no Storage: the uploader is a recorder)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import dronefinish as DF  # noqa: E402
from engine import fmp4seg as F  # noqa: E402
from engine import webexport as WE  # noqa: E402

FPS, CF, NCH, GOP = 30, 90, 4, 15
FRAMES = CF * NCH
DWELLS = [(20, 35, 0), (200, 215, 1)]
SPEEDS = [{"key": "fast", "factor": 2.5}, {"key": "faster", "factor": 7.0}]


def chunk_mp4(path: Path, n: int = CF) -> Path:
    subprocess.run([F.ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                    f"testsrc2=size=160x90:rate={FPS}:duration={n / FPS}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                    "-g", str(GOP), "-keyint_min", str(GOP), "-sc_threshold", "0", "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


class Recorder:
    def __init__(self):
        self.files = []

    def put(self, p):
        self.files.append(Path(p))

    def drain(self):
        return {"sent": len(self.files), "skipped": 0, "failed": []}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.chunks = [chunk_mp4(self.dir / f"c{k}.mp4") for k in range(NCH)]
        self.out, self.work = self.dir / "web", self.dir / "aside"

    def tearDown(self):
        self._tmp.cleanup()

    def finisher(self, **kw):
        args = dict(out=self.out, work=self.work, slug="t", fps=FPS, frames=FRAMES, chunk_frames=CF, n_chunks=NCH,
                    dwells=DWELLS, speeds=SPEEDS, gop=GOP, w=160, h=90, seg_s=2.0, min_unit=20, background=False,
                    log=lambda *_: None)
        args.update(kw)
        return DF.Finisher(**args)

    def run_all(self, fin, only=None):
        for k, p in enumerate(self.chunks, 1):
            if only is None or k in only:
                fin.add_chunk(k, (k - 1) * CF, CF, p)
        return fin.finish()


class Rules(unittest.TestCase):
    def test_speed_selection_counts_match_webexport(self):
        spans = DF.spans_of(FRAMES, DWELLS)
        for sp in SPEEDS:
            total = WE.speed_keep(FRAMES, DWELLS, sp["factor"])["frames"]
            self.assertEqual(DF.kept_in(spans, sp["factor"], 0, FRAMES), total)
            parts = sum(DF.kept_in(spans, sp["factor"], a, min(a + CF, FRAMES)) for a in range(0, FRAMES, CF))
            self.assertEqual(parts, total)       # chunk by chunk is the same frames as the whole film

    def test_select_expression_is_webexports_with_the_offset(self):
        keep = WE.speed_keep(FRAMES, DWELLS, 2.5)
        spans = DF.spans_of(FRAMES, DWELLS)
        whole = DF.select_expr(spans, 2.5, 0, FRAMES)
        # the same terms as webexport's, the offset written n+55 where webexport writes n-a
        self.assertEqual(whole.replace("n+0,", "n-0,").replace("n-35,", "n-35,"), keep["select"])
        self.assertIn("mod(n+55,2.5)", DF.select_expr(spans, 2.5, 90, 180))   # chunk 2: n + 90 - 35 (the move span starts at 35)

    def test_shift_times_moves_tfdt_and_sidx_only(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            src = chunk_mp4(d / "a.mp4")
            F.cut(src, d / "seg", 2.0)
            b = (d / "seg" / "0000.m4s").read_bytes()
            init = F.read_init((d / "seg" / "init.mp4").read_bytes())
            moved = DF.shift_times(b, 15360)
            self.assertEqual(len(moved), len(b))
            self.assertEqual(F.read_segment(moved, init)["tfdt"], F.read_segment(b, init)["tfdt"] + 15360)
            self.assertEqual(DF.shift_times(b, 0), b)

    def test_same_codec_ignores_the_bitrate_hint(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            chunk_mp4(d / "a.mp4", 90)
            chunk_mp4(d / "b.mp4", 75)
            F.cut(d / "a.mp4", d / "sa", 2.0)
            F.cut(d / "b.mp4", d / "sb", 2.0)
            self.assertTrue(DF.same_codec((d / "sa" / "init.mp4").read_bytes(), (d / "sb" / "init.mp4").read_bytes()))


class Whole(Base):
    def test_finish_makes_verified_films_with_the_old_routes_records(self):
        rec = self.run_all(self.finisher(uploader=None))
        self.assertIsNotNone(rec)
        base = json.loads((self.out / "drone" / "seg" / "segments.json").read_text(encoding="utf-8"))
        self.assertEqual(base["frames"], FRAMES)
        self.assertEqual(base["starts"][0], 0.0)
        self.assertAlmostEqual(base["durationS"], FRAMES / FPS, places=3)
        self.assertEqual(set(F.manifest_part(base)), {"format", "mime", "init", "files", "starts", "durationS"})
        for sp in SPEEDS:
            keep = WE.speed_keep(FRAMES, DWELLS, sp["factor"])
            film = json.loads((self.out / "drone" / "speed" / sp["key"] / "film.json").read_text(encoding="utf-8"))
            seg = json.loads((self.out / "drone" / "speed" / sp["key"] / "segments.json").read_text(encoding="utf-8"))
            self.assertEqual(film["frames"], keep["frames"])
            self.assertEqual(seg["frames"], keep["frames"])
            tmap, holds = WE.speed_time_map(keep, FPS)
            self.assertEqual((film["timeMap"], film["holds"]), (tmap, holds))
        self.assertIsNotNone(DF.prepared(self.out, FRAMES, FPS, SPEEDS))

    def test_a_fast_films_chunks_are_grouped_into_units_of_at_least_min_unit_frames(self):
        self.run_all(self.finisher())
        st = json.loads((self.work / "state.json").read_text(encoding="utf-8"))
        faster = st["speed"]["faster"]
        self.assertTrue(all(u["frames"] >= 20 for u in faster[:-1]))
        self.assertLess(len(faster), NCH)                       # fewer units than chunks
        self.assertEqual([(u["firstChunk"], u["lastChunk"]) for u in faster][0][0], 1)
        self.assertEqual(len(st["base"]), NCH)

    def test_segment_files_are_numbered_across_chunks_and_every_one_opens_on_an_idr(self):
        self.run_all(self.finisher())
        files = sorted(p.name for p in (self.out / "drone" / "seg").glob("*.m4s"))
        self.assertEqual(files, [f"{i:04d}.m4s" for i in range(len(files))])
        init = F.read_init((self.out / "drone" / "seg" / "init.mp4").read_bytes())
        for f in files:
            s = F.read_segment((self.out / "drone" / "seg" / f).read_bytes(), init)
            self.assertTrue(s["idr"] and s["samples"][0]["sync"])

    def test_uploads_each_unit_once_and_never_the_manifest(self):
        rec = Recorder()
        self.run_all(self.finisher(uploader=rec))
        names = {p.relative_to(self.out).as_posix() for p in rec.files}
        on_disk = {p.relative_to(self.out).as_posix() for p in (self.out / "drone").rglob("*")
                   if p.suffix in (".m4s",) or p.name == "init.mp4"}
        self.assertEqual(names, on_disk)
        self.assertEqual(len(rec.files), len(names))             # none twice
        self.assertFalse(any(n.endswith("manifest.json") or n.endswith("segments.json") for n in names))

    def test_works_in_a_background_thread_too(self):
        fin = self.finisher(background=True)
        rec = self.run_all(fin)
        self.assertIsNotNone(rec)
        self.assertIsNone(fin.failed)


class Resume(Base):
    def test_a_rerun_encodes_nothing_that_is_still_valid(self):
        self.run_all(self.finisher())
        calls = []
        real = subprocess.run

        def spy(cmd, *a, **k):
            calls.append(cmd[0])
            return real(cmd, *a, **k)
        with mock.patch.object(DF.subprocess, "run", spy):
            rec = self.run_all(self.finisher())
        self.assertIsNotNone(rec)
        self.assertEqual(calls, [])         # no delivery encode, no speed encode, no cut

    def test_a_killed_run_resumes_from_the_chunks_done(self):
        fin = self.finisher()
        fin.add_chunk(1, 0, CF, self.chunks[0])
        fin.add_chunk(2, CF, CF, self.chunks[1])
        done = json.loads((self.work / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(len(done["base"]), 2)
        rec = self.run_all(self.finisher())
        self.assertIsNotNone(rec)
        base = json.loads((self.out / "drone" / "seg" / "segments.json").read_text(encoding="utf-8"))
        self.assertEqual(base["frames"], FRAMES)

    def test_a_changed_chunk_cuts_that_chunk_and_those_after_it_again(self):
        self.run_all(self.finisher())
        chunk_mp4(self.chunks[2])                                    # chunk 3 rendered again
        rec = self.run_all(self.finisher())
        self.assertIsNotNone(rec)
        self.assertEqual(rec["base"]["frames"], FRAMES)

    def test_another_config_starts_over(self):
        self.run_all(self.finisher())
        fin = self.finisher(dwells=[(40, 50, 0)])
        self.assertEqual(fin.state["base"], [])
        self.assertIsNone(DF.prepared(self.out, FRAMES, FPS, SPEEDS))


class Failure(Base):
    def test_a_failed_ffmpeg_stops_the_finisher_without_raising(self):
        fin = self.finisher(ffmpeg_path="no-such-ffmpeg.exe", log=lambda *_: None)
        rec = self.run_all(fin)
        self.assertIsNone(rec)
        self.assertTrue(fin.failed)
        self.assertFalse((self.out / "drone" / "finish.json").exists())
        self.assertIsNone(DF.prepared(self.out, FRAMES, FPS, SPEEDS))

    def test_memcheck_runs_before_each_ffmpeg_step(self):
        seen = []
        self.run_all(self.finisher(memcheck=seen.append))
        self.assertTrue(any("delivery chunk 1" in s for s in seen))
        self.assertTrue(any(s.startswith("speed fast") for s in seen))

    def test_a_dip_in_free_ram_waits_then_goes_on_and_a_long_one_stops_the_finisher(self):
        tries = []

        def dip(what):
            tries.append(what)
            if len(tries) < 3:
                raise RuntimeError("free RAM 1.2 GB")
        with mock.patch.object(DF.time, "sleep"):
            rec = self.run_all(self.finisher(memcheck=dip))
        self.assertIsNotNone(rec)
        self.assertEqual(tries[0], tries[1])                    # the same step was tried again
        fin = self.finisher(memcheck=mock.Mock(side_effect=RuntimeError("free RAM 0.9 GB")), out=self.dir / "o2", work=self.dir / "w2")
        with mock.patch.object(DF.time, "sleep"), mock.patch.object(DF, "MEM_WAIT_S", 30.0):
            self.assertIsNone(self.run_all(fin))
        self.assertIn("free RAM", fin.failed)

    def test_prepared_needs_every_file_and_the_same_film(self):
        self.run_all(self.finisher())
        self.assertIsNotNone(DF.prepared(self.out, FRAMES, FPS, SPEEDS))
        self.assertIsNone(DF.prepared(self.out, FRAMES + 1, FPS, SPEEDS))
        self.assertIsNone(DF.prepared(self.out, FRAMES, FPS, [{"key": "fast", "factor": 3.0}]))
        (self.out / "drone" / "seg" / "0000.m4s").unlink()
        self.assertIsNone(DF.prepared(self.out, FRAMES, FPS, SPEEDS))


class Estimate(unittest.TestCase):
    def test_baltimore_sized_cesium_film_is_estimated_near_what_it_weighed(self):
        from engine import tourreview as TR
        e = TR.drone_estimate(55585.7, 21, "ride", cruise=10.0, spur_m=10200, n_spurs=7, backend="cesium")
        self.assertAlmostEqual(e["filmGb"], 8.85, delta=1.0)          # measured 8.85 GB (the old constant said 5)
        self.assertGreater(e["speedFilmsGb"], 6.85 * 0.9)             # measured 6.85 GB; never under
        # the limit tourgen hands webupload is film + speed films + 0.5, plus 20%: it must clear Baltimore's 16.9 GB
        self.assertGreater((e["filmGb"] + e["speedFilmsGb"] + TR.PACKAGE_REST_GB) * 1.2, 16.9)


class WithTheRest(unittest.TestCase):
    def test_render_csv_hands_each_chunk_to_the_finisher_in_order_and_finishes_once(self):
        from engine import cesium_render as CR
        from tests.test_esp_export import write_chase_csv
        calls = []

        class Stub:
            failed = None

            def add_chunk(self, index, start, n, mp4):
                calls.append(("add", index, start, n, Path(mp4).name))

            def finish(self):
                calls.append(("finish",))
                return {"upload": {"sent": 3}}
        seen = {}

        def factory(**kw):
            seen.update(kw)
            return Stub()

        def fake_driver(job, fdir):
            for v in job["views"]:
                (fdir / f"{v['name']}.jpg").write_bytes(b"jpg")
            return {"credits": {"Google": 1}, "unloaded": []}
        with tempfile.TemporaryDirectory() as tmp:
            p = write_chase_csv(Path(tmp) / "camera-msfs-chase-v2.csv", 12, fps=30)
            res = CR.render_csv(p, Path(tmp) / "out", name="demo", fps=30, chunk_frames=5, chunk_encode=True,
                                driver_fn=fake_driver, ffmpeg_fn=lambda cmd: Path(cmd[-1]).write_bytes(b"mp4"),
                                finisher_factory=factory)
        self.assertEqual([c for c in calls if c[0] == "add"],
                         [("add", 1, 0, 5, "chunk-0001.mp4"), ("add", 2, 5, 5, "chunk-0002.mp4"), ("add", 3, 10, 2, "chunk-0003.mp4")])
        self.assertEqual(calls[-1], ("finish",))
        self.assertEqual(seen["n_chunks"], 3)
        self.assertEqual(len(seen["rows"]), 12)
        self.assertEqual(res["finisher"], {"ok": True, "waitS": res["finisher"]["waitS"], "failed": None, "upload": {"sent": 3}})

    def test_a_film_that_is_not_chunk_encoded_gets_no_finisher(self):
        from engine import cesium_render as CR
        from tests.test_esp_export import write_chase_csv
        made = []

        def fake_driver(job, fdir):
            for v in job["views"]:
                (fdir / f"{v['name']}.jpg").write_bytes(b"jpg")
            return {"credits": {}, "unloaded": []}
        with tempfile.TemporaryDirectory() as tmp:
            p = write_chase_csv(Path(tmp) / "camera-msfs-chase-v2.csv", 8, fps=30)
            res = CR.render_csv(p, Path(tmp) / "out", name="d", fps=30, chunk_frames=5, chunk_encode=False, driver_fn=fake_driver,
                                ffmpeg_fn=lambda cmd: Path(cmd[-1]).write_bytes(b"mp4"),
                                finisher_factory=lambda **kw: made.append(kw))
        self.assertEqual(made, [])
        self.assertNotIn("finisher", res)

    def test_tourgen_factory_reads_dwells_and_speeds_from_the_camera(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            jdir = data / "journeys" / "t"
            jdir.mkdir(parents=True)
            (jdir / "camera-msfs.json").write_text(json.dumps({"camera": {"cruiseMps": 10.0}}), encoding="utf-8")
            rows = [{"phase": "cruise", "stop": ""}] * 5 + [{"phase": "dwell", "stop": "0"}] * 4 + [{"phase": "cruise", "stop": ""}] * 3
            fac = DF.tourgen_factory(data=data, slug="t", jdir=jdir, upload=False, background=False)
            fin = fac(rows=rows, fps=30, chunk_frames=6, n_chunks=2)
            self.assertEqual(fin.dwells, [(5, 9, 0)])
            self.assertEqual([s["key"] for s in fin.speeds], ["fastDrive", "slowPlane", "fastPlane"])
            self.assertIsNone(fin.uploader)
            self.assertEqual(fin.out, data / "web" / "t")
            (jdir / "camera-msfs.json").unlink()
            self.assertIsNone(fac(rows=rows, fps=30, chunk_frames=6, n_chunks=2))   # no flight speed: the old route

    def test_webexport_uses_what_the_finisher_made_and_encodes_nothing(self):
        from engine import webexport
        from tests.test_fmp4seg import film
        with tempfile.TemporaryDirectory() as d:
            data = Path(d)
            rail = {"slug": "a-to-b", "title": "A to B", "stats": {"lengthM": 12.0}, "stops": [],
                    "samples": [{"s": float(i), "lat": 39.29 + i / 1e5, "lon": -76.6, "heading": 0.0} for i in range(13)]}
            pdir = data / "packages" / "a-to-b-streetview"
            (pdir / "panos").mkdir(parents=True)
            import cv2
            import numpy as np
            panos = []
            for i, s_ in enumerate([0.0, 12.0]):
                cv2.imwrite(str(pdir / "panos" / f"p{i}.jpg"), np.zeros((64, 128, 3), np.uint8))
                panos.append({"id": f"p{i}", "file": f"panos/p{i}.jpg", "s": s_, "lat": 39.29, "lon": -76.6, "width": 128})
            (pdir / "package.json").write_text(json.dumps({"rail": rail, "panos": panos}))
            jdir = data / "journeys" / "a-to-b"
            jdir.mkdir(parents=True)
            film(jdir / "film.mp4", seconds=6)
            with (jdir / "cam.csv").open("w", encoding="utf-8") as f:
                f.write("t,s,lat,lon,altEllipsoidM,altAglM,headingDeg,pitchDeg,rollDeg,phase,stop" + chr(10))
                for k in range(FPS * 6):
                    f.write(f"{k / FPS},{k / (FPS * 6) * 12},39.29,-76.6,90,90,0,-30,0,cruise," + chr(10))
            chunks = [chunk_mp4(jdir / "c1.mp4"), chunk_mp4(jdir / "c2.mp4")]
            fin = DF.Finisher(out=data / "web" / "a-to-b", work=data / "web-aside" / "a-to-b-finish", slug="a-to-b", fps=FPS,
                              frames=180, chunk_frames=90, n_chunks=2, dwells=[], speeds=[], gop=15, w=1280, h=720, seg_s=4.0,
                              background=False, log=lambda *_: None)
            fin.add_chunk(1, 0, 90, chunks[0])
            fin.add_chunk(2, 90, 90, chunks[1])
            self.assertIsNotNone(fin.finish())
            with mock.patch.object(webexport, "drone_ground", return_value=([0.0] * 13, "test")),                     mock.patch.object(webexport, "view_centre_s", side_effect=lambda rows, rail: [0.0] * len(rows)),                     mock.patch.object(webexport.subprocess, "run", side_effect=AssertionError("webexport must not encode")):
                out = webexport.export("a-to-b-streetview", data, None, {"drone", "manifest"}, drone_film="film.mp4",
                                       drone_csv="cam.csv", drone_hfov=72.04)
            man = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(man["drone"]["segments"]["durationS"], 6.0)
            self.assertFalse((data / "web-aside" / "a-to-b-drone.mp4").exists())


if __name__ == "__main__":
    unittest.main()
