"""Long-term memory.

Design (human-in-the-loop):
  1. The summarizer reads new chat messages and *proposes* memory candidates.
  2. The user reviews each one: accept / edit / reject. Nothing is remembered silently.
  3. Accepted memories come in two kinds:
       - always : short facts that go into every prompt (name, major, core preferences)
       - recall : everything else; pulled in only when the current message is about it
  4. Rejected candidates are kept and shown to the summarizer next time ("don't propose things
     like these"), so it learns what this user does not want remembered.
  5. Categories are open: the seven starter ones below have translated names in the UI, and the
     summarizer may open a new short one when nothing fits. "Sort categories" and the weekly
     "stale check" (summarizer.py) send their suggestions through the same review queue.

Candidate actions: add · update (rewrite, or move to another category) · delete · check (ask the user
whether an old memory is still true).
"""
from __future__ import annotations

from . import config, db, embed

KINDS = ("always", "recall")
CATEGORIES = ("profile", "people", "preferences", "school", "health_habits", "goals", "other")    # starter set
ACTIONS = ("add", "update", "delete", "check")
# names a model (or the user) might write for a starter category, in either language → its key
_ALIASES = {"profile": ("个人", "关于我", "about", "about me", "basics", "基本信息"), "people": ("人", "人物", "朋友", "家人", "person"),
            "preferences": ("喜好", "偏好", "likes", "preference"), "school": ("学校", "学业", "课业", "study", "studies"),
            "health_habits": ("习惯", "habits", "health", "健康", "routine", "作息"), "goals": ("目标", "goal", "plans"),
            "other": ("其他", "misc", "")}
MAX_CATEGORY = 24


def clean_category(c) -> str:
    """Any short name. Starter categories are matched in either language so 学校 and school stay one group."""
    c = " ".join(str(c or "").split())[:MAX_CATEGORY]
    low = c.lower()
    for key, names in _ALIASES.items():
        if low == key or low in names:
            return key
    return c or "other"


def categories() -> list[str]:
    """Categories in use (most used first), then the unused starter ones."""
    rows = db.query("SELECT category, COUNT(*) AS n FROM memories WHERE deleted = 0 GROUP BY category ORDER BY n DESC")
    used = [r["category"] for r in rows]
    return used + [c for c in CATEGORIES if c not in used]


# ---- memories ------------------------------------------------------------------
def all_memories(kind: str | None = None) -> list[dict]:
    sql = "SELECT * FROM memories WHERE deleted = 0"
    params: tuple = ()
    if kind:
        sql += " AND kind = ?"
        params = (kind,)
    return db.query(sql + " ORDER BY id", params)


def get(mid: int) -> dict | None:
    return db.one("SELECT * FROM memories WHERE id = ? AND deleted = 0", (mid,))


def add(content: str, kind: str = "recall", category: str = "other", source: str = "user") -> dict:
    content = content.strip()
    if not content:
        raise ValueError("empty memory")
    kind = kind if kind in KINDS else "recall"
    category = clean_category(category)
    now = db.now_iso()
    cur = db.execute("INSERT INTO memories(content, kind, category, source, created_at, updated_at) "
                     "VALUES(?,?,?,?,?,?)", (content, kind, category, source, now, now))
    return get(cur.lastrowid)


def update(mid: int, **fields) -> dict | None:
    allowed = {k: v for k, v in fields.items() if k in ("content", "kind", "category") and v is not None}
    if "kind" in allowed and allowed["kind"] not in KINDS:
        allowed.pop("kind")
    if "category" in allowed:
        allowed["category"] = clean_category(allowed["category"])
    if allowed:
        sets = ", ".join(f"{k} = ?" for k in allowed)
        db.execute(f"UPDATE memories SET {sets}, updated_at = ? WHERE id = ?",
                   (*allowed.values(), db.now_iso(), mid))
    return get(mid)


def touch(mid: int) -> None:
    """Confirmed still true: counts as freshly updated for the next stale check."""
    db.execute("UPDATE memories SET updated_at = ? WHERE id = ?", (db.now_iso(), mid))


def delete(mid: int) -> None:
    db.execute("UPDATE memories SET deleted = 1, updated_at = ? WHERE id = ?", (db.now_iso(), mid))


# ---- using memories in prompts -----------------------------------------------------
def always_block() -> str:
    items = all_memories("always")
    return "\n".join(f"- {m['content']}" for m in items)


def recall(text: str, limit: int | None = None, exclude_ids: set[int] | None = None) -> list[dict]:
    """Recall-kind memories relevant to `text` (semantic similarity above the embedder's threshold)."""
    limit = limit or config.get_int("recall_limit")
    pool = [m for m in all_memories("recall") if m["id"] not in (exclude_ids or set())]
    threshold = embed.embedder().threshold
    return [m for score, m in embed.rank(text, pool)[:limit] if score >= threshold]


