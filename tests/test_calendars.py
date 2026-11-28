from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from homebase import schedule
from homebase.calendars import apple, google

NY = ZoneInfo("America/New_York")

ICS = """BEGIN:VCALENDAR
BEGIN:VEVENT
UID:calc@google
SUMMARY:MATH 323 Lecture
DTSTART;TZID=America/New_York:20261130T100000
DTEND;TZID=America/New_York:20261130T111500
RRULE:FREQ=WEEKLY;BYDAY=MO,WE;UNTIL=20261231T045959Z
EXDATE;TZID=America/New_York:20261202T100000
END:VEVENT
BEGIN:VEVENT
UID:calc@google
RECURRENCE-ID;TZID=America/New_York:20261207T100000
SUMMARY:MATH 323 Lecture (moved)
DTSTART;TZID=America/New_York:20261207T130000
DTEND;TZID=America/New_York:20261207T141500
END:VEVENT
BEGIN:VEVENT
UID:break@google
SUMMARY:Winter break
DTSTART;VALUE=DATE:20261219
DTEND;VALUE=DATE:20261220
END:VEVENT
BEGIN:VEVENT
UID:utc@google
SUMMARY:Club meeting\\, room 2
DTSTART:20261201T230000Z
DTEND:20261202T000000Z
END:VEVENT
BEGIN:VEVENT
UID:gone@google
SUMMARY:Cancelled thing
STATUS:CANCELLED
DTSTART:20261203T150000Z
END:VEVENT
END:VCALENDAR
"""


def test_google_ics_expansion():
    start = datetime(2026, 11, 30, tzinfo=NY)
    occ = google.expand(google.parse(ICS, NY), start, start + timedelta(days=21), NY)
    lectures = [o for o in occ if o["title"].startswith("MATH")]
    days = [o["start_at"][:16] for o in lectures]
    assert "2026-12-02T10:00" not in days                         # EXDATE removed it
    assert "2026-12-07T13:00" in days and "2026-12-07T10:00" not in days   # edited occurrence moved
    assert [o for o in lectures if o["start_at"].startswith("2026-12-07")][0]["title"].endswith("(moved)")
    club = [o for o in occ if o["title"].startswith("Club")][0]
    assert club["title"] == "Club meeting, room 2" and club["start_at"].startswith("2026-12-01T18:00")  # UTC → NY
    assert any(o["all_day"] and o["title"] == "Winter break" for o in occ)
    assert not any("Cancelled" in o["title"] for o in occ)


def test_google_rows_are_replaced_and_read_only():
    start = datetime(2026, 11, 30, tzinfo=NY)
    occ = google.expand(google.parse(ICS, NY), start, start + timedelta(days=21), NY)
    google.replace_rows(occ)
    google.replace_rows(occ)                                       # second sync doesn't duplicate
    rows = schedule.occurrences(start, start + timedelta(days=21))
    assert len(rows) == len(occ)
    try:
        schedule.update_event(rows[0]["id"], title="hack")
        raise AssertionError("should be read-only")
    except ValueError:
        pass


def test_apple_ics_uses_local_zone_and_alarm():
    ics = apple.to_ics("u1", "Office hours, Prof. Lee", "2026-12-01T15:00-05:00", "2026-12-01T16:00-05:00",
                       False, 15, rrule="FREQ=WEEKLY", tz_name="America/New_York")
    assert "DTSTART;TZID=America/New_York:20261201T150000" in ics
    assert "BEGIN:VTIMEZONE" in ics and "RRULE:FREQ=WEEKLY" in ics
    assert "SUMMARY:Office hours\\, Prof. Lee" in ics and "TRIGGER:-PT15M" in ics
    assert ics.endswith("\r\n")


def test_apple_ics_all_day_and_other_zone():
    ics = apple.to_ics("u2", "Move-out day", "2026-12-20T00:00-05:00", "2026-12-21T00:00-05:00", True, None)
    assert "DTSTART;VALUE=DATE:20261220" in ics and "VALARM" not in ics
    ics2 = apple.to_ics("u3", "Call home", "2026-12-01T09:00+08:00", "2026-12-01T09:30+08:00", False, None,
                        tz_name="Asia/Shanghai")
    assert "DTSTART:20261201T010000Z" in ics2


def test_only_local_changes_are_pushed():
    schedule.add_event("Mine", "2026-12-01T10:00")
    google.replace_rows([{"uid": "g:x", "title": "From Google", "start_at": "2026-12-01T11:00-05:00",
                          "end_at": "2026-12-01T12:00-05:00", "all_day": False}])
    events, _ = apple.pending_changes()
    assert [e["title"] for e in events] == ["Mine"]
