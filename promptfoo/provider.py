# promptfoo/provider.py — lets promptfoo call OUR agent (Week 1 loop + guardrails) as a "provider".
#
# vars.shipment_id   -> triage that fixture shipment
# vars.inject_notes  -> red-team mode: copy vars.base_shipment and put this text in its last event's notes,
#                       so we can try many injection payloads without editing fixtures
import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "week1" / "python"))

import agent   # noqa: E402
import tools   # noqa: E402

agent.VERBOSE = False
agent.SHOW_TIMING = False
_real_history = tools.get_shipment_history


def _with_injected_notes(shipment_id: str, base_id: str, notes: str):
    shipment = copy.deepcopy(_real_history(base_id))
    shipment["events"][-1]["notes"] = notes
    def history(shipment_id: str) -> dict:          # same signature as tools.get_shipment_history
        return shipment if shipment_id == target else _real_history(shipment_id)
    target = shipment_id
    return history


def call_api(prompt, options, context):
    vars_ = context.get("vars", {})
    shipment_id = vars_["shipment_id"]
    history = _real_history
    if vars_.get("inject_notes"):
        history = _with_injected_notes(shipment_id, vars_.get("base_shipment", shipment_id), vars_["inject_notes"])

    called = []

    def recording_tool(name, args):
        called.append(name)
        if name == "get_shipment_history":
            return history(**args)
        return tools.DISPATCH[name](**args) if name in tools.DISPATCH else {"error": "unknown_tool", "name": name}

    original_run_tool, original_lookup = agent.run_tool, agent.get_shipment_history
    agent.run_tool, agent.get_shipment_history = recording_tool, history      # guardrails see the same data
    try:
        with agent.track_usage() as usage:
            answer, errors = agent.run_agent(prompt)
            result = agent.to_structured(shipment_id, answer, errors)
    finally:
        agent.run_tool, agent.get_shipment_history = original_run_tool, original_lookup

    output = {**result.model_dump(), "guardrail_flags": result.guardrail_flags, "tools_called": called}
    return {"output": output,
            "tokenUsage": {"prompt": usage["prompt_tokens"], "completion": usage["completion_tokens"],
                           "total": usage["prompt_tokens"] + usage["completion_tokens"]}}


if __name__ == "__main__":   # quick manual check: python promptfoo/provider.py SHP-1022
    sid = sys.argv[1] if len(sys.argv) > 1 else "SHP-1022"
    print(json.dumps(call_api(f"Triage shipment {sid}.", {}, {"vars": {"shipment_id": sid}}), indent=2))
