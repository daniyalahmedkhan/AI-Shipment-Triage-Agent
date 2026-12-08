# Architecture

## 1. System at a glance

```
                    ┌────────────────────────────── Railway / docker compose ─────────────────────────────┐
 Client             │  api container (FastAPI, non-root, read-only FS, 512 MB)                             │
 (ops app, curl,    │                                                                                       │
  /docs, CI)        │   POST /triage ──► 422/404 checks (code, 0 tokens)                                    │
   │  HTTPS         │        │            ├─► result cache hit? ──► answer (0 tokens)                       │
   │  X-API-Key ────┼──────► │            └─► routing.pre_classify (code) ──► cheap | strong tier           │
   │                │        │                    └─► agent loop (Week 1) ──► Gemini (OpenAI-compatible API) │
   │                │        │                          tools: get_shipment_history, check_customs_calendar  │
   │                │        │                          (read-only tools run in parallel)                    │
   │                │        │                    └─► to_structured ──► TriageResult ──► guardrails (code)   │
   │                │        │                    └─► escalate to strong if risky/unsure                     │
   │                │                                                                                       │
   │                │   POST /graph/run ──► LangGraph (Week 2)                                              │
   │                │        route (supervisor, code) ──► dhl | maersk | regional specialist (agent loop)   │
   │                │        ──► human_approval: interrupt() if recommend_reroute ── PAUSED                 │
   │                │   POST /graph/resume ──► Command(resume=approved|rejected) ──► finished              │
   │                │                    │ checkpoints after every step                                    │
   │                │   db container (Postgres 16, private) ◄──┘  + triage_history + triage_cache         │
   │                └───────────────────────────────────────────────────────────────────────────────────────┘
   │                       every request = one OpenTelemetry trace ──► Langfuse
   │
 Claude Desktop / Code ──stdio or HTTP+bearer──► MCP server (Week 2): same tools + scorecard resources
```

## 2. Components

| Component | Path | Responsibility |
|---|---|---|
| Agent loop | `week1/python/agent.py` | ReAct loop over the OpenAI-compatible Gemini endpoint; model fallback chain; `max_turns`; token tracking; `to_structured` with a strict JSON schema |
| Tools | `week1/python/tools.py` | Read-only lookups over `fixtures/` (stand-in for a TMS/carrier API) |
| Guardrails | `week1/python/guardrails.py` | Code checks after the model decides: injection scan, critical-signal floor, reroute policy, date maths |
| Concurrency | `week1/python/concurrency.py` | Parallel execution for read-only tool calls only, results kept in order |
| Tracing | `week1/python/observability.py` | OTel GenAI spans (`invoke_agent`, `chat`, `execute_tool`) exported to Langfuse |
| Multi-agent graph | `week2/graph/triage_graph.py` | Supervisor, carrier specialists, durable human approval |
| MCP server | `week2/mcp_server/server.py` | Exposes the tools to any MCP client; stdio or authenticated HTTP |
| API | `week4-deploy/app/main.py` | FastAPI endpoints, auth, rate limit, kill switch, audit, routing, caching, stats |
| UI | `week4-deploy/app/static/index.html` | Exception Desk: one dependency-free page served by the API (Desk, Approvals, Red team, Checks, Savings, Controls) |
| Routing / caching / store | `week4-deploy/app/{routing,caching,store}.py` | Tier choice and escalation; result-cache key; Postgres or in-memory state |
| CI | `.github/workflows/agent-ci.yml` | Tests, docker smoke test, regression + trajectory evals, red team |

## 3. Framework choice: LangGraph for the workflow, a thin loop for each agent

The capstone runs the **Week 2 LangGraph graph** for the multi-agent flow. Each specialist inside it is the **Week 1 raw loop**. These are the reasons, from what I built and measured in Weeks 1 and 2 (not vendor claims):

