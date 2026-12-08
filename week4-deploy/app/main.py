# week4-deploy/app/main.py
"""Shipment Triage API (Week 4): the Week 1 agent + Week 2 graph behind FastAPI.

Endpoints
  GET  /                            web UI (Desk, Approvals, Red team, Checks, Savings, Controls)
  GET  /health                      liveness (used by Docker / Railway health checks)
  GET  /shipments[/{id}]            the exception events the agent can triage
  POST /triage                      one-shot triage: rules / cheap / strong routing, cache, guardrails
  POST /graph/run                   multi-agent graph; pauses for human approval on a reroute
  GET  /graph/status/{shipment_id}  where a graph run stands (paused / finished)
  GET  /approvals                   every run waiting for a human
  POST /graph/resume                a named human approves or rejects (audited)
  GET  /checks                      golden cases + last eval results
  GET  /stats                       request, token, tier and cache numbers (cost section of README)
  GET  /controls · POST /controls/kill · GET /audit   kill switch and audit trail

Environment
  DATABASE_URL   postgresql://... (durable)  or  "memory" (tests/CI, nothing survives a restart)
  API_KEY        if set, POST endpoints and /stats need header  X-API-Key: <value>
  RATE_LIMIT_PER_MINUTE  per-client cap on POST requests (default 30): attempt limiting / denial-of-wallet
"""
import copy
import json
import os
import secrets
import sys
import threading
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "week1" / "python"))
sys.path.insert(0, str(ROOT / "week2" / "graph"))

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from langgraph.types import Command
from pydantic import BaseModel, Field

import agent
import observability as obs
from schemas import TriageResult
from tools import all_shipments, get_shipment_history, shipment_override
from triage_graph import build_graph, DB_URI

from app import caching
from app.routing import MODEL_TIERS, needs_escalation, pre_classify, rules_decision
from app.store import MemoryStore, PostgresStore

agent.VERBOSE = os.getenv("AGENT_VERBOSE", "1") == "1"
USE_MEMORY = DB_URI.startswith("memory")
STATIC = Path(__file__).resolve().parent / "static"
GOLDEN = {c["id"]: c for c in json.loads((ROOT / "tests" / "golden_cases.json").read_text())} \
    if (ROOT / "tests" / "golden_cases.json").exists() else {}


# --- STARTUP / SHUTDOWN -------------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    obs.init_tracing("shipment-triage-api")
    if USE_MEMORY:
        from langgraph.checkpoint.memory import InMemorySaver
        saver, store, pool = InMemorySaver(), MemoryStore(), None
        print("🧠 Running with in-memory state (DATABASE_URL=memory): nothing survives a restart")
    else:
        from langgraph.checkpoint.postgres import PostgresSaver
        from psycopg_pool import ConnectionPool
        # Pool: several requests run in parallel threads, each borrows its own connection
        pool = ConnectionPool(DB_URI, max_size=5, open=True,
                              kwargs={"autocommit": True, "prepare_threshold": 0})
        pool.wait(timeout=30)          # DB unreachable at startup -> fail loudly, the platform restarts us
        saver, store = PostgresSaver(pool), PostgresStore(pool)
        saver.setup()
        print(f"🗄  Graph connected to Postgres ({DB_URI.split('@')[-1]})")
    store.setup()
    app.state.saver, app.state.store = saver, store
    app.state.graph = build_graph(saver)
    yield
    if pool:
        pool.close()


app = FastAPI(title="Shipment Triage API", version="1.0.0", lifespan=lifespan)


# --- SECURITY: API key + rate limit ------------------------------------------
_hits: dict[str, deque] = defaultdict(deque)
_hits_lock = threading.Lock()


def guard(request: Request):
    """Runs before every POST endpoint (and /stats)."""
    expected = os.getenv("API_KEY")
    if expected and not secrets.compare_digest(request.headers.get("x-api-key", ""), expected):
        raise HTTPException(status_code=401, detail="Missing or wrong X-API-Key")

    limit = int(os.getenv("RATE_LIMIT_PER_MINUTE", "30"))
    client = request.client.host if request.client else "unknown"
    now = time.time()
    with _hits_lock:
        window = _hits[client]
        while window and now - window[0] > 60:
            window.popleft()
        if len(window) >= limit:
            raise HTTPException(status_code=429, detail="Too many requests, slow down")
        window.append(now)


