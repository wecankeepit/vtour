"""Bake audio (phase 8): narration per stop and a quiet ambient bed, mixed to the timeline.

Narration uses the stop text the player reads (title, caption unless the story
opens with it, story), spoken offline on this computer and cached under
data/cache/tts/: on Windows by SAPI (System.Speech, the Microsoft Zira/David
desktop voices), on macOS by `say`, on Linux by espeak-ng. On macOS and Linux
a Piper voice (https://github.com/OHF-Voice/piper1-gpl, the `piper-tts`
package) in data/voices/<name>.onnx is used before those. Each
stop's dwell is stretched to its narration (engine/timeline.py), which starts
half a second after arrival.

The bed is generated, not recorded: low-passed brown noise with a slow swell,
about -40 dBFS, ducked under narration, so nothing third-party is stored.
Output is 48 kHz stereo 16-bit WAV for the muxer.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
TTS_CACHE = ROOT / "data" / "cache" / "tts"
SHARED_TTS = Path(os.environ.get("JE_SHARED_ROOT") or ROOT) / "data" / "cache" / "tts"  # read only
SR = 48000
BED_DBFS = -40.0
DUCK_DB = -10.0
VOICE = "Microsoft Zira Desktop"  # Windows; elsewhere default_voice() chooses
VOICES_DIR = Path(os.environ.get("JE_VOICES_DIR") or Path(os.environ.get("JE_SHARED_ROOT") or ROOT) / "data" / "voices")
WINDOWS = os.name == "nt"


class NoVoice(RuntimeError):
    """This computer has no program that can read a story aloud."""


_PS = r"""
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
try { $s.SelectVoice($args[2]) } catch {}
$s.Rate = 0
$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(22050, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
$s.SetOutputToWaveFile($args[1], $fmt)
$s.Speak([System.IO.File]::ReadAllText($args[0], [System.Text.Encoding]::UTF8))
$s.Dispose()
"""


def narration_text(stop: dict) -> str:
    """Same text as player/src/narration.js narrationText."""
    if (stop.get("spoken") or {}).get("text"):
        return stop["spoken"]["text"]
    caption = (stop.get("caption") or "").strip()
    story = (stop.get("story") or "").strip()
    parts = [stop.get("title"), caption if caption and not story.startswith(caption.rstrip("…")) else "", story]
    text = ". ".join(p for p in parts if p)
    while ".." in text:
        text = text.replace("..", ".")
    return text.replace("…", ".")


_VOICES: list | None = None


def installed_voices() -> list[tuple[str, str]]:
    """[(name, culture)] of the voices on this computer, asked once: SAPI's on Windows ([] when PowerShell cannot say),
    else "piper:..." models, then macOS's "say:..." or "espeak:..." voices."""
    global _VOICES
    if _VOICES is None and not WINDOWS:
        _VOICES = _other_voices()
    if _VOICES is None:
        try:
            r = subprocess.run(["powershell", "-NoProfile", "-Command",
                                "Add-Type -AssemblyName System.Speech; (New-Object System.Speech.Synthesis.SpeechSynthesizer)"
                                ".GetInstalledVoices() | ForEach-Object { $_.VoiceInfo.Name + '|' + $_.VoiceInfo.Culture }"],
                               capture_output=True, text=True, timeout=60)
            _VOICES = [tuple(ln.strip().split("|", 1)) for ln in r.stdout.splitlines() if "|" in ln]
        except (OSError, subprocess.SubprocessError):
            _VOICES = []
    return _VOICES


def _run(cmd: list[str]) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def parse_say_voices(text: str) -> list[tuple[str, str]]:
    """`say -v ?`: 'Samantha            en_US    # Hello! ...' (a name may hold spaces and brackets)."""
    return [("say:" + m[1], m[2].replace("_", "-")) for m in re.finditer(r"^(\S.*?)\s+([a-z]{2,3}[_-]\w+)\s+#", text, re.M)]


def parse_espeak_voices(text: str) -> list[tuple[str, str]]:
    """`espeak-ng --voices`: ' 2  en-us           --/M      English_(America)  gmw/en-US ...'."""
    codes = [ln.split()[1] for ln in text.splitlines()[1:] if len(ln.split()) > 3]
    return [("espeak:" + c, c) for c in codes]


def _piper() -> str | None:
    """The module's name: `piper_tts` since 1.9 (`piper` before)."""
    from importlib.util import find_spec
    return next((m for m in ("piper_tts", "piper") if find_spec(m)), None)


def _other_voices() -> list[tuple[str, str]]:
    out = []
    if _piper():  # en_US-lessac-medium.onnx beside its .onnx.json
        out += [("piper:" + f.stem, f.stem.split("-")[0].replace("_", "-")) for f in sorted(VOICES_DIR.glob("*.onnx"))]
    if sys.platform == "darwin":
        out += parse_say_voices(_run(["say", "-v", "?"]))
    if shutil.which("espeak-ng"):
        out += parse_espeak_voices(_run(["espeak-ng", "--voices"]))
    return out


def default_voice() -> str:
    """The English voice: Zira on Windows; else a Piper one, Samantha on macOS, espeak-ng's American English."""
    if WINDOWS:
        return VOICE
    en = [n for n, c in installed_voices() if c.lower().split("-")[0] == "en"]
    for want in ("piper:", "say:Samantha", "say:", "espeak:en-us", "espeak:"):
        for n in en:
            if n.startswith(want):
                return n
    raise NoVoice("no voice to read the stories with: on Linux install espeak-ng, or a Piper voice in data/voices (README)")


def credit() -> str:
    """Who reads, for a tour's credits."""
    if WINDOWS:
        return "Windows SAPI voice"
    try:
        kind, _, name = default_voice().partition(":")
    except NoVoice:
        return "none"
    return {"piper": f"Piper voice {name}", "say": f"macOS voice {name}"}.get(kind, "espeak-ng voice")


def _speak_cmd(voice: str, txt: Path, wav: Path) -> list[str]:
    kind, _, name = voice.partition(":")
    if kind == "piper":
        return [sys.executable, "-m", _piper() or "piper_tts", "--data-dir", str(VOICES_DIR), "-m", name, "-i", str(txt), "-f", str(wav)]
    if kind == "say":
        return ["say", "-v", name, "-f", str(txt), "-o", str(wav), "--file-format=WAVE", "--data-format=LEI16@22050"]
    return ["espeak-ng", "-v", name, "-s", "160", "-b", "1", "-f", str(txt), "-w", str(wav)]


def voice_for(lang: str) -> tuple[str, bool]:
    """(voice, whether it speaks lang): the default voice for English; else an installed voice whose culture is
    that language, else the default voice (False)."""
    base = (lang or "en").split("-")[0].lower()
    if base == "en":
        return default_voice(), True
    for name, culture in installed_voices():
        if culture.lower() == (lang or "").lower() or culture.split("-")[0].lower() == base:
            return name, True
    return default_voice(), False


def tts(text: str, voice: str | None = None) -> Path:
    voice = voice or default_voice()
    if not WINDOWS and voice not in dict(installed_voices()):  # another system's name
        voice = default_voice()
    TTS_CACHE.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha1(f"{voice}\n{text}".encode()).hexdigest()[:16]
    wav = TTS_CACHE / f"{h}.wav"
    if not wav.exists() and (SHARED_TTS / wav.name).exists():
        return SHARED_TTS / wav.name
    if not wav.exists():
        txt = TTS_CACHE / f"{h}.txt"
        ps1 = TTS_CACHE / "speak.ps1"
        txt.write_text(text, encoding="utf-8")
        if not WINDOWS:
            part = TTS_CACHE / f"{h}.part.wav"  # a reader that is stopped half-way leaves no finished file
            r = subprocess.run(_speak_cmd(voice, txt, part), capture_output=True, text=True)
            if r.returncode or not part.exists():
                raise RuntimeError(f"{voice} could not read the story: {(r.stderr or r.stdout).strip()[-300:]}")
            part.replace(wav)
            return wav
        ps1.write_text(_PS, encoding="utf-8")
        subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps1), str(txt), str(wav), voice],
                       check=True, capture_output=True)
    return wav


