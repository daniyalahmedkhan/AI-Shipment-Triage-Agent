# Build 4: the same multi-carrier triage as a CrewAI hierarchical crew
import json
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
load_dotenv()

from crewai import Agent, Crew, LLM, Process, Task
from crewai.tools import tool

# Reuse the Week 1 tool functions (plain Python, no extra dependencies)
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "week1" / "python"))
from tools import get_shipment_history as _history, check_customs_calendar as _calendar

# Gemini (free) through CrewAI's built-in model support
llm = LLM(model="gemini/" + os.getenv("LLM_MODEL", "gemini-3.5-flash-lite"),
          api_key=os.environ["GEMINI_API_KEY"], temperature=0.2)


# --- TOOLS -----------------------------------------------------------------
@tool("Get shipment history")
def shipment_history(shipment_id: str) -> str:
    """Fetch scan history and metadata (carrier, SLA, events, telemetry) for a shipment ID like SHP-1001."""
    return json.dumps(_history(shipment_id))


@tool("Check customs calendar")
def customs_calendar(country_code: str, date: str) -> str:
    """Check whether a date (YYYY-MM-DD) is a customs holiday or delay window for a 2-letter country code."""
    return json.dumps(_calendar(country_code, date))


TOOLS = [shipment_history, customs_calendar]

RULES = """Today's date is 2026-10-22. Use this date only.
Decision rules (check IN ORDER, apply the FIRST that matches):
1. Customs hold that started on a customs holiday, SLA not yet breached -> false positive, no_action.
2. Any telemetry temperature outside temp_range_c -> escalate_carrier.
3. No scan for 3+ days and SLA within 2 days -> notify_customer.
4. Carrier delay (XL) with SLA more than 5 days away -> false positive, no_action.
5. SLA already breached on a high-priority shipment -> recommend_reroute.
6. Conflicting or unexplained signals -> needs_human_review.
7. Shipment not found -> needs_human_review."""


# --- AGENTS: described as team members --------------------------------------
def specialist(carrier_name: str, expertise: str) -> Agent:
    return Agent(
        role=f"{carrier_name} Shipment Specialist",
        goal=f"Triage {carrier_name} shipment exceptions accurately using the tools and the decision rules.",
        backstory=f"You are an experienced {carrier_name} operations analyst. {expertise}",
        tools=TOOLS, llm=llm, allow_delegation=False, verbose=False,
    )

dhl = specialist("DHL", "DHL customs holds at Sydney are often holiday-related; always check the customs calendar.")
maersk = specialist("Maersk", "Port congestion delays are common. For refrigerated containers, any temperature breach is critical.")
regional = specialist("Regional ground", "Rural depot scans can lag up to 24 hours; a gap under 48 hours is usually a data delay.")


# --- TASK --------------------------------------------------------------------
triage_task = Task(
    description=(
        "Triage shipment {shipment_id}. First find out which carrier it uses, then make sure the "
        "matching carrier specialist does the triage.\n\n" + RULES
    ),
    expected_output=(
        "A short triage result: carrier, exception type, false positive (yes/no), "
        "recommended action (exactly one of: no_action, notify_customer, escalate_carrier, "
        "recommend_reroute, needs_human_review), and one-paragraph reasoning."
    ),
)


# --- CREW: hierarchical = a MANAGER agent decides who does the work -----------
crew = Crew(
    agents=[dhl, maersk, regional],
    tasks=[triage_task],
    process=Process.hierarchical,
    manager_llm=llm,
    max_rpm=10,          # stay under the free-tier rate limit
    verbose=True,        # show the manager's delegation decisions
)


if __name__ == "__main__":
    shipment_id = sys.argv[1] if len(sys.argv) > 1 else "SHP-1001"
    start = time.time()
    result = crew.kickoff(inputs={"shipment_id": shipment_id})
    print("\n" + "=" * 70)
    print(f"✅ RESULT for {shipment_id}:\n{result.raw}")
    print(f"\n⏱  time: {time.time() - start:.1f}s")
    print(f"🔢 token usage: {crew.usage_metrics}")