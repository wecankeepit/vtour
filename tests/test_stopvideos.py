"""engine/stopvideos.py: the stop-video shape, its cache, and what reaches the web manifest.

    .venv\\Scripts\\python -m unittest tests.test_stopvideos -v
"""
from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import stopvideos as SV  # noqa: E402
from engine import webexport  # noqa: E402
from tests.test_tourgen import rail  # noqa: E402

KEYS = {"provider", "id", "url", "title", "channel", "durationS", "startS", "endS", "score", "aboutShare", "why", "rank",
        "thumb"}
REAL_FETCH_THUMB = SV.fetch_thumb
SV.fetch_thumb = lambda data, video_id, http=None: None  # no test fetches a real thumbnail (the Thumbs tests use the real one)
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 100


def vid(i, **kw):
    return {"id": f"vid{i}", "title": f"Video {i}", "channel": "Chan", "durationS": 300, "startS": 12, "endS": 200,
            "score": 0.9 - i / 10, "aboutShare": 0.8, "why": "about the place", **kw}


class Shape(unittest.TestCase):
    def test_clean_video(self):
        v = SV.clean_video(vid(1, score=7, aboutShare=-1, startS="x", endS=5, title="t" * 500), 1)
        self.assertEqual(set(v), KEYS)
        self.assertEqual((v["score"], v["aboutShare"], v["startS"], v["rank"]), (1.0, 0.0, 0.0, 1))
        self.assertEqual(v["url"], "https://www.youtube.com/watch?v=vid1")
        self.assertEqual(len(v["title"]), 200)
        self.assertEqual(v["endS"], 5.0)
        self.assertIsNone(SV.clean_video(vid(2, startS=50, endS=40), 1)["endS"])  # an end before the start: play on

    def test_stop_entry_top3_and_default(self):
        e = SV.stop_entry("wp-1", "Place", [vid(i) for i in range(5)], True)
        self.assertEqual([v["rank"] for v in e["videos"]], [1, 2, 3])
        self.assertEqual(e["videoDefault"], 0)
        self.assertIsNone(SV.stop_entry("wp-1", "Place", [vid(1)], False)["videoDefault"])
        self.assertIsNone(SV.stop_entry("wp-1", "Place", [], True)["videoDefault"])

    def test_cache_and_manifest_fields(self):
        with tempfile.TemporaryDirectory() as d:
            data = Path(d)
            SV.write_videos(data, "a-to-b", [SV.stop_entry("wp-1", "Corner", [vid(1), vid(2)], True),
                                             SV.stop_entry("wp-2", "Park", [vid(3)], False)])
            doc = SV.load_videos(data, "a-to-b")
            self.assertEqual(doc["format"], SV.FORMAT)
            by_id = SV.manifest_fields(doc, {"id": "wp-1", "title": "anything"}, 0)
            self.assertEqual([v["id"] for v in by_id["videos"]], ["vid1", "vid2"])
            self.assertEqual(by_id["videoDefault"], 0)
            by_title = SV.manifest_fields(doc, {"title": "Park"}, 1)
            self.assertEqual((len(by_title["videos"]), by_title["videoDefault"]), (1, None))
            self.assertEqual(SV.manifest_fields(doc, {"id": "wp-9", "title": "Other"}, 2), {"videos": [], "videoDefault": None})
            self.assertEqual(SV.manifest_fields(None, {"id": "wp-1"}, 0), {"videos": [], "videoDefault": None})

    def test_no_source_skips(self):
        self.assertEqual(SV.run_stage([{"id": "wp-1", "title": "Corner"}], "a-to-b"), ("skipped", "no video source"))


class Thumbs(unittest.TestCase):
    def test_fetch(self):
        with tempfile.TemporaryDirectory() as d:
            calls = []
            http = lambda url: calls.append(url) or (200, JPEG)  # noqa: E731
            self.assertEqual(REAL_FETCH_THUMB(Path(d), "AAAAAAAAAAA", http), "thumbs/AAAAAAAAAAA.jpg")
            self.assertEqual(calls, ["https://i.ytimg.com/vi/AAAAAAAAAAA/hqdefault.jpg"])
            self.assertEqual(REAL_FETCH_THUMB(Path(d), "AAAAAAAAAAA", http), "thumbs/AAAAAAAAAAA.jpg")
            self.assertEqual(len(calls), 1)                                     # fetched once
            self.assertIsNone(REAL_FETCH_THUMB(Path(d), "BBBBBBBBBBB", lambda u: (404, b"")))
            self.assertIsNone(REAL_FETCH_THUMB(Path(d), "CCCCCCCCCCC", lambda u: (200, b"<html>")))  # not a JPEG
            self.assertIsNone(REAL_FETCH_THUMB(Path(d), "../../etc", http))      # not a video id
            self.assertIsNone(REAL_FETCH_THUMB(Path(d), "DDDDDDDDDDD", lambda u: 1 / 0))

    def test_copied_into_the_package_best_first(self):
        with tempfile.TemporaryDirectory() as d:
            data, out = Path(d) / "data", Path(d) / "web"
            (data / "videos" / "thumbs").mkdir(parents=True)
            (data / "videos" / "thumbs" / "vid1.jpg").write_bytes(JPEG)
            entry = SV.stop_entry("wp-1", "Corner", [vid(1, thumbFile="thumbs/vid1.jpg"), vid(2), vid(3, thumbFile="thumbs/gone.jpg")], True)
            self.assertEqual([v["rank"] for v in entry["videos"]], [1, 2, 3])
            SV.write_videos(data, "a-to-b", [entry])
            f = SV.manifest_fields(SV.load_videos(data, "a-to-b"), {"id": "wp-1"}, 2, data, out)
            self.assertEqual([v["rank"] for v in f["videos"]], [1, 2, 3])
            self.assertEqual([v["score"] for v in f["videos"]], sorted([v["score"] for v in f["videos"]], reverse=True))
            self.assertEqual([v["thumb"] for v in f["videos"]], ["stops/2/v0.jpg", None, None])
            self.assertEqual((out / "stops" / "2" / "v0.jpg").read_bytes(), JPEG)
            self.assertTrue(all("thumbFile" not in v for v in f["videos"]))
            self.assertTrue(all(set(v) == KEYS for v in f["videos"]))


