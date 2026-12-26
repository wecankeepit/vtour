"""webupload's Cache-Control per object (engine/webupload.py): python -m unittest tests.test_webupload
No network: the Gcs request is a fake."""
import json
import unittest
from unittest import mock

from engine import webupload as WU

T = "tours/a-to-b/"


class CacheControl(unittest.TestCase):
    def test_json_revalidates(self):
        for rel in ("manifest.json", "drone/track.json", "inlay.json", "drone/seg/segments.json", "X/Y.JSON"):
            self.assertEqual(WU.cache_control(T + rel), "private, no-cache", rel)

    def test_media_keeps_a_day(self):
        for rel in ("panos/000.jpg", "panos-lo/000.jpg", "steps/001.mp4", "steps/001r.mp4", "drone/drone.mp4",
                    "drone/seg/init.mp4", "drone/seg/0007.m4s", "narration/0.m4a", "minimap.png", "thumb.jpg"):
            self.assertEqual(WU.cache_control(T + rel), "private, max-age=86400", rel)

    def test_upload_sends_the_header(self):
        g = WU.Gcs("bucket")
        sent = []

        def req(method, url, data=None, headers=None, timeout=600):
            sent.append((method, url, data))
            return 200, {"Location": "https://upload"}, b""
        with mock.patch.object(g, "req", side_effect=req), mock.patch("pathlib.Path.stat") as st, \
                mock.patch("pathlib.Path.read_bytes", return_value=b"{}"):
            st.return_value.st_size = 2
            from pathlib import Path
            g.upload(Path("manifest.json"), T + "manifest.json", "application/json")
        self.assertEqual(json.loads(sent[0][2])["cacheControl"], "private, no-cache")

    def test_set_cache_patches_metadata_only(self):
        g = WU.Gcs("bucket")
        with mock.patch.object(g, "req", return_value=(200, {}, b"{}")) as r:
            g.set_cache(T + "manifest.json", "private, no-cache")
        method, url, body = r.call_args[0][:3]
        self.assertEqual(method, "PATCH")
        self.assertIn("/storage/v1/b/bucket/o/tours%2Fa-to-b%2Fmanifest.json", url)
        self.assertNotIn("upload", url)
        self.assertEqual(json.loads(body), {"cacheControl": "private, no-cache"})


class Token(unittest.TestCase):
    """A 401 fetches a new token and sends the request once more (LA's inset upload, 2026-11-24)."""

    def gcs(self, codes):
        import io
        import urllib.error
        g = WU.Gcs("bucket")
        toks = iter(["t1", "t2", "t3"])
        auths = []

        def urlopen(rq, timeout=None):
            auths.append(rq.get_header("Authorization"))
            code = codes.pop(0)
            if code != 200:
                raise urllib.error.HTTPError(rq.full_url, code, "x", {}, io.BytesIO(b""))
            r = mock.MagicMock()
            r.__enter__.return_value = r
            r.status, r.headers, r.read.return_value = 200, {}, b"{}"
            return r
        tok = mock.patch.object(WU.Gcs, "token", lambda self: self._tok or setattr(self, "_tok", next(toks)) or self._tok)
        return g, auths, urlopen, tok

    def test_a_401_gets_a_new_token_once(self):
        g, auths, urlopen, tok = self.gcs([401, 200])
        with tok, mock.patch("urllib.request.urlopen", side_effect=urlopen):
            self.assertEqual(g.req("GET", "https://x")[0], 200)
        self.assertEqual(auths, ["Bearer t1", "Bearer t2"])

    def test_a_second_401_is_raised(self):
        import urllib.error
        g, auths, urlopen, tok = self.gcs([401, 401])
        with tok, mock.patch("urllib.request.urlopen", side_effect=urlopen), self.assertRaises(urllib.error.HTTPError):
            g.req("GET", "https://x")
        self.assertEqual(len(auths), 2)

    def test_other_errors_are_not_retried(self):
        import urllib.error
        g, auths, urlopen, tok = self.gcs([403])
        with tok, mock.patch("urllib.request.urlopen", side_effect=urlopen), self.assertRaises(urllib.error.HTTPError):
            g.req("GET", "https://x")
        self.assertEqual(len(auths), 1)


