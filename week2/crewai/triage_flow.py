# Build 4b: the same triage as a CrewAI FLOW — deterministic routing in code
import re
import sys
import time

from pydantic import BaseModel
from crewai import Crew, Process, Task
from crewai.flow.flow import Flow, start, listen, router, or_

# Reuse the agents, rules and tool function from the Crew version (same folder)
from triage_crew import dhl, maersk, regional, RULES, _history

SPECIALISTS = {"dhl": dhl, "maersk": maersk, "regional_ground": regional}
ACTIONS = ["no_action", "notify_customer", "escalate_carrier", "recommend_reroute", "needs_human_review"]


# --- STATE: shared data for the whole flow ---------------------------------
class TriageState(BaseModel):
    shipment_id: str = ""
    carrier: str = ""
    result: str = ""
    action: str = ""
    tokens: int = 0
    human_decision: str = ""


class TriageFlow(Flow[TriageState]):

    # 1. START: load the event and find the carrier — plain code, no AI
    @start()
    def receive_event(self):
        shipment = _history(self.state.shipment_id)
        self.state.carrier = shipment.get("carrier", "unknown")
        print(f"📮 {self.state.shipment_id} → carrier: {self.state.carrier}")

    # 2. ROUTER: choose the next step by returning a label — deterministic
    @router(receive_event)
    def route_by_carrier(self):
        return self.state.carrier if self.state.carrier in SPECIALISTS else "unknown"

    # Helper: run ONE specialist as a tiny single-agent crew
    def _run_specialist(self, carrier: str):
        agent = SPECIALISTS[carrier]
        task = Task(
            description=f"Triage shipment {self.state.shipment_id}.\n\n{RULES}",
            expected_output=("A short triage with reasoning. The LAST line must be exactly "
                             "'ACTION: <one of: " + ", ".join(ACTIONS) + ">'."),
            agent=agent,
        )
        crew = Crew(agents=[agent], tasks=[task], process=Process.sequential, verbose=False)
        output = crew.kickoff()
        self.state.result = output.raw
        self.state.tokens += crew.usage_metrics.total_tokens
        match = re.search(r"ACTION:\s*`?(\w+)`?", output.raw)
        self.state.action = match.group(1) if match and match.group(1) in ACTIONS else "needs_human_review"
        print(f"   🧑‍💼 {carrier} specialist → {self.state.action}")

    # 3. LISTENERS: each runs only when the router returns its label
    @listen("dhl")
    def run_dhl(self):
        self._run_specialist("dhl")

    @listen("maersk")
    def run_maersk(self):
        self._run_specialist("maersk")

    @listen("regional_ground")
    def run_regional(self):
        self._run_specialist("regional_ground")

    @listen("unknown")
    def run_unknown(self):
        self.state.action = "needs_human_review"
        self.state.result = "Shipment not found or carrier unknown."
        print("   ❓ unknown carrier → human review (no AI used)")

    # 4. APPROVAL GATE: runs after whichever specialist ran
    @listen(or_(run_dhl, run_maersk, run_regional, run_unknown))
    def approval_gate(self):
        if self.state.action != "recommend_reroute":
            return
        print(f"\n⏸  Re-route recommended for {self.state.shipment_id}.")
        answer = input("   Approve re-route? (yes/no): ").strip().lower()
        self.state.human_decision = "approved" if answer.startswith("y") else "rejected"
        print(f"   {'✅ APPROVED' if self.state.human_decision == 'approved' else '❌ REJECTED'}")


if __name__ == "__main__":
    shipment_id = sys.argv[1] if len(sys.argv) > 1 else "SHP-1002"
    start_time = time.time()
    flow = TriageFlow()
    flow.kickoff(inputs={"shipment_id": shipment_id})
    s = flow.state
    print("\n" + "=" * 70)
    print(f"✅ {s.shipment_id}: {s.action}" + (f"  (human: {s.human_decision})" if s.human_decision else ""))
    print(f"⏱  time: {time.time() - start_time:.1f}s   🔢 tokens: {s.tokens}")