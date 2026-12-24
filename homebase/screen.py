"""Look at the user's computer screen — only when they ask (ported from 新家's "看电脑").

Homebase runs on the user's own computer, so on a Mac the server can simply take a screenshot with the
built-in `screencapture`, shrink it with `sips` (also built in), and show it to the model.

  * Only through the `look_at_screen` tool, whose description tells the model to use it only when the user
    asks in that message. A short gap between looks stops loops.
  * Settings → You & Homi can switch it off (`screen_look`).
  * macOS asks once for permission: System Settings → Privacy & Security → Screen & System Audio Recording →
    turn on the app that runs Homebase (Terminal). Without it the picture is only the wallpaper.
  * Not a Mac (Linux, Codespaces) → the tool says it can't, and the assistant asks for a screenshot instead.
"""
from __future__ import annotations

import subprocess
import sys
import time
import uuid
from pathlib import Path

from . import config

SCREENCAPTURE = Path("/usr/sbin/screencapture")
SIPS = Path("/usr/bin/sips")
GAP = 20            # seconds between two looks
MAX_SIDE = 1280     # readable text, fewer tokens
_last = [0.0]


def available() -> bool:
    return sys.platform == "darwin" and SCREENCAPTURE.exists()


def capture() -> str:
    """Screenshot → data/uploads/screen-….jpg (longest side 1280). Returns the file name. Raises RuntimeError."""
    now = time.monotonic()
    if now - _last[0] < GAP:
        raise RuntimeError("just looked a moment ago")
    folder = config.DATA_DIR / "uploads"
    folder.mkdir(parents=True, exist_ok=True)
    name = f"screen-{uuid.uuid4().hex[:12]}.jpg"
    path = folder / name
    p = subprocess.run([str(SCREENCAPTURE), "-x", "-t", "jpg", str(path)], capture_output=True, timeout=20)
    if p.returncode != 0 or not path.exists() or path.stat().st_size < 2000:
        path.unlink(missing_ok=True)
        raise RuntimeError("no screenshot — macOS needs Screen Recording permission for the app running Homebase")
    if SIPS.exists():
        subprocess.run([str(SIPS), "-Z", str(MAX_SIDE), "-s", "formatOptions", "75", str(path)],
                       capture_output=True, timeout=20)
    _last[0] = now
    return name
