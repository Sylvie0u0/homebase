"""v0.4.0: call follow-ups (from 新家) — voice messages both ways, the assistant calling the user, call summaries."""
import asyncio
import io
import json
import math
import struct
import wave
from datetime import datetime

import pytest
from starlette.testclient import TestClient

from homebase import call, chat, config, context, db, proactive, push, schedule, stt, tools
from homebase.main import app


def wav(seconds=1.0, rate=16000, amp=0.3):
    n = int(seconds * rate)
    frames = b"".join(struct.pack("<h", int(amp * 32767 * math.sin(2 * math.pi * 220 * i / rate))) for i in range(n))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(frames)
    return buf.getvalue()


def events(resp):
    return [json.loads(x[6:]) for x in resp.text.splitlines() if x.startswith("data: ")]


@pytest.fixture(autouse=True)
def clean():
    call.ACTIVE.clear(); call.RINGING.clear()
    yield
    stt.ENGINE = None
    call.ACTIVE.clear(); call.RINGING.clear()


@pytest.fixture
def pushes(monkeypatch):
    sent = []

    async def fake(title, body, tag=None, url="/"):
        sent.append({"title": title, "body": body, "tag": tag, "url": url})
        return 1
    monkeypatch.setattr(push, "send", fake)
    return sent


# ---- voice messages ----------------------------------------------------------------------------
def test_user_voice_message_is_transcribed_and_kept(scripted):
    client = scripted(streams=[[{"type": "text", "text": "Got it!"}]])
    stt.ENGINE = lambda audio: "remind me to call mom"
    with TestClient(app) as c:
        r = c.post("/api/voice", content=wav(), headers={"content-type": "audio/wav"}).json()
        assert r["text"] == "remind me to call mom" and r["voice"].startswith("voice-") and r["secs"] == 1
        assert (config.DATA_DIR / "uploads" / r["voice"]).exists()
        evs = events(c.post("/api/chat", json={"text": r["text"], "voice": r["voice"]}))
        assert evs[-1]["type"] == "done"
        assert c.post("/api/chat", json={"text": "x", "voice": "../../etc/passwd"}).status_code == 400
        assert c.post("/api/voice", content=b"nope").status_code == 400
    row = db.one("SELECT voice, content FROM messages WHERE role = 'user'")
    assert row == {"voice": r["voice"], "content": "remind me to call mom"}
    assert context.history()[0]["content"].startswith("(voice message) remind me")   # the model knows it was voice
    assert any(t["function"]["name"] == "send_voice" for t in client.calls[0]["tools"])


def test_assistant_voice_message_tool_and_audio(scripted):
    scripted(streams=[[{"type": "tool_call", "id": "v1", "name": "send_voice", "arguments": {"text": "Good night, sleep well."}}],
                      [{"type": "text", "text": ""}]])
    with TestClient(app) as c:
        evs = events(c.post("/api/chat", json={"text": "say good night"}))
        tool = [e for e in evs if e["type"] == "tool"][0]
        assert tool["result"] == {"ok": True, "message": "Good night, sleep well.", "voice": True} and tool["id"]
        assert c.get(f"/api/voice/{tool['id']}").json() == {"browser": True}       # no ElevenLabs → the phone reads it
        assert c.get("/api/voice/99999").status_code == 404
    assert tools.run("send_voice", {"text": "  "})["ok"] is False


# ---- it calls you --------------------------------------------------------------------------------
def test_ring_answer_and_it_speaks_first(pushes, monkeypatch):
    monkeypatch.setattr(call, "RING_EVERY", 0)
    monkeypatch.setattr(call, "RING_SECS", 0.05)

    async def go():
        r = await call.ring("how did the exam go?")
        await asyncio.sleep(0.01)
        assert call.ringing() == {"id": r["id"], "reason": "how did the exam go?"}
        a = await call.answer(r["id"])
        await asyncio.sleep(0.08)                     # past RING_SECS: answered, so not missed
        return r, a
    r, a = asyncio.run(go())
    assert a["hello"]["seq"] == 0 and "mock" in a["hello"]["text"]
    assert pushes and pushes[0]["tag"] == f"call-{r['id']}" and pushes[0]["url"] == f"/?call={r['id']}"
    row = call.get(r["id"])
    assert row["direction"] == "in" and row["status"] == "active" and call.ringing() is None
    assert db.one("SELECT content FROM messages WHERE call_id = ? AND role = 'assistant'", (r["id"],))["content"] == a["hello"]["text"]
    assert not db.query("SELECT * FROM messages WHERE kind = 'call' AND content LIKE '%Missed%'")


