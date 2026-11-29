"""Voice calls: speech in, spoken sentences out, interruptions, the call note, ElevenLabs."""
import asyncio
import io
import json
import math
import struct
import wave

import httpx
import pytest
from starlette.testclient import TestClient

from homebase import call, context, db, proactive, stt, tts
from homebase.main import app


def wav(seconds=1.0, rate=16000, amp=0.3, freq=220.0) -> bytes:
    n = int(seconds * rate)
    frames = b"".join(struct.pack("<h", int(amp * 32767 * math.sin(2 * math.pi * freq * i / rate))) for i in range(n))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(frames)
    return buf.getvalue()


def events(resp) -> list[dict]:
    return [json.loads(line[6:]) for line in resp.text.splitlines() if line.startswith("data: ")]


def collect(gen):
    async def go():
        return [ev async for ev in gen]
    return asyncio.run(go())


@pytest.fixture(autouse=True)
def no_calls_left():
    yield
    call.ACTIVE.clear()
    stt.ENGINE = None
    tts.TRANSPORT = None


def say(text):
    return [{"type": "text", "text": t} for t in text]          # stream it one character at a time


# ---- pieces ----------------------------------------------------------------------------------
def test_sentences_are_cut_as_they_stream():
    assert call.split("嗯，我记下了。明天下午三点看牙") == (["嗯，我记下了。"], "明天下午三点看牙")
    assert call.split("Got it. Dentist at 3 tomorrow? Sure! Pi is 3.14 and") == (
        ["Got it.", "Dentist at 3 tomorrow?", "Sure!"], " Pi is 3.14 and")
    assert call.split("真的吗？！好") == (["真的吗？！"], "好")
    done, rest = call.split("这是一个特别长的句子，" * 20)
    assert done and len(done[0]) <= call.MAX_SENTENCE


def test_tidy_removes_what_should_not_be_read_aloud():
    assert tts.tidy("**Sure** — see [the doc](https://x.com) 🎉 & bring #2") == "Sure — see the doc and bring 2"


def test_wav_decoding_and_whisper_noise():
    audio = stt.decode_wav(wav(0.5, rate=48000))
    assert abs(len(audio) - 8000) <= 1                             # resampled to 16 kHz
    assert stt.clean("谢谢观看") == "" and stt.clean("  ...  ") == "" and stt.clean(" 明天三点 ") == "明天三点"


# ---- a whole call ----------------------------------------------------------------------------
def test_call_round_trip_through_the_api(scripted):
    client = scripted(streams=[say("好的，记下了。明天下午三点看牙！还有别的吗")])
    stt.ENGINE = lambda audio: "明天下午三点看牙"
    with TestClient(app) as c:
        start = c.post("/api/call/start").json()
        hello = start["hello"]
        assert hello["seq"] == 0 and hello["text"] and hello["audio"] is None and start["tts"] == "browser"
        evs = events(c.post(f"/api/call/{start['id']}/hear", content=wav(), headers={"content-type": "audio/wav"}))
        assert evs[0] == {"type": "heard", "text": "明天下午三点看牙"}
        assert [e["text"] for e in evs if e["type"] == "say"] == ["好的，记下了。", "明天下午三点看牙！", "还有别的吗"]
        assert evs[-1]["type"] == "done" and evs[-1]["first_seq"] == 1
        sent = client.calls[0]
        assert context.CALL_NOTE in sent["messages"][-1]["content"] and sent["reasoning"] == "off"
        assert c.post(f"/api/call/{start['id']}/hear", content=wav(amp=0.0005)).json() == {"type": "heard", "text": ""}
        row = c.post(f"/api/call/{start['id']}/end").json()
        assert row["turns"] == 1 and row["seconds"] >= 0
    msgs = db.query("SELECT role, content, kind, call_id FROM messages ORDER BY id")
    assert [m["call_id"] for m in msgs] == [start["id"]] * 4
    assert msgs[-1]["role"] == "notice" and msgs[-1]["kind"] == "call" and "📞" in msgs[-1]["content"]
    hist = context.history()
    assert [m["role"] for m in hist][-2:] == ["user", "assistant"]                # the call is part of the chat
    assert all(m["role"] != "notice" for m in hist)


