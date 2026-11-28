from homebase import db, memory


def test_always_block_only_has_always_memories():
    memory.add("Studies math at Binghamton", kind="always")
    memory.add("Roommate is Alex", kind="recall")
    block = memory.always_block()
    assert "Binghamton" in block and "Alex" not in block


def test_recall_finds_related_memory_and_skips_unrelated():
    memory.add("Allergic to peanuts, avoid peanut sauce", kind="recall")
    memory.add("Favorite band is Radiohead", kind="recall")
    hits = memory.recall("can I eat the peanut noodles at the dining hall?")
    assert [m["content"] for m in hits] == ["Allergic to peanuts, avoid peanut sauce"]


def test_recall_works_for_chinese_text():
    memory.add("室友叫小林，周末常一起去健身房", kind="recall")
    memory.add("喜欢喝无糖乌龙茶", kind="recall")
    hits = memory.recall("这周末要不要叫小林一起去健身房")
    assert hits and "小林" in hits[0]["content"]


def test_candidate_queue_is_capped_and_deduplicated():
    db.set_setting("pending_max", "2")
    assert memory.propose("add", "Likes hiking")
    assert memory.propose("add", "Likes hiking") is None          # same text already waiting
    assert memory.propose("add", "Plays violin")
    assert memory.propose("add", "Third thing") is None           # queue full
    assert memory.pending_count() == 2


def test_update_candidate_needs_a_real_target():
    assert memory.propose("update", "x", target_id=999) is None
    m = memory.add("Works at the library on Tuesdays")
    c = memory.propose("update", "Works at the library on Thursdays", target_id=m["id"])
    memory.resolve(c["id"], accept=True)
    assert memory.get(m["id"])["content"] == "Works at the library on Thursdays"


def test_accept_with_edits_and_reject_feed_back():
    c1 = memory.propose("add", "Likes sushi", kind="recall")
    c2 = memory.propose("add", "Had a headache today")
    m = memory.resolve(c1["id"], accept=True, edits={"content": "Loves salmon sushi", "kind": "always"})
    assert m["content"] == "Loves salmon sushi" and m["kind"] == "always" and m["source"] == "auto"
    memory.resolve(c2["id"], accept=False)
    assert memory.rejected_examples() == ["Had a headache today"]
    assert memory.stats()["acceptance_rate"] == 0.5


def test_search_prefers_exact_text():
    memory.add("Sister Mia lives in Boston")
    memory.add("Wants to visit Boston in spring")
    assert memory.search("Mia")[0]["content"].startswith("Sister Mia")
