# Week 2 MCP server: tools/resources are listed and return structured errors, HTTP auth is enforced.
import asyncio
import importlib
import sys
from pathlib import Path

import pytest

pytest.importorskip("mcp")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "week2" / "mcp_server"))


def load_server(monkeypatch, argv=("server.py",), token=None):
    monkeypatch.setattr(sys, "argv", list(argv))
    if token is None:
        monkeypatch.delenv("MCP_AUTH_TOKEN", raising=False)
    else:
        monkeypatch.setenv("MCP_AUTH_TOKEN", token)
    sys.modules.pop("server", None)
    return importlib.import_module("server")


def test_tools_and_resources_listed(monkeypatch):
    server = load_server(monkeypatch)
    tools = {t.name for t in asyncio.run(server.mcp.list_tools())}
    assert tools == {"get_shipment_history", "check_customs_calendar", "get_carrier_scorecard"}
    resources = {str(r.uri) for r in asyncio.run(server.mcp.list_resources())}
    assert "scorecard://dhl" in resources


def test_structured_errors(monkeypatch):
    server = load_server(monkeypatch)
    assert server.get_shipment_history("SHP-0000")["error"] == "shipment_not_found"
    assert server.check_customs_calendar("ZZ", "2026-10-18")["error"] == "unknown_country"


def test_http_mode_refuses_to_start_without_token(monkeypatch):
    with pytest.raises(SystemExit):
        load_server(monkeypatch, argv=("server.py", "--http"))


def test_token_verifier(monkeypatch):
    server = load_server(monkeypatch, argv=("server.py", "--http"), token="a-long-enough-token-123")
    verifier = server.StaticTokenVerifier("a-long-enough-token-123")
    assert asyncio.run(verifier.verify_token("a-long-enough-token-123")) is not None
    assert asyncio.run(verifier.verify_token("wrong")) is None
