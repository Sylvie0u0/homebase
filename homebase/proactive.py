"""The assistant reaches out first: reminders at the right time, and a few check-ins a day.

Runs once a minute (`tick`). Two kinds of output, both saved into the chat and pushed to the phone:

  * Reminders — free, no model call. An event 15 minutes before it starts (its `remind_min`),
    a todo with a due *time* when it's due. Google-imported events are skipped (Google already
    reminds), and so are all-day things. Reminders ring even in quiet hours: the user set them.

  * Check-ins — cost one model call each, so they're off by default and tightly gated.
    Cheap rules decide *when* it's worth asking (no model needed for that):
        after   — one of the user's own events ended a little while ago ("how did it go?")
        morning — the first hours after quiet time ends
        evening — the two hours before quiet time, only if tomorrow has something
        idle    — the user hasn't written in over a day
    and only if: switched on, not quiet hours, under the daily cap, the user isn't mid-conversation,
    and the last check-in got a reply (never two unanswered in a row).
    Then the chat model writes the message in the assistant's own voice — or answers SKIP.

  * Weather — free, no model call. Once a day, in the first hours after quiet time, a heads-up
    only if today needs one (rain/snow likely, very cold, very hot). See weather.py.

Every reminder / moment is recorded in `notices`, so nothing is sent twice, even after a restart.
"""
from __future__ import annotations

import uuid
from datetime import datetime, time, timedelta, timezone

from . import call, config, context, db, i18n, llm, push, schedule, weather

ACTIVE_MIN = 20            # the user wrote this recently → they're chatting, don't interrupt
AFTER_MIN, AFTER_MAX = 10, 90
CATCH_UP_MIN = 10          # after a restart, still send reminders that were due this recently


# ---- small helpers ---------------------------------------------------------------------------
def _hm(key: str) -> time:
    try:
        h, m = config.get(key).split(":")
        return time(int(h), int(m))
    except (ValueError, AttributeError):
        return time.fromisoformat(config.DEFAULTS[key])


def _at(day, t: time) -> datetime:
    return datetime.combine(day, t, schedule.tz())


def in_quiet(now: datetime) -> bool:
    qs, qe, t = _hm("quiet_start"), _hm("quiet_end"), now.time()
    return qs <= t < qe if qs <= qe else (t >= qs or t < qe)


def day_start(now: datetime) -> datetime:
    """A 'day' for the daily cap starts when quiet time ends."""
    start = _at(now.date(), _hm("quiet_end"))
    return start if now >= start else start - timedelta(days=1)


def _utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def seen(key: str) -> bool:
    return db.one("SELECT 1 AS x FROM notices WHERE key = ?", (key,)) is not None


def mark(key: str) -> None:
    db.execute("INSERT OR IGNORE INTO notices(key, created_at) VALUES(?, ?)", (key, db.now_iso()))


def sent_today(now: datetime) -> int:
    return db.one("SELECT COUNT(*) AS n FROM messages WHERE kind = 'proactive' AND created_at >= ?",
                  (_utc(day_start(now)),))["n"]


def _last(role: str | None = None) -> dict | None:
    sql = "SELECT * FROM messages WHERE error IS NULL AND role IN ('user', 'assistant')"
    params: tuple = ()
    if role:
        sql += " AND role = ?"
        params = (role,)
    return db.one(sql + " ORDER BY id DESC LIMIT 1", params)


def waiting_for_reply() -> bool:
    last = _last()
    return bool(last and last["role"] == "assistant" and last.get("kind") == "proactive")


def user_active(now: datetime) -> bool:
    last = _last("user")
    return bool(last and datetime.fromisoformat(last["created_at"]) > now - timedelta(minutes=ACTIVE_MIN))


def _save(content: str, role: str, kind: str) -> int:
    return db.execute("INSERT INTO messages(turn_id, role, content, kind, created_at) VALUES(?,?,?,?,?)",
                      (uuid.uuid4().hex, role, content, kind, db.now_iso())).lastrowid


