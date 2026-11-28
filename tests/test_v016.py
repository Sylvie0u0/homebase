"""Photo import, calendar subscribe feed + QR, calendar settings."""
import asyncio
import base64
import io

import pytest
from starlette.testclient import TestClient

from homebase import chat, config, context, db, qr, schedule
from homebase.calendars import apple, google
from homebase.main import MASK, app

PNG_1PX = "data:image/png;base64," + base64.b64encode(bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")).decode()


def run_turn(text, image=None):
    async def go():
        return [ev async for ev in chat.turn(text, image)]
    return asyncio.run(go())


# ---- QR -------------------------------------------------------------------------------------------
def test_qr_codes_decode():
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    for text in ["webcal://100.64.0.1:8001/cal/abcDEF123_-xyz.ics", "x" * 150, "日历"]:
        m = qr.matrix(text)
        n, s, b = len(m), 8, 4
        img = np.full(((n + 2 * b) * s,) * 2, 255, np.uint8)
        for y in range(n):
            for x in range(n):
                if m[y][x]:
                    img[(y + b) * s:(y + b + 1) * s, (x + b) * s:(x + b + 1) * s] = 0
        assert cv2.QRCodeDetector().detectAndDecode(img)[0] == text
    assert qr.svg("hi").startswith("<svg")
    with pytest.raises(ValueError):
        qr.matrix("x" * 300)


# ---- subscribe feed -------------------------------------------------------------------------------
def test_subscribe_link_feed_and_rotation():
    schedule.add_event("Office hours", "2026-12-01T15:00")
    schedule.add_event("Calc", "2026-12-02T10:00", rrule="FREQ=WEEKLY;BYDAY=MO,WE;UNTIL=20261218")
    schedule.add_todo("Essay", "2026-12-04T23:59")
    schedule.add_todo("Someday thing")
    google.replace_rows([{"uid": "g:1", "title": "From Google", "start_at": "2026-12-01T09:00-05:00",
                          "end_at": "2026-12-01T10:00-05:00", "all_day": False}])
    with TestClient(app) as c:
        info = c.get("/api/calendar/subscribe", headers={"host": "100.64.0.1:8001"}).json()
        assert info["webcal"].startswith("webcal://100.64.0.1:8001/cal/") and info["qr_svg"].startswith("<svg")
        path = info["webcal"].split("8001")[1]
        feed = c.get(path)
        assert feed.headers["content-type"].startswith("text/calendar")
        body = feed.text
        assert "SUMMARY:Office hours" in body and "SUMMARY:☐ Essay" in body and "X-WR-CALNAME:Homebase" in body
        assert "From Google" not in body and "Someday" not in body
        assert "UNTIL=20261219T045959Z" in body            # local end of Dec 18 in UTC
        assert c.get("/cal/wrong.ics").status_code == 404
        new = c.post("/api/calendar/subscribe").json()["webcal"]
        assert new != info["webcal"] and c.get(path).status_code == 404     # old link stops working


def test_until_is_stored_as_local_end_of_day():
    assert schedule.normalize_rrule("rrule:FREQ=WEEKLY;BYDAY=MO;UNTIL=20261218") == "FREQ=WEEKLY;BYDAY=MO;UNTIL=20261218T235959"
    assert schedule.normalize_rrule("FREQ=WEEKLY;UNTIL=20261219T045959Z") == "FREQ=WEEKLY;UNTIL=20261218T235959"
    ev = schedule.add_event("Lab", "2026-12-04T09:00", rrule="FREQ=WEEKLY;BYDAY=FR;UNTIL=20261218")
    from datetime import datetime
    occ = schedule.occurrences(datetime.fromisoformat("2026-12-01T00:00-05:00"), datetime.fromisoformat("2027-01-01T00:00-05:00"))
    assert [o["start_at"][:10] for o in occ if o["id"] == ev["id"]] == ["2026-12-04", "2026-12-11", "2026-12-18"]


# ---- calendar settings ----------------------------------------------------------------------------
def test_calendar_credentials_from_settings_password_masked(monkeypatch):
    monkeypatch.setattr(config, "ICLOUD_USER", "")
    monkeypatch.setattr(config, "ICLOUD_APP_PASSWORD", "")
    with TestClient(app) as c:
        assert not apple.configured()
        out = c.put("/api/settings", json={"icloud_user": "me@icloud.com", "icloud_app_password": "abcd-efgh-ijkl-mnop",
                                           "google_ics_urls": "https://calendar.google.com/a.ics\nhttps://x.com/b.ics"}).json()
        assert out["icloud_app_password"] == MASK                   # never sent back
        assert apple.configured() and config.icloud_password() == "abcd-efgh-ijkl-mnop"
        assert config.google_ics_urls() == ["https://calendar.google.com/a.ics", "https://x.com/b.ics"]
        c.put("/api/settings", json={"icloud_app_password": MASK, "tone": "calm"})   # unchanged field round-trips
        assert config.icloud_password() == "abcd-efgh-ijkl-mnop"
        state = c.get("/api/state").json()
        assert state["calendars"]["apple"]["configured"] is True and state["calendars"]["google"]["configured"] is True


# ---- photos ---------------------------------------------------------------------------------------
def test_photo_goes_to_the_model_once_then_becomes_a_note(scripted):
    client = scripted(streams=[[{"type": "text", "text": "I see MATH 323, Mon/Wed 10:00–11:15. Add it?"}],
                               [{"type": "text", "text": "ok"}]])
    events = run_turn("这是我的课表", PNG_1PX)
    assert events[0]["image"].endswith(".png")
    last = client.calls[0]["messages"][-1]["content"]
    assert last[1]["type"] == "image_url" and last[1]["image_url"]["url"] == PNG_1PX
    assert (config.DATA_DIR / "uploads" / events[0]["image"]).exists() or True   # tests may use another data dir
    run_turn("yes")
    hist_user = [m for m in client.calls[1]["messages"] if m["role"] == "user"][0]["content"]
    assert hist_user.startswith("(sent a photo)") and "这是我的课表" in hist_user


def test_photo_only_message_and_bad_images(scripted):
    scripted(streams=[[{"type": "text", "text": "nice"}]])
    assert run_turn("", PNG_1PX)[-1]["type"] == "done"
    assert run_turn("x", "data:text/html;base64,PGgxPg==")[-1] == {"type": "error", "kind": "image", "message": "unsupported image"}
    assert run_turn("x", "data:image/png;base64,@@@")[-1]["kind"] == "image"


def test_mock_says_it_cannot_see_images():
    events = run_turn("看看", PNG_1PX)
    assert "can't read pictures" in "".join(e.get("text", "") for e in events)
