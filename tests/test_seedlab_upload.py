"""engine/seedlab_upload.py: the dry run's files checked, the case list merged, unchanged objects skipped.
python -m unittest tests.test_seedlab_upload"""
import base64
import contextlib
import hashlib
import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from engine import seedlab_upload as S

CANDS = {"case": "la-default", "label": "LA", "mode": "ride", "prompt": "", "from": {"lat": 34.1, "lon": -117.7, "label": "A"},
         "to": {"lat": 34.0, "lon": -118.2, "label": "B"}, "area": {"factor": 1.5, "outline": []}, "candidates": [{"id": "x"}]}


def write_case(root: Path, name: str, cands=CANDS, routes=None) -> Path:
    d = root / name
    d.mkdir(parents=True)
    (d / "candidates.json").write_text(json.dumps(cands), encoding="utf-8")
    if routes is not None:
        (d / "routes.json").write_text(routes if isinstance(routes, str) else json.dumps(routes), encoding="utf-8")
    return d


class FakeGcs:
    def __init__(self):
        self.objs = {}
        self.sent = []

    def meta(self, name):
        if name not in self.objs:
            return None
        return {"md5Hash": base64.b64encode(hashlib.md5(self.objs[name]).digest()).decode(),
                "metadata": {"firebaseStorageDownloadTokens": "t"}}

    def upload(self, path, name, ctype):
        assert ctype == "application/json"
        self.objs[name] = Path(path).read_bytes()
        self.sent.append(name)

    def get(self, name):
        if name not in self.objs:
            raise urllib.error.HTTPError(name, 404, "nf", {}, None)
        return self.objs[name]


class SeedlabUpload(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.quiet = contextlib.redirect_stdout(io.StringIO())
        self.quiet.__enter__()

    def tearDown(self):
        self.quiet.__exit__(None, None, None)

    def test_check_case_good_and_bad(self):
        c, r = S.check_case(write_case(self.tmp, "la-default", routes={"alternatives": []}))
        self.assertEqual(c["case"], "la-default")
        self.assertEqual(r, {"alternatives": []})
        self.assertIsNone(S.check_case(write_case(self.tmp, "k-default"))[1], "routes.json is optional")
        with self.assertRaisesRegex(ValueError, "does not parse"):
            S.check_case(write_case(self.tmp, "bad-routes", routes="{nope"))
        with self.assertRaisesRegex(ValueError, "needs from, to"):
            S.check_case(write_case(self.tmp, "no-ends", cands={**CANDS, "from": None}))
        with self.assertRaisesRegex(ValueError, "needs from, to"):
            S.check_case(write_case(self.tmp, "no-list", cands={**CANDS, "candidates": {}}))
        with self.assertRaisesRegex(ValueError, "not a case name"):
            S.check_case(write_case(self.tmp, "bad name!"))

    def test_index_merge_keeps_others_replaces_and_drops(self):
        old = {"cases": [{"case": "kardamyli-default", "label": "K"}, {"case": "la-default", "label": "old"}, {"case": "gone"}]}
        e = S.index_entry("la-default", CANDS, {"alternatives": []}, "2026-11-25T10:00:00Z")
        self.assertEqual(e["from"], {"lat": 34.1, "lon": -117.7, "label": "A"})
        self.assertTrue(e["hasRoutes"])
        idx = S.merge_index(old, [e], {"gone"})
        self.assertEqual([x["case"] for x in idx["cases"]], ["kardamyli-default", "la-default"])
        self.assertEqual(idx["cases"][1]["label"], "LA")
        self.assertEqual(S.merge_index(None, [e])["cases"], [e])

    def test_main_uploads_index_last_and_skips_unchanged(self):
        src = self.tmp / "seed"
        write_case(src, "la-default", routes={"alternatives": [{"key": "interesting"}]})
        write_case(src, "kardamyli-default", cands={**CANDS, "case": "kardamyli-default"})
        g = FakeGcs()
        with mock.patch.object(S, "Gcs", lambda bucket: g), mock.patch.object(S, "ROOT", self.tmp):
            self.assertEqual(S.main(["--src", str(src)]), 0)
            self.assertEqual(g.sent[-1], "seedlab/index.json", "the case list goes up last")
            self.assertEqual(set(g.sent), {"seedlab/la-default/candidates.json", "seedlab/la-default/routes.json",
                                           "seedlab/kardamyli-default/candidates.json", "seedlab/index.json"})
            idx = json.loads(g.objs["seedlab/index.json"])
            self.assertEqual([e["case"] for e in idx["cases"]], ["kardamyli-default", "la-default"])
            self.assertEqual([e["hasRoutes"] for e in idx["cases"]], [False, True])
            g.sent.clear()
            self.assertEqual(S.main(["--src", str(src), "la-default"]), 0)
            self.assertEqual(g.sent, [], "the same bytes again: nothing sent")
            self.assertEqual([e["case"] for e in json.loads(g.objs["seedlab/index.json"])["cases"]], ["kardamyli-default", "la-default"])
            self.assertEqual(S.main(["--src", str(src), "--drop", "kardamyli-default", "la-default"]), 0)
            self.assertEqual([e["case"] for e in json.loads(g.objs["seedlab/index.json"])["cases"]], ["la-default"])

    def test_main_checks_every_case_before_sending(self):
        src = self.tmp / "seed"
        write_case(src, "la-default")
        write_case(src, "zz-bad", routes="{nope")
        g = FakeGcs()
        with mock.patch.object(S, "Gcs", lambda bucket: g), self.assertRaises(ValueError):
            S.main(["--src", str(src)])
        self.assertEqual(g.sent, [])

    def test_dry_run_sends_nothing(self):
        src = self.tmp / "seed"
        write_case(src, "la-default")

        def no_bucket(bucket):
            raise AssertionError("no bucket on a dry run")
        with mock.patch.object(S, "Gcs", no_bucket):
            self.assertEqual(S.main(["--src", str(src), "--dry-run"]), 0)


if __name__ == "__main__":
    unittest.main()
