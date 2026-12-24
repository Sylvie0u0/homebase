"""v0.2.11: weather (Open-Meteo) in chat context + morning heads-up; camera frames on voice calls."""
import asyncio
import base64
import json
from datetime import datetime

import pytest
from starlette.testclient import TestClient

from homebase import call, config, context, db, proactive, schedule, weather
from homebase.main import app

PNG = "data:image/png;base64," + base64.b64encode(
    bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                  "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")).decode()


def forecast(rain_at="15:00", prob=80, code=73, lo=24, hi=31, now="2026-12-24T08:00"):
    hours = [f"2026-12-24T{h:02d}:00" for h in range(24)] + [f"2026-12-25T{h:02d}:00" for h in range(24)]
    probs = [prob if t.endswith(rain_at) and t.startswith("2026-12-24") else 5 for t in hours]
    return {"current": {"time": now, "temperature_2m": 27.6, "apparent_temperature": 19.2, "weather_code": 3,
                        "wind_speed_10m": 8.4},
            "hourly": {"time": hours, "precipitation_probability": probs, "weather_code": [code] * 48},
            "daily": {"time": ["2026-12-24", "2026-12-25"], "weather_code": [code, 0],
                      "temperature_2m_max": [hi, 27], "temperature_2m_min": [lo, 18],
                      "precipitation_probability_max": [prob, 10]}}


@pytest.fixture
def fake_net(monkeypatch):
    calls = []
    state = {"fc": forecast()}

    async def get_json(url, params):
        calls.append((url, params))
        if url == weather.GEOCODE_URL:
            return {"results": [{"name": "Binghamton", "admin1": "New York", "country_code": "US",
                                 "latitude": 42.0987, "longitude": -75.918}]}
        return state["fc"]
    monkeypatch.setattr(weather, "_get_json", get_json)
    weather._CACHE.update(at=0.0, key=None, data=None, error=None)
    return {"calls": calls, "state": state}


def run(coro):
    return asyncio.run(coro)


# ---- weather ---------------------------------------------------------------------------------
def test_unit_follows_language_until_chosen():
    db.set_setting("language", "zh")
    assert weather.unit() == "c"
    db.set_setting("language", "en")
    assert weather.unit() == "f"
    db.set_setting("weather_unit", "c")
    assert weather.unit() == "c"


def test_no_place_means_off(fake_net):
    assert not weather.configured() and run(weather.refresh()) is None
    assert weather.context_line() == "" and fake_net["calls"] == []


def test_search_pick_and_forecast_through_the_api(fake_net):
    db.set_setting("language", "en")
    with TestClient(app) as c:
        r = c.post("/api/weather/search", json={"q": "Binghamton"}).json()["results"]
        assert r == [{"name": "Binghamton, New York, US", "lat": 42.0987, "lon": -75.918}]
        w = c.post("/api/weather", json=r[0]).json()
        assert w["place"]["name"] == "Binghamton, New York, US" and w["unit"] == "f"
        s = w["summary"]
        assert s["now"] == {"temp": 28, "feels": 19, "code": 3, "wind": 8}
        assert s["today"]["lo"] == 24 and s["wet"] == {"time": "2026-12-24T15:00", "prob": 80, "kind": "snow"}
        params = fake_net["calls"][-1][1]
        assert params["temperature_unit"] == "fahrenheit" and params["latitude"] == 42.0987
        n = len(fake_net["calls"])
        c.get("/api/weather")
        assert len(fake_net["calls"]) == n                       # cached for 30 minutes
        c.post("/api/weather", json={"unit": "c"})
        assert fake_net["calls"][-1][1]["temperature_unit"] == "celsius"   # unit change → fetched again
        assert c.post("/api/weather", json={"unit": "k"}).status_code == 400
        assert c.post("/api/weather", json={"lat": 200, "lon": 0}).status_code == 400
        assert c.post("/api/weather", json={"alert": False}).json()["alert"] is False
        assert c.post("/api/weather", json={"clear": True}).json()["place"] is None


