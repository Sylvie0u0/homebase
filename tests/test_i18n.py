from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from starlette.testclient import TestClient

from homebase import config, context, db, i18n, tools
from homebase.main import app


def test_tool_messages_follow_the_ui_language():
    msg_en = tools.run("add_todo", {"title": "Buy flowers"})["message"]
    assert msg_en == "added todo: Buy flowers"
    db.set_setting("language", "zh")
    msg_zh = tools.run("add_todo", {"title": "交论文", "due": "2026-12-04"})["message"]
    assert msg_zh == "已加待办：交论文（12月4日 周五 截止）"


def test_when_formats():
    dt = datetime(2026, 11, 27, 15, 5, tzinfo=ZoneInfo("America/New_York"))
    assert i18n.when(dt) == "Fri Nov 27, 3:05 PM"
    db.set_setting("language", "zh")
    assert i18n.when(dt) == "11月27日 周五 下午3:05"
    assert i18n.when(dt, all_day=True) == "11月27日 周五"


def test_timezone_abbreviations_follow_daylight_saving():
    winter = {z["id"]: z for z in i18n.timezone_options(datetime(2026, 1, 15, 12, tzinfo=ZoneInfo("UTC")))}
    summer = {z["id"]: z for z in i18n.timezone_options(datetime(2026, 7, 15, 12, tzinfo=ZoneInfo("UTC")))}
    assert winter["America/New_York"]["label_en"] == "EST — Eastern (New York)"
    assert summer["America/New_York"]["abbr"] == "EDT"
    assert summer["America/Phoenix"]["abbr"] == "MST"          # Arizona doesn't change
    assert winter["Asia/Shanghai"]["label_zh"] == "CST — 中国（北京 / 上海）"
    assert winter["America/Sao_Paulo"]["abbr"] == "UTC-3"       # no letters in the tz database → offset


def test_settings_reject_bad_language_and_timezone():
    with TestClient(app) as c:
        assert c.put("/api/settings", json={"timezone": "Mars/Base"}).status_code == 400
        assert c.put("/api/settings", json={"language": "fr"}).status_code == 400
        ok = c.put("/api/settings", json={"timezone": "America/Los_Angeles", "language": "zh"}).json()
        assert ok["timezone"] == "America/Los_Angeles" and ok["language"] == "zh"
        state = c.get("/api/state").json()
        assert state["languages"] == {"en": "English", "zh": "中文"}
        assert any(z["id"] == "America/Los_Angeles" for z in state["timezones"])


def test_assistant_default_language_in_prompt():
    db.set_setting("language", "zh")
    assert "Default language: 中文" in context.system_text()


def test_mock_reply_in_chinese():
    import asyncio
    from homebase import chat
    db.set_setting("language", "zh")

    async def go():
        return [e async for e in chat.turn("你好")]
    text = "".join(e["text"] for e in asyncio.run(go()) if e["type"] == "delta")
    assert text.startswith("（mock 模式）")


# ---- reminders: never promise what won't happen ---------------------------------------------
def test_without_apple_calendar_the_model_is_told_nothing_will_ring(monkeypatch):
    monkeypatch.setattr(config, "ICLOUD_USER", "")
    db.set_setting("reminders", "0")
    result = tools.run("add_event", {"title": "Buy flowers", "start": "2026-11-29T15:00"})
    assert result["phone_reminder"].startswith("NO phone reminder")
    assert "🔔" not in result["message"]
    assert "nothing will alert the user" in context.capabilities_line()


def test_reminders_on_but_no_notifications_means_only_a_chat_note(monkeypatch):
    monkeypatch.setattr(config, "ICLOUD_USER", "")
    result = tools.run("add_event", {"title": "Buy flowers", "start": "2026-11-29T15:00"})
    assert result["phone_reminder"].startswith("NO phone notification") and "🔔" not in result["message"]
    assert "no phone notification" in context.capabilities_line()


def test_with_apple_calendar_the_card_shows_the_alert(monkeypatch):
    monkeypatch.setattr(config, "ICLOUD_USER", "me@icloud.com")
    monkeypatch.setattr(config, "ICLOUD_APP_PASSWORD", "abcd-efgh")
    result = tools.run("add_event", {"title": "Buy flowers", "start": "2026-11-29T15:00"})
    assert "15 minutes before" in result["phone_reminder"] and result["message"].endswith("🔔 15 min before")
    assert "Apple Calendar on their phone" in context.capabilities_line()


def test_day_only_todo_has_no_reminder_and_is_not_pushed():
    t = tools.run("add_todo", {"title": "Buy flowers", "due": "2026-11-29"})["todo"]
    assert t["remind_min"] is None
    from homebase.calendars import apple
    _, todos = apple.pending_changes()
    assert todos and todos[0]["remind_min"] is None     # sync_once deletes/skips these instead of making an event


def test_persona_tells_the_model_not_to_invent_times():
    p = context.system_text()
    assert "Never make up a time" in p and "Only promise what you can actually do" in p
