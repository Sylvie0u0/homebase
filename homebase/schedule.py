"""Events and todos.

Times are stored as ISO 8601 strings with a UTC offset, interpreted in the user's timezone.
Recurring events keep an RRULE (e.g. FREQ=WEEKLY;BYDAY=MO,WE) and are expanded on read.
Google Calendar events are imported read-only (source='google'); Apple Calendar is a push target.
"""
from __future__ import annotations

import re
import uuid
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from dateutil.rrule import rrulestr

from . import config, db


def tz() -> ZoneInfo:
    return ZoneInfo(config.tz_name())


def now() -> datetime:
    return datetime.now(tz())


def parse_dt(value: str) -> tuple[datetime, bool]:
    """'2026-12-01T15:00', '2026-12-01 15:00' or '2026-12-01' → (aware datetime, is_all_day)."""
    value = (value or "").strip().replace(" ", "T")
    if not value:
        raise ValueError("missing date")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return datetime.combine(date.fromisoformat(value), time(0), tz()), True
    if value[-1:] in ("Z", "z"):                  # Python < 3.11 doesn't read a trailing "Z" (UTC)
        value = value[:-1] + "+00:00"
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz())
    return dt.astimezone(tz()), False


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="minutes")


def _words(title: str) -> set[str]:
    t = title.lower()
    cjk = re.findall(r"[一-鿿]", t)
    return set(re.findall(r"[a-z0-9]{2,}", t)) | {a + b for a, b in zip(cjk, cjk[1:])}


# ---- events ---------------------------------------------------------------------------
def normalize_rrule(rrule: str) -> str:
    """Store UNTIL as local wall-clock time, end of day if only a date was given:
    'UNTIL=20261218' → 'UNTIL=20261218T235959' (so a class on the last day still counts);
    'UNTIL=20261219T045959Z' (UTC) → local time."""
    parts = []
    for kv in rrule.upper().removeprefix("RRULE:").strip(";").split(";"):
        k, _, v = kv.partition("=")
        if k == "UNTIL":
            if v.endswith("Z"):
                v = datetime.strptime(v, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc).astimezone(tz()).strftime("%Y%m%dT%H%M%S")
            elif len(v) == 8:
                v += "T235959"
        parts.append(f"{k}={v}")
    return ";".join(parts)


def find_duplicate(title: str, start: datetime, all_day: bool) -> dict | None:
    """Same day, start within 15 minutes, and titles share a word → probably the same event."""
    day = start.date().isoformat()
    for e in db.query("SELECT * FROM events WHERE deleted = 0 AND rrule IS NULL AND substr(start_at, 1, 10) = ?",
                      (day,)):
        other = datetime.fromisoformat(e["start_at"])
        close = all_day == bool(e["all_day"]) and abs((other - start).total_seconds()) <= 15 * 60
        if close and (_words(title) & _words(e["title"]) or title.strip().lower() == e["title"].strip().lower()):
            return e
    return None


