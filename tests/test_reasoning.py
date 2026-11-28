import asyncio
import sqlite3

from starlette.testclient import TestClient

from homebase import chat, db, llm
from homebase.main import app


def run_turn(text):
    async def go():
        return [ev async for ev in chat.turn(text)]
    return asyncio.run(go())


def test_reasoning_params():
    assert llm.reasoning_params("off", 1200) == {}
    low = llm.reasoning_params("low", 1200)
    assert low["reasoning"] == {"effort": "low", "exclude": True}
    assert low["max_tokens"] == 6000          # room for thinking (≥1024 for Claude) *and* the reply
    assert llm.reasoning_params("high", 1200)["max_tokens"] == 12000
    assert llm.reasoning_params("nonsense", 1200) == {}


def test_only_first_round_of_a_turn_thinks(scripted):
    db.set_setting("reasoning", "medium")
    client = scripted(streams=[
        [{"type": "tool_call", "id": "c1", "name": "add_todo", "arguments": {"title": "Buy flowers"}}],
        [{"type": "text", "text": "Added."}],
    ])
    run_turn("I need to buy flowers")
    assert [c["reasoning"] for c in client.calls] == ["medium", "off"]


def test_default_is_off(scripted):
    client = scripted(streams=[[{"type": "text", "text": "hi"}]])
    run_turn("hello")
    assert client.calls[0]["reasoning"] == "off"


def test_setting_validation_and_reasoning_tokens_logged():
    with TestClient(app) as c:
        assert c.put("/api/settings", json={"reasoning": "max"}).status_code == 400
        assert c.put("/api/settings", json={"reasoning": "high"}).json()["reasoning"] == "high"
    db.log_usage("chat", "anthropic/claude-haiku-5.5",
                 {"prompt_tokens": 900, "completion_tokens": 700, "completion_tokens_details": {"reasoning_tokens": 600}})
    assert db.one("SELECT reasoning_tokens FROM usage_log")["reasoning_tokens"] == 600


def test_old_database_upgrades(tmp_path):
    """A v0.1.x database (schema version 1) gets the new column on startup, keeping its rows."""
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(db.MIGRATIONS[0])
    conn.execute("PRAGMA user_version = 1")
    conn.execute("INSERT INTO usage_log(purpose, created_at) VALUES('chat', 'then')")
    conn.commit()
    conn.close()
    db.init(path)
    assert db.one("PRAGMA user_version")["user_version"] == len(db.MIGRATIONS)
    assert db.one("SELECT purpose, reasoning_tokens FROM usage_log") == {"purpose": "chat", "reasoning_tokens": None}
