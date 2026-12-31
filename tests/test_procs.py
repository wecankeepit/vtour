"""Processes, memory, fonts and voices off Windows (engine/procs.py, fonts.py, audio.py, locks.py)."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from engine import audio, fonts, locks, memguard, procs, tourd
from engine import cesium_render as CR
from engine.fmp4seg import probe_frames

POSIX = unittest.skipIf(os.name == "nt", "Windows asks its own kernel")

SAY = """Eddy (English (US))   en_US    # Hello! My name is Eddy.
Samantha            en_US    # Hello! My name is Samantha.
Anna                de_DE    # Hallo! Ich heiße Anna.
Majed               ar_001   # مرحبًا
"""
ESPEAK = """Pty Language       Age/Gender VoiceName          File                 Other Languages
 5  de              --/M      German             gmw/de
 2  en-us           --/M      English_(America)  gmw/en-US            (en 3)
"""
VM = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               10000.
Pages active:                            200000.
Pages inactive:                           50000.
Pages speculative:                         1000.
Pages wired down:                         90000.
Pages purgeable:                            500.
"Translation faults":                 999999999.
"""


@POSIX
class Processes(unittest.TestCase):
    def test_a_running_process_an_ended_one_and_one_not_yet_collected(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        c = procs.created(p.pid)
        self.assertIsInstance(c, int)
        self.assertEqual(procs.created(p.pid), c)
        self.assertEqual(tourd.proc_created(p.pid), c)
        self.assertTrue(locks._alive(p.pid))
        p.kill()
        time.sleep(0.3)  # a zombie until wait(): it does no work any more
        self.assertIsNone(procs.created(p.pid))
        p.wait()
        self.assertFalse(locks._alive(p.pid))
        for no in (0, -1, None):
            self.assertIsNone(procs.created(no))

    def test_a_tree_is_stopped_with_its_children(self):
        code = "import subprocess,sys,time; p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); print(p.pid,flush=True); time.sleep(60)"
        p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
        child = int(p.stdout.readline())
        self.assertEqual(procs.tree(p.pid), [p.pid, child])
        tourd.kill_tree(p.pid)
        p.wait(10)
        p.stdout.close()
        end = time.monotonic() + 5
        while procs.alive(child) and time.monotonic() < end:
            time.sleep(0.05)
        self.assertFalse(procs.alive(child))

    def test_a_tourgen_is_found_by_its_job_file(self):
        with tempfile.TemporaryDirectory() as t:
            job = Path(t) / "job.json"
            p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "engine.tourgen", str(job)])
            try:
                self.assertEqual(tourd.scan_tourgen(job), [p.pid])
                self.assertEqual(tourd.scan_tourgen(Path(t) / "other.json"), [])
            finally:
                p.kill()
                p.wait()

    def test_memory_is_read(self):
        free, own = memguard.status()
        self.assertTrue(0 < free < 1e5)
        self.assertTrue(0 < own < free + 100)


class Parsers(unittest.TestCase):
    def test_ps_on_macos(self):
        a = procs.parse_ps_created("Ss   Tue Dec 30 09:01:02 2026    \n")
        self.assertEqual(procs.parse_ps_created("S+   Tue Dec 30 09:01:04 2026") - a, 2)
        self.assertIsNone(procs.parse_ps_created("Z+   Tue Dec 30 09:01:02 2026"))
        self.assertIsNone(procs.parse_ps_created(""))
        self.assertEqual(procs.parse_ps_created("S    unreadable"), 0)

    def test_vm_stat(self):
        self.assertEqual(procs.parse_vm_stat(VM), 61500 * 16384)
        self.assertIsNone(procs.parse_vm_stat(""))

    def test_other_gpu_jobs_from_ps(self):
        rows = locks._gpu_jobs(locks._posix_rows([
            (11, 1, "/usr/bin/python3 -m engine render x --mode air"),
            (12, 1, "/usr/bin/python3 -m engine render x"),
            (13, 1, "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome --headless=new --user-data-dir=/tmp/je-meshcap-a1"),
            (14, 1, "/opt/google/chrome/chrome --headless=new --user-data-dir=/tmp/je-svcap-a1"),
            (15, 1, "vim engine render --mode air")]))
        self.assertEqual([r["pid"] for r in rows], [11, 13])


