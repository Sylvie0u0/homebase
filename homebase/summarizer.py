"""Background summarizer: turns new chat messages into memory candidates.

Runs on the cheap worker model. Guard rails are enforced in code, not only in the prompt:
  * at most 3 candidates per run, and the review queue is capped (config `pending_max`)
  * candidates marked "temporary" are dropped
  * the user's past rejections are shown to the model as negative examples

Two more jobs on the same model, both ending in the review queue (the user still decides):
  * `recategorize()` — "Sort categories": memories in the wrong group get a "move to …" suggestion
  * `review_stale()` — once a week (and on demand): memories that are probably out of date get
    an update, a delete, or a question ("still true?"). A few hundred memories cost well under a cent.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime

from . import config, db, llm, memory

MAX_PER_RUN = 3
MAX_MOVES = 30
MAX_STALE = 8          # updates + deletes per stale check
MAX_ASK = 12
STALE_EVERY_DAYS = 7


def _prompt() -> str:
    return (config.PROMPTS_DIR / "summarizer.md").read_text(encoding="utf-8")


def new_messages() -> list[dict]:
    after = db.get_kv("summarizer_checkpoint", 0)
    return db.query("SELECT id, role, content FROM messages WHERE id > ? AND role IN ('user', 'assistant') "
                    "AND error IS NULL ORDER BY id", (after,))


def should_run() -> bool:
    return len(new_messages()) >= config.get_int("summarize_every")


def _parse(text: str) -> dict:
    """Models sometimes wrap JSON in ``` fences or add a sentence; take the outermost object."""
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return {}
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return {}


async def run(force: bool = False) -> dict:
    msgs = new_messages()
    if not msgs or (not force and len(msgs) < config.get_int("summarize_every")):
        return {"ran": False, "reason": "not enough new messages", "proposed": 0}
    if memory.pending_count() >= config.get_int("pending_max"):
        return {"ran": False, "reason": "review queue is full", "proposed": 0}

    existing = _library()
    waiting = "\n".join(f"- {c['content']}" for c in memory.pending()) or "(none)"
    rejected = "\n".join(f"- {r}" for r in memory.rejected_examples()) or "(none)"
    transcript = "\n".join(f"{'User' if m['role'] == 'user' else 'Assistant'}: {m['content']}" for m in msgs)
    user_block = (f"Categories in use: {', '.join(memory.categories())}\n\n"
                  f"Existing memories:\n{existing}\n\nAlready waiting for review:\n{waiting}\n\n"
                  f"The user rejected proposals like these before:\n{rejected}\n\n"
                  f"New conversation:\n{transcript[-12000:]}")

    out = await llm.complete_logged("summarize", config.get("worker_model"),
                                    [{"role": "system", "content": _prompt()},
                                     {"role": "user", "content": user_block}], json_mode=True)
    data = _parse(out["text"])
    proposed = 0
    for c in (data.get("candidates") or [])[:MAX_PER_RUN]:
        if not isinstance(c, dict) or c.get("durability", "lasting") != "lasting":
            continue
        if c.get("action", "add") not in ("add", "update"):
            continue
        if memory.propose(c.get("action", "add"), c.get("content", ""), c.get("kind", "recall"),
                          c.get("category"), c.get("reason", ""), c.get("target_id")):
            proposed += 1
    db.set_kv("summarizer_checkpoint", msgs[-1]["id"])
    if data.get("summary"):
        db.set_kv("last_summary", data["summary"])
    return {"ran": True, "proposed": proposed}


def _library(with_dates: bool = False) -> str:
    """Existing memories for the worker model: [id] (kind, category) text — with the last update date if asked."""
    def line(m):
        d = f" (last updated {m['updated_at'][:10]})" if with_dates else ""
        return f"[{m['id']}] ({m['kind']}, {m['category']}) {m['content']}{d}"
    return "\n".join(line(m) for m in memory.all_memories()) or "(none)"


async def _ask_json(purpose: str, prompt: str, max_tokens: int = 4000) -> dict:
    out = await llm.complete_logged(purpose, config.get("worker_model"),
                                    [{"role": "user", "content": prompt}], json_mode=True, max_tokens=max_tokens)
    return _parse(out["text"])


async def recategorize() -> dict:
    """Memories filed in the wrong group → "move to …" suggestions (the text is never changed)."""
    if not memory.all_memories():
        return {"proposed": 0}
    prompt = (
        "This is the long-term memory of a personal assistant. Each line: [id] (kind, category) text.\n"
        f"Categories in use: {', '.join(memory.categories())}\n\n"
        "Find memories in the WRONG category and give each the most fitting one: a person goes under people, "
        "a lasting like/dislike under preferences, classes and grades under school, and so on. Vague groups such as "
        "'other' should only keep what truly fits nowhere. Prefer existing categories (exact spelling; the starter "
        "keys profile, people, preferences, school, health_habits, goals, other stay in English). Open a new short "
        "category (1–3 words, in the language the memories are written in) only when several memories share a "
        "topic that has no group yet. Don't touch memories that are already right, and never change the text. "
        f"At most {MAX_MOVES} moves; an empty list is fine. reason: at most 12 words.\n\n"
        f"Memories:\n{_library()}\n\n"
        'Reply with JSON only: {"move": [{"id": 1, "category": "people", "reason": "..."}]}')
    data = await _ask_json("memory_sort", prompt)
    n = 0
    for it in (data.get("move") or [])[:MAX_MOVES]:
        try:
            t = memory.get(int(it.get("id")))
        except (TypeError, ValueError, AttributeError):
            continue
        cat = memory.clean_category(it.get("category"))
        if not t or cat == t["category"]:
            continue
        why = str(it.get("reason") or "").strip()
        if memory.propose("update", t["content"], t["kind"], cat, why,
                          t["id"], capped=False):
            n += 1
    return {"proposed": n}


async def review_stale() -> dict:
    """Memories that are probably out of date → update / delete / "still true?" suggestions."""
    db.set_kv("last_stale_review", date.today().isoformat())
    if not memory.all_memories():
        return {"proposed": 0}
    prompt = (
        f"Today is {date.today().isoformat()}. This is the long-term memory of a personal assistant; each line ends "
        "with the date it was last updated.\n"
        "Find memories that are probably OUT OF DATE:\n"
        "- they talk about 'now / currently / this semester / planning to / until <date>' and that time has passed;\n"
        "- they contradict another memory or were clearly replaced by newer information;\n"
        "- two memories say the same thing (keep one, rewrite it if needed, delete the other; say 'merged into [id]').\n"
        "Things that change over time — health, habits, what they're into, ongoing projects — and haven't been updated "
        "for about a month or more, with nothing newer to settle it: put them in \"ask\", with reason written as a short "
        "friendly question to the user (\"Still training for the half marathon?\"), in the memories' language.\n"
        "Never touch things that can't change (a birthday, something that happened). Use \"update\" with the full "
        "rewritten text when you know the new version, \"delete\" when the memory no longer means anything. "
        f"Prefer 'always' memories, they are in every chat. At most {MAX_STALE} update+delete and {MAX_ASK} ask; "
        "empty lists are fine. reason: at most 15 words.\n\n"
        f"Memories:\n{_library(with_dates=True)}\n\n"
        'Reply with JSON only: {"update": [{"id": 1, "content": "...", "reason": "..."}], '
        '"delete": [{"id": 2, "reason": "..."}], "ask": [{"id": 3, "reason": "Still ...?"}]}')
    data = await _ask_json("memory_stale", prompt)
    n = 0
    plan = [("update", it) for it in (data.get("update") or [])] + [("delete", it) for it in (data.get("delete") or [])]
    for action, it in plan[:MAX_STALE]:
        if not isinstance(it, dict):
            continue
        if memory.propose(action, it.get("content", ""), None, None, it.get("reason", ""), it.get("id"), capped=False):
            n += 1
    for it in (data.get("ask") or [])[:MAX_ASK]:
        if isinstance(it, dict) and memory.propose("check", "", None, None, it.get("reason", ""), it.get("id"), capped=False):
            n += 1
    return {"proposed": n}


def stale_due() -> bool:
    """Once a week. The first time counts from today, so a brand-new install doesn't check right away."""
    last = db.get_kv("last_stale_review")
    if not last:
        db.set_kv("last_stale_review", date.today().isoformat())
        return False
    return (date.today() - date.fromisoformat(last)).days >= STALE_EVERY_DAYS


async def pick_category(mid: int) -> str | None:
    """A memory the user added by hand: one tiny call puts it in the right group (or opens a new one)."""
    m = memory.get(mid)
    if not m:
        return None
    prompt = (f"Categories in use: {', '.join(memory.categories())}\n"
              f"Memory: {m['content']}\n\n"
              "Which category fits best? Use one from the list (exact spelling). If none fits, a new short one "
              "(1–3 words, in the memory's language). "
              'Reply with JSON only: {"category": "..."}')
    data = await _ask_json("memory_sort", prompt, max_tokens=200)
    cat = memory.clean_category(data.get("category")) if data.get("category") else None
    if cat and cat != m["category"]:
        memory.update(mid, category=cat)
    return cat
