"""Weather: what it's like outside, so Homi can say "take an umbrella" before you leave.

Source: Open-Meteo (https://open-meteo.com) — free, no API key, no account. Data under CC BY 4.0.
The user picks a place once (Tools → Weather); we keep its name and coordinates in settings.

  * `refresh()`      — fetches the forecast at most every 30 minutes (called by the minute loop and
                       by the Tools page). Kept in memory only; after a restart it's fetched again.
  * `context_line()` — one line for the chat model ("now 28°F, light snow; today 24–31°F, 80% snow from 3 PM").
  * `morning_alert()`— free, no model call: once a day, in the first hours after quiet time, a short phone
                       notification *only if the day is worth a warning* (rain/snow likely, very cold, very hot).
  * `daily_brief()`  — free too: if the user turned on the daily weather, every morning instead — today's
                       weather and what to wear (simple rules on the feels-like temperature, rain, snow, wind).
"""
from __future__ import annotations

import time
from datetime import datetime

from . import config, db, i18n

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
MAX_AGE = 30 * 60                 # seconds a forecast stays fresh
WET_PROB = 60                     # % chance that's worth an umbrella
COLD = {"c": -10, "f": 14}        # today's low at or below this → "dress warm"
HOT = {"c": 32, "f": 90}          # today's high at or above this → "drink water"

_CACHE: dict = {"at": 0.0, "key": None, "data": None, "error": None}

# WMO weather codes → (emoji, English words for the model). The web app has its own en/zh labels.
CODES = {0: ("☀️", "clear"), 1: ("🌤", "mostly clear"), 2: ("⛅", "partly cloudy"), 3: ("☁️", "cloudy"),
         45: ("🌫", "fog"), 48: ("🌫", "freezing fog"),
         51: ("🌦", "light drizzle"), 53: ("🌦", "drizzle"), 55: ("🌧", "heavy drizzle"),
         56: ("🌧", "freezing drizzle"), 57: ("🌧", "freezing drizzle"),
         61: ("🌧", "light rain"), 63: ("🌧", "rain"), 65: ("🌧", "heavy rain"),
         66: ("🌧", "freezing rain"), 67: ("🌧", "freezing rain"),
         71: ("🌨", "light snow"), 73: ("🌨", "snow"), 75: ("❄️", "heavy snow"), 77: ("🌨", "snow grains"),
         80: ("🌦", "rain showers"), 81: ("🌧", "rain showers"), 82: ("⛈", "violent rain showers"),
         85: ("🌨", "snow showers"), 86: ("❄️", "heavy snow showers"),
         95: ("⛈", "thunderstorm"), 96: ("⛈", "thunderstorm with hail"), 99: ("⛈", "thunderstorm with hail")}
ZH = {0: "晴", 1: "大致晴", 2: "多云", 3: "阴", 45: "有雾", 48: "有冻雾", 51: "小毛毛雨", 53: "毛毛雨", 55: "大毛毛雨",
      56: "冻毛毛雨", 57: "冻毛毛雨", 61: "小雨", 63: "中雨", 65: "大雨", 66: "冻雨", 67: "冻雨", 71: "小雪", 73: "中雪",
      75: "大雪", 77: "米雪", 80: "阵雨", 81: "阵雨", 82: "大阵雨", 85: "阵雪", 86: "大阵雪", 95: "雷雨", 96: "雷雨伴冰雹",
      99: "雷雨伴冰雹"}
SNOW = {71, 73, 75, 77, 85, 86}
STORM = {95, 96, 99}


def emoji(code) -> str:
    return CODES.get(code, ("🌡", ""))[0]


def words(code) -> str:
    return CODES.get(code, ("", "unknown"))[1]


def kind(code) -> str:
    """What falls from the sky: snow | storm | rain."""
    return "snow" if code in SNOW else "storm" if code in STORM else "rain"


# ---- settings --------------------------------------------------------------------------------
def unit() -> str:
    """c or f. Empty setting = Fahrenheit for English, Celsius for Chinese."""
    u = config.get("weather_unit")
    if u in ("c", "f"):
        return u
    return "c" if i18n.lang() == "zh" else "f"


def place() -> dict | None:
    try:
        lat, lon = float(config.get("weather_lat")), float(config.get("weather_lon"))
    except ValueError:
        return None
    return {"name": config.get("weather_place") or f"{lat:.2f}, {lon:.2f}", "lat": lat, "lon": lon}


def configured() -> bool:
    return place() is not None


