import asyncio
import json

from homebase import chat, context, db, llm, memory, schedule, tools


def run_turn(text):
    async def go():
        return [ev async for ev in chat.turn(text)]
    return asyncio.run(go())


def test_tool_loop_runs_tool_then_answers(scripted):
    client = scripted(streams=[
        [{"type": "tool_call", "id": "c1", "name": "add_todo", "arguments": {"title": "Return library book"}}],
        [{"type": "text", "text": "Added it "}, {"type": "text", "text": "to your list."}],
    ])
    events = run_turn("remind me to return the library book")
    kinds = [e["type"] for e in events]
    assert kinds == ["start", "tool", "round_end", "delta", "delta", "done"]
    assert schedule.open_todos()[0]["title"] == "Return library book"
    # 2nd model call sees the tool call and its result
    second = client.calls[1]["messages"]
    assert second[-2]["tool_calls"][0]["function"]["name"] == "add_todo"
    assert json.loads(second[-1]["content"])["ok"] is True
    roles = [r["role"] for r in db.query("SELECT role FROM messages ORDER BY id")]
    assert roles == ["user", "tool", "assistant"]


def test_bad_tool_arguments_go_back_to_the_model():
    result = tools.run("add_event", {"title": "x", "start": "next tuesday-ish"})
    assert result["ok"] is False and "error" in result["message"]
    assert tools.run("nope", {})["ok"] is False


def test_provider_error_is_saved_and_reported(scripted):
    scripted(streams=[llm.LLMError("Out of API credits", "budget")])
    events = run_turn("hello")
    assert events[-1] == {"type": "error", "kind": "budget", "message": "Out of API credits"}
    assert db.one("SELECT error FROM messages WHERE role = 'assistant'")["error"].startswith("budget")


def test_context_layout_and_prompt_cache_markers():
    memory.add("Name is Sylvie", kind="always")
    memory.add("Allergic to peanuts", kind="recall")
    run_turn("hi")                                   # some history (mock answers)
    uid = db.execute("INSERT INTO messages(turn_id, role, content, created_at) VALUES('t', 'user', 'x', 'now')").lastrowid
    msgs, info = context.build("is there peanut in pad thai?", uid, "anthropic/claude-sonnet-5.5")
    assert msgs[0]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert "Sylvie" in msgs[0]["content"][0]["text"]                       # always-memory in the stable prefix
    assert msgs[-1]["role"] == "user" and "<context>" in msgs[-1]["content"]
    assert "Allergic to peanuts" in msgs[-1]["content"]                    # recalled memory in the volatile tail
    assert info["prompt_cache"] is True
    plain, _ = context.build("hi", uid, "deepseek/deepseek-v4-flash")      # non-Anthropic: plain strings
    assert isinstance(plain[0]["content"], str)


def test_echoed_context_is_stripped(scripted):
    scripted(streams=[[{"type": "text", "text": "Sure!\n<context>Now: ...</context>"}]])
    run_turn("hey")
    assert db.one("SELECT content FROM messages WHERE role = 'assistant'")["content"] == "Sure!"


def test_mock_mode_creates_todo_without_api_key():
    events = run_turn("todo: buy milk")
    assert any(e["type"] == "tool" and e["result"]["ok"] for e in events)
    assert schedule.open_todos()[0]["title"] == "buy milk"