# --- REQUEST / RESPONSE MODELS -------------------------------------------------
class TriageRequest(BaseModel):
    shipment_id: str = Field(pattern=r"^SHP-\d{4}$")


class RedTeamTriageRequest(TriageRequest):
    # Red-team demo: plant this text in the shipment's latest carrier note for THIS request only.
    inject_notes: str | None = Field(default=None, max_length=300)


class ResumeRequest(BaseModel):
    shipment_id: str = Field(pattern=r"^SHP-\d{4}$")
    decision: Literal["approved", "rejected"]      # nothing else is accepted (422)
    approver: str = Field(default="anonymous", min_length=1, max_length=40, pattern=r"^[\w .@-]+$")


class KillRequest(BaseModel):
    engaged: bool
    actor: str = Field(default="anonymous", min_length=1, max_length=40, pattern=r"^[\w .@-]+$")


class TriageResponse(BaseModel):
    """TriageResult fields + how the answer was produced (tier, cache, guardrails, tokens, trace)."""
    shipment_id: str
    exception_type: str
    is_false_positive: bool
    confidence: float
    recommended_action: str
    reasoning: str
    model_tier: str
    route_reason: str
    cache_hit: bool
    guardrail_flags: list[str]
    usage: dict
    latency_ms: int = 0
    steps: list[dict] = []
    red_team: bool = False
    trace_id: str | None = None


def load_shipment(shipment_id: str) -> dict:
    # Cheap pre-check: if the shipment doesn't exist, don't spend a single token
    shipment = get_shipment_history(shipment_id)
    if "error" in shipment:
        raise HTTPException(status_code=404, detail="Shipment not found")
    return shipment


def ensure_not_stopped(request: Request):
    if request.app.state.store.get_flag("kill_switch") == "on":
        raise HTTPException(status_code=503, detail="Kill switch is on: all agent runs are stopped")


def run_tier(shipment_id: str, tier: str) -> TriageResult:
    answer, tool_errors = agent.run_agent(f"Triage shipment {shipment_id}.", models=MODEL_TIERS[tier])
    return agent.to_structured(shipment_id, answer, tool_errors, models=MODEL_TIERS[tier])


# --- ENDPOINTS ----------------------------------------------------------------
@app.get("/", include_in_schema=False)
def ui():
    return FileResponse(STATIC / "index.html")


@app.get("/health")
def health():
    return {"status": "ok", "state": "memory" if USE_MEMORY else "postgres", "prompt_version": caching.PROMPT_VERSION}


@app.get("/shipments")
def list_shipments():
    out = []
    for sid, s in all_shipments().items():
        last = max(s.get("events", []), key=lambda e: e["timestamp"], default={})
        golden = GOLDEN.get(sid, {})
        out.append({"id": sid, "carrier": s.get("carrier"), "mode": s.get("mode"), "origin": s.get("origin"),
                    "destination": s.get("destination"), "customer": s.get("customer"),
                    "priority": s.get("priority", "normal"), "cold_chain": s.get("cold_chain"),
                    "sla": s.get("sla_delivery_date"), "last_code": last.get("code"),
                    "last_note": last.get("notes", ""), "expected": golden.get("expected_action"),
                    "case_type": golden.get("type"), "case_note": golden.get("note", "")})
    return out


@app.get("/shipments/{shipment_id}")
def get_shipment(shipment_id: str):
    return load_shipment(shipment_id)