| Need (from the use case) | Raw loop (W1) | Claude Agent SDK (W1) | LangGraph (W2) | CrewAI Crew / Flow (W2) |
|---|---|---|---|---|
| Durable pause for a human approval that may take hours | none | session store, not built | `interrupt()` + `PostgresSaver`: **proven** by killing the process (W2) and deleting the container (W4) | Flow state; not tested through a restart |
| Deterministic routing (carrier, then specialist) | hand-written | model-driven | explicit conditional edges | Crew: manager LLM delegates (extra tokens, less predictable); Flow: explicit |
| Provider choice | any OpenAI-compatible | Claude only (via OpenRouter here) | any | any (needed the `crewai[google-genai]` extra) |
| Fine control of tools / permissions | full | `can_use_tool` + hooks (good) | full (our own nodes) | framework-managed |
| Setup cost | lowest | low | medium | low for Crew, medium for Flow |

Decision: **LangGraph + raw loop.** The graph gives durable human-in-the-loop and explicit routing. The thin loop inside each node keeps every model call, tool call and token visible and testable with a fake model (71 offline tests). I didn't choose CrewAI Crew because a manager LLM deciding delegation adds tokens and non-determinism where a three-way `if` on `carrier` is enough. The Claude Agent SDK is the best fit for a Claude-only single agent with built-in tools, and that isn't this workload.

### The reusable decision framework (course 4.5), applied

1. **State model fit.** The workflow branches by carrier and has a pause/resume step. That favours an explicit graph.
2. **Control vs velocity.** Triage decisions move money (reroutes), so control and reproducibility win over prototyping speed.
3. **Durability.** A human approval can take hours, so checkpointing is mandatory. It was verified through a restart, not assumed (`tests/api/test_durability.py`, CI).
4. **Ecosystem maturity (check fresh before adopting).** LangGraph made an explicit 1.0→2.0 no-breaking-changes commitment and offers managed hosting/enterprise support. Versions are pinned here either way.
5. **Protocol interop.** Tools are also published over MCP (Week 2), so the tool surface is portable to whichever framework comes next.

## 4. Deployment shape follows state

| State | Where it lives | Why |
|---|---|---|
| Graph progress, pending approvals | Postgres (LangGraph checkpoints, keyed by `thread_id = triage-<shipment>`) | Must survive restarts, deploys and scale-down |
| Decision history (audit + "was this reviewed before?") | Postgres `triage_history` | Routing memory and `/stats`; must survive restarts |
| Result cache | Postgres `triage_cache` (TTL 1 h) | Shared by all replicas |
| Process | Disposable container | "Cattle, not pets": proven by `docker compose rm -sf api` mid-approval |

Because every piece of state is external, the same image could run serverless (each request reconnects to Postgres). A long-running container is used because the agent loop takes 5–40 s per request.

## 5. Cost and latency levers (course 4.1, in the order applied)

0. **Don't call a model at all.** A rules route decides textbook cases in code (holiday customs hold, temperature breach) when no other signal or suspicious note is present: 6 of 27 golden cases, 0 tokens, ~1 ms. Bad input (422), unknown shipments (404) and the kill switch also stop before inference.
1. **Prompt caching (provider).** Gemini's implicit caching needs ≥4,096 prompt tokens on Gemini 3.x Flash. Our prompt + tools are ~1k, so it rarely triggers. The stable part stays first in every request, and `cached_tokens` is recorded. *Result caching* is the lever that works here: same shipment data + same prompt version means 0 tokens.
2. **Model routing.** A code pre-classifier sends routine cases to `gemini-3.5-flash-lite`. Risky cases (high priority with the SLA breached, cold chain, previously reviewed) go to `gemini-3.5-flash`, with `gemini-3.8-flash` as its fallback. `gemini-3.8-flash` was the first choice, but in live runs it timed out (over 45 s) on every call, so it moved to second place. A cheap answer that is a reroute, a review or low confidence escalates once. The strong tier never falls back to a cheap model silently.
3. **Concurrency.** Read-only tool calls in one turn run in parallel threads. Graph runs per shipment are independent.
4. **Streaming.** Not used: the structured `TriageResult` can't be acted on until it is complete and validated.

Measured before/after numbers: see the README cost section (`scripts/cost_report.py`).

## 6. Known gaps (honest list)

- Events are read from fixtures through the tool layer. The API does not yet ingest live EDI-214 events through the MCP server (capstone requirement 1 is met for *tool access* via MCP, not for push ingestion).
- One API replica: the rate limiter is in-memory.
- Date reasoning is still a model weakness (Week 3 error analysis). Guardrails make the outcome safe (`needs_human_review`), but the model's own reasoning can still miscount days.