def set_place(name: str, lat: float, lon: float) -> None:
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("coordinates out of range")
    db.set_setting("weather_place", name.strip()[:80])
    db.set_setting("weather_lat", f"{lat:.4f}")
    db.set_setting("weather_lon", f"{lon:.4f}")
    _CACHE.update(at=0.0, data=None, error=None)


def clear_place() -> None:
    for k in ("weather_place", "weather_lat", "weather_lon"):
        db.set_setting(k, "")
    _CACHE.update(at=0.0, key=None, data=None, error=None)


# ---- network ---------------------------------------------------------------------------------
async def _get_json(url: str, params: dict) -> dict:
    from .llm import httpx
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.get(url, params=params)
        r.raise_for_status()
        return r.json()


async def search(q: str) -> list[dict]:
    """Place names matching `q` (a city, a town, a zip code)."""
    q = q.strip()
    if len(q) < 2:
        return []
    data = await _get_json(GEOCODE_URL, {"name": q, "count": 6, "language": i18n.lang(), "format": "json"})
    out = []
    for r in data.get("results") or []:
        label = ", ".join(x for x in (r.get("name"), r.get("admin1"), r.get("country_code")) if x)
        out.append({"name": label, "lat": r["latitude"], "lon": r["longitude"]})
    return out


async def refresh(force: bool = False) -> dict | None:
    """The forecast (raw Open-Meteo JSON), fetched again when older than 30 minutes or the place/unit changed."""
    p = place()
    if not p:
        return None
    key = (p["lat"], p["lon"], unit())
    if not force and _CACHE["data"] and _CACHE["key"] == key and time.time() - _CACHE["at"] < MAX_AGE:
        return _CACHE["data"]
    f = unit() == "f"
    try:
        data = await _get_json(FORECAST_URL, {
            "latitude": p["lat"], "longitude": p["lon"], "timezone": "auto", "forecast_days": 2,
            "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
            "hourly": "temperature_2m,precipitation_probability,weather_code",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,"
                     "apparent_temperature_max,apparent_temperature_min,wind_speed_10m_max",
            "temperature_unit": "fahrenheit" if f else "celsius", "wind_speed_unit": "mph" if f else "kmh"})
    except Exception as e:  # noqa: BLE001 — weather is a nice-to-have; never break a chat turn over it
        _CACHE.update(error=str(e) or type(e).__name__, at=time.time() - MAX_AGE + 5 * 60)   # retry in 5 min
        return _CACHE["data"] if _CACHE["key"] == key else None
    _CACHE.update(at=time.time(), key=key, data=data, error=None)
    return data


def cached() -> dict | None:
    p = place()
    if not p or _CACHE["key"] != (p["lat"], p["lon"], unit()):
        return None
    return _CACHE["data"]


def last_error() -> str | None:
    return _CACHE["error"]


# ---- reading the forecast ----------------------------------------------------------------------
def summary(data: dict | None = None) -> dict | None:
    """The parts we use, in a small dict (also what the Tools page shows)."""
    data = data or cached()
    if not data:
        return None
    cur, daily, hourly = data.get("current") or {}, data.get("daily") or {}, data.get("hourly") or {}
    now_s = cur.get("time") or ""

    def day(i):
        try:
            d = {"date": daily["time"][i], "code": daily["weather_code"][i], "hi": round(daily["temperature_2m_max"][i]),
                 "lo": round(daily["temperature_2m_min"][i]), "rain": daily["precipitation_probability_max"][i] or 0}
            for k, src in (("feels_lo", "apparent_temperature_min"), ("feels_hi", "apparent_temperature_max"),
                           ("wind", "wind_speed_10m_max")):
                if daily.get(src) and daily[src][i] is not None:
                    d[k] = round(daily[src][i])
            return d
        except (KeyError, IndexError, TypeError):
            return None

    today = day(0)
    wet = None                                    # the first hour from now (today) that's likely wet
    for t, prob, code in zip(hourly.get("time", []), hourly.get("precipitation_probability", []),
                             hourly.get("weather_code", [])):
        if today and t[:10] == today["date"] and t[:13] >= now_s[:13] and (prob or 0) >= WET_PROB:
            wet = {"time": t, "prob": prob, "kind": kind(code)}
            break
    return {"place": (place() or {}).get("name", ""), "unit": unit(),
            "now": {"temp": round(cur["temperature_2m"]), "feels": round(cur["apparent_temperature"]),
                    "code": cur.get("weather_code"), "wind": round(cur.get("wind_speed_10m") or 0)}
            if "temperature_2m" in cur else None,
            "today": today, "tomorrow": day(1), "wet": wet, "time": now_s}


