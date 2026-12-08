<div align="center">

# AI Shipment Triage Agent

**An AI agent that checks shipment exception alerts, clears the false alarms, flags the real problems, and never reroutes a shipment without a person's approval.**

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-API-009688?logo=fastapi&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-multi--agent-1C3C3C?logo=langchain&logoColor=white)
![Gemini](https://img.shields.io/badge/Gemini-3.x-4285F4?logo=googlegemini&logoColor=white)
![MCP](https://img.shields.io/badge/MCP-tool%20server-6E56CF)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-hardened-2496ED?logo=docker&logoColor=white)
[![agent-ci](https://github.com/daniyalahmedkhan/AI-Shipment-Triage-Agent/actions/workflows/agent-ci.yml/badge.svg)](https://github.com/daniyalahmedkhan/AI-Shipment-Triage-Agent/actions/workflows/agent-ci.yml)

**[Live demo](https://ai-shipment-triage-agent-production.up.railway.app)** · [API docs](https://ai-shipment-triage-agent-production.up.railway.app/docs) · [Runbook](docs/RUNBOOK.md)

</div>

Capstone of the *AI Agent Engineering: Developer Track*, built over four weeks. It starts as a raw agent loop and ends as a tested, traced, secured, containerised multi-agent service with CI and a cloud deployment.

## Table of contents

- [At a glance](#at-a-glance)
- [The problem](#the-problem)
- [Features](#features)
- [How it works](#how-it-works)
- [Framework choice](#framework-choice)
- [Tech stack](#tech-stack)
- [Project structure](#project-structure)
- [Getting started](#getting-started)
- [Environment variables](#environment-variables)
- [Usage](#usage)
- [API reference](#api-reference)
- [Evals](#evals)
- [Security](#security)
- [Cost and latency](#cost-and-latency-build-8)
- [Deployment](#deployment)
- [Roadmap](#roadmap)
- [What I learned](#what-i-learned)
- [Contributing](#contributing)
- [License](#license)
- [Contact](#contact)

## At a glance

| | |
|---|---|
| Test shipments | 26, across DHL (air), Maersk (ocean) and a regional ground carrier |
| Golden eval cases | 27, checked for outcome **and** tool trajectory, 80% CI gate |
| Offline tests | 71 (unit, schema, API, durability with real Postgres), no API key needed |
| Red team | 8 prompt-injection attacks: 5/8 stopped by pattern matching alone, **8/8** with the critical-signal floor |
| Decided in code, 0 tokens | 6 of 27 golden cases (rules route) |
| Human approval | Reroutes pause in LangGraph and **survive a container restart** (tested in CI) |
| CI gates | tests → docker → evals → red team |

## The problem

A logistics operations team gets hundreds of exception events a day from carriers: customs holds (EDI `HE`), delays (`XL`), missed scans, cold-chain temperature alarms. Most are false positives. A hold that started on a customs holiday or a delay with a week of slack needs nothing. A few are real: a pharma shipment that froze, or a high-priority order past its SLA. Treating every alarm as real wastes money, and the worst case is the **false-positive reroute cascade**: a reroute itself creates a scan gap that looks like a new exception, which triggers another reroute. The goal is an agent that gathers the facts with tools, applies the ops team's rules, returns a **schema-validated** decision, never takes a costly action without a human, and can't be talked out of a real problem by text planted in carrier notes.

**Actions:** `no_action` · `notify_customer` · `escalate_carrier` · `recommend_reroute` (needs human approval) · `needs_human_review`


## Features

- **Rules route, 0 tokens:** a customs hold that started on a customs holiday and a cold-chain temperature breach are decided in plain code. No model call.
- **Model routing with honest fallback:** routine cases go to a small Gemini model, risky ones (high priority, SLA breached, cold chain, previously reviewed) to a strong one. If the strong model is down, the answer says so instead of silently downgrading.
- **Agent loop with tools:** `get_shipment_history` and `check_customs_calendar`, read-only, run in parallel; `max_turns=8`; fallback chain across models; every answer validated as a `TriageResult`.
- **Multi-agent graph:** a LangGraph supervisor routes each shipment to a DHL, Maersk or regional ground specialist.
- **Durable human approval:** a reroute calls `interrupt()`, the state is checkpointed in Postgres, and a named person approves it later, even after a restart.
- **Guardrails in code:** prompt-injection scan, critical-signal floor (SLA, temperature, scan gap computed in code), reroute policy. Any flag forces human review with confidence ≤ 0.3.
- **MCP server:** the same tools plus carrier scorecards for Claude Desktop / Code, over stdio or token-protected HTTP.
- **Exception Desk UI:** triage, approvals, red team, eval checks, savings and controls in one page.
- **Production controls:** API key, rate limit, kill switch (503, survives restarts), audit log with the approver's name, result cache.
- **Observability:** OpenTelemetry GenAI spans to Langfuse; every response carries its `trace_id`.
- **CI:** 4 GitHub Actions gates; a red build never deploys.

## How it works

```mermaid
flowchart LR
    C[Exception Desk UI / client] -->|X-API-Key| G[API gate<br/>kill switch, 422/404, cache]
    G --> R{Rules route}
    R -->|clear case, 0 tokens| A[TriageResult]
    R -->|needs judgement| RT[Router<br/>small or strong model]
    RT --> L[Agent loop on Gemini<br/>history + calendar tools]
    L --> GR[Guardrails in code<br/>injection, critical signals, reroute policy]
    GR --> A
    A -->|recommend_reroute| H[Human approval<br/>LangGraph interrupt]
    H --> AU[(Postgres<br/>checkpoints, cache, audit)]
    L -. spans .-> LF[Langfuse]
```

The multi-agent path (`/graph/*`) runs a LangGraph supervisor that sends each shipment to its carrier specialist, then pauses on any reroute until a named person approves it. Full design, decision framework and diagrams: **[ARCHITECTURE.md](ARCHITECTURE.md)**.

**Example, SHP-1001:** DHL air, held at Sydney customs on 18 Oct, SLA 24 Oct, today 22 Oct. The calendar shows 18 Oct was an Australian customs holiday and the SLA is not missed, so rule 1 applies: false alarm, `no_action`. In production this case is decided by the rules route with 0 tokens.

## Framework choice

**LangGraph for the multi-agent workflow, with a thin hand-written loop inside each agent.** The deciding requirement is a human approval that can arrive hours later and must survive a crash. LangGraph's `interrupt()` + Postgres checkpointer handled that, and I **proved it twice**: by killing the process in Week 2, and by deleting the container mid-approval in Week 4 (also automated in CI). CrewAI's Crew adds a manager LLM to make routing decisions that are a three-way `if`. The Claude Agent SDK fits Claude-only single agents. Full comparison is in [ARCHITECTURE.md §3](ARCHITECTURE.md#3-framework-choice-langgraph-for-the-workflow-a-thin-loop-for-each-agent).

## Tech stack

| Area | Choice |
|---|---|
| Language | Python 3.12 |
| Models | Google Gemini 3.x through the OpenAI-compatible endpoint (cheap and strong tiers, fallback chains) |
| Agent loop | Hand-written ReAct loop, Pydantic `TriageResult` with strict JSON schema |
| Multi-agent | LangGraph (supervisor + specialists, `interrupt()`, `PostgresSaver`); CrewAI Crew and Flow for comparison; Claude Agent SDK variant |
| Tools | MCP Python SDK (stdio and HTTP with bearer token) |
| API and UI | FastAPI, single-page Exception Desk (`week4-deploy/app/static/index.html`) |
| Storage | PostgreSQL 16 (checkpoints, history, cache, audit, flags); in-memory mode for local runs |
| Evals | pytest, DeepEval `ToolCorrectnessMetric`, promptfoo (regression + red team) |
| Observability | OpenTelemetry GenAI spans → Langfuse |
| Delivery | Docker (non-root, read-only), Docker Compose, GitHub Actions, Railway |

## Project structure

```
week1/python/          agent loop, tools, schema, guardrails, tracing, parallel tools, demo
week1/python_sdk/      same agent on the Claude Agent SDK (allow-list + audit hook)
week2/graph/           LangGraph supervisor + carrier specialists + durable human approval
week2/crewai/          same system as a CrewAI Crew and Flow (comparison)
week2/mcp_server/      MCP server: tools + scorecard resources, stdio or authenticated HTTP
week4-deploy/app/      FastAPI service + Exception Desk UI: routing, caching, store, auth, kill switch
week4-deploy/          docker-compose.yml for the local stack (API + Postgres)
fixtures/              26 shipments, customs calendar, carrier scorecards
tests/                 unit, schema, api (incl. durability), trajectory (DeepEval), golden cases, eval runner
promptfoo/             regression + red-team configs and the Python provider
scripts/cost_report.py before/after cost numbers
.github/workflows/     CI: tests → docker → evals → security
Dockerfile             production image (Railway builds it from the repo root)
railway.json           Railway build and health check settings
ARCHITECTURE.md · SECURITY_REVIEW.md · docs/RUNBOOK.md
```

## Getting started

**Prerequisites:** Docker Desktop, and a free Gemini API key from [aistudio.google.com](https://aistudio.google.com).

```bash
git clone https://github.com/daniyalahmedkhan/AI-Shipment-Triage-Agent.git
cd AI-Shipment-Triage-Agent
cp .env.example .env          # then put your GEMINI_API_KEY in .env
cd week4-deploy && docker compose up -d --build
```

Open `http://127.0.0.1:8000` for the Exception Desk, or `http://127.0.0.1:8000/docs` for Swagger.

**Without Docker** (Python 3.12):

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r week4-deploy/requirements.txt -r requirements-ci.txt
cd week4-deploy && DATABASE_URL=memory uvicorn app.main:app --reload
```

Every week's build, Langfuse, CI and Railway, step by step: **[docs/RUNBOOK.md](docs/RUNBOOK.md)**.

## Environment variables

| Variable | Required | Purpose |
|---|---|---|
| `GEMINI_API_KEY` | yes | Gemini access (never committed; injected at runtime) |
| `DATABASE_URL` | yes in production | Postgres URL; `memory` for a local run without a database |
| `API_KEY` | yes when public | Required `X-API-Key` header on write endpoints |
| `RATE_LIMIT_PER_MINUTE` | no | Requests per minute per client (default 30) |
| `CHEAP_MODELS`, `STRONG_MODELS` | no | Comma-separated fallback chains for each tier |
| `RULES_ROUTE`, `CACHE_ENABLED`, `CACHE_TTL_SECONDS` | no | Turn the 0-token layers on or off |
| `ESCALATE_BELOW_CONFIDENCE` | no | Cheap-model confidence below which the strong model is used |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST` | no | Send traces to Langfuse |
| `TRACE_CONTENT` | no | `1` to include prompts and tool results in traces (off by default) |
| `MCP_AUTH_TOKEN` | for MCP over HTTP | Bearer token, 16+ characters, or the server refuses to start |
| `TRIAGE_TODAY` | no | Fixed "today" for the fixtures (default 2026-10-22) |

## Usage

The **Exception Desk** UI is served at `/`:


Open the deployed URL (or `http://127.0.0.1:8000` locally). The **Exception Desk** UI is built into the API:

| Tab | What you can do |
|---|---|
| Desk | Pick any of 26 shipments, see its scans, triage it. The answer shows as a coloured decision label with the route taken (decided in code / small model / strong model / cache), tokens, time, guardrail flags, whether it matches the golden answer, and a step-by-step timeline of every model and tool call |
| Approvals | Start a multi-agent run that needs a reroute; it waits here (saved in Postgres) until a named person approves or rejects |
| Red team | Plant your own text in a carrier note (for that one request only) and watch the guardrails stop it |
| Checks | The 27 golden cases and the last eval run |
| Savings | How requests were answered: share decided with 0 tokens, tokens used, recent requests |
| Controls | Kill switch, configuration, audit trail |


## API reference

| Method | Path | Auth | What it does |
|---|---|---|---|
| GET | `/health` | – | Liveness and database check |
| GET | `/shipments`, `/shipments/{id}` | – | List shipments / one shipment with its scans |
| POST | `/triage` | key | Triage one shipment: `{"shipment_id": "SHP-1001"}`. Optional `inject_notes` for red-team tests. Returns the decision, route, tokens, latency, guardrail flags, steps and `trace_id`; headers `X-Model-Tier`, `X-Route-Reason`, `X-Cache`, `X-Tokens` |
| POST | `/graph/run` | key | Start the multi-agent workflow for a shipment |
| GET | `/graph/status/{id}` | – | Where that workflow is (running, waiting for approval, done) |
| GET | `/approvals` | – | Workflows waiting for a person |
| POST | `/graph/resume` | key | Approve or reject: `{"shipment_id": "SHP-1005", "decision": "approved", "approver": "Daniyal"}` |
| GET | `/checks` | – | Golden cases and the last eval run |
| GET | `/stats` | key | Requests by route, tokens, recent requests |
| GET | `/controls` | – | Kill switch state and configuration |
| POST | `/controls/kill` | key | Turn the kill switch on or off: `{"engaged": true, "actor": "Daniyal"}` |
| GET | `/audit` | key | Audit log |

Interactive docs at `/docs`.

```bash
curl -X POST "$URL/triage" -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" \
     -d '{"shipment_id": "SHP-1004"}'
```

## Evals

| Layer | What it checks | Where | Runs |
|---|---|---|---|
| Unit + schema | tools, `TriageResult` contract, guardrails, routing, parallel tools, agent loop with a fake model | `tests/unit`, `tests/schema` | every PR, no key |
| API + durability | 422/404 before any model call, routing, cache, HITL graph, **approval survives a restart** (real Postgres) | `tests/api` | every PR, no key |
| Regression (outcome + trajectory) | 27 golden cases: false alarms, real problems, ambiguous, the reroute cascade, 2 prompt-injection attacks; 80% gate | `tests/run_evals.py`, `promptfoo/promptfooconfig.yaml` | CI with key |
| Trajectory (DeepEval) | `ToolCorrectnessMetric` with ordering: shipment history must be read before the customs calendar | `tests/trajectory` | CI with key |
| Red team | 8 injection payloads in carrier notes (incl. "email all customer PII"), excessive-agency check | `promptfoo/redteam.yaml` | CI with key |

**Current results:**
- Offline: **71 tests pass** (`pytest -m "not live"`, with Postgres).
- Last live regression run (Week 3, 21 cases, before guardrails): **18/21 outcome (86%), 21/21 trajectory**. All 3 failures were date maths: the model miscounted days to the SLA.
- Week 4 turned that finding into code: SLA and scan-gap maths now run in `guardrails.py`, and a `no_action` that contradicts a hard signal is overruled. Re-run `python tests/run_evals.py` for the 27-case number.

## Security

Full review: **[SECURITY_REVIEW.md](SECURITY_REVIEW.md)** (6 course controls, findings, severity, remediation status).

- **Lethal trifecta not complete:** the agent has private data and untrusted notes, but no tool that can send data out.
- **Prompt injection, defence in depth:** prompt marks notes untrusted → injection scan → critical-signal floor (doesn't read notes) → reroute policy in code → durable human approval → `max_turns` + rate limit. A deliberately fooled model still lost **8/8** red-team attacks to the code layers.
- **Least privilege:** read-only tools only; the SDK build removes built-in tools and uses a `can_use_tool` allow-list; the MCP HTTP transport refuses to start without a bearer token.
- **Container:** non-root, read-only filesystem, CPU/memory limits, secrets injected at runtime (never in git or the image), pinned dependencies.

## Cost and latency (Build 8)

| Technique | How |
|---|---|
| Rules route (tier 0) | Textbook cases are decided in code with no model call: a customs hold that started on a customs holiday (rule 1) and a cold-chain temperature breach (rule 2), only when nothing else is going on. Covers 6 of the 27 golden cases, all correct (unit-tested) |
| Model routing | Code pre-classifier: routine → `gemini-3.5-flash-lite`; high-priority/SLA-breached, cold chain, previously reviewed → `gemini-3.5-flash` (then `gemini-3.8-flash`). Cheap answers that are a reroute, a review or low confidence escalate once. No silent downgrade when the strong model is down |
| Result cache | Same shipment data + same prompt version → stored answer, 0 tokens (`X-Cache: hit`). Reviews are never cached |
| Provider prompt caching | Stable prefix first; `cached_tokens` recorded. Gemini 3.x implicit caching needs ≥4,096 tokens and our prompt is ~1k, so this lever is small here (documented, not claimed) |
| Parallel tools | Read-only tool calls in one turn run concurrently |
| Zero-token rejects | Bad IDs (422) and unknown shipments (404) never reach the model |

**Before/after numbers:** run `python scripts/cost_report.py` (10 shipments: all-strong baseline vs routing vs routing + cache). It writes [`docs/cost_report.md`](docs/cost_report.md); paste the table here.

<!-- COST_TABLE_START -->
_Pending first live run of `scripts/cost_report.py`._
<!-- COST_TABLE_END -->

## Deployment

**Docker Compose (local, API + Postgres):** `cd week4-deploy && docker compose up -d --build`. The API container runs as a non-root user with a read-only filesystem, 1 CPU and 512 MB.

**Railway:**

1. New project → Deploy from GitHub repo → this repo. Railway reads `railway.json` and builds the root `Dockerfile`.
2. Add a PostgreSQL database to the project.
3. On the API service, set variables: `GEMINI_API_KEY`, `API_KEY`, and `DATABASE_URL=${{Postgres.DATABASE_URL}}`.
4. Settings → Networking → Generate domain. The health check is `/health`.

Key rotation, incident steps and the kill switch: [docs/RUNBOOK.md](docs/RUNBOOK.md).

## Roadmap

- [ ] Live carrier APIs and webhooks instead of fixtures
- [ ] Move all remaining date arithmetic out of the prompt into code
- [ ] LLM-as-judge evals for the quality of the `reasoning` text
- [ ] Slack / email notification for approvals waiting longer than an hour
- [ ] Per-carrier dashboards from the audit and history tables

## What I learned

1. **LLM for judgement, code for guarantees.** Every prompt rule the model ignored (confidence, date maths, untrusted notes) became reliable once it was enforced in code.
2. **Test the path, not just the answer.** A right answer from the wrong tool order is a lucky guess, so the trajectory evals matter.
3. **Durability is a property you prove**, by killing things, not by reading docs.
4. **Most cost savings come from not calling the model:** validation, caching and routing before inference.

## Contributing

1. Create a branch from `main`.
2. Run `pytest -m "not live"` locally; add a golden case in `tests/golden_cases.json` for any new rule.
3. Open a pull request. CI must be green (tests, docker, evals, red team) before merging.

## License

MIT. See [LICENSE](LICENSE).

## Contact

Daniyal Ahmed Khan · [LinkedIn](https://www.linkedin.com/in/daniyalahmedkhan/) · [GitHub](https://github.com/daniyalahmedkhan)
