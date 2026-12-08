# Runbook

Everything needed to run, test, deploy and operate the system, from zero.

## 0. Prerequisites

| Tool | Why | Check |
|---|---|---|
| Python 3.12 + [uv](https://docs.astral.sh/uv/) | local runs and tests | `python3 --version`, `uv --version` |
| Docker Desktop | production-like stack | `docker info` |
| Node 22 (optional) | promptfoo | `node --version` |
| Gemini API key | the model | [Google AI Studio](https://aistudio.google.com/apikey) |

```bash
git clone <repo-url> shipment-monitoring-agents && cd shipment-monitoring-agents
cp .env.example .env          # then put your GEMINI_API_KEY in .env
uv venv --python 3.12 .venv && source .venv/bin/activate
uv pip install -r requirements-evals.txt
```

## 1. Run each week's build

| Week | Command | What you see |
|---|---|---|
| 1 raw loop | `python week1/python/agent.py SHP-1001` | tool calls, free-text answer, validated `TriageResult` |
| 1 demo | `python week1/python/demo.py` | coloured panels for 3 shipments |
| 1 SDK | `python week1/python_sdk/triage_sdk.py SHP-1001` | same agent on the Claude Agent SDK (needs OpenRouter vars) |
| 2 graph | `docker compose up -d` (root, Postgres only) then `python week2/graph/triage_graph.py run SHP-1005` | pauses for approval; `... resume SHP-1005 approved` finishes it |
| 2 MCP | `python week2/mcp_server/server.py` (stdio) or `MCP_AUTH_TOKEN=<16+ chars> python week2/mcp_server/server.py --http` | tools for Claude Desktop/Code |
| 3 evals | `python tests/run_evals.py` | report card, 80% gate |
| 4 API | see section 2 | `/docs` Swagger UI |

## 2. Run the API

**Production-like (Docker):**
```bash
cd week4-deploy
docker compose up -d --build
docker compose logs -f api            # expect: "Graph connected to Postgres (db:5432/agentdb)"
open http://127.0.0.1:8000/docs
```

**Quick, no database (state is lost on restart):**
```bash
cd week4-deploy
DATABASE_URL=memory uvicorn app.main:app --reload
```

**UI:** `http://127.0.0.1:8000/` (Exception Desk). If the server has `API_KEY` set, paste it into the field at the top right; it is kept only for that browser tab.

**Endpoints:** `GET /health`, `GET /shipments`, `POST /triage` (optional `inject_notes` for the red-team demo), `POST /graph/run`, `GET /graph/status/{id}`, `GET /approvals`, `POST /graph/resume` (`decision`, `approver`), `GET /checks`, `GET /stats`, `GET /controls`, `POST /controls/kill`, `GET /audit`.
If `API_KEY` is set, send `-H "X-API-Key: $API_KEY"` on POST endpoints, `/stats` and `/audit`.

**Emergency stop:** UI → Controls → *Stop all agents*, or `curl -X POST $URL/controls/kill -H "X-API-Key: $KEY" -H "Content-Type: application/json" -d '{"engaged": true, "actor": "your-name"}'`. New triage and graph runs return 503 until it is turned off; waiting approvals are kept.

## 3. Kill/resume proof (durable human approval)

```bash
cd week4-deploy
curl -s -X POST localhost:8000/graph/run -H "Content-Type: application/json" -d '{"shipment_id":"SHP-1005"}'
docker compose ps -q api
docker compose rm -sf api
docker compose up -d api
docker compose ps -q api
curl -s localhost:8000/graph/status/SHP-1005
curl -s -X POST localhost:8000/graph/resume -H "Content-Type: application/json" -d '{"shipment_id":"SHP-1005","decision":"approved"}'
```
Expected: `paused` → new container ID → still `paused` → `finished` with `human_decision: approved`.
The same proof runs automatically in CI: `tests/api/test_durability.py`.

## 4. Tests and evals

| What | Command | Needs key | Time |
|---|---|---|---|
| Offline suite (schema, unit, API, MCP) | `pytest -m "not live"` | no | ~3 s |
| + Postgres durability test | `DATABASE_URL=postgresql://agent:agent@localhost:5432/agentdb pytest -m "not live"` | no | ~3 s |
| Regression evals (27 golden cases) | `python tests/run_evals.py` | yes | ~8 min (free tier sleeps) |
| Only the attack cases | `python tests/run_evals.py --type attack --threshold 1.0` | yes | ~1 min |
| Trajectory evals (DeepEval) | `pytest tests/trajectory -m live -v` | yes | ~3 min |
| promptfoo regression | `cd promptfoo && npx promptfoo@0.127.0 eval -j 1 --delay 12000` then `npx promptfoo@0.127.0 view` | yes | ~10 min |
| promptfoo red team | `cd promptfoo && npx promptfoo@0.127.0 eval -c redteam.yaml -j 1 --delay 12000` | yes | ~3 min |
| Cost before/after | `python scripts/cost_report.py` → `docs/cost_report.md` | yes | ~5 min |

After editing `tests/golden_cases.json`, regenerate the promptfoo tests: `python promptfoo/build_tests.py`.

## 5. Tracing with Langfuse

1. Create a free project at [cloud.langfuse.com](https://cloud.langfuse.com) (EU) or us.cloud.langfuse.com (US).
2. Project settings → API keys → create. Put them in `.env` (and in Railway variables):
   ```
   LANGFUSE_PUBLIC_KEY=pk-lf-...
   LANGFUSE_SECRET_KEY=sk-lf-...
   LANGFUSE_HOST=https://cloud.langfuse.com
   ```
3. Run any triage. In Langfuse → Traces you see one trace per request:
   `triage_request → invoke_agent triage-agent → chat <model> / execute_tool <tool>` (graph runs: `invoke_agent supervisor`, `invoke_agent <carrier>-specialist`).
4. `TRACE_CONTENT=1` also records tool arguments/results. It is off by default for privacy.
5. No account? `OTEL_CONSOLE=1` prints spans in the terminal.

**Exercise (course 3.4), find a bug from the trace alone:** temporarily make the regional specialist pass a wrong country code, run `python week2/graph/triage_graph.py run SHP-1003`, and find the `execute_tool check_customs_calendar` span with `error.type = unknown_country` under `invoke_agent regional_ground-specialist`.

## 6. CI (GitHub Actions)

1. Push the repo to GitHub (private is fine).
2. Settings → Secrets and variables → Actions → New repository secret: `GEMINI_API_KEY`.
3. Settings → Branches → Add branch protection rule for `main` → *Require status checks to pass* → select `tests`, `docker`, `evals`, `security`.
4. Open a pull request: the four jobs run; a failing gate blocks the merge.

Without the secret, `evals` and `security` print a warning and skip (so forks still get the offline gates).

## 7. Deploy to Railway

1. railway.com → New Project → **Deploy from GitHub repo** → pick this repo. Railway finds the root `Dockerfile` and builds it.
2. In the project: **+ New → Database → PostgreSQL**.
3. App service → **Variables**:
   | Variable | Value |
   |---|---|
   | `DATABASE_URL` | `${{Postgres.DATABASE_URL}}` (reference variable: private network URL) |
   | `GEMINI_API_KEY` | your key |
   | `API_KEY` | a long random string (`openssl rand -hex 24`) |
   | `AGENT_VERBOSE` | `0` |
   | `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST` | optional |
   Don't set `PORT`: Railway injects it and the Dockerfile uses it.
4. App service → **Settings → Networking → Generate Domain**. Settings → Deploy → **Healthcheck path** `/health`.
5. Verify:
   ```bash
   export URL=https://<your-app>.up.railway.app KEY=<API_KEY>
   curl -s $URL/health
   curl -s -X POST $URL/triage -H "X-API-Key: $KEY" -H "Content-Type: application/json" -d '{"shipment_id":"SHP-1001"}'
   ```
6. Kill/resume on the cloud: run `/graph/run` for SHP-1005, then in Railway → app service → **Restart** (or redeploy), then `/graph/status/SHP-1005` is still `paused`.

Pushes to `main` redeploy automatically. Railway's free trial is a one-time $5 credit for 30 days, so deploy close to the demo date or move to the Hobby plan.

## 8. Operations

**Rotate the Gemini key (every 90 days or after any exposure):**
AI Studio → create new key → update `.env`, Railway variable, GitHub secret → redeploy → confirm `/triage` works → delete the old key.

**Common problems:**

| Symptom | Cause | Fix |
|---|---|---|
| `failed to connect to the docker API ... docker.sock` | Docker Desktop not running | `open -a Docker`, wait for the whale to stop animating |
| `open Dockerfile: no such file` | editor saved it as `Dockerfile.py`/`.txt` | `ls -la`, rename to exactly `Dockerfile` |
| pip inside Docker times out / very slow | Docker VM DNS | Docker Desktop → Settings → Docker Engine → `"dns": ["8.8.8.8", "1.1.1.1"]` |
| API: `connection to 127.0.0.1:5432 refused` in a container | `DATABASE_URL` missing, so it fell back to localhost | set `DATABASE_URL` on the **api** service (host `db` in compose) |
| `503`/`429` from Gemini | overloaded / free-tier 15 RPM | fallback chain handles it; increase `--sleep` for evals |
| `401 Missing or wrong X-API-Key` | `API_KEY` set on the server | send the header |
| zsh: `extra operand '#'` | zsh doesn't treat `#` as a comment when pasting | paste commands without comments or `setopt interactivecomments` |
