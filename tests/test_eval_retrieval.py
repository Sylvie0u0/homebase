"""The retrieval evaluation runs offline and gives sane numbers."""
from homebase import db, eval_retrieval, memory


def test_set_is_consistent():
    data = eval_retrieval.load_set()
    assert len(data["memories"]) >= 40 and len(data["queries"]) >= 50
    assert any(not q["relevant"] for q in data["queries"])          # some messages should recall nothing


def test_hashing_baseline_and_report():
    memory.add("my own memory", kind="recall")                       # the user's database must be untouched
    before = db._conn
    (r,) = eval_retrieval.run(["hashing"])
    assert db._conn is before and memory.all_memories("recall")[0]["content"] == "my own memory"
    k = r["ranking"]
    assert 0 < k["@1"]["hit"] <= k["@3"]["hit"] <= k["@6"]["hit"] <= 1
    assert k["@3"]["recall"] <= k["@6"]["recall"] and 0 < k["mrr"] <= 1
    d = r["deployed"]
    assert 0 <= d["precision"] <= 1 and 0 <= d["recall"] <= 1 and d["limit"] == 6
    assert r["best_threshold"]["f1"] >= d["f1"] - 1e-9                 # the sweep includes something at least as good
    text = eval_retrieval.report([r])
    assert "| hashing-v1 |" in text and "MRR" in text
