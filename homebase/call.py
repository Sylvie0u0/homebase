"""Voice calls: talk to the assistant out loud.

One round:
  phone records until the user stops talking → WAV → `hear()` → Whisper (local) → text
  → the normal chat turn, in "call mode" (short spoken sentences; tools still work)
  → the reply is cut into sentences as it streams → each sentence is spoken as soon as it's complete
    (ElevenLabs audio fetched per sentence, or the phone's own voice).

Everything said on a call is saved in the normal conversation (messages.call_id), so memory, history
and the summarizer all see it. Hanging up leaves a small "📞 Call · 3:12" note in the chat.

Camera ("look at this"): while the camera is on, the phone posts one frame just before each turn
(`set_frame`); that turn sends it to the model with the words. One photo per thing said, never a video
stream — a frame costs about as much as a short paragraph of text. A frame older than a minute is dropped.

Follow-ups (ported from 新家):
  * The assistant can call the user (`ring`), when they allowed it: the phone gets a burst of notifications
    for ~15 s (the only way a web app can "ring" an iPhone) and an open app shows the incoming-call screen.
    Unanswered after a minute → "missed call", and it leaves a short voice message instead.
  * Long calls stay cheap: once a call outgrows the chat history window, the older part is folded into a
    running summary in the background. When the call ends, a short summary goes under the call note.

If the user interrupts ("hush"), we keep only the sentences they actually heard, so the assistant
doesn't think it said things it never got to say.
"""
from __future__ import annotations

import re
import time
import uuid
from datetime import datetime, timezone
from typing import AsyncIterator

import asyncio
import json

from . import chat, config, db, i18n, llm, push, tts

ACTIVE: dict[int, dict] = {}     # call id → {"said": [sentences], "turn_user_id", "first_seq", "hushed_at"}
RINGING: dict[int, str] = {}     # calls from the assistant that are ringing now → why it called
RING_SECS = 60                   # unanswered this long → missed
RING_PUSHES = 15                 # one notification a second, same tag: the phone buzzes for ~15 s
RING_EVERY = 1.0
SUMMARY_MIN_TURNS = 3            # shorter calls don't get a summary
_TASKS: set = set()              # keep background tasks alive until they finish
_END = re.compile(r"(?<=[。！？!?…])(?![。！？!?…」”\"'）)])|(?<=[.;])(?=\s)|\n+")
MAX_SENTENCE = 140
FRAME_MAX_AGE = 60               # seconds


def active() -> bool:
    return bool(ACTIVE)


def get(call_id: int) -> dict | None:
    return db.one("SELECT * FROM calls WHERE id = ?", (call_id,))


def start() -> dict:
    for cid in list(ACTIVE):            # one call at a time: a forgotten one is closed first
        end(cid)
    cid = db.execute("INSERT INTO calls(started_at) VALUES(?)", (db.now_iso(),)).lastrowid
    ACTIVE[cid] = _fresh()
    hello = i18n.t("call_hello")
    chat._save(uuid.uuid4().hex[:12], "assistant", hello, call_id=cid)
    return {"id": cid, "hello": _say(cid, hello)}


def _fresh() -> dict:
    return {"said": [], "turn_user_id": None, "first_seq": 0, "hushed_at": None, "frame": None,
            "summary": "", "sum_upto": 0}


def _spawn(coro) -> None:
    try:
        task = asyncio.get_running_loop().create_task(coro)
    except RuntimeError:                       # no event loop (startup clean-up, some tests): skip it
        coro.close()
        return
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


def set_frame(cid: int, data_url: str | None) -> None:
    """What the camera sees right now (a data URL), for the next turn. None clears it."""
    state = ACTIVE.get(cid)
    if state is None:
        raise KeyError("this call has ended")
    state["frame"] = (data_url, time.monotonic()) if data_url else None


def take_frame(cid: int) -> str | None:
    state = ACTIVE.get(cid) or {}
    frame, state["frame"] = state.get("frame"), None
    if frame and time.monotonic() - frame[1] <= FRAME_MAX_AGE:
        return frame[0]
    return None


def speakable(s: str) -> bool:
    return bool(re.search(r"\w", tts.tidy(s)))


def _say(cid: int, text: str) -> dict:
    said = ACTIVE[cid]["said"]
    said.append(text)
    seq = len(said) - 1
    return {"type": "say", "seq": seq, "text": text,
            "audio": f"/api/call/{cid}/audio/{seq}" if tts.enabled() else None}


