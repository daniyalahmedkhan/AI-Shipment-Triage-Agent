# Kill/resume, automated: a pending approval must survive an API restart (needs a real Postgres).
import os
import uuid

import pytest
from fastapi.testclient import TestClient

from conftest import completion, triage_json

pytestmark = pytest.mark.skipif(os.getenv("DATABASE_URL", "memory").startswith("memory"),
                                reason="needs DATABASE_URL pointing at Postgres (CI provides one)")


def test_pending_approval_survives_restart(fake_llm, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_PER_MINUTE", "1000")
    from app import main
    fake_llm([completion(tool_calls=[("get_shipment_history", {"shipment_id": "SHP-1015"})]),
              completion(content="SLA breached, high priority: recommend_reroute")],
             structured=triage_json("SHP-1015", "recommend_reroute"))

    with TestClient(main.app) as first_process:                     # "container" 1
        saver = main.app.state.saver
        saver.delete_thread("triage-SHP-1015")
        run = first_process.post("/graph/run", json={"shipment_id": "SHP-1015"}).json()
        assert run["status"] == "paused"
        first_saver = main.app.state.saver                          # keep a reference to compare
    # leaving the block = shutdown: pool closed, graph object gone (like `docker compose rm -sf api`)

    with TestClient(main.app) as second_process:                    # "container" 2, fresh objects
        assert main.app.state.saver is not first_saver               # really a new connection/saver
        status = second_process.get("/graph/status/SHP-1015").json()
        assert status["status"] == "paused" and status["question"] == "Approve re-route?"
        done = second_process.post("/graph/resume",
                                   json={"shipment_id": "SHP-1015", "decision": "rejected"}).json()
        assert done["status"] == "finished" and done["human_decision"] == "rejected"