def add_event(title: str, start: str, end: str | None = None, all_day: bool | None = None,
              rrule: str | None = None, remind_min: int | None = None, source: str = "user") -> dict:
    title = (title or "").strip()
    if not title:
        raise ValueError("missing title")
    s, is_date = parse_dt(start)
    all_day = is_date if all_day is None else bool(all_day)
    if end:
        e, _ = parse_dt(end)
    else:
        e = s + (timedelta(days=1) if all_day else timedelta(hours=1))
    if e <= s:
        raise ValueError("end must be after start")
    if rrule:
        rrule = normalize_rrule(rrule)
        rrulestr(rrule, dtstart=s.replace(tzinfo=None))  # validate
    dup = None if rrule else find_duplicate(title, s, all_day)
    if dup:
        return {**dup, "duplicate": True}
    if remind_min is None and not all_day:
        remind_min = 15
    cur = db.execute(
        "INSERT INTO events(uid, title, start_at, end_at, all_day, rrule, source, remind_min, created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (str(uuid.uuid4()), title, _iso(s), _iso(e), int(all_day), rrule, source, remind_min, db.now_iso()))
    return get_event(cur.lastrowid)


def get_event(eid: int) -> dict | None:
    return db.one("SELECT * FROM events WHERE id = ? AND deleted = 0", (eid,))


def update_event(eid: int, title: str | None = None, start: str | None = None, end: str | None = None,
                 rrule: str | None = None) -> dict:
    """Change an event. For a repeating event this changes every occurrence (the whole series).
    rrule: None = keep, "" = stop repeating, a rule = repeat like that."""
    ev = get_event(eid)
    if not ev:
        raise ValueError(f"no event #{eid}")
    if ev["source"] == "google":
        raise ValueError("Google Calendar events are read-only here")
    fields: dict = {}
    if title is not None:
        if not title.strip():
            raise ValueError("missing title")
        fields["title"] = title.strip()
    old_s, old_e = datetime.fromisoformat(ev["start_at"]), datetime.fromisoformat(ev["end_at"])
    s, e, all_day = old_s, old_e, bool(ev["all_day"])
    if start:
        s, all_day = parse_dt(start)
        if end:
            e = parse_dt(end)[0]
        elif all_day != bool(ev["all_day"]):      # timed ↔ all day: use that kind's default length
            e = s + (timedelta(days=1) if all_day else timedelta(hours=1))
        else:
            e = s + (old_e - old_s)                # keep the duration
    elif end:
        e = parse_dt(end)[0]
    if e <= s:
        raise ValueError("end must be after start")
    if (s, e) != (old_s, old_e) or all_day != bool(ev["all_day"]):
        fields.update(start_at=_iso(s), end_at=_iso(e), all_day=int(all_day))
        if all_day:
            fields["remind_min"] = None
        elif ev["all_day"]:
            fields["remind_min"] = 15
    if rrule is not None:
        rule = normalize_rrule(rrule) if rrule.strip() else None
        if rule:
            rrulestr(rule, dtstart=s.replace(tzinfo=None))   # validate
        fields["rrule"] = rule
    if fields:
        sets = ", ".join(f"{k} = ?" for k in fields)
        db.execute(f"UPDATE events SET {sets}, synced = 0 WHERE id = ?", (*fields.values(), eid))
    return get_event(eid)


def delete_event(eid: int) -> None:
    ev = get_event(eid)
    if ev and ev["source"] == "google":
        raise ValueError("Google Calendar events are read-only here")
    db.execute("UPDATE events SET deleted = 1, synced = 0 WHERE id = ?", (eid,))


def occurrences(start: datetime, end: datetime) -> list[dict]:
    """All event occurrences overlapping [start, end), recurring ones expanded, sorted by time."""
    out = []
    for ev in db.query("SELECT * FROM events WHERE deleted = 0"):
        s, e = datetime.fromisoformat(ev["start_at"]), datetime.fromisoformat(ev["end_at"])
        dur = e - s
        if ev["rrule"]:
            local = s.astimezone(tz()).replace(tzinfo=None)
            rule = rrulestr(ev["rrule"], dtstart=local)
            window_start = (start - dur).astimezone(tz()).replace(tzinfo=None)
            for occ in rule.between(window_start, end.astimezone(tz()).replace(tzinfo=None), inc=True):
                o = occ.replace(tzinfo=tz())
                if o < end and o + dur > start:
                    out.append({**ev, "start_at": _iso(o), "end_at": _iso(o + dur), "recurring": True,
                                "series_start": ev["start_at"], "series_end": ev["end_at"]})
        elif s < end and e > start:
            out.append(ev)
    return sorted(out, key=lambda x: x["start_at"])


# ---- todos ------------------------------------------------------------------------------
def add_todo(title: str, due: str | None = None, source: str = "user") -> dict:
    title = (title or "").strip()
    if not title:
        raise ValueError("missing title")
    due_iso, remind = None, None
    if due:
        due_dt, day_only = parse_dt(due)
        due_iso = _iso(due_dt)
        remind = None if day_only else 0      # a todo due "on Friday" has no moment to ring at
    dup = db.one("SELECT * FROM todos WHERE deleted = 0 AND done = 0 AND lower(title) = lower(?)", (title,))
    if dup:
        return {**dup, "duplicate": True}
    cur = db.execute("INSERT INTO todos(uid, title, due_at, source, remind_min, created_at) VALUES(?,?,?,?,?,?)",
                     (str(uuid.uuid4()), title, due_iso, source, remind, db.now_iso()))
    return get_todo(cur.lastrowid)


def get_todo(tid: int) -> dict | None:
    return db.one("SELECT * FROM todos WHERE id = ? AND deleted = 0", (tid,))


def find_todo(ref: str | int) -> dict | None:
    """By id, or by (part of) the title among open todos."""
    if isinstance(ref, int) or str(ref).isdigit():
        return get_todo(int(ref))
    q = str(ref).strip().lower()
    rows = db.query("SELECT * FROM todos WHERE deleted = 0 AND done = 0 ORDER BY id DESC")
    return next((t for t in rows if t["title"].lower() == q), None) or \
        next((t for t in rows if q in t["title"].lower() or t["title"].lower() in q), None)


def set_todo_done(tid: int, done: bool = True) -> dict | None:
    db.execute("UPDATE todos SET done = ?, done_at = ?, synced = 0 WHERE id = ?",
               (int(done), db.now_iso() if done else None, tid))
    return get_todo(tid)


def update_todo(tid: int, title: str | None = None, due: str | None = None) -> dict:
    """due: None = keep, "" = no deadline, a date or date+time = new deadline."""
    td = get_todo(tid)
    if not td:
        raise ValueError(f"no todo #{tid}")
    fields: dict = {}
    if title is not None:
        if not title.strip():
            raise ValueError("missing title")
        fields["title"] = title.strip()
    if due is not None:
        if due.strip():
            due_dt, day_only = parse_dt(due)
            fields.update(due_at=_iso(due_dt), remind_min=None if day_only else 0)
        else:
            fields.update(due_at=None, remind_min=None)
    if fields:
        sets = ", ".join(f"{k} = ?" for k in fields)
        db.execute(f"UPDATE todos SET {sets}, synced = 0 WHERE id = ?", (*fields.values(), tid))
    return get_todo(tid)


def delete_todo(tid: int) -> None:
    db.execute("UPDATE todos SET deleted = 1, synced = 0 WHERE id = ?", (tid,))


def open_todos() -> list[dict]:
    return db.query("SELECT * FROM todos WHERE deleted = 0 AND done = 0 "
                    "ORDER BY due_at IS NULL, due_at, id")


def todos_due_between(start: datetime, end: datetime) -> list[dict]:
    """Todos (open or done) whose deadline falls in [start, end) — for the month calendar."""
    rows = db.query("SELECT * FROM todos WHERE deleted = 0 AND due_at IS NOT NULL ORDER BY due_at")
    return [r for r in rows if start <= datetime.fromisoformat(r["due_at"]) < end]


def recent_done(hours: int = 24) -> list[dict]:
    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="seconds")  # done_at is UTC
    return db.query("SELECT * FROM todos WHERE deleted = 0 AND done = 1 AND done_at >= ? ORDER BY done_at DESC",
                    (since,))


