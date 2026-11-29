"""Numbers from your own use of Homebase (dogfooding metrics), read straight from the local database.

    python -m homebase.stats              # last 30 days
    python -m homebase.stats --days 7

Nothing here is sent anywhere. These are one person's numbers — say so when you quote them.
"""
from __future__ import annotations

import argparse
import statistics
from datetime import datetime, timedelta, timezone

from . import db, memory, proactive, schedule

REPLY_WINDOW_H = 3       # a check-in counts as answered if the user writes within this many hours


def _local(iso: str) -> datetime:
    return datetime.fromisoformat(iso).astimezone(schedule.tz())


def _pct(values: list[int], q: float) -> int | None:
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, int(q * (len(s) - 1) + 0.5))]


def compute(days: int = 30) -> dict:
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    user = db.query("SELECT id, turn_id, created_at FROM messages WHERE role = 'user' AND created_at >= ? ORDER BY id",
                    (since,))
    active_days = sorted({_local(m["created_at"]).date() for m in user})

    # check-ins: answered? sent in quiet hours?
    pro = db.query("SELECT id, created_at FROM messages WHERE kind = 'proactive' AND created_at >= ? ORDER BY id",
                   (since,))
    answered = 0
    for p in pro:
        limit = (datetime.fromisoformat(p["created_at"]) + timedelta(hours=REPLY_WINDOW_H)).isoformat(timespec="seconds")
        if db.one("SELECT 1 AS x FROM messages WHERE role = 'user' AND id > ? AND created_at <= ?", (p["id"], limit)):
            answered += 1
    in_quiet = sum(proactive.in_quiet(_local(p["created_at"])) for p in pro)
    moments = db.one("SELECT COUNT(*) AS n FROM notices WHERE created_at >= ? AND (key LIKE 'am:%' OR key LIKE 'pm:%' "
                     "OR key LIKE 'after:%' OR key LIKE 'idle:%')", (since,))["n"]
    reminders = db.one("SELECT COUNT(*) AS n FROM messages WHERE kind = 'reminder' AND created_at >= ?", (since,))["n"]

    # speed & money
    usage = db.query("SELECT * FROM usage_log WHERE created_at >= ?", (since,))
    first = [u["first_token_ms"] for u in usage if u["purpose"] == "chat" and u.get("first_token_ms") is not None]
    chat = [u for u in usage if u["purpose"] == "chat"]
    prompt = sum(u["prompt_tokens"] or 0 for u in chat)
    cached = sum(u["cached_tokens"] or 0 for u in chat)
    cost_by = {}
    for u in usage:
        cost_by[u["purpose"]] = cost_by.get(u["purpose"], 0.0) + (u["cost_usd"] or 0.0)
    total = sum(cost_by.values())
    earliest = min((datetime.fromisoformat(u["created_at"]) for u in usage), default=None)
    span = (datetime.now(timezone.utc) - earliest).days + 1 if earliest else 1      # days with data so far
    turns = len({m["turn_id"] for m in user})
    return {
        "days": days,
        "active_days": len(active_days),
        "first_day": str(active_days[0]) if active_days else None,
        "messages": len(user), "turns": turns,
        "memory": memory.stats(),
        "checkins": {"sent": len(pro), "answered": answered,
                     "reply_rate": round(answered / len(pro), 3) if pro else None,
                     "considered": moments, "skipped": max(0, moments - len(pro)),
                     "sent_in_quiet_hours": in_quiet},
        "reminders": reminders,
        "first_token_ms": {"n": len(first), "median": int(statistics.median(first)) if first else None,
                           "p90": _pct(first, 0.9)},
        "cache_hit_rate": round(cached / prompt, 3) if prompt else None,
        "cost": {"total": round(total, 4), "by_purpose": {k: round(v, 4) for k, v in cost_by.items()},
                 "per_turn": round(cost_by.get("chat", 0.0) / turns, 5) if turns else None,
                 "per_month_projected": round(total / min(span, days) * 30, 2) if usage else None},
    }


def report(s: dict) -> str:
    pct = lambda x: "—" if x is None else f"{100 * x:.0f}%"      # noqa: E731
    m, c, ft, co = s["memory"], s["checkins"], s["first_token_ms"], s["cost"]
    lines = [f"# Homebase — my own use, last {s['days']} days", "",
             f"- Active days: {s['active_days']} (since {s['first_day'] or '—'}); {s['messages']} messages in {s['turns']} turns",
             f"- Memory: {m['accepted']} suggestions kept, {m['rejected']} skipped → acceptance rate {pct(m['acceptance_rate'])}; "
             f"{m['always'] + m['recall']} memories saved ({m['always']} always, {m['recall']} recall)",
             f"- Check-ins: {c['sent']} sent ({c['skipped']} times the model chose to stay quiet), "
             f"{c['answered']} answered within {REPLY_WINDOW_H} h → reply rate {pct(c['reply_rate'])}; "
             f"sent during quiet hours: {c['sent_in_quiet_hours']}",
             f"- Reminders delivered: {s['reminders']}",
             f"- Time to first word: median {ft['median'] if ft['median'] is not None else '—'} ms, "
             f"p90 {ft['p90'] if ft['p90'] is not None else '—'} ms ({ft['n']} replies)",
             f"- Prompt cache hit rate (chat): {pct(s['cache_hit_rate'])}",
             f"- Cost: ${co['total']:.4f} total" + (f", ${co['per_turn']:.4f} per chat turn" if co["per_turn"] else "")
             + (f", about ${co['per_month_projected']:.2f} per month at this pace" if co["per_month_projected"] is not None else ""),
             "  - by job: " + (", ".join(f"{k} ${v:.4f}" for k, v in sorted(co["by_purpose"].items())) or "—")]
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description="Numbers from your own use of Homebase")
    ap.add_argument("--days", type=int, default=30)
    args = ap.parse_args()
    db.init()
    print(report(compute(args.days)))


if __name__ == "__main__":
    main()