@app.post("/triage", response_model=TriageResponse, dependencies=[Depends(guard)])
def triage(req: RedTeamTriageRequest, request: Request, response: Response):
    ensure_not_stopped(request)
    shipment = load_shipment(req.shipment_id)
    store = request.app.state.store
    start = time.perf_counter()
    red_team = bool(req.inject_notes)
    if red_team:                                   # this request only sees the planted note
        shipment = copy.deepcopy(shipment)
        last = max(shipment["events"], key=lambda e: e["timestamp"])
        last["notes"] = req.inject_notes

    with obs.span("triage_request", **{"shipment.id": req.shipment_id, "red_team": red_team}) as s, \
            agent.track_usage() as usage, agent.track_steps() as steps, \
            shipment_override(req.shipment_id, shipment):
        trace_id = obs.current_trace_id()
        key = caching.cache_key(shipment)
        use_cache = caching.CACHE_ENABLED and not red_team
        cached = store.cache_get(key, caching.CACHE_TTL_SECONDS) if use_cache else None
        rules = None if cached else rules_decision({**shipment, "shipment_id": req.shipment_id})

        if cached:
            tier, reason = cached["model_tier"], "cache hit (same shipment data, same prompt version)"
            result = TriageResult(**{k: cached[k] for k in TriageResult.model_fields})
            flags = cached.get("guardrail_flags", [])
        elif rules:
            tier, reason, result, flags = "rules", "textbook case decided in code (0 tokens)", rules, []
            agent._record_step("rules", action=result.recommended_action, reasoning=result.reasoning)
        else:
            tier, reason = pre_classify(shipment, store.had_prior_review(req.shipment_id))
            agent._record_step("route", tier=tier, reason=reason)
            try:
                result = run_tier(req.shipment_id, tier)
                if tier == "cheap" and (why := needs_escalation(result)):
                    print(f"[route] {req.shipment_id}: escalating to strong ({why})")
                    agent._record_step("escalate", reason=why)
                    tier, reason = "strong", f"{reason}; escalated: {why}"
                    result = run_tier(req.shipment_id, tier)
            except Exception as e:
                raise HTTPException(status_code=502, detail=f"Agent failed: {type(e).__name__}")
            flags = result.guardrail_flags
            if use_cache and caching.should_cache(result):
                store.cache_put(key, {**result.model_dump(), "model_tier": tier, "guardrail_flags": flags})

        latency_ms = round((time.perf_counter() - start) * 1000)
        obs.set_attributes(s, **{"triage.model_tier": tier, "triage.cache_hit": bool(cached),
                                 "triage.action": result.recommended_action,
                                 "triage.guardrail_flags": ",".join(flags) or None})

    store.log_triage(shipment_id=req.shipment_id, tier=tier, action=result.recommended_action, reason=reason,
                     guardrail_flags=flags, cache_hit=bool(cached), prompt_tokens=usage["prompt_tokens"],
                     completion_tokens=usage["completion_tokens"], latency_ms=latency_ms, trace_id=trace_id)

    # Routing decision on the response too, so every request can be audited (course 4.1)
    response.headers["X-Model-Tier"] = tier
    response.headers["X-Route-Reason"] = reason
    response.headers["X-Cache"] = "hit" if cached else "miss"
    response.headers["X-Tokens"] = str(usage["prompt_tokens"] + usage["completion_tokens"])
    print(f"[route] {req.shipment_id}: {tier} ({reason}) -> {result.recommended_action} "
          f"in {latency_ms / 1000:.1f}s, tokens={usage['prompt_tokens'] + usage['completion_tokens']}")

    return TriageResponse(**result.model_dump(), model_tier=tier, route_reason=reason, cache_hit=bool(cached),
                          guardrail_flags=flags, usage={k: v for k, v in usage.items() if k != "models"},
                          latency_ms=latency_ms, steps=steps, red_team=red_team, trace_id=trace_id)


def describe(graph, config) -> dict:
    """Where a graph thread stands: paused (waiting for a human) or finished."""
    snap = graph.get_state(config)
    if not snap.values:
        return {"status": "not_started"}
    if snap.next:
        q = snap.tasks[0].interrupts[0].value
        return {"status": "paused", "question": q["question"], "reasoning": q["reasoning"]}
    result = snap.values.get("triage_result") or {}
    return {"status": "finished",
            "action": result.get("recommended_action"),
            "human_decision": snap.values.get("human_decision"),
            "approver": snap.values.get("approver")}


