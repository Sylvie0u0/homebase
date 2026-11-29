"""Editing in the calendar, reminders, check-ins (proactive messages) and Web Push."""
import asyncio
import base64
import json
from datetime import datetime, timedelta, timezone

import pytest
from starlette.testclient import TestClient

from homebase import context, db, proactive, push, schedule
from homebase.calendars import google
from homebase.main import app


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def sent(monkeypatch):
    """Record pushes instead of sending them."""
    out = []

    async def fake_send(title, body, tag=None, url="/"):
        out.append({"title": title, "body": body, "tag": tag})
        return 1
    monkeypatch.setattr(push, "send", fake_send)
    return out


def minute(dt=None):
    return (dt or schedule.now()).replace(second=0, microsecond=0)


def ago(**kw):
    """A UTC timestamp in the past, the way messages store created_at."""
    return (datetime.now(timezone.utc) - timedelta(**kw)).isoformat(timespec="seconds")


def rows(kind):
    return db.query("SELECT * FROM messages WHERE kind = ? ORDER BY id", (kind,))


def awake_now():
    """Pick quiet hours so that 'now' is one hour after quiet time ended (the morning window)."""
    now = minute()
    db.set_setting("quiet_end", (now - timedelta(hours=1)).strftime("%H:%M"))
    db.set_setting("quiet_start", (now + timedelta(hours=5)).strftime("%H:%M"))
    return now


# ---- editing events / todos ------------------------------------------------------------------
def test_edit_event_title_time_and_repeat():
    with TestClient(app) as c:
        ev = c.post("/api/events", json={"title": "Dentist", "start": "2026-12-03T15:00"}).json()
        out = c.put(f"/api/events/{ev['id']}", json={"title": "Dentist (cleaning)", "start": "2026-12-03T16:00",
                                                    "end": "2026-12-03T17:30"}).json()
        assert out["title"] == "Dentist (cleaning)" and out["start_at"].startswith("2026-12-03T16:00")
        assert out["end_at"].startswith("2026-12-03T17:30") and out["remind_min"] == 15
        out = c.put(f"/api/events/{ev['id']}", json={"start": "2026-12-04"}).json()          # → all day
        assert out["all_day"] == 1 and out["remind_min"] is None and out["end_at"].startswith("2026-12-05")
        out = c.put(f"/api/events/{ev['id']}", json={"start": "2026-12-04T09:00", "rrule": "FREQ=WEEKLY"}).json()
        assert out["rrule"] == "FREQ=WEEKLY" and out["all_day"] == 0 and out["remind_min"] == 15
        assert c.put(f"/api/events/{ev['id']}", json={"start": "2026-12-04T09:00", "end": "2026-12-04T08:00"}
                     ).status_code == 400
        assert c.put(f"/api/events/{ev['id']}", json={"rrule": ""}).json()["rrule"] is None


def test_editing_a_repeating_class_moves_every_time_and_keeps_its_rule():
    ev = schedule.add_event("Calc", "2026-12-01T10:00", "2026-12-01T11:15", rrule="FREQ=WEEKLY;BYDAY=TU,TH;UNTIL=20261218")
    occ = schedule.occurrences(datetime.fromisoformat("2026-12-08T00:00-05:00"), datetime.fromisoformat("2026-12-09T00:00-05:00"))
    assert occ[0]["series_start"].startswith("2026-12-01T10:00")          # the UI edits the series, not one day
    with TestClient(app) as c:
        c.put(f"/api/events/{ev['id']}", json={"start": "2026-12-01T10:30", "end": "2026-12-01T11:45"})
    occ = schedule.occurrences(datetime.fromisoformat("2026-12-01T00:00-05:00"), datetime.fromisoformat("2026-12-31T00:00-05:00"))
    assert [o["start_at"][5:16] for o in occ] == ["12-01T10:30", "12-03T10:30", "12-08T10:30", "12-10T10:30",
                                                  "12-15T10:30", "12-17T10:30"]


