"""Reading and writing the Atlas store (the tables in migrations/001_initial.sql).

Small functions that each take an open psycopg connection, so the caller
decides the transaction (the investigator commits after every step, so a
crash mid-investigation keeps everything recorded so far). Every value goes
in as a query parameter, never into the SQL text.

    import psycopg
    from atlas.common.store import store
    with pg.connect(settings.store_url()) as conn:   # atlas.common.pg: over IPv4
        incident = store.create_incident(conn, ...)
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from psycopg.types.json import Jsonb

# A tool's output is stored up to this many characters (the full length is
# recorded too). Enough to read the evidence; not megabytes of plan XML per row.
MAX_STORED_OUTPUT_CHARS = 20_000


def truncate(text: str | None, limit: int = MAX_STORED_OUTPUT_CHARS) -> tuple[str | None, int | None, bool]:
    """(stored text, full length, truncated?)."""
    if text is None:
        return None, None, False
    if len(text) <= limit:
        return text, len(text), False
    return text[:limit] + f"\n... [truncated: {len(text) - limit} more characters]", len(text), True


# ---------------------------------------------------------------------------
# incidents
# ---------------------------------------------------------------------------
def create_incident(conn, *, environment: str, source: str, symptom: str,
                    window_start: datetime, window_end: datetime, alert_payload: dict | None = None,
                    budget_profile: str = "full") -> int:
    """budget_profile: 'full' or 'routine' (migration 006; only an explicit flag sets 'routine')."""
    row = conn.execute(
        """INSERT INTO incidents (environment, source, symptom, alert_payload, window_start, window_end, budget_profile)
           VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING incident_id""",
        (environment, source, symptom, Jsonb(alert_payload) if alert_payload is not None else None,
         window_start, window_end, budget_profile)).fetchone()
    return row[0]


def set_incident_status(conn, incident_id: int, status: str) -> None:
    conn.execute("UPDATE incidents SET status = %s WHERE incident_id = %s", (status, incident_id))


# ---------------------------------------------------------------------------
# investigations
# ---------------------------------------------------------------------------
def start_investigation(conn, *, incident_id: int, model_provider: str, model_deployment: str, model_id: str,
                        prompt_version: str, max_tool_calls: int, max_tokens: int, max_cost_usd: Decimal,
                        mode: str = "single", memory: str = "off", budget_profile: str = "full") -> int:
    """mode: 'single' (Phase 6's investigator) or 'team' (migration 002); memory: 'on'/'off' (003);
    budget_profile: 'full' or 'routine' (006)."""
    row = conn.execute(
        """INSERT INTO investigations (incident_id, model_provider, model_deployment, model_id, prompt_version,
                                       max_tool_calls, max_tokens, max_cost_usd, mode, memory, budget_profile)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING investigation_id""",
        (incident_id, model_provider, model_deployment, model_id, prompt_version,
         max_tool_calls, max_tokens, max_cost_usd, mode, memory, budget_profile)).fetchone()
    conn.execute("UPDATE incidents SET status = 'investigating' WHERE incident_id = %s", (incident_id,))
    return row[0]


def finish_investigation(conn, investigation_id: int, *, status: str, stop_reason: str,
                         error_message: str | None = None) -> None:
    """status: completed, incomplete (a budget stopped it), or failed. Usage totals come from the steps."""
    conn.execute(
        """UPDATE investigations
           SET finished_at = now(), status = %s, stop_reason = %s, error_message = %s,
               -- submissions (submit_diagnosis, submit_findings) and delegations (ask_*) are steps too,
               -- for the record, but not tool calls of the budget
               tool_calls    = (SELECT count(*) FROM steps WHERE investigation_id = %s AND kind = 'tool_call'
                                AND tool_name NOT IN ('submit_diagnosis', 'submit_findings')
                                AND tool_name NOT LIKE 'ask\\_%%'),   -- an escaped _ : a literal underscore
               input_tokens  = (SELECT coalesce(sum(input_tokens), 0)  FROM steps WHERE investigation_id = %s),
               output_tokens = (SELECT coalesce(sum(output_tokens), 0) FROM steps WHERE investigation_id = %s),
               cache_creation_tokens = (SELECT coalesce(sum(cache_creation_tokens), 0) FROM steps
                                        WHERE investigation_id = %s),
               cache_read_tokens     = (SELECT coalesce(sum(cache_read_tokens), 0) FROM steps
                                        WHERE investigation_id = %s),
               cost_usd      = (SELECT coalesce(sum(cost_usd), 0)      FROM steps WHERE investigation_id = %s)
           WHERE investigation_id = %s""",
        (status, stop_reason, error_message, investigation_id, investigation_id, investigation_id,
         investigation_id, investigation_id, investigation_id, investigation_id))


# ---------------------------------------------------------------------------
# steps
# ---------------------------------------------------------------------------
@dataclass
class Step:
    kind: str                           # 'model_turn' or 'tool_call'
    started_at: datetime
    duration_ms: int
    input: dict
    output_text: str | None = None
    tool_name: str | None = None
    tool_use_id: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: Decimal | None = None
    error: str | None = None
    agent: str = "investigator"         # which agent took the step (migration 002)
    cache_creation_tokens: int | None = None   # prompt caching (migration 006): written to the cache
    cache_read_tokens: int | None = None       # ... and read from it (input_tokens is the uncached rest)


def add_step(conn, investigation_id: int, step: Step) -> int:
    """Append a step (seq = the next number) and return its seq."""
    stored, full_length, truncated = truncate(step.output_text)
    row = conn.execute(
        """INSERT INTO steps (investigation_id, seq, kind, started_at, duration_ms, tool_name, tool_use_id,
                              input, output_text, output_chars, output_truncated,
                              input_tokens, output_tokens, cost_usd, error, agent,
                              cache_creation_tokens, cache_read_tokens)
           VALUES (%s, (SELECT coalesce(max(seq), 0) + 1 FROM steps WHERE investigation_id = %s),
                   %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
           RETURNING seq""",
        (investigation_id, investigation_id, step.kind, step.started_at, step.duration_ms, step.tool_name,
         step.tool_use_id, Jsonb(step.input), stored, full_length, truncated,
         step.input_tokens, step.output_tokens, step.cost_usd, step.error, step.agent,
         step.cache_creation_tokens, step.cache_read_tokens)).fetchone()
    return row[0]


# ---------------------------------------------------------------------------
# diagnoses
# ---------------------------------------------------------------------------
def save_diagnosis(conn, investigation_id: int, *, schema_version: str, complete: bool, diagnosis: dict) -> None:
    """The whole validated document goes into `diagnosis`; three fields are copied into columns
    for listing and (Phase 9) scoring."""
    conn.execute(
        """INSERT INTO diagnoses (investigation_id, schema_version, complete, summary, root_cause, confidence, diagnosis)
           VALUES (%s, %s, %s, %s, %s, %s, %s)""",
        (investigation_id, schema_version, complete, diagnosis["summary"], diagnosis.get("root_cause"),
         diagnosis["confidence"], Jsonb(diagnosis)))


# ---------------------------------------------------------------------------
# incident memory (migration 003)
# ---------------------------------------------------------------------------
def save_memory(conn, *, environment: str, investigation_id: int, symptom: str, root_cause: str, fix: str,
                evidence_tools: list[str], objects: list[str], keywords: str) -> None:
    conn.execute(
        """INSERT INTO incident_memory (environment, investigation_id, symptom, root_cause, fix, evidence_tools,
                                        objects, keywords)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
        (environment, investigation_id, symptom, root_cause, fix, evidence_tools, objects, keywords))


def recent_memories(conn, environment: str, limit: int = 200) -> list[dict]:
    cur = conn.execute(
        """SELECT memory_id, created_at, investigation_id, symptom, root_cause, fix, evidence_tools, objects, keywords
           FROM incident_memory WHERE environment = %s ORDER BY created_at DESC LIMIT %s""", (environment, limit))
    columns = [c.name for c in cur.description]
    return [dict(zip(columns, row)) for row in cur.fetchall()]


# ---------------------------------------------------------------------------
# reading (atlas show / atlas list, B5)
# ---------------------------------------------------------------------------
def list_investigations(conn, limit: int = 20) -> list[dict]:
    cur = conn.execute(
        """SELECT i.investigation_id, i.started_at, i.status, i.stop_reason, i.cost_usd, i.tool_calls,
                  n.symptom, n.environment, d.root_cause, d.confidence
           FROM investigations AS i
           JOIN incidents AS n ON n.incident_id = i.incident_id
           LEFT JOIN diagnoses AS d ON d.investigation_id = i.investigation_id
           ORDER BY i.investigation_id DESC
           LIMIT %s""", (limit,))
    columns = [c.name for c in cur.description]
    return [dict(zip(columns, row)) for row in cur.fetchall()]


def get_investigation(conn, investigation_id: int) -> dict | None:
    """One investigation with its incident and diagnosis (atlas show), or None."""
    cur = conn.execute(
        """SELECT i.*, n.environment, n.source, n.symptom, n.alert_payload, n.window_start, n.window_end,
                  d.diagnosis, d.complete AS diagnosis_complete, d.schema_version
           FROM investigations AS i
           JOIN incidents AS n ON n.incident_id = i.incident_id
           LEFT JOIN diagnoses AS d ON d.investigation_id = i.investigation_id
           WHERE i.investigation_id = %s""", (investigation_id,))
    row = cur.fetchone()
    return dict(zip([c.name for c in cur.description], row)) if row else None


def get_steps(conn, investigation_id: int) -> list[dict]:
    cur = conn.execute("SELECT * FROM steps WHERE investigation_id = %s ORDER BY seq", (investigation_id,))
    columns = [c.name for c in cur.description]
    return [dict(zip(columns, row)) for row in cur.fetchall()]


def utc_now() -> datetime:
    return datetime.now(timezone.utc)