class ParallelUpload(unittest.TestCase):
    """upload_all: several objects at a time, the md5 skip, the manifest last, a token that runs out mid-run. No network:
    a fake Gcs for the loop, and the real Gcs over a fake urlopen for the token."""

    def setUp(self):
        import tempfile
        from pathlib import Path
        self._tmp = tempfile.TemporaryDirectory()
        self.src = Path(self._tmp.name)
        (self.src / "drone" / "seg").mkdir(parents=True)
        self.files = []
        for i in range(24):
            p = self.src / "drone" / "seg" / f"{i:04d}.m4s"
            p.write_bytes(b"x" * (10 + i))
            self.files.append(p)
        (self.src / "manifest.json").write_text("{}", encoding="utf-8")
        self.files.append(self.src / "manifest.json")

    def tearDown(self):
        self._tmp.cleanup()

    class Fake:
        def __init__(self, have=None, fail=()):
            import threading
            self.have, self.fail, self.order, self.lock = have or {}, set(fail), [], threading.Lock()
            self.now = self.peak = 0

        def meta(self, name):
            return self.have.get(name)

        def set_cache(self, name, cache):
            self.order.append(("cache", name))

        def upload(self, path, name, ctype):
            import time
            with self.lock:
                self.now += 1
                self.peak = max(self.peak, self.now)
            time.sleep(0.02)
            with self.lock:
                self.now -= 1
            if name in self.fail:
                import urllib.error
                raise urllib.error.HTTPError("u", 500, "boom", {}, None)
            self.order.append(("up", name))

    def quiet(self, g, **kw):
        return WU.upload_all(g, self.files, self.src, "t", sleep=lambda s: None, out=kw.pop("out", lambda m: None), **kw)

    def test_several_at_a_time_and_the_manifest_last(self):
        g = self.Fake()
        res = self.quiet(g, threads=6)
        self.assertEqual(res["uploaded"], 25)
        self.assertGreater(g.peak, 1)
        self.assertLessEqual(g.peak, 6)
        self.assertEqual(g.order[-1], ("up", "tours/t/manifest.json"))
        self.assertEqual(len([o for o in g.order if o[0] == "up"]), 25)

    def test_threads_is_the_cap(self):
        g = self.Fake()
        self.quiet(g, threads=1)
        self.assertEqual(g.peak, 1)

    def test_what_is_up_with_the_same_md5_is_skipped_and_a_cache_header_is_fixed_in_place(self):
        have = {}
        for p in self.files:
            n = f"tours/t/{p.relative_to(self.src).as_posix()}"
            have[n] = {"size": str(p.stat().st_size), "md5Hash": WU.md5_b64(p), "cacheControl": WU.cache_control(n),
                       "metadata": {"firebaseStorageDownloadTokens": "tok"}}
        stale = "tours/t/drone/seg/0003.m4s"
        have[stale]["cacheControl"] = "private, no-cache"
        gone = "tours/t/drone/seg/0004.m4s"
        have[gone]["md5Hash"] = "other"
        g = self.Fake(have)
        res = self.quiet(g, threads=4)
        self.assertEqual((res["uploaded"], res["recached"], res["skipped"]), (1, 1, 23))
        self.assertEqual(sorted(g.order), [("cache", stale), ("up", gone)])

    def test_a_failing_object_stops_the_manifest_and_a_rerun_finishes(self):
        bad = "tours/t/drone/seg/0007.m4s"
        g = self.Fake(fail=[bad])
        with self.assertRaises(SystemExit) as e:
            self.quiet(g, threads=4)
        self.assertIn("1 of 25", str(e.exception))
        self.assertNotIn(("up", "tours/t/manifest.json"), g.order)       # never advertised
        done = {}
        for p in self.files:
            n = f"tours/t/{p.relative_to(self.src).as_posix()}"
            if ("up", n) in g.order:
                done[n] = {"size": str(p.stat().st_size), "md5Hash": WU.md5_b64(p), "cacheControl": WU.cache_control(n),
                           "metadata": {"firebaseStorageDownloadTokens": "t"}}
        g2 = self.Fake(done)
        res = self.quiet(g2, threads=4)
        self.assertEqual(res["uploaded"], 2)                              # the one that failed, and the manifest
        self.assertEqual(g2.order[-1], ("up", "tours/t/manifest.json"))

    def test_progress_lines_count_up_to_the_total(self):
        lines = []
        self.quiet(self.Fake(), threads=4, progress=True, out=lines.append)
        prog = [m for m in lines if m.startswith("progress ")]
        self.assertEqual(len(prog), 25)
        self.assertEqual(prog[-1], "progress 25/25")

    def test_a_dropped_connection_is_tried_again(self):
        import urllib.error
        g = self.Fake()
        calls = {"n": 0}
        real = g.upload

        def flaky(path, name, ctype):
            calls["n"] += 1
            if calls["n"] <= 2:
                raise urllib.error.URLError("connection reset")
            return real(path, name, ctype)
        g.upload = flaky
        res = self.quiet(g, threads=1)
        self.assertEqual(res["uploaded"], 25)

    def test_the_token_running_out_mid_run_is_renewed_once_and_every_thread_goes_on(self):
        import io
        import threading
        import urllib.error
        g = WU.Gcs("bucket")
        issued, lock = [], threading.Lock()
        state = {"calls": 0}

        def fetch(self_):
            with lock:
                issued.append(f"t{len(issued) + 1}")
                return issued[-1]

        def urlopen(rq, timeout=None):
            with lock:
                state["calls"] += 1
                n = state["calls"]
            auth = rq.get_header("Authorization")
            if auth == "Bearer t1" and n > 20:       # the first token is refused after 20 requests (Baltimore, 23:42)
                raise urllib.error.HTTPError(rq.full_url, 401, "expired", {}, io.BytesIO(b""))
            if rq.get_method() == "GET":
                raise urllib.error.HTTPError(rq.full_url, 404, "none", {}, io.BytesIO(b""))
            r = mock.MagicMock()
            r.__enter__.return_value = r
            r.status, r.headers, r.read.return_value = 200, {"Location": "https://upload/x"}, b"{}"
            return r
        with mock.patch.object(WU.Gcs, "_fetch_token", fetch), mock.patch("urllib.request.urlopen", side_effect=urlopen):
            res = self.quiet(g, threads=6)
        self.assertEqual(res["uploaded"], 25)
        self.assertEqual(issued, ["t1", "t2"])        # renewed once, not once per thread
        self.assertGreater(state["calls"], 75)

    def test_a_token_that_cannot_be_fetched_stops_the_run_with_the_login_message(self):
        g = WU.Gcs("bucket")

        def fetch(self_):
            raise SystemExit("gcloud auth print-access-token failed: (run: gcloud auth login)")
        with mock.patch.object(WU.Gcs, "_fetch_token", fetch), self.assertRaises(SystemExit) as e:
            self.quiet(g, threads=3)
        self.assertIn("gcloud auth login", str(e.exception))

    def test_the_default_is_six_threads_and_the_cli_takes_a_number(self):
        self.assertEqual(WU.UPLOAD_THREADS, 6)
        import inspect
        self.assertIn("--threads", inspect.getsource(WU.main))


