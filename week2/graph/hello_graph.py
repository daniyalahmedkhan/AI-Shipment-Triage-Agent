# A tiny LangGraph graph with NO AI — just to learn state, nodes and routing
from typing import TypedDict, Literal
from langgraph.graph import StateGraph, START, END


# 1. STATE: the shared data every node can read and update
class State(TypedDict):
    shipment_id: str
    carrier: Literal["dhl", "maersk", "regional_ground"]
    handled_by: str


# 2. NODES: plain functions. Each receives the state and returns the fields it changes.
def route(state: State) -> dict:
    print(f"📮 route: shipment {state['shipment_id']} is a {state['carrier']} shipment")
    return {}                                   # routing changes nothing; the edge decides


def dhl_agent(state: State) -> dict:
    print("   ✈️  DHL specialist working…")
    return {"handled_by": "DHL specialist"}


def maersk_agent(state: State) -> dict:
    print("   🚢 Maersk specialist working…")
    return {"handled_by": "Maersk specialist"}


def regional_agent(state: State) -> dict:
    print("   🚚 Regional specialist working…")
    return {"handled_by": "Regional specialist"}


# 3. CONDITIONAL EDGE: decides which node comes next, based on the state
def pick_carrier(state: State) -> str:
    return {"dhl": "dhl", "maersk": "maersk", "regional_ground": "regional"}[state["carrier"]]


# 4. BUILD THE GRAPH: add nodes, then draw the arrows
graph = StateGraph(State)
graph.add_node("route", route)
graph.add_node("dhl", dhl_agent)
graph.add_node("maersk", maersk_agent)
graph.add_node("regional", regional_agent)

graph.add_edge(START, "route")
graph.add_conditional_edges("route", pick_carrier, ["dhl", "maersk", "regional"])
graph.add_edge("dhl", END)
graph.add_edge("maersk", END)
graph.add_edge("regional", END)

app = graph.compile()


# 5. RUN IT
if __name__ == "__main__":
    for sid, carrier in [("SHP-1001", "dhl"), ("SHP-1002", "maersk"), ("SHP-1003", "regional_ground")]:
        result = app.invoke({"shipment_id": sid, "carrier": carrier, "handled_by": ""})
        print(f"✅ final state: {result}\n")

    # Bonus: print the graph as a diagram (Mermaid text)
    print(app.get_graph().draw_mermaid())