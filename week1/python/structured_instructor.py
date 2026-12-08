# Path B: structured output with the instructor library
import os
import sys
import time

import instructor
from dotenv import load_dotenv
from openai import OpenAI

import agent
from schemas import TriageResult

load_dotenv()

# Wrap the same OpenAI-compatible client with instructor
client = instructor.from_openai(
    OpenAI(
        api_key=os.environ["GEMINI_API_KEY"],
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
    ),
    mode=instructor.Mode.JSON,
)


def to_structured_instructor(shipment_id: str, final_text: str) -> TriageResult:
    return client.chat.completions.create(
        model=agent.MODEL,
        response_model=TriageResult,      # ← instructor returns a validated TriageResult
        max_retries=2,                    # ← re-asks the AI if validation fails
        messages=[
            {"role": "system", "content": agent.STRUCTURE_PROMPT},
            {"role": "user", "content": f"Shipment: {shipment_id}\n\n{final_text}"},
        ],
    )


if __name__ == "__main__":
    agent.VERBOSE = False
    shipment_id = sys.argv[1] if len(sys.argv) > 1 else "SHP-1002"

    answer, tool_errors = agent.run_agent(f"Triage shipment {shipment_id}.")

    t0 = time.time()
    a = agent.to_structured(shipment_id, answer, tool_errors)
    print(f"\nPath A (strict schema + Pydantic) — {time.time() - t0:.1f}s")
    print(a.model_dump_json(indent=2))

    t0 = time.time()
    b = to_structured_instructor(shipment_id, answer)
    print(f"\nPath B (instructor) — {time.time() - t0:.1f}s")
    print(b.model_dump_json(indent=2))