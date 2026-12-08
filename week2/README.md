# Week 2: Memory, Multi-Agent Orchestration & MCP

## What I built
- **Build 3, LangGraph (`graph/triage_graph.py`):** a supervisor routes each shipment by carrier to a DHL, Maersk or regional-ground specialist (each runs the Week 1 agent loop with carrier-specific notes). A `human_approval` node calls `interrupt()` for any `recommend_reroute`. State is checkpointed to Postgres after every step, so a run can pause, the process can exit, and a human can resume it later:
  ```bash
  docker compose up -d                                   # repo root: Postgres on localhost:5432
  python week2/graph/triage_graph.py run SHP-1005        # pauses: "Approve re-route?"
  python week2/graph/triage_graph.py resume SHP-1005 approved
  ```
- **Build 4, CrewAI (`crewai/`):** the same system as a hierarchical Crew (a manager LLM delegates to specialists) and as a Flow (`@start/@router/@listen`, explicit routing). Separate venv: `.venv-crewai` with `crewai[google-genai]`.
- **MCP server (`mcp_server/server.py`):** `get_shipment_history`, `check_customs_calendar`, `get_carrier_scorecard` tools plus `scorecard://<carrier>` resources, usable from Claude Desktop/Code. Transport: stdio by default, or authenticated HTTP:
  ```bash
  MCP_AUTH_TOKEN=$(openssl rand -hex 16) python week2/mcp_server/server.py --http   # http://127.0.0.1:8765/mcp
  ```

## Comparison (what I observed)
| | LangGraph | CrewAI Crew | CrewAI Flow |
|---|---|---|---|
| Routing | explicit conditional edges | manager LLM decides (extra calls, less predictable) | explicit router |
| Durable human approval | `interrupt()` + Postgres, proven by restart | not built in | flow state, not tested through restart |
| How agents share information | shared typed state + reducers (`carrier_findings` list) | task outputs / delegation messages | flow state |
| Best for | stateful workflows with approvals | fast prototypes with role-play | explicit pipelines in CrewAI |

## Key lessons
- Agents in LangGraph *do* communicate: through shared state that each node reads and updates. Edges decide who acts next.
- MCP shares **tools, not rules**: the decision rules stay in the client's prompt and code.
- `thread_id` is the unit of memory: same thread = resume, new thread = fresh start.
