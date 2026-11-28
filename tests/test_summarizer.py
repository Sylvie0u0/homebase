import asyncio
import json

from homebase import chat, db, memory, summarizer


def _chat(*texts):
    async def go():
        for t in texts:
            async for _ in chat.turn(t):
                pass
    asyncio.run(go())


def test_does_not_run_until_enough_new_messages():
    db.set_setting("summarize_every", "6")
    _chat("hi")
    assert not summarizer.should_run()
    assert asyncio.run(summarizer.run())["ran"] is False


def test_filters_temporary_caps_count_and_moves_checkpoint(scripted):
    db.set_setting("summarize_every", "1")
    _chat("I really like matcha lattes")          # mock chat → messages in the DB
    cands = [
        {"action": "add", "content": "Likes matcha lattes", "durability": "lasting"},
        {"action": "add", "content": "Has a quiz on Friday", "durability": "temporary"},   # dropped
        {"action": "add", "content": "Studies biology", "durability": "lasting"},
        {"action": "add", "content": "Plays tennis", "durability": "lasting"},
        {"action": "add", "content": "Fourth lasting fact", "durability": "lasting"},        # over the cap of 3
    ]
    client = scripted(completions=["```json\n" + json.dumps({"candidates": cands, "summary": "chat"}) + "\n```"])
    out = asyncio.run(summarizer.run())
    assert out == {"ran": True, "proposed": 2}     # 3 considered, 1 temporary dropped
    assert [c["content"] for c in memory.pending()] == ["Likes matcha lattes", "Studies biology"]
    assert summarizer.new_messages() == []
    # the prompt shows existing memories and past rejections to the model
    assert "rejected proposals like these" in client.calls[0]["messages"][1]["content"]


def test_mock_model_end_to_end():
    db.set_setting("summarize_every", "1")
    _chat("我最喜欢吃火锅")
    asyncio.run(summarizer.run())
    assert any("火锅" in c["content"] for c in memory.pending())