def _hour(iso_local: str) -> str:
    try:
        return i18n.clock(datetime.fromisoformat(iso_local))
    except ValueError:
        return iso_local[11:16]


def context_line() -> str:
    s = summary()
    if not s or not s["now"]:
        return ""
    deg = "°F" if s["unit"] == "f" else "°C"
    n = s["now"]
    line = f"Weather in {s['place']}: now {n['temp']}{deg} (feels like {n['feels']}{deg}), {words(n['code'])}."
    if s["today"]:
        d = s["today"]
        line += f" Today {d['lo']}–{d['hi']}{deg}, {words(d['code'])}, up to {d['rain']}% chance of rain/snow"
        line += f" — likely {s['wet']['kind']} from about {_hour(s['wet']['time'])}." if s["wet"] else "."
    if s["tomorrow"]:
        d = s["tomorrow"]
        line += f" Tomorrow {d['lo']}–{d['hi']}{deg}, {words(d['code'])}, {d['rain']}%."
    return line + " (Mention the weather only when it matters: going out, plans, clothes, or a big change.)"


def morning_alert() -> str | None:
    """A short heads-up for today, or None if the weather is ordinary."""
    s = summary()
    if not s or not s["today"]:
        return None
    deg = "°F" if s["unit"] == "f" else "°C"
    d, u = s["today"], s["unit"]
    if s["wet"]:
        w = s["wet"]
        return i18n.t(f"wx_{w['kind']}", time=_hour(w["time"]), p=w["prob"], lo=d["lo"], hi=d["hi"], deg=deg)
    if d["lo"] <= COLD[u]:
        return i18n.t("wx_cold", lo=d["lo"], hi=d["hi"], deg=deg)
    if d["hi"] >= HOT[u]:
        return i18n.t("wx_hot", lo=d["lo"], hi=d["hi"], deg=deg)
    return None


# ---- the daily brief: today's weather + what to wear ----------------------------------------------
# By the coldest it will *feel* today, in °C: (upper bound, clothes key)
WEAR = ((-10, "wear_arctic"), (0, "wear_freezing"), (8, "wear_cold"), (15, "wear_cool"), (22, "wear_mild"),
        (28, "wear_warm"), (99, "wear_hot"))
WINDY = {"c": 30, "f": 19}         # km/h or mph
SWING_C = 10                       # a day this much warmer in the afternoon → "bring a layer"


def _c(v: float, u: str) -> float:
    return (v - 32) * 5 / 9 if u == "f" else v


def clothes(s: dict) -> list[str]:
    """Advice lines, most important first."""
    d, u = s["today"], s["unit"]
    feel_lo = d.get("feels_lo", d["lo"])
    feel_hi = d.get("feels_hi", d["hi"])
    out = [i18n.t(next(k for top, k in WEAR if _c(feel_lo, u) <= top))]
    if s.get("wet"):
        out.append(i18n.t({"snow": "wear_snow", "storm": "wear_storm"}.get(s["wet"]["kind"], "wear_rain")))
    elif d["rain"] >= 40:
        out.append(i18n.t("wear_maybe_rain", p=d["rain"]))
    if d.get("wind", 0) >= WINDY[u]:
        out.append(i18n.t("wear_wind"))
    if _c(feel_hi, u) >= 30 and not out[0] == i18n.t("wear_hot"):
        out.append(i18n.t("wear_sun"))
    if _c(feel_hi, u) - _c(feel_lo, u) >= SWING_C:
        out.append(i18n.t("wear_layers"))
    return out


def daily_brief() -> str | None:
    s = summary()
    if not s or not s["today"]:
        return None
    deg = "°F" if s["unit"] == "f" else "°C"
    d = s["today"]
    w = ZH.get(d["code"], "") if i18n.lang() == "zh" else words(d["code"])
    head = i18n.t("brief_head", e=emoji(d["code"]), place=s["place"].split(",")[0], w=w, lo=d["lo"], hi=d["hi"],
                  deg=deg, feel=d.get("feels_lo", d["lo"]))
    parts = [head] + clothes(s)
    if s.get("wet"):
        parts.insert(1, i18n.t("brief_wet", kind=i18n.t("kind_" + s["wet"]["kind"]), time=_hour(s["wet"]["time"]), p=s["wet"]["prob"]))
    return ("" if i18n.lang() == "zh" else " ").join(parts)
