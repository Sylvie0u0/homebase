"""v0.3.0: search the chat, and open a hit with the conversation around it."""
from starlette.testclient import TestClient

from homebase import chat, db
from homebase.main import app


def seed():
    ids = []
    for role, text in [("user", "Union 那家奶茶店叫什么"), ("assistant", "Kung Fu Tea，三分糖乌龙奶茶"),
                       ("user", "明天 Math 227 考试"), ("assistant", "记下了"), ("user", "100% sure? a_b")]:
        ids.append(chat._save("t", role, text))
    db.execute("INSERT INTO messages(turn_id, role, content, error, created_at) VALUES('x','assistant','奶茶 broken','net: x',?)",
               (db.now_iso(),))
    return ids


def test_search_finds_every_word_newest_first():
    ids = seed()
    with TestClient(app) as c:
        r = c.get("/api/messages/search", params={"q": "奶茶"}).json()
        assert [m["id"] for m in r["results"]] == [ids[1], ids[0]]          # errors are skipped
        assert c.get("/api/messages/search", params={"q": "奶茶 乌龙"}).json()["results"][0]["id"] == ids[1]
        assert c.get("/api/messages/search", params={"q": "math"}).json()["results"][0]["id"] == ids[2]   # any case
        assert c.get("/api/messages/search", params={"q": "  "}).json()["results"] == []


def test_like_wildcards_are_literal():
    ids = seed()
    with TestClient(app) as c:
        assert [m["id"] for m in c.get("/api/messages/search", params={"q": "100%"}).json()["results"]] == [ids[4]]
        assert [m["id"] for m in c.get("/api/messages/search", params={"q": "a_b"}).json()["results"]] == [ids[4]]
        assert c.get("/api/messages/search", params={"q": "%"}).json()["results"][0]["id"] == ids[4]


def test_around_returns_the_conversation_around_a_hit():
    ids = seed()
    with TestClient(app) as c:
        r = c.get("/api/messages", params={"around": ids[2], "limit": 4}).json()
        got = [m["id"] for m in r["messages"]]
        assert r["around"] == ids[2] and ids[2] in got and got == sorted(got) and len(got) == 4