# ---- reminders -------------------------------------------------------------------------------
def due_reminders(now: datetime) -> list[tuple[str, str]]:
    """[(notice key, text)] for things whose reminder time has come."""
    out = []
    for e in schedule.occurrences(now - timedelta(hours=1), now + timedelta(hours=3)):
        if e["all_day"] or e["source"] == "google" or e["remind_min"] is None:
            continue
        start = datetime.fromisoformat(e["start_at"]).astimezone(schedule.tz())
        ring = start - timedelta(minutes=e["remind_min"])
        if ring <= now < max(start, ring + timedelta(minutes=CATCH_UP_MIN)):
            mins = round((start - now).total_seconds() / 60)
            hhmm = i18n.clock(start)
            text = (i18n.t("rem_event_in", title=e["title"], n=mins, time=hhmm) if mins >= 1
                    else i18n.t("rem_event", title=e["title"], time=hhmm))
            out.append((f"ev:{e['id']}:{e['start_at']}", text))
    for td in schedule.open_todos():
        if not td["due_at"] or td["remind_min"] is None:
            continue
        due = datetime.fromisoformat(td["due_at"]).astimezone(schedule.tz())
        ring = due - timedelta(minutes=td["remind_min"])
        if ring <= now < ring + timedelta(minutes=CATCH_UP_MIN):
            out.append((f"td:{td['id']}:{td['due_at']}", i18n.t("rem_todo", title=td["title"], time=i18n.when(due))))
    return out


# ---- weather ---------------------------------------------------------------------------------
async def weather_alert(now: datetime) -> str | None:
    """Today's weather heads-up, once, in the first 3 hours after quiet time — only when it's worth one."""
    daily = config.get("weather_daily") == "1"
    if not (daily or config.get("weather_alert") == "1") or not weather.cached():
        return None                         # no forecast yet → try again next minute
    morning = _at(day_start(now).date(), _hm("quiet_end"))
    key = f"wx:{morning.date()}"
    if not morning <= now < morning + timedelta(hours=3) or seen(key):
        return None
    mark(key)
    text = weather.daily_brief() if daily else weather.morning_alert()
    if text:
        _save(text, "notice", "weather")
        await push.send(config.get("assistant_name"), text, tag="weather")
    return text


# ---- check-ins ---------------------------------------------------------------------------------
def moments(now: datetime) -> list[tuple[str, str, str]]:
    """[(notice key, kind, hint for the model)] that are open right now, most specific first."""
    out = []
    for e in schedule.occurrences(now - timedelta(minutes=AFTER_MAX + 600), now):
        if e["all_day"] or e["source"] == "google":
            continue
        end = datetime.fromisoformat(e["end_at"])
        if now - timedelta(minutes=AFTER_MAX) <= end <= now - timedelta(minutes=AFTER_MIN):
            out.append((f"after:{e['id']}:{e['start_at']}", "after",
                        f'"{e["title"]}" ended a little while ago. If it is the kind of thing people like being '
                        "asked about (an exam, an appointment, an interview…), ask how it went."))

    morning = _at(day_start(now).date(), _hm("quiet_end"))
    if morning <= now < morning + timedelta(hours=3):
        out.append((f"am:{morning.date()}", "morning",
                    "It's morning. A short good-morning; mention today's plan only if something in it matters."))

    qs = _at(now.date(), _hm("quiet_start"))
    if _hm("quiet_start") < _hm("quiet_end"):          # quiet starts after midnight, e.g. 01:00
        qs += timedelta(days=1) if now.time() >= _hm("quiet_end") else timedelta()
    if qs - timedelta(hours=2) <= now < qs and _tomorrow_has_something(now):
        out.append((f"pm:{qs.date()}", "evening",
                    "It's evening. Tomorrow has things on it (see the schedule) — a gentle heads-up about what "
                    "to prepare or not forget. One or two items at most."))

    last_user = _last("user")
    if last_user and datetime.fromisoformat(last_user["created_at"]) < now - timedelta(hours=24) \
            and now >= morning + timedelta(hours=4):
        out.append((f"idle:{morning.date()}", "idle",
                    "The user hasn't written in over a day. A light, low-pressure check-in."))
    return out


