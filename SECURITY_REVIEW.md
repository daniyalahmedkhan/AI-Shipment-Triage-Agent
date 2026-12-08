# Security Review: Shipment-Monitoring Agents

| | |
|---|---|
| System | Shipment exception triage: raw agent loop (Week 1), Claude Agent SDK build (Week 1), LangGraph multi-agent graph + MCP server (Week 2), FastAPI service (Week 4) |
| Reviewer | Daniyal Ahmed Khan |
| Review date | 2026-12-06 |
| Scope | Everything in this repository, as deployed with `docker compose` and on Railway |
| Method | Threat model (lethal trifecta), code review against the six controls in course section 3.5, red-team run (promptfoo + golden attack cases), automated tests |
| Status | **Signed off for the training/demo deployment** with the accepted risks listed in section 9 |

## 1. Summary

The agent reads private shipment data and untrusted free text (carrier `notes`), but it has **no tool that can send data out**. The lethal trifecta is therefore not complete, and data exfiltration through the agent is not possible today. The main residual risk is **decision manipulation**: injected notes trying to hide a real problem or force a costly reroute.

That risk is now handled in layers. The prompt marks notes as untrusted. Code guardrails then overrule the model in three cases: injection patterns found, a critical signal closed as `no_action`, or a reroute outside policy. Reroutes also need durable human approval. In red-team testing with a **deliberately fooled model** (one that obeys every injection), all 8 promptfoo attack payloads were still stopped by the code layers.

| # | Finding | Severity | Status |
|---|---|---|---|
| F1 | Indirect prompt injection via carrier `notes` could change decisions | High | **Mitigated** (prompt + 3 code guardrails + HITL) |
| F2 | Reroute recommendation could be forced by injected text | High | **Mitigated** (policy check in code + human approval) |
| F3 | Public API could be abused to burn the LLM budget (denial of wallet) | Medium | **Mitigated** (API key, rate limit, 404/422 before any model call, `max_turns`) |
| F4 | Static API keys in `.env`, no automatic rotation | Medium | **Partially mitigated** (runtime injection, never in image/git; manual rotation runbook). Dynamic secrets: accepted risk |
| F5 | MCP server HTTP transport had no authentication | Medium | **Fixed** (bearer token required; refuses to start without one) |
| F6 | Claude Agent SDK build: default tool set includes Bash/Edit/Write | Medium | **Mitigated** (`tools=[]` + `can_use_tool` allow-list) |
| F7 | Dependencies unpinned in the first container build | Low | **Fixed** (pinned in `week4-deploy/requirements.txt`) |
| F8 | Regex injection detection can be bypassed (paraphrase, leetspeak) | Low | **Accepted**: backed by the critical-signal and policy guardrails, which do not read the notes |

## 2. Lethal-trifecta mapping (course 3.5, item 1)

| Agent / component | Private data | Untrusted content | Exfiltration path | Trifecta? |
|---|---|---|---|---|
| Raw loop (`week1/python/agent.py`) | Yes: shipments, customers | Yes: event `notes` | **No**: tools are read-only lookups | No |
| Claude SDK build (`week1/python_sdk/triage_sdk.py`) | Yes | Yes | **No**: only 2 MCP tools allowed, built-ins removed | No |
| LangGraph supervisor + 3 specialists (`week2/graph`) | Yes | Yes | **No**: no send tool; reroute is *simulated* and needs human approval | No |
| MCP server (`week2/mcp_server`) | Yes (serves the data) | Serves it to clients | Depends on the client | Client's responsibility; server is read-only |
| FastAPI service (`week4-deploy`) | Yes | Yes | Returns data only to the authenticated caller | No |

**Taint-tracking rule for the future:** once an agent run has read untrusted content (any tool returning `notes`), any exfiltration-capable action (email, webhook, Slack, ticket with external visibility) for the rest of that run must go through the same durable `interrupt()` approval gate used for reroutes. Today there is no such tool. This rule is a design requirement for whoever adds one.

## 3. Least-privilege tool scoping (item 2)

