"""HTTP layer: JSON API + Server-Sent Events for chat + the static web app.

Run:  uvicorn homebase.main:app --port 8001
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import secrets
from datetime import datetime, timedelta, timezone

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import __version__, alarms, call, chat, config, db, embed, i18n, llm, memory, pantry, proactive, push, qr, schedule, stats, \
    stt, summarizer, tts
from .calendars import apple, google

BACKGROUND = os.getenv("HOMEBASE_NO_BACKGROUND") != "1"
_apple_kick = asyncio.Event()


def _err(msg: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": msg}, status_code=status)


async def _json(request: Request) -> dict:
    try:
        data = await request.json()
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, ValueError):
        return {}


def _changed() -> None:
    """Schedule changed → push to Apple Calendar soon."""
    _apple_kick.set()


# ---- pages & state ---------------------------------------------------------------------
NO_CACHE = {"Cache-Control": "no-cache"}   # always check with the server, so an update shows up at once


async def index(request: Request):
    # Stamp the version onto script/style URLs: after an update the browser sees new URLs
    # and can't keep using old cached files.
    html = (config.WEB_DIR / "index.html").read_text(encoding="utf-8")
    for name in ("style.css", "i18n.js", "app.js"):
        html = html.replace(f"/static/{name}", f"/static/{name}?v={__version__}")
    return HTMLResponse(html, headers=NO_CACHE)


class Static(StaticFiles):
    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        resp.headers.update(NO_CACHE)
        return resp


async def state(request: Request):
    return JSONResponse({
        "version": __version__,
        "mock": config.MOCK_LLM,
        "assistant_name": config.get("assistant_name"),
        "settings": _public_settings(),       # passwords and keys are masked
        "model_presets": config.MODEL_PRESETS,
        "languages": i18n.LANGUAGES,
        "timezones": i18n.timezone_options(),
        "pending_memories": memory.pending_count(),
        "embedder": embed.status(),
        "calendars": {"google": {"configured": google.configured(), "status": google.STATE["status"]},
                      "apple": {"configured": apple.configured(), "status": apple.STATE["status"]}},
        "push": {"available": push.available(), "devices": push.count(), "last": push.STATE["last"]},
    })


# ---- chat ------------------------------------------------------------------------------
async def messages(request: Request):
    before, after = request.query_params.get("before"), request.query_params.get("after")
    limit = min(int(request.query_params.get("limit", 60)), 200)
    sql = "SELECT * FROM messages"
    params: tuple = ()
    if before:
        sql += " WHERE id < ?"
        params = (int(before),)
    elif after:                                   # polling for check-ins / reminders that arrived meanwhile
        sql += " WHERE id > ?"
        params = (int(after),)
    rows = db.query(sql + " ORDER BY id DESC LIMIT ?", (*params, limit))[::-1]
    for r in rows:
        r["tool_data"] = json.loads(r["tool_data"]) if r["tool_data"] else None
    return JSONResponse({"messages": rows})


async def post_chat(request: Request):
    body = await _json(request)
    text, image = str(body.get("text", "")), body.get("image") or None
    if not text.strip() and not image:
        return _err("empty message")
    if image and (not isinstance(image, str) or len(image) > chat.MAX_IMAGE_BYTES * 4 // 3 + 100):
        return _err("image too large")

    async def events():
        try:
            async for ev in chat.turn(text, image):
                if ev["type"] == "tool":
                    _changed()
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
        except Exception as e:  # noqa: BLE001 — never leave the client hanging
            yield f"data: {json.dumps({'type': 'error', 'kind': 'server', 'message': str(e)})}\n\n"
        if BACKGROUND and summarizer.should_run():
            asyncio.create_task(_safe(summarizer.run()))

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---- memory ----------------------------------------------------------------------------
async def get_memory(request: Request):
    return JSONResponse({"memories": memory.all_memories(), "pending": memory.pending(), "stats": memory.stats()})


async def add_memory(request: Request):
    d = await _json(request)
    try:
        return JSONResponse(memory.add(d.get("content", ""), d.get("kind", "recall"), d.get("category", "other")))
    except ValueError as e:
        return _err(str(e))


async def edit_memory(request: Request):
    mid = int(request.path_params["mid"])
    if request.method == "DELETE":
        memory.delete(mid)
        return JSONResponse({"ok": True})
    d = await _json(request)
    m = memory.update(mid, content=d.get("content"), kind=d.get("kind"), category=d.get("category"))
    return JSONResponse(m) if m else _err("not found", 404)


async def review_candidate(request: Request):
    d = await _json(request)
    cid = int(request.path_params["cid"])
    if not db.one("SELECT id FROM memory_candidates WHERE id = ? AND status = 'pending'", (cid,)):
        return _err("not found", 404)
    result = memory.resolve(cid, bool(d.get("accept")), d.get("edits"))
    return JSONResponse({"ok": True, "memory": result})


async def run_summarizer(request: Request):
    return JSONResponse(await summarizer.run(force=True))


# ---- schedule --------------------------------------------------------------------------
async def get_schedule(request: Request):
    days = min(int(request.query_params.get("days", 14)), 62)
    start_s = request.query_params.get("start")
    start = schedule.parse_dt(start_s)[0] if start_s else schedule.now().replace(hour=0, minute=0, second=0,
                                                                                   microsecond=0)
    end = start + timedelta(days=days)
    return JSONResponse({
        "events": schedule.occurrences(start, end),
        "todos": schedule.open_todos(), "done_today": schedule.recent_done(),
        "range_todos": schedule.todos_due_between(start, end),
        "now": schedule.now().isoformat(timespec="minutes"),
    })


async def add_event(request: Request):
    d = await _json(request)
    try:
        ev = schedule.add_event(d.get("title", ""), d.get("start", ""), d.get("end") or None,
                                d.get("all_day"), d.get("rrule") or None)
    except ValueError as e:
        return _err(str(e))
    _changed()
    return JSONResponse(ev)


async def edit_event(request: Request):
    eid = int(request.path_params["eid"])
    try:
        if request.method == "DELETE":
            schedule.delete_event(eid)
            result = {"ok": True}
        else:
            d = await _json(request)
            result = schedule.update_event(eid, d.get("title"), d.get("start"), d.get("end"),
                                           d["rrule"] or "" if "rrule" in d else None)
    except ValueError as e:
        return _err(str(e))
    _changed()
    return JSONResponse(result)


async def add_todo(request: Request):
    d = await _json(request)
    try:
        t = schedule.add_todo(d.get("title", ""), d.get("due") or None)
    except ValueError as e:
        return _err(str(e))
    _changed()
    return JSONResponse(t)


async def edit_todo(request: Request):
    tid = int(request.path_params["tid"])
    if not schedule.get_todo(tid):
        return _err("not found", 404)
    if request.method == "DELETE":
        schedule.delete_todo(tid)
        _changed()
        return JSONResponse({"ok": True})
    d = await _json(request)
    if "done" in d:
        schedule.set_todo_done(tid, bool(d["done"]))
    try:
        schedule.update_todo(tid, d.get("title"), d["due"] or "" if "due" in d else None)
    except ValueError as e:
        return _err(str(e))
    _changed()
    return JSONResponse(schedule.get_todo(tid))


async def sync_calendars(request: Request):
    out = {}
    for name, mod in (("google", google), ("apple", apple)):
        try:
            out[name] = await mod.sync_once()
        except Exception as e:  # noqa: BLE001
            mod.STATE["status"] = f"error: {e}"
            out[name] = f"error: {e}"
    return JSONResponse(out)


# ---- settings & usage --------------------------------------------------------------------
MASK = "••••••••"


def _public_settings() -> dict:
    out = {k: config.get(k) for k in config.DEFAULTS}
    for k in config.SECRET_KEYS:          # the browser only learns whether a password is saved
        out[k] = MASK if out[k] else ""
    return out


async def settings(request: Request):
    if request.method == "PUT":
        d = await _json(request)
        for k in config.SECRET_KEYS:
            if d.get(k) == MASK:              # unchanged field sent back as-is
                d.pop(k)
        cal_changed = {k for k in ("google_ics_urls", "icloud_user", "icloud_app_password")
                       if k in d and str(d[k]).strip() != config.get(k)}
        if "timezone" in d and not i18n.valid_timezone(str(d["timezone"])):
            return _err("unknown timezone")
        if "language" in d and d["language"] not in i18n.LANGUAGES:
            return _err("unsupported language")
        if "reasoning" in d and d["reasoning"] not in llm.REASONING_LEVELS:
            return _err("unknown reasoning level")
        for k in ("quiet_start", "quiet_end"):
            if k in d and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(d[k]).strip()):
                return _err("time must look like 23:00")
        if "proactive_max" in d and not (str(d["proactive_max"]).isdigit() and 1 <= int(d["proactive_max"]) <= 10):
            return _err("check-ins per day: 1–10")
        if "tts_provider" in d and d["tts_provider"] not in ("browser", "elevenlabs"):
            return _err("voice: browser or elevenlabs")
        for k, lo, hi in (("tts_stability", 0, 1), ("tts_similarity", 0, 1), ("call_silence", 0.5, 4)):
            if k in d:
                try:
                    if not lo <= float(d[k]) <= hi:
                        raise ValueError
                except (TypeError, ValueError):
                    return _err(f"{k}: a number from {lo} to {hi}")
        if "accent" in d and not (d["accent"] in config.ACCENT_PRESETS
                                  or re.fullmatch(r"#[0-9a-fA-F]{6}", str(d["accent"]))):
            return _err("colour: a preset or #rrggbb")
        for k in ("alarm_shortcut", "timer_shortcut"):
            if k in d and not (0 < len(str(d[k]).strip()) <= 40):
                return _err("shortcut name: 1–40 characters")
        for k in ("proactive", "reminders"):
            if k in d:
                d[k] = "1" if str(d[k]) in ("1", "true", "True", "on") else "0"
        for k, v in d.items():
            if k in config.DEFAULTS:
                db.set_setting(k, str(v).strip())
        if cal_changed & {"icloud_user", "icloud_app_password"}:
            db.set_kv("icloud_calendar_url", None)        # different account → find its calendar again
            apple.STATE["status"] = "not synced yet"
            _changed()
        if "google_ics_urls" in cal_changed and BACKGROUND:
            asyncio.create_task(_safe(google.sync_once()))
    return JSONResponse(_public_settings())


# ---- Tools: the fridge and alarms / timers ---------------------------------------------------------
def _fridge() -> dict:
    return {"items": pantry.items(), "shopping": pantry.shopping(), "presets": pantry.presets(), "cats": list(pantry.CATS)}


def _num(v):
    if v is None or v == "":
        return None
    return float(v)


async def fridge(request: Request):
    if request.method == "POST":
        d = await _json(request)
        try:
            pantry.change(str(d.get("name") or ""), qty=_num(d.get("qty")), delta=_num(d.get("delta")),
                          unit=d.get("unit"), cat=d.get("cat"))
        except (ValueError, TypeError) as e:
            return _err(str(e))
    return JSONResponse(_fridge())


async def fridge_item(request: Request):
    pantry.delete(int(request.path_params["pid"]))
    return JSONResponse(_fridge())


async def shop_add(request: Request):
    d = await _json(request)
    try:
        pantry.shop_add(str(d.get("name") or ""), _num(d.get("qty")), str(d.get("unit") or ""))
    except (ValueError, TypeError) as e:
        return _err(str(e))
    return JSONResponse(_fridge())


async def shop_item(request: Request):
    sid = int(request.path_params["sid"])
    if not pantry.shop_get(sid):
        return _err("not found", 404)
    action = (await _json(request)).get("action")
    if action in ("done", "undo"):
        pantry.shop_done(sid, action == "done")
    elif action == "delete":
        pantry.shop_delete(sid)
    else:
        return _err("action: done, undo or delete")
    return JSONResponse(_fridge())


async def shop_todo(request: Request):
    t = pantry.shop_to_todo()
    if not t:
        return _err("the shopping list is empty")
    _changed()
    return JSONResponse({"todo": t, **_fridge()})


async def alarm_list(request: Request):
    if request.method == "POST":
        d = await _json(request)
        try:
            a = alarms.add(str(d.get("kind") or "alarm"), at=d.get("at"), minutes=d.get("minutes"), label=d.get("label") or "")
        except (ValueError, TypeError) as e:
            return _err(str(e))
        return JSONResponse({"alarm": a, "alarms": alarms.recent(72)})
    return JSONResponse({"alarms": alarms.recent(72)})


async def alarm_item(request: Request):
    aid = int(request.path_params["aid"])
    if not alarms.get(aid):
        return _err("not found", 404)
    if request.method == "DELETE":
        alarms.delete(aid)
        return JSONResponse({"alarms": alarms.recent(72)})
    return JSONResponse({"alarm": alarms.mark_set(aid), "alarms": alarms.recent(72)})


# ---- subscribe from iPhone / Mac Calendar: a secret .ics link ---------------------------------
def _feed_token(rotate: bool = False) -> str:
    tok = db.get_kv("feed_token")
    if rotate or not tok:
        tok = secrets.token_urlsafe(16)
        db.set_kv("feed_token", tok)
    return tok


async def subscribe_info(request: Request):
    tok = _feed_token(rotate=request.method == "POST")
    # The page tells us the address it was opened with: behind `tailscale serve` the server itself only
    # sees 127.0.0.1, which the phone can't reach.
    q = request.query_params
    host = q.get("host") if re.fullmatch(r"[\w.\-]+(:\d+)?", q.get("host", "")) else None
    host = host or request.headers.get("x-forwarded-host") or request.headers.get("host") \
        or f"localhost:{request.url.port or 8001}"
    scheme = ("https" if q.get("https") == "1" else "http") if host == q.get("host") \
        else request.headers.get("x-forwarded-proto") or request.url.scheme
    https = f"{scheme}://{host}/cal/{tok}.ics"
    # Always webcal:// — iPhone rejects "webcals://" as an invalid address. The calendar app works out
    # http vs https by itself (iCloud's own public calendars are webcal:// links to HTTPS servers).
    webcal = f"webcal://{host}/cal/{tok}.ics"
    return JSONResponse({"webcal": webcal, "url": https, "qr_svg": qr.svg(webcal, scale=5)})


async def calendar_feed(request: Request):
    tok = db.get_kv("feed_token")
    if not tok or not secrets.compare_digest(request.path_params["token"], tok):
        return _err("not found", 404)
    return Response(apple.feed(), media_type="text/calendar; charset=utf-8",
                    headers={"Cache-Control": "no-cache", "Content-Disposition": 'inline; filename="homebase.ics"'})


# ---- notifications (Web Push) -----------------------------------------------------------------
async def push_info(request: Request):
    return JSONResponse({"available": push.available(), "public_key": push.public_key(),
                         "devices": push.count(), "last": push.STATE["last"]})


async def push_subscribe(request: Request):
    d = await _json(request)
    try:
        if request.url.path.endswith("/unsubscribe"):
            push.unsubscribe(d.get("endpoint", ""))
        else:
            push.subscribe(d)
    except ValueError as e:
        return _err(str(e))
    return JSONResponse({"devices": push.count()})


async def push_test(request: Request):
    if not push.available():
        return _err("pywebpush is not installed — run: pip install -r requirements.txt")
    n = await push.send(config.get("assistant_name"), i18n.t("push_test"), tag="test")
    return JSONResponse({"sent": n, "last": push.STATE["last"]})


async def service_worker(request: Request):
    # Served from the root so it may control the whole app (a worker's scope is its own folder).
    return Response((config.WEB_DIR / "sw.js").read_text(encoding="utf-8"), media_type="text/javascript",
                    headers=NO_CACHE)


async def manifest(request: Request):
    return JSONResponse({
        "name": "Homebase", "short_name": config.get("assistant_name") or "Homebase", "start_url": "/",
        "display": "standalone", "background_color": "#f6f3ee", "theme_color": "#f6f3ee",
        "icons": [{"src": f"/static/icon-{n}.png", "sizes": f"{n}x{n}", "type": "image/png"} for n in (192, 512)],
    }, media_type="application/manifest+json")


# ---- voice calls ---------------------------------------------------------------------------
MAX_WAV = 3 * 1024 * 1024        # ~90 s of 16 kHz mono — the phone sends at most 25 s


def _sse(gen):
    async def events():
        try:
            async for ev in gen:
                if ev["type"] == "tool":
                    _changed()
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
        except Exception as e:  # noqa: BLE001
            yield f"data: {json.dumps({'type': 'error', 'kind': 'server', 'message': str(e)})}\n\n"
        if BACKGROUND and summarizer.should_run():
            asyncio.create_task(_safe(summarizer.run()))
    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


async def call_status(request: Request):
    return JSONResponse({"stt": stt.backend(), "stt_model": stt.model_name() if stt.backend() else None,
                         "tts": "elevenlabs" if tts.enabled() else "browser", "tts_month_chars": tts.month_chars(),
                         "active": call.active(), "silence": float(config.get("call_silence"))})


async def call_start(request: Request):
    return JSONResponse(call.start() | {"stt": stt.backend(), "tts": "elevenlabs" if tts.enabled() else "browser"})


async def call_hear(request: Request):
    """The phone's recording of one thing the user said → text → the spoken reply."""
    cid = int(request.path_params["cid"])
    data = await request.body()
    if len(data) > MAX_WAV:
        return _err("recording too long")
    if not stt.backend():
        return _err("speech recognition isn't installed — pip install -r requirements-voice.txt")
    try:
        text = await asyncio.to_thread(stt.transcribe, data)
    except (ValueError, EOFError) as e:
        return _err(f"bad recording: {e}")
    if not text:
        return JSONResponse({"type": "heard", "text": ""})          # silence or noise: keep listening
    return _sse(call.turn(cid, text))