def test_weather_goes_into_the_chat_context(fake_net):
    db.set_setting("language", "en")
    weather.set_place("Binghamton, NY", 42.1, -75.9)
    run(weather.refresh())
    line = weather.context_line()
    assert line.startswith("Weather in Binghamton, NY: now 28°F (feels like 19°F), cloudy.")
    assert "likely snow from about 3:00 PM" in line and "Tomorrow 18–27°F" in line
    block, _ = context.context_block("should I go out?")
    assert line in block


def test_network_failure_never_breaks_chat(monkeypatch):
    async def boom(url, params):
        raise OSError("offline")
    monkeypatch.setattr(weather, "_get_json", boom)
    weather._CACHE.update(at=0.0, key=None, data=None, error=None)
    weather.set_place("X", 1, 2)
    assert run(weather.refresh()) is None and weather.last_error() == "offline"
    assert weather.context_line() == ""


def test_morning_alert_only_when_worth_it(fake_net):
    db.set_setting("language", "zh")
    weather.set_place("宾汉姆顿", 42.1, -75.9)
    fake_net["state"]["fc"] = forecast(lo=-4, hi=-1)
    run(weather.refresh())
    assert weather.morning_alert().startswith("🌨 今天下午3:00左右可能下雪（80%）")
    fake_net["state"]["fc"] = forecast(prob=20, code=3, lo=-14, hi=-6)
    run(weather.refresh(force=True))
    assert weather.morning_alert() == "🥶 今天很冷：-14–-6°C，穿厚点。"
    fake_net["state"]["fc"] = forecast(prob=20, code=1, lo=2, hi=8)
    run(weather.refresh(force=True))
    assert weather.morning_alert() is None


def test_tick_sends_the_heads_up_once_in_the_morning(fake_net, monkeypatch):
    sent = []

    async def push(title, body, tag=None):
        sent.append(body)
    monkeypatch.setattr(proactive.push, "send", push)
    db.set_setting("language", "en")
    weather.set_place("Binghamton", 42.1, -75.9)
    tz = schedule.tz()
    early = datetime(2026, 12, 24, 7, 0, tzinfo=tz)                 # still quiet time
    assert run(proactive.tick(early))["weather"] is None and not sent
    am = datetime(2026, 12, 24, 8, 5, tzinfo=tz)
    assert run(proactive.tick(am))["weather"].startswith("🌨 Snow likely")
    assert run(proactive.tick(datetime(2026, 12, 24, 8, 6, tzinfo=tz)))["weather"] is None   # once a day
    assert len(sent) == 1
    row = db.one("SELECT role, kind FROM messages ORDER BY id DESC LIMIT 1")
    assert row == {"role": "notice", "kind": "weather"}


def test_heads_up_can_be_switched_off(fake_net, monkeypatch):
    monkeypatch.setattr(proactive.push, "send", lambda *a, **k: asyncio.sleep(0))
    weather.set_place("Binghamton", 42.1, -75.9)
    db.set_setting("weather_alert", "0")
    am = datetime(2026, 12, 24, 8, 5, tzinfo=schedule.tz())
    assert run(proactive.tick(am))["weather"] is None


# ---- camera on a call ------------------------------------------------------------------------
def test_camera_frame_goes_with_the_next_turn_only(scripted):
    client = scripted(streams=[[{"type": "text", "text": "That's a stop sign."}], [{"type": "text", "text": "OK."}]])
    with TestClient(app) as c:
        cid = c.post("/api/call/start").json()["id"]
        assert c.post(f"/api/call/{cid}/frame", json={"image": "hello"}).status_code == 400
        assert c.post(f"/api/call/{cid}/frame", json={"image": PNG}).json() == {"ok": True}
        evs = [json.loads(x[6:]) for x in c.post(f"/api/call/{cid}/say", json={"text": "what's this?"}).text.splitlines()
               if x.startswith("data: ")]
        assert evs[0]["type"] == "heard" and evs[0]["image"].endswith(".png")
        last = client.calls[0]["messages"][-1]["content"]
        assert last[1]["type"] == "image_url" and context.CAM_NOTE in last[0]["text"]
        c.post(f"/api/call/{cid}/say", json={"text": "thanks"})
        assert isinstance(client.calls[1]["messages"][-1]["content"], str)     # no frame → plain text turn
        assert context.CAM_NOTE not in client.calls[1]["messages"][-1]["content"]
        c.post(f"/api/call/{cid}/end")
        assert c.post(f"/api/call/{cid}/frame", json={"image": PNG}).status_code == 404
    row = db.one("SELECT image, call_id FROM messages WHERE image IS NOT NULL")
    assert row["call_id"] == cid                                         # the photo shows in the chat afterwards


