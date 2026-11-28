"""Push events and timed todos to Apple Calendar (iCloud) over CalDAV.

Why: the user then gets native iPhone / Apple Watch notifications, even when this app is closed.
Direction is one-way (Homebase → iCloud). Edits made in Apple Calendar do not come back.

Setup: ICLOUD_USER (Apple ID) + ICLOUD_APP_PASSWORD (an app-specific password from
account.apple.com — never the real Apple ID password). A calendar called ICLOUD_CALENDAR_NAME
("Homebase") is created if it doesn't exist.

Note: since iOS 13 the Reminders app no longer uses CalDAV, so todos with a due time are written
as short calendar events prefixed with ☐.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from xml.etree import ElementTree as ET

from .. import config, db

NS = {"d": "DAV:", "c": "urn:ietf:params:xml:ns:caldav"}
STATE = {"status": "not synced yet"}

VTIMEZONE_NY = [
    "BEGIN:VTIMEZONE", "TZID:America/New_York",
    "BEGIN:DAYLIGHT", "TZOFFSETFROM:-0500", "TZOFFSETTO:-0400", "TZNAME:EDT",
    "DTSTART:19700308T020000", "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU", "END:DAYLIGHT",
    "BEGIN:STANDARD", "TZOFFSETFROM:-0400", "TZOFFSETTO:-0500", "TZNAME:EST",
    "DTSTART:19701101T020000", "RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU", "END:STANDARD",
    "END:VTIMEZONE"]


def configured() -> bool:
    return bool(config.icloud_user() and config.icloud_password())


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;").replace("\n", "\\n")


def _rrule_for_ics(rrule: str, tz_name: str) -> str:
    """Our UNTIL is local ('20261218' or '20261218T235959'); iCalendar wants UTC when DTSTART has a zone."""
    from zoneinfo import ZoneInfo
    parts = []
    for kv in rrule.split(";"):
        k, _, v = kv.partition("=")
        if k.upper() == "UNTIL" and not v.endswith("Z"):
            local = datetime.strptime(v[:8] + (v[9:15] if "T" in v else "235959"), "%Y%m%d%H%M%S")
            v = local.replace(tzinfo=ZoneInfo(tz_name)).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        parts.append(f"{k}={v}")
    return ";".join(parts)


def vevent_lines(uid: str, title: str, start: str, end: str, all_day: bool, remind_min: int | None,
                 rrule: str | None = None, tz_name: str | None = None) -> list[str]:
    """One VEVENT. Timed events use the user's zone when we can describe it (New York, with DST rules),
    else UTC. Recurring events need the local zone so a weekly 9am class stays at 9am across DST."""
    tz_name = tz_name or config.tz_name()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    s, e = datetime.fromisoformat(start), datetime.fromisoformat(end)
    use_ny = tz_name == "America/New_York" and not all_day
    lines = ["BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{stamp}", f"SUMMARY:{_esc(title)}"]
    if all_day:
        lines += [f"DTSTART;VALUE=DATE:{s:%Y%m%d}", f"DTEND;VALUE=DATE:{max(e, s + timedelta(days=1)):%Y%m%d}"]
    elif use_ny:
        from zoneinfo import ZoneInfo
        ny = ZoneInfo("America/New_York")
        lines += [f"DTSTART;TZID=America/New_York:{s.astimezone(ny):%Y%m%dT%H%M%S}",
                  f"DTEND;TZID=America/New_York:{e.astimezone(ny):%Y%m%dT%H%M%S}"]
    else:
        utc = timezone.utc
        lines += [f"DTSTART:{s.astimezone(utc):%Y%m%dT%H%M%SZ}", f"DTEND:{e.astimezone(utc):%Y%m%dT%H%M%SZ}"]
    if rrule:
        lines.append(f"RRULE:{_rrule_for_ics(rrule, tz_name)}")
    if remind_min is not None:
        lines += ["BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{_esc(title)}",
                  f"TRIGGER:-PT{int(remind_min)}M", "END:VALARM"]
    return lines + ["END:VEVENT"]


def _calendar(events: list[list[str]], name: str | None = None, tz_name: str | None = None) -> str:
    tz_name = tz_name or config.tz_name()
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Homebase//EN", "CALSCALE:GREGORIAN"]
    if name:   # for subscribed feeds: a display name and a hint to refresh often
        lines += [f"X-WR-CALNAME:{_esc(name)}", "REFRESH-INTERVAL;VALUE=DURATION:PT15M", "X-PUBLISHED-TTL:PT15M"]
    if tz_name == "America/New_York":
        lines += VTIMEZONE_NY
    for ev in events:
        lines += ev
    return "\r\n".join(lines + ["END:VCALENDAR"]) + "\r\n"


def to_ics(uid: str, title: str, start: str, end: str, all_day: bool, remind_min: int | None,
           rrule: str | None = None, tz_name: str | None = None) -> str:
    """One VEVENT wrapped in its own VCALENDAR (what CalDAV PUT expects)."""
    return _calendar([vevent_lines(uid, title, start, end, all_day, remind_min, rrule, tz_name)], tz_name=tz_name)


def feed() -> str:
    """All of Homebase's own events + open todos with a due time, as one subscribable calendar.
    (Google events are left out: the user already has those in their Google calendar.)"""
    evs = [vevent_lines(e["uid"], e["title"], e["start_at"], e["end_at"], bool(e["all_day"]), e["remind_min"], e["rrule"])
           for e in db.query("SELECT * FROM events WHERE deleted = 0 AND source != 'google'")]
    for t in db.query("SELECT * FROM todos WHERE deleted = 0 AND done = 0 AND due_at IS NOT NULL AND remind_min IS NOT NULL"):
        due = datetime.fromisoformat(t["due_at"])
        evs.append(vevent_lines(t["uid"], "☐ " + t["title"], (due - timedelta(minutes=15)).isoformat(), due.isoformat(),
                                False, t["remind_min"]))
    return _calendar(evs, name=config.ICLOUD_CALENDAR_NAME)


async def _req(client, method: str, url: str, body: str | None = None, depth: int | None = None,
               ctype: str = "application/xml; charset=utf-8"):
    headers = {"Content-Type": ctype}
    if depth is not None:
        headers["Depth"] = str(depth)
    return await client.request(method, url, content=body.encode() if body else None, headers=headers)


def _href(xml: str, path: str) -> str | None:
    el = ET.fromstring(xml).find(path, NS)
    return el.text.strip() if el is not None and el.text else None


def _abs(base: str, href: str) -> str:
    return href if href.startswith("http") else re.match(r"https?://[^/]+", base).group(0) + href


async def _calendar_url(client) -> str:
    cached = db.get_kv("icloud_calendar_url")
    if cached:
        return cached
    base = config.ICLOUD_CALDAV
    r = await _req(client, "PROPFIND", base + "/", depth=0,
                   body='<d:propfind xmlns:d="DAV:"><d:prop><d:current-user-principal/></d:prop></d:propfind>')
    if r.status_code == 401:
        raise RuntimeError("Apple ID or app-specific password rejected")
    principal = _abs(base, _href(r.text, ".//d:current-user-principal/d:href"))
    r = await _req(client, "PROPFIND", principal, depth=0, body=(
        '<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
        '<d:prop><c:calendar-home-set/></d:prop></d:propfind>'))
    home = _abs(principal, _href(r.text, ".//c:calendar-home-set/d:href")).rstrip("/") + "/"
    r = await _req(client, "PROPFIND", home, depth=1,
                   body='<d:propfind xmlns:d="DAV:"><d:prop><d:displayname/></d:prop></d:propfind>')
    url = None
    for resp in ET.fromstring(r.text).findall("d:response", NS):
        name = resp.find(".//d:displayname", NS)
        if name is not None and (name.text or "").strip() == config.ICLOUD_CALENDAR_NAME:
            url = _abs(home, resp.find("d:href", NS).text.strip())
            break
    if not url:
        url = home + "homebase/"
        r = await _req(client, "MKCALENDAR", url, body=(
            '<c:mkcalendar xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:set><d:prop>'
            f'<d:displayname>{config.ICLOUD_CALENDAR_NAME}</d:displayname>'
            '<c:supported-calendar-component-set><c:comp name="VEVENT"/></c:supported-calendar-component-set>'
            '</d:prop></d:set></c:mkcalendar>'))
        if r.status_code not in (200, 201):
            raise RuntimeError(f"could not create the calendar ({r.status_code})")
    url = url.rstrip("/") + "/"
    db.set_kv("icloud_calendar_url", url)
    return url


def pending_changes() -> tuple[list[dict], list[dict]]:
    events = db.query("SELECT * FROM events WHERE synced = 0 AND source != 'google'")
    todos = db.query("SELECT * FROM todos WHERE synced = 0")
    return events, todos


async def sync_once() -> int:
    """Push unsynced changes. Returns how many items were written or removed."""
    if not configured():
        return 0
    from ..llm import httpx
    events, todos = pending_changes()
    if not events and not todos:
        return 0
    n = 0
    async with httpx.AsyncClient(auth=(config.icloud_user(), config.icloud_password()), timeout=30,
                                 follow_redirects=True) as client:
        url = await _calendar_url(client)
        for e in events:
            target = f"{url}{e['uid']}.ics"
            if e["deleted"]:
                r = await client.delete(target)
            else:
                r = await _req(client, "PUT", target, ctype="text/calendar; charset=utf-8", body=to_ics(
                    e["uid"], e["title"], e["start_at"], e["end_at"], bool(e["all_day"]), e["remind_min"], e["rrule"]))
            if r.status_code in (200, 201, 204, 404):
                db.execute("UPDATE events SET synced = 1 WHERE id = ?", (e["id"],))
                n += 1
        for t in todos:
            target = f"{url}{t['uid']}.ics"
            if t["deleted"] or t["done"] or not t["due_at"] or t["remind_min"] is None:
                r = await client.delete(target)          # only open todos with a time live in the calendar
            else:
                due = datetime.fromisoformat(t["due_at"])
                r = await _req(client, "PUT", target, ctype="text/calendar; charset=utf-8", body=to_ics(
                    t["uid"], "☐ " + t["title"], (due - timedelta(minutes=15)).isoformat(), due.isoformat(),
                    False, t["remind_min"]))
            if r.status_code in (200, 201, 204, 404):
                db.execute("UPDATE todos SET synced = 1 WHERE id = ?", (t["id"],))
                n += 1
    STATE["status"] = f"synced to “{config.ICLOUD_CALENDAR_NAME}” at {datetime.now():%H:%M}"
    return n