def test_google_events_stay_read_only():
    google.replace_rows([{"uid": "g:1", "title": "MATH 323", "start_at": "2026-12-01T09:00-05:00",
                          "end_at": "2026-12-01T10:00-05:00", "all_day": False}])
    gid = db.one("SELECT id FROM events WHERE source = 'google'")["id"]
    with TestClient(app) as c:
        assert c.put(f"/api/events/{gid}", json={"title": "x"}).status_code == 400


def test_edit_todo_deadline():
    with TestClient(app) as c:
        td = c.post("/api/todos", json={"title": "Essay"}).json()
        out = c.put(f"/api/todos/{td['id']}", json={"title": "Essay draft", "due": "2026-12-04T23:59"}).json()
        assert out["title"] == "Essay draft" and out["due_at"].startswith("2026-12-04T23:59") and out["remind_min"] == 0
        out = c.put(f"/api/todos/{td['id']}", json={"due": "2026-12-05"}).json()
        assert out["due_at"].startswith("2026-12-05T00:00") and out["remind_min"] is None
        out = c.put(f"/api/todos/{td['id']}", json={"due": ""}).json()
        assert out["due_at"] is None
        assert c.put(f"/api/todos/{td['id']}", json={"title": "  "}).status_code == 400


# ---- reminders ---------------------------------------------------------------------------------
def test_event_reminder_rings_once_at_the_right_minute(sent):
    now = minute()
    start = now + timedelta(minutes=16)
    schedule.add_event("Dentist", start.isoformat())
    assert run(proactive.tick(now))["reminders"] == 0                       # 16 min before: not yet
    assert run(proactive.tick(now + timedelta(minutes=1)))["reminders"] == 1
    assert run(proactive.tick(now + timedelta(minutes=2)))["reminders"] == 0   # never twice
    (note,) = rows("reminder")
    assert note["role"] == "notice" and "Dentist" in note["content"] and "15" in note["content"]
    assert len(sent) == 1 and "Dentist" in sent[0]["body"]
    assert all(m["role"] != "notice" for m in context.history())            # the model never sees reminder notes


def test_no_reminders_for_google_all_day_or_when_switched_off(sent):
    now = minute()
    google.replace_rows([{"uid": "g:1", "title": "MATH 323", "start_at": (now + timedelta(minutes=10)).isoformat(),
                          "end_at": (now + timedelta(minutes=70)).isoformat(), "all_day": False}])
    schedule.add_event("Holiday", now.date().isoformat())
    assert run(proactive.tick(now))["reminders"] == 0
    db.set_setting("reminders", "0")
    schedule.add_event("Dentist", (now + timedelta(minutes=10)).isoformat())
    assert run(proactive.tick(now))["reminders"] == 0 and not sent


def test_timed_todo_rings_when_due_but_a_day_only_todo_never_does(sent):
    now = minute()
    schedule.add_todo("Submit essay", now.isoformat())
    schedule.add_todo("Buy flowers", now.date().isoformat())
    assert run(proactive.tick(now))["reminders"] == 1
    assert "Submit essay" in rows("reminder")[0]["content"]


def test_reminder_survives_a_short_restart_but_not_a_long_one(sent):
    now = minute()
    schedule.add_event("Lab", (now + timedelta(minutes=10)).isoformat())   # should have rung 5 min ago
    assert run(proactive.tick(now))["reminders"] == 1
    schedule.add_event("Old", (now - timedelta(minutes=30)).isoformat())   # long gone
    assert run(proactive.tick(now))["reminders"] == 0


# ---- check-ins ---------------------------------------------------------------------------------
def test_quiet_hours_wrap_midnight():
    db.set_setting("quiet_start", "23:00"); db.set_setting("quiet_end", "08:00")
    at = lambda h, m=0: minute().replace(hour=h, minute=m)                     # noqa: E731
    assert proactive.in_quiet(at(23, 30)) and proactive.in_quiet(at(3)) and not proactive.in_quiet(at(8))
    db.set_setting("quiet_start", "01:00"); db.set_setting("quiet_end", "07:00")
    assert proactive.in_quiet(at(1)) and not proactive.in_quiet(at(0, 30)) and not proactive.in_quiet(at(7))