def test_old_frames_are_dropped(monkeypatch):
    cid = call.start()["id"]
    call.set_frame(cid, PNG)
    t0 = call.ACTIVE[cid]["frame"][1]
    monkeypatch.setattr(call.time, "monotonic", lambda: t0 + call.FRAME_MAX_AGE + 1)
    assert call.take_frame(cid) is None
    call.set_frame(cid, PNG)
    assert call.take_frame(cid) == PNG and call.take_frame(cid) is None


def test_mock_model_answers_a_camera_turn():
    cid = call.start()["id"]
    call.set_frame(cid, PNG)

    async def go():
        return [e async for e in call.turn(cid, "look")]
    evs = asyncio.run(go())
    assert any(e["type"] == "say" for e in evs) and evs[-1]["type"] == "done"


# ---- v0.3.5: the daily brief (weather + what to wear) ---------------------------------------------
def brief_forecast(lo, hi, feels_lo, feels_hi, prob=10, code=1, wind=10, now="2026-12-24T08:00"):
    f = forecast(prob=prob, code=code, lo=lo, hi=hi, now=now)
    f["daily"].update(apparent_temperature_min=[feels_lo, 0], apparent_temperature_max=[feels_hi, 0],
                      wind_speed_10m_max=[wind, 0])
    return f


def test_daily_brief_says_what_to_wear(fake_net):
    db.set_setting("language", "zh")
    weather.set_place("Binghamton, NY", 42.1, -75.9)
    fake_net["state"]["fc"] = brief_forecast(-6, -1, -12, -4, prob=80, code=73, wind=35)
    run(weather.refresh())
    b = weather.daily_brief()
    assert b.startswith("🌨 早上好！今天Binghamton中雪，-6–-1°C（体感最低 -12°）。")
    assert "下午3:00左右可能下雪（80%）" in b and "最厚的羽绒服" in b and "防滑" in b and "防风" in b and "。 " not in b
    fake_net["state"]["fc"] = brief_forecast(12, 25, 11, 26)
    run(weather.refresh(force=True))
    b = weather.daily_brief()
    assert "长袖加一件薄外套" in b and "温差大" in b and "伞" not in b


def test_clothes_work_in_fahrenheit(fake_net):
    db.set_setting("language", "en")
    weather.set_place("Binghamton", 42.1, -75.9)
    fake_net["state"]["fc"] = brief_forecast(80, 92, 82, 95, prob=45)
    run(weather.refresh())
    b = weather.daily_brief()
    assert "°F" in b and "T-shirt" in b and "sunscreen" in b and "umbrella (45%)" in b


def test_daily_brief_replaces_the_alert_and_comes_every_morning(fake_net, monkeypatch):
    sent = []

    async def push(title, body, tag=None):
        sent.append(body)
    monkeypatch.setattr(proactive.push, "send", push)
    db.set_setting("language", "en")
    weather.set_place("Binghamton", 42.1, -75.9)
    db.set_setting("weather_unit", "c")
    fake_net["state"]["fc"] = brief_forecast(2, 8, 0, 7, prob=5)            # an ordinary day: no alert
    tz = schedule.tz()
    assert run(proactive.tick(datetime(2026, 12, 24, 8, 1, tzinfo=tz)))["weather"] is None
    db.set_setting("weather_daily", "1")
    db.execute("DELETE FROM notices")
    assert run(proactive.tick(datetime(2026, 12, 24, 8, 2, tzinfo=tz)))["weather"].startswith("🌤 Good morning!")
    assert run(proactive.tick(datetime(2026, 12, 24, 8, 3, tzinfo=tz)))["weather"] is None   # once a day
    with TestClient(app) as c:
        w = c.post("/api/weather", json={"daily": False}).json()
        assert w["daily"] is False and w["push"] == 0 and w["wake"] == "08:00"
