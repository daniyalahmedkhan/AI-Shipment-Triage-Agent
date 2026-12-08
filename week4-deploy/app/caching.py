# week4-deploy/app/caching.py
"""Caching (Week 4, Build 8).

Two layers, honest about what works with our model:

1. Provider prompt caching. Gemini caches a repeated prompt prefix automatically ("implicit caching"),
   but only above a minimum prompt size (4,096 tokens for the Gemini 3.x Flash models). Our system
   prompt + tool definitions are ~1k tokens, so implicit caching rarely triggers. We still keep the
   stable part (system prompt, tool list) FIRST in every request so it would be cacheable, and we read
   `cached_tokens` from the usage data so any hit shows up in the numbers.

2. Result caching (what actually saves money here). If the same shipment, with the SAME data, is
   triaged again under the same prompt version, reuse the earlier answer: 0 tokens, ~0 latency.
   The key is a hash of (shipment data + prompt version), so a new scan event or a prompt change
   automatically misses the cache. No stale answers. needs_human_review answers are NOT cached:
   those cases deserve a fresh look (and routing sends a repeat to the strong model).
"""
import hashlib
import json
import os

import agent

CACHE_TTL_SECONDS = int(os.getenv("CACHE_TTL_SECONDS", "3600"))
CACHE_ENABLED = os.getenv("CACHE_ENABLED", "1") == "1"

# Changes whenever the decision rules change -> old cached answers stop matching.
PROMPT_VERSION = hashlib.sha256((agent.SYSTEM + agent.STRUCTURE_PROMPT).encode()).hexdigest()[:12]


def cache_key(shipment: dict) -> str:
    payload = json.dumps({"shipment": shipment, "prompt": PROMPT_VERSION}, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def should_cache(result) -> bool:
    return CACHE_ENABLED and result.recommended_action != "needs_human_review"