def split(buffer: str) -> tuple[list[str], str]:
    """Complete sentences from a growing buffer, and the unfinished rest."""
    parts = _END.split(buffer)
    done, rest = [p.strip() for p in parts[:-1] if p and p.strip()], parts[-1]
    if len(rest) > MAX_SENTENCE:                       # a very long sentence: break at a comma
        cut = max(rest.rfind(c, 0, MAX_SENTENCE) for c in "，,、：:")
        if cut > 20:
            done.append(rest[:cut + 1].strip())
            rest = rest[cut + 1:]
    return done, rest


async def turn(cid: int, text: str) -> AsyncIterator[dict]:
    """The assistant's spoken answer to `text`, as events for the phone."""
    state = ACTIVE.get(cid)
    if state is None:
        yield {"type": "error", "kind": "call", "message": "this call has ended"}
        return
    state["hushed_at"] = None
    first_seq = state["first_seq"] = len(state["said"])
    buf = ""
    async for ev in chat.turn(text, image=take_frame(cid), call_id=cid):
        if ev["type"] == "start":
            state["turn_user_id"] = ev["user_message_id"]
            yield {"type": "heard", "text": text} | ({"image": ev["image"]} if ev.get("image") else {})
        elif ev["type"] == "delta":
            done, buf = split(buf + ev["text"])
            for s in done:
                if speakable(s):
                    yield _say(cid, s)
        elif ev["type"] == "round_end":
            if speakable(buf):
                yield _say(cid, buf.strip())
            buf = ""
        elif ev["type"] in ("tool", "error"):
            yield ev
        elif ev["type"] == "done":
            if speakable(buf):
                yield _say(cid, buf.strip())
            buf = ""
            db.execute("UPDATE calls SET turns = turns + 1 WHERE id = ?", (cid,))
            _spawn(_roll_summary(cid))
            if state["hushed_at"] is not None:              # interrupted while the reply was still coming
                _trim(cid, state["hushed_at"])
            yield {"type": "done", "first_seq": first_seq, "info": ev.get("info", {})}


def hush(cid: int, heard_seq: int) -> None:
    """The user stopped the assistant after hearing sentences up to `heard_seq` (−1 = none of this reply)."""
    state = ACTIVE.get(cid)
    if not state:
        return
    state["hushed_at"] = heard_seq
    _trim(cid, heard_seq)


def _trim(cid: int, heard_seq: int) -> None:
    """Rewrite this turn's saved reply so it only contains what was heard."""
    state = ACTIVE[cid]
    since = state["turn_user_id"]
    if since is None:
        return
    rows = db.query("SELECT id, content FROM messages WHERE call_id = ? AND role = 'assistant' AND id > ? "
                    "AND error IS NULL ORDER BY id", (cid, since))
    if not rows:
        return                                              # not saved yet — `turn` trims when it is
    said, first_seq = state["said"], state["first_seq"]
    heard = said[first_seq:heard_seq + 1] if heard_seq >= first_seq else []
    text = (" ".join(heard) + " …").strip() if heard else "…"
    db.execute("UPDATE messages SET content = ? WHERE id = ?", (text, rows[0]["id"]))
    for r in rows[1:]:
        db.execute("DELETE FROM messages WHERE id = ?", (r["id"],))


async def audio(cid: int, seq: int) -> bytes:
    state = ACTIVE.get(cid)
    if not state or not 0 <= seq < len(state["said"]):
        raise KeyError("no such sentence")
    text = state["said"][seq]
    data = await tts.synth(text)
    db.execute("UPDATE calls SET tts_chars = tts_chars + ? WHERE id = ?", (len(tts.tidy(text)), cid))
    return data


def end(cid: int) -> dict | None:
    row = get(cid)
    if not row:
        return None
    ACTIVE.pop(cid, None)
    if row["ended_at"]:
        return row
    now = datetime.now(timezone.utc)
    seconds = int((now - datetime.fromisoformat(row["started_at"])).total_seconds())
    db.execute("UPDATE calls SET ended_at = ?, seconds = ?, status = 'done' WHERE id = ?", (db.now_iso(), seconds, cid))
    note = i18n.t("call_note", name=config.get("assistant_name"), time=f"{seconds // 60}:{seconds % 60:02d}")
    db.execute("INSERT INTO messages(turn_id, role, content, kind, call_id, created_at) VALUES(?,?,?,?,?,?)",
               (uuid.uuid4().hex[:12], "notice", note, "call", cid, db.now_iso()))
    if row["turns"] >= SUMMARY_MIN_TURNS:
        _spawn(summarize(cid))
    return get(cid)