def test_without_speech_recognition_the_phone_sends_text(scripted):
    scripted(streams=[say("OK.")])
    with TestClient(app) as c:
        cid = c.post("/api/call/start").json()["id"]
        if stt.backend() is None:
            assert c.post(f"/api/call/{cid}/hear", content=wav()).status_code == 400
        assert [e["text"] for e in events(c.post(f"/api/call/{cid}/say", json={"text": "hi"})) if e["type"] == "say"] == ["OK."]
        assert c.post(f"/api/call/{cid}/say", json={"text": " "}).status_code == 400
        assert c.get("/api/call").json()["active"] is True


def test_hush_keeps_only_what_was_heard(scripted):
    scripted(streams=[say("第一句。第二句。第三句。"), say("好。")])
    cid = call.start()["id"]
    evs = collect(call.turn(cid, "说三句"))
    says = [e for e in evs if e["type"] == "say"]
    call.hush(cid, says[0]["seq"])                                   # stopped after the first sentence
    last = db.one("SELECT content FROM messages WHERE role = 'assistant' ORDER BY id DESC LIMIT 1")
    assert last["content"] == "第一句。 …"
    collect(call.turn(cid, "嗯"))                                     # next turn is untouched
    assert db.one("SELECT content FROM messages WHERE role = 'assistant' ORDER BY id DESC LIMIT 1")["content"] == "好。"


def test_hush_before_the_reply_is_saved(scripted):
    scripted(streams=[say("一。二。三。")])
    cid = call.start()["id"]

    async def go():
        out = []
        async for ev in call.turn(cid, "数数"):
            out.append(ev)
            if ev["type"] == "say" and len([e for e in out if e["type"] == "say"]) == 1:
                call.hush(cid, -1)                                  # stopped before hearing anything of it
        return out
    asyncio.run(go())
    assert db.one("SELECT content FROM messages WHERE role = 'assistant' ORDER BY id DESC LIMIT 1")["content"] == "…"


def test_no_check_ins_during_a_call():
    db.set_setting("proactive", "1")
    cid = call.start()["id"]
    assert not proactive.can_check_in(proactive.schedule.now())
    call.end(cid)
    assert not call.active()


def test_stale_calls_are_closed_after_a_restart():
    cid = call.start()["id"]
    call.ACTIVE.clear()                                             # as if the server restarted
    call.close_stale()
    assert db.one("SELECT ended_at FROM calls WHERE id = ?", (cid,))["ended_at"]


# ---- ElevenLabs --------------------------------------------------------------------------------
def test_elevenlabs_audio_is_cached_and_counted(scripted):
    hits = []

    def handler(req):
        hits.append(json.loads(req.content))
        assert req.headers["xi-api-key"] == "sk-test" and "/v1/text-to-speech/voice123" in str(req.url)
        return httpx.Response(200, content=b"ID3fake-mp3")
    tts.TRANSPORT = httpx.MockTransport(handler)
    scripted(streams=[say("Sure thing.")])
    with TestClient(app) as c:
        c.put("/api/settings", json={"tts_provider": "elevenlabs", "elevenlabs_key": "sk-test", "tts_voice": "voice123"})
        assert c.get("/api/settings").json()["elevenlabs_key"] != "sk-test"          # masked
        start = c.post("/api/call/start").json()
        assert start["tts"] == "elevenlabs" and start["hello"]["audio"] == f"/api/call/{start['id']}/audio/0"
        r = c.get(start["hello"]["audio"])
        assert r.status_code == 200 and r.content == b"ID3fake-mp3" and r.headers["content-type"] == "audio/mpeg"
        c.get(start["hello"]["audio"])                                                   # cached
        assert len(hits) == 1 and hits[0]["model_id"] == "eleven_v4" and hits[0]["voice_settings"]["stability"] == 0.4
        assert tts.month_chars() == len(start["hello"]["text"])
        assert c.get(f"/api/call/{start['id']}/audio/9").status_code == 404
        assert db.one("SELECT tts_chars FROM calls")["tts_chars"] == 2 * len(start["hello"]["text"])


def test_elevenlabs_errors_are_readable():
    tts.TRANSPORT = httpx.MockTransport(lambda req: httpx.Response(401, json={"detail": {"message": "quota_exceeded"}}))
    with TestClient(app) as c:
        c.put("/api/settings", json={"tts_provider": "elevenlabs", "elevenlabs_key": "k", "tts_voice": "v"})
        r = c.post("/api/tts/test")
        assert r.status_code == 502 and "quota_exceeded" in r.json()["error"]
        assert c.put("/api/settings", json={"tts_provider": "siri"}).status_code == 400
        assert c.put("/api/settings", json={"call_silence": "9"}).status_code == 400
