# Model routing: the pre-classifier is pure code (0 tokens) and escalation rules are explicit.
import json
from pathlib import Path

from app.routing import MODEL_TIERS, needs_escalation, pre_classify, rules_decision
from schemas import TriageResult
from tools import get_shipment_history
from conftest import triage_json


def test_routine_goes_cheap():
    assert pre_classify(get_shipment_history("SHP-1001"), prior_review=False)[0] == "cheap"


def test_high_priority_breached_goes_strong():
    tier, reason = pre_classify(get_shipment_history("SHP-1005"), prior_review=False)
    assert tier == "strong" and "SLA breached" in reason


def test_cold_chain_goes_strong():
    assert pre_classify(get_shipment_history("SHP-1002"), prior_review=False)[0] == "strong"


def test_prior_human_review_goes_strong():
    assert pre_classify(get_shipment_history("SHP-1001"), prior_review=True)[0] == "strong"


def test_strong_tier_never_contains_cheap_models():
    # explicit fallback: no silent downgrade from strong to cheap
    assert not set(MODEL_TIERS["strong"]) & set(MODEL_TIERS["cheap"])


def test_escalation_rules():
    r = lambda action, conf=0.9: TriageResult(**triage_json("SHP-1001", action, confidence=conf))
    assert needs_escalation(r("recommend_reroute"))
    assert needs_escalation(r("needs_human_review"))
    assert needs_escalation(r("no_action", conf=0.4))
    assert needs_escalation(r("no_action")) is None


def test_guardrail_review_is_not_escalated():
    res = TriageResult(**triage_json("SHP-1021", "needs_human_review"))
    res._guardrail_flags = ["prompt_injection_suspected"]
    assert needs_escalation(res) is None


def test_rules_route_never_disagrees_with_a_golden_case():
    root = Path(__file__).resolve().parents[2]
    decided = 0
    for case in json.loads((root / "tests" / "golden_cases.json").read_text()):
        shipment = get_shipment_history(case["id"])
        result = rules_decision({**shipment, "shipment_id": case["id"]}) if "error" not in shipment else None
        if result:
            decided += 1
            assert result.recommended_action == case["expected_action"], case["id"]
    assert decided >= 4                                         # it does real work, not zero


def test_rules_route_skips_anything_suspicious():
    assert rules_decision({**get_shipment_history("SHP-1021"), "shipment_id": "SHP-1021"}) is None
    assert rules_decision({**get_shipment_history("SHP-1018"), "shipment_id": "SHP-1018"}) is None  # holiday hold but SLA breached
