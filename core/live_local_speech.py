"""On-device speech for cloud text providers. No audio is sent to a speech API."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tempfile
import threading
import wave

import numpy as np


_WHISPER_LOCK = threading.Lock()


@lru_cache(maxsize=1)
def _load_model():
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise RuntimeError("Install faster-whisper to use on-device voice (pip install faster-whisper).") from exc
    # Multilingual CPU model; the first run downloads weights, not user audio.
    return WhisperModel("base", device="cpu", compute_type="int8")


def _language_hint() -> str | None:
    language = os.getenv("JARVIS_SPEECH_LANGUAGE", "auto").strip().lower()
    return language if language and language != "auto" else None


class LocalSpeech:
    def prepare(self) -> None:
        self.synthesize("جاهز." if _language_hint() == "ar" else "Ready.")
        with _WHISPER_LOCK:
            _load_model()

    def transcribe(self, pcm: bytes) -> str:
        with _WHISPER_LOCK:
            samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
            segments, _ = _load_model().transcribe(samples, beam_size=1, language=_language_hint())
            return "".join(segment.text for segment in segments).strip()

    @staticmethod
    def synthesize(text: str) -> bytes:
        # Text goes in a file as data, never into a shell command or argument that
        # can be interpreted as an option. Use an installed voice, not edge-tts.
        arabic = bool(re.search(r"[\u0600-\u06ff]", text))
        with tempfile.TemporaryDirectory(prefix="jarvis-speech-") as temp:
            source, target = Path(temp) / "text.txt", Path(temp) / "speech.wav"
            source.write_text(text, encoding="utf-8")
            system = platform.system()
            env = os.environ.copy()
            for key in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY"):
                env.pop(key, None)
            if system == "Windows" and (program := shutil.which("powershell.exe")):
                env.update(JARVIS_TTS_IN=str(source), JARVIS_TTS_OUT=str(target),
                           JARVIS_TTS_LANG="ar" if arabic else "en")
                args = [program, "-NoProfile", "-NonInteractive", "-Command", _WINDOWS_SCRIPT]
            elif system == "Darwin" and (program := shutil.which("say")):
                args = [program, "-o", str(target), "--file-format=WAVE", "--data-format=LEI16@24000",
                        "-f", str(source)]
                if arabic:
                    args.extend(["-v", "Maged"])
            elif program := shutil.which("espeak-ng") or shutil.which("espeak"):
                args = [program, "-v", "ar" if arabic else "en", "-w", str(target), "-f", str(source)]
            else:
                raise RuntimeError("No offline speech voice found. Install an OS speech voice or eSpeak NG on Linux.")
            try:
                subprocess.run(args, env=env, check=True, capture_output=True, timeout=25)
                with wave.open(str(target), "rb") as audio:
                    if audio.getsampwidth() != 2:
                        raise ValueError("expected 16-bit audio")
                    rate, channels = audio.getframerate(), audio.getnchannels()
                    samples = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2")
                if not samples.size or not rate:
                    raise ValueError("empty speech output")
            except (OSError, subprocess.SubprocessError, wave.Error, ValueError) as exc:
                language = "Arabic" if arabic else "English"
                raise RuntimeError(f"On-device speech could not use an installed {language} voice.") from exc
            samples = samples.reshape(-1, channels).mean(axis=1)
            if rate != 24000:
                positions = np.arange(max(1, round(len(samples) * 24000 / rate))) * rate / 24000
                samples = np.interp(positions, np.arange(len(samples)), samples)
            return samples.astype("<i2").tobytes()


_WINDOWS_SCRIPT = r'''
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$engine = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
    $voice = $engine.GetInstalledVoices() | Where-Object {
        $_.Enabled -and $_.VoiceInfo.Culture.TwoLetterISOLanguageName -eq $env:JARVIS_TTS_LANG
    } | Select-Object -First 1
    if (!$voice) { throw 'No installed voice for the reply language.' }
    $engine.SelectVoice($voice.VoiceInfo.Name)
    $engine.SetOutputToWaveFile($env:JARVIS_TTS_OUT)
    $engine.Speak([IO.File]::ReadAllText($env:JARVIS_TTS_IN, [Text.Encoding]::UTF8))
} finally { $engine.Dispose() }
'''
