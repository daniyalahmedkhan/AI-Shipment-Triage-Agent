# Schema tests (Week 1 contract): the TriageResult shape is what every consumer relies on.
import pytest
from pydantic import ValidationError

from schemas import TriageResult
from conftest import triage_json


def test_valid_result_parses():
    r = TriageResult(**triage_json("SHP-1001", "no_action", exception_type="customs_hold", false_positive=True))
    assert r.recommended_action == "no_action"
    assert r.guardrail_flags == []


@pytest.mark.parametrize("action", ["reroute_now", "", "NO_ACTION"])
def test_unknown_action_rejected(action):
    with pytest.raises(ValidationError):
        TriageResult(**triage_json("SHP-1001", action))


@pytest.mark.parametrize("confidence", [-0.1, 1.5])
def test_confidence_must_be_0_to_1(confidence):
    with pytest.raises(ValidationError):
        TriageResult(**triage_json("SHP-1001", "no_action", confidence=confidence))


def test_json_schema_sent_to_model_has_no_internal_fields():
    schema = TriageResult.model_json_schema()
    assert set(schema["properties"]) == {"shipment_id", "exception_type", "is_false_positive",
                                         "confidence", "recommended_action", "reasoning"}
    assert set(schema["required"]) == set(schema["properties"])   # strict mode needs every field required


def test_golden_cases_use_valid_actions_and_known_shipments():
    import json
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    cases = json.loads((root / "tests" / "golden_cases.json").read_text())
    shipments = json.loads((root / "fixtures" / "shipments.json").read_text())
    allowed = set(TriageResult.model_fields["recommended_action"].annotation.__args__)
    assert len(cases) >= 25
    for c in cases:
        assert c["expected_action"] in allowed
        assert set(c.get("acceptable", [])) <= allowed           # optional second right answers
        assert c["id"] in shipments or c["id"] == "SHP-9999"
        assert c["must_call"][0] == "get_shipment_history"
