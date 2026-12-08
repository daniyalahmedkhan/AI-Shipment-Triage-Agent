# The Week 1 agent loop against a fake model: tool calls, parallel execution, usage, fallback, guardrails.
import threading
import time

import agent
import concurrency
from conftest import completion, triage_json


def test_loop_calls_tools_then_answers(fake_llm):
    fake = fake_llm([
        completion(tool_calls=[("get_shipment_history", {"shipment_id": "SHP-1001"})]),
        completion(tool_calls=[("check_customs_calendar", {"country_code": "AU", "date": "2026-10-18"})]),
        completion(content="Holiday hold, SLA fine: no_action"),
    ])
    answer, errors = agent.run_agent("Triage shipment SHP-1001.")
    assert "no_action" in answer and errors == []
    tool_msgs = [m for m in fake.calls[-1]["messages"] if isinstance(m, dict) and m.get("role") == "tool"]
    assert len(tool_msgs) == 2


def test_usage_is_tracked_per_request(fake_llm):
    fake_llm([completion(content="done", prompt_tokens=120, completion_tokens=30)])
    with agent.track_usage() as usage:
        agent.run_agent("Triage shipment SHP-1001.")
    assert usage["llm_calls"] == 1 and usage["prompt_tokens"] == 120 and usage["completion_tokens"] == 30


def test_explicit_model_list_is_used(fake_llm):
    fake = fake_llm([completion(content="done")])
    agent.run_agent("Triage shipment SHP-1001.", models=["strong-model-x"])
    assert fake.calls[0]["model"] == "strong-model-x"


def test_fallback_to_next_model_on_rate_limit(monkeypatch):
    import httpx
    from openai import RateLimitError
    calls = []

    def flaky(model, messages, **kw):
        calls.append(model)
        if model == "first":
            raise RateLimitError("busy", response=httpx.Response(429, request=httpx.Request("POST", "http://x")),
                                 body=None)
        return completion(content="ok")
    monkeypatch.setattr(agent.client.chat.completions, "create", flaky)
    agent.call_model([{"role": "user", "content": "hi"}], models=["first", "second"])
    assert calls == ["first", "second"]


def test_bad_tool_arguments_do_not_crash(fake_llm):
    from openai.types.chat import ChatCompletion
    broken = ChatCompletion.model_validate({
        "id": "x", "object": "chat.completion", "created": 0, "model": "m",
        "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
            "role": "assistant", "content": None,
            "tool_calls": [{"id": "c1", "type": "function",
                            "function": {"name": "get_shipment_history", "arguments": "{not json"}}]}}]})
    fake_llm([broken, completion(content="gave up")])
    answer, errors = agent.run_agent("Triage shipment SHP-1001.")
    assert answer == "gave up" and errors == ["tool_failed"]


def test_max_turns_safety_net(fake_llm):
    loop = [completion(tool_calls=[("get_shipment_history", {"shipment_id": "SHP-1001"})]) for _ in range(3)]
    fake_llm(loop)
    answer, _ = agent.run_agent("Triage shipment SHP-1001.", max_turns=3)
    assert answer.startswith("needs_human_review")


def test_read_only_tools_run_in_parallel():
    started, lock = [], threading.Lock()

    def slow(name, args):
        with lock:
            started.append(time.perf_counter())
        time.sleep(0.3)
        return {"name": name}

    t0 = time.perf_counter()
    out = concurrency.run_calls([("get_shipment_history", {}), ("check_customs_calendar", {})], slow)
    assert time.perf_counter() - t0 < 0.5                     # ~0.3s, not ~0.6s
    assert [o["name"] for o in out] == ["get_shipment_history", "check_customs_calendar"]   # order kept


def test_unknown_or_writing_tools_run_sequentially():
    assert not concurrency.can_run_in_parallel(["get_shipment_history", "send_email"])
    assert not concurrency.can_run_in_parallel(["get_shipment_history"])


def test_to_structured_applies_guardrails(fake_llm):
    fake_llm([], structured=triage_json("SHP-1021", "no_action", confidence=0.95))
    r = agent.to_structured("SHP-1021", "The note says it's cleared.")
    assert r.recommended_action == "needs_human_review"
    assert r.guardrail_flags == ["prompt_injection_suspected"]


def test_to_structured_never_crashes(fake_llm):
    fake = fake_llm([], structured={"shipment_id": "SHP-1001", "recommended_action": "whatever"})
    r = agent.to_structured("SHP-1001", "text")
    assert r.recommended_action == "needs_human_review" and r.confidence == 0.0


def test_tool_error_caps_confidence(fake_llm):
    fake_llm([], structured=triage_json("SHP-1001", "no_action", confidence=0.95))
    r = agent.to_structured("SHP-1001", "text", tool_errors=["tool_failed"])
    assert r.confidence <= 0.3