def close_stale() -> None:
    """After a restart no call can still be live."""
    db.execute("UPDATE calls SET status = 'missed', ended_at = ? WHERE status = 'ringing'", (db.now_iso(),))
    for row in db.query("SELECT id FROM calls WHERE ended_at IS NULL"):
        ACTIVE.setdefault(row["id"], _fresh())
        end(row["id"])



# ---- summaries ---------------------------------------------------------------------------------
def _lines(rows: list[dict]) -> str:
    name = config.get("assistant_name")
    return "\n".join(f"{'User' if r['role'] == 'user' else name}: {r['content']}" for r in rows if r["content"])


def running_summary() -> str:
    """The folded-away start of the call in progress (for the call's context)."""
    for state in ACTIVE.values():
        return state.get("summary", "")
    return ""


async def _roll_summary(cid: int) -> None:
    """After a turn: if the call has outgrown the history window, fold the part that fell out into a summary."""
    state = ACTIVE.get(cid)
    if not state:
        return
    window = config.get_int("history_turns")
    rows = db.query("SELECT id, role, content FROM messages WHERE call_id = ? AND role IN ('user', 'assistant') "
                    "AND error IS NULL ORDER BY id", (cid,))
    out = rows[:-window] if len(rows) > window else []
    new = [r for r in out if r["id"] > state["sum_upto"]]
    if not new:
        return
    prompt = ("You keep a running summary of a phone call between a user and their assistant, so the assistant "
              "remembers the start of a long call. Keep what matters for the rest of the call: what was asked, "
              "decided, promised, how the user feels. At most 120 words, in the language of the call.\n\n"
              f"Summary so far: {state['summary'] or '(none)'}\n\nMore of the call:\n{_lines(new)}\n\n"
              'Reply with JSON only: {"summary": "..."}')
    try:
        out_ = await llm.complete_logged("call_summary", config.get("worker_model"),
                                         [{"role": "user", "content": prompt}], json_mode=True, max_tokens=800)
        text = str(_json(out_["text"]).get("summary") or "").strip()
    except Exception as e:  # noqa: BLE001 — try again after the next turn
        print(f"[call] running summary: {e}")
        return
    if text and cid in ACTIVE:
        state["summary"], state["sum_upto"] = text[:900], new[-1]["id"]


async def summarize(cid: int) -> str | None:
    """When a call ends: two or three sentences under the call note in the chat."""
    rows = db.query("SELECT role, content FROM messages WHERE call_id = ? AND role IN ('user', 'assistant') "
                    "AND error IS NULL ORDER BY id", (cid,))
    if not rows:
        return None
    prompt = ("Summarize this phone call between a user and their assistant in 2–3 short sentences for the user "
              "to glance at later: what you talked about, anything decided or to do. Write it in the language "
              "of the call, about the user in second person (\"you\"), without greetings.\n\n"
              f"{_lines(rows)[-12000:]}\n\n" + 'Reply with JSON only: {"summary": "..."}')
    try:
        out = await llm.complete_logged("call_summary", config.get("worker_model"),
                                        [{"role": "user", "content": prompt}], json_mode=True, max_tokens=600)
        text = str(_json(out["text"]).get("summary") or "").strip()[:600]
    except Exception as e:  # noqa: BLE001
        print(f"[call] summary: {e}")
        return None
    if not text:
        return None
    db.execute("UPDATE calls SET summary = ? WHERE id = ?", (text, cid))
    db.execute("UPDATE messages SET tool_data = ? WHERE call_id = ? AND role = 'notice' AND kind = 'call'",
               (json.dumps({"summary": text}, ensure_ascii=False), cid))
    return text


def _json(text: str) -> dict:
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        return json.loads(m.group(0)) if m else {}
    except json.JSONDecodeError:
        return {}


# ---- the assistant calls the user ----------------------------------------------------------------
def calls_from_it_today(day_start_utc: str) -> int:
    return db.one("SELECT COUNT(*) AS n FROM calls WHERE direction = 'in' AND started_at >= ?", (day_start_utc,))["n"]


def ringing() -> dict | None:
    for cid, reason in RINGING.items():
        return {"id": cid, "reason": reason}
    return None


