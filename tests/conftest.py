# Shared test setup: import paths + a fake LLM so most tests run offline (no API key, no cost).
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for sub in ("week1/python", "week2/graph", "week4-deploy"):
    sys.path.insert(0, str(ROOT / sub))

os.environ.setdefault("DATABASE_URL", "memory")       # API tests never need a real database
os.environ.setdefault("AGENT_VERBOSE", "0")


def has_live_key() -> bool:
    key = os.getenv("GEMINI_API_KEY", "")
    return bool(key) and key != "missing-key"


def pytest_collection_modifyitems(config, items):
    if has_live_key():
        return
    skip = pytest.mark.skip(reason="live test: set GEMINI_API_KEY to run")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip)


# --- Fake LLM ------------------------------------------------------------------
def completion(content=None, tool_calls=None, prompt_tokens=100, completion_tokens=20, finish="stop"):
    """Build a real openai ChatCompletion object (same shape Gemini's OpenAI endpoint returns)."""
    from openai.types.chat import ChatCompletion
    message = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = [
            {"id": f"call_{i}", "type": "function",
             "function": {"name": name, "arguments": json.dumps(args)}}
            for i, (name, args) in enumerate(tool_calls)
        ]
        finish = "tool_calls"
    return ChatCompletion.model_validate({
        "id": "fake", "object": "chat.completion", "created": 0, "model": "fake-model",
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                  "total_tokens": prompt_tokens + completion_tokens},
    })


class FakeLLM:
    """Replays a script of responses. `structured` answers the to_structured() JSON call."""

    def __init__(self, script, structured=None):
        self.script = list(script)
        self.structured = structured
        self.calls = []

    def __call__(self, model, messages, **kwargs):
        self.calls.append({"model": model, "kwargs": kwargs, "messages": messages})
        if "response_format" in kwargs:
            return completion(content=json.dumps(self.structured))
        return self.script.pop(0)


@pytest.fixture
def fake_llm(monkeypatch):
    import agent

    def install(script, structured=None):
        fake = FakeLLM(script, structured)
        monkeypatch.setattr(agent.client.chat.completions, "create", fake)
        return fake
    return install


def triage_json(shipment_id, action, confidence=0.9, exception_type="other", false_positive=False):
    return {"shipment_id": shipment_id, "exception_type": exception_type, "is_false_positive": false_positive,
            "confidence": confidence, "recommended_action": action, "reasoning": "fake reasoning"}
