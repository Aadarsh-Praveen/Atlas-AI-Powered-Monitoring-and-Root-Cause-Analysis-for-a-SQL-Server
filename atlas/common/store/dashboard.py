"""What the dashboard reads and records in the Atlas store (Phase 8, B1).

Reads: the incident list (with the status to show and the latest decision), one incident in
full, the overview numbers. Writes: a person's decision, and the Assistant's conversations.
Each write commits; reads don't change anything. Manual investigations are queued by
atlas/api/queue.py (queue_manual), next to the alerts.

The status shown for an incident (Phase 8 decision 5): its latest investigation's status
(completed, unreviewed, incomplete, failed; 'running' shown as investigating), or, before any
investigation, the incident's own (queued, investigating). A person's decision is a separate
column and never changes it (decision 4).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from psycopg.types.json import Jsonb

DECISIONS = ("approve_fix", "reject_fix", "applied", "resolved_without_action")
NOTE_REQUIRED = ("reject_fix", "applied")
SHOWN_STATUSES = ("queued", "investigating", "completed", "unreviewed", "incomplete", "failed")

# The shown status, in SQL (inv = the latest investigation, n = the incident).
_SHOWN = """CASE WHEN inv.status = 'running' THEN 'investigating'
                 WHEN inv.status IS NOT NULL THEN inv.status
                 ELSE n.status END"""

_LATEST = """
    LEFT JOIN LATERAL (SELECT i.investigation_id, i.status, i.cost_usd, i.started_at, i.finished_at, i.mode,
                              d.confidence, d.root_cause
                       FROM investigations AS i
                       LEFT JOIN diagnoses AS d ON d.investigation_id = i.investigation_id
                       WHERE i.incident_id = n.incident_id
                       ORDER BY i.investigation_id DESC LIMIT 1) AS inv ON true
    LEFT JOIN LATERAL (SELECT x.decision, x.decided_by, x.decided_at
                       FROM decisions AS x WHERE x.incident_id = n.incident_id
                       ORDER BY x.decided_at DESC, x.decision_id DESC LIMIT 1) AS dec ON true"""


def _rows(cur) -> list[dict]:
    columns = [c.name for c in cur.description]
    return [dict(zip(columns, row)) for row in cur.fetchall()]


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------
def list_incidents(conn, limit: int = 20, status: str | None = None, since: datetime | None = None,
                   until: datetime | None = None) -> list[dict]:
    """Recent incidents, newest first, with the shown status, the latest diagnosis's confidence and
    root cause, its cost, and the latest decision. status: one of SHOWN_STATUSES."""
    where, params = [], []
    if status:
        where.append(f"({_SHOWN}) = %s")
        params.append(status)
    if since:
        where.append("n.created_at >= %s")
        params.append(since)
    if until:
        where.append("n.created_at < %s")
        params.append(until)
    cur = conn.execute(f"""
        SELECT n.incident_id, n.created_at, n.environment, n.source, n.symptom, n.alert_rule, n.severity,
               n.alert_count, n.resolved_at, n.requested_by, n.status AS incident_status,
               {_SHOWN} AS status,
               inv.investigation_id AS latest_investigation_id, inv.mode, inv.confidence, inv.root_cause,
               inv.cost_usd,
               dec.decision AS latest_decision, dec.decided_by AS latest_decision_by,
               dec.decided_at AS latest_decision_at
        FROM incidents AS n {_LATEST}
        {"WHERE " + " AND ".join(where) if where else ""}
        ORDER BY n.incident_id DESC
        LIMIT %s""", (*params, limit))
    return _rows(cur)


def get_incident(conn, incident_id: int) -> dict | None:
    """One incident: its row, every investigation (newest first), every decision, every alert
    received for it (without the payloads, which the incident's own alert_payload shows)."""
    cur = conn.execute(f"""
        SELECT n.*, {_SHOWN} AS shown_status
        FROM incidents AS n {_LATEST}
        WHERE n.incident_id = %s""", (incident_id,))
    rows = _rows(cur)
    if not rows:
        return None
    incident = rows[0]
    incident["investigations"] = _rows(conn.execute("""
        SELECT i.investigation_id, i.started_at, i.finished_at, i.status, i.stop_reason, i.mode, i.memory,
               i.prompt_version, i.tool_calls, i.input_tokens, i.output_tokens, i.cost_usd,
               d.confidence, d.root_cause, d.summary
        FROM investigations AS i LEFT JOIN diagnoses AS d ON d.investigation_id = i.investigation_id
        WHERE i.incident_id = %s ORDER BY i.investigation_id DESC""", (incident_id,)))
    incident["decisions"] = _rows(conn.execute("""
        SELECT decision_id, investigation_id, decided_at, decided_by, decision, note
        FROM decisions WHERE incident_id = %s ORDER BY decided_at DESC, decision_id DESC""", (incident_id,)))
    incident["alerts"] = _rows(conn.execute("""
        SELECT alert_row_id, received_at, alert_id, monitor_condition, alert_rule, action
        FROM incident_alerts WHERE incident_id = %s ORDER BY alert_row_id""", (incident_id,)))
    return incident


def overview(conn, environment: str, since: datetime) -> dict:
    """The overview page's numbers for incidents created since `since`, in one environment."""
    by_status = {r["status"]: r["count"] for r in _rows(conn.execute(f"""
        SELECT {_SHOWN} AS status, count(*) AS count
        FROM incidents AS n {_LATEST}
        WHERE n.environment = %s AND n.created_at >= %s GROUP BY 1""", (environment, since)))}
    per_day = _rows(conn.execute("""
        SELECT date_trunc('day', i.started_at)::date AS day, count(*) AS investigations,
               coalesce(sum(i.cost_usd), 0) AS cost_usd
        FROM investigations AS i JOIN incidents AS n ON n.incident_id = i.incident_id
        WHERE n.environment = %s AND i.started_at >= %s GROUP BY 1 ORDER BY 1""", (environment, since)))
    totals = _rows(conn.execute("""
        SELECT count(*) AS investigations,
               avg(i.cost_usd) AS avg_cost_usd,
               avg(extract(epoch FROM i.finished_at - i.started_at)) AS avg_duration_s,
               count(*) FILTER (WHERE i.status = 'completed' AND i.mode = 'team') AS approved,
               count(*) FILTER (WHERE i.status = 'unreviewed') AS unreviewed
        FROM investigations AS i JOIN incidents AS n ON n.incident_id = i.incident_id
        WHERE n.environment = %s AND i.started_at >= %s AND i.finished_at IS NOT NULL""",
                                    (environment, since)))[0]
    reviewed = totals["approved"] + totals["unreviewed"]
    decisions = {r["decision"]: r["count"] for r in _rows(conn.execute("""
        SELECT x.decision, count(*) AS count
        FROM decisions AS x JOIN incidents AS n ON n.incident_id = x.incident_id
        WHERE n.environment = %s AND x.decided_at >= %s GROUP BY 1""", (environment, since)))}
    return {"since": since, "environment": environment,
            "incidents_by_status": by_status, "investigations_per_day": per_day,
            "investigations": totals["investigations"],
            "avg_cost_usd": totals["avg_cost_usd"], "avg_duration_s": totals["avg_duration_s"],
            # the auditor's approval rate: approved / (approved + unreviewed), team runs only
            "auditor_approval_rate": (totals["approved"] / reviewed) if reviewed else None,
            "decisions": decisions}


# ---------------------------------------------------------------------------
# A person's decision
# ---------------------------------------------------------------------------
class DecisionError(ValueError):
    """The decision can't be recorded as given (the message says why)."""


def add_decision(conn, *, incident_id: int, decision: str, decided_by: str, note: str | None = None,
                 investigation_id: int | None = None) -> dict:
    if decision not in DECISIONS:
        raise DecisionError(f"decision must be one of {', '.join(DECISIONS)}")
    if decision in NOTE_REQUIRED and not (note or "").strip():
        raise DecisionError("a rejection needs a reason, and 'applied' a note on what was done")
    if conn.execute("SELECT 1 FROM incidents WHERE incident_id = %s", (incident_id,)).fetchone() is None:
        raise LookupError(f"no incident {incident_id}")
    if investigation_id is not None and conn.execute(
            "SELECT 1 FROM investigations WHERE investigation_id = %s AND incident_id = %s",
            (investigation_id, incident_id)).fetchone() is None:
        raise DecisionError(f"investigation {investigation_id} isn't one of incident {incident_id}'s")
    cur = conn.execute("""
        INSERT INTO decisions (incident_id, investigation_id, decided_by, decision, note)
        VALUES (%s, %s, %s, %s, %s)
        RETURNING decision_id, incident_id, investigation_id, decided_at, decided_by, decision, note""",
        (incident_id, investigation_id, decided_by.strip(), decision, (note or "").strip() or None))
    row = _rows(cur)[0]
    conn.commit()
    return row


# ---------------------------------------------------------------------------
# The Assistant's conversations
# ---------------------------------------------------------------------------
def start_conversation(conn, *, environment: str, incident_id: int | None, started_by: str,
                       max_cost_usd: Decimal) -> int:
    if incident_id is not None and conn.execute(
            "SELECT 1 FROM incidents WHERE incident_id = %s", (incident_id,)).fetchone() is None:
        raise LookupError(f"no incident {incident_id}")
    row = conn.execute("""INSERT INTO chat_conversations (environment, incident_id, started_by, max_cost_usd)
                          VALUES (%s, %s, %s, %s) RETURNING conversation_id""",
                       (environment, incident_id, started_by, max_cost_usd)).fetchone()
    conn.commit()
    return row[0]


def get_conversation(conn, conversation_id: int) -> dict | None:
    """The conversation, its turns in order, and what it has spent."""
    rows = _rows(conn.execute("SELECT * FROM chat_conversations WHERE conversation_id = %s", (conversation_id,)))
    if not rows:
        return None
    conversation = rows[0]
    conversation["turns"] = _rows(conn.execute("""
        SELECT seq, asked_at, asked_by, question, status, answer, message, prompt_version, tool_calls,
               input_tokens, output_tokens, cost_usd, duration_ms
        FROM chat_turns WHERE conversation_id = %s ORDER BY seq""", (conversation_id,)))
    conversation["spent_usd"] = sum((t["cost_usd"] for t in conversation["turns"]), Decimal("0"))
    return conversation


def add_turn(conn, conversation_id: int, *, asked_by: str, question: str, status: str, answer: dict | None,
             message: str | None, prompt_version: str, tool_calls: int, input_tokens: int, output_tokens: int,
             cost_usd: Decimal, duration_ms: int, steps: list[dict]) -> int:
    """Record one question and its outcome; returns its seq."""
    row = conn.execute("""
        INSERT INTO chat_turns (conversation_id, seq, asked_by, question, status, answer, message, prompt_version,
                                tool_calls, input_tokens, output_tokens, cost_usd, duration_ms, steps)
        VALUES (%s, (SELECT coalesce(max(seq), 0) + 1 FROM chat_turns WHERE conversation_id = %s),
                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING seq""",
        (conversation_id, conversation_id, asked_by, question, status, Jsonb(answer) if answer is not None else None,
         message, prompt_version, tool_calls, input_tokens, output_tokens, cost_usd, duration_ms,
         Jsonb(steps))).fetchone()
    conn.commit()
    return row[0]
