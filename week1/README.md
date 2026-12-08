# Week 1 — Agent Loop, Tool Use & Structured Output

## What I built
- A hand-written agent loop (Python, OpenAI-compatible API → Gemini) that triages shipment exceptions
- Two tools: `get_shipment_history`, `check_customs_calendar` (unit-tested with pytest)
- Structured output: `TriageResult` (Pydantic) via strict JSON schema + validation
- Safety: `max_turns` limit, model fallback chain, safe `needs_human_review` defaults,
  confidence capped in code when a tool fails
- Result: 6/6 correct on the test shipments after adding explicit decision rules

## 1.6 Framework comparison — what a framework would do for me
Three things I had to handle myself in the raw loop:
1. **Message bookkeeping** — appending every assistant message and tool result with the
   matching `tool_call_id`, in order. A framework does this automatically.
2. **Failure handling** — timeouts, 503 "overloaded", 429 rate limits. I wrote my own
   fallback chain; frameworks usually provide retries/fallbacks.
3. **Observability** — I added print statements and timing by hand. Frameworks offer hooks
   and tracing (Week 3).

What I'd lose with a framework: seeing exactly what is sent to the model, and full control
over the loop. For a simple 2-tool agent the raw loop is enough; for multi-agent workflows,
human approval and crash recovery (Week 2) a framework like LangGraph is the better choice.

| | Raw loop (mine) | Claude Agent SDK | LangGraph | CrewAI |
|---|---|---|---|---|
| Control | Full | Model-driven + hooks | Explicit graph | Role-based, autonomous |
| Durability | None | Session store | Postgres checkpoints | Flow state |
| Best for | Learning, tiny agents | Claude-native single agents | Stateful workflows, approvals | Fast prototyping |

## 1.5 Structured output — notes
- Path A (strict JSON schema + Pydantic): format is guaranteed, content is not.
- Prompt instructions are suggestions: the model ignored my confidence guide,
  so I enforced the rule in code. Rule: use the AI for judgement, code for checkable facts.

## 1.7 Industry variations
The same design (loop + tools + rules + structured output) works elsewhere by swapping tools:
- **Retail:** stock-out alerts → tools `get_sales_velocity`, `check_supplier_lead_time`
- **Manufacturing:** supplier risk → `get_supplier_scorecard`, `check_alternate_sourcing`
- **Supply-chain control tower:** natural-language questions → validated query plan → SQL
  (highest risk: must be read-only and validated)
- **Our own work:** support-ticket or app-crash triage → `get_ticket_history`, `get_crash_logs`

## 1.8 Checkpoint — can I explain these without notes?
- [x] Why an unbounded loop is a production risk: a confused agent can loop forever,
      costing money and time → `max_turns` hands it to a human
- [x] Why the AI only *requests* tools: our code is the control and security boundary
- [x] What structured output guarantees: valid shape and values, not correctness
- [x] Why answers varied before rules: LLMs are non-deterministic; rules make the
      right answer much more likely
- [x] What a framework buys vs costs (see 1.6)

## Lessons learned (real issues this week)
- `gemini-2.5-flash` retired for new users → model name kept in config
- Main model overloaded (503) → fallback chain
- Free tier: 15 requests/minute, 20–37 s per call at peak → latency is a real design concern
- Broken test JSON looked like "AI failure" → tested tools first makes debugging possible