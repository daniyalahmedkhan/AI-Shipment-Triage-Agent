# Build 2: the same triage agent on the Claude Agent SDK
# + permission check (least privilege) + logging hook (audit trail)
import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
load_dotenv()

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
from tools import get_shipment_history, check_customs_calendar
from agent import SYSTEM

from claude_agent_sdk import (
    query, tool, create_sdk_mcp_server, ClaudeAgentOptions, HookMatcher,
    PermissionResultAllow, PermissionResultDeny,
    AssistantMessage, ResultMessage, TextBlock, ToolUseBlock,
)

LOG_FILE = Path(__file__).resolve().parents[2] / "logs" / "tool_calls.jsonl"
LOG_FILE.parent.mkdir(exist_ok=True)


# --- 1. Tools ----------------------------------------------------------------
@tool("get_shipment_history", "Fetch scan history and metadata for a shipment by ID.",
      {"shipment_id": str})
async def shipment_history_tool(args):
    return {"content": [{"type": "text", "text": json.dumps(get_shipment_history(args["shipment_id"]))}]}


@tool("check_customs_calendar",
      "Check whether a given country/date falls on a customs holiday or known processing delay window.",
      {"country_code": str, "date": str})
async def customs_calendar_tool(args):
    return {"content": [{"type": "text", "text": json.dumps(
        check_customs_calendar(args["country_code"], args["date"]))}]}


shipment_server = create_sdk_mcp_server(
    name="shipments", version="1.0.0", tools=[shipment_history_tool, customs_calendar_tool],
)

TRIAGE_TOOLS = {
    "mcp__shipments__get_shipment_history",
    "mcp__shipments__check_customs_calendar",
}


# --- 2. Permission check: the "security guard" ------------------------------
async def can_use_tool(tool_name, tool_input, context):
    # Demo switch: BLOCK_CALENDAR=1 simulates the calendar being off-limits
    if os.getenv("BLOCK_CALENDAR") == "1" and tool_name.endswith("check_customs_calendar"):
        print(f"   🚫 DENIED {tool_name} (blocked by policy)")
        return PermissionResultDeny(message="Calendar access is not permitted for this agent.")

    if tool_name in TRIAGE_TOOLS:
        return PermissionResultAllow()

    print(f"   🚫 DENIED {tool_name} (not on the triage allow-list)")
    return PermissionResultDeny(message=f"{tool_name} is not allowed for the triage agent.")


# --- 3. Logging hook: the "CCTV camera" -------------------------------------
async def log_tool_call(input_data, tool_use_id, context):
    record = {
        "time": datetime.now(timezone.utc).isoformat(),
        "tool": input_data.get("tool_name"),
        "input": input_data.get("tool_input"),
        "result": str(input_data.get("tool_response"))[:500],   # truncated
    }
    with open(LOG_FILE, "a") as f:
        f.write(json.dumps(record) + "\n")
    return {}


# can_use_tool needs "streaming input": the prompt is sent as a stream of messages
async def prompt_stream(text):
    yield {"type": "user", "message": {"role": "user", "content": text}}


# --- 4. Run the agent --------------------------------------------------------
async def triage(shipment_id: str):
    options = ClaudeAgentOptions(
        model=os.environ["CLAUDE_MODEL"],
        system_prompt=SYSTEM,
        mcp_servers={"shipments": shipment_server},
        tools=[],                          # no built-in tools at all
        can_use_tool=can_use_tool,         # every tool call is checked
        hooks={"PostToolUse": [HookMatcher(hooks=[log_tool_call])]},
        max_turns=8,
    )

    async for message in query(prompt=prompt_stream(f"Triage shipment {shipment_id}."), options=options):
        if isinstance(message, AssistantMessage):
            for block in message.content:
                if isinstance(block, ToolUseBlock):
                    print(f"🔧 {block.name.split('__')[-1]}({block.input})")
                elif isinstance(block, TextBlock):
                    print(f"💬 {block.text}")
        elif isinstance(message, ResultMessage):
            print(f"\n✅ turns={message.num_turns}  cost=${message.total_cost_usd:.4f}  "
                  f"time={message.duration_ms / 1000:.1f}s")
            print(f"📒 tool calls logged to {LOG_FILE.relative_to(Path.cwd())}")


if __name__ == "__main__":
    asyncio.run(triage(sys.argv[1] if len(sys.argv) > 1 else "SHP-1001"))