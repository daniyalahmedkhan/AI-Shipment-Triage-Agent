# week4-deploy/app/routing.py
"""Model routing (Week 4, Build 8): routine cases go to a cheap model, risky ones to a strong model.

Course rules this follows:
 1. The route is picked by a cheap CODE pre-classifier, not by an extra model call.
 2. Escalate to the strong model when the cheap answer is risky or unsure.
 3. Explicit fallback: if the strong model is down we do NOT silently use the cheap one;
    the agent returns needs_human_review (documented degraded mode).
"""
import os

from guardrails import critical_signals, scan_for_injection, sla_breached
from schemas import TriageResult
from tools import check_customs_calendar

MODEL_TIERS = {
    # same-tier fallback is fine: both are small, cheap models
    "cheap": [m.strip() for m in os.getenv("CHEAP_MODELS", "gemini-3.5-flash-lite,gemini-3.1-flash-lite").split(",")],
    # no cheap model in this list on purpose -> degraded mode instead of a silent downgrade
    "strong": [m.strip() for m in os.getenv("STRONG_MODELS", "gemini-3.5-flash,gemini-3.8-flash").split(",")],
}

CONFIDENCE_FLOOR = float(os.getenv("ESCALATE_BELOW_CONFIDENCE", "0.6"))
RULES_ROUTE = os.getenv("RULES_ROUTE", "1") == "1"


def rules_decision(shipment: dict) -> TriageResult | None:
    """Tier 0: cases so clear that code decides them with NO model call (0 tokens, ~1 ms).

    Only two textbook patterns, and only when nothing else is going on:
      rule 1  customs hold that started on a customs holiday, SLA not breached  -> no_action
      rule 2  cold-chain temperature outside its range                          -> escalate_carrier
    Anything with suspicious notes or a second signal goes to a model.
    """
    if not RULES_ROUTE or "error" in shipment or scan_for_injection(shipment):
        return None
    sid = shipment.get("shipment_id", "")
    signals = critical_signals(shipment)
    events = sorted(shipment.get("events", []), key=lambda e: e["timestamp"])

    if signals == ["temperature_out_of_range"]:
        low, high = shipment["temp_range_c"]
        worst = max(shipment["telemetry"], key=lambda t: max(low - t["temp_c"], t["temp_c"] - high))
        return TriageResult(
            shipment_id=sid, exception_type="cold_chain", is_false_positive=False, confidence=1.0,
            recommended_action="escalate_carrier",
            reasoning=f"Rule 2 (decided in code): telemetry {worst['temp_c']} C is outside the "
                      f"{low}-{high} C range, so the carrier must act.")

    if not signals and events and events[-1]["code"] == "HE":
        country = shipment.get("destination", "")[:2]
        day = events[-1]["timestamp"][:10]
        calendar = check_customs_calendar(country, day)
        if calendar.get("is_holiday"):
            return TriageResult(
                shipment_id=sid, exception_type="customs_hold", is_false_positive=True, confidence=1.0,
                recommended_action="no_action",
                reasoning=f"Rule 1 (decided in code): customs hold on {day}, a customs holiday in {country} "
                          f"({calendar.get('note') or 'holiday'}), and the SLA has not passed.")
    return None


def pre_classify(shipment: dict, prior_review: bool) -> tuple[str, str]:
    """Pick a tier from the data alone (0 tokens). Returns (tier, reason)."""
    if prior_review:
        return "strong", "previous attempt needed human review"
    if shipment.get("priority") == "high" and sla_breached(shipment):
        return "strong", "high priority and SLA breached (reroute possible)"
    if shipment.get("cold_chain"):
        return "strong", "cold chain (temperature risk)"
    return "cheap", "routine"


def needs_escalation(result) -> str | None:
    """Second opinion from the strong model when the cheap answer is risky or unsure."""
    if result.guardrail_flags:
        # a code guardrail already decided (e.g. injection -> human review); a bigger model can't change it
        return None
    if result.recommended_action == "recommend_reroute":
        return "cheap model recommended reroute"
    if result.recommended_action == "needs_human_review":
        return "cheap model unsure (needs_human_review)"
    if result.confidence < CONFIDENCE_FLOOR:
        return f"low confidence {result.confidence:.0%}"
    return None
