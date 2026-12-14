"""Model access.

Every model call goes through an `LLMClient`:
  - `stream(...)`   — the main chat: yields text deltas, then tool calls, then a `done` event.
  - `complete(...)` — background jobs (summarizer etc.): one non-streaming answer.

`OpenRouterClient` talks to OpenRouter's OpenAI-compatible API, so any model id works
(Claude, DeepSeek, Gemini, ...). `MockClient` answers offline with simple rules, so the app,
the tests and a recruiter without an API key can all run it for free.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import datetime, timedelta
from typing import AsyncIterator, Protocol
from zoneinfo import ZoneInfo

from . import config

try:  # httpx is the usual name; newer Starlette installs ship it as httpx2
    import httpx
except ImportError:  # pragma: no cover
    import httpx2 as httpx  # type: ignore


class LLMError(RuntimeError):
    """A model call failed; `kind` lets the UI show a helpful message."""

    def __init__(self, message: str, kind: str = "unknown"):
        super().__init__(message)
        self.kind = kind  # budget | rate_limit | provider | auth | unknown


class LLMClient(Protocol):
    name: str

    def stream(self, model: str, messages: list[dict], tools: list[dict] | None = None,
               max_tokens: int = 1200, reasoning: str = "off") -> AsyncIterator[dict]: ...

    async def complete(self, model: str, messages: list[dict], json_mode: bool = False,
                       max_tokens: int = 1500) -> dict: ...


def _classify(status: int, body: str) -> LLMError:
    low = body.lower()
    if status in (402,) or "budget" in low or "credits" in low or "quota" in low:
        return LLMError("Out of API credits or over the monthly budget.", "budget")
    if status == 401:
        return LLMError("The API key was rejected.", "auth")
    if status == 429:
        return LLMError("Too many requests — try again in a moment.", "rate_limit")
    if status >= 500:
        return LLMError("The model provider is having trouble.", "provider")
    return LLMError(f"Model call failed ({status}): {body[:200]}")


# "Thinking level" → OpenRouter's unified `reasoning` parameter.
# The model's thinking budget is a share of max_tokens (low ≈ 20%, medium ≈ 50%, high ≈ 80%, at least 1024 for
# Claude), and thinking is billed as output. So max_tokens is raised to leave room for the actual reply.
REASONING_LEVELS = ("off", "low", "medium", "high")
REASONING_MAX_TOKENS = {"low": 6000, "medium": 8000, "high": 12000}


def reasoning_params(level: str, max_tokens: int) -> dict:
    if level not in REASONING_MAX_TOKENS:
        return {}   # off: send nothing — models that don't think by default stay fast and cheap
    return {"reasoning": {"effort": level, "exclude": True},          # think, but don't stream the thoughts
            "max_tokens": max(max_tokens, REASONING_MAX_TOKENS[level])}


class OpenRouterClient:
    name = "openrouter"

    def __init__(self, api_key: str, base_url: str = config.OPENROUTER_BASE_URL):
        self.api_key = api_key
        self.base_url = base_url

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.api_key}",
                "HTTP-Referer": "https://github.com/", "X-Title": "Homebase"}

    async def stream(self, model, messages, tools=None, max_tokens=1200, reasoning="off"):
        body = {"model": model, "messages": messages, "stream": True, "max_tokens": max_tokens,
                "usage": {"include": True}}
        body.update(reasoning_params(reasoning, max_tokens))
        if tools:
            body["tools"] = tools
        calls: dict[int, dict] = {}
        usage, finish, used_model = None, None, model
        async with httpx.AsyncClient(timeout=httpx.Timeout(120, connect=15)) as client:
            async with client.stream("POST", f"{self.base_url}/chat/completions",
                                     headers=self._headers(), json=body) as r:
                if r.status_code != 200:
                    raise _classify(r.status_code, (await r.aread()).decode(errors="replace"))
                async for line in r.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    if "error" in chunk:
                        err = chunk["error"]
                        raise _classify(int(err.get("code") or 500), json.dumps(err))
                    used_model = chunk.get("model", used_model)
                    usage = chunk.get("usage") or usage
                    for choice in chunk.get("choices", []):
                        delta = choice.get("delta") or {}
                        if delta.get("content"):
                            yield {"type": "text", "text": delta["content"]}
                        # tool calls arrive in pieces: name first, then the JSON arguments bit by bit
                        for tc in delta.get("tool_calls") or []:
                            slot = calls.setdefault(tc.get("index", 0), {"id": "", "name": "", "args": ""})
                            slot["id"] = tc.get("id") or slot["id"]
                            fn = tc.get("function") or {}
                            slot["name"] += fn.get("name") or ""
                            slot["args"] += fn.get("arguments") or ""
                        finish = choice.get("finish_reason") or finish
        for i in sorted(calls):
            c = calls[i]
            try:
                args = json.loads(c["args"] or "{}")
            except json.JSONDecodeError:
                args = {"_raw": c["args"]}
            yield {"type": "tool_call", "id": c["id"] or f"call_{i}", "name": c["name"], "arguments": args}
        yield {"type": "done", "usage": usage, "model": used_model, "finish_reason": finish}

    async def complete(self, model, messages, json_mode=False, max_tokens=1500):
        body = {"model": model, "messages": messages, "max_tokens": max_tokens, "usage": {"include": True}}
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        async with httpx.AsyncClient(timeout=httpx.Timeout(120, connect=15)) as client:
            r = await client.post(f"{self.base_url}/chat/completions", headers=self._headers(), json=body)
        if r.status_code != 200:
            raise _classify(r.status_code, r.text)
        data = r.json()
        text = (data.get("choices") or [{}])[0].get("message", {}).get("content") or ""
        return {"text": text, "usage": data.get("usage"), "model": data.get("model", model)}


# ---------------------------------------------------------------------------
class MockClient:
    """Offline stand-in for a real model.

    Rules (so the demo still does something useful without an API key):
      * "todo: buy milk"            -> calls the add_todo tool
      * "event: dentist"            -> calls add_event for tomorrow 3pm
      * "alarm: 7:30 wake up" / "timer: 25 pasta" / "buy: eggs, milk" / "ate: eggs 2" -> the Tools
      * after a tool result          -> confirms what the tool did
      * anything else                -> a friendly echo
    `complete(json_mode=True)` turns sentences like "I like ..." / "我喜欢…" into memory candidates.
    """

    name = "mock"
    _TODO = re.compile(r"^\s*(todo|待办)\s*[:：]\s*(.+)$", re.I)
    _EVENT = re.compile(r"^\s*(event|日程)\s*[:：]\s*(.+)$", re.I)
    _ALARM = re.compile(r"^\s*(alarm|闹钟)\s*[:：]\s*(\d{1,2}[:：.]\d{2})\s*(.*)$", re.I)
    _TIMER = re.compile(r"^\s*(timer|计时)\s*[:：]\s*(\d+)\s*(?:min\w*|分钟)?\s*(.*)$", re.I)
    _BUY = re.compile(r"^\s*(buy|要买)\s*[:：]\s*(.+)$", re.I)
    _ATE = re.compile(r"^\s*(ate|吃了)\s*[:：]\s*(.+?)\s*(\d+)?\s*$", re.I)
    _LIKE = re.compile(r"(I (?:really )?(?:like|love|prefer)[^.!?\n]*|我(?:很|超|最)?(?:喜欢|爱吃|讨厌|不喜欢)[^。！？\n]*)", re.I)

    async def stream(self, model, messages, tools=None, max_tokens=1200, reasoning="off"):
        last = messages[-1]
        tool_names = {t["function"]["name"] for t in (tools or [])}
        if last["role"] == "tool":
            result = json.loads(last["content"]) if last["content"].startswith("{") else {}
            from . import i18n
            text = i18n.t("mock_done", message=result.get("message", "ok"))
            async for ev in self._words(text):
                yield ev
        else:
            user_text = _text_of(last).split("<context>")[0].strip()   # ignore the appended context block
            if isinstance(last.get("content"), list) and any(p.get("type") == "image_url" for p in last["content"]):
                from . import i18n
                async for ev in self._words(i18n.t("mock_image")):
                    yield ev
                yield {"type": "done", "usage": {}, "model": "mock", "finish_reason": "stop"}
                return
            m_todo, m_event = self._TODO.match(user_text), self._EVENT.match(user_text)
            m_alarm, m_timer = self._ALARM.match(user_text), self._TIMER.match(user_text)
            m_buy, m_ate = self._BUY.match(user_text), self._ATE.match(user_text)
            if m_alarm and "set_alarm" in tool_names:
                yield {"type": "tool_call", "id": "mock_1", "name": "set_alarm",
                       "arguments": {"time": m_alarm.group(2).replace("：", ":"), "label": m_alarm.group(3).strip()}}
            elif m_timer and "start_timer" in tool_names:
                yield {"type": "tool_call", "id": "mock_1", "name": "start_timer",
                       "arguments": {"minutes": int(m_timer.group(2)), "label": m_timer.group(3).strip()}}
            elif m_buy and "add_to_shopping_list" in tool_names:
                yield {"type": "tool_call", "id": "mock_1", "name": "add_to_shopping_list",
                       "arguments": {"items": [{"name": x.strip()} for x in re.split(r"[,，、]", m_buy.group(2)) if x.strip()]}}
            elif m_ate and "update_pantry" in tool_names:
                yield {"type": "tool_call", "id": "mock_1", "name": "update_pantry",
                       "arguments": {"items": [{"name": m_ate.group(2).strip(), "delta": -int(m_ate.group(3) or 1)}]}}
            elif m_todo and "add_todo" in tool_names:
                yield {"type": "tool_call", "id": "mock_1", "name": "add_todo",
                       "arguments": {"title": m_todo.group(2).strip()}}
            elif m_event and "add_event" in tool_names:
                tz = ZoneInfo(config.tz_name())
                start = (datetime.now(tz) + timedelta(days=1)).replace(hour=15, minute=0, second=0, microsecond=0)
                yield {"type": "tool_call", "id": "mock_1", "name": "add_event",
                       "arguments": {"title": m_event.group(2).strip(), "start": start.isoformat(timespec="minutes")}}
            else:
                from . import i18n
                text = i18n.t("mock_reply", text=user_text[:80])
                async for ev in self._words(text):
                    yield ev
        yield {"type": "done", "usage": {"prompt_tokens": 0, "completion_tokens": 0}, "model": "mock",
               "finish_reason": "stop"}

    async def _words(self, text: str):
        for piece in re.findall(r"\S+\s*", text):
            await asyncio.sleep(0.01)
            yield {"type": "text", "text": piece}

    async def complete(self, model, messages, json_mode=False, max_tokens=1500):
        transcript = _text_of(messages[-1])
        if not json_mode:
            return {"text": "(mock summary)", "usage": {}, "model": "mock"}
        cands = []
        for line in transcript.splitlines():
            if not line.lower().startswith(("user:", "[user]")):
                continue
            for m in self._LIKE.finditer(line):
                cands.append({"action": "add", "content": "User says: " + m.group(1).strip(),
                              "kind": "recall", "category": "preferences", "durability": "lasting",
                              "reason": "stated preference"})
        return {"text": json.dumps({"candidates": cands[:3], "summary": "(mock summary)"}),
                "usage": {}, "model": "mock"}


def _text_of(message: dict) -> str:
    c = message.get("content")
    if isinstance(c, list):
        return "".join(p.get("text", "") for p in c if isinstance(p, dict))
    return c or ""


_client: LLMClient | None = None


def client() -> LLMClient:
    global _client
    if _client is None:
        _client = MockClient() if config.MOCK_LLM else OpenRouterClient(config.OPENROUTER_API_KEY)
    return _client


def set_client(c: LLMClient | None) -> None:
    """Swap the client (tests use this to plug in a scripted fake)."""
    global _client
    _client = c


async def complete_logged(purpose: str, model: str, messages: list[dict], **kw) -> dict:
    from . import db
    t0 = time.monotonic()
    out = await client().complete(model, messages, **kw)
    db.log_usage(purpose, out.get("model"), out.get("usage"), int((time.monotonic() - t0) * 1000))
    return out