# ---- the block the assistant sees ---------------------------------------------------------
def _fmt(ev: dict) -> str:
    s = datetime.fromisoformat(ev["start_at"]).astimezone(tz())
    when = s.strftime("%a %b %d") + ("" if ev["all_day"] else s.strftime(" %H:%M"))
    tag = " (Google)" if ev["source"] == "google" else ""
    rep = " (repeats)" if ev.get("recurring") else ""
    return f"- #{ev['id']} {when} {ev['title']}{tag}{rep}"


def agenda_block(at: datetime | None = None) -> str:
    at = at or now()
    day0 = at.replace(hour=0, minute=0, second=0, microsecond=0)
    today = occurrences(day0, day0 + timedelta(days=1))
    upcoming = [e for e in occurrences(day0 + timedelta(days=1), day0 + timedelta(days=15))
                if e["source"] != "google" or e["start_at"] < (day0 + timedelta(days=2)).isoformat()]
    parts = [f"Now: {at.strftime('%A %Y-%m-%d %H:%M')} ({config.tz_name()})"]
    parts.append("Today:\n" + ("\n".join(_fmt(e) for e in today) or "- nothing scheduled"))
    if upcoming:
        parts.append("Next two weeks:\n" + "\n".join(_fmt(e) for e in upcoming[:15]))
    todos = open_todos()
    if todos:
        lines = [f"- #{t['id']} {t['title']}" + (f" (due {t['due_at'][:16].replace('T', ' ')})" if t["due_at"] else "")
                 for t in todos[:20]]
        parts.append("Open todos:\n" + "\n".join(lines))
    return "\n\n".join(parts)
