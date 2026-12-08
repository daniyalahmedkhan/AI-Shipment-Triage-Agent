# A standalone MCP server exposing the shipment tools to ANY MCP client
#
#   python week2/mcp_server/server.py                 # stdio: local child process of Claude Desktop/Code
#   MCP_AUTH_TOKEN=... python week2/mcp_server/server.py --http   # network: http://127.0.0.1:8765/mcp
#
# Security (Week 3 review, item 6): stdio has no network surface. The HTTP transport REFUSES to start
# without a token, and every request must send  Authorization: Bearer <MCP_AUTH_TOKEN>.
# (CVE-2026-33032 was exactly an MCP endpoint without auth.) All tools are read-only.
import json
import os
import secrets
import sys
from pathlib import Path

from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer

# Reuse the Week 1 tool functions — the logic is not rewritten
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "week1" / "python"))
from tools import get_shipment_history as _history, check_customs_calendar as _calendar

HTTP_MODE = "--http" in sys.argv
HOST, PORT = os.getenv("MCP_HOST", "127.0.0.1"), int(os.getenv("MCP_PORT", "8765"))


class StaticTokenVerifier:
    """Checks the bearer token on every HTTP request (constant-time compare)."""

    def __init__(self, expected: str):
        self.expected = expected

    async def verify_token(self, token: str) -> AccessToken | None:
        if token and secrets.compare_digest(token, self.expected):
            return AccessToken(token=token, client_id="shipment-tools-client", scopes=["shipments:read"])
        return None


def _auth_kwargs() -> dict:
    if not HTTP_MODE:
        return {}
    token = os.getenv("MCP_AUTH_TOKEN")
    if not token or len(token) < 16:
        sys.exit("Refusing to start the HTTP transport without MCP_AUTH_TOKEN (16+ characters).")
    base = f"http://{HOST}:{PORT}"
    return {"token_verifier": StaticTokenVerifier(token),
            "auth": AuthSettings(issuer_url=base, resource_server_url=f"{base}/mcp",
                                 required_scopes=["shipments:read"],
                                 validate_token_resource=False)}   # static token, no audience claim to check


mcp = MCPServer("shipment-tools", version="1.1.0", **_auth_kwargs())


# --- TOOLS: actions the AI can request -------------------------------------
@mcp.tool()
def get_shipment_history(shipment_id: str) -> dict:
    """Fetch scan history and metadata for a shipment by ID (e.g. SHP-1001).
    Returns carrier, route, SLA date, scan events and temperature telemetry."""
    result = _history(shipment_id)
    if "error" in result:
        # A structured, actionable error the AI can reason about — never a raw crash
        return {"error": "shipment_not_found", "shipment_id": shipment_id,
                "hint": "Check the ID format (SHP-####) or escalate for human review."}
    return result


@mcp.tool()
def check_customs_calendar(country_code: str, date: str) -> dict:
    """Check whether a date is a customs holiday or known processing-delay window.
    country_code: ISO 2-letter code (e.g. AU). date: ISO date (e.g. 2026-10-18)."""
    result = _calendar(country_code, date)
    if "error" in result:
        return {"error": "unknown_country", "country_code": country_code,
                "hint": "Calendar data is not available for this country; escalate for human review."}
    return result


# --- RESOURCES: read-only data -----------------------------------------------
SCORECARDS = ROOT / "fixtures" / "carrier_scorecards.json"


def _scorecard(carrier: str) -> dict:
    data = json.loads(SCORECARDS.read_text())
    if carrier not in data:
        return {"error": "unknown_carrier", "carrier": carrier, "known_carriers": list(data)}
    return {"carrier": carrier, **data[carrier]}


# One fixed resource per carrier — appears directly in the Resources list
@mcp.resource("scorecard://dhl")
def scorecard_dhl() -> str:
    """DHL performance scorecard."""
    return json.dumps(_scorecard("dhl"))


@mcp.resource("scorecard://maersk")
def scorecard_maersk() -> str:
    """Maersk performance scorecard."""
    return json.dumps(_scorecard("maersk"))


@mcp.resource("scorecard://regional_ground")
def scorecard_regional() -> str:
    """Regional ground carrier performance scorecard."""
    return json.dumps(_scorecard("regional_ground"))


# The same data as a TOOL, so the AI itself can request it when reasoning
@mcp.tool()
def get_carrier_scorecard(carrier: str) -> dict:
    """Performance scorecard for a carrier (dhl, maersk, regional_ground):
    on-time rate, average delay hours, customs hold rate, notes."""
    return _scorecard(carrier)


if __name__ == "__main__":
    if HTTP_MODE:
        mcp.run(transport="streamable-http", host=HOST, port=PORT)
    else:
        mcp.run(transport="stdio")      # default transport: stdio (local, no network)