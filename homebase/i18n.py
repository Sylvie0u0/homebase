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
    "wx_rain":   {"en": "☔ Rain likely from about {time} ({p}%). Take an umbrella — today {lo}–{hi}{deg}.",
                  "zh": "☔ 今天{time}左右可能下雨（{p}%），出门带伞。今天 {lo}–{hi}{deg}。"},
    "wx_snow":   {"en": "🌨 Snow likely from about {time} ({p}%). Wear warm boots — today {lo}–{hi}{deg}.",
                  "zh": "🌨 今天{time}左右可能下雪（{p}%），穿暖和防滑的鞋。今天 {lo}–{hi}{deg}。"},
    "wx_storm":  {"en": "⛈ Thunderstorms likely from about {time} ({p}%). Maybe stay in then — today {lo}–{hi}{deg}.",
                  "zh": "⛈ 今天{time}左右可能有雷雨（{p}%），那会儿尽量别在外面。今天 {lo}–{hi}{deg}。"},
    "brief_head": {"en": "{e} Good morning! {place} today: {w}, {lo}–{hi}{deg} (feels as low as {feel}°).",
                   "zh": "{e} 早上好！今天{place}{w}，{lo}–{hi}{deg}（体感最低 {feel}°）。"},
    "brief_wet":  {"en": "{kind} likely around {time} ({p}%).", "zh": "{time}左右可能{kind}（{p}%）。"},
    "kind_rain":  {"en": "Rain", "zh": "下雨"}, "kind_snow": {"en": "Snow", "zh": "下雪"},
    "kind_storm": {"en": "Thunderstorms", "zh": "有雷雨"},
    "wear_arctic":   {"en": "Wear: your warmest down coat, hat, gloves and a scarf.", "zh": "穿：最厚的羽绒服，帽子、手套、围巾都戴上。"},
    "wear_freezing": {"en": "Wear: a down or padded coat, plus gloves and a scarf.", "zh": "穿：羽绒服或棉服，戴手套和围巾。"},
    "wear_cold":     {"en": "Wear: a warm coat over a sweater.", "zh": "穿：厚外套或大衣，里面一件毛衣。"},
    "wear_cool":     {"en": "Wear: a light jacket and long sleeves.", "zh": "穿：长袖加一件薄外套或夹克。"},
    "wear_mild":     {"en": "Wear: long sleeves, maybe a thin layer.", "zh": "穿：长袖，或者带件薄外套。"},
    "wear_warm":     {"en": "Wear: a T-shirt is enough.", "zh": "穿：短袖就够了。"},
    "wear_hot":      {"en": "Wear: something light; sunscreen and water.", "zh": "穿：短袖短裤，记得防晒、多喝水。"},
    "wear_rain":     {"en": "Take an umbrella.", "zh": "带伞。"},
    "wear_snow":     {"en": "Shoes with grip — it may be slippery.", "zh": "穿防滑的鞋，路上可能滑。"},
    "wear_storm":    {"en": "Umbrella, and stay inside when it hits.", "zh": "带伞，打雷的时候别在外面。"},
    "wear_maybe_rain": {"en": "Maybe pack an umbrella ({p}%).", "zh": "可能下雨（{p}%），包里放把伞。"},
    "wear_sun":      {"en": "Hot this afternoon — sunscreen and water.", "zh": "下午很热，防晒、多喝水。"},
    "wear_wind":     {"en": "It's windy — something windproof helps.", "zh": "风大，穿件防风的。"},
    "wear_layers":   {"en": "Big swing today — layers you can take off.", "zh": "温差大，穿能脱的几层。"},
    "screen_looked":      {"en": "👀 {name} looked at your screen", "zh": "👀 {name} 看了一眼你的电脑屏幕"},
    "screen_off":         {"en": "Looking at the screen is switched off (Settings → You & Homi)",
                           "zh": "「看电脑屏幕」关着（设置 → 你和 Homi）"},
    "screen_unavailable": {"en": "Can't see the screen here — this only works when Homebase runs on a Mac. Ask for a screenshot.",
                           "zh": "这台电脑截不了屏（只有 Homebase 跑在 Mac 上才行），可以发张截图过来"},
    "screen_failed":      {"en": "Couldn't take a screenshot: {e}", "zh": "没截到屏：{e}"},
    "ring_title":     {"en": "📞 {name} is calling", "zh": "📞 {name} 来电"},
    "ring_body":      {"en": "Tap to answer", "zh": "点一下接听"},
    "call_missed":    {"en": "📞 Missed call from {name}", "zh": "📞 {name} 的未接来电"},
    "call_declined":  {"en": "📞 You declined {name}'s call", "zh": "📞 你挂了 {name} 的电话"},
    "voicemail_push": {"en": "🎙 {name} left you a voice message", "zh": "🎙 {name} 给你留了一条语音"},
    "mock_call_open": {"en": "Hey, it's me. (mock mode) I'd say why I called if a real model were connected.",
                       "zh": "喂，是我。（模拟模式）连上真模型我就会说为什么打给你。"},
    "wx_cold":   {"en": "🥶 Very cold today: {lo}–{hi}{deg}. Dress warm.", "zh": "🥶 今天很冷：{lo}–{hi}{deg}，穿厚点。"},
    "wx_hot":    {"en": "🥵 Hot today: up to {hi}{deg}. Drink water and find some shade.",
                  "zh": "🥵 今天很热，最高 {hi}{deg}，多喝水，少晒太阳。"},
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
