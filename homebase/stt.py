"""Speech → text with Whisper, on this computer. Recordings never leave the machine.

Two engines, whichever is installed (requirements-voice.txt):
  * mlx-whisper     — fastest on Apple Silicon Macs
  * faster-whisper  — everywhere else (CPU)
If neither is installed, the call screen uses the browser's own speech recognition instead
(on iPhone that is Apple's service), or the user types.

The phone sends 16 kHz mono WAV. We decode it ourselves (no ffmpeg needed).
"""
from __future__ import annotations

import io
import re
import threading
import wave

import numpy as np

from . import config

MLX_DEFAULT = "mlx-community/whisper-large-v3-turbo"
FASTER_DEFAULT = "small"
MIN_RMS = 0.004                 # quieter than this = nobody talked
# Whisper "hears" these in near-silence (it was trained on subtitled videos). Drop them.
HALLUCINATIONS = re.compile(
    r"^(thank(s| you) for watching|please subscribe|subtitles? by|字幕(由|提供)|谢谢(大家)?(观看|收看)|"
    r"请不吝点赞|订阅|明镜与点点|优优独播剧场|amara\.org)", re.I)
PROMPT = "以下是简体中文或英文的口语。This may be English or Mandarin."

ENGINE = None          # tests can set a function(audio: np.ndarray) -> str
_lock = threading.Lock()
_faster_model = None


def backend() -> str | None:
    if ENGINE is not None:
        return "test"
    for name, module in (("mlx", "mlx_whisper"), ("faster", "faster_whisper")):
        try:
            __import__(module)
            return name
        except ImportError:
            continue
    return None


def model_name() -> str:
    b = backend()
    return config.get("stt_model") or (MLX_DEFAULT if b == "mlx" else FASTER_DEFAULT)


def decode_wav(data: bytes) -> np.ndarray:
    """WAV bytes → float32 mono at 16 kHz."""
    with wave.open(io.BytesIO(data)) as w:
        ch, width, rate, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        raw = w.readframes(n)
    if width != 2:
        raise ValueError("expected 16-bit WAV")
    audio = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if ch > 1:
        audio = audio.reshape(-1, ch).mean(axis=1)
    if rate != 16000 and len(audio):
        t = np.linspace(0, len(audio) / rate, num=int(len(audio) * 16000 / rate), endpoint=False)
        audio = np.interp(t, np.arange(len(audio)) / rate, audio).astype(np.float32)
    return audio


def clean(text: str) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text or HALLUCINATIONS.match(text) or not re.search(r"\w", text):
        return ""
    try:                                    # Whisper sometimes writes traditional characters
        from opencc import OpenCC
        text = OpenCC("t2s").convert(text)
    except Exception:  # noqa: BLE001 — optional
        pass
    return text


def transcribe(data: bytes) -> str:
    """Blocking — call it in a thread. Returns "" for silence / noise."""
    audio = decode_wav(data)
    if len(audio) < 1600 or float(np.sqrt(np.mean(audio ** 2))) < MIN_RMS:
        return ""
    b = backend()
    if b == "test":
        return clean(ENGINE(audio))
    if b == "mlx":
        import mlx_whisper
        with _lock:
            out = mlx_whisper.transcribe(audio, path_or_hf_repo=model_name(), initial_prompt=PROMPT,
                                         condition_on_previous_text=False)
        return clean(out.get("text", ""))
    if b == "faster":
        global _faster_model
        from faster_whisper import WhisperModel
        with _lock:
            if _faster_model is None:
                _faster_model = WhisperModel(model_name(), compute_type="int8")
            segments, _ = _faster_model.transcribe(audio, initial_prompt=PROMPT, vad_filter=True,
                                                   condition_on_previous_text=False)
            return clean("".join(s.text for s in segments))
    raise RuntimeError("no speech recognition installed")
