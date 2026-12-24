"""v0.3.2: open categories, "sort categories", the weekly stale check, and hand-added memories finding their group."""
import asyncio
import json
from datetime import date, timedelta

from starlette.testclient import TestClient

from homebase import db, memory, summarizer
from homebase.main import app


def run(c):
    return asyncio.run(c)


def test_open_categories_and_starter_aliases():
    assert memory.clean_category("学校") == "school" and memory.clean_category("Habits") == "health_habits"
    assert memory.clean_category("  社团   活动 ") == "社团 活动" and memory.clean_category("") == "other"
    m = memory.add("每周四有合唱团", category="社团")
    assert m["category"] == "社团"
    memory.add("在 Binghamton 读数学", category="学校")
    assert memory.categories()[:2] == ["社团", "school"] or set(memory.categories()[:2]) == {"社团", "school"}
    assert memory.update(m["id"], category="x" * 40)["category"] == "x" * memory.MAX_CATEGORY


def test_summarizer_may_open_a_new_category(scripted):
    scripted(completions=[json.dumps({"candidates": [
        {"action": "add", "content": "Plays in the campus orchestra", "kind": "recall", "category": "music",
         "durability": "lasting", "reason": "hobby"}], "summary": "s"})])
    for i in range(12):
        db.execute("INSERT INTO messages(turn_id, role, content, created_at) VALUES('t','user','hi',?)", (db.now_iso(),))
    assert run(summarizer.run())["proposed"] == 1
    c = memory.pending()[0]
    assert c["category"] == "music"
    memory.resolve(c["id"], True)
    assert memory.all_memories()[0]["category"] == "music"


def test_an_update_without_category_keeps_the_old_group(scripted):
    m = memory.add("Lives in dorm A", category="profile")
    assert memory.propose("update", "Lives in dorm B", target_id=m["id"])["category"] == "profile"


def test_sort_categories_suggests_moves_and_keep_all(scripted):
    a = memory.add("Roommate is Tomiris")                     # lands in "other"
    b = memory.add("Likes oolong milk tea", category="preferences")
    for i in range(6):                                        # a full queue must not block what the user asked for
        memory.propose("add", f"x{i}")
    scripted(completions=[json.dumps({"move": [{"id": a["id"], "category": "人", "reason": "a person"},
                                               {"id": b["id"], "category": "preferences"}, {"id": 999, "category": "x"}]})])
    with TestClient(app) as c:
        assert c.post("/api/memory/sort").json() == {"proposed": 1}
        mv = [p for p in memory.pending() if p["target_id"] == a["id"]][0]
        assert mv["category"] == "people" and mv["content"] == a["content"] and mv["reason"] == "a person"
        assert c.post("/api/memory/accept-all").json()["accepted"] >= 1
    assert memory.get(a["id"])["category"] == "people" and memory.get(a["id"])["content"] == "Roommate is Tomiris"


def test_stale_check_update_delete_ask(scripted):
    u = memory.add("Currently studying for the Dec 10 final")
    d = memory.add("Planning to visit Boston in October")
    q = memory.add("Training for a half marathon")
    keep = memory.add("Birthday is March 3")
    scripted(completions=[json.dumps({"update": [{"id": u["id"], "content": "Finished fall finals", "reason": "date passed"}],
                                      "delete": [{"id": d["id"], "reason": "trip is over"}],
                                      "ask": [{"id": q["id"], "reason": "Still training?"}, {"id": 12345, "reason": "?"}]})])
    with TestClient(app) as c:
        assert c.post("/api/memory/stale").json() == {"proposed": 3}
    by = {p["target_id"]: p for p in memory.pending()}
    assert by[u["id"]]["action"] == "update" and by[d["id"]]["action"] == "delete" and by[q["id"]]["action"] == "check"
    assert keep["id"] not in by and db.get_kv("last_stale_review") == date.today().isoformat()
    memory.resolve(by[d["id"]]["id"], True)
    assert memory.get(d["id"]) is None                                       # forgotten
    old = memory.get(q["id"])["updated_at"]
    db.execute("UPDATE memories SET updated_at = '2026-01-01T00:00:00+00:00' WHERE id = ?", (q["id"],))
    memory.resolve(by[q["id"]]["id"], True)                                  # "still true"
    assert memory.get(q["id"])["updated_at"] > "2026-01-01"
    memory.resolve(by[u["id"]]["id"], True)
    assert memory.get(u["id"])["content"] == "Finished fall finals"


def test_check_not_anymore_deletes_and_one_suggestion_per_memory():
    m = memory.add("Into the show Severance")
    c = memory.propose("check", "", target_id=m["id"], reason="Still watching?", capped=False)
    assert memory.propose("delete", "", target_id=m["id"], capped=False) is None
    memory.resolve(c["id"], True, {"delete": True})
    assert memory.get(m["id"]) is None


def test_stale_check_runs_weekly():
    assert summarizer.stale_due() is False                                  # first time: counts from today
    db.set_kv("last_stale_review", (date.today() - timedelta(days=7)).isoformat())
    assert summarizer.stale_due() is True


def test_hand_added_memory_finds_its_group(scripted):
    scripted(completions=[json.dumps({"category": "学校"})])
    with TestClient(app) as c:
        m = c.post("/api/memory", json={"content": "Math major", "kind": "always"}).json()
    assert m["category"] == "school"
    with TestClient(app) as c:                                               # a chosen group is kept, no model call
        assert c.post("/api/memory", json={"content": "x", "category": "people"}).json()["category"] == "people"
