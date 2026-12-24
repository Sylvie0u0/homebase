"""One chat turn: user message in → streamed reply out, with tool calls in between.

The agent loop:
    build prompt → stream the model → if it asked for tools: run them, append the results,
    and call the model again (up to MAX_ROUNDS) → save everything → done.

`turn()` is an async generator of small dict events; the web layer forwards them as
Server-Sent Events, so the user sees text appear token by token and a card for each tool call.
"""
from __future__ import annotations

import base64
import binascii
import json
import time
import uuid
from typing import AsyncIterator

from . import config, context, db, i18n, llm, tools

MAX_ROUNDS = 4


def _save(turn_id: str, role: str, content: str = "", tool_name: str | None = None,
          tool_data: dict | None = None, error: str | None = None, image: str | None = None,
          call_id: int | None = None, voice: str | None = None) -> int:
    cur = db.execute(
        "INSERT INTO messages(turn_id, role, content, tool_name, tool_data, error, image, call_id, voice, created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (turn_id, role, content, tool_name, json.dumps(tool_data, ensure_ascii=False) if tool_data else None,
         error, image, call_id, voice, db.now_iso()))
    return cur.lastrowid


_IMAGE_TYPES = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif"}
MAX_IMAGE_BYTES = 6 * 1024 * 1024


def save_image(data_url: str) -> str:
    """'data:image/jpeg;base64,…' → file in data/uploads/, returns its name. Raises ValueError if not an image."""
    head, _, b64 = data_url.partition(",")
    mime = head.removeprefix("data:").removesuffix(";base64")
    if mime not in _IMAGE_TYPES or not head.endswith(";base64"):
        raise ValueError("unsupported image")
    raw = base64.b64decode(b64, validate=True)
    if len(raw) > MAX_IMAGE_BYTES:
        raise ValueError("image too large")
    name = f"{uuid.uuid4().hex}.{_IMAGE_TYPES[mime]}"
    folder = config.DATA_DIR / "uploads"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(raw)
    return name


def _clean(text: str) -> str:
    # Some models echo the context block back; never show or store it.
    if "<context>" in text:
        text = text.split("<context>")[0]
    return text.strip()


async def turn(user_text: str, image: str | None = None, call_id: int | None = None,
               voice: str | None = None) -> AsyncIterator[dict]:
    """`image` is an optional data URL (a photo of a class schedule, a flyer, ...).
    `call_id`: this turn happens on a voice call — the reply will be spoken, so the model is told to talk."""
    user_text = user_text.strip()
    if not user_text and not image:
        yield {"type": "error", "kind": "empty", "message": "empty message"}
        return
    image_name = None
    if image:
        try:
            image_name = save_image(image)
        except (ValueError, binascii.Error) as e:
            yield {"type": "error", "kind": "image", "message": str(e)}
            return
    turn_id = uuid.uuid4().hex[:12]
    user_id = _save(turn_id, "user", user_text, image=image_name, call_id=call_id, voice=voice)
    yield {"type": "start", "turn_id": turn_id, "user_message_id": user_id, "image": image_name}

    model = config.get("chat_model")
    reasoning = "off" if call_id else config.get("reasoning")     # on a call, speed matters more
    messages, info = context.build(user_text or i18n.t("photo_note"), user_id, model, image_url=image,
                                   call=call_id is not None)
    t0 = time.monotonic()
    first_token_ms, ft_logged = None, False      # time to the first visible word, logged once per turn

    try:
        for _round in range(MAX_ROUNDS):
            text, calls, done = "", [], {}
            r0 = time.monotonic()
            # Think only before the first answer of a turn. Follow-up rounds just read tool results, and
            # Claude would otherwise need its earlier (hidden) thinking blocks sent back alongside the tool call.
            level = reasoning if _round == 0 else "off"
            async for ev in llm.client().stream(model, messages, tools=tools.SPECS, reasoning=level):
                if ev["type"] == "text":
                    if first_token_ms is None:
                        first_token_ms = int((time.monotonic() - t0) * 1000)
                    text += ev["text"]
                    yield {"type": "delta", "text": ev["text"]}
                elif ev["type"] == "tool_call":
                    calls.append(ev)
                elif ev["type"] == "done":
                    done = ev
            ft = first_token_ms if first_token_ms is not None and not ft_logged else None
            ft_logged = ft_logged or ft is not None
            db.log_usage("chat", done.get("model"), done.get("usage"), int((time.monotonic() - r0) * 1000), ft)

            text = _clean(text)
            if text:
                _save(turn_id, "assistant", text, call_id=call_id)
            if not calls:
                break

            # The model asked for tools: run them and loop back with the results.
            messages.append({"role": "assistant", "content": text or None, "tool_calls": [
                {"id": c["id"], "type": "function",
                 "function": {"name": c["name"], "arguments": json.dumps(c["arguments"], ensure_ascii=False)}}
                for c in calls]})
            for c in calls:
                result = tools.run(c["name"], c["arguments"])
                tid = _save(turn_id, "tool", tool_name=c["name"], tool_data={"arguments": c["arguments"], "result": result},
                            call_id=call_id)
                yield {"type": "tool", "name": c["name"], "arguments": c["arguments"], "result": result, "id": tid}
                messages.append(tools.as_tool_message(c["id"], result))
                if c["name"] == "look_at_screen" and result.get("image"):      # the screenshot goes to the model
                    raw = (config.DATA_DIR / "uploads" / result["image"]).read_bytes()
                    messages.append({"role": "user", "content": [
                        {"type": "text", "text": "(The screenshot of the user's screen you just took.)"},
                        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(raw).decode()}}]})
            yield {"type": "round_end"}
    except (llm.LLMError, llm.httpx.HTTPError) as e:
        kind = getattr(e, "kind", "network")
        msg = str(e) if isinstance(e, llm.LLMError) else "Couldn't reach the model provider — check your connection."
        _save(turn_id, "assistant", "", error=f"{kind}: {msg}", call_id=call_id)
        yield {"type": "error", "kind": kind, "message": msg}
        return

    yield {"type": "done", "turn_id": turn_id,
           "info": {**info, "first_token_ms": first_token_ms, "total_ms": int((time.monotonic() - t0) * 1000)}}


MAX_VOICE_BYTES = 4 * 1024 * 1024        # 16 kHz mono WAV ≈ 2 minutes


def save_voice(data: bytes) -> str:
    """The user's voice message → data/uploads/voice-….wav. Returns the file name."""
    if not data or data[:4] != b"RIFF":
        raise ValueError("not a WAV recording")
    if len(data) > MAX_VOICE_BYTES:
        raise ValueError("recording too long")
    folder = config.DATA_DIR / "uploads"
    folder.mkdir(parents=True, exist_ok=True)
    name = f"voice-{uuid.uuid4().hex[:12]}.wav"
    (folder / name).write_bytes(data)
    return name
