"""The real OpenRouter client, fed a recorded-style SSE stream through a fake HTTP transport."""
import asyncio
import json

import pytest

from homebase import llm


def _sse(chunks):
    return "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"


def _patch(monkeypatch, handler):
    real = llm.httpx.AsyncClient

    def fake(*args, **kw):
        kw["transport"] = llm.httpx.MockTransport(handler)
        return real(*args, **kw)
    monkeypatch.setattr(llm.httpx, "AsyncClient", fake)


def _collect(client, **kw):
    async def go():
        return [ev async for ev in client.stream("anthropic/claude-sonnet-5.5", [{"role": "user", "content": "hi"}], **kw)]
    return asyncio.run(go())


def test_streamed_text_and_tool_call_fragments(monkeypatch):
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        seen["auth"] = request.headers["authorization"]
        body = _sse([
            {"model": "anthropic/claude-sonnet-5.5", "choices": [{"delta": {"content": "On it"}}]},
            {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "call_9", "function": {"name": "add_todo", "arguments": ""}}]}}]},
            {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": "{\"title\": \"Buy "}}]}}]},
            {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": "eggs\"}"}}]}, "finish_reason": "tool_calls"}]},
            {"choices": [], "usage": {"prompt_tokens": 1200, "completion_tokens": 30,
                                      "prompt_tokens_details": {"cached_tokens": 1000}, "cost": 0.0021}},
        ])
        return llm.httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    _patch(monkeypatch, handler)
    events = _collect(llm.OpenRouterClient("sk-test"), tools=[{"type": "function", "function": {"name": "add_todo"}}])
    assert events[0] == {"type": "text", "text": "On it"}
    assert events[1] == {"type": "tool_call", "id": "call_9", "name": "add_todo", "arguments": {"title": "Buy eggs"}}
    assert events[2]["type"] == "done" and events[2]["usage"]["cost"] == 0.0021
    assert seen["auth"] == "Bearer sk-test" and seen["body"]["stream"] is True and seen["body"]["tools"]


@pytest.mark.parametrize("status,body,kind", [
    (402, '{"error":{"message":"Insufficient credits"}}', "budget"),
    (401, '{"error":{"message":"No auth"}}', "auth"),
    (429, '{"error":{"message":"slow down"}}', "rate_limit"),
    (503, '{"error":{"message":"overloaded"}}', "provider"),
])
def test_http_errors_are_classified(monkeypatch, status, body, kind):
    _patch(monkeypatch, lambda request: llm.httpx.Response(status, text=body))
    with pytest.raises(llm.LLMError) as e:
        _collect(llm.OpenRouterClient("sk-test"))
    assert e.value.kind == kind


def test_reasoning_level_goes_into_the_request(monkeypatch):
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return llm.httpx.Response(200, text=_sse([{"choices": [{"delta": {"content": "ok"}}]}]),
                                  headers={"content-type": "text/event-stream"})

    _patch(monkeypatch, handler)
    _collect(llm.OpenRouterClient("sk-test"), reasoning="high")
    assert seen["body"]["reasoning"] == {"effort": "high", "exclude": True} and seen["body"]["max_tokens"] == 12000
    _collect(llm.OpenRouterClient("sk-test"))
    assert "reasoning" not in seen["body"] and seen["body"]["max_tokens"] == 1200
