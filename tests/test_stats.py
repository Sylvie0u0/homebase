"""Dogfooding numbers come out right."""
from datetime import datetime, timedelta, timezone

from starlette.testclient import TestClient

from homebase import db, memory, stats
from homebase.main import app


def at(**ago):
    return (datetime.now(timezone.utc) - timedelta(**ago)).isoformat(timespec="seconds")


def msg(role, created, kind=None, turn="t"):
    return db.execute("INSERT INTO messages(turn_id, role, content, kind, created_at) VALUES(?,?,?,?,?)",
                      (turn, role, "x", kind, created)).lastrowid


def test_numbers():
    db.set_setting("quiet_start", "23:00"); db.set_setting("quiet_end", "08:00")
    msg("user", at(days=3), turn="a"); msg("assistant", at(days=3))
    msg("assistant", at(days=2, hours=5), kind="proactive")            # answered an hour later
    msg("user", at(days=2, hours=4), turn="b")
    msg("assistant", at(days=1), kind="proactive")                      # never answered
    msg("notice", at(hours=5), kind="reminder")
    for k in ("am:1", "am:2", "after:3"):
        db.execute("INSERT INTO notices(key, created_at) VALUES(?, ?)", (k, at(days=1)))
    c = memory.propose("add", "likes tea"); memory.resolve(c["id"], True)
    c = memory.propose("add", "had pasta today"); memory.resolve(c["id"], False)
    for ms, cost in ((800, 0.001), (1200, 0.002), (3000, 0.003)):
        db.log_usage("chat", "m", {"prompt_tokens": 1000, "completion_tokens": 50,
                                   "prompt_tokens_details": {"cached_tokens": 600}, "cost": cost}, 2000, ms)
    db.log_usage("proactive", "m", {"cost": 0.0005}, 900)

    s = stats.compute(30)
    assert s["messages"] == 2 and s["turns"] == 2 and s["active_days"] == 2
    assert s["checkins"] == {"sent": 2, "answered": 1, "reply_rate": 0.5, "considered": 3, "skipped": 1,
                             "sent_in_quiet_hours": s["checkins"]["sent_in_quiet_hours"]}
    assert s["reminders"] == 1 and s["memory"]["acceptance_rate"] == 0.5
    assert s["first_token_ms"] == {"n": 3, "median": 1200, "p90": 3000}
    assert s["cache_hit_rate"] == 0.6
    assert s["cost"]["total"] == 0.0065 and s["cost"]["per_turn"] == 0.003
    text = stats.report(s)
    assert "reply rate 50%" in text and "acceptance rate 50%" in text and "median 1200 ms" in text


def test_empty_database_and_api():
    s = stats.compute(7)
    assert s["checkins"]["reply_rate"] is None and s["cost"]["per_month_projected"] is None
    assert "—" in stats.report(s)
    with TestClient(app) as c:
        assert c.get("/api/stats?days=7").json()["days"] == 7


def test_monthly_projection_uses_the_whole_span():
    for d in range(4):                                   # $0.01 a day for 4 days → about $0.30 a month
        db.execute("INSERT INTO usage_log(purpose, cost_usd, created_at) VALUES('chat', 0.01, ?)", (at(days=d),))
    assert stats.compute(30)["cost"]["per_month_projected"] == 0.3
