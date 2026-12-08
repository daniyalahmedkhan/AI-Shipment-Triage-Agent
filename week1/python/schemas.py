# week1/python/schemas.py
from typing import Literal
from pydantic import BaseModel, Field, PrivateAttr


class TriageResult(BaseModel):
    shipment_id: str
    exception_type: Literal["customs_hold", "missed_scan", "cold_chain", "carrier_delay", "other"]
    is_false_positive: bool
    confidence: float = Field(ge=0.0, le=1.0)
    recommended_action: Literal[
        "no_action", "notify_customer", "escalate_carrier", "recommend_reroute", "needs_human_review"
    ]
    reasoning: str

    # Filled by code (guardrails.py), never by the model, and kept out of the JSON schema sent to the AI.
    _guardrail_flags: list[str] = PrivateAttr(default_factory=list)

    @property
    def guardrail_flags(self) -> list[str]:
        return self._guardrail_flags