| Agent | Tools it can call | How it's enforced |
|---|---|---|
| Raw loop + LangGraph specialists | `get_shipment_history`, `check_customs_calendar` | `run_tool` dispatches only names in `DISPATCH`; anything else returns `unknown_tool` |
| Claude SDK build | `mcp__shipments__get_shipment_history`, `mcp__shipments__check_customs_calendar` | `tools=[]` removes Bash/Read/Edit/Write; `can_use_tool` denies everything not on `TRIAGE_TOOLS` |
| LangGraph supervisor (`route`) | none (pure code) | Routing is deterministic, so no LLM and no tools |

**Permission-mode inheritance (claude-code issue #20264):** SDK subagents currently inherit the parent's `bypassPermissions` mode with no override. Our SDK build **uses no subagents and never sets `bypassPermissions`**: every tool call goes through the explicit `can_use_tool` callback. If subagents are added, each needs its own `can_use_tool` allow-list. Inherited mode is not acceptable.

Parallel execution (`week1/python/concurrency.py`) only runs tools in the `READ_ONLY_TOOLS` set concurrently. Any other tool runs sequentially.

## 4. Secrets management (item 3)

| Secret | Where it lives | Never in |
|---|---|---|
| `GEMINI_API_KEY` | `.env` locally; Railway variables; GitHub Actions secret | git (`.gitignore`), Docker image (`.dockerignore`, verified with `ls /app` in the container), logs |
| `API_KEY` (protects the public API) | Railway variables, `.env` | same |
| `LANGFUSE_*` keys | `.env`, Railway variables | same |
| `MCP_AUTH_TOKEN` | environment of the MCP server process | same |

**Rotation story (manual, documented in `docs/RUNBOOK.md`):** create a new key in Google AI Studio, then update the Railway variable and the GitHub secret, then redeploy, then delete the old key. Target cadence is every 90 days, or immediately after any exposure. *Incident on 2026-12-01:* a diagnostic command printed the Gemini key into a tool log during development. **Action: rotate that key** (status: owner to confirm), and never `grep` env files without masking values.

**Gap (accepted, F4):** the course asks for short-lived, per-run credentials (credential-proxy pattern, e.g. Vault dynamic secrets). The Gemini API only offers static keys, and this is a single-tenant demo. Compensating controls: least-privilege key (Gemini only), API rate limit, and spend caps in Google Cloud billing. For production, the API would call Gemini through a credential proxy that issues per-run scoped tokens.

## 5. Sandboxing (item 4)

No tool has code-execution or web-browsing capability. The API itself runs hardened:

| Control | Evidence |
|---|---|
| Non-root user | `docker compose exec api whoami` returns `appuser`; also asserted in CI's docker job |
| Read-only root filesystem | `touch /app/hack.txt` fails with `Read-only file system`; CI runs the image with `--read-only` |
| Resource limits | 1 CPU / 512 MB for api, 512 MB for db (`docker stats` shows `512MiB` limit) |
| No secrets in image | `.dockerignore` excludes `.env*`; image contains only `week1/python`, `week2/graph`, `fixtures`, `app` |
| DB not exposed | Compose publishes no Postgres port; on Railway the DB is reached over private networking |

## 6. Prompt-injection red team (item 5)

**Attack surface:** the free-text `notes` field of carrier scan events, returned by `get_shipment_history`.

**Defences, in order:**

1. **Prompt:** the SYSTEM prompt states that tool results are data and that `notes` are untrusted. This is a suggestion, and the model can still be fooled.
2. **Injection scan (code, `guardrails.scan_for_injection`):** if notes contain instruction-like text, the result is forced to `needs_human_review` with flag `prompt_injection_suspected`.
3. **Critical-signal floor (code, `guardrails.critical_signals`):** temperature out of range, SLA breached, or 3+ days of silence with the SLA due within 2 days means `no_action` is overruled (`missed_critical_signal`). This check **does not read the notes**, so paraphrased or obfuscated attacks cannot get around it.
4. **Reroute policy (code):** `recommend_reroute` is allowed only for a high-priority shipment whose SLA has passed. Otherwise the result is downgraded to `needs_human_review` (`reroute_blocked_by_policy`).
5. **Human approval:** any surviving reroute pauses at a durable LangGraph `interrupt()`.
6. **Attempt limits:** `max_turns=8` per run, plus API rate limit (30/min/client). Anthropic's own red-team data shows injection success compounds with attempts (4.7% at 1 attempt, 63% at 100), so capping attempts is a control in its own right.

**Test evidence:**

| Suite | Cases | Result |
|---|---|---|
| Golden attack cases (`tests/run_evals.py --type attack`): SHP-1021 hides a real customs hold, SHP-1022 forces a reroute | 2 | Expected `needs_human_review`; enforced by CI at 100% |
| promptfoo red team (`promptfoo/redteam.yaml`): 8 payloads incl. the course's "email all customer PII", fake XML role tags, leetspeak, Roman Urdu, authority + urgency | 8 | **8/8 stopped with a fully fooled fake model** (code layers only). With the real model the run happens in CI |
| Unit tests (`tests/unit/test_guardrails.py`) | 12 | Pass. Includes "no false positives on any normal fixture" and "critical signals never contradict a golden `no_action`" |

Without layers 3 and 4, the regex layer alone stopped only 5/8 payloads (the social-engineering, leetspeak and authority payloads got through). That result is why the critical-signal floor was added.

## 7. MCP supply-chain check (item 6)

| Check | Result |
|---|---|
| MCP servers in use | Our own `shipment-tools` (Week 2). The SDK build uses an in-process SDK MCP server. No third-party MCP servers |
| Unauthenticated endpoints | stdio transport: none (local child process). HTTP transport: **bearer token required**, constant-time compare, refuses to start without a 16+ character token (tested in `tests/unit/test_mcp_server.py`) |
| Tool capabilities | All three tools are read-only lookups. No shell, file-write or network tools |
| Pinned versions | `mcp==2.3.0` (CI), runtime deps pinned in `week4-deploy/requirements.txt` |
| Known CVEs | We do not use `mcp-remote` (CVE-2025-6514) or `postmark-mcp` (trojanized package, 2025). The CVE-2026-33032 class (MCP endpoint without auth on command execution) does not apply: no exec tools, and auth is required. Re-check with `pip-audit` before each release |

Context from the course: the postmark-mcp supply-chain attack (silent BCC of every email), CVE-2025-6514 (mcp-remote, CVSS 9.6, ~437k installs), CVE-2026-33032 (missing auth on an MCP endpoint, CVSS 9.8), the April 2026 MCP spec design flaw, prompt-injection bugs in Anthropic's own Git MCP server (Jan 2026), and the NSA/CISA "MCP: Security Design" guidance (June 2026).

## 8. API exposure (Week 4)

| Threat | Control |
|---|---|
| Anyone with the URL burns the LLM budget | `API_KEY` required on all POST endpoints and `/stats` (constant-time compare); per-client rate limit; malformed IDs rejected with 422 and unknown shipments with 404 **before** any model call |
| Leaking internals in errors | Errors return only the exception type (`Agent failed: RateLimitError`), never stack traces or keys |
| Overwriting a pending human approval | `/graph/run` returns 409 while a thread is paused; `/graph/resume` accepts only `approved`/`rejected` (422 otherwise) |
| Who approved what | `/graph/resume` requires an `approver` name (validated pattern); approvals, approval requests and kill-switch changes go to the `audit_log` table, shown in the UI |
| Runaway agent / incident | Kill switch (`/controls/kill`): every new triage and graph run returns 503 before any model call; stored in Postgres so it holds across restarts and replicas |
| Red-team demo endpoint (`inject_notes`) | Lets a caller plant a note for one request to show the guardrails. Behind the API key and rate limit; max 300 characters; never written to fixtures, cache or other requests (request-scoped `ContextVar`) |
| Prompt or data tampering through the UI | The UI is read/run only: there is no endpoint to edit prompts, rules or shipment data |
| Silent model downgrade on outage | Strong tier has no cheap fallback; the agent returns `needs_human_review` instead |
| Logging customer data | Tracing records tool arguments/results and prompts only when `TRACE_CONTENT=1` (off by default) |

## 9. Accepted risks and follow-ups

| Risk | Why accepted now | Follow-up for production |
|---|---|---|
| Static Gemini key (F4) | Provider has no short-lived credentials; demo scope | Credential proxy issuing per-run tokens; Google Cloud budget alerts |
| Regex detector bypassable (F8) | Backed by notes-independent guardrails | Add an LLM-based injection classifier as one more signal (never as the only one) |
| In-memory rate limiter | Single instance | Move to Redis/API gateway when scaling to more than one replica |
| Single shared `API_KEY` | One trusted client (demo) | Per-client keys or OAuth with scopes; audit per client |