class Voices(unittest.TestCase):
    def test_lists(self):
        self.assertEqual(audio.parse_say_voices(SAY), [("say:Eddy (English (US))", "en-US"), ("say:Samantha", "en-US"),
                                                       ("say:Anna", "de-DE"), ("say:Majed", "ar-001")])
        self.assertEqual(audio.parse_espeak_voices(ESPEAK), [("espeak:de", "de"), ("espeak:en-us", "en-us")])

    def pick(self, voices):
        return mock.patch.multiple(audio, WINDOWS=False, _VOICES=voices)

    def test_the_default_and_another_language(self):
        mac, esp = audio.parse_say_voices(SAY), audio.parse_espeak_voices(ESPEAK)
        with self.pick(mac + esp):
            self.assertEqual(audio.default_voice(), "say:Samantha")
            self.assertEqual(audio.voice_for("de"), ("say:Anna", True))
            self.assertEqual(audio.voice_for("el"), ("say:Samantha", False))
        with self.pick([("piper:en_US-lessac-medium", "en-US")] + esp):
            self.assertEqual(audio.default_voice(), "piper:en_US-lessac-medium")
            self.assertEqual(audio.credit(), "Piper voice en_US-lessac-medium")
        with self.pick([]):
            self.assertRaises(audio.NoVoice, audio.default_voice)

    def test_windows_keeps_its_voice(self):
        with mock.patch.object(audio, "WINDOWS", True):
            self.assertEqual((audio.default_voice(), audio.credit()), ("Microsoft Zira Desktop", "Windows SAPI voice"))

    def test_a_failed_reading_leaves_no_file_and_another_systems_name_falls_back(self):
        seen = []

        def run(cmd, **kw):
            seen.append(cmd)
            if len(seen) > 1:
                Path(cmd[-1]).write_bytes(b"RIFF")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        with tempfile.TemporaryDirectory() as t, self.pick([("espeak:en-us", "en-us")]), \
                mock.patch.object(audio, "TTS_CACHE", Path(t)), mock.patch.object(audio, "SHARED_TTS", Path(t) / "no"), \
                mock.patch.object(audio.subprocess, "run", run):
            self.assertRaises(RuntimeError, audio.tts, "Hello", "Microsoft David Desktop")
            self.assertEqual(list(Path(t).glob("*.wav")), [])
            self.assertTrue(audio.tts("Hello").exists())
        self.assertEqual(seen[0][:3], ["espeak-ng", "-v", "en-us"])


class Credit(unittest.TestCase):
    @unittest.skipUnless(CR.ffmpeg_exe(), "no ffmpeg")
    def test_an_ffmpeg_without_drawtext_still_writes_the_credit(self):
        from PIL import Image
        got = {}
        with tempfile.TemporaryDirectory() as t:
            for i in range(5):
                Image.new("RGB", (1280, 720), (90, 90, 90)).save(Path(t) / f"{i:06d}.jpg")
            both = [("text", True)] if CR.has_drawtext(CR.ffmpeg_exe()) else []  # this computer's own way, if it has it
            for name, has in both + [("picture", False)]:
                out = Path(t) / f"{name}.mp4"
                with mock.patch.object(CR, "has_drawtext", lambda ff, has=has: has):
                    subprocess.run(CR.encode_cmd(Path(t), out, fps=30, credit="Google, Airbus: \u00a9 a 'b'"), check=True)
                self.assertEqual(probe_frames(out), (5, 30.0))
                png = Path(t) / f"{name}.png"
                subprocess.run([CR.ffmpeg_exe(), "-v", "error", "-i", str(out), "-frames:v", "1", str(png)], check=True)
                im = Image.open(png).convert("L")
                got[name] = (im.size, im.getpixel((800, 700)), max(im.crop((1000, 690, 1270, 712)).tobytes()), im.getpixel((600, 700)))
        for size, bar, text, beside in got.values():
            self.assertEqual(size, (1280, 720))
            self.assertLess(bar, 60)       # the dark bar
            self.assertGreater(text, 170)  # white letters on it
            self.assertGreater(beside, 80)  # the picture beside it


class Fonts(unittest.TestCase):
    def test_a_font_of_the_size_asked_for(self):
        self.assertGreater(fonts.load(40).getlength("Fort McHenry"), 1.5 * fonts.load(20).getlength("Fort McHenry"))


if __name__ == "__main__":
    unittest.main()
