"""Background summarizer: turns new chat messages into memory candidates.

Runs on the cheap worker model. Guard rails are enforced in code, not only in the prompt:
  * at most 3 candidates per run, and the review queue is capped (config `pending_max`)
  * candidates marked "temporary" are dropped
  * the user's past rejections are shown to the model as negative examples
"""
from __future__ import annotations

import json
import re

from . import config, db, llm, memory

MAX_PER_RUN = 3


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

    existing = "\n".join(f"[{m['id']}] ({m['kind']}) {m['content']}" for m in memory.all_memories()) or "(none)"
    waiting = "\n".join(f"- {c['content']}" for c in memory.pending()) or "(none)"
    rejected = "\n".join(f"- {r}" for r in memory.rejected_examples()) or "(none)"
    transcript = "\n".join(f"{'User' if m['role'] == 'user' else 'Assistant'}: {m['content']}" for m in msgs)
    user_block = (f"Existing memories:\n{existing}\n\nAlready waiting for review:\n{waiting}\n\n"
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
        if memory.propose(c.get("action", "add"), c.get("content", ""), c.get("kind", "recall"),
                          c.get("category", "other"), c.get("reason", ""), c.get("target_id")):
            proposed += 1
    db.set_kv("summarizer_checkpoint", msgs[-1]["id"])
    if data.get("summary"):
        db.set_kv("last_summary", data["summary"])
    return {"ran": True, "proposed": proposed}