def _tomorrow_has_something(now: datetime) -> bool:
    d0 = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    if schedule.occurrences(d0, d0 + timedelta(days=1)):
        return True
    return any(td["due_at"] and datetime.fromisoformat(td["due_at"]) < d0 + timedelta(days=1)
               for td in schedule.open_todos())


def can_call(now: datetime) -> bool:
    """The assistant may phone the user instead of texting: switched on, under today's cap, nothing ringing."""
    return (config.get("call_out") == "1" and not call.active() and not call.RINGING
            and call.calls_from_it_today(_utc(day_start(now))) < config.get_int("call_out_max"))


def can_check_in(now: datetime) -> bool:
    return (config.get("proactive") == "1" and not in_quiet(now)
            and sent_today(now) < config.get_int("proactive_max")
            and not waiting_for_reply() and not user_active(now) and not call.active())


async def compose(kind: str, hint: str, now: datetime) -> str | None:
    """The chat model writes the check-in in the assistant's voice, or decides to stay quiet."""
    if isinstance(llm.client(), llm.MockClient):
        if kind == "after":
            return i18n.t("mock_checkin_after", title=hint.split('"')[1])
        d0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
        n_ev, n_td = len(schedule.occurrences(d0, d0 + timedelta(days=1))), len(schedule.open_todos())
        agenda = i18n.t("agenda_n", e=n_ev, t=n_td) if n_ev or n_td else i18n.t("agenda_free")
        return i18n.t(f"mock_checkin_{kind}", agenda=agenda)
    msgs = [{"role": "system", "content": context.system_text()}] + context.history()
    lang_name = i18n.LANGUAGES[i18n.lang()]
    note = (f"(Automatic check-in — not a message from the user. Why now: {hint}\n\n"
            f"<context>\n{schedule.agenda_block(now)}\n{weather.context_line()}\n</context>\n\n"
            "If there is something short and genuinely useful or kind to say right now, write exactly the "
            f"message to send: 1–2 sentences, plain text, in {lang_name} unless the conversation is in another "
            "language. Don't recite the schedule or repeat advice you already gave. "
            "If nothing is worth saying, reply with just: SKIP"
            + (" If hearing your voice would clearly be better than a text right now (they seem down or stressed, "
               "something worth talking through, a big day just ended), you may instead call them: reply with just "
               "CALL: <why, a few words>. Rarely — most check-ins should be a text." if can_call(now) else "")
            + ")")
    if msgs[-1]["role"] == "user":
        msgs[-1] = {"role": "user", "content": msgs[-1]["content"] + "\n\n" + note}
    else:
        msgs.append({"role": "user", "content": note})
    out = await llm.complete_logged("proactive", config.get("chat_model"), msgs, max_tokens=300)
    text = (out.get("text") or "").split("<context>")[0].strip()
    return None if not text or text.upper().startswith("SKIP") else text


# ---- the loop body -------------------------------------------------------------------------------
async def tick(now: datetime | None = None) -> dict:
    now = now or schedule.now()
    did = {"reminders": 0, "checkin": None, "weather": None}
    name = config.get("assistant_name")
    if config.get("reminders") == "1":
        for key, text in due_reminders(now):
            if seen(key):
                continue
            mark(key)
            _save(text, "notice", "reminder")
            await push.send(name, text, tag=key)
            did["reminders"] += 1
    if weather.configured():
        await weather.refresh()
        did["weather"] = await weather_alert(now)
    if can_check_in(now):
        for key, kind, hint in moments(now):
            if seen(key):
                continue
            mark(key)                       # even if the model fails or says SKIP: never retry every minute
            try:
                text = await compose(kind, hint, now)
            except Exception as e:  # noqa: BLE001 — a failed check-in must never stop reminders
                print(f"[proactive] {kind}: {e}")
                break
            if text and text.upper().startswith("CALL:") and can_call(now):
                await call.ring(text[5:].strip())
                did["checkin"] = "call"
            elif text and not text.upper().startswith("CALL:"):
                _save(text, "assistant", "proactive")
                await push.send(name, text, tag="checkin")
                did["checkin"] = kind
            break                           # at most one check-in per tick
    return did