class Manifest(unittest.TestCase):
    def build(self, with_videos: bool):
        with tempfile.TemporaryDirectory() as d:
            data = Path(d)
            pdir = data / "packages" / "a-to-b-streetview"
            (pdir / "panos").mkdir(parents=True)
            r = rail()
            panos = []
            for i, s in enumerate([0.0, 6.0, 12.0]):
                cv2.imwrite(str(pdir / "panos" / f"p{i}.jpg"), np.full((64, 128, 3), 40 * i, np.uint8))
                panos.append({"id": f"p{i}", "file": f"panos/p{i}.jpg", "s": s, "lat": 39.29, "lon": -76.6,
                              "capturedAt": "2024-05", "width": 128})
            r["stops"] = [{"id": "wp-1", "title": "Corner", "s": 6.0, "lat": 39.29, "lon": -76.6}]
            (pdir / "package.json").write_text(json.dumps({"rail": r, "panos": panos}))
            if with_videos:
                (data / "videos" / "thumbs").mkdir(parents=True)
                (data / "videos" / "thumbs" / "vid1.jpg").write_bytes(JPEG)
                SV.write_videos(data, r["slug"], [SV.stop_entry("wp-1", "Corner", [vid(1, thumbFile="thumbs/vid1.jpg"), vid(2)], True)])
            with mock.patch("engine.audio.tts"), mock.patch("engine.audio.narrate_stops", return_value={}):
                out = webexport.export("a-to-b-streetview", data, None, {"panos", "steps", "manifest"}, drone=False)
            self.thumb_file = (out / "stops" / "0" / "v0.jpg").is_file()
            return json.loads((out / "manifest.json").read_text(encoding="utf-8"))

    def test_every_stop_has_the_fields(self):
        st = self.build(False)["stops"][0]
        self.assertEqual((st["videos"], st["videoDefault"]), ([], None))
        st = self.build(True)["stops"][0]
        self.assertEqual([v["id"] for v in st["videos"]], ["vid1", "vid2"])
        self.assertEqual(st["videoDefault"], 0)
        self.assertEqual(set(st["videos"][0]), KEYS)
        self.assertEqual([v["thumb"] for v in st["videos"]], ["stops/0/v0.jpg", None])
        self.assertTrue(self.thumb_file)



# --- part (b): rules, ledgers, enrichment, judging, the stop pipeline ------------------------------------

from engine import videorules as VR  # noqa: E402

STOP = {"id": "wp-1", "title": "The Pagoda (Baltimore)", "lat": 39.2846, "lon": -76.5700,
        "sourceUrl": "https://en.wikipedia.org/wiki/The_Pagoda_(Baltimore)", "blurb": "A shopping centre."}
OTHER = {"id": "ebh-2", "title": "Amos Fuller's Harbor Road House", "lat": 39.28, "lon": -76.58}


def item(vid, title, dur="PT8M", embeddable=True, live="none", desc="", views=5000, channel="ch1", geo=None, privacy="public"):
    it = {"id": vid, "snippet": {"title": title, "description": desc, "channelId": channel, "channelTitle": "Some Channel",
                                 "liveBroadcastContent": live},
          "contentDetails": {"duration": dur}, "statistics": {"viewCount": str(views)},
          "status": {"embeddable": embeddable, "privacyStatus": privacy}}
    if geo:
        it["recordingDetails"] = {"location": {"latitude": geo[0], "longitude": geo[1]}}
    return it


class Rules(unittest.TestCase):
    def test_place_part(self):
        self.assertEqual(VR.place_part("John Dos Passos at the Peabody Library"), "Peabody Library")
        self.assertEqual(VR.place_part("Baltimore's Inner Harbor"), "Inner Harbor")
        self.assertEqual(VR.place_part("Amos Fuller's Harbor Road House"), "")   # a two-word possessor
        self.assertEqual(VR.place_part("Battle Monument"), "")
        self.assertTrue(VR.title_names("George Peabody Library: The Cathedral of Books",
                                       VR.stop_names("John Dos Passos at the Peabody Library")))
        self.assertTrue(VR.title_names("BALTIMORE INNER HARBOR // Things to do", VR.stop_names("Baltimore's Inner Harbor")))
        self.assertIn("the place: Peabody Library", SV.judge_prompt({"title": "John Dos Passos at the Peabody Library",
                                                                     "lat": 39.3, "lon": -76.6}, "Baltimore, Maryland"))

    def test_names_and_titles(self):
        n = VR.stop_names("The Pagoda (Baltimore)")
        self.assertEqual(n, ["the pagoda", "pagoda"])
        self.assertTrue(VR.title_names("Inside THE PAGODA, Baltimore's old insurance HQ", n))
        self.assertFalse(VR.title_names("Canton walking tour", n))
        t = VR.stop_names("Amos Fuller's Harbor Road House")
        self.assertIn("amos fuller house", t)
        self.assertTrue(VR.title_names("The Amos Fuller House, Baltimore", t))
        self.assertEqual(VR.normalize_text("Café & Bar — McHenry's"), "cafe and bar mchenry s")

    def test_gate(self):
        n = VR.stop_names("The Pagoda (Baltimore)")
        self.assertIsNone(VR.gate(item("a", "The Pagoda history"), n))
        self.assertEqual(VR.gate(item("a", "The Pagoda", embeddable=False), n), "not embeddable")
        self.assertEqual(VR.gate(item("a", "The Pagoda", dur="PT45S"), n), "short")
        self.assertEqual(VR.gate(item("a", "The Pagoda #shorts", dur="PT2M"), n), "short")
        self.assertEqual(VR.gate(item("a", "The Pagoda", live="live"), n), "live")
        self.assertEqual(VR.gate(item("a", "Canton walk"), n), "title does not name the place")
        self.assertEqual(VR.gate(item("a", "Apartments at The Pagoda"), n), "incidental title")
        self.assertEqual(VR.gate(item("a", "The Pagoda", privacy="unlisted"), n), "not public")

    def test_kind_duration_chapters(self):
        self.assertEqual(VR.kind_of("Walking tour of Canton 4K", ""), "tour")
        self.assertEqual(VR.kind_of("Shooting near mall", "WBAL-TV 11 Baltimore"), "news")
        self.assertEqual(VR.duration_seconds("PT1H2M3S"), 3723)
        self.assertTrue(VR.duration_seconds("x") != VR.duration_seconds("x"))  # NaN
        n = VR.stop_names("The Pagoda (Baltimore)")
        self.assertEqual(VR.chapter_start("0:00 Intro\n3:41 The Pagoda\n10:00 End", n), 221)

    def test_score_pair(self):
        n = VR.stop_names(STOP["title"])
        good = item("a", "The Pagoda: Baltimore history", desc="0:00 Intro\n1:10 The Pagoda\nThe Pagoda, the pagoda",
                    geo=(39.2846, -76.5700), views=100000)
        sp = VR.score_pair(good, STOP, n, [VR.stop_names(OTHER["title"])], ["Baltimore", "Maryland"],
                           {"title": "Baltimore Heritage", "description": "Baltimore history"})
        self.assertGreater(sp["score"], 0.85)
        self.assertTrue(sp["signals"]["channelLocal"])
        many = item("b", "The Pagoda and the Amos Fuller House: Canton tour")
        s2 = VR.score_pair(many, STOP, n, [VR.stop_names(OTHER["title"])], ["Baltimore"])
        self.assertIn("other stop", " ".join(s2["evidence"]))
        short = VR.score_pair(item("c", "The Pagoda", dur="PT90S"), STOP, n, [], [])
        self.assertIn("length factor 0.7", short["evidence"])


