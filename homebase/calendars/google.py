"""Import Google Calendar (read-only) from its private iCal (.ics) address.

Google Calendar → Settings → your calendar → "Secret address in iCal format". Put one or more of
those URLs in Settings → Calendar sync (or GOOGLE_ICS_URLS in .env). No OAuth needed, and Homebase never writes back to Google.

The small .ics parser below handles what Google actually sends: all-day / timezone / UTC times,
RRULE repeats, EXDATE exceptions, single edited occurrences (RECURRENCE-ID) and cancelled events.
Occurrences in a rolling window are stored as plain rows with source='google'.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from dateutil.rrule import rrulestr

from .. import config, db, schedule

WINDOW_PAST_DAYS = 92         # about three months back …
WINDOW_FUTURE_DAYS = 183      # … and half a year ahead; the window moves along with today on every sync
STATE = {"status": "not synced yet"}


def configured() -> bool:
    return bool(config.google_ics_urls())


def _unfold(text: str) -> list[str]:
    out: list[str] = []
    for line in text.replace("\r\n", "\n").split("\n"):
        if line[:1] in (" ", "\t") and out:
            out[-1] += line[1:]
        elif line:
            out.append(line)
    return out


def _split(line: str) -> tuple[str, dict, str]:
    head, _, value = line.partition(":")
    name, *params = head.split(";")
    return name.upper(), {k.upper(): v for k, _, v in (p.partition("=") for p in params)}, value


def _dt(value: str, params: dict, tz: ZoneInfo) -> tuple[datetime, bool]:
    value = value.strip()
    if params.get("VALUE") == "DATE" or len(value) == 8:
        return datetime.strptime(value[:8], "%Y%m%d").replace(tzinfo=tz), True
    if value.endswith("Z"):
        return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc).astimezone(tz), False
    try:
        src = ZoneInfo(params["TZID"]) if params.get("TZID") else tz
    except Exception:  # noqa: BLE001 — unknown TZID: assume the user's zone
        src = tz
    return datetime.strptime(value[:15], "%Y%m%dT%H%M%S").replace(tzinfo=src).astimezone(tz), False


def _unescape(s: str) -> str:
    return s.replace("\\n", " ").replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\").strip()


def parse(text: str, tz: ZoneInfo | None = None) -> list[dict]:
    """Raw VEVENTs → dicts with start/end (aware), all_day, rrule, exdates, uid, recurrence_id."""
    tz = tz or ZoneInfo(config.tz_name())
    events, cur = [], None
    for line in _unfold(text):
        if line == "BEGIN:VEVENT":
            cur = {"exdates": [], "title": "(no title)"}
        elif line == "END:VEVENT":
            if cur and cur.get("start"):
                events.append(cur)
            cur = None
        elif cur is not None:
            name, params, value = _split(line)
            if name == "SUMMARY":
                cur["title"] = _unescape(value) or "(no title)"
            elif name == "UID":
                cur["uid"] = value.strip()
            elif name == "STATUS":
                cur["status"] = value.strip().upper()
            elif name == "DTSTART":
                cur["start"], cur["all_day"] = _dt(value, params, tz)
            elif name == "DTEND":
                cur["end"], _ = _dt(value, params, tz)
            elif name == "RRULE":
                cur["rrule"] = value.strip()
            elif name == "EXDATE":
                cur["exdates"] += [_dt(v, params, tz)[0] for v in value.split(",") if v.strip()]
            elif name == "RECURRENCE-ID":
                cur["recurrence_id"], _ = _dt(value, params, tz)
    return events


def _naive_rrule(rule: str, tz: ZoneInfo) -> str:
    """dateutil needs UNTIL in the same (naive local) form as dtstart."""
    parts = []
    for kv in rule.split(";"):
        k, _, v = kv.partition("=")
        if k.upper() == "UNTIL" and v.endswith("Z"):
            u = datetime.strptime(v, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc).astimezone(tz)
            v = u.strftime("%Y%m%dT%H%M%S")
        elif k.upper() == "UNTIL" and len(v) == 8:
            v += "T235959"
        parts.append(f"{k}={v}")
    return ";".join(parts)


def expand(raw: list[dict], start: datetime, end: datetime, tz: ZoneInfo) -> list[dict]:
    """Concrete occurrences in [start, end)."""
    overrides = {(e.get("uid"), e["recurrence_id"]): e for e in raw if e.get("recurrence_id")}
    out = []
    for e in raw:
        if e.get("recurrence_id"):
            continue  # handled through `overrides`
        dur = e.get("end", e["start"] + (timedelta(days=1) if e["all_day"] else timedelta(hours=1))) - e["start"]
        if e.get("rrule"):
            rule = rrulestr(_naive_rrule(e["rrule"], tz), dtstart=e["start"].replace(tzinfo=None))
            ex = {x.replace(tzinfo=None) for x in e["exdates"]}
            times = [o.replace(tzinfo=tz) for o in rule.between((start - dur).replace(tzinfo=None),
                                                               end.replace(tzinfo=None), inc=True) if o not in ex]
        else:
            times = [e["start"]]
        for t in times:
            occ = overrides.get((e.get("uid"), t))
            if occ:   # this one occurrence was edited (or cancelled) on its own
                if occ.get("status") == "CANCELLED":
                    continue
                t, title = occ["start"], occ["title"]
                d = occ.get("end", occ["start"] + dur) - occ["start"]
            else:
                title, d = e["title"], dur
            if e.get("status") == "CANCELLED" or not (t < end and t + d > start):
                continue
            out.append({"uid": f"g:{e.get('uid', title)}:{t.isoformat()}", "title": title,
                        "start_at": t.isoformat(timespec="minutes"), "end_at": (t + d).isoformat(timespec="minutes"),
                        "all_day": e["all_day"]})
    return sorted(out, key=lambda x: x["start_at"])


def replace_rows(occurrences: list[dict]) -> int:
    with db._lock:
        c = db.conn()
        c.execute("DELETE FROM events WHERE source = 'google'")
        c.executemany("INSERT OR IGNORE INTO events(uid, title, start_at, end_at, all_day, source, synced, created_at) "
                      "VALUES(?,?,?,?,?, 'google', 1, ?)",
                      [(o["uid"], o["title"], o["start_at"], o["end_at"], int(o["all_day"]), db.now_iso())
                       for o in occurrences])
        c.commit()
    return len(occurrences)


async def sync_once() -> int:
    urls = config.google_ics_urls()
    if not urls:
        return 0
    from ..llm import httpx
    tz = schedule.tz()
    now = datetime.now(tz)
    start = (now - timedelta(days=WINDOW_PAST_DAYS)).replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=WINDOW_PAST_DAYS + WINDOW_FUTURE_DAYS)
    occ = []
    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
        for url in urls:
            r = await client.get(url)
            r.raise_for_status()
            occ += expand(parse(r.text, tz), start, end, tz)
    n = replace_rows(occ)
    STATE["status"] = f"synced {n} events at {datetime.now(tz):%H:%M}"
    return n
