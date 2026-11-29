"""Voice calls: talk to the assistant out loud.

One round:
  phone records until the user stops talking → WAV → `hear()` → Whisper (local) → text
  → the normal chat turn, in "call mode" (short spoken sentences; tools still work)
  → the reply is cut into sentences as it streams → each sentence is spoken as soon as it's complete
    (ElevenLabs audio fetched per sentence, or the phone's own voice).

Everything said on a call is saved in the normal conversation (messages.call_id), so memory, history
and the summarizer all see it. Hanging up leaves a small "📞 Call · 3:12" note in the chat.

If the user interrupts ("hush"), we keep only the sentences they actually heard, so the assistant
doesn't think it said things it never got to say.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import AsyncIterator

from . import chat, config, db, i18n, tts

ACTIVE: dict[int, dict] = {}     # call id → {"said": [sentences], "turn_user_id", "first_seq", "hushed_at"}
_END = re.compile(r"(?<=[。！？!?…])(?![。！？!?…」”\"'）)])|(?<=[.;])(?=\s)|\n+")
MAX_SENTENCE = 140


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
    return {"said": [], "turn_user_id": None, "first_seq": 0, "hushed_at": None}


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
    async for ev in chat.turn(text, call_id=cid):
        if ev["type"] == "start":
            state["turn_user_id"] = ev["user_message_id"]
            yield {"type": "heard", "text": text}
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
    db.execute("UPDATE calls SET ended_at = ?, seconds = ? WHERE id = ?", (db.now_iso(), seconds, cid))
    note = i18n.t("call_note", name=config.get("assistant_name"), time=f"{seconds // 60}:{seconds % 60:02d}")
    db.execute("INSERT INTO messages(turn_id, role, content, kind, call_id, created_at) VALUES(?,?,?,?,?,?)",
               (uuid.uuid4().hex[:12], "notice", note, "call", cid, db.now_iso()))
    return get(cid)


def close_stale() -> None:
    """After a restart no call can still be live."""
    for row in db.query("SELECT id FROM calls WHERE ended_at IS NULL"):
        ACTIVE.setdefault(row["id"], _fresh())
        end(row["id"])
