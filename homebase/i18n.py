"""Languages and time zones.

UI language (Settings → Language) decides:
  * the words in the web app (web/i18n.js has the same keys for the browser side)
  * the short messages on tool cards ("Added todo: …") and the mock model's replies
  * the assistant's default reply language (it still follows the user if they switch language)

Adding a language = add it to LANGUAGES, add a column to STRINGS here and to web/i18n.js.
Spanish ("es") is planned; it stays hidden until a native speaker has checked the wording.
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from . import config

LANGUAGES = {"en": "English", "zh": "中文"}      # "es": "Español" — after review
DEFAULT_LANGUAGE = "en"

STRINGS: dict[str, dict[str, str]] = {
    "event_added":      {"en": "added {title} — {when}",            "zh": "已加入日程：{title}（{when}）"},
    "event_duplicate":  {"en": "already on the calendar: {title} — {when}", "zh": "日程里已经有了：{title}（{when}）"},
    "event_updated":    {"en": "updated {title} — {when}",          "zh": "已修改：{title}（{when}）"},
    "event_removed":    {"en": "removed {title}",                   "zh": "已删除：{title}"},
    "event_missing":    {"en": "no event #{id}",                    "zh": "找不到日程 #{id}"},
    "todo_added":       {"en": "added todo: {title}{due}",          "zh": "已加待办：{title}{due}"},
    "todo_due":         {"en": " (due {when})",                     "zh": "（{when} 截止）"},
    "todo_duplicate":   {"en": "already on the list: {title}",      "zh": "待办里已经有了：{title}"},
    "todo_done":        {"en": "checked off: {title}",              "zh": "已完成：{title}"},
    "todo_missing":     {"en": "couldn't find a todo matching “{ref}”", "zh": "没找到和“{ref}”对应的待办"},
    "memories_found":   {"en": "{n} memories found",                "zh": "找到 {n} 条相关记忆"},
    "remember_queued":  {"en": "saved for you to review in Memory", "zh": "已放进「记忆」等你确认"},
    "remember_failed":  {"en": "couldn't queue it (already known, or the review queue is full)",
                         "zh": "没能加入（已经记过了，或者待确认的太多了）"},
    "reminder_on":      {"en": "🔔 {n} min before", "zh": "🔔 提前 {n} 分钟"},
    "reminder_due":     {"en": "🔔 at the due time", "zh": "🔔 到点提醒"},
    "pantry_changed":   {"en": "fridge: {items}",                   "zh": "冰箱：{items}"},
    "shop_added":       {"en": "shopping list: + {items}",          "zh": "要买的：+ {items}"},
    "shop_todo":        {"en": "Groceries: {items}",                "zh": "买菜：{items}"},
    "alarm_card":       {"en": "⏰ {time}{label}",                    "zh": "⏰ {time}{label}"},
    "timer_card":       {"en": "⏱ {n} min{label}",                  "zh": "⏱ {n} 分钟{label}"},
    "tool_error":       {"en": "error: {error}",                    "zh": "出错了：{error}"},
    "tool_unknown":     {"en": "unknown tool {name}",               "zh": "未知工具 {name}"},
    "mock_reply":       {"en": "(mock mode) I heard you: “{text}”. Add an OpenRouter key in .env and I'll answer "
                               "for real. Try “todo: buy milk” or “event: dentist” to see tool calling.",
                         "zh": "（mock 模式）收到：“{text}”。在 .env 里填上 OpenRouter key，我就能真正回答你了。"
                               "试试“待办：买牛奶”或者“日程：看牙”，看看工具调用。"},
    "mock_done":        {"en": "Done — {message}.",                 "zh": "好了——{message}。"},
    "mock_image":       {"en": "(mock mode) I got your photo, but I can't read pictures without a real model. "
                               "Add an OpenRouter key and pick a model that can see images (Claude Haiku / Sonnet).",
                         "zh": "（mock 模式）收到图片了，但没有真模型我看不了图。填上 OpenRouter key，"
                               "再选一个能看图的模型（Claude Haiku / Sonnet）。"},
    "photo_note":       {"en": "(sent a photo)", "zh": "（发了一张图片）"},
    # reminders & check-ins (Homebase's own notifications)
    "rem_event":        {"en": "📅 {title} — {time}", "zh": "📅 {title} — {time}"},
    "rem_event_in":     {"en": "📅 {title} in {n} min ({time})", "zh": "📅 {n} 分钟后：{title}（{time}）"},
    "rem_todo":         {"en": "☐ {title} — due {time}", "zh": "☐ {title} — {time} 截止"},
    "call_hello":       {"en": "Hey, I'm here.", "zh": "嗯，我在。"},
    "call_note":        {"en": "📞 Call with {name} · {time}", "zh": "📞 和 {name} 通话 · {time}"},
    "push_test":        {"en": "Notifications work 🎉", "zh": "通知可以用了 🎉"},
    "mock_checkin_morning": {"en": "(mock) Good morning! {agenda}", "zh": "（mock）早～{agenda}"},
    "mock_checkin_evening": {"en": "(mock) Quick heads-up for tomorrow: {agenda}", "zh": "（mock）提醒一下明天：{agenda}"},
    "mock_checkin_after":   {"en": "(mock) How did {title} go?", "zh": "（mock）{title}怎么样？"},
    "mock_checkin_idle":    {"en": "(mock) Haven't heard from you in a while — how's it going?",
                             "zh": "（mock）好久没聊了，最近怎么样？"},
    "agenda_n":         {"en": "{e} events and {t} todos today.", "zh": "今天有 {e} 个日程、{t} 个待办。"},
    "agenda_free":      {"en": "Nothing on the calendar today.", "zh": "今天没有安排。"},
}

WEEKDAYS_ZH = "一二三四五六日"


def lang() -> str:
    v = config.get("language")
    return v if v in LANGUAGES else DEFAULT_LANGUAGE


def t(key: str, **kw) -> str:
    row = STRINGS[key]
    return row.get(lang(), row[DEFAULT_LANGUAGE]).format(**kw)


def when(dt: datetime, all_day: bool = False) -> str:
    """A human date/time in the UI language: 'Fri Nov 27, 3:00 PM' / '11月27日 周五 下午3:00'."""
    if lang() == "zh":
        day = f"{dt.month}月{dt.day}日 周{WEEKDAYS_ZH[dt.weekday()]}"
        if all_day:
            return day
        ampm = "上午" if dt.hour < 12 else "下午"
        return f"{day} {ampm}{dt.hour % 12 or 12}:{dt:%M}"
    day = f"{dt:%a %b} {dt.day}"
    return day if all_day else f"{day}, {dt.hour % 12 or 12}:{dt:%M} {'AM' if dt.hour < 12 else 'PM'}"


def clock(dt: datetime) -> str:
    """Just the time: '3:00 PM' / '下午3:00'."""
    if lang() == "zh":
        return f"{'上午' if dt.hour < 12 else '下午'}{dt.hour % 12 or 12}:{dt:%M}"
    return f"{dt.hour % 12 or 12}:{dt:%M} {'AM' if dt.hour < 12 else 'PM'}"


# ---- time zones ----------------------------------------------------------------------------
# (IANA id, English place, Chinese place). The abbreviation is read from the tz database for *today*,
# so it switches by itself between EST/EDT, PST/PDT, GMT/BST ...
TIMEZONES: list[tuple[str, str, str]] = [
    ("America/New_York", "Eastern (New York)", "美东（纽约）"),
    ("America/Chicago", "Central (Chicago)", "美中（芝加哥）"),
    ("America/Denver", "Mountain (Denver)", "山地（丹佛）"),
    ("America/Phoenix", "Arizona (Phoenix)", "亚利桑那（凤凰城）"),
    ("America/Los_Angeles", "Pacific (Los Angeles)", "美西（洛杉矶）"),
    ("America/Anchorage", "Alaska (Anchorage)", "阿拉斯加"),
    ("Pacific/Honolulu", "Hawaii (Honolulu)", "夏威夷"),
    ("America/Mexico_City", "Mexico City", "墨西哥城"),
    ("America/Sao_Paulo", "São Paulo", "圣保罗"),
    ("Europe/London", "London", "伦敦"),
    ("Europe/Madrid", "Madrid / Paris / Berlin", "马德里 / 巴黎 / 柏林"),
    ("Asia/Kolkata", "India (Kolkata)", "印度"),
    ("Asia/Shanghai", "China (Beijing / Shanghai)", "中国（北京 / 上海）"),
    ("Asia/Hong_Kong", "Hong Kong", "香港"),
    ("Asia/Taipei", "Taipei", "台北"),
    ("Asia/Seoul", "Seoul", "首尔"),
    ("Asia/Tokyo", "Tokyo", "东京"),
    ("Australia/Sydney", "Sydney", "悉尼"),
]


def _abbr(tz: str, at: datetime | None = None) -> tuple[str, str]:
    d = (at or datetime.now()).astimezone(ZoneInfo(tz))
    off = d.strftime("%z")
    utc = f"UTC{off[0]}{int(off[1:3])}" + (f":{off[3:]}" if off[3:] != "00" else "")
    name = d.tzname() or utc
    return (utc if name[0] in "+-" else name), utc


def timezone_options(at: datetime | None = None) -> list[dict]:
    out = []
    for tz, en, zh in TIMEZONES:
        abbr, utc = _abbr(tz, at)
        out.append({"id": tz, "abbr": abbr, "utc": utc, "label_en": f"{abbr} — {en}", "label_zh": f"{abbr} — {zh}"})
    return out


def valid_timezone(tz: str) -> bool:
    try:
        ZoneInfo(tz)
        return True
    except Exception:  # noqa: BLE001
        return False
