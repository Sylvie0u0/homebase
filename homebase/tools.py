"""Tools the assistant can call (OpenAI-style function calling).

Each tool = a JSON schema the model sees + a Python function that runs it.
Results go back to the model as a `tool` message and to the UI as a small card.
`message` is written in the user's UI language; the other fields are for the model.
"""
from __future__ import annotations

import json
import subprocess
from datetime import datetime
from typing import Callable

from . import alarms, config, i18n, memory, pantry, push, schedule, screen
from .calendars import apple

SPECS: list[dict] = []
_HANDLERS: dict[str, Callable[..., dict]] = {}


def tool(name: str, description: str, properties: dict, required: list[str]):
    def wrap(fn):
        SPECS.append({"type": "function", "function": {
            "name": name, "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required}}})
        _HANDLERS[name] = fn
        return fn
    return wrap


def _when(iso: str, all_day: bool = False) -> str:
    return i18n.when(datetime.fromisoformat(iso).astimezone(schedule.tz()), all_day)


def _reminder(minutes: int | None) -> tuple[str, str]:
    """(fact for the model, suffix for the card). Be honest about what will actually alert the user."""
    if minutes is None:
        return "no phone reminder for this item", ""
    homebase = config.get("reminders") == "1" and push.count() > 0
    if apple.configured() or homebase:
        via = " and ".join(x for x in ("Apple Calendar" if apple.configured() else "",
                                       "a Homebase notification" if homebase else "") if x)
        when = f"{minutes} minutes before" if minutes else "at the due time"
        card = i18n.t("reminder_on", n=minutes) if minutes else i18n.t("reminder_due")
        return f"the user's phone will alert them {when} ({via})", " · " + card
    if config.get("reminders") == "1":
        return ("NO phone notification (notifications aren't turned on on the phone); only a note will appear in "
                "this chat at the time. Don't promise a phone alert."), ""
    return ("NO phone reminder: reminders are off and Apple Calendar is not connected, so nothing will alert "
            "them. Don't promise a reminder."), ""


DATE_HELP = "Local time, ISO format: 'YYYY-MM-DDTHH:MM', or 'YYYY-MM-DD' for an all-day item."


@tool("add_event", "Put something that STARTS at a set time on the calendar (class, appointment, meeting, trip...). "
      "Needs a real time from the user; if they gave only a day, ask what time or use add_todo with that day. "
      "Things to get done by a deadline are todos, not events.",
      {"title": {"type": "string"},
       "start": {"type": "string", "description": DATE_HELP},
       "end": {"type": "string", "description": DATE_HELP + " Optional; defaults to 1 hour."},
       "repeat": {"type": "string", "description": "Optional iCalendar RRULE, e.g. 'FREQ=WEEKLY;BYDAY=MO,WE'."}},
      ["title", "start"])
def _add_event(title, start, end=None, repeat=None):
    ev = schedule.add_event(title, start, end, rrule=repeat or None, source="assistant")
    when = _when(ev["start_at"], bool(ev["all_day"]))
    if ev.get("duplicate"):
        return {"ok": True, "message": i18n.t("event_duplicate", title=ev["title"], when=when), "event": ev}
    fact, suffix = _reminder(None if ev["all_day"] else ev["remind_min"])
    return {"ok": True, "message": i18n.t("event_added", title=ev["title"], when=when) + suffix,
            "phone_reminder": fact, "event": ev}


@tool("update_event", "Change an existing event (use the #id from the schedule).",
      {"id": {"type": "integer"}, "title": {"type": "string"},
       "start": {"type": "string", "description": DATE_HELP}, "end": {"type": "string", "description": DATE_HELP}},
      ["id"])
def _update_event(id, title=None, start=None, end=None):
    ev = schedule.update_event(int(id), title or None, start or None, end or None)
    return {"ok": True, "message": i18n.t("event_updated", title=ev["title"],
                                          when=_when(ev["start_at"], bool(ev["all_day"]))), "event": ev}


@tool("delete_event", "Remove an event from the calendar (use the #id from the schedule).",
      {"id": {"type": "integer"}}, ["id"])
def _delete_event(id):
    ev = schedule.get_event(int(id))
    if not ev:
        return {"ok": False, "message": i18n.t("event_missing", id=id)}
    schedule.delete_event(int(id))
    return {"ok": True, "message": i18n.t("event_removed", title=ev["title"])}


@tool("add_todo", "Add something the user must get DONE (they pick when; they check it off), e.g. buy flowers, "
      "submit an essay. 'due' is the deadline: a day ('YYYY-MM-DD') or a day and time.",
      {"title": {"type": "string"}, "due": {"type": "string", "description": "Optional. " + DATE_HELP}},
      ["title"])
def _add_todo(title, due=None):
    t = schedule.add_todo(title, due, source="assistant")
    if t.get("duplicate"):
        return {"ok": True, "message": i18n.t("todo_duplicate", title=t["title"]), "todo": t}
    due_txt = i18n.t("todo_due", when=_when(t["due_at"], t["due_at"][11:16] == "00:00")) if t["due_at"] else ""
    fact, suffix = _reminder(t["remind_min"] if t["due_at"] and t["due_at"][11:16] != "00:00" else None)
    return {"ok": True, "message": i18n.t("todo_added", title=t["title"], due=due_txt) + suffix,
            "phone_reminder": fact, "todo": t}


@tool("complete_todo", "Mark a todo as done, by #id or by its title.",
      {"todo": {"type": "string", "description": "The #id or the title"}}, ["todo"])
def _complete_todo(todo):
    t = schedule.find_todo(str(todo).lstrip("#"))
    if not t:
        return {"ok": False, "message": i18n.t("todo_missing", ref=todo)}
    schedule.set_todo_done(t["id"], True)
    return {"ok": True, "message": i18n.t("todo_done", title=t["title"]), "todo": t}


@tool("search_memory", "Look up what you remember about the user (people, preferences, past facts).",
      {"query": {"type": "string"}}, ["query"])
def _search_memory(query):
    hits = memory.search(query)
    return {"ok": True, "message": i18n.t("memories_found", n=len(hits)),
            "memories": [{"id": m["id"], "content": m["content"]} for m in hits]}


@tool("remember", "Only when the user explicitly asks you to remember something. "
      "It is saved for the user to approve, not immediately.",
      {"content": {"type": "string", "description": "One short factual sentence"}}, ["content"])
def _remember(content):
    c = memory.propose("add", content, reason="the user asked to remember this")
    if not c:
        return {"ok": False, "message": i18n.t("remember_failed")}
    return {"ok": True, "message": i18n.t("remember_queued")}


@tool("update_pantry", "Change what food the user has (Tools → Fridge) when they say they ate, used up, threw out or "
      "bought something. Use real numbers. Check the fridge list and 'changed recently' first: if they said they're "
      "going to eat something and later say they finished it, that's one meal, not two.",
      {"items": {"type": "array", "items": {"type": "object", "properties": {
          "name": {"type": "string", "description": "Use the name already in the fridge list if it's there"},
          "delta": {"type": "number", "description": "Add (bought: +6) or take away (ate: -2)"},
          "set": {"type": "number", "description": "Set the exact amount instead (ran out: 0)"},
          "unit": {"type": "string", "description": "Optional, e.g. carton, bag, 盒"}}, "required": ["name"]}}},
      ["items"])
def _update_pantry(items):
    done = []
    for it in (items or [])[:12]:
        if not isinstance(it, dict) or not it.get("name"):
            continue
        before = pantry.find(it["name"])
        row = pantry.change(it["name"], qty=it.get("set"), delta=it.get("delta"),
                            unit=it.get("unit") if not before else None, by="assistant")
        was = pantry._fmt(before["qty"]) if before else "0"
        done.append(f"{row['name']} {was}→{pantry._fmt(row['qty'])}")
    if not done:
        raise ValueError("no items")
    sep = "、" if i18n.lang() == "zh" else ", "
    return {"ok": True, "message": i18n.t("pantry_changed", items=sep.join(done))}


@tool("add_to_shopping_list", "Put things on the user's shopping list (Tools → Fridge). Use it when they say they "
      "need to buy something or ask you to add it — not just because something ran out.",
      {"items": {"type": "array", "items": {"type": "object", "properties": {
          "name": {"type": "string"}, "qty": {"type": "number"}, "unit": {"type": "string"}}, "required": ["name"]}}},
      ["items"])
def _add_to_shopping_list(items):
    names = []
    for it in (items or [])[:12]:
        if isinstance(it, dict) and it.get("name"):
            s = pantry.shop_add(it["name"], it.get("qty"), it.get("unit") or "", source="assistant")
            names.append(pantry._label(s["name"], s["qty"], s["unit"]))
    if not names:
        raise ValueError("no items")
    sep = "、" if i18n.lang() == "zh" else ", "
    return {"ok": True, "message": i18n.t("shop_added", items=sep.join(names))}


_PHONE_ONLY = ("You can't set it yourself: this makes a card in the chat, and the alarm only exists once the user "
               "taps it (it runs an iPhone Shortcut). Say so briefly the first time.")


@tool("set_alarm", "Set an alarm on the user's iPhone for a time today/tonight (e.g. wake-up). " + _PHONE_ONLY,
      {"time": {"type": "string", "description": "24-hour HH:MM, local time"},
       "label": {"type": "string", "description": "Short, e.g. 'Wake up'"}}, ["time"])
def _set_alarm(time, label=""):
    a = alarms.add("alarm", at=time, label=label, by="assistant")
    lab = f" · {a['label']}" if a["label"] else ""
    return {"ok": True, "message": i18n.t("alarm_card", time=a["at"], label=lab), "alarm": a}


@tool("start_timer", "Start a countdown timer on the user's iPhone (cooking, focus session, laundry...). " + _PHONE_ONLY,
      {"minutes": {"type": "integer"}, "label": {"type": "string"}}, ["minutes"])
def _start_timer(minutes, label=""):
    a = alarms.add("timer", minutes=minutes, label=label, by="assistant")
    lab = f" · {a['label']}" if a["label"] else ""
    return {"ok": True, "message": i18n.t("timer_card", n=a["minutes"], label=lab), "alarm": a}


@tool("send_voice", "Send the user a short voice message (they hear it in your voice). Use it when they sent you a "
      "voice message, to say good morning / good night, or when they ask to hear you. One or two spoken sentences, "
      "plain words, no emoji or lists. Don't repeat the same words as text.",
      {"text": {"type": "string", "description": "Exactly what you say"}}, ["text"])
def _send_voice(text):
    text = " ".join(str(text or "").split())[:400]
    if not text:
        raise ValueError("empty voice message")
    return {"ok": True, "message": text, "voice": True}


@tool("look_at_screen", "Take a screenshot of the user's computer screen and look at it. Use it ONLY when the user asks "
      "you in this message to look at their screen / computer / what they're working on — never on your own. After it "
      "runs you get the picture; describe only what helps with their question.", {}, [])
def _look_at_screen():
    if config.get("screen_look") != "1":
        return {"ok": False, "message": i18n.t("screen_off")}
    if not screen.available():
        return {"ok": False, "message": i18n.t("screen_unavailable")}
    try:
        name = screen.capture()
    except (RuntimeError, OSError, subprocess.SubprocessError) as e:
        return {"ok": False, "message": i18n.t("screen_failed", e=e)}
    return {"ok": True, "message": i18n.t("screen_looked", name=config.get("assistant_name")), "image": name}


def run(name: str, arguments: dict) -> dict:
    fn = _HANDLERS.get(name)
    if not fn:
        return {"ok": False, "message": i18n.t("tool_unknown", name=name)}
    try:
        return fn(**{k: v for k, v in (arguments or {}).items() if not k.startswith("_")})
    except (ValueError, TypeError) as e:   # bad arguments from the model → tell it, so it can retry
        return {"ok": False, "message": i18n.t("tool_error", error=e)}


def as_tool_message(call_id: str, result: dict) -> dict:
    return {"role": "tool", "tool_call_id": call_id, "content": json.dumps(result, ensure_ascii=False)}