def test_check_ins_are_off_by_default(sent):
    now = awake_now()
    assert run(proactive.tick(now))["checkin"] is None and not rows("proactive")


def test_morning_check_in_then_waits_for_a_reply(sent):
    now = awake_now()
    db.set_setting("proactive", "1")
    assert run(proactive.tick(now))["checkin"] == "morning"
    (msg,) = rows("proactive")
    assert msg["role"] == "assistant" and sent[-1]["tag"] == "checkin"
    schedule.add_event("Exam", (now - timedelta(hours=2)).isoformat(), (now - timedelta(minutes=30)).isoformat())
    assert run(proactive.tick(now))["checkin"] is None                    # unanswered → stay quiet
    db.execute("INSERT INTO messages(turn_id, role, content, created_at) VALUES('t', 'user', 'hi', ?)",
               (ago(hours=1),))
    assert run(proactive.tick(now))["checkin"] == "after"                 # "how did the exam go?"
    assert "Exam" in rows("proactive")[-1]["content"]


def test_daily_cap_and_not_interrupting_a_conversation(sent):
    now = awake_now()
    db.set_setting("proactive", "1"); db.set_setting("proactive_max", "1")
    db.execute("INSERT INTO messages(turn_id, role, content, created_at) VALUES('t', 'user', 'hi', ?)", (db.now_iso(),))
    assert run(proactive.tick(now))["checkin"] is None                    # they're typing right now
    db.execute("UPDATE messages SET created_at = ?", (ago(hours=1),))
    assert run(proactive.tick(now))["checkin"] == "morning"
    db.execute("INSERT INTO messages(turn_id, role, content, created_at) VALUES('t', 'user', 'yo', ?)",
               (ago(minutes=40),))
    schedule.add_event("Exam", (now - timedelta(hours=2)).isoformat(), (now - timedelta(minutes=30)).isoformat())
    assert run(proactive.tick(now))["checkin"] is None                    # 1 a day


def test_google_classes_do_not_trigger_how_did_it_go(sent):
    now = awake_now()
    google.replace_rows([{"uid": "g:1", "title": "MATH 323", "start_at": (now - timedelta(hours=1)).isoformat(),
                          "end_at": (now - timedelta(minutes=20)).isoformat(), "all_day": False}])
    assert [k for _, k, _ in proactive.moments(now)] == ["morning"]


def test_the_model_writes_the_check_in_or_says_skip(scripted, sent):
    now = awake_now()
    db.set_setting("proactive", "1")
    client = scripted(completions=["SKIP"])
    assert run(proactive.tick(now))["checkin"] is None and not rows("proactive")
    prompt = client.calls[0]["messages"][-1]["content"]
    assert "not a message from the user" in prompt and "SKIP" in prompt
    assert proactive.seen(f"am:{now.date()}")                             # a SKIP is not retried every minute
    schedule.add_event("Exam", (now - timedelta(hours=2)).isoformat(), (now - timedelta(minutes=30)).isoformat())
    scripted(completions=["How did the exam go?"])
    assert run(proactive.tick(now))["checkin"] == "after"
    assert rows("proactive")[0]["content"] == "How did the exam go?"
    assert db.one("SELECT COUNT(*) AS n FROM usage_log WHERE purpose = 'proactive'")["n"] >= 1


# ---- Web Push ----------------------------------------------------------------------------------
def test_vapid_key_is_a_p256_point_and_stays_the_same():
    pub = push.public_key()
    raw = base64.urlsafe_b64decode(pub + "==")
    assert len(raw) == 65 and raw[0] == 4 and push.public_key() == pub


