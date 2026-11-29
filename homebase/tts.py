"""Text → speech. The only file that knows which voice service is used.

  * browser     (default, free) — the server returns no audio; the phone speaks with its own voice
                                  (Web Speech API).
  * elevenlabs  (optional)      — nicer voices, billed per character. Needs an API key and a voice ID
                                  (Settings → Voice calls, or ELEVENLABS_API_KEY / ELEVENLABS_VOICE_ID in .env).

Audio is cached by (model, voice, settings, text), so a repeated sentence costs nothing.
Characters synthesized are counted per month in kv `tts_chars:YYYY-MM`.
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime

import httpx

from . import config, db

API = "https://api.elevenlabs.io/v1/text-to-speech/{voice}"
MODELS = ["eleven_v4", "eleven_v4_turbo", "eleven_flash_v2_5", "eleven_multilingual_v2"]
TRANSPORT = None        # tests swap in an httpx.MockTransport


class TTSError(Exception):
    pass


def key() -> str:
    return config.get("elevenlabs_key") or config.ELEVENLABS_API_KEY


def voice() -> str:
    return config.get("tts_voice") or config.ELEVENLABS_VOICE_ID


def enabled() -> bool:
    """True when the server makes the audio (ElevenLabs set up and chosen)."""
    return config.get("tts_provider") == "elevenlabs" and bool(key() and voice())


_EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿️]")


def tidy(text: str) -> str:
    """What should actually be read out: no markdown, emoji or stray symbols."""
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)           # [label](url) → label
    text = re.sub(r"https?://\S+", "", text)
    text = text.replace("&", " and ")
    text = _EMOJI.sub("", text)
    text = re.sub(r"[*_#`~|^<>{}@=+]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def month_chars() -> int:
    return int(db.get_kv(f"tts_chars:{datetime.now():%Y-%m}") or 0)


def _cache_path(text: str):
    params = f"{config.get('tts_model')}|{voice()}|{config.get('tts_stability')}|{config.get('tts_similarity')}|{text}"
    d = config.DATA_DIR / "tts_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{hashlib.sha1(params.encode()).hexdigest()}.mp3"


async def synth(text: str) -> bytes:
    """MP3 for one sentence. Raises TTSError with a message a person can act on."""
    text = tidy(text)
    if not text:
        raise TTSError("nothing to say")
    if not (key() and voice()):
        raise TTSError("ElevenLabs isn't set up (API key and voice ID)")
    path = _cache_path(text)
    if path.exists():
        return path.read_bytes()
    body = {"text": text, "model_id": config.get("tts_model"),
            "voice_settings": {"stability": float(config.get("tts_stability")),
                               "similarity_boost": float(config.get("tts_similarity"))}}
    async with httpx.AsyncClient(timeout=30, transport=TRANSPORT) as client:
        r = await client.post(API.format(voice=voice()), params={"output_format": "mp3_44100_128"},
                              headers={"xi-api-key": key(), "accept": "audio/mpeg"}, json=body)
    if r.status_code != 200:
        detail = ""
        try:
            d = r.json().get("detail")
            detail = d.get("message", "") if isinstance(d, dict) else str(d or "")
        except ValueError:
            pass
        if r.status_code == 401:
            raise TTSError(f"ElevenLabs refused the key or you're out of credits. {detail}".strip())
        raise TTSError(f"ElevenLabs error {r.status_code}. {detail}".strip())
    path.write_bytes(r.content)
    db.set_kv(f"tts_chars:{datetime.now():%Y-%m}", month_chars() + len(text))
    return r.content