def silence(path: Path, seconds: float) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(22050)
        w.writeframes(bytes(2 * int(22050 * max(1.0, seconds))))
    return path


def read_wav(path: Path) -> np.ndarray:
    """Mono float32 at SR."""
    with wave.open(str(path)) as w:
        sr, n, ch = w.getframerate(), w.getnframes(), w.getnchannels()
        x = np.frombuffer(w.readframes(n), dtype=np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        x = x.reshape(-1, ch).mean(1)
    if sr != SR:
        x = np.interp(np.arange(int(len(x) * SR / sr)) * sr / SR, np.arange(len(x)), x).astype(np.float32)
    return x


def narrate_stops(rail: dict, voice: str | None = None) -> dict[int, dict]:
    out = {}
    for i, st in enumerate(sorted(rail.get("stops", []), key=lambda x: x["s"])):
        text = narration_text(st)
        if not text:
            continue
        wav = tts(text, voice)
        out[i] = {"text": text, "wav": wav, "seconds": len(read_wav(wav)) / SR}
    return out


def _mavg(x: np.ndarray, k: int) -> np.ndarray:
    """Centred moving average of width k (running sums, O(n))."""
    c = np.cumsum(np.concatenate([np.zeros(1, np.float64), x.astype(np.float64)]))
    lo = np.clip(np.arange(len(x)) - k // 2, 0, len(x))
    hi = np.clip(np.arange(len(x)) + (k - k // 2), 0, len(x))
    return ((c[hi] - c[lo]) / np.maximum(hi - lo, 1)).astype(np.float32)


def bed(seconds: float, seed: int = 7) -> np.ndarray:
    n = int(seconds * SR)
    rng = np.random.default_rng(seed)
    x = np.cumsum(rng.standard_normal(n).astype(np.float32))
    x -= _mavg(x, SR // 2)  # remove drift (high-pass ~2 Hz)
    x = _mavg(x, 64)        # soften (low-pass)
    swell = 0.8 + 0.2 * np.sin(np.arange(n) / SR * 2 * np.pi / 23.0)
    x *= swell
    x /= np.sqrt(np.mean(x * x)) + 1e-9
    return x * 10 ** (BED_DBFS / 20)


def mix(tl, narr: dict[int, dict], out: Path, t0: float = 0.0, t1: float | None = None) -> Path:
    t1 = t1 if t1 is not None else tl.duration_s
    n = int((t1 - t0) * SR)
    b = bed(t1 - t0)
    gain = np.ones(n, np.float32)
    voice = np.zeros(n, np.float32)
    for e in tl.events:
        if e["type"] != "stop" or e.get("narrationT0") is None or e["stop"] not in narr:
            continue
        x = read_wav(narr[e["stop"]]["wav"]) * 0.9
        a = int((e["narrationT0"] - t0) * SR)
        lo, hi = max(0, a), min(n, a + len(x))
        if lo < hi:
            voice[lo:hi] += x[lo - a:hi - a]
            d0, d1 = max(0, lo - SR // 2), min(n, hi + SR // 2)
            gain[d0:d1] = np.minimum(gain[d0:d1], 10 ** (DUCK_DB / 20))
    gain = _mavg(gain, SR // 4)
    y = b[:n] * gain + voice
    fade = min(n // 2, 2 * SR)
    y[:fade] *= np.linspace(0, 1, fade)
    y[n - fade:] *= np.linspace(1, 0, fade)
    pcm = (np.clip(y, -1, 1) * 32767).astype(np.int16)
    with wave.open(str(out), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(np.repeat(pcm[:, None], 2, 1).tobytes())
    return out
