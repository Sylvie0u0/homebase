from datetime import datetime, timedelta

import pytest

from homebase import schedule


def test_parse_dt_date_and_time():
    d, all_day = schedule.parse_dt("2026-12-01")
    assert all_day and d.hour == 0
    t, all_day = schedule.parse_dt("2026-12-01 15:30")
    assert not all_day and (t.hour, t.minute) == (15, 30)
    assert t.utcoffset() == timedelta(hours=-5)   # New York in December


def test_add_event_defaults_to_one_hour_and_reminder():
    ev = schedule.add_event("Dentist", "2026-12-01T15:00")
    assert ev["end_at"].startswith("2026-12-01T16:00")
    assert ev["remind_min"] == 15


def test_end_before_start_is_rejected():
    with pytest.raises(ValueError):
        schedule.add_event("Bad", "2026-12-01T15:00", "2026-12-01T14:00")


def test_duplicate_detection_same_day_close_time_shared_word():
    a = schedule.add_event("Dentist appointment", "2026-12-01T15:00")
    b = schedule.add_event("dentist", "2026-12-01T15:10")
    assert b["duplicate"] and b["id"] == a["id"]
    c = schedule.add_event("Gym", "2026-12-01T15:00")           # different title → not a duplicate
    assert "duplicate" not in c


def test_weekly_event_expands_and_keeps_local_time_across_dst():
    schedule.add_event("Calc lecture", "2027-03-01T09:00", rrule="FREQ=WEEKLY;BYDAY=MO")
    start = datetime.fromisoformat("2027-03-01T00:00-05:00")
    occ = schedule.occurrences(start, start + timedelta(days=21))
    assert len(occ) == 3
    # DST starts 2027-03-14: the lecture must still be at 9:00 local time
    assert [o["start_at"][11:16] for o in occ] == ["09:00", "09:00", "09:00"]
    assert occ[2]["start_at"].endswith("-04:00")


def test_update_event_keeps_duration():
    ev = schedule.add_event("Study group", "2026-12-02T18:00", "2026-12-02T20:00")
    moved = schedule.update_event(ev["id"], start="2026-12-03T19:00")
    assert moved["start_at"].startswith("2026-12-03T19:00") and moved["end_at"].startswith("2026-12-03T21:00")
    assert moved["synced"] == 0


def test_todos_find_complete_and_dedupe():
    t = schedule.add_todo("Email professor about extension")
    assert schedule.add_todo("email professor about extension")["duplicate"]
    found = schedule.find_todo("professor")
    assert found["id"] == t["id"]
    schedule.set_todo_done(t["id"])
    assert schedule.open_todos() == []
    assert schedule.recent_done()[0]["id"] == t["id"]


def test_agenda_block_lists_today_and_todos():
    now = schedule.now()
    schedule.add_event("Lab", now.replace(hour=23, minute=0).isoformat(timespec="minutes"))
    schedule.add_todo("Buy milk")
    block = schedule.agenda_block(now)
    assert "Lab" in block and "Buy milk" in block and "Today:" in block


def test_utc_times_from_the_model_parse_on_every_python():
    dt, all_day = schedule.parse_dt("2026-12-03T20:00Z")
    assert not all_day and dt.isoformat().startswith("2026-12-03T15:00")      # 20:00 UTC = 3 pm New York