async def call_say(request: Request):
    """Typed text, or text from the browser's own speech recognition."""
    cid = int(request.path_params["cid"])
    text = str((await _json(request)).get("text", "")).strip()
    if not text:
        return _err("empty")
    return _sse(call.turn(cid, text))


async def call_audio(request: Request):
    try:
        data = await call.audio(int(request.path_params["cid"]), int(request.path_params["seq"]))
    except KeyError:
        return _err("no such sentence", 404)
    except tts.TTSError as e:
        return _err(str(e), 502)
    return Response(data, media_type="audio/mpeg", headers={"Cache-Control": "private, max-age=3600"})


async def call_hush(request: Request):
    d = await _json(request)
    call.hush(int(request.path_params["cid"]), int(d.get("heard", -1)))
    return JSONResponse({"ok": True})


async def call_end(request: Request):
    row = call.end(int(request.path_params["cid"]))
    return JSONResponse(row or {"ok": False})


async def tts_test(request: Request):
    try:
        data = await tts.synth(i18n.t("call_hello"))
    except tts.TTSError as e:
        return _err(str(e), 502)
    return Response(data, media_type="audio/mpeg")


async def get_stats(request: Request):
    days = min(max(int(request.query_params.get("days", 30)), 1), 365)
    return JSONResponse(stats.compute(days))


async def usage(request: Request):
    since = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat(timespec="seconds")
    rows = db.query(
        "SELECT purpose, model, COUNT(*) AS calls, SUM(prompt_tokens) AS prompt_tokens, "
        "SUM(cached_tokens) AS cached_tokens, SUM(completion_tokens) AS completion_tokens, "
        "SUM(reasoning_tokens) AS reasoning_tokens, "
        "ROUND(SUM(cost_usd), 4) AS cost_usd, CAST(AVG(latency_ms) AS INT) AS avg_latency_ms "
        "FROM usage_log WHERE created_at >= ? GROUP BY purpose, model ORDER BY cost_usd DESC", (since,))
    return JSONResponse({"last_7_days": rows})


# ---- background jobs -----------------------------------------------------------------------
async def _safe(coro):
    try:
        return await coro
    except Exception as e:  # noqa: BLE001
        print(f"[background] {type(e).__name__}: {e}")


async def _google_loop():
    while True:
        try:
            await google.sync_once()
        except Exception as e:  # noqa: BLE001
            google.STATE["status"] = f"error: {e}"
        await asyncio.sleep(15 * 60)


async def _apple_loop():
    while True:
        try:
            await apple.sync_once()
        except Exception as e:  # noqa: BLE001
            apple.STATE["status"] = f"error: {e}"
        _apple_kick.clear()
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(_apple_kick.wait(), timeout=120)


async def _proactive_loop():
    while True:
        await asyncio.sleep(60 - datetime.now().second + 1)     # just after each full minute
        await _safe(proactive.tick())


async def _summarizer_loop():
    while True:
        await asyncio.sleep(5 * 60)
        if summarizer.should_run():
            await _safe(summarizer.run())


@contextlib.asynccontextmanager
async def lifespan(app):
    if db._conn is None:   # tests open their own temporary database first
        db.init()
    call.close_stale()
    tasks = []
    if BACKGROUND:
        # Load the embedding model in a thread (the first run downloads it) without blocking startup.
        tasks = [asyncio.create_task(asyncio.to_thread(embed.embedder))]
        tasks += [asyncio.create_task(f()) for f in (_google_loop, _apple_loop, _summarizer_loop, _proactive_loop)]
    yield
    for t in tasks:
        t.cancel()


routes = [
    Route("/", index),
    Route("/api/state", state),
    Route("/api/messages", messages),
    Route("/api/chat", post_chat, methods=["POST"]),
    Route("/api/memory", get_memory),
    Route("/api/memory", add_memory, methods=["POST"]),
    Route("/api/memory/{mid:int}", edit_memory, methods=["PUT", "DELETE"]),
    Route("/api/memory/candidates/{cid:int}", review_candidate, methods=["POST"]),
    Route("/api/memory/summarize", run_summarizer, methods=["POST"]),
    Route("/api/schedule", get_schedule),
    Route("/api/events", add_event, methods=["POST"]),
    Route("/api/events/{eid:int}", edit_event, methods=["PUT", "DELETE"]),
    Route("/api/todos", add_todo, methods=["POST"]),
    Route("/api/todos/{tid:int}", edit_todo, methods=["PUT", "DELETE"]),
    Route("/api/fridge", fridge, methods=["GET", "POST"]),
    Route("/api/fridge/{pid:int}", fridge_item, methods=["DELETE"]),
    Route("/api/fridge/shop", shop_add, methods=["POST"]),
    Route("/api/fridge/shop/todo", shop_todo, methods=["POST"]),
    Route("/api/fridge/shop/{sid:int}", shop_item, methods=["POST"]),
    Route("/api/alarms", alarm_list, methods=["GET", "POST"]),
    Route("/api/alarms/{aid:int}", alarm_item, methods=["POST", "DELETE"]),
    Route("/api/calendars/sync", sync_calendars, methods=["POST"]),
    Route("/api/settings", settings, methods=["GET", "PUT"]),
    Route("/api/calendar/subscribe", subscribe_info, methods=["GET", "POST"]),
    Route("/cal/{token}.ics", calendar_feed),
    Route("/api/usage", usage),
    Route("/api/stats", get_stats),
    Route("/api/call", call_status),
    Route("/api/call/start", call_start, methods=["POST"]),
    Route("/api/call/{cid:int}/hear", call_hear, methods=["POST"]),
    Route("/api/call/{cid:int}/say", call_say, methods=["POST"]),
    Route("/api/call/{cid:int}/audio/{seq:int}", call_audio),
    Route("/api/call/{cid:int}/hush", call_hush, methods=["POST"]),
    Route("/api/call/{cid:int}/end", call_end, methods=["POST"]),
    Route("/api/tts/test", tts_test, methods=["POST"]),
    Route("/api/push", push_info),
    Route("/api/push/subscribe", push_subscribe, methods=["POST"]),
    Route("/api/push/unsubscribe", push_subscribe, methods=["POST"]),
    Route("/api/push/test", push_test, methods=["POST"]),
    Route("/sw.js", service_worker),
    Route("/manifest.webmanifest", manifest),
    Mount("/static", Static(directory=config.WEB_DIR), name="static"),
    Mount("/uploads", StaticFiles(directory=config.DATA_DIR / "uploads", check_dir=False), name="uploads"),
]

app = Starlette(routes=routes, lifespan=lifespan)
