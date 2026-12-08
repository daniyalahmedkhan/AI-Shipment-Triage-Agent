# week4-deploy/app/store.py
"""Where the API keeps its memory: decision history (audit log + routing memory) and the result cache.

Two interchangeable backends:
  PostgresStore  - production (docker compose / Railway). Survives restarts.
  MemoryStore    - DATABASE_URL=memory: tests, CI and quick local runs without a database.
"""
import json
import threading
import time


class MemoryStore:
    def __init__(self):
        self._history: list[dict] = []
        self._cache: dict[str, tuple[float, dict]] = {}
        self._flags: dict[str, str] = {}
        self._audit: list[dict] = []
        self._lock = threading.Lock()

    def get_flag(self, name: str, default: str = "") -> str:
        with self._lock:
            return self._flags.get(name, default)

    def set_flag(self, name: str, value: str):
        with self._lock:
            self._flags[name] = value

    def audit(self, actor: str, event: str, detail: str = ""):
        with self._lock:
            self._audit.append({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                "actor": actor, "event": event, "detail": detail})

    def audit_log(self, limit: int = 50) -> list[dict]:
        with self._lock:
            return list(reversed(self._audit[-limit:]))

    def recent(self, limit: int = 20) -> list[dict]:
        with self._lock:
            return list(reversed(self._history[-limit:]))

    def setup(self):
        pass

    def had_prior_review(self, shipment_id: str) -> bool:
        with self._lock:
            rows = [r for r in self._history if r["shipment_id"] == shipment_id]
        return bool(rows) and rows[-1]["action"] == "needs_human_review"

    def log_triage(self, **row):
        with self._lock:
            self._history.append({**row, "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})

    def cache_get(self, key: str, ttl_seconds: int) -> dict | None:
        with self._lock:
            hit = self._cache.get(key)
        if hit and time.time() - hit[0] < ttl_seconds:
            return hit[1]
        return None

    def cache_put(self, key: str, result: dict):
        with self._lock:
            self._cache[key] = (time.time(), result)

    def stats(self) -> dict:
        with self._lock:
            return _summarise(list(self._history))


class PostgresStore:
    def __init__(self, pool):
        self.pool = pool

    def setup(self):
        with self.pool.connection() as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS triage_history (
                id SERIAL PRIMARY KEY,
                shipment_id TEXT NOT NULL,
                tier TEXT, action TEXT, reason TEXT,
                guardrail_flags TEXT,
                cache_hit BOOLEAN DEFAULT FALSE,
                prompt_tokens INTEGER DEFAULT 0,
                completion_tokens INTEGER DEFAULT 0,
                latency_ms INTEGER DEFAULT 0,
                trace_id TEXT,
                created_at TIMESTAMPTZ DEFAULT now())""")
            conn.execute("""CREATE TABLE IF NOT EXISTS triage_cache (
                cache_key TEXT PRIMARY KEY,
                result JSONB NOT NULL,
                created_at TIMESTAMPTZ DEFAULT now())""")
            conn.execute("""CREATE TABLE IF NOT EXISTS app_flags (
                name TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TIMESTAMPTZ DEFAULT now())""")
            conn.execute("""CREATE TABLE IF NOT EXISTS audit_log (
                id SERIAL PRIMARY KEY, actor TEXT, event TEXT, detail TEXT,
                created_at TIMESTAMPTZ DEFAULT now())""")

    def get_flag(self, name: str, default: str = "") -> str:
        with self.pool.connection() as conn:
            row = conn.execute("SELECT value FROM app_flags WHERE name = %s", (name,)).fetchone()
        return row[0] if row else default

    def set_flag(self, name: str, value: str):
        with self.pool.connection() as conn:
            conn.execute("INSERT INTO app_flags (name, value) VALUES (%s, %s) ON CONFLICT (name) "
                         "DO UPDATE SET value = EXCLUDED.value, updated_at = now()", (name, value))

    def audit(self, actor: str, event: str, detail: str = ""):
        with self.pool.connection() as conn:
            conn.execute("INSERT INTO audit_log (actor, event, detail) VALUES (%s, %s, %s)", (actor, event, detail))

    def audit_log(self, limit: int = 50) -> list[dict]:
        with self.pool.connection() as conn:
            rows = conn.execute("SELECT created_at, actor, event, detail FROM audit_log "
                                "ORDER BY id DESC LIMIT %s", (limit,)).fetchall()
        return [{"at": r[0].isoformat(), "actor": r[1], "event": r[2], "detail": r[3]} for r in rows]

    def recent(self, limit: int = 20) -> list[dict]:
        keys = ["shipment_id", "tier", "action", "reason", "cache_hit", "prompt_tokens", "completion_tokens",
                "latency_ms", "created_at"]
        with self.pool.connection() as conn:
            rows = conn.execute(f"SELECT {', '.join(keys)} FROM triage_history ORDER BY id DESC LIMIT %s",
                                (limit,)).fetchall()
        return [{**dict(zip(keys, r)), "created_at": r[-1].isoformat()} for r in rows]

    def had_prior_review(self, shipment_id: str) -> bool:
        with self.pool.connection() as conn:
            row = conn.execute("SELECT action FROM triage_history WHERE shipment_id = %s "
                               "ORDER BY id DESC LIMIT 1", (shipment_id,)).fetchone()
        return bool(row) and row[0] == "needs_human_review"

    def log_triage(self, **row):
        with self.pool.connection() as conn:
            conn.execute(
                "INSERT INTO triage_history (shipment_id, tier, action, reason, guardrail_flags, cache_hit, "
                "prompt_tokens, completion_tokens, latency_ms, trace_id) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (row["shipment_id"], row["tier"], row["action"], row["reason"],
                 ",".join(row.get("guardrail_flags", [])), row.get("cache_hit", False),
                 row.get("prompt_tokens", 0), row.get("completion_tokens", 0),
                 row.get("latency_ms", 0), row.get("trace_id")))

    def cache_get(self, key: str, ttl_seconds: int) -> dict | None:
        with self.pool.connection() as conn:
            row = conn.execute(
                "SELECT result FROM triage_cache WHERE cache_key = %s "
                "AND created_at > now() - make_interval(secs => %s)", (key, ttl_seconds)).fetchone()
        if not row:
            return None
        return row[0] if isinstance(row[0], dict) else json.loads(row[0])

    def cache_put(self, key: str, result: dict):
        with self.pool.connection() as conn:
            conn.execute(
                "INSERT INTO triage_cache (cache_key, result) VALUES (%s, %s) "
                "ON CONFLICT (cache_key) DO UPDATE SET result = EXCLUDED.result, created_at = now()",
                (key, json.dumps(result)))

    def stats(self) -> dict:
        with self.pool.connection() as conn:
            rows = conn.execute(
                "SELECT shipment_id, tier, action, cache_hit, prompt_tokens, completion_tokens, latency_ms "
                "FROM triage_history").fetchall()
        keys = ["shipment_id", "tier", "action", "cache_hit", "prompt_tokens", "completion_tokens", "latency_ms"]
        return _summarise([dict(zip(keys, r)) for r in rows])


def _summarise(rows: list[dict]) -> dict:
    """Numbers for the /stats endpoint and the README's cost section."""
    by_tier: dict[str, int] = {}
    for r in rows:
        by_tier[r["tier"]] = by_tier.get(r["tier"], 0) + 1
    llm_rows = [r for r in rows if not r.get("cache_hit")]
    return {
        "requests": len(rows),
        "by_tier": by_tier,
        "cache_hits": sum(1 for r in rows if r.get("cache_hit")),
        "prompt_tokens": sum(r.get("prompt_tokens", 0) for r in rows),
        "completion_tokens": sum(r.get("completion_tokens", 0) for r in rows),
        "avg_latency_ms_llm": round(sum(r.get("latency_ms", 0) for r in llm_rows) / len(llm_rows)) if llm_rows else 0,
    }
