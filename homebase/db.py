"""SQLite storage.

One connection per process, guarded by a lock (the app is small and single-user, so this is
simpler than a pool). Schema changes are applied as numbered migrations tracked with
`PRAGMA user_version`, so an old database upgrades itself on startup.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from . import config

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None
_path: Path | None = None

MIGRATIONS: list[str] = [
    # 1 — initial schema
    """
    CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT);
    CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT);

    CREATE TABLE messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        turn_id TEXT,
        role TEXT NOT NULL,              -- user | assistant | tool
        content TEXT NOT NULL DEFAULT '',
        tool_name TEXT,
        tool_data TEXT,                  -- JSON: arguments + result, for the UI card
        error TEXT,
        created_at TEXT NOT NULL
    );

    CREATE TABLE memories (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        content TEXT NOT NULL,
        kind TEXT NOT NULL DEFAULT 'recall',   -- always (in every prompt) | recall (only when relevant)
        category TEXT NOT NULL DEFAULT 'other',
        source TEXT NOT NULL DEFAULT 'user',   -- user | auto
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        deleted INTEGER NOT NULL DEFAULT 0
    );

    CREATE TABLE memory_candidates (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        action TEXT NOT NULL,            -- add | update
        target_id INTEGER,               -- for update
        content TEXT NOT NULL,
        kind TEXT NOT NULL DEFAULT 'recall',
        category TEXT NOT NULL DEFAULT 'other',
        reason TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending',  -- pending | accepted | rejected
        created_at TEXT NOT NULL,
        resolved_at TEXT
    );

    CREATE TABLE embeddings (
        key TEXT PRIMARY KEY,            -- embedder name + hash of the text
        vector BLOB NOT NULL
    );

    CREATE TABLE events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        uid TEXT NOT NULL UNIQUE,
        title TEXT NOT NULL,
        start_at TEXT NOT NULL,          -- ISO 8601 with offset
        end_at TEXT,
        all_day INTEGER NOT NULL DEFAULT 0,
        rrule TEXT,
        source TEXT NOT NULL DEFAULT 'user',   -- user | assistant | google
        remind_min INTEGER,
        synced INTEGER NOT NULL DEFAULT 0,     -- pushed to Apple Calendar?
        deleted INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    );
    CREATE INDEX events_start ON events(start_at);

    CREATE TABLE todos (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        uid TEXT NOT NULL UNIQUE,
        title TEXT NOT NULL,
        due_at TEXT,
        done INTEGER NOT NULL DEFAULT 0,
        done_at TEXT,
        source TEXT NOT NULL DEFAULT 'user',
        remind_min INTEGER,
        synced INTEGER NOT NULL DEFAULT 0,
        deleted INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    );

    CREATE TABLE usage_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        purpose TEXT NOT NULL,           -- chat | summarize | ...
        model TEXT,
        prompt_tokens INTEGER, completion_tokens INTEGER, cached_tokens INTEGER,
        cost_usd REAL,
        latency_ms INTEGER,
        created_at TEXT NOT NULL
    );
    """,
    # 2 — thinking tokens (billed as output) are logged separately
    """
    ALTER TABLE usage_log ADD COLUMN reasoning_tokens INTEGER;
    """,
    # 3 — a photo attached to a user message (file name under data/uploads)
    """
    ALTER TABLE messages ADD COLUMN image TEXT;
    """,
    # 4 — proactive messages, reminders and Web Push
    """
    ALTER TABLE messages ADD COLUMN kind TEXT;          -- NULL = normal | proactive | reminder
    CREATE TABLE push_subs (endpoint TEXT PRIMARY KEY, sub TEXT NOT NULL, created_at TEXT NOT NULL);
    CREATE TABLE notices (key TEXT PRIMARY KEY, created_at TEXT NOT NULL);   -- what was already sent
    """,
    # 5 — time to the first visible word of a reply (what the user feels as "speed")
    """
    ALTER TABLE usage_log ADD COLUMN first_token_ms INTEGER;
    """,
    # 6 — voice calls
    """
    CREATE TABLE calls (
        id INTEGER PRIMARY KEY,
        started_at TEXT NOT NULL,
        ended_at TEXT,
        seconds INTEGER,
        turns INTEGER NOT NULL DEFAULT 0,
        tts_chars INTEGER NOT NULL DEFAULT 0
    );
    ALTER TABLE messages ADD COLUMN call_id INTEGER;   -- what was said on a call (it's part of the conversation)
    """,
    # 7 — Tools: the fridge (pantry + shopping list) and alarms / timers
    """
    CREATE TABLE pantry (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE COLLATE NOCASE,
        qty REAL NOT NULL DEFAULT 0,               -- 0 = ran out (kept, so it can be bought again)
        unit TEXT NOT NULL DEFAULT '',
        cat TEXT NOT NULL DEFAULT 'other',
        cat_fixed INTEGER NOT NULL DEFAULT 0,      -- the user picked the category → don't guess again
        updated_by TEXT NOT NULL DEFAULT 'user',   -- user | assistant
        updated_at TEXT NOT NULL
    );
    CREATE TABLE pantry_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL, before REAL NOT NULL, after REAL NOT NULL, by TEXT NOT NULL, at TEXT NOT NULL
    );
    CREATE TABLE shopping (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        qty REAL,
        unit TEXT NOT NULL DEFAULT '',
        source TEXT NOT NULL DEFAULT 'user',
        done INTEGER NOT NULL DEFAULT 0,
        done_at TEXT,
        created_at TEXT NOT NULL
    );
    CREATE TABLE alarms (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL,                        -- alarm | timer
        at TEXT,                                   -- alarm: local HH:MM
        minutes INTEGER,                           -- timer
        label TEXT NOT NULL DEFAULT '',
        source TEXT NOT NULL DEFAULT 'user',
        set_at TEXT,                               -- when the user tapped the card (= ran the shortcut)
        created_at TEXT NOT NULL
    );
    """,
    # 8 — the fridge's quick-add buttons: the user's own, plus things bought on 3 different days
    """
    CREATE TABLE quick_add (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE COLLATE NOCASE,
        unit TEXT NOT NULL DEFAULT '',
        source TEXT NOT NULL DEFAULT 'user',      -- user | auto
        hidden INTEGER NOT NULL DEFAULT 0,        -- removed by the user: kept so it isn't added back by itself
        created_at TEXT NOT NULL
    );
    """,
    # 9 — call follow-ups: voice messages, the assistant calling the user, call summaries
    """
    ALTER TABLE messages ADD COLUMN voice TEXT;              -- the user's recording (file in uploads/)
    ALTER TABLE calls ADD COLUMN direction TEXT NOT NULL DEFAULT 'out';   -- out = the user called; in = it called them
    ALTER TABLE calls ADD COLUMN status TEXT NOT NULL DEFAULT 'done';     -- ringing | active | done | missed | declined
    ALTER TABLE calls ADD COLUMN reason TEXT;
    ALTER TABLE calls ADD COLUMN summary TEXT;
    """,
]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def init(path: Path | None = None) -> None:
    """Open (or create) the database and apply pending migrations."""
    global _conn, _path
    with _lock:
        _path = Path(path or config.DB_PATH)
        _path.parent.mkdir(parents=True, exist_ok=True)
        if _conn is not None:
            _conn.close()
        _conn = sqlite3.connect(_path, check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.execute("PRAGMA foreign_keys=ON")
        _migrate()


def _migrate() -> None:
    version = _conn.execute("PRAGMA user_version").fetchone()[0]
    for i, sql in enumerate(MIGRATIONS[version:], start=version + 1):
        _conn.executescript(sql)
        _conn.execute(f"PRAGMA user_version = {i}")
        _conn.commit()


def conn() -> sqlite3.Connection:
    if _conn is None:
        init()
    return _conn


def execute(sql: str, params: tuple | dict = ()) -> sqlite3.Cursor:
    with _lock:
        cur = conn().execute(sql, params)
        conn().commit()
        return cur


def query(sql: str, params: tuple | dict = ()) -> list[dict]:
    with _lock:
        return [dict(r) for r in conn().execute(sql, params).fetchall()]


def one(sql: str, params: tuple | dict = ()) -> dict | None:
    rows = query(sql, params)
    return rows[0] if rows else None


# ---- settings & kv ----------------------------------------------------------
def get_setting(key: str) -> str | None:
    row = one("SELECT value FROM settings WHERE key = ?", (key,))
    return row["value"] if row else None


def set_setting(key: str, value: str) -> None:
    execute("INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, str(value)))


def get_kv(key: str, default=None):
    row = one("SELECT value FROM kv WHERE key = ?", (key,))
    return json.loads(row["value"]) if row else default


def set_kv(key: str, value) -> None:
    execute("INSERT INTO kv(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, json.dumps(value)))


# ---- usage ------------------------------------------------------------------
def log_usage(purpose: str, model: str | None, usage: dict | None, latency_ms: int | None = None,
              first_token_ms: int | None = None) -> None:
    u = usage or {}
    details = u.get("prompt_tokens_details") or {}
    out_details = u.get("completion_tokens_details") or {}
    execute(
        "INSERT INTO usage_log(purpose, model, prompt_tokens, completion_tokens, cached_tokens, reasoning_tokens, "
        "cost_usd, latency_ms, first_token_ms, created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (purpose, model, u.get("prompt_tokens"), u.get("completion_tokens"), details.get("cached_tokens"),
         out_details.get("reasoning_tokens"), u.get("cost"), latency_ms, first_token_ms, now_iso()))
