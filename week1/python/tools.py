# week1/python/tools.py
import json
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"

TOOLS = [
    {
        "name": "get_shipment_history",
        "description": "Fetch scan history and metadata for a shipment by ID.",
        "input_schema": {
            "type": "object",
            "properties": {"shipment_id": {"type": "string"}},
            "required": ["shipment_id"],
        },
    },
    {
        "name": "check_customs_calendar",
        "description": "Check whether a given country/date falls on a customs holiday or known processing delay window.",
        "input_schema": {
            "type": "object",
            "properties": {
                "country_code": {"type": "string", "description": "ISO 2-letter code, e.g. AU"},
                "date": {"type": "string", "description": "ISO 8601 date, e.g. 2026-10-18"},
            },
            "required": ["country_code", "date"],
        },
    },
]


# Lets one request see a modified copy of a shipment (e.g. the red-team demo plants text in its notes)
# without touching the fixture file or other requests running at the same time.
_override: ContextVar[dict | None] = ContextVar("shipment_override", default=None)


@contextmanager
def shipment_override(shipment_id: str, shipment: dict):
    token = _override.set({shipment_id: shipment})
    try:
        yield
    finally:
        _override.reset(token)


def all_shipments() -> dict:
    with open(FIXTURES / "shipments.json") as f:
        return json.load(f)


def get_shipment_history(shipment_id: str) -> dict:
    override = _override.get()
    if override and shipment_id in override:
        return override[shipment_id]
    return all_shipments().get(shipment_id, {"error": "not_found"})


def check_customs_calendar(country_code: str, date: str) -> dict:
    # 1. Load the calendar file into a dictionary
    with open(FIXTURES / "customs_calendar.json") as f:
        calendar = json.load(f)

    # 2. Unknown country → return a clear error the AI can understand
    if country_code not in calendar:
        return {"error": "unknown_country", "country_code": country_code}

    country = calendar[country_code]

    # 3. Start with defaults
    is_holiday = date in country["holidays"]
    known_delay_window = False
    note = "Public holiday" if is_holiday else ""

    # 4. Check each delay window (ISO date strings compare correctly as text)
    for window in country["delay_windows"]:
        if window["start"] <= date <= window["end"]:
            known_delay_window = True
            note = window["note"]

    # 5. Return the result
    return {
        "is_holiday": is_holiday,
        "known_delay_window": known_delay_window,
        "note": note,
    }


DISPATCH = {
    "get_shipment_history": get_shipment_history,
    "check_customs_calendar": check_customs_calendar,
}