import json

import pytest
from starlette.testclient import TestClient

from homebase.main import app


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def sse(response):
    return [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]


def test_state_reports_mock_mode(client):
    s = client.get("/api/state").json()
    assert s["mock"] is True and s["assistant_name"] == "Homi"
    assert any(p["id"] == "anthropic/claude-haiku-5.5" for p in s["model_presets"])


def test_chat_stream_and_history(client):
    events = sse(client.post("/api/chat", json={"text": "todo: call mom"}))
    assert events[0]["type"] == "start" and events[-1]["type"] == "done"
    assert any(e["type"] == "tool" for e in events)
    msgs = client.get("/api/messages").json()["messages"]
    assert [m["role"] for m in msgs] == ["user", "tool", "assistant"]
    assert msgs[1]["tool_data"]["result"]["ok"] is True
    assert client.post("/api/chat", json={"text": "  "}).status_code == 400


def test_schedule_endpoints(client):
    ev = client.post("/api/events", json={"title": "Midterm", "start": "2026-12-03T09:00"}).json()
    assert client.post("/api/events", json={"title": "x", "start": "garbage"}).status_code == 400
    sched = client.get("/api/schedule?start=2026-12-01&days=7").json()
    assert [e["title"] for e in sched["events"]] == ["Midterm"]
    client.put(f"/api/events/{ev['id']}", json={"title": "Calc midterm"})
    t = client.post("/api/todos", json={"title": "Review chapter 5"}).json()
    client.put(f"/api/todos/{t['id']}", json={"done": True})
    sched = client.get("/api/schedule?start=2026-12-01&days=7").json()
    assert sched["events"][0]["title"] == "Calc midterm" and sched["todos"] == []
    assert client.delete(f"/api/events/{ev['id']}").json() == {"ok": True}


def test_memory_review_flow(client):
    client.put("/api/settings", json={"summarize_every": "1"})
    client.post("/api/chat", json={"text": "I love rainy days"})
    assert client.post("/api/memory/summarize").json()["proposed"] == 1
    data = client.get("/api/memory").json()
    cid = data["pending"][0]["id"]
    client.post(f"/api/memory/candidates/{cid}", json={"accept": True, "edits": {"content": "Loves rainy days"}})
    data = client.get("/api/memory").json()
    assert data["pending"] == [] and data["memories"][0]["content"] == "Loves rainy days"
    assert data["stats"]["acceptance_rate"] == 1.0
    mid = data["memories"][0]["id"]
    client.delete(f"/api/memory/{mid}")
    assert client.get("/api/memory").json()["memories"] == []


def test_settings_only_accept_known_keys(client):
    out = client.put("/api/settings", json={"assistant_name": "Juno", "evil": "x"}).json()
    assert out["assistant_name"] == "Juno" and "evil" not in out


def test_index_busts_browser_cache(client):
    from homebase import __version__
    r = client.get("/")
    assert f"/static/app.js?v={__version__}" in r.text and r.headers["cache-control"] == "no-cache"
    assert client.get("/static/app.js").headers["cache-control"] == "no-cache"


def test_month_view_gets_done_and_open_todos_in_range(client):
    a = client.post("/api/todos", json={"title": "Buy flowers", "due": "2026-11-28"}).json()
    client.post("/api/todos", json={"title": "Essay", "due": "2026-12-04"})
    client.post("/api/todos", json={"title": "No date"})
    client.put(f"/api/todos/{a['id']}", json={"done": True})
    data = client.get("/api/schedule?start=2026-11-01&days=35").json()
    assert sorted(t["title"] for t in data["range_todos"]) == ["Buy flowers", "Essay"]   # done ones included
    assert {t["title"] for t in data["todos"]} == {"Essay", "No date"}                   # open list