def test_unanswered_call_becomes_missed_with_a_voicemail(pushes, monkeypatch):
    monkeypatch.setattr(call, "RING_EVERY", 0)
    monkeypatch.setattr(call, "RING_PUSHES", 2)
    monkeypatch.setattr(call, "RING_SECS", 0.02)

    async def go():
        r = await call.ring("")
        for _ in range(50):
            await asyncio.sleep(0.01)
            if call.get(r["id"])["status"] == "missed" and db.query("SELECT 1 FROM messages WHERE tool_name = 'send_voice'"):
                break
        return r
    r = asyncio.run(go())
    assert call.get(r["id"])["status"] == "missed"
    notes = [m["content"] for m in db.query("SELECT content FROM messages WHERE role = 'notice'")]
    assert any("Missed call" in n for n in notes)
    vm = db.one("SELECT tool_data FROM messages WHERE tool_name = 'send_voice'")
    assert json.loads(vm["tool_data"])["result"]["voice"] is True
    assert any(p["tag"] == "voicemail" for p in pushes)


def test_decline_and_routes():
    cid = db.execute("INSERT INTO calls(started_at, direction, status) VALUES(?, 'in', 'ringing')", (db.now_iso(),)).lastrowid
    call.RINGING[cid] = "x"
    with TestClient(app) as c:
        assert c.get("/api/call").json()["ringing"] == {"id": cid, "reason": "x"}
        assert c.post(f"/api/call/{cid}/decline").json() == {"ok": True}
        assert c.post(f"/api/call/{cid}/answer").status_code == 404
    assert call.get(cid)["status"] == "declined"
    assert "declined" in db.one("SELECT content FROM messages WHERE role = 'notice'")["content"]


def test_a_check_in_can_become_a_call(scripted, pushes, monkeypatch):
    rang = []

    async def fake_ring(reason=""):
        rang.append(reason)
        return {"id": 1}
    monkeypatch.setattr(call, "ring", fake_ring)
    db.set_setting("proactive", "1")
    db.set_setting("call_out", "1")
    client = scripted(completions=["CALL: big exam today"])
    now = datetime(2026, 12, 24, 9, 0, tzinfo=schedule.tz())
    assert asyncio.run(proactive.tick(now))["checkin"] == "call" and rang == ["big exam today"]
    assert "CALL:" in client.calls[0]["messages"][-1]["content"]
    db.set_setting("call_out", "0")                                          # switched off → no call option offered
    assert not proactive.can_call(now)


def test_calls_from_it_are_capped_per_day():
    db.set_setting("call_out", "1")
    now = datetime(2026, 12, 24, 12, 0, tzinfo=schedule.tz())
    assert proactive.can_call(now)
    db.execute("INSERT INTO calls(started_at, direction, status) VALUES(?, 'in', 'missed')", (db.now_iso(),))
    assert not proactive.can_call(now)


# ---- summaries -----------------------------------------------------------------------------------
def test_call_summary_goes_under_the_call_note(scripted):
    client = scripted(completions=[json.dumps({"summary": "You talked about the exam and planned to rest."})])
    cid = call.start()["id"]
    for i in range(3):
        chat._save("t", "user", f"line {i}", call_id=cid)
        chat._save("t", "assistant", f"reply {i}", call_id=cid)
    db.execute("UPDATE calls SET turns = 3 WHERE id = ?", (cid,))

    async def go():
        call.end(cid)
        await asyncio.sleep(0.05)
    asyncio.run(go())
    assert call.get(cid)["summary"] == "You talked about the exam and planned to rest."
    note = db.one("SELECT tool_data FROM messages WHERE role = 'notice' AND call_id = ?", (cid,))
    assert json.loads(note["tool_data"])["summary"].startswith("You talked")


def test_long_call_rolls_into_a_running_summary(scripted):
    db.set_setting("history_turns", "4")
    client = scripted(completions=[json.dumps({"summary": "Started with weekend plans."})])
    cid = call.start()["id"]
    for i in range(4):
        chat._save("t", "user", f"u{i}", call_id=cid)
        chat._save("t", "assistant", f"a{i}", call_id=cid)
    asyncio.run(call._roll_summary(cid))
    assert call.running_summary() == "Started with weekend plans."
    msgs, _ = context.build("hi", 10**6, "m", call=True)
    assert "Earlier in this call" in msgs[-1]["content"] and "weekend plans" in msgs[-1]["content"]
    asyncio.run(call._roll_summary(cid))                                    # nothing new fell out → no second call
    assert len(client.calls) == 1