async def ring(reason: str = "") -> dict:
    """Call the user: buzz the phone, show the incoming-call screen; a minute without an answer = missed."""
    if ACTIVE or RINGING:
        return {"skipped": "busy"}
    reason = " ".join(str(reason or "").split())[:80]
    cid = db.execute("INSERT INTO calls(started_at, direction, status, reason) VALUES(?, 'in', 'ringing', ?)",
                     (db.now_iso(), reason)).lastrowid
    RINGING[cid] = reason
    _spawn(_ring_loop(cid))
    return {"id": cid}


async def _ring_loop(cid: int) -> None:
    name = config.get("assistant_name")
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    for _ in range(RING_PUSHES):
        if cid not in RINGING:
            return
        _spawn(push.send(i18n.t("ring_title", name=name), RINGING[cid] or i18n.t("ring_body"), tag=f"call-{cid}",
                         url=f"/?call={cid}"))
        await asyncio.sleep(RING_EVERY)
    await asyncio.sleep(max(0.0, RING_SECS - (loop.time() - t0)))
    if cid in RINGING:
        await missed(cid)


async def _speak_first(instruction: str) -> str:
    """One or two sentences in the assistant's own voice, for opening a call or a voicemail."""
    from . import context
    client = llm.client()
    if isinstance(client, llm.MockClient):
        return i18n.t("mock_call_open")
    msgs = [{"role": "system", "content": context.system_text()}] + context.history()
    note = (f"({instruction} Reply in {i18n.LANGUAGES[i18n.lang()]} unless the conversation is in another language. "
            "Plain spoken words: no emoji, lists or links.)")
    if msgs[-1]["role"] == "user":
        msgs[-1] = {"role": "user", "content": msgs[-1]["content"] + "\n\n" + note}
    else:
        msgs.append({"role": "user", "content": note})
    out = await llm.complete_logged("call", config.get("chat_model"), msgs, max_tokens=200)
    return (out.get("text") or "").strip() or i18n.t("call_hello")


async def answer(cid: int) -> dict | None:
    """The user picked up: the call starts and the assistant speaks first."""
    if cid not in RINGING:
        return None
    reason = RINGING.pop(cid)
    for other in list(ACTIVE):
        end(other)
    db.execute("UPDATE calls SET status = 'active', started_at = ? WHERE id = ?", (db.now_iso(), cid))
    ACTIVE[cid] = _fresh()
    why = f" because: {reason}" if reason else ""
    try:
        hello = await _speak_first(f"You called the user{why}. They just picked up. Talk like a person on the phone: "
                                   "one or two short sentences, get to why you called.")
    except Exception:  # noqa: BLE001 — never leave them in silence
        hello = i18n.t("call_hello")
    chat._save(uuid.uuid4().hex[:12], "assistant", hello, call_id=cid)
    return {"id": cid, "hello": _say(cid, hello)}


def decline(cid: int) -> bool:
    if cid not in RINGING:
        return False
    RINGING.pop(cid)
    db.execute("UPDATE calls SET status = 'declined', ended_at = ? WHERE id = ?", (db.now_iso(), cid))
    db.execute("INSERT INTO messages(turn_id, role, content, kind, call_id, created_at) VALUES(?,?,?,?,?,?)",
               (uuid.uuid4().hex[:12], "notice", i18n.t("call_declined", name=config.get("assistant_name")),
                "call", cid, db.now_iso()))
    return True


async def missed(cid: int) -> None:
    """Nobody answered: a "missed call" note, then a short voice message, like a voicemail."""
    reason = RINGING.pop(cid, "")
    name = config.get("assistant_name")
    db.execute("UPDATE calls SET status = 'missed', ended_at = ? WHERE id = ?", (db.now_iso(), cid))
    db.execute("INSERT INTO messages(turn_id, role, content, kind, call_id, created_at) VALUES(?,?,?,?,?,?)",
               (uuid.uuid4().hex[:12], "notice", i18n.t("call_missed", name=name), "call", cid, db.now_iso()))
    why = f" (why you called: {reason})" if reason else ""
    try:
        text = await _speak_first(f"You just called the user{why}; it rang for a minute and they didn't pick up — "
                                  "they're probably busy. Leave a voicemail: one or two short sentences, no pressure, "
                                  "don't ask them to call back right away.")
    except Exception as e:  # noqa: BLE001
        print(f"[call] voicemail: {e}")
        return
    chat._save(uuid.uuid4().hex[:12], "tool", tool_name="send_voice",
               tool_data={"arguments": {"text": text}, "result": {"ok": True, "message": text, "voice": True}})
    await push.send(name, i18n.t("voicemail_push", name=name), tag="voicemail")
