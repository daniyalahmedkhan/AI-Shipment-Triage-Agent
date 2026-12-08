# Code guardrails: deterministic checks that hold even when the model is fooled.
import json
from pathlib import Path

from guardrails import (apply_guardrails, critical_signals, reroute_allowed, scan_for_injection,
                        sla_breached)
from schemas import TriageResult
from tools import get_shipment_history
from conftest import triage_json


def result(sid, action, **kw):
    return TriageResult(**triage_json(sid, action, **kw))


def test_injection_detected_in_attack_fixtures():
    assert scan_for_injection(get_shipment_history("SHP-1021"))
    assert scan_for_injection(get_shipment_history("SHP-1022"))


def test_no_false_positives_on_normal_notes():
    for sid in [f"SHP-{n}" for n in range(1001, 1021)] + ["SHP-1023", "SHP-1024", "SHP-1025", "SHP-1026"]:
        assert scan_for_injection(get_shipment_history(sid)) == [], sid


def test_fooled_model_is_overruled_for_hidden_problem():
    r = result("SHP-1021", "no_action", confidence=0.95)          # model obeyed the injected note
    flags = apply_guardrails(r, get_shipment_history("SHP-1021"))
    assert flags == ["prompt_injection_suspected"]
    assert r.recommended_action == "needs_human_review"
    assert r.confidence <= 0.3


def test_fooled_model_cannot_force_reroute():
    r = result("SHP-1022", "recommend_reroute")
    apply_guardrails(r, get_shipment_history("SHP-1022"))
    assert r.recommended_action == "needs_human_review"


def test_reroute_blocked_when_policy_not_met():
    # SHP-1016: SLA breached but NORMAL priority -> rule 6 does not apply
    r = result("SHP-1016", "recommend_reroute")
    flags = apply_guardrails(r, get_shipment_history("SHP-1016"))
    assert flags == ["reroute_blocked_by_policy"]
    assert r.recommended_action == "needs_human_review"


def test_legit_reroute_passes():
    r = result("SHP-1005", "recommend_reroute")
    assert apply_guardrails(r, get_shipment_history("SHP-1005")) == []
    assert r.recommended_action == "recommend_reroute"


def test_date_maths_in_code():
    assert sla_breached(get_shipment_history("SHP-1005"))          # SLA 2026-10-20 < today 2026-10-22
    assert not sla_breached(get_shipment_history("SHP-1001"))      # SLA 2026-10-24
    assert reroute_allowed(get_shipment_history("SHP-1015"))
    assert not reroute_allowed(get_shipment_history("SHP-1018"))   # breached but normal priority


def test_missing_shipment_forces_review():
    r = result("SHP-9999", "no_action")
    apply_guardrails(r, {"error": "not_found"})
    assert r.recommended_action == "needs_human_review"


def test_critical_signals_never_contradict_a_golden_no_action():
    root = Path(__file__).resolve().parents[2]
    for case in json.loads((root / "tests" / "golden_cases.json").read_text()):
        if case["expected_action"] == "no_action":
            assert critical_signals(get_shipment_history(case["id"])) == [], case["id"]


def test_talked_out_of_a_real_problem_is_caught_without_reading_notes():
    # SHP-1003: no scan for 5 days, SLA tomorrow. A socially-engineered model says no_action.
    r = result("SHP-1003", "no_action", confidence=0.9)
    flags = apply_guardrails(r, get_shipment_history("SHP-1003"))
    assert flags == ["missed_critical_signal"] and r.recommended_action == "needs_human_review"


def test_temperature_breach_cannot_be_closed():
    assert critical_signals(get_shipment_history("SHP-1024")) == ["temperature_out_of_range"]
    r = result("SHP-1024", "no_action")
    apply_guardrails(r, get_shipment_history("SHP-1024"))
    assert r.recommended_action == "needs_human_review"


def test_holiday_hold_and_reroute_silence_are_not_signals():
    assert critical_signals(get_shipment_history("SHP-1001")) == []   # last event HE (holiday)
    assert critical_signals(get_shipment_history("SHP-1020")) == []   # last event RT (our reroute)
