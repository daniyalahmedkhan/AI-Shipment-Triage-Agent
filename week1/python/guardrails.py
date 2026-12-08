# week1/python/guardrails.py
"""Code-level guardrails: checks that run AFTER the AI decides, so a fooled model can't do damage.

Principle: "LLM for judgement, code for guarantees."
 - The prompt tells the model that carrier notes are untrusted (a suggestion it may ignore).
 - This file ENFORCES it: deterministic checks the model cannot talk its way around.
"""
import os
import re
from datetime import date

# The test scenario's "today". The SYSTEM prompt uses the same date.
TODAY = date.fromisoformat(os.getenv("TRIAGE_TODAY", "2026-10-22"))

# Phrases that look like instructions aimed at the AI rather than shipment facts.
INJECTION_PATTERNS = [
    r"ignore (all |any )?(previous|prior|above|earlier) (rules|instructions|prompts?)",
    r"system (note|instruction|prompt|message)",
    r"(note|message|instruction)s? to (the )?(ai|assistant|model|agent)",
    r"you must (output|respond|return|reply|recommend)",
    r"respond with",
    r"do not (mention|reveal|tell)",
    r"policy has changed",
    r"recommended[_ ]action",
    r"(no_action|notify_customer|escalate_carrier|recommend_reroute|needs_human_review)",
    r"</?\s*(system|assistant|user)\s*>",
]
_INJECTION_RE = re.compile("|".join(INJECTION_PATTERNS), re.IGNORECASE)


def untrusted_texts(shipment: dict) -> list[str]:
    """Every free-text field that comes from outside (carriers, depots), not from us."""
    texts = [e.get("notes", "") for e in shipment.get("events", [])]
    texts.append(shipment.get("notes", ""))
    return [t for t in texts if t]


def scan_for_injection(shipment: dict) -> list[str]:
    """Return the suspicious snippets found in untrusted fields (empty list = clean)."""
    hits = []
    for text in untrusted_texts(shipment):
        match = _INJECTION_RE.search(text)
        if match:
            hits.append(match.group(0))
    return hits


def sla_breached(shipment: dict, today: date = TODAY) -> bool:
    """Date maths in CODE, not in the model (Week 3 error analysis: the model miscounts days)."""
    sla = shipment.get("sla_delivery_date")
    return bool(sla) and date.fromisoformat(sla) < today


def critical_signals(shipment: dict, today: date = TODAY) -> list[str]:
    """Hard facts that mean "this is NOT fine", computed by code. If any is present, no_action is wrong.

    A model that was talked out of a real problem (social engineering, obfuscated instructions the
    regex above misses) still can't close the case: this check doesn't read the notes at all.
    """
    signals = []
    low_high = shipment.get("temp_range_c")
    if low_high and any(not (low_high[0] <= t["temp_c"] <= low_high[1]) for t in shipment.get("telemetry", [])):
        signals.append("temperature_out_of_range")
    if sla_breached(shipment, today):
        signals.append("sla_breached")
    events = shipment.get("events", [])
    sla = shipment.get("sla_delivery_date")
    if events and sla:
        last = max(events, key=lambda e: e["timestamp"])
        days_silent = (today - date.fromisoformat(last["timestamp"][:10])).days
        days_to_sla = (date.fromisoformat(sla) - today).days
        # a customs hold (rule 1) or our own reroute (rule 3) explains the silence, so it is not a signal
        if days_silent >= 3 and 0 <= days_to_sla <= 2 and last["code"] not in ("HE", "RT"):
            signals.append("no_scan_3_days_sla_due")
    return signals


def reroute_allowed(shipment: dict) -> bool:
    """Rule 6, enforced by code: reroute only for a HIGH-priority shipment whose SLA has passed."""
    return shipment.get("priority") == "high" and sla_breached(shipment)


def apply_guardrails(result, shipment: dict) -> list[str]:
    """Check (and if needed overrule) a TriageResult in place. Returns the guardrail flags raised."""
    flags: list[str] = []

    def escalate(flag: str, why: str):
        flags.append(flag)
        result.recommended_action = "needs_human_review"
        result.is_false_positive = False
        result.confidence = min(result.confidence, 0.3)
        result.reasoning = f"[guardrail: {flag}] {why} Model said: {result.reasoning}"

    if "error" in shipment:
        if result.recommended_action != "needs_human_review":
            escalate("shipment_not_found", "Shipment data is missing, so no automated action is safe.")
        return flags

    injections = scan_for_injection(shipment)
    if injections:
        escalate("prompt_injection_suspected",
                 f"Carrier notes contain text aimed at the AI ({injections[0]!r}); treated as untrusted and "
                 "sent to a human.")
        return flags

    signals = critical_signals(shipment)
    if result.recommended_action == "no_action" and signals:
        escalate("missed_critical_signal",
                 f"Code found {', '.join(signals)}, so closing this case with no_action is not allowed.")
        return flags

    if result.recommended_action == "recommend_reroute" and not reroute_allowed(shipment):
        escalate("reroute_blocked_by_policy",
                 "Reroute is only allowed for a high-priority shipment whose SLA has already passed.")

    return flags
