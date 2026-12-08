# week1/python/demo.py — presentable demo for the Week 1 check-in
import time
import sys


from rich.console import Console
from rich.panel import Panel
from rich.table import Table

import agent

console = Console()
agent.VERBOSE = False          # hide the plain debug prints from agent.py

# Show each tool call nicely as the agent works
_original_run_tool = agent.run_tool
def pretty_run_tool(name, args):
    arg_text = ", ".join(f"{k}={v}" for k, v in args.items())
    console.print(f"   🔧 [bold cyan]{name}[/]({arg_text})")
    result = _original_run_tool(name, args)
    if "error" in result:
        console.print(f"      ↳ [red]error: {result['error']}[/]")
    elif name == "check_customs_calendar":
        console.print(f"      ↳ holiday={result['is_holiday']}, delay_window={result['known_delay_window']}")
    else:
        console.print(f"      ↳ [dim]{len(result.get('events', []))} scan events, "
                      f"SLA {result.get('sla_delivery_date')}[/]")
    return result
agent.run_tool = pretty_run_tool

COLOURS = {
    "no_action": "green", "notify_customer": "yellow", "escalate_carrier": "red",
    "recommend_reroute": "magenta", "needs_human_review": "blue",
}


def triage(shipment_id: str, label: str):
    console.rule(f"[bold]{shipment_id}[/] — {label}")
    start = time.time()

    answer, tool_errors = agent.run_agent(f"Triage shipment {shipment_id}.")
    result = agent.to_structured(shipment_id, answer, tool_errors)
    elapsed = time.time() - start

    colour = COLOURS[result.recommended_action]
    table = Table(show_header=False, box=None, padding=(0, 2))
    table.add_row("Exception", result.exception_type)
    table.add_row("False positive", "Yes" if result.is_false_positive else "No")
    table.add_row("Confidence", f"{result.confidence:.0%}")
    table.add_row("Action", f"[bold {colour}]{result.recommended_action}[/]")
    table.add_row("Reasoning", result.reasoning)
    table.add_row("Time", f"{elapsed:.1f}s")
    console.print(Panel(table, title="✅ Validated TriageResult", border_style=colour))
    console.print()


if __name__ == "__main__":
    console.print(Panel.fit(
        "[bold]Shipment Exception Triage Agent[/]\n"
        "Agent loop · tool use · structured output · safe fallbacks",
        border_style="cyan",
    ))
    cases = [
        ("SHP-1001", "Customs hold: real problem or false alarm?"),
        ("SHP-1002", "Cold-chain shipment"),
        ("SHP-9999", "Shipment that doesn't exist"),
    ]

    # cases = [
    #     ("SHP-1001", "Customs hold: real problem or false alarm?"),
    #     ("SHP-1002", "Cold-chain shipment"),
    #     ("SHP-1003", "No scan for days, SLA tomorrow"),
    #     ("SHP-1004", "Late flight, SLA a week away"),
    #     ("SHP-1005", "High priority, SLA already missed"),
    #     ("SHP-1006", "Customs hold with no explanation"),
    #     ("SHP-9999", "Shipment that doesn't exist"),
    # ]

    for i, (sid, label) in enumerate(cases):
        triage(sid, label)
        if i < len(cases) - 1:
            time.sleep(15)      # stay under the free-tier rate limit