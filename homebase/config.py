"""Settings for Homebase.

Two layers:
  1. Environment variables (from `.env`) — secrets and machine-specific things.
  2. User settings stored in SQLite (`settings` table) — things the user changes in the UI.

`get(key)` reads layer 2 and falls back to DEFAULTS.
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

# ---- environment (layer 1) ------------------------------------------------
DATA_DIR = Path(os.getenv("HOMEBASE_DATA_DIR", ROOT / "data"))
DB_PATH = DATA_DIR / "homebase.db"
PROMPTS_DIR = ROOT / "prompts"
WEB_DIR = ROOT / "web"

OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()
OPENROUTER_BASE_URL = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")

# MOCK_LLM=1 forces the offline mock model (no API key needed, costs nothing).
# With no API key at all, Homebase also falls back to mock mode.
MOCK_LLM = os.getenv("MOCK_LLM", "").strip() in ("1", "true", "yes") or not OPENROUTER_API_KEY

# Calendars (optional)
GOOGLE_ICS_URLS = [u.strip() for u in os.getenv("GOOGLE_ICS_URLS", "").split(",") if u.strip()]
ICLOUD_USER = os.getenv("ICLOUD_USER", "").strip()
ICLOUD_APP_PASSWORD = os.getenv("ICLOUD_APP_PASSWORD", "").strip()
ICLOUD_CALDAV = os.getenv("ICLOUD_CALDAV", "https://caldav.icloud.com").rstrip("/")
ICLOUD_CALENDAR_NAME = os.getenv("ICLOUD_CALENDAR_NAME", "Homebase")

# ---- user settings (layer 2) defaults --------------------------------------
DEFAULTS: dict[str, str] = {
    # who
    "language": "",                 # "" = not chosen yet → the web app picks from the browser
    "assistant_name": "Homi",
    "user_name": "",
    "timezone": os.getenv("TIMEZONE", "America/New_York"),
    "tone": "warm and concise",
    # models (any OpenRouter model id) — "model routing": the smart model only for the main chat
    "chat_model": os.getenv("CHAT_MODEL", "anthropic/claude-sonnet-5.5"),
    "worker_model": os.getenv("WORKER_MODEL", "deepseek/deepseek-v4-flash"),
    # chat
    "reasoning": "off",             # thinking level for the chat model: off | low | medium | high
    "history_turns": "12",          # how many recent messages go into each request
    "prompt_cache": "1",            # mark the stable prefix for prompt caching (Anthropic models)
    # memory
    # calendars — can be set here in Settings (stored only in the local database) instead of .env
    "google_ics_urls": "",
    "icloud_user": "",
    "icloud_app_password": "",
    "recall_limit": "6",
    "summarize_every": "12",        # run the summarizer after this many new messages
    "pending_max": "5",             # at most this many memory candidates waiting for review
    # proactive messages & reminders
    "proactive": "0",               # the assistant may message first (costs a model call each time) — off by default
    "proactive_max": "3",           # at most this many check-ins a day
    "quiet_start": "23:00",         # no check-ins between these times (reminders still ring)
    "quiet_end": "08:00",
    "reminders": "1",               # Homebase itself sends a notification when an event / timed todo is due
    # voice calls
    "tts_provider": "browser",      # browser = the phone's own voice (free) | elevenlabs = nicer, paid per character
    "elevenlabs_key": "",
    "tts_voice": "",                # ElevenLabs voice ID
    "tts_model": "eleven_v4",
    "tts_stability": "0.4",
    "tts_similarity": "0.75",
    "stt_model": "",                # empty = the default Whisper model for this computer
    "call_silence": "1.2",          # seconds of quiet that mean "I'm done talking"
    "screen_look": "1",             # it may screenshot the computer's screen when the user asks it to look (Mac only)
    "call_out": "0",                # the assistant may call the user (instead of a check-in text) — off by default
    "call_out_max": "1",            # at most this many calls from it a day
    # Tools → alarms & timers: the iOS Shortcuts that set them (names must match exactly)
    "alarm_shortcut": "Homebase Alarm",
    "timer_shortcut": "Homebase Timer",
    # Tools → weather (Open-Meteo, free). Empty place = off.
    "weather_place": "",
    "weather_lat": "",
    "weather_lon": "",
    "weather_unit": "",             # c | f | "" = °F in English, °C in Chinese
    "weather_alert": "1",           # a morning notification when rain/snow/very cold/very hot is coming (free)
    "weather_daily": "0",           # every morning when quiet time ends: today's weather + what to wear (free, no model)
    # appearance
    "accent": "sage",               # theme colour: a preset name (web/app.js ACCENTS) or #rrggbb
}

ACCENT_PRESETS = ("sage", "teal", "ocean", "indigo", "plum", "rose", "amber", "graphite")


# Models offered in Settings (any other OpenRouter id can still be typed in).
# Prices: USD per 1M input / output tokens on OpenRouter, Nov 2026.
MODEL_PRESETS: list[dict] = [
    {"id": "anthropic/claude-sonnet-5.5", "label": "Claude Sonnet 5.5",
     "price": "$2 / $10", "note": "smartest of the three; ~20× the price of Haiku"},
    {"id": "anthropic/claude-haiku-5.5", "label": "Claude Haiku 5.5",
     "price": "$0.10 / $0.50", "note": "cheapest Claude; good for testing"},
    {"id": "deepseek/deepseek-v4-flash", "label": "DeepSeek V4 Flash",
     "price": "≈ Haiku price", "note": "cheap; price varies by provider; for background jobs"},
]


def tz_name() -> str:
    from . import db  # local import: db imports config
    return db.get_setting("timezone") or DEFAULTS["timezone"]


def get(key: str) -> str:
    from . import db
    v = db.get_setting(key)
    return v if v not in (None, "") else DEFAULTS.get(key, "")


def get_int(key: str) -> int:
    try:
        return int(get(key))
    except ValueError:
        return int(DEFAULTS[key])


# ---- calendar credentials: Settings (local database) win over .env -----------------------------
SECRET_KEYS = {"icloud_app_password", "elevenlabs_key"}     # never sent back to the browser
ELEVENLABS_API_KEY = os.getenv("ELEVENLABS_API_KEY", "")
ELEVENLABS_VOICE_ID = os.getenv("ELEVENLABS_VOICE_ID", "")
# Web Push: the "subject" of the VAPID key (push services want a mailto: or https: contact)
VAPID_SUBJECT = os.getenv("VAPID_SUBJECT", "mailto:homebase@example.com")


def google_ics_urls() -> list[str]:
    import re
    saved = get("google_ics_urls")
    if saved:
        return [u.strip() for u in re.split(r"[,\s]+", saved) if u.strip().startswith("http")]
    return GOOGLE_ICS_URLS


def icloud_user() -> str:
    return get("icloud_user") or ICLOUD_USER


def icloud_password() -> str:
    return get("icloud_app_password") or ICLOUD_APP_PASSWORD
