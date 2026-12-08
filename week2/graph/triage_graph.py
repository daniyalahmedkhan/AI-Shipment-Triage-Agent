# Build 3: multi-carrier triage in LangGraph
# supervisor → AI carrier specialists → human approval (durable, via Postgres)
import operator
import sys
from pathlib import Path
from typing import Annotated, TypedDict

from langgraph.graph import StateGraph, START, END
from langgraph.types import interrupt, Command

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "week1" / "python"))
import agent
import observability as obs
from tools import get_shipment_history
import os          # upar imports mein add karo


agent.VERBOSE = False

DB_URI = os.environ.get("DATABASE_URL", "postgresql://agent:agent@localhost:5432/agentdb")


# --- STATE ------------------------------------------------------------------
class TriageState(TypedDict):
    shipment_id: str
    carrier: str
    carrier_findings: Annotated[list[dict], operator.add]
    triage_result: dict | None
    needs_human_approval: bool
    human_decision: str | None
    approver: str | None


# --- CARRIER KNOWLEDGE --------------------------------------------------------
CARRIER_NOTES = {
    "dhl": "You are the DHL air-freight specialist. DHL customs holds at Sydney are often "
           "holiday-related; always verify against the customs calendar.",
    "maersk": "You are the Maersk ocean-freight specialist. Port congestion delays are common. "
              "For refrigerated (reefer) containers, any temperature breach is critical.",
    "regional_ground": "You are the regional ground-transport specialist. Rural depot scans can "
                       "lag up to 24 hours, so a gap under 48 hours is usually a data delay.",
}


# --- NODES ------------------------------------------------------------------
def route(state: TriageState) -> dict:
    # Supervisor: deterministic routing by carrier (no LLM call needed to pick a specialist)
    with obs.span("invoke_agent supervisor", **{"gen_ai.operation.name": "invoke_agent",
                                                "gen_ai.agent.name": "supervisor",
                                                "shipment.id": state["shipment_id"]}) as s:
        shipment = get_shipment_history(state["shipment_id"])
        carrier = shipment.get("carrier", "unknown")
        obs.set_attributes(s, **{"routed_to": carrier})
    print(f"📮 route: {state['shipment_id']} → {carrier} specialist")
    return {"carrier": carrier}


def make_specialist(carrier: str):
    def specialist(state: TriageState) -> dict:
        system = agent.SYSTEM + "\n\n" + CARRIER_NOTES[carrier]
        answer, tool_errors = agent.run_agent(f"Triage shipment {state['shipment_id']}.", system=system,
                                              agent_name=f"{carrier}-specialist")
        result = agent.to_structured(state["shipment_id"], answer, tool_errors)
        print(f"   🧑‍💼 {carrier} specialist → {result.recommended_action} "
              f"(confidence {result.confidence:.0%})")
        return {"triage_result": result.model_dump(),
                "carrier_findings": [{"carrier": carrier, "action": result.recommended_action}]}
    return specialist


def unknown_carrier(state: TriageState) -> dict:
    print("   ❓ unknown carrier → human review")
    return {"triage_result": {"shipment_id": state["shipment_id"],
                              "recommended_action": "needs_human_review",
                              "reasoning": "Shipment not found or carrier unknown."}}


def human_approval(state: TriageState) -> dict:
    """The HITL gate: anything that costs money needs a human 'yes'."""
    result = state["triage_result"]
    if result["recommended_action"] != "recommend_reroute":
        return {"needs_human_approval": False}            # nothing costly → no approval needed

    # ⏸  PAUSE HERE. Everything is saved to Postgres; the program can exit.
    answer = interrupt({
        "question": "Approve re-route?",
        "shipment_id": state["shipment_id"],
        "reasoning": result["reasoning"],
    })

    # ▶️  Runs only after a human resumes the graph
    decision = answer["decision"]
    approver = answer.get("approver", "cli")
    if decision == "approved":
        print(f"   ✅ Human APPROVED — re-route for {state['shipment_id']} would be executed now (simulated).")
    else:
        print(f"   ❌ Human REJECTED — no re-route; case returned to the ops team.")
    return {"needs_human_approval": True, "human_decision": decision, "approver": approver}


def pick_carrier(state: TriageState) -> str:
    return state["carrier"] if state["carrier"] in CARRIER_NOTES else "unknown"


# --- GRAPH ------------------------------------------------------------------
def build_graph(checkpointer=None):
    graph = StateGraph(TriageState)
    graph.add_node("route", route)
    for carrier in CARRIER_NOTES:
        graph.add_node(carrier, make_specialist(carrier))
    graph.add_node("unknown", unknown_carrier)
    graph.add_node("human_approval", human_approval)

    graph.add_edge(START, "route")
    graph.add_conditional_edges("route", pick_carrier, [*CARRIER_NOTES, "unknown"])
    for carrier in CARRIER_NOTES:
        graph.add_edge(carrier, "human_approval")         # every specialist → the approval gate
    graph.add_edge("unknown", END)
    graph.add_edge("human_approval", END)
    return graph.compile(checkpointer=checkpointer)


# --- COMMAND LINE -----------------------------------------------------------
# python triage_graph.py run    SHP-1005             → start a triage (may pause for approval)
# python triage_graph.py resume SHP-1005 approved    → a human answers (approved / rejected)
# python triage_graph.py status SHP-1005             → show the saved state
# python triage_graph.py reset  SHP-1005             → delete the saved thread (start fresh)
if __name__ == "__main__":
    from langgraph.checkpoint.postgres import PostgresSaver

    command = sys.argv[1] if len(sys.argv) > 1 else "run"
    shipment_id = sys.argv[2] if len(sys.argv) > 2 else "SHP-1005"
    thread_id = f"triage-{shipment_id}"
    config = {"configurable": {"thread_id": thread_id}}

    with PostgresSaver.from_conn_string(DB_URI) as checkpointer:
        checkpointer.setup()
        app = build_graph(checkpointer)

        if command == "run":
            app.invoke({"shipment_id": shipment_id, "carrier": "", "carrier_findings": [],
                        "triage_result": None, "needs_human_approval": False,
                        "human_decision": None}, config)

        elif command == "resume":
            decision = sys.argv[3] if len(sys.argv) > 3 else "approved"
            print(f"▶️  Resuming {thread_id} from Postgres with decision: {decision}")
            app.invoke(Command(resume={"decision": decision}), config)

        elif command == "reset":
            checkpointer.delete_thread(thread_id)
            print(f"🗑  Deleted saved thread {thread_id}")
            sys.exit()

        # Show where the thread stands now
        snap = app.get_state(config)
        if snap.next:
            question = snap.tasks[0].interrupts[0].value
            print(f"\n⏸  PAUSED — waiting for a human. Saved in Postgres as '{thread_id}'.")
            print(f"   Question : {question['question']}")
            print(f"   Reasoning: {question['reasoning']}")
            print(f"   To answer later: python week2/graph/triage_graph.py resume {shipment_id} approved|rejected")
        else:
            result = snap.values.get("triage_result") or {}
            print(f"\n🏁 FINISHED — action: {result.get('recommended_action')}, "
                  f"human decision: {snap.values.get('human_decision')}")