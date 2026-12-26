"""engine/captions.py against a fake vid2lang that speaks its Captions API contract (amended 2026-11-19): each status,
a failed translation, no speech and the other failures, 304 by version, 429 with Retry-After, the worker offline,
the budget, the package file and the manifest entry, tourd's step and the `stopvideos captions` command. No network.

    .venv\\Scripts\\python -m unittest tests.test_captions -v
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import captions as CP  # noqa: E402
from engine import stopvideos as SV  # noqa: E402

CUES = [{"i": k, "start": 10.0 * k, "end": 10.0 * k + 9, "original": f"Γραμμή {k}", "translated": f"Line {k}"} for k in range(10)]


def done(vid, version="v1", translation="done", spoken="el", cues=CUES):
    tr = {"status": translation, "model": "m", "machineTranslated": translation == "done"}
    cs = [dict(c, translated=None) if translation != "done" else dict(c) for c in cues]
    return {"videoId": vid, "lang": "en", "status": "done", "version": version, "worker": {"online": True},
            "failure": None, "spokenLanguage": spoken, "needsTranslation": spoken != "en", "source": "whisper_large_v3",
            "translation": tr, "title": {"original": "Πύργος Μούρτζινου", "translated": "Mourtzinos Tower" if translation == "done" else None},
            "description": {"original": "…", "translated": None}, "cues": cs}


def state(vid, st, online=True, failure=None):
    return {"videoId": vid, "lang": "en", "status": st, "version": None, "worker": {"online": online}, "failure": failure}


class Clock:
    def __init__(self):
        self.t = 1000.0
        self.slept = []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.slept.append(round(s, 2))
        self.t += s


class FakeV2L:
    """script: {video id: [answers, one per GET after the submit; the last repeats]}. An answer is a dict, or an
    int HTTP status. Records every request."""

    def __init__(self, script, submit_status=202, throttle_once=False):
        self.script, self.pos, self.requests = script, {}, []
        self.submitted, self.submit_status, self.throttle = [], submit_status, throttle_once

    def __call__(self, method, url, body, headers):
        self.requests.append((method, url, dict(headers)))
        assert headers["Authorization"] == "Bearer v2l_test"
        if self.throttle:
            self.throttle = False
            return 429, {"retry-after": "7"}, {"error": {"code": "rate_limited"}}
        if method == "POST":
            vid = body["videoId"]
            if body["lang"] != "en":
                return 400, {}, {"error": {"code": "invalid_request", "details": {"supported": ["en"]}}}
            self.submitted.append(vid)
            self.pos.setdefault(vid, 0)
            return self.submit_status, {}, state(vid, "queued")
        vid = url.split("/videos/")[1].split("/")[0]
        if vid not in self.pos:
            return 404, {}, {"error": {"code": "not_found"}}
        seq = self.script[vid]
        ans = seq[min(self.pos[vid], len(seq) - 1)]
        self.pos[vid] += 1
        if isinstance(ans, int):
            return ans, {}, None
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("ifNoneMatch", [None])[0]
        if ans.get("version") and ans["version"] in (headers.get("If-None-Match"), q):
            return 304, {"etag": ans["version"]}, None
        return 200, ({"etag": ans["version"]} if ans.get("version") else {}), ans


def client(fake, clock):
    return CP.Client(key="v2l_test", http=fake, sleep=clock.sleep, clock=clock)


class Status(unittest.TestCase):
    def test_mapping(self):
        f = lambda r, ok: state("a", "failed", failure={"reason": r, "message": "", "retryable": ok})  # noqa: E731
        self.assertEqual(CP.status_of(state("a", "queued")), "pending")
        self.assertEqual(CP.status_of(state("a", "running")), "pending")
        self.assertEqual(CP.status_of(done("a")), "ready")
        self.assertEqual(CP.status_of(done("a", translation="not_needed", spoken="en")), "ready")
        self.assertEqual(CP.status_of(done("a", translation="failed")), "untranslated")
        for reason in ("no_speech", "video_unavailable", "too_long"):
            self.assertEqual(CP.status_of(f(reason, False)), "none", reason)
        self.assertEqual(CP.status_of(f("transcription_failed", True)), "pending")
        self.assertIsNone(CP.status_of(None))


class Refresh(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_submit_poll_done(self):
        clock = Clock()
        fake = FakeV2L({"aaaaaaaaaaa": [state("aaaaaaaaaaa", "queued"), state("aaaaaaaaaaa", "running"), done("aaaaaaaaaaa")],
                        "bbbbbbbbbbb": [done("bbbbbbbbbbb", translation="failed")]})
        said = []
        res = CP.refresh(["aaaaaaaaaaa", "bbbbbbbbbbb", "aaaaaaaaaaa"], self.data, client(fake, clock), progress=said.append)
        self.assertEqual(res["status"], {"aaaaaaaaaaa": "ready", "bbbbbbbbbbb": "untranslated"})
        self.assertEqual(fake.submitted, ["aaaaaaaaaaa", "bbbbbbbbbbb"])   # each once, the duplicate dropped
        self.assertIn(15.0, clock.slept)                                   # the first poll after 15 s
        self.assertTrue(any("captions: 0 of 2 ready" in s or "1 of 2 ready" in s for s in said))
        self.assertEqual(CP.load(self.data, "aaaaaaaaaaa")["etag"], "v1")
        self.assertEqual(CP.summary(res), "captions for 2 video(s): 1 ready, 1 untranslated")

    def test_backoff_and_budget(self):
        clock = Clock()
        fake = FakeV2L({"aaaaaaaaaaa": [state("aaaaaaaaaaa", "running")]})
        res = CP.refresh(["aaaaaaaaaaa"], self.data, client(fake, clock), budget_s=600)
        self.assertEqual(res["status"], {"aaaaaaaaaaa": "pending"})
        polls = [s for s in clock.slept if s >= 15]
        self.assertEqual(polls[:4], [15.0, 30.0, 60.0, 120.0])
        self.assertTrue(all(p <= 120 for p in polls))
        self.assertLessEqual(clock.t - 1000.0, 600 + 5)
        self.assertIn("1 pending", CP.summary(res))

    def test_304_by_version_and_a_new_version(self):
        clock = Clock()
        fake = FakeV2L({"aaaaaaaaaaa": [done("aaaaaaaaaaa")]})
        CP.refresh(["aaaaaaaaaaa"], self.data, client(fake, clock))
        n = len(fake.requests)
        res = CP.refresh(["aaaaaaaaaaa"], self.data, client(fake, clock))
        self.assertEqual(res["status"], {"aaaaaaaaaaa": "ready"})
        self.assertEqual(len(fake.requests), n + 1)                       # one GET, no submit
        self.assertEqual(fake.requests[-1][2]["If-None-Match"], "v1")
        fake.script["aaaaaaaaaaa"] = [done("aaaaaaaaaaa", version="v2")]
        CP.refresh(["aaaaaaaaaaa"], self.data, client(fake, clock))
        self.assertEqual(CP.load(self.data, "aaaaaaaaaaa")["body"]["version"], "v2")

    def test_hosting_answers_200_for_an_unchanged_version(self):
        clock = Clock()
        fake = FakeV2L({"aaaaaaaaaaa": [done("aaaaaaaaaaa")]})
        CP.refresh(["aaaaaaaaaaa"], self.data, client(fake, clock))
        path = CP.cache_path(self.data, "aaaaaaaaaaa")
        before = path.stat().st_mtime_ns
        hosting = lambda m, u, b, h: fake(m, u, b, {k: v for k, v in h.items() if k != "If-None-Match"})
        res = CP.refresh(["aaaaaaaaaaa"], self.data, client(hosting, clock))
        self.assertEqual(res["status"], {"aaaaaaaaaaa": "ready"})
        self.assertEqual(path.stat().st_mtime_ns, before)                 # same version: the stored copy kept
        self.assertIn("ifNoneMatch=v1", fake.requests[-1][1])             # the query form, which Hosting keeps
        strict = lambda m, u, b, h: fake(m, u.split("&ifNoneMatch")[0], b, {k: v for k, v in h.items() if k != "If-None-Match"})
        res = CP.refresh(["aaaaaaaaaaa"], self.data, client(strict, clock))
        self.assertEqual(res["status"], {"aaaaaaaaaaa": "ready"})             # a plain 200, same version: still kept
        self.assertEqual(path.stat().st_mtime_ns, before)

    def test_429_waits_its_retry_after(self):
        clock = Clock()
        fake = FakeV2L({"aaaaaaaaaaa": [done("aaaaaaaaaaa")]}, throttle_once=True)
        res = CP.refresh(["aaaaaaaaaaa"], self.data, client(fake, clock))
        self.assertIn(7.0, clock.slept)
        self.assertEqual(res["status"], {"aaaaaaaaaaa": "ready"})

    def test_worker_offline_stops_waiting(self):
        clock = Clock()
        fake = FakeV2L({"aaaaaaaaaaa": [state("aaaaaaaaaaa", "queued", online=False)]})
        said = []
        res = CP.refresh(["aaaaaaaaaaa"], self.data, client(fake, clock), progress=said.append)
        self.assertEqual(res["status"], {"aaaaaaaaaaa": "pending"})
        self.assertTrue(res["waiting"])
        self.assertLess(clock.t - 1000.0, 120)                           # not the 20-minute budget
        self.assertTrue(any("waiting for the source" in s for s in said))
        self.assertIn("(waiting for the source)", CP.summary(res))

    def test_failures(self):
        clock = Clock()
        f = lambda vid, r, ok: state(vid, "failed", failure={"reason": r, "message": "", "retryable": ok})  # noqa: E731
        fake = FakeV2L({"aaaaaaaaaaa": [f("aaaaaaaaaaa", "no_speech", False)],
                        "bbbbbbbbbbb": [f("bbbbbbbbbbb", "transcription_failed", True), done("bbbbbbbbbbb")]})
        fake.pos = {"aaaaaaaaaaa": 0, "bbbbbbbbbbb": 0}                   # both submitted before
        res = CP.refresh(["aaaaaaaaaaa", "bbbbbbbbbbb"], self.data, client(fake, clock))
        self.assertEqual(res["status"], {"aaaaaaaaaaa": "none", "bbbbbbbbbbb": "ready"})
        self.assertEqual(fake.submitted, ["bbbbbbbbbbb"])                 # the retryable one, again; never no_speech

    def test_no_key_and_refused_key(self):
        clock = Clock()
        with mock.patch.object(SV, "secret", side_effect=LookupError("VID2LANG_API_KEY is not set")):
            res = CP.refresh(["aaaaaaaaaaa"], self.data, CP.Client(http=lambda *a: self.fail("no call"), sleep=clock.sleep, clock=clock))
        self.assertEqual(res["notes"], ["captions: no vid2lang key"])
        res = CP.refresh(["aaaaaaaaaaa"], self.data, client(lambda *a: (401, {}, {"error": {"code": "unauthenticated"}}), clock))
        self.assertEqual(res["notes"], ["captions: vid2lang refused the key (401)"])


class Package(unittest.TestCase):
    def test_file_clipped_to_the_window(self):
        f = CP.package_file(done("aaaaaaaaaaa"), 30.0, 50.0)
        self.assertEqual([c["start"] for c in f["cues"]], [20.0, 30.0, 40.0, 50.0])   # 25..55 overlapped
        self.assertEqual(set(f["cues"][0]), {"start", "end", "original", "translated"})
        self.assertEqual((f["videoId"], f["lang"], f["spokenLanguage"], f["source"], f["machineTranslated"], f["version"]),
                         ("aaaaaaaaaaa", "en", "el", "whisper_large_v3", True, "v1"))
        self.assertEqual(f["title"]["translated"], "Mourtzinos Tower")
        self.assertEqual(len(CP.package_file(done("aaaaaaaaaaa"), 85.0, None)["cues"]), 2)

    def test_manifest_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            data, out = Path(tmp) / "data", Path(tmp) / "web"
            CP.save(data, "aaaaaaaaaaa", "en", done("aaaaaaaaaaa"), "v1")
            v = {"id": "aaaaaaaaaaa", "title": "Πύργος Μούρτζινου ξενάγηση", "startS": 0.0, "endS": 20.0}
            e = CP.manifest_entry(data, v, out, "stops/0/v0.captions.en.json")
            self.assertEqual(e, {"lang": "en", "path": "stops/0/v0.captions.en.json", "version": "v1",
                                 "spokenLanguage": "el", "status": "ready"})
            # the YouTube title as vid2lang read it is the original
            self.assertEqual((v["lang"], v["title"], v["titleOriginal"]), ("el", "Mourtzinos Tower", "Πύργος Μούρτζινου"))
            self.assertEqual(len(json.loads((out / e["path"]).read_text(encoding="utf-8"))["cues"]), 3)
            CP.save(data, "bbbbbbbbbbb", "en", state("bbbbbbbbbbb", "queued"), None)
            self.assertEqual(CP.manifest_entry(data, {"id": "bbbbbbbbbbb"}, out, "x.json"),
                             {"lang": "en", "path": None, "version": None, "spokenLanguage": None, "status": "pending"})
            CP.save(data, "ccccccccccc", "en", done("ccccccccccc", translation="failed"), "v1")
            self.assertEqual(CP.manifest_entry(data, {"id": "ccccccccccc"}, out, "y.json")["status"], "untranslated")
            self.assertIsNone(CP.manifest_entry(data, {"id": "ddddddddddd"}, out, "z.json"))

    def test_manifest_fields_viewer_language(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            CP.save(data, "aaaaaaaaaaa", "en", done("aaaaaaaaaaa"), "v1")
            doc = {"stops": [{"stopId": "s1", "videos": [{"id": "aaaaaaaaaaa", "title": "x", "startS": 0}], "videoDefault": 0}]}
            f = SV.manifest_fields(doc, {"id": "s1"}, 0, data, None)
            self.assertEqual(f["videos"][0]["captions"]["status"], "ready")
            f = SV.manifest_fields({**doc, "viewerLang": "el"}, {"id": "s1"}, 0, data, None)
            self.assertNotIn("captions", f["videos"][0])                   # vid2lang translates into English only


class Tourd(unittest.TestCase):
    def step(self, lang="en", fn=None):
        from engine import tourd as T
        from tests.test_tourd import FakeFirestore, new_request, runner
        with tempfile.TemporaryDirectory() as tmp:
            shared = Path(tmp) / "shared"
            (shared / "data" / "videos").mkdir(parents=True)
            (shared / "data" / "videos" / "t-slug.json").write_text(json.dumps(
                {"format": SV.FORMAT, "stops": [{"stopId": "s1", "videos": [{"id": "aaaaaaaaaaa"}, {"id": "bbbbbbbbbbb"}]}]}), encoding="utf-8")
            fs = FakeFirestore()
            new_request(fs)
            r = runner(fs, tmp, shared=shared)
            r.captions_fn = fn
            job = T.Job(r, fs.get("tourRequests/req1"))
            stages = [{"key": "videos", "label": "Stop videos", "state": "done", "detail": "1 of 1 stops with a default video"}]
            r.captions_step(job, stages, lambda k, **kw: stages[0].update(kw), "t-slug", {"lang": lang})
            return stages[0]["detail"]

    def test_step_notes(self):
        got = []
        d = self.step(fn=lambda ids, data, **kw: got.append(ids) or {"status": {"aaaaaaaaaaa": "ready", "bbbbbbbbbbb": "pending"},
                                                                     "notes": [], "waiting": True})
        self.assertEqual(got, [["aaaaaaaaaaa", "bbbbbbbbbbb"]])
        self.assertEqual(d, "1 of 1 stops with a default video; captions for 2 video(s): 1 ready, 1 pending (waiting for the source)")
        self.assertEqual(self.step(lang="el", fn=lambda *a, **k: self.fail("not submitted")),
                         "1 of 1 stops with a default video; captions: vid2lang translates into English only")
        self.assertEqual(self.step(fn=lambda *a, **k: 1 / 0),
                         "1 of 1 stops with a default video; captions: ZeroDivisionError: division by zero")


class Command(unittest.TestCase):
    def test_captions_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            slug = "t-slug"
            pkg = data / "packages" / f"{slug}-streetview"
            pkg.mkdir(parents=True)
            (pkg / "package.json").write_text(json.dumps({"rail": {"slug": slug, "stops": [{"id": "s1", "title": "A", "s": 5}]}}),
                                              encoding="utf-8")
            web = data / "web" / slug
            web.mkdir(parents=True)
            (web / "manifest.json").write_text(json.dumps({"stops": [{"i": 0, "title": "A", "videos": []}]}), encoding="utf-8")
            (data / "videos").mkdir(parents=True)
            (data / "videos" / f"{slug}.json").write_text(json.dumps(
                {"format": SV.FORMAT, "viewerLang": "en", "stops": [{"stopId": "s1", "title": "A", "videoDefault": 0,
                                                "videos": [{"id": "aaaaaaaaaaa", "title": "Πύργος", "startS": 0, "endS": 25}]}]}),
                encoding="utf-8")
            clock = Clock()
            fake = FakeV2L({"aaaaaaaaaaa": [done("aaaaaaaaaaa")]})
            ups = []
            out = SV.captions_command(f"{slug}-streetview", data, wait_s=60, client=client(fake, clock), upload_fn=lambda s: ups.append(s) or {"rc": 0})
            self.assertEqual(out["status"], {"aaaaaaaaaaa": "ready"})
            self.assertEqual(ups, [slug])
            man = json.loads((web / "manifest.json").read_text(encoding="utf-8"))
            v = man["stops"][0]["videos"][0]
            self.assertEqual(v["captions"], {"lang": "en", "path": "stops/0/v0.captions.en.json", "version": "v1",
                                             "spokenLanguage": "el", "status": "ready"})
            self.assertEqual((v["title"], v["titleOriginal"], v["lang"]), ("Mourtzinos Tower", "Πύργος Μούρτζινου", "el"))
            self.assertTrue((web / "stops" / "0" / "v0.captions.en.json").exists())


if __name__ == "__main__":
    unittest.main()