class Ledgers(unittest.TestCase):
    def test_units_cap_by_day(self):
        with tempfile.TemporaryDirectory() as d:
            now = [1_800_000_000.0]
            L = SV.UnitLedger(Path(d) / "u.json", cap=2, clock=lambda: now[0])
            L.spend(1)
            L.spend(1)
            with self.assertRaises(SV.CapReached):
                L.spend(1)
            now[0] += 86400
            L.spend(1)
            self.assertEqual(L.used(), 1)

    def test_spend_cap(self):
        with tempfile.TemporaryDirectory() as d:
            S = SV.SpendLedger(Path(d) / "s.json", cap=0.10)
            self.assertTrue(S.can(0.10))
            S.add({"usd": 0.07})
            self.assertFalse(S.can(0.05))
            self.assertAlmostEqual(S.total(), 0.07)

    def test_prices(self):
        from datetime import datetime, timezone
        self.assertAlmostEqual(SV.gemini_usd(1e6, 1e6, datetime(2026, 11, 17, tzinfo=timezone.utc)), 4.50)
        self.assertAlmostEqual(SV.gemini_usd(1e6, 1e6, datetime(2027, 1, 2, tzinfo=timezone.utc)), 9.00)
        self.assertLess(SV.judge_estimate_usd(600), 0.05)
        self.assertEqual(SV.judge_window(7200, 3000), (2940.0, 2940.0 + SV.MAX_JUDGE_S))
        self.assertEqual(SV.judge_window(600, 120), (0.0, 600.0))


class FakeYT:
    def __init__(self, items, channels=None):
        self.items, self.channels, self.calls = items, channels or {}, []

    def __call__(self, url, params):
        self.calls.append((url.rsplit("/", 1)[1], params["id"]))
        ids = params["id"].split(",")
        src = self.items if url.endswith("/videos") else self.channels
        return 200, {"items": [src[i] for i in ids if i in src]}


class FakeGemini:
    def __init__(self, verdicts, status=200):
        self.verdicts, self.status, self.calls = verdicts, status, []

    def __call__(self, url, body, headers):
        uri = body["contents"][0]["parts"][0]["fileData"]["fileUri"]
        self.calls.append((url, uri, headers, body))
        if self.status != 200:
            return self.status, {"error": {"message": "nope"}}
        vid = uri.rsplit("=", 1)[1]
        return 200, {"candidates": [{"content": {"parts": [{"text": json.dumps(self.verdicts[vid])}]}}],
                     "usageMetadata": {"promptTokenCount": 40000, "candidatesTokenCount": 300, "thoughtsTokenCount": 200}}


def verdict(subject, share, start=0, **kw):
    return {"subject": subject, "samePlace": True, "aboutShare": share, "startS": start, "endS": None,
            "reason": f"{subject} {share}", "disqualify": None, **kw}