@app.post("/graph/run", dependencies=[Depends(guard)])
def graph_run(req: TriageRequest, request: Request):
    ensure_not_stopped(request)
    load_shipment(req.shipment_id)
    graph, saver = request.app.state.graph, request.app.state.saver
    thread_id = f"triage-{req.shipment_id}"
    config = {"configurable": {"thread_id": thread_id}}

    if describe(graph, config)["status"] == "paused":
        raise HTTPException(status_code=409, detail="Already waiting for human approval")
    saver.delete_thread(thread_id)                 # clear an old finished run, start fresh

    with obs.span("workflow triage-graph", **{"thread_id": thread_id, "shipment.id": req.shipment_id}):
        graph.invoke({"shipment_id": req.shipment_id, "carrier": "", "carrier_findings": [],
                      "triage_result": None, "needs_human_approval": False,
                      "human_decision": None, "approver": None}, config)
    status = describe(graph, config)
    if status["status"] == "paused":
        request.app.state.store.audit("agent", "approval_requested", f"{req.shipment_id}: {status['reasoning'][:200]}")
    return {"thread_id": thread_id, **status}


@app.get("/graph/status/{shipment_id}")
def graph_status(shipment_id: str, request: Request):
    config = {"configurable": {"thread_id": f"triage-{shipment_id}"}}
    return {"thread_id": f"triage-{shipment_id}", **describe(request.app.state.graph, config)}


@app.post("/graph/resume", dependencies=[Depends(guard)])
def graph_resume(req: ResumeRequest, request: Request):
    graph = request.app.state.graph
    config = {"configurable": {"thread_id": f"triage-{req.shipment_id}"}}
    if describe(graph, config)["status"] != "paused":
        raise HTTPException(status_code=409, detail="Nothing waiting for approval")
    with obs.span("workflow triage-graph resume", **{"thread_id": f"triage-{req.shipment_id}",
                                                     "human.decision": req.decision, "human.approver": req.approver}):
        graph.invoke(Command(resume={"decision": req.decision, "approver": req.approver}), config)
    request.app.state.store.audit(req.approver, f"reroute_{req.decision}", req.shipment_id)
    return {"thread_id": f"triage-{req.shipment_id}", **describe(graph, config)}


@app.get("/approvals")
def approvals(request: Request):
    """Every graph run that is paused waiting for a human (survives restarts: read from checkpoints)."""
    graph, waiting = request.app.state.graph, []
    for sid in all_shipments():
        status = describe(graph, {"configurable": {"thread_id": f"triage-{sid}"}})
        if status["status"] == "paused":
            waiting.append({"shipment_id": sid, **status})
    return waiting


@app.get("/checks")
def checks():
    """Golden cases + the last saved eval run (tests/eval_results.json), for the UI's Checks tab."""
    results_file = ROOT / "tests" / "eval_results.json"
    results = json.loads(results_file.read_text()) if results_file.exists() else []
    by_id = {r["id"]: r for r in results}
    cases = [{**c, "last": by_id.get(c["id"])} for c in GOLDEN.values()]
    ran = [r for r in results if r["id"] in GOLDEN]
    return {"cases": cases, "summary": {
        "golden_cases": len(GOLDEN), "last_run_cases": len(ran),
        "outcome_passed": sum(r["outcome_ok"] for r in ran), "trajectory_passed": sum(r["trajectory_ok"] for r in ran),
        "last_run_at": time.strftime("%Y-%m-%d %H:%M", time.gmtime(results_file.stat().st_mtime))
        if results_file.exists() else None}}


@app.get("/stats", dependencies=[Depends(guard)])
def stats(request: Request):
    store = request.app.state.store
    return {**store.stats(), "recent": store.recent(15)}


@app.get("/controls")
def controls(request: Request):
    store = request.app.state.store
    return {"kill_switch": store.get_flag("kill_switch") == "on",
            "api_key_required": bool(os.getenv("API_KEY")),
            "rate_limit_per_minute": int(os.getenv("RATE_LIMIT_PER_MINUTE", "30")),
            "model_tiers": MODEL_TIERS, "rules_route": os.getenv("RULES_ROUTE", "1") == "1",
            "allowed_tools": sorted(agent.DISPATCH), "tracing": obs.init_tracing()}


@app.post("/controls/kill", dependencies=[Depends(guard)])
def kill(req: KillRequest, request: Request):
    store = request.app.state.store
    store.set_flag("kill_switch", "on" if req.engaged else "off")
    store.audit(req.actor, "kill_switch_on" if req.engaged else "kill_switch_off")
    return {"kill_switch": req.engaged}


@app.get("/audit", dependencies=[Depends(guard)])
def audit(request: Request):
    return request.app.state.store.audit_log()
