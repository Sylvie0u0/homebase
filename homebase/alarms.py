"""Alarms and timers on the user's iPhone.

A web app can't set the phone's alarm clock, so this goes through Apple's Shortcuts app:
the assistant (or the user, in Tools) makes a card → the user taps it → it opens
`shortcuts://run-shortcut?name=<shortcut>&input=text&text=7:30 Wake up` → the shortcut sets a real
iOS alarm (or starts a timer). Tapping is what marks it as set, so the assistant knows whether it
actually happened.

The two shortcuts (named in Settings, "Homebase Alarm" / "Homebase Timer" by default) are made once by
the user; Tools → Alarms & timers shows the steps.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from . import config, db, schedule

_TIME = re.compile(r"^\s*(\d{1,2})[:：.](\d{2})\s*$")


def parse_time(text: str) -> str:
    """'7:30' / '07:30' / '19.05' → 'HH:MM' (24-hour)."""
    m = _TIME.match(str(text or ""))
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ValueError("time must be HH:MM (24-hour)")
    return f"{int(m.group(1)):02d}:{m.group(2)}"


def _clean_label(label: str | None) -> str:
    return re.sub(r"\s+", " ", (label or "").replace("|", " ")).strip()[:40]


def shortcut_url(a: dict) -> str:
    if a["kind"] == "timer":
        name, text = config.get("timer_shortcut"), f"{a['minutes']} {a['label']}".strip()
    else:
        name, text = config.get("alarm_shortcut"), f"{a['at']} {a['label']}".strip()
    return f"shortcuts://run-shortcut?name={quote(name)}&input=text&text={quote(text)}"


def _out(a: dict | None) -> dict | None:
    return {**a, "url": shortcut_url(a)} if a else None


def get(aid: int) -> dict | None:
    return _out(db.one("SELECT * FROM alarms WHERE id = ?", (aid,)))


def add(kind: str, at: str | None = None, minutes: int | None = None, label: str = "", by: str = "user") -> dict:
    """A new card. The same alarm/timer asked for again within 10 minutes returns the existing one."""
    label = _clean_label(label)
    if kind == "alarm":
        at, minutes = parse_time(at), None
    elif kind == "timer":
        minutes = int(minutes or 0)
        if not 1 <= minutes <= 24 * 60:
            raise ValueError("timer must be 1–1440 minutes")
        at = None
    else:
        raise ValueError("kind must be alarm or timer")
    since = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
    dup = db.one("SELECT * FROM alarms WHERE kind = ? AND IFNULL(at,'') = ? AND IFNULL(minutes,0) = ? AND created_at >= ?",
                 (kind, at or "", minutes or 0, since))
    if dup:
        return {**_out(dup), "duplicate": True}
    cur = db.execute("INSERT INTO alarms(kind, at, minutes, label, source, created_at) VALUES (?,?,?,?,?,?)",
                     (kind, at, minutes, label, by, db.now_iso()))
    return get(cur.lastrowid)


def mark_set(aid: int) -> dict | None:
    db.execute("UPDATE alarms SET set_at = ? WHERE id = ?", (db.now_iso(), aid))
    return get(aid)


def delete(aid: int) -> None:
    db.execute("DELETE FROM alarms WHERE id = ?", (aid,))


def recent(hours: int = 24, limit: int = 20) -> list[dict]:
    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    return [_out(a) for a in db.query("SELECT * FROM alarms WHERE created_at >= ? ORDER BY id DESC LIMIT ?",
                                      (since, limit))]


def context_line() -> str:
    """For the assistant: what it (or the user) set up today, and whether it was really set on the phone."""
    rows = recent(24, 6)
    if not rows:
        return ""
    tz = schedule.tz()
    parts = []
    for a in reversed(rows):
        what = f"alarm {a['at']}" if a["kind"] == "alarm" else f"{a['minutes']}-min timer"
        made = datetime.fromisoformat(a["created_at"]).astimezone(tz).strftime("%H:%M")
        state = "set on the phone" if a["set_at"] else "card not tapped yet, so NOT set"
        parts.append(f"{what}{' “' + a['label'] + '”' if a['label'] else ''} (made {made}; {state})")
    return "Alarms & timers from the last 24 h: " + "; ".join(parts) + "."
