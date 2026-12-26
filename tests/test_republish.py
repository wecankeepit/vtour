"""Republishing a tour's stop panoramas without its film (engine/republish.py): python -m unittest tests.test_republish"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from engine import republish as RP


def rail():
    S = [{"s": 5.0 * k, "lat": 39.29 + 5.0 * k / 111195.0, "lon": -76.61, "heading": 0.0} for k in range(201)]
    stops = [{"id": "a", "title": "A", "s": 300.0, "lat": S[60]["lat"], "lon": -76.6095,
              "dwellPano": {"panoId": "old-a", "lineOfSight": False}},
             {"id": "b", "title": "B", "s": 700.0, "lat": S[140]["lat"], "lon": -76.6095,
              "dwellPano": {"panoId": "old-b", "lineOfSight": True}}]
    return {"samples": S, "stops": stops}


class Repick(unittest.TestCase):
    def test_a_captured_pick_is_added_an_uncaptured_one_keeps_the_old_and_a_backup_is_kept(self):
        import cv2
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            pkg_dir = d / "t-streetview"
            (pkg_dir / "panos").mkdir(parents=True)
            r = rail()
            pk = {"attribution": ["Imagery: © Google Street View (dates per panorama)", "Route: OSM"], "layout": "drone-led",
                  "rail": r, "panos": [{"id": "old-a", "s": 290.0, "lat": r["samples"][58]["lat"], "lon": -76.61},
                                       {"id": "old-b", "s": 700.0, "lat": r["samples"][140]["lat"], "lon": -76.61}]}
            (pkg_dir / "package.json").write_text(json.dumps(pk), encoding="utf-8")
            photo = d / "shared" / "photo.jpg"
            photo.parent.mkdir()
            cv2.imwrite(str(photo), np.zeros((2048, 4096, 3), np.uint8))
            picks = [{"stop": "a", "dwellPano": {"panoId": "photo", "lat": r["stops"][0]["lat"], "lon": -76.6095,
                                                  "date": "2022-01", "credit": "© Cloudprint P. C.", "lineOfSight": True,
                                                  "contributor": True, "author": "Cloudprint P. C.", "headingTrusted": False,
                                                  "heading": 10.0}},
                     {"stop": "b", "dwellPano": {"panoId": "not-captured", "lat": 0, "lon": 0, "lineOfSight": True}}]
            with mock.patch("engine.package.stitched_jpg", lambda pid, exclude=None: photo if pid == "photo" else None):
                rows = RP.repick(pkg_dir, "key", "20261119T000000", choose_fn=lambda pkg, key, layout=None: picks)
            out = json.loads((pkg_dir / "package.json").read_text(encoding="utf-8"))
            self.assertTrue((pkg_dir / "package.json.bak-20261119T000000").exists())
            self.assertTrue((pkg_dir / "panos" / "photo.jpg").exists())
            added = next(p for p in out["panos"] if p["id"] == "photo")
            self.assertEqual((added["contributor"], added["width"], added["centerHeading"], added["credit"]),
                             (True, 4096, 0.0, "© Cloudprint P. C."))
            self.assertAlmostEqual(added["s"], 300.0, delta=1.0)
            self.assertEqual([p["s"] for p in out["panos"]], sorted(p["s"] for p in out["panos"]))
            a, b = out["rail"]["stops"]
            self.assertEqual((a["dwellPano"]["panoId"], a["dwellPano"]["headingTrusted"]), ("photo", False))
            self.assertEqual(b["dwellPano"]["panoId"], "old-b")  # no capture here: the old pick stays
            self.assertEqual([(x["added"], x["kept"]) for x in rows], [(True, False), (False, True)])
            self.assertIn(RP.CONTRIB_LINE, out["attribution"])

    def test_the_rollback_set(self):
        with tempfile.TemporaryDirectory() as d:
            web = Path(d) / "web" / "t"
            (web / "panos").mkdir(parents=True)
            (web / "panos-lo").mkdir()
            (web / "drone").mkdir()
            (web / "manifest.json").write_text("{}", encoding="utf-8")
            (web / "panos" / "000.jpg").write_bytes(b"x")
            dst = RP.rollback_copy(web, Path(d) / "rb", "s1")
            self.assertEqual(sorted(p.relative_to(dst).as_posix() for p in dst.rglob("*")),
                             ["manifest.json", "panos", "panos-lo", "panos/000.jpg"])
            # --inset: the inset too (export_inset deletes inset/ and inset-lo/ before writing)
            (web / "inset").mkdir()
            (web / "inset-lo").mkdir()
            (web / "inset" / "0000.jpg").write_bytes(b"i")
            (web / "inset-lo" / "0000.jpg").write_bytes(b"l")
            (web / "inset.json").write_text('{"panos": []}', encoding="utf-8")
            (web / "inset-20261124T120000").mkdir()
            (web / "inset-20261124T120000" / "0000.jpg").write_bytes(b"v")
            (web / "inset-20261124T120000.json").write_text('{"panos": []}', encoding="utf-8")
            (web / "insetx").mkdir()  # not an inset
            dst = RP.rollback_copy(web, Path(d) / "rb", "s2", inset=True)
            self.assertEqual(sorted(p.relative_to(dst).as_posix() for p in dst.rglob("*")),
                             ["inset", "inset-20261124T120000", "inset-20261124T120000.json",
                              "inset-20261124T120000/0000.jpg", "inset-lo", "inset-lo/0000.jpg", "inset.json",
                              "inset/0000.jpg", "manifest.json", "panos", "panos-lo", "panos/000.jpg"])
            self.assertNotIn("inset", [p.name for p in RP.rollback_copy(web, Path(d) / "rb", "s3").iterdir()])

    def test_the_inset_mode_publishes_a_new_version_and_prunes_the_old_once_live(self):
        # 2026-11-24: LA's inset upload stopped half-way with the old list live over new files. Now a new version goes
        # up beside the old one, the manifest last; the old one's objects go only once the live manifest names the new.
        for live_named_new in (True, False):
            with tempfile.TemporaryDirectory() as d:
                data = Path(d) / "data"
                web = data / "web" / "t"
                (web / "inset").mkdir(parents=True)
                (web / "inset" / "0000.jpg").write_bytes(b"old")
                (web / "inset.json").write_text('{"panos": [1]}', encoding="utf-8")
                (web / "manifest.json").write_text('{"inset": {"file": "inset.json"}}', encoding="utf-8")
                (data / "tourd" / "r").mkdir(parents=True)
                (data / "tourd" / "r" / "job.json").write_text("{}", encoding="utf-8")
                calls = {}

                def export(name, data_, g19, only, **kw):  # what export_inset and the manifest part leave behind
                    calls["export"] = only
                    import shutil
                    shutil.rmtree(web / "inset")
                    (web / "inset.json").unlink()
                    for sub in ("inset-20261124T120000", "inset-lo-20261124T120000"):
                        (web / sub).mkdir()
                        (web / sub / "0000.jpg").write_bytes(b"new")
                    (web / "inset-20261124T120000.json").write_text(json.dumps({"panos": [
                        {"file": "inset-20261124T120000/0000.jpg", "lo": "inset-lo-20261124T120000/0000.jpg"}]}),
                        encoding="utf-8")
                    (web / "manifest.json").write_text('{"inset": {"file": "inset-20261124T120000.json"}}', encoding="utf-8")

                base = "tours/t/"
                objects = {base + n for n in ("inset/0000.jpg", "inset/0001.jpg", "inset-lo/0000.jpg", "inset.json",
                                              "inset-20261124T120000/0000.jpg", "inset-lo-20261124T120000/0000.jpg",
                                              "inset-20261124T120000.json", "manifest.json", "panos/000.jpg")}
                g = mock.Mock()
                g.get.return_value = json.dumps({"inset": {"file": "inset-20261124T120000.json" if live_named_new
                                                           else "inset.json"}}).encode()
                g.list.side_effect = lambda prefix: sorted(o for o in objects if o.startswith(prefix))
                g.delete.side_effect = objects.discard
                with mock.patch("engine.webexport.export", side_effect=export), mock.patch("engine.locks.cpu"),                         mock.patch("engine.webupload.Gcs", return_value=g),                         mock.patch.object(RP.subprocess, "run", side_effect=lambda cmd, **kw: calls.setdefault("upload", cmd)
                                          and mock.Mock(returncode=0)):
                    rc = RP.main(["t", "--request", "r", "--data", str(data), "--inset", "--limit-gb", "3.2"])
                self.assertEqual(calls["export"], {"inset", "manifest"})
                self.assertEqual(calls["upload"][-4:], ["--only", "inset-20261124T120000/,inset-lo-20261124T120000/,"
                                                        "inset-20261124T120000.json,manifest.json", "--limit-gb", "3.2"])
                (rb,) = (data / "web-rollback").iterdir()  # the old inset, kept locally
                self.assertEqual((rb / "inset" / "0000.jpg").read_bytes(), b"old")
                self.assertEqual((rb / "inset.json").read_text(encoding="utf-8"), '{"panos": [1]}')
                g.get.assert_called_once_with(base + "manifest.json")
                if live_named_new:
                    self.assertEqual(rc, 0)
                    self.assertEqual(sorted(objects), [base + n for n in (
                        "inset-20261124T120000.json", "inset-20261124T120000/0000.jpg",
                        "inset-lo-20261124T120000/0000.jpg", "manifest.json", "panos/000.jpg")])
                else:  # the switch not seen live: nothing deleted
                    self.assertEqual(rc, 1)
                    g.delete.assert_not_called()
                    self.assertEqual(len(objects), 9)


    def test_the_ground_mode_ships_its_file_and_prunes_the_older_once_live(self):
        with tempfile.TemporaryDirectory() as d:
            data = Path(d) / "data"
            web = data / "web" / "t"
            web.mkdir(parents=True)
            (web / "manifest.json").write_text('{"ground": {"file": "ground-20261120T000000.json"}}', encoding="utf-8")
            (web / "ground-20261120T000000.json").write_text('{"dzM": [1]}', encoding="utf-8")
            (data / "tourd" / "r").mkdir(parents=True)
            (data / "tourd" / "r" / "job.json").write_text("{}", encoding="utf-8")
            (data / "journeys" / "t").mkdir(parents=True)
            (data / "journeys" / "t" / "x.probes.csv").write_text("s,simGroundM\n0,1\n", encoding="utf-8")
            calls = {}

            def export(name, data_, g19, only, **kw):
                calls["export"] = only
                (web / "ground-20261120T000000.json").unlink()
                (web / "ground-20261124T120000.json").write_text('{"dzM": [2]}', encoding="utf-8")
                (web / "manifest.json").write_text('{"ground": {"file": "ground-20261124T120000.json"}}', encoding="utf-8")
            objects = {"tours/t/ground-20261120T000000.json", "tours/t/ground-20261124T120000.json", "tours/t/manifest.json"}
            g = mock.Mock()
            g.get.return_value = b'{"ground": {"file": "ground-20261124T120000.json"}}'
            g.list.side_effect = lambda prefix: sorted(o for o in objects if o.startswith(prefix))
            g.delete.side_effect = objects.discard
            with mock.patch("engine.webexport.export", side_effect=export), mock.patch("engine.locks.cpu"),                     mock.patch("engine.webupload.Gcs", return_value=g),                     mock.patch.object(RP.subprocess, "run", side_effect=lambda cmd, **kw: calls.setdefault("upload", cmd)
                                      and mock.Mock(returncode=0)):
                self.assertEqual(RP.main(["t", "--request", "r", "--data", str(data), "--ground"]), 0)
            self.assertEqual(calls["export"], {"ground", "manifest"})
            self.assertEqual(calls["upload"][-2:], ["--only", "ground-20261124T120000.json,manifest.json"])
            self.assertEqual(sorted(objects), ["tours/t/ground-20261124T120000.json", "tours/t/manifest.json"])
            (rb,) = (data / "web-rollback").iterdir()
            self.assertEqual((rb / "ground-20261120T000000.json").read_text(encoding="utf-8"), '{"dzM": [1]}')

    def test_the_ground_mode_needs_probe_readings(self):
        with tempfile.TemporaryDirectory() as d:
            data = Path(d) / "data"
            (data / "web" / "t").mkdir(parents=True)
            (data / "web" / "t" / "manifest.json").write_text("{}", encoding="utf-8")
            with self.assertRaises(SystemExit):
                RP.main(["t", "--request", "r", "--data", str(data), "--ground"])


class PartModes(unittest.TestCase):
    def run_mode(self, flag, with_places=True):
        calls = {}
        with tempfile.TemporaryDirectory() as d:
            data = Path(d) / "data"
            web = data / "web" / "t"
            web.mkdir(parents=True)
            (web / "manifest.json").write_text("{}", encoding="utf-8")
            (data / "tourd" / "r").mkdir(parents=True)
            (data / "tourd" / "r" / "job.json").write_text("{}", encoding="utf-8")
            if with_places:
                (data / "ambient").mkdir()
                (data / "ambient" / "t.json").write_text('{"places": []}', encoding="utf-8")

            def export(name, data_, g19, only, **kw):
                calls["export"] = (name, only)
            with mock.patch("engine.webexport.export", side_effect=export),                     mock.patch("engine.locks.cpu"),                     mock.patch.object(RP.subprocess, "run", side_effect=lambda cmd, **kw: calls.setdefault("upload", cmd)
                                      and mock.Mock(returncode=0)):
                rc = RP.main(["t", "--request", "r", "--data", str(data), flag])
            calls["rollback"] = [p.name for p in (data / "web-rollback").iterdir()]
        return rc, calls

    def test_each_part_mode_exports_its_part_and_uploads_its_files_after_a_rollback_set(self):
        for flag, part, up in (("--ambient", "ambient", RP.UPLOAD_AMBIENT), ("--terrain", "terrain", RP.UPLOAD_TERRAIN),
                               ("--speeds", "speeds", RP.UPLOAD_SPEEDS)):
            rc, calls = self.run_mode(flag)
            self.assertEqual(rc, 0)
            self.assertEqual(calls["export"], ("t-streetview", {part, "manifest"}))
            self.assertEqual(calls["upload"][-2:], ["--only", up])
            self.assertEqual(len(calls["rollback"]), 1)
        self.assertTrue(RP.UPLOAD_AMBIENT.endswith("manifest.json"))

    def test_ambient_needs_worker3s_places(self):
        with self.assertRaises(SystemExit):
            self.run_mode("--ambient", with_places=False)


if __name__ == "__main__":
    unittest.main()
