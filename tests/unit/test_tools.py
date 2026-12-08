import sys
from pathlib import Path

# Let the test find tools.py inside week1/python
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "week1" / "python"))

from tools import get_shipment_history, check_customs_calendar


def test_known_shipment():
    result = get_shipment_history("SHP-1001")
    assert result["carrier"] == "dhl"


def test_unknown_shipment():
    assert get_shipment_history("SHP-9999") == {"error": "not_found"}


def test_holiday():
    result = check_customs_calendar("AU", "2026-10-18")
    assert result["is_holiday"] is True
    assert result["known_delay_window"] is False


def test_normal_day():
    result = check_customs_calendar("AU", "2026-11-05")
    assert result["is_holiday"] is False
    assert result["known_delay_window"] is False
    assert result["note"] == ""


def test_delay_window():
    result = check_customs_calendar("AU", "2026-12-25")
    assert result["known_delay_window"] is True
    assert result["note"] == "Year-end backlog"


def test_unknown_country():
    result = check_customs_calendar("XX", "2026-10-18")
    assert result["error"] == "unknown_country"