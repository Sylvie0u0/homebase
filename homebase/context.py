"""Builds the message list for each chat request.

Layout is chosen for prompt caching — stable first, volatile last:

    [system]  persona + "always" memories          ← rarely changes  → cache breakpoint
    [history] last N messages                       ← grows by one turn → cache breakpoint on the last one
    [user]    the new message + <context> block     ← changes every time (time, schedule, recalled memories)

Providers bill cached prefix tokens at a fraction of the normal price, so keeping the volatile parts
at the very end means most of each request is a cache hit while the user is chatting.
"""
from __future__ import annotations

import json

from . import alarms, config, db, i18n, memory, pantry, push, schedule, weather
from .calendars import apple


def _persona() -> str:
    text = (config.PROMPTS_DIR / "persona.md").read_text(encoding="utf-8")
    user = config.get("user_name")
    return text.format(assistant_name=config.get("assistant_name"), user_label=user or "the user",
                       tone=config.get("tone"), language_name=i18n.LANGUAGES[i18n.lang()])


def system_text() -> str:
    parts = [_persona()]
    always = memory.always_block()
    if always:
        parts.append("What you know about the user (always true unless they say otherwise):\n" + always)
    return "\n\n".join(parts)


def history(limit: int | None = None, before_id: int | None = None) -> list[dict]:
    """Recent messages as chat turns. Tool actions become short notes so the model knows what it did."""
    limit = limit or config.get_int("history_turns")
    sql = "SELECT * FROM messages WHERE error IS NULL AND role != 'notice'"
    params: tuple = ()
    if before_id:
        sql += " AND id < ?"
        params = (before_id,)
    rows = db.query(sql + " ORDER BY id DESC LIMIT ?", (*params, limit))[::-1]
    out: list[dict] = []
    for r in rows:
        if r["role"] == "tool":
            data = json.loads(r["tool_data"] or "{}")
            note = f"(I used {r['tool_name']}: {data.get('result', {}).get('message', '')})"
            if out and out[-1]["role"] == "assistant":
                out[-1]["content"] += "\n" + note
            else:
                out.append({"role": "assistant", "content": note})
        elif r["content"] or r.get("image"):
            text = r["content"]
            if r.get("image"):                                 # old photos aren't re-sent (tokens); a note is enough
                text = f"{i18n.t('photo_note')} {text}".strip()
            if r.get("voice"):
                text = f"(voice message) {text}"
            if out and out[-1]["role"] == r["role"]:          # merge consecutive same-role rows
                out[-1]["content"] += "\n" + text
            else:
                out.append({"role": r["role"], "content": text})
    while out and out[0]["role"] != "user":                    # history must start with the user
        out.pop(0)
    return out


def capabilities_line() -> str:
    """What can actually alert the user right now — so the model never promises a reminder that won't happen."""
    ways = []
    if apple.configured():
        ways.append("Apple Calendar on their phone (events 15 minutes before; todos only if they have a due time)")
    if config.get("reminders") == "1":
        if push.count():
            ways.append("a Homebase phone notification (events 15 minutes before; todos at their due time)")
        else:
            ways.append("a note in this chat at the time — but no phone notification (notifications are off)")
    how = ("timed events you add will alert the user via " + " and ".join(ways)) if ways \
        else "nothing will alert the user (no reminders are set up)"
    first = ("You also check in on your own a few times a day."
             if config.get("proactive") == "1" else "You can't message the user first.")
    return (f"Reminders: {how}. All-day things never alert. {first} Mention this only when you have just added "
            "something with a time, at most once per conversation.")


def context_block(user_text: str) -> tuple[str, list[dict]]:
    recalled = memory.recall(user_text)
    parts = [schedule.agenda_block(), capabilities_line()]
    for extra in (weather.context_line(), alarms.context_line(), pantry.context_block(user_text)):
        if extra:
            parts.append(extra)
    if recalled:
        parts.append("Possibly relevant memories:\n" + "\n".join(f"- {m['content']}" for m in recalled))
    return ("<context>\n(Reference only. Use it when it helps answer this message; don't recite it.)\n\n"
            + "\n\n".join(parts) + "\n</context>"), recalled


def _cached(text: str) -> list[dict]:
    return [{"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}]


CALL_NOTE = ("(Voice call: the user is talking out loud and will hear your reply spoken. Talk like a person on "
             "the phone: usually one or two short sentences, plain words, no lists, markdown, emoji or links. Say times "
             "and dates the way people say them. Reply in the language they spoke. Your tools still work.)")


CAM_NOTE = ("(Their camera is on: the photo is what it sees right now, as they talk. Look at it before you answer "
            "and mention only what helps — they can't see you looking. If it's too dark or blurry to tell, say so.)")


def build(user_text: str, user_msg_id: int, model: str, image_url: str | None = None,
          call: bool = False) -> tuple[list[dict], dict]:
    """Messages for one chat request, plus debug info (what was recalled, sizes)."""
    use_cache = config.get("prompt_cache") == "1" and model.startswith("anthropic/")
    sys_text = system_text()
    msgs: list[dict] = [{"role": "system", "content": _cached(sys_text) if use_cache else sys_text}]
    hist = history(before_id=user_msg_id)
    if hist and use_cache:
        hist[-1] = {**hist[-1], "content": _cached(hist[-1]["content"])}
    msgs += hist
    ctx, recalled = context_block(user_text)
    earlier = ""
    if call:
        from . import call as callmod                      # here, not at the top: call imports chat imports context
        s = callmod.running_summary()
        if s:
            earlier = f"\n\n(Earlier in this call, no longer in the history above: {s})"
    text = f"{user_text}\n\n{ctx}" + (f"\n\n{CALL_NOTE}" if call else "") + earlier + \
        (f"\n\n{CAM_NOTE}" if call and image_url else "")
    if image_url:
        msgs.append({"role": "user", "content": [{"type": "text", "text": text},
                                                 {"type": "image_url", "image_url": {"url": image_url}}]})
    else:
        msgs.append({"role": "user", "content": text})
    info = {"recalled": [m["id"] for m in recalled], "history_messages": len(hist),
            "system_chars": len(sys_text), "context_chars": len(ctx), "prompt_cache": use_cache}
    return msgs, info