def test_subscribe_send_and_forget_dead_devices(monkeypatch):
    with pytest.raises(ValueError):
        push.subscribe({"endpoint": "http://x", "keys": {}})
    good = {"endpoint": "https://web.push.apple.com/a", "keys": {"p256dh": "k", "auth": "a"}}
    dead = {"endpoint": "https://web.push.apple.com/b", "keys": {"p256dh": "k", "auth": "a"}}
    push.subscribe(good); push.subscribe(dead)
    calls = []
    monkeypatch.setattr(push, "available", lambda: True)
    monkeypatch.setattr(push, "_send_one", lambda sub, payload: (calls.append(json.loads(payload)), 201 if sub["endpoint"].endswith("a") else 410)[1])
    assert run(push.send("Homi", "Dentist in 15 min", tag="x")) == 1
    assert calls[0] == {"title": "Homi", "body": "Dentist in 15 min", "tag": "x", "url": "/"}
    assert push.count() == 1                                              # the 410 one is gone


def test_push_api_service_worker_and_manifest():
    with TestClient(app) as c:
        info = c.get("/api/push").json()
        assert len(info["public_key"]) > 80 and info["devices"] == 0
        assert c.post("/api/push/subscribe", json={"endpoint": "https://fcm.googleapis.com/x",
                                                   "keys": {"p256dh": "k", "auth": "a"}}).json()["devices"] == 1
        assert c.post("/api/push/unsubscribe", json={"endpoint": "https://fcm.googleapis.com/x"}).json()["devices"] == 0
        assert "showNotification" in c.get("/sw.js").text
        m = c.get("/manifest.webmanifest").json()
        assert m["display"] == "standalone" and c.get(m["icons"][0]["src"]).status_code == 200
        assert c.get("/api/state").json()["push"]["devices"] == 0


def test_settings_validation_and_polling_new_messages():
    with TestClient(app) as c:
        assert c.put("/api/settings", json={"quiet_start": "25:00"}).status_code == 400
        assert c.put("/api/settings", json={"proactive_max": "50"}).status_code == 400
        out = c.put("/api/settings", json={"proactive": True, "quiet_start": "01:00", "proactive_max": "4"}).json()
        assert out["proactive"] == "1" and out["quiet_start"] == "01:00"
        first = db.execute("INSERT INTO messages(turn_id, role, content, created_at) VALUES('t','user','a',?)",
                           (db.now_iso(),)).lastrowid
        db.execute("INSERT INTO messages(turn_id, role, content, kind, created_at) VALUES('t','notice','📅 x','reminder',?)",
                   (db.now_iso(),))
        new = c.get(f"/api/messages?after={first}").json()["messages"]
        assert [m["role"] for m in new] == ["notice"]


def test_subscribe_link_uses_webcals_behind_https():
    with TestClient(app) as c:
        info = c.get("/api/calendar/subscribe", headers={"host": "mac.tail1234.ts.net:8443",
                                                         "x-forwarded-proto": "https"}).json()
        assert info["webcal"].startswith("webcal://mac.tail1234.ts.net:8443/cal/") and info["url"].startswith("https://")


def test_subscribe_link_uses_the_address_the_page_was_opened_with():
    with TestClient(app) as c:      # behind tailscale serve the server only sees 127.0.0.1
        info = c.get("/api/calendar/subscribe?host=mac.tail1234.ts.net:8443&https=1",
                     headers={"host": "127.0.0.1:8001"}).json()
        assert info["webcal"].startswith("webcal://mac.tail1234.ts.net:8443/cal/") and info["url"].startswith("https://")
        info = c.get("/api/calendar/subscribe?host=100.64.0.1:8001&https=0").json()
        assert info["webcal"].startswith("webcal://100.64.0.1:8001/cal/")
        bad = c.get("/api/calendar/subscribe?host=evil.com/x%20y", headers={"host": "100.64.0.1:8001"}).json()
        assert bad["webcal"].startswith("webcal://100.64.0.1:8001/")