class Clients(unittest.TestCase):
    def test_youtube_units_and_cache(self):
        with tempfile.TemporaryDirectory() as d:
            fake = FakeYT({f"v{i}": item(f"v{i}", "The Pagoda") for i in range(60)})
            yt = SV.YouTube(Path(d), key="YT-KEY", http=fake)
            got = yt.videos([f"v{i}" for i in range(60)])
            self.assertEqual(len(got), 60)
            self.assertEqual(len(fake.calls), 2)          # 50 + 10: two units
            self.assertEqual(yt.ledger.used(), 2)
            yt.videos(["v1", "v2"])
            self.assertEqual(len(fake.calls), 2)          # cached: no unit

    def test_gemini_request(self):
        fake = FakeGemini({"abc": verdict("subject", 0.8, 30)})
        g = SV.Gemini(key="GEM-KEY", http=fake, sleeps=())
        v, usage = g.judge("abc", STOP, "Baltimore, Maryland", (0.0, 600.0))
        url, uri, headers, body = fake.calls[0]
        self.assertNotIn("GEM-KEY", url)
        self.assertEqual(headers["x-goog-api-key"], "GEM-KEY")
        self.assertEqual(uri, "https://www.youtube.com/watch?v=abc")
        self.assertIn("gemini-3.8-flash", url)
        part = body["contents"][0]["parts"][0]
        self.assertEqual(part["mediaResolution"]["level"], "MEDIA_RESOLUTION_LOW")
        self.assertEqual(part["videoMetadata"]["fps"], SV.JUDGE_FPS)
        self.assertEqual(usage, {"inputTokens": 40000, "outputTokens": 500})
        self.assertEqual(v["subject"], "subject")
        with self.assertRaises(RuntimeError) as e:
            SV.Gemini(key="GEM-KEY", http=FakeGemini({}, status=403), sleeps=()).judge("abc", STOP, "", (0, 600))
        self.assertNotIn("GEM-KEY", str(e.exception))

    def test_secret_never_in_errors(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / ".env"
            f.write_text("YOUTUBE_API_KEY=abc123\nEMPTY=\n", encoding="utf-8")
            with mock.patch.object(SV, "SECRETS_ENV", f):
                self.assertEqual(SV.secret("YOUTUBE_API_KEY"), "abc123")
                with self.assertRaises(LookupError) as e:
                    SV.secret("EMPTY")
                self.assertNotIn("abc123", str(e.exception))


class Combine(unittest.TestCase):
    def test_kind_never_default(self):
        for kind in ("news incident", "advert", "personal event"):
            score, ok = SV.combine(0.9, verdict("subject", 0.95, kind=kind))
            self.assertFalse(ok, kind)
            self.assertLess(score, SV.combine(0.9, verdict("subject", 0.95, kind="history"))[0])
        self.assertTrue(SV.combine(0.9, verdict("subject", 0.95, kind="visitor guide"))[1])
        self.assertIn("kind", SV.JUDGE_SCHEMA["required"])

    def test_bar(self):
        self.assertEqual(SV.combine(0.8, verdict("subject", 0.9)), (round(0.35 * 0.8 + 0.65 * 0.95, 3), True))
        self.assertFalse(SV.combine(0.8, verdict("passing mention", 0.05))[1])
        self.assertFalse(SV.combine(0.8, verdict("subject", 0.3))[1])               # under half the video
        self.assertEqual(SV.combine(0.8, verdict("subject", 0.9, samePlace=False)), (0.0, False))
        self.assertEqual(SV.combine(0.8, verdict("subject", 0.9, disqualify="advert")), (0.0, False))
        self.assertEqual(SV.combine(0.8, None), (0.48, False))                      # unjudged: never the default


class Pipeline(unittest.TestCase):
    ITEMS = {
        "about": item("about", "The Pagoda Baltimore: the history of an insurance headquarters", dur="PT9M",
                      desc="0:00 Intro\n0:40 The Pagoda", views=20000, geo=(39.2846, -76.5700)),
        "vlog": item("vlog", "Canton day trip! Pagoda, Boston Street and more", dur="PT22M"),
        "tour": item("tour", "The Pagoda and Canton walking tour 4K", dur="PT31M"),
        "short": item("short", "The Pagoda #shorts", dur="PT40S"),
        "noembed": item("noembed", "The Pagoda tour", embeddable=False),
        "other": item("other", "Pagoda of the US Capitol", dur="PT12M"),
        "nameless": item("nameless", "Baltimore walking tour", dur="PT15M"),
    }
    VERDICTS = {"about": verdict("subject", 0.9, 40), "vlog": verdict("passing mention", 0.1, 300),
                "tour": verdict("major part", 0.4, 120), "other": verdict("subject", 0.9, samePlace=False)}

    def run_stop(self, d, no_gem=False, cap=2.0):
        disc = lambda stop, qs: [{"id": i} for i in ["vlog", "tour", "short", "noembed", "other", "nameless", "about"]]  # noqa: E731
        yt = SV.YouTube(Path(d), key="k", http=FakeYT(self.ITEMS))
        gem = None if no_gem else SV.Gemini(key="g", http=FakeGemini(self.VERDICTS), sleeps=())
        spend = SV.SpendLedger(Path(d) / "spend.json", cap=cap)
        e = SV.videos_for_stop(STOP, [OTHER], "Baltimore, Maryland", ["Baltimore", "Maryland"], Path(d), disc, yt, gem,
                               spend, log=lambda *a: None)
        return e, gem, spend

    def test_default_is_the_video_about_the_place(self):
        with tempfile.TemporaryDirectory() as d:
            e, gem, spend = self.run_stop(d)
            self.assertEqual(e["videos"][0]["id"], "about")
            self.assertEqual(e["videoDefault"], 0)
            self.assertEqual(e["videos"][0]["startS"], 40.0)
            ids = [v["id"] for v in e["videos"]]
            self.assertNotIn("other", ids)                 # the Capitol's pagoda: judged another place
            self.assertEqual(e["out"]["short"], "short")
            self.assertEqual(e["out"]["noembed"], "not embeddable")
            self.assertEqual(e["out"]["nameless"], "title does not name the place")
            self.assertLess(ids.index("tour"), ids.index("vlog") if "vlog" in ids else 99)
            self.assertEqual(len(gem.http.calls), 4)       # the four that passed the rules
            self.assertGreater(spend.total(), 0)
            # A re-Go: nothing judged again (the stop's cache), the same answer.
            e2, gem2, _ = self.run_stop(d)
            self.assertEqual(len(gem2.http.calls), 0)
            self.assertEqual(e2["videos"], e["videos"])

    def test_start_and_length(self):
        with tempfile.TemporaryDirectory() as d:
            items = {"walk": item("walk", "The Pagoda walk 4K", dur="PT49M"), "lect": item("lect", "The Pagoda lecture", dur="PT39M"),
                     "short": item("short", "The Pagoda film", dur="PT5M")}
            verdicts = {"walk": verdict("subject", 1.0, 2635, kind="walking tour"),
                        "lect": verdict("subject", 0.95, 88, kind="history"),
                        "short": verdict("subject", 1.0, 0, kind="architecture")}
            disc = lambda stop, qs: [{"id": i} for i in items]  # noqa: E731
            e = SV.videos_for_stop(STOP, [], "Baltimore, Maryland", ["Baltimore"], Path(d), disc,
                                   SV.YouTube(Path(d), key="k", http=FakeYT(items)),
                                   SV.Gemini(key="g", http=FakeGemini(verdicts), sleeps=()),
                                   SV.SpendLedger(Path(d) / "s.json"), log=lambda *a: None)
            by = {v["id"]: v for v in e["videos"]}
            self.assertEqual(by["walk"]["startS"], 0.0)   # share 1.0 cannot start at 43:55
            self.assertEqual(by["lect"]["startS"], 88.0)  # share 0.95 of 39 min may start at 1:28
            self.assertEqual(e["videos"][0]["id"], "short")  # the 5-minute film over the long ones

    def test_cap_stops_judging(self):
        with tempfile.TemporaryDirectory() as d:
            e, gem, spend = self.run_stop(d, cap=0.05)    # one call's estimate x1.5 fits; then the cap
            self.assertLessEqual(spend.total(), 0.05)
            self.assertLess(len(gem.http.calls), 4)

    def test_no_spend_has_no_default(self):
        with tempfile.TemporaryDirectory() as d:
            e, gem, spend = self.run_stop(d, no_gem=True)
            self.assertIsNone(e["videoDefault"])
            self.assertTrue(e["videos"])
            self.assertEqual(spend.total(), 0)

    def reader(self, **over):
        words = {"about": ("subject", 0.9), "vlog": ("passing mention", 0.1), "tour": ("major part", 0.4), "other": ("subject", 0.9)}

        class Api:
            model, asked = "bloomwinnow", []

            def ask(self, prompt, schema=None, max_out=0):
                self.asked.append(prompt)
                titles = re.findall(r"=== VIDEO \d+ ===\nTitle: (.*)", prompt)
                ids = [next(k for k, it in Pipeline.ITEMS.items() if it["snippet"]["title"] == t) for t in titles]
                return json.dumps({"videos": [{"i": i, "subject": words[v][0], "aboutShare": words[v][1], "kind": "history",
                                               "samePlace": v != "other", "reason": f"words of {v}", "aiGenerated": False}
                                              for i, v in enumerate(ids)]}), 0, 0
        return SV.Reader(Api())

    def test_judged_from_words_then_the_best_watched(self):
        class Watcher:
            seen = []

            def judge(self, vid, stop, place, window, words):
                self.seen.append(vid)
                return {**words, "startS": 55}
        with tempfile.TemporaryDirectory() as d:
            data, gem, w = Path(d), self.reader(), Watcher()
            disc = lambda stop, qs: [{"id": i} for i in ["vlog", "tour", "short", "other", "about"]]  # noqa: E731
            go = lambda **kw: SV.run_stage([STOP], "s", data, discover=disc, yt=SV.YouTube(data, key="k", http=FakeYT(self.ITEMS)),  # noqa: E731
                                           gem=gem, display_names=["X, Baltimore, Maryland"], log=lambda *a: None, **kw)
            go()
            v = SV.load_videos(data, "s")["stops"][0]
            self.assertEqual((v["videos"][0]["id"], v["videoDefault"], v["videos"][0]["startS"]), ("about", 0, 40.0))   # its chapter
            self.assertNotIn("other", [x["id"] for x in v["videos"]])
            self.assertEqual(len(gem.api.asked), 1)                  # one question for the whole stop
            self.assertNotIn("startS", gem.api.asked[0])
            self.assertIn(", 1 watched", go(watcher=w)[1])
            self.assertEqual((w.seen, len(gem.api.asked)), (["about"], 1))
            self.assertEqual(SV.load_videos(data, "s")["stops"][0]["videos"][0]["startS"], 55.0)

    def test_a_watcher_takes_away_and_never_adds(self):
        class Api:
            def watch(self, url, window, prompt, schema):
                return json.dumps({"seen": [{"s": 1, "what": "a sign"}], "namedAtS": None, "otherTown": None, "disqualify": None,
                                   "aiGenerated": False, "spokenLang": None, **self.over})
        api = Api()
        words = {"subject": "major part", "aboutShare": 0.4, "samePlace": True, "aiGenerated": False, "startS": 0}
        see = lambda w=words, **over: (setattr(api, "over", over), SV.Watcher(api).judge("v", STOP, "Baltimore", (0.0, 600.0), w))[1]  # noqa: E731
        self.assertEqual(see(), words)
        self.assertEqual(see(namedAtS=43)["startS"], 40.0)
        self.assertEqual(see({**words, "startS": 120}, namedAtS=43)["startS"], 120)
        self.assertEqual(see(namedAtS=9000)["startS"], 0)
        self.assertFalse(see(otherTown="Rome")["samePlace"])
        self.assertEqual(see(disqualify="advertisement")["disqualify"], "advertisement")
        with self.assertRaises(RuntimeError):
            see(seen=[])

    def test_stage(self):
        with tempfile.TemporaryDirectory() as d:
            data = Path(d)
            (data / "videos").mkdir()
            (data / "videos" / "seeds.json").write_text(json.dumps({"wp-1": ["about", "vlog"]}), encoding="utf-8")
            with mock.patch.dict("os.environ", {"JE_VIDEO_SOURCE": "seeds"}):
                st, detail = SV.run_stage([STOP], "a-to-b", data, display_names=["X, Baltimore, Maryland, United States"],
                                          yt=SV.YouTube(data, key="k", http=FakeYT(self.ITEMS)),
                                          gem=SV.Gemini(key="g", http=FakeGemini(self.VERDICTS), sleeps=()), log=lambda *a: None)
            self.assertEqual(st, "done")
            self.assertIn("1 of 1 stops with a default video", detail)
            doc = SV.load_videos(data, "a-to-b")
            self.assertEqual(doc["stops"][0]["videos"][0]["id"], "about")
            self.assertEqual(doc["place"], "Baltimore, Maryland")
            self.assertLessEqual(doc["spendUsd"], SV.SPEND_CAP_USD)
            self.assertEqual(SV.run_stage([STOP], "a-to-b", data)[0], "skipped")  # no source configured




class FakeQueue:
    """onebrowser's side of the Firestore queue. `answers` is a list of envelopes (or None: never claimed) given to
    successive documents. Records every write and read, and has no query method: only reads by id are possible."""

    def __init__(self, answers):
        self.answers, self.docs, self.writes, self.reads = list(answers), {}, [], []

    def patch(self, path, fields, mask=None, update_time=None, exists=None):
        from engine.tourd import enc
        self.writes.append((path, {k: enc(v) for k, v in fields.items()}, exists))
        assert exists is False and path not in self.docs, "a finished document is never rewritten"
        resp = self.answers.pop(0) if self.answers else None
        self.docs[path] = {"fields": dict(fields), "resp": resp}
        return {"id": path.rsplit("/", 1)[1], "data": dict(fields), "updateTime": "t"}

    def get(self, path):
        self.reads.append(path)
        d = self.docs[path]
        data = dict(d["fields"])
        if d["resp"] is not None:
            data.update(status="done" if d["resp"].get("ok") else "error", response=d["resp"])
        return {"id": path.rsplit("/", 1)[1], "data": data, "updateTime": "t"}


def ok(*ids):
    return {"ok": True, "engine": "google_videos", "results": [
        {"position": k + 1, "url": f"https://www.youtube.com/watch?v={i}", "platform": "YouTube"} for k, i in enumerate(ids)]}


class OneBrowser(unittest.TestCase):
    def make(self, d, answers, enabled=True):
        t = [1_800_000_000.0]
        said = []
        q = FakeQueue(answers)
        ob = SV.OneBrowserDiscover(Path(d), fs=q, enabled=enabled, clock=lambda: t[0],
                                   sleep=lambda s: t.__setitem__(0, t[0] + s), progress=said.append,
                                   pace_file=Path(d) / "pace.json")
        return ob, q, t, said

    def test_own_queue_in_less_half_baked(self):
        with tempfile.TemporaryDirectory() as d:
            ob = SV.OneBrowserDiscover(Path(d), enabled=True)
            with mock.patch("engine.tourd.Firestore") as F:
                ob._fs()
            base = F.call_args[0][0]
            self.assertIn("/projects/your-project-id/databases/(default)/documents", base)
            self.assertNotIn("googlong", base)
            self.assertEqual(SV.ONEBROWSER_COLLECTION, "onebrowser/v1/requests")

    def test_switch(self):
        with tempfile.TemporaryDirectory() as d:
            ob, q, _, _ = self.make(d, [ok("AAAAAAAAAAA")], enabled=False)
            self.assertEqual(ob(STOP, ["The Pagoda Baltimore"]), [])
            self.assertEqual(q.writes, [])
            with mock.patch.dict("os.environ", {"JE_ONEBROWSER": ""}):
                self.assertIsNone(SV.default_discover(Path(d)))
                self.assertFalse(SV.OneBrowserDiscover(Path(d)).enabled)
            with mock.patch.dict("os.environ", {"JE_ONEBROWSER": "1"}):
                self.assertIsInstance(SV.default_discover(Path(d)), SV.OneBrowserDiscover)

    def test_document_shape_and_own_reads(self):
        with tempfile.TemporaryDirectory() as d:
            ob, q, _, _ = self.make(d, [ok("AAAAAAAAAAA", "BBBBBBBBBBB")])
            out = ob.search_one("The Pagoda Baltimore")
            self.assertEqual([o["id"] for o in out], ["AAAAAAAAAAA", "BBBBBBBBBBB"])
            path, f, exists = q.writes[0]
            rid = path.rsplit("/", 1)[1]
            self.assertTrue(path.startswith("onebrowser/v1/requests/vtour_"))
            self.assertIs(exists, False)
            self.assertEqual(f["requestId"], {"stringValue": rid})
            self.assertNotIn("client", f)                             # onebrowser knows who asked by the queue
            self.assertEqual(f["route"], {"stringValue": "videos"})
            self.assertEqual(f["status"], {"stringValue": "pending"})
            self.assertIn("stringValue", f["createdAt"])
            self.assertIn("stringValue", f["deadlineAt"])
            self.assertIn("timestampValue", f["expireAt"])           # a Timestamp: googlong's TTL policy reads it
            body = SV.json.loads(SV.json.dumps(f["body"]))["mapValue"]["fields"]
            params = body.pop("params")["mapValue"]["fields"]
            self.assertEqual({k: list(v.values())[0] for k, v in body.items()},
                             {"q": "The Pagoda Baltimore", "page": "1", "gl": "us", "hl": "en", "raw": False})
            self.assertEqual(params, {"accept_unlinked": {"booleanValue": True}})
            self.assertEqual(set(q.reads), {path})                    # only our own document, by id

    def test_rate_limited_waits_then_new_id(self):
        with tempfile.TemporaryDirectory() as d:
            ob, q, t, said = self.make(d, [{"ok": False, "error": {"code": "rate_limited", "retryAfterSec": 840}},
                                           ok("AAAAAAAAAAA")])
            t0 = t[0]
            out = ob.search_one("q1")
            self.assertEqual([o["id"] for o in out], ["AAAAAAAAAAA"])
            self.assertEqual(len(q.writes), 2)
            self.assertNotEqual(q.writes[0][0], q.writes[1][0])       # a new document, never the old one rewritten
            self.assertGreaterEqual(t[0] - t0, 840)
            self.assertTrue(any("waiting 14 min" in s for s in said), said)

    def test_challenge_stops_the_tour(self):
        with tempfile.TemporaryDirectory() as d:
            ob, q, _, _ = self.make(d, [{"ok": False, "error": {"code": "challenge", "retryAfterSec": 900}}, ok("A" * 11)])
            self.assertEqual(ob(STOP, ["a", "b", "c"]), [])
            self.assertTrue(ob.paused)
            self.assertEqual(len(q.writes), 1)
            self.assertEqual(ob.search_one("d"), [])
            self.assertEqual(len(q.writes), 1)                        # nothing more for this tour

    def test_timeout_one_retry_then_give_up(self):
        with tempfile.TemporaryDirectory() as d:
            ob, q, _, _ = self.make(d, [None, None, ok("A" * 11)])
            self.assertEqual(ob.search_one("q"), [])
            self.assertEqual(len(q.writes), 2)
            self.assertIn("timeout", ob.notes[0])

    def test_gap_and_rolling_hour(self):
        with tempfile.TemporaryDirectory() as d:
            ob, q, t, said = self.make(d, [ok("A" * 11)] * 25)
            stamps = []
            for i in range(21):
                ob.search_one(f"q{i}")
                stamps.append(t[0])
            at = SV.json.loads((Path(d) / "pace.json").read_text())["at"]
            gaps = [b - a for a, b in zip(at, at[1:])]
            self.assertTrue(all(g >= SV.ONEBROWSER_GAP_S for g in gaps))
            self.assertTrue(all(at[i + 20] - at[i] >= 3600 for i in range(len(at) - 20)))  # never 21 in an hour
            self.assertTrue(any("for a search slot" in s for s in said), said)
            # The clock is on disk: a new client (another tour) keeps to the same window.
            ob2, _, _, _ = self.make(d, [ok("B" * 11)])
            ob2.pace_file = Path(d) / "pace.json"
            ob2.clock = lambda: t[0]
            ob2.sleep = lambda s: t.__setitem__(0, t[0] + s)
            before = t[0]
            ob2.search_one("q-next")
            self.assertGreaterEqual(t[0] - before, SV.ONEBROWSER_GAP_S - 1e-6)

    def test_query_budget(self):
        with tempfile.TemporaryDirectory() as d:
            items = {f"v{i:010d}": item(f"v{i:010d}", "The Pagoda history") for i in range(12)}
            yt = SV.YouTube(Path(d), key="k", http=FakeYT(items))
            stop = {**STOP, "sourceUrl": "https://en.wikipedia.org/wiki/Pagoda_building_(Baltimore)"}
            # Two variants give 6 that pass the rules: no third search.
            ob, q, _, _ = self.make(d, [ok(*[f"v{i:010d}" for i in range(3)]), ok(*[f"v{i:010d}" for i in range(3, 6)])])
            SV.videos_for_stop(stop, [], "Baltimore, Maryland", ["Baltimore"], Path(d) / "a", ob, yt, None, None,
                               log=lambda *a: None)
            self.assertEqual(len(q.writes), 2)
            # Two variants give 2: the third variant is asked.
            ob, q, _, _ = self.make(d, [ok("v0000000006"), ok("v0000000007"), ok("v0000000008")])
            SV.videos_for_stop(stop, [], "Baltimore, Maryland", ["Baltimore"], Path(d) / "b", ob, yt, None, None,
                               log=lambda *a: None)
            self.assertEqual(len(q.writes), 3)
            self.assertEqual(len(SV.queries(stop, "Baltimore, Maryland")), 3)

    def test_one_variant_first_saves_queries_when_first_enough(self):
        with tempfile.TemporaryDirectory() as d:
            items = {f"v{i:010d}": item(f"v{i:010d}", "The Pagoda history") for i in range(6)}
            yt = SV.YouTube(Path(d), key="k", http=FakeYT(items))
            stop = {**STOP, "sourceUrl": "https://en.wikipedia.org/wiki/Pagoda_building_(Baltimore)"}
            ob, q, _, _ = self.make(d, [ok(*[f"v{i:010d}" for i in range(6)])])
            with mock.patch.dict("os.environ", {"JE_VIDEO_VARIANTS": "1"}):
                SV.videos_for_stop(stop, [], "Baltimore, Maryland", ["Baltimore"], Path(d) / "one", ob, yt, None, None,
                                   log=lambda *a: None)
            self.assertEqual(len(q.writes), 1)

    def test_parallel_discover_extracts_ids_only_and_fallback_handles_paced_and_offline(self):
        class FakeParallel:
            def __init__(self, responses):
                self.responses = list(responses)
                self.calls = []

            def search(self, objective, queries, mode="fast", max_results=10):
                self.calls.append((objective, queries, mode, max_results))
                return self.responses.pop(0)

        with tempfile.TemporaryDirectory() as d:
            fp = FakeParallel([
                {"ok": True, "results": [
                    {"url": "https://www.youtube.com/watch?v=AAAAAAAAAAA&t=5s", "excerpt": "should never be stored"},
                    {"url": "https://youtu.be/BBBBBBBBBBB", "description": "secret"},
                    {"url": "https://www.youtube.com/shorts/CCCCCCCCCCC"},
                    {"url": "https://en.wikipedia.org/wiki/Baltimore"},
                ]},
                {"ok": True, "results": [{"url": "https://www.youtube.com/watch?v=DDDDDDDDDDD"}]},
            ])
            pd = SV.ParallelVideoDiscover(Path(d), client=fp)
            res = pd.search_one("Mount Vernon Baltimore")
            self.assertEqual([r["id"] for r in res], ["AAAAAAAAAAA", "BBBBBBBBBBB", "CCCCCCCCCCC"])
            self.assertTrue(all(set(r.keys()) == {"id", "position", "query"} for r in res))
            self.assertEqual(fp.calls[0][2], "fast")

            # FallbackDiscover: when primary is paced past max_wait_s (all 20 hourly slots taken),
            # Parallel serves the query immediately with zero wait.
            now = 1_700_000_000.0
            pace = Path(d) / "pace-full.json"
            pace.write_text(json.dumps({"at": [now - 60 + i for i in range(SV.ONEBROWSER_PER_HOUR)]}), encoding="utf-8")
            ob = SV.OneBrowserDiscover(Path(d), fs=FakeQueue([]), enabled=True, clock=lambda: now,
                                       sleep=lambda s: (_ for _ in ()).throw(AssertionError("should not sleep")),
                                       pace_file=pace, max_wait_s=30.0)
            fb = SV.FallbackDiscover(ob, pd)
            out = fb.search_one("Peabody Library Baltimore")
            self.assertEqual([r["id"] for r in out], ["DDDDDDDDDDD"])
            self.assertEqual(fb.last_source, "parallel")
            self.assertEqual(fb.notes, [])

    def test_default_discover_redundancy_matrix(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.dict("os.environ", {"JE_ONEBROWSER": "1", "JE_PARALLEL": "1", "JE_VIDEO_SOURCE": ""}):
                self.assertIsInstance(SV.default_discover(Path(d)), SV.FallbackDiscover)
                self.assertIsInstance(SV.default_discover(Path(d), no_spend=True), SV.OneBrowserDiscover)
            with mock.patch.dict("os.environ", {"JE_ONEBROWSER": "", "JE_PARALLEL": "1", "JE_VIDEO_SOURCE": ""}):
                self.assertIsInstance(SV.default_discover(Path(d)), SV.ParallelVideoDiscover)
                self.assertIsNone(SV.default_discover(Path(d), no_spend=True))
            with mock.patch.dict("os.environ", {"JE_ONEBROWSER": "1", "JE_PARALLEL": "", "JE_VIDEO_SOURCE": "parallel"}):
                self.assertIsInstance(SV.default_discover(Path(d)), SV.ParallelVideoDiscover)

    def test_ai_generated_youtube_video_is_screened_out(self):
        good = {"subject": "subject", "kind": "history", "samePlace": True, "aboutShare": 0.9, "aiGenerated": False}
        slop = {**good, "aiGenerated": True}
        self.assertTrue(SV.combine(0.8, good)[1])
        self.assertEqual(SV.combine(0.8, slop), (0.0, False))
        self.assertIn("aiGenerated", SV.judge_prompt(STOP, "Baltimore, Maryland"))



class Attach(unittest.TestCase):
    def setup(self, d):
        data = Path(d)
        r = rail()
        r["stops"] = [{"id": "wp-2", "title": "Park", "s": 12.0, "lat": 39.29, "lon": -76.6},
                      {"id": "wp-1", "title": "Corner", "s": 6.0, "lat": 39.29, "lon": -76.6}]
        (data / "packages" / "a-to-b-streetview").mkdir(parents=True)
        (data / "packages" / "a-to-b-streetview" / "package.json").write_text(json.dumps({"rail": r, "panos": []}))
        web = data / "web" / r["slug"]
        web.mkdir(parents=True)
        man = {"format": "vtour-package/1", "slug": r["slug"], "title": "A to B", "drone": {"film": "drone/seg/"},
               "steps": [{"i": 0, "clip": "steps/000.mp4"}],
               "stops": [{"i": 0, "title": "Corner", "pano": 1, "narration": "narration/0.m4a"},
                         {"i": 1, "title": "Park", "pano": 2, "narration": None}]}
        (web / "manifest.json").write_text(json.dumps(man, indent=1))
        (data / "videos" / "thumbs").mkdir(parents=True)
        (data / "videos" / "thumbs" / "vid1.jpg").write_bytes(JPEG)
        SV.write_videos(data, r["slug"], [SV.stop_entry("wp-1", "Corner", [vid(1, thumbFile="thumbs/vid1.jpg"), vid(2)], True),
                                          SV.stop_entry("wp-2", "Park", [vid(3)], False)])
        return data, web, man

    def test_only_the_video_fields_change(self):
        with tempfile.TemporaryDirectory() as d:
            data, web, man = self.setup(d)
            new, changes = SV.attach("a-to-b-streetview", data)
            for k in man:
                if k != "stops":
                    self.assertEqual(new[k], man[k], k)              # drone, steps, title: untouched
            for a, b in zip(man["stops"], new["stops"]):
                self.assertEqual({k: v for k, v in b.items() if k not in ("videos", "videoDefault")}, a)
            self.assertEqual([v["id"] for v in new["stops"][0]["videos"]], ["vid1", "vid2"])
            self.assertEqual(new["stops"][0]["videoDefault"], 0)
            self.assertEqual(new["stops"][0]["videos"][0]["thumb"], "stops/0/v0.jpg")
            self.assertTrue((web / "stops" / "0" / "v0.jpg").is_file())
            self.assertEqual(([v["id"] for v in new["stops"][1]["videos"]], new["stops"][1]["videoDefault"]), (["vid3"], None))
            self.assertEqual(changes[0]["after"]["videos"], ["vid1", "vid2"])
            again, _ = SV.attach("a-to-b-streetview", data, new)
            self.assertEqual(again, new)                                 # idempotent

    def test_a_mismatched_manifest_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            data, web, man = self.setup(d)
            man["stops"][0]["title"] = "Somewhere else"
            with self.assertRaises(ValueError):
                SV.attach("a-to-b-streetview", data, man)
            with self.assertRaises(ValueError):
                SV.attach("a-to-b-streetview", data, {**man, "stops": man["stops"][:1]})


if __name__ == "__main__":
    unittest.main()


class RunForAPackage(unittest.TestCase):
    """`python -m engine.stopvideos run <package>`: the videos stage for a tour already packaged (a street or a
    drone-led one alike), then `attach` and upload."""

    def test_run_reads_the_rail_stops_in_route_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "packages" / "a-to-b-x-streetview"
            p.mkdir(parents=True)
            p.joinpath("package.json").write_text(json.dumps({"layout": "drone-led", "rail": {
                "slug": "a-to-b-x", "request": {"from": {"text": "Nafplio"}, "to": {"text": "Mystras"}},
                "stops": [{"id": "s2", "title": "Two", "s": 900.0, "lat": 37.0, "lon": 22.0},
                          {"id": "s1", "title": "One", "s": 100.0, "lat": 37.1, "lon": 22.1}]}}), encoding="utf-8")
            with mock.patch.object(SV, "run_stage", return_value=("done", "3 videos")) as rs:
                rc = SV._main(["run", "a-to-b-x-streetview", "--data", tmp])
            self.assertEqual(rc, 0)
            stops, slug = rs.call_args[0][:2]
            self.assertEqual(([s["id"] for s in stops], slug), (["s1", "s2"], "a-to-b-x"))
            self.assertEqual(rs.call_args.kwargs["display_names"], ["Nafplio", "Mystras"])
            self.assertFalse(rs.call_args.kwargs["no_spend"])
