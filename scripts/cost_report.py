# scripts/cost_report.py — before/after cost numbers for the README (capstone requirement 8).
#
#   python scripts/cost_report.py            # needs GEMINI_API_KEY; ~10 shipments x 3 runs, takes a few minutes
#
# Compares, on the same shipments:
#   A. baseline      every shipment on the STRONG model, no cache       (what we'd do without Build 8)
#   B. routing       code pre-classifier picks cheap/strong, escalates   (first time we see each shipment)
#   C. routing+cache same shipments again, data unchanged               (repeat traffic: result cache)
# Prices are per 1M tokens and only estimates: check https://ai.google.dev/gemini-api/docs/pricing
# and override with PRICES='{"model-name": [input, output], ...}'.
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for sub in ("week1/python", "week2/graph", "week4-deploy"):
    sys.path.insert(0, str(ROOT / sub))
os.environ["DATABASE_URL"] = "memory"
os.environ.setdefault("AGENT_VERBOSE", "0")
os.environ.setdefault("RATE_LIMIT_PER_MINUTE", "1000")
os.environ.pop("API_KEY", None)

import agent                                     # noqa: E402
from app.routing import MODEL_TIERS               # noqa: E402

agent.VERBOSE = agent.SHOW_TIMING = False

PRICES = {                                       # USD per 1M tokens: [input, output] (estimates, see above)
    "gemini-3.5-flash-lite": [0.30, 2.50],
    "gemini-3.1-flash-lite": [0.25, 1.50],
    "gemini-3.5-flash": [1.50, 9.00],
    "gemini-3.8-flash": [0.75, 3.75],
}
PRICES.update(json.loads(os.getenv("PRICES", "{}")))
SHIPMENTS = ["SHP-1001", "SHP-1004", "SHP-1007", "SHP-1008", "SHP-1009",
             "SHP-1010", "SHP-1002", "SHP-1005", "SHP-1006", "SHP-1003"]
SLEEP = float(os.getenv("EVAL_SLEEP", "10"))
# A provider failure (timeout, 5xx, rate limit / quota) is not a cost saving: count it and refuse to report.
PROVIDER_ERROR = re.compile(r"APITimeoutError|InternalServerError|RateLimitError|APIConnectionError|NotFoundError|"
                            r"ServiceUnavailable|all models unavailable|Could not produce a valid result", re.I)


def cost(calls: list[tuple[str, int, int]]) -> float:
    total = 0.0
    for model, prompt, completion in calls:
        price_in, price_out = PRICES.get(model, PRICES[MODEL_TIERS["strong"][0]])
        total += prompt / 1e6 * price_in + completion / 1e6 * price_out
    return total


# Record (model, prompt_tokens, completion_tokens) for every LLM call
_calls: list[tuple[str, int, int]] = []
_original_record = agent._record_usage


def recording(model, response):
    numbers = _original_record(model, response)
    _calls.append((model, numbers["prompt_tokens"], numbers["completion_tokens"]))
    return numbers


agent._record_usage = recording


def run_baseline() -> dict:
    _calls.clear()
    start, failed = time.perf_counter(), []
    for sid in SHIPMENTS:
        answer, errors = agent.run_agent(f"Triage shipment {sid}.", models=MODEL_TIERS["strong"])
        result = agent.to_structured(sid, answer, errors, models=MODEL_TIERS["strong"])
        if PROVIDER_ERROR.search(f"{answer} {result.reasoning}"):
            failed.append(sid)
        time.sleep(SLEEP)
    out = summary("A. baseline (all strong, no cache)", time.perf_counter() - start - SLEEP * len(SHIPMENTS))
    out["failed"] = failed
    return out


def run_routed(client, label: str) -> dict:
    _calls.clear()
    start, hits, tiers, failed = time.perf_counter(), 0, {}, []
    for sid in SHIPMENTS:
        r = client.post("/triage", json={"shipment_id": sid})
        if r.status_code != 200 or PROVIDER_ERROR.search(r.json().get("reasoning", "")):
            failed.append(sid)
        hits += r.headers.get("x-cache") == "hit"
        tier = r.headers.get("x-model-tier", "?")
        tiers[tier] = tiers.get(tier, 0) + 1
        if r.headers.get("x-cache") != "hit":
            time.sleep(SLEEP)
    out = summary(label, time.perf_counter() - start)
    out.update(cache_hits=hits, tiers=tiers, failed=failed)
    return out


def summary(label: str, seconds: float) -> dict:
    prompt = sum(c[1] for c in _calls)
    completion = sum(c[2] for c in _calls)
    return {"label": label, "llm_calls": len(_calls), "prompt_tokens": prompt, "completion_tokens": completion,
            "usd": cost(_calls), "usd_per_1k_triages": cost(_calls) / len(SHIPMENTS) * 1000,
            "seconds_llm": round(max(seconds, 0), 1)}


def main():
    if not os.getenv("GEMINI_API_KEY"):
        sys.exit("Set GEMINI_API_KEY first")
    from fastapi.testclient import TestClient
    from app import main as api

    rows = [run_baseline()]
    with TestClient(api.app) as client:
        rows.append(run_routed(client, "B. routing (first pass)"))
        rows.append(run_routed(client, "C. routing + result cache (repeat pass)"))

    problems = {r["label"]: r["failed"] for r in rows if r["failed"]}
    if problems or not rows[0]["llm_calls"]:
        for label, sids in problems.items():
            print(f"⚠️  {label}: provider errors on {', '.join(sids)}")
        sys.exit("❌ The model provider failed (timeout / 5xx / quota), so these numbers would be wrong. "
                 "Nothing was written. Wait for the quota to reset (or raise EVAL_SLEEP) and run again.")
    base = rows[0]["usd"]
    lines = ["| Scenario | LLM calls | Input tokens | Output tokens | Est. cost / 1,000 triages | vs baseline |",
             "| --- | ---: | ---: | ---: | ---: | ---: |"]
    for i, r in enumerate(rows):
        change = "baseline" if i == 0 else f"{(r['usd'] / base - 1) * 100:+.0f}%"
        lines.append(f"| {r['label']} | {r['llm_calls']} | {r['prompt_tokens']:,} | {r['completion_tokens']:,} | "
                     f"${r['usd_per_1k_triages']:.2f} | {change} |")
    extra = (f"\nRouting split (pass B): {rows[1]['tiers']}. Cache hits (pass C): {rows[2]['cache_hits']}/"
             f"{len(SHIPMENTS)}. Shipments: {', '.join(SHIPMENTS)}. Prices used (USD/1M in, out): {PRICES}.")
    report = "\n".join(lines) + "\n" + extra + "\n"
    print(report)
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "docs" / "cost_report.md").write_text(
        f"# Cost report\n\nGenerated by `python scripts/cost_report.py` on {time.strftime('%Y-%m-%d')}.\n\n{report}")
    print("Saved to docs/cost_report.md")


if __name__ == "__main__":
    main()