def search(query: str, limit: int = 5) -> list[dict]:
    """For the `search_memory` tool: substring hits first, then semantic matches (slightly looser)."""
    q = query.strip().lower()
    if not q:
        return []
    pool = all_memories()
    exact = [m for m in pool if q in m["content"].lower()]
    rest = [m for m in pool if m not in exact]
    threshold = embed.embedder().threshold * 0.8
    semantic = [m for s, m in embed.rank(query, rest) if s >= threshold]
    return (exact + semantic)[:limit]


# ---- candidates (proposed by the summarizer, reviewed by the user) ---------------------
def pending() -> list[dict]:
    rows = db.query("SELECT * FROM memory_candidates WHERE status = 'pending' ORDER BY id")
    for r in rows:
        r["target"] = get(r["target_id"]) if r["target_id"] else None
    return rows


def pending_count() -> int:
    return db.one("SELECT COUNT(*) AS n FROM memory_candidates WHERE status = 'pending'")["n"]


def propose(action: str, content: str, kind: str = "recall", category: str | None = None,
            reason: str = "", target_id: int | None = None, capped: bool = True) -> dict | None:
    """Queue a candidate. Returns None when it is invalid, a repeat, or the review queue is full.
    `capped=False` for things the user asked for (sort categories, stale check): they skip the queue limit."""
    content = (content or "").strip()
    if action not in ACTIONS:
        return None
    target = None
    if action != "add":
        try:
            target = get(int(target_id)) if target_id else None
        except (TypeError, ValueError):
            target = None
        if not target:
            return None
        if action in ("delete", "check"):
            content = target["content"]
        if db.one("SELECT id FROM memory_candidates WHERE status = 'pending' AND target_id = ?", (target["id"],)):
            return None                                   # one open suggestion per memory
    if not content:
        return None
    if capped and pending_count() >= config.get_int("pending_max"):
        return None
    category = clean_category(category) if action == "add" or category not in (None, "") else (target or {}).get("category", "other")
    if action == "update" and content == target["content"] and category == target["category"] and (kind or target["kind"]) == target["kind"]:
        return None                                       # changes nothing
    if action == "add":
        dup = db.one("SELECT id FROM memory_candidates WHERE status = 'pending' AND content = ?", (content,))
        if dup or db.one("SELECT id FROM memories WHERE deleted = 0 AND content = ?", (content,)):
            return None
    kind = kind if kind in KINDS else ((target or {}).get("kind") or "recall")
    cur = db.execute(
        "INSERT INTO memory_candidates(action, target_id, content, kind, category, reason, created_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (action, int(target_id) if target_id else None, content,
         kind, category, (reason or "")[:200], db.now_iso()))
    return db.one("SELECT * FROM memory_candidates WHERE id = ?", (cur.lastrowid,))


def resolve(cid: int, accept: bool, edits: dict | None = None) -> dict | None:
    """Accept (optionally with the user's edits) or reject a candidate."""
    c = db.one("SELECT * FROM memory_candidates WHERE id = ? AND status = 'pending'", (cid,))
    if not c:
        return None
    edits = edits or {}
    result = None
    if accept:
        content = (edits.get("content") or c["content"]).strip()
        kind = edits.get("kind") or c["kind"]
        category = edits.get("category") or c["category"]
        target = get(c["target_id"]) if c["target_id"] else None
        if c["action"] == "delete" or (c["action"] == "check" and edits.get("delete")):
            if target:
                delete(target["id"])
        elif c["action"] == "check":                  # "still true" — possibly with the wording fixed
            if target:
                result = update(target["id"], content=content) if content != target["content"] else target
                touch(target["id"])
        elif c["action"] == "update" and target:
            result = update(c["target_id"], content=content, kind=kind, category=category)
        elif c["action"] in ("add", "update"):
            result = add(content, kind=kind, category=category, source="auto")
    db.execute("UPDATE memory_candidates SET status = ?, resolved_at = ? WHERE id = ?",
               ("accepted" if accept else "rejected", db.now_iso(), cid))
    return result


def rejected_examples(limit: int = 20) -> list[str]:
    rows = db.query("SELECT content FROM memory_candidates WHERE status = 'rejected' AND action = 'add' "
                    "ORDER BY id DESC LIMIT ?", (limit,))
    return [r["content"][:60] for r in rows]


def stats() -> dict:
    accepted = db.one("SELECT COUNT(*) AS n FROM memory_candidates WHERE status = 'accepted'")["n"]
    rejected = db.one("SELECT COUNT(*) AS n FROM memory_candidates WHERE status = 'rejected'")["n"]
    return {
        "always": len(all_memories("always")), "recall": len(all_memories("recall")),
        "pending": pending_count(), "accepted": accepted, "rejected": rejected,
        # share of reviewed candidates the user kept — a simple quality metric for the summarizer
        "acceptance_rate": round(accepted / (accepted + rejected), 3) if accepted + rejected else None,
        "embedder": embed.status(),
    }
