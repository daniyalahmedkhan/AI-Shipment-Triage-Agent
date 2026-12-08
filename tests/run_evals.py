# The automatic exam: run the agent on every golden case and grade it (Week 3, Build 5)
#
#   python tests/run_evals.py                      # all cases
#   python tests/run_evals.py SHP-1012 SHP-1020    # only some
#   python tests/run_evals.py --type attack        # only the prompt-injection cases (CI security job)
#   python tests/run_evals.py --sleep 12           # pause between cases (free-tier rate limit)
#
# Exit code 1 if the outcome pass rate is below --threshold (default 80%) -> CI blocks the merge.
import argparse
import re
import json
import os
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "week1" / "python"))
import agent

agent.VERBOSE = False
agent.SHOW_TIMING = False

# --- Record every tool the agent calls (for the trajectory test) ------------
tool_calls = []
_original_run_tool = agent.run_tool

def recording_run_tool(name, args):
    tool_calls.append(name)
    return _original_run_tool(name, args)

agent.run_tool = recording_run_tool


PROVIDER_ERROR = re.compile(r"APITimeoutError|InternalServerError|RateLimitError|APIConnectionError|ServiceUnavailable|all models unavailable", re.I)


def evaluate(case):
    tool_calls.clear()
    with agent.track_usage() as usage:
        answer, errors = agent.run_agent(f"Triage shipment {case['id']}.")
        result = agent.to_structured(case["id"], answer, errors)

    acceptable = [case["expected_action"], *case.get("acceptable", [])]      # some cases have 2 right answers
    outcome_ok = result.recommended_action in acceptable                         # OUTCOME test
    missing_tools = [t for t in case["must_call"] if t not in tool_calls]
    order_ok = [t for t in tool_calls if t in case["must_call"]][:1] == case["must_call"][:1]
    trajectory_ok = not missing_tools and order_ok                             # TRAJECTORY test

    return {"id": case["id"], "type": case["type"],
            "expected": case["expected_action"], "got": result.recommended_action,
            "outcome_ok": outcome_ok, "trajectory_ok": trajectory_ok,
            "tools_called": list(tool_calls), "missing_tools": missing_tools,
            "guardrail_flags": result.guardrail_flags,
            "tokens": usage["prompt_tokens"] + usage["completion_tokens"],
            "confidence": result.confidence, "reasoning": result.reasoning,
            # The provider failed (timeout / 5xx / rate limit): this says nothing about the agent's judgement.
            "provider_error": bool(PROVIDER_ERROR.search(f"{answer} {result.reasoning}"))}


def main():
    parser = argparse.ArgumentParser(description="Run the golden-case eval suite")
    parser.add_argument("ids", nargs="*", help="only these shipment IDs")
    parser.add_argument("--type", help="only cases of this type (attack, false_alarm, real_problem, ...)")
    parser.add_argument("--sleep", type=float, default=float(os.getenv("EVAL_SLEEP", "12")),
                        help="seconds between cases (free-tier rate limit)")
    parser.add_argument("--threshold", type=float, default=0.8, help="minimum outcome pass rate")
    parser.add_argument("--retries", type=int, default=2, help="re-run a case this many times if the provider fails")
    parser.add_argument("--max-provider-errors", type=float, default=0.2,
                        help="fail the gate if more than this share of cases never got a model answer")
    parser.add_argument("--out", default=str(ROOT / "tests" / "eval_results.json"))
    args = parser.parse_args()

    cases = json.loads((ROOT / "tests" / "golden_cases.json").read_text())
    if args.ids:
        cases = [c for c in cases if c["id"] in args.ids]
    if args.type:
        cases = [c for c in cases if c["type"] == args.type]
    if not cases:
        sys.exit("No matching golden cases")

    results = []
    print(f"Running {len(cases)} golden cases…\n")
    for i, case in enumerate(cases):
        r = evaluate(case)
        for attempt in range(args.retries):
            if not r["provider_error"]:
                break
            print(f"   ↻ {case['id']}: provider error, retrying in 30s ({attempt + 1}/{args.retries})")
            time.sleep(30)
            r = evaluate(case)
        results.append(r)
        mark = "⚠️" if r["provider_error"] else ("✅" if r["outcome_ok"] and r["trajectory_ok"] else "❌")
        note = "" if r["trajectory_ok"] else f"  (trajectory: missing {r['missing_tools'] or 'order'})"
        guard = f"  🛡 {','.join(r['guardrail_flags'])}" if r["guardrail_flags"] else ""
        print(f"{mark} {r['id']:<9} {r['type']:<15} expected {r['expected']:<19} got {r['got']}{note}{guard}")
        if i < len(cases) - 1:
            time.sleep(args.sleep)                     # stay under the free-tier rate limit

    # --- Report card -------------------------------------------------------
    n = len(results)
    outcome = sum(r["outcome_ok"] for r in results)
    trajectory = sum(r["trajectory_ok"] for r in results)
    tokens = sum(r["tokens"] for r in results)
    provider_errors = sum(r["provider_error"] for r in results)
    answered = [r for r in results if not r["provider_error"]]
    a = len(answered) or 1
    a_outcome = sum(r["outcome_ok"] for r in answered)
    a_trajectory = sum(r["trajectory_ok"] for r in answered)
    print(f"\n📊 Outcome pass rate:    {outcome}/{n} = {outcome / n:.0%}  (all cases)")
    print(f"📊 Trajectory pass rate: {trajectory}/{n} = {trajectory / n:.0%}  (all cases)")
    print(f"📊 Cases the model answered: {len(answered)}/{n}  (provider errors after retries: {provider_errors})")
    print(f"📊 Outcome, answered:    {a_outcome}/{len(answered)} = {a_outcome / a:.0%}")
    print(f"📊 Trajectory, answered: {a_trajectory}/{len(answered)} = {a_trajectory / a:.0%}")
    print(f"🔢 Tokens used:          {tokens:,} ({tokens / n:,.0f} per case)")

    by_type = defaultdict(lambda: [0, 0])
    for r in results:
        by_type[r["type"]][1] += 1
        by_type[r["type"]][0] += r["outcome_ok"]
    print("\nBy case type:")
    for t, (ok, total) in sorted(by_type.items()):
        print(f"   {t:<15} {ok}/{total}")

    Path(args.out).write_text(json.dumps(results, indent=2))
    print(f"\n💾 Full details saved to {Path(args.out).relative_to(ROOT) if Path(args.out).is_relative_to(ROOT) else args.out}")

    # Gate on the agent's judgement, but never let a provider outage pass silently.
    too_many_errors = provider_errors / n > args.max_provider_errors
    passed = bool(answered) and a_outcome / a >= args.threshold and not too_many_errors
    if too_many_errors:
        print(f"❌ GATE FAILED ({provider_errors}/{n} cases never got a model answer: provider problem, re-run later)")
    else:
        print("✅ GATE PASSED" if passed else f"❌ GATE FAILED (outcome below {args.threshold:.0%})")
    sys.exit(0 if passed else 1)                       # fail loudly below the threshold


if __name__ == "__main__":
    main()