class ConditionalCreate(unittest.TestCase):
    def gcs(self, outcomes):
        import io
        import urllib.error
        g = WU.Gcs("bucket")
        seen = []

        def urlopen(rq, timeout=None):
            seen.append((rq.get_method(), rq.full_url, rq.data))
            code = outcomes.pop(0)
            if code != 200:
                raise urllib.error.HTTPError(rq.full_url, code, "x", {}, io.BytesIO(b""))
            r = mock.MagicMock()
            r.__enter__.return_value = r
            r.status, r.headers, r.read.return_value = 200, {}, b"{}"
            return r
        tok = mock.patch.object(WU.Gcs, "token", lambda self: "t")
        return g, seen, urlopen, tok

    def test_the_first_creator_wins_and_the_second_is_told_so(self):
        g, seen, urlopen, tok = self.gcs([200, 412])
        with tok, mock.patch("urllib.request.urlopen", side_effect=urlopen):
            self.assertTrue(g.create_if_absent("jobs/x/done/0007.json", b"{}"))
            self.assertFalse(g.create_if_absent("jobs/x/done/0007.json", b"{}"))
        self.assertIn("ifGenerationMatch=0", seen[0][1])
        self.assertIn("name=jobs%2Fx%2Fdone%2F0007.json", seen[0][1])

    def test_another_error_is_raised(self):
        import urllib.error
        g, seen, urlopen, tok = self.gcs([403])
        with tok, mock.patch("urllib.request.urlopen", side_effect=urlopen), self.assertRaises(urllib.error.HTTPError):
            g.create_if_absent("a", b"x")


if __name__ == "__main__":
    unittest.main()
