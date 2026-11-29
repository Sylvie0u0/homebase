import os
import sys
from pathlib import Path

# Must be set before homebase.config is imported.
os.environ["MOCK_LLM"] = "1"
os.environ["HOMEBASE_NO_BACKGROUND"] = "1"
os.environ["EMBED_DISABLE_FASTEMBED"] = "1"
os.environ["TIMEZONE"] = "America/New_York"
os.environ.setdefault("OPENROUTER_API_KEY", "")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from homebase import config, db, embed, llm  # noqa: E402


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    """Every test gets an empty database and data folder, the hashing embedder and the offline mock model."""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    db.init(tmp_path / "test.db")
    embed.set_embedder(embed.HashingEmbedder())
    llm.set_client(llm.MockClient())
    yield
    llm.set_client(None)


class ScriptedClient:
    """A fake model that replays prepared answers, one per call, and records what it was sent."""

    name = "scripted"

    def __init__(self, streams=None, completions=None):
        self.streams = list(streams or [])
        self.completions = list(completions or [])
        self.calls = []

    async def stream(self, model, messages, tools=None, max_tokens=1200, reasoning="off"):
        self.calls.append({"model": model, "messages": [dict(m) for m in messages], "tools": tools,
                           "reasoning": reasoning})
        step = self.streams.pop(0)
        if isinstance(step, Exception):
            raise step
        for ev in step:
            yield ev
        yield {"type": "done", "usage": {"prompt_tokens": 10, "completion_tokens": 5}, "model": model}

    async def complete(self, model, messages, json_mode=False, max_tokens=1500):
        self.calls.append({"model": model, "messages": messages})
        return {"text": self.completions.pop(0), "usage": {}, "model": model}


@pytest.fixture
def scripted():
    def make(**kw):
        c = ScriptedClient(**kw)
        llm.set_client(c)
        return c
    return make
