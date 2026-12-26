"""Tests for engine/stopdoc.py: fallback trigger, randomized surprise-factor style pool,
local Option B Nebula mini-doc rendering, VidontoClient, and OzorClient."""
from __future__ import annotations

import sys
import tempfile
import unittest
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import stopdoc as SD  # noqa: E402


def write_silence_wav(path: Path, seconds: float = 1.0, sr: int = 22050) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(b"\x00\x00" * int(seconds * sr))
    return path


class StopDocTests(unittest.TestCase):
    def test_needs_fallback_only_when_no_human_default_video(self):
        self.assertFalse(SD.needs_fallback({"videoDefault": 0, "videos": [{"id": "abc"}]}))
        self.assertTrue(SD.needs_fallback({"videoDefault": None, "videos": []}))
        self.assertTrue(SD.needs_fallback({"videos": []}))

    def test_available_and_assign_styles_randomizes_without_adjacent_repeats_and_caps_external(self):
        self.assertEqual(SD.available_styles(vidonto_key="", ozor_key=""), list(SD.LOCAL_STYLES))
        both = SD.available_styles(vidonto_key="qsv_test", ozor_key="sk_live_test")
        self.assertIn("vidonto", both)
        self.assertIn("ozor", both)
        stops = [{"id": f"s{i}"} for i in range(16)]
        picks = SD.assign_styles(stops, both, seed=42, max_vidonto=3, max_ozor=2)
        self.assertEqual(len(picks), 16)
        self.assertLessEqual(picks.count("vidonto"), 3)
        self.assertLessEqual(picks.count("ozor"), 2)
        for a, b in zip(picks, picks[1:]):
            self.assertNotEqual(a, b)

    def test_render_local_doc_two_host_and_urban_map_create_cards_vtt_and_alternate_voices(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            voices_used = []
            ff_cmds = []

            def fake_tts(text, voice=None):
                voices_used.append(voice)
                return write_silence_wav(root / f"tts_{len(voices_used)}.wav", 1.2)

            sources = {
                "title": "National Katyn Memorial",
                "place": "Baltimore, Maryland",
                "lat": 39.2825,
                "lon": -76.6012,
                "wikipedia": (
                    "The National Katyn Memorial stands in Baltimore Harbor East. "
                    "Dedicated in 2000, the gilded bronze flame honors victims of the 1940 Katyn massacre. "
                    "Polish-American residents in Baltimore funded and championed the monument."
                ),
                "commonsImages": [],
                "localImages": [],
            }
            for style in ("urban_map", "two_host"):
                voices_used.clear()
                ff_cmds.clear()
                sb = SD.fallback_storyboard(sources, style)
                out_mp4 = root / f"{style}.mp4"
                res = SD.render_local_doc(sb, sources, out_mp4, tts_fn=fake_tts, ffmpeg_fn=ff_cmds.append)
                self.assertEqual(res["provider"], "local-stopdoc")
                self.assertEqual(res["style"], style)
                self.assertTrue(out_mp4.is_file())
                vtt = Path(res["vtt"]).read_text(encoding="utf-8")
                self.assertTrue(vtt.startswith("WEBVTT"))
                self.assertGreaterEqual(len(ff_cmds), 5)  # 4 scenes + concat
                if style == "two_host":
                    self.assertEqual(set(voices_used), set(SD.HOST_VOICES))

    def test_vidonto_client_submits_polls_downloads_and_degrades_gracefully(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            calls = []

            def fake_http(method, url, body, headers):
                calls.append((method, url, body, headers))
                self.assertEqual(headers["Authorization"], "Bearer qsv_test_key")
                if method == "POST":
                    self.assertIn("Idempotency-Key", headers)
                    self.assertTrue(url.endswith("/runs"))
                    self.assertEqual(body["videoFormat"], "landscape")
                    return 202, {"id": "run_99", "status": "running"}
                return 200, {
                    "id": "run_99",
                    "status": "succeeded",
                    "chargedCredits": 34,
                    "video": {"downloadUrl": "https://www.vidonto.com/api/v1/runs/run_99/video"},
                }

            client = SD.VidontoClient(key="qsv_test_key", http=fake_http, sleep=lambda s: None)
            sources = {"title": "Standard Oil Building", "place": "Baltimore, Maryland", "wikipedia": "Completed in 1922."}
            out = root / "vidonto.mp4"
            res = client.create_explainer(sources, out)
            self.assertEqual(res["provider"], "vidonto")
            self.assertEqual(res["runId"], "run_99")
            self.assertEqual(res["chargedCredits"], 34)
            self.assertTrue(out.is_file())
            self.assertEqual(len(calls), 2)

            # Failing Vidonto degrades cleanly to local Option B archival_doc.
            bad = SD.VidontoClient(key="qsv_bad", http=lambda *a: (402, {"error": "insufficient_credits"}), sleep=lambda s: None)
            out_fb = root / "fb.mp4"
            res_fb = SD.generate_for_stop(
                {"title": "Standard Oil Building", "lat": 39.29, "lon": -76.61},
                "Baltimore, Maryland", out_fb, style="vidonto", vidonto=bad, gemini_key="",
                http_get=lambda u: {},
                tts_fn=lambda t, v=None: write_silence_wav(root / f"fb_{abs(hash(t)) % 9999}.wav", 1.0),
                ffmpeg_fn=lambda cmd: None,
            )
            self.assertEqual(res_fb["provider"], "local-stopdoc")
            self.assertEqual(res_fb["style"], "archival_doc")

    def test_ozor_client_generates_polls_exports_and_degrades_gracefully(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            calls = []

            def fake_http(method, url, body, headers):
                calls.append((method, url, body, headers))
                self.assertEqual(headers["X-API-Key"], "sk_live_test")
                if method == "POST":
                    self.assertTrue(url.endswith("/videos/generate"))
                    self.assertTrue(body["export"])
                    return 202, {"videoId": "vid_7", "jobId": "job_8", "status": "pending"}
                if "/jobs/" in url:
                    return 200, {"videoId": "vid_7", "jobId": "job_8", "status": "completed"}
                return 200, {"videoId": "vid_7", "exportStatus": "complete", "downloadUrl": "https://cdn.ozor.ai/vid_7.mp4"}

            client = SD.OzorClient(key="sk_live_test", http=fake_http, sleep=lambda s: None)
            sources = {"title": "National Katyn Memorial", "place": "Baltimore, Maryland", "wikipedia": "Dedicated in 2000."}
            out = root / "ozor.mp4"
            res = client.create_explainer(sources, out)
            self.assertEqual(res["provider"], "ozor")
            self.assertEqual(res["videoId"], "vid_7")
            self.assertTrue(out.is_file())
            self.assertEqual(len(calls), 3)

            bad = SD.OzorClient(key="sk_bad", http=lambda *a: (402, {"error": "no credits"}), sleep=lambda s: None)
            out_fb = root / "fb_ozor.mp4"
            res_fb = SD.generate_for_stop(
                {"title": "National Katyn Memorial", "lat": 39.28, "lon": -76.60},
                "Baltimore, Maryland", out_fb, style="ozor", ozor=bad, gemini_key="",
                http_get=lambda u: {},
                tts_fn=lambda t, v=None: write_silence_wav(root / f"fbo_{abs(hash(t)) % 9999}.wav", 1.0),
                ffmpeg_fn=lambda cmd: None,
            )
            self.assertEqual(res_fb["provider"], "local-stopdoc")
            self.assertEqual(res_fb["style"], "urban_map")


if __name__ == "__main__":
    unittest.main()
