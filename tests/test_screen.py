"""v0.4.1: look at the computer screen when asked (ported from 新家's 看电脑)."""
import json
import subprocess

from starlette.testclient import TestClient

from homebase import config, db, screen, tools
from homebase.main import app


def events(resp):
    return [json.loads(x[6:]) for x in resp.text.splitlines() if x.startswith("data: ")]


def fake_capture(monkeypatch):
    def cap():
        (config.DATA_DIR / "uploads").mkdir(parents=True, exist_ok=True)
        (config.DATA_DIR / "uploads" / "screen-abcdefabcdef.jpg").write_bytes(b"\xff\xd8fakejpeg")
        return "screen-abcdefabcdef.jpg"
    monkeypatch.setattr(screen, "available", lambda: True)
    monkeypatch.setattr(screen, "capture", cap)


def test_screenshot_goes_to_the_model_and_shows_in_chat(scripted, monkeypatch):
    fake_capture(monkeypatch)
    client = scripted(streams=[[{"type": "tool_call", "id": "s1", "name": "look_at_screen", "arguments": {}}],
                               [{"type": "text", "text": "That's your essay — the intro is strong."}]])
    with TestClient(app) as c:
        evs = events(c.post("/api/chat", json={"text": "look at my screen, is this ok?"}))
    tool = [e for e in evs if e["type"] == "tool"][0]
    assert tool["result"]["ok"] and tool["result"]["image"] == "screen-abcdefabcdef.jpg"
    second = client.calls[1]["messages"]
    assert second[-2]["role"] == "tool" and second[-1]["role"] == "user"
    assert second[-1]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    row = db.one("SELECT tool_data FROM messages WHERE tool_name = 'look_at_screen'")
    assert json.loads(row["tool_data"])["result"]["image"] == "screen-abcdefabcdef.jpg"


def test_switched_off_or_not_a_mac(monkeypatch):
    fake_capture(monkeypatch)
    db.set_setting("screen_look", "0")
    assert tools.run("look_at_screen", {})["ok"] is False
    db.set_setting("screen_look", "1")
    monkeypatch.setattr(screen, "available", lambda: False)
    r = tools.run("look_at_screen", {})
    assert r["ok"] is False and "Mac" in r["message"]


def test_capture_failure_is_reported(monkeypatch):
    monkeypatch.setattr(screen, "available", lambda: True)

    def boom():
        raise RuntimeError("no permission")
    monkeypatch.setattr(screen, "capture", boom)
    r = tools.run("look_at_screen", {})
    assert r["ok"] is False and "no permission" in r["message"]


def test_real_capture_uses_screencapture_and_sips(monkeypatch, tmp_path):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd[0])
        if cmd[0].endswith("screencapture"):
            open(cmd[-1], "wb").write(b"x" * 5000)
        return subprocess.CompletedProcess(cmd, 0)
    monkeypatch.setattr(screen.subprocess, "run", fake_run)
    monkeypatch.setattr(screen, "SIPS", type("P", (), {"exists": lambda self: True, "__str__": lambda self: "/usr/bin/sips"})())
    screen._last[0] = 0.0
    name = screen.capture()
    assert name.startswith("screen-") and calls == [str(screen.SCREENCAPTURE), "/usr/bin/sips"]
    try:
        screen.capture()                              # too soon
        assert False
    except RuntimeError as e:
        assert "moment" in str(e)
