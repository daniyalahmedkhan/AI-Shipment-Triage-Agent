# week1/python/concurrency.py
"""Run tool calls in parallel when it is safe (Week 4, Build 8).

Rule from the course: READ-ONLY tool calls in the same turn can run at the same time;
anything that writes must run one after another (order matters, and two writers can clash).
"""
import contextvars
from concurrent.futures import ThreadPoolExecutor

import observability as obs

# Tools that only read data. A tool that changes anything must NOT be listed here.
READ_ONLY_TOOLS = {"get_shipment_history", "check_customs_calendar", "get_carrier_scorecard"}
MAX_WORKERS = 4


def can_run_in_parallel(names: list[str]) -> bool:
    return len(names) > 1 and all(n in READ_ONLY_TOOLS for n in names)


def run_calls(calls: list[tuple[str, dict]], run_one) -> list[dict]:
    """Run [(name, args), ...] and return results in the SAME order as the calls."""
    names = [name for name, _ in calls]
    if not can_run_in_parallel(names):
        return [run_one(name, args) for name, args in calls]

    ctx = obs.attach_context()                     # keep worker threads inside the same trace
    parent = contextvars.copy_context()            # per-request state (usage, steps, overrides) too

    def work(call):
        def inner():
            with obs.use_context(ctx):
                return run_one(*call)
        return parent.copy().run(inner)

    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(calls))) as pool:
        return list(pool.map(work, calls))         # map() keeps the original order
