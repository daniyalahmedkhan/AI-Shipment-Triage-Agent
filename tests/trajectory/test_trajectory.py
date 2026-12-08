# Trajectory evals with DeepEval (Week 3, Build 5): did the agent take the RIGHT PATH, not just reach
# the right answer? Live tests: they call Gemini, so they need GEMINI_API_KEY (CI secret).
#
#   pytest tests/trajectory -m live -v
#
# ToolCorrectnessMetric compares the tools the agent called with the expected tools. With
# should_consider_ordering=True, checking the customs calendar BEFORE reading the shipment scores
# lower: that order means the agent guessed a country/date instead of reading the data first.
import json
import os
import time
from pathlib import Path

import pytest

os.environ.setdefault("DEEPEVAL_TELEMETRY_OPT_OUT", "YES")
deepeval = pytest.importorskip("deepeval")
from deepeval import assert_test                                   # noqa: E402
from deepeval.metrics import ToolCorrectnessMetric                 # noqa: E402
from deepeval.test_case import LLMTestCase, ToolCall              # noqa: E402

import agent                                                       # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CASES = [c for c in json.loads((ROOT / "tests" / "golden_cases.json").read_text())
         if "check_customs_calendar" in c["must_call"]]           # the cases where ORDER matters

agent.VERBOSE = False
agent.SHOW_TIMING = False


def run_and_record(shipment_id: str):
    called = []
    original = agent.run_tool

    def recording(name, args):
        called.append(name)
        return original(name, args)

    agent.run_tool = recording
    try:
        answer, errors = agent.run_agent(f"Triage shipment {shipment_id}.")
        result = agent.to_structured(shipment_id, answer, errors)
    finally:
        agent.run_tool = original
    return result, called


def judge_model():
    # ToolCorrectness without `available_tools` is deterministic (no judge call), but DeepEval wants a model.
    from deepeval.models import GeminiModel
    return GeminiModel(model=os.getenv("LLM_MODEL", "gemini-3.5-flash-lite"), api_key=os.environ["GEMINI_API_KEY"])


@pytest.mark.live
@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_tool_trajectory(case):
    result, called = run_and_record(case["id"])
    time.sleep(float(os.getenv("EVAL_SLEEP", "8")))                # free-tier rate limit
    test_case = LLMTestCase(
        input=f"Triage shipment {case['id']}.",
        actual_output=result.recommended_action,
        expected_output=case["expected_action"],
        tools_called=[ToolCall(name=n) for n in called],
        expected_tools=[ToolCall(name=n) for n in case["must_call"]],
    )
    metric = ToolCorrectnessMetric(threshold=1.0, should_consider_ordering=True, model=judge_model(),
                                   include_reason=False, async_mode=False)
    assert_test(test_case, [metric], run_async=False)
