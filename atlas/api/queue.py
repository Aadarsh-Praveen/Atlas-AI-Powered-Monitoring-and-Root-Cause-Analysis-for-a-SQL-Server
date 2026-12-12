"""The queue is the Atlas store (Phase 7, A4): alerts become queued incidents; the worker
claims them one at a time.

Each function takes an open psycopg connection and commits what it did. The decision
itself (queue, attach, duplicate, resolved, ignored) is atlas/api/alerts.decide().

Claiming uses FOR UPDATE SKIP LOCKED, so even if two workers ran by mistake they could
never take the same incident. A worker that died mid-investigation leaves an incident
'investigating' with an old claimed_at: requeue_stale() puts it back (and marks the
abandoned investigation failed), when a worker starts. Twice at most: an incident whose
runs were stopped MAX_ABANDONED times (e.g. an investigation longer than the job's
30-minute timeout) is marked incomplete instead, so it can't cost a budget every 15 minutes.
"""

from __future__ import annotations

from datetime import timedelta

from psycopg.errors import UniqueViolation
from psycopg.types.json import Jsonb

from atlas.agents.investigator import incident_from_alert
from atlas.api.alerts import Alert, decide


def _one(conn, sql: str, params=()):
    row = conn.execute(sql, params).fetchone()
    return row[0] if row else None


def receive(conn, alert: Alert, environment: str, wakes: bool) -> tuple[str, int | None]:
    """Record one alert and act on it. Returns (action, incident_id)."""
    for attempt in range(2):                     # a concurrent webhook may create the open incident first
        row = conn.execute("SELECT incident_id FROM incident_alerts WHERE alert_id = %s AND monitor_condition = %s",
                           (alert.alert_id, alert.condition)).fetchone()
        seen_before, seen = row is not None, (row[0] if row else None)
        open_incident = _one(conn, """SELECT incident_id FROM incidents WHERE environment = %s AND alert_rule = %s
                                      AND status IN ('queued', 'investigating')""", (environment, alert.rule))
        latest = _one(conn, """SELECT incident_id FROM incidents WHERE environment = %s AND alert_rule = %s
                               ORDER BY created_at DESC LIMIT 1""", (environment, alert.rule))
        action = decide(alert, seen_before=seen_before, open_incident=open_incident, latest_incident=latest,
                        wakes=wakes)
        try:
            incident_id = _act(conn, action, alert, environment, open_incident, latest, seen)
            conn.commit()
            return action, incident_id
        except UniqueViolation:
            conn.rollback()
            if attempt:
                raise
    raise RuntimeError("unreachable")


def _act(conn, action: str, alert: Alert, environment: str, open_incident, latest, seen) -> int | None:
    if action == "duplicate":
        return seen
    incident_id = None
    if action == "queued":
        incident = incident_from_alert(alert.payload, environment)
        incident_id = _one(conn, """
            INSERT INTO incidents (environment, source, symptom, alert_payload, window_start, window_end, status,
                                   alert_rule, severity, alert_count, last_alert_at)
            VALUES (%s, 'alert', %s, %s, %s, %s, 'queued', %s, %s, 1, now()) RETURNING incident_id""",
            (environment, incident.symptom, Jsonb(alert.payload), incident.window_start, incident.window_end,
             alert.rule, alert.severity))
    elif action == "attached":
        incident_id = open_incident
        conn.execute("UPDATE incidents SET alert_count = alert_count + 1, last_alert_at = now() WHERE incident_id = %s",
                     (incident_id,))
    elif action == "resolved":
        incident_id = latest
        conn.execute("UPDATE incidents SET resolved_at = now() WHERE incident_id = %s", (incident_id,))
    conn.execute("""INSERT INTO incident_alerts (incident_id, alert_id, monitor_condition, alert_rule, action, payload)
                    VALUES (%s, %s, %s, %s, %s, %s)""",
                 (incident_id, alert.alert_id, alert.condition, alert.rule, action, Jsonb(alert.payload)))
    return incident_id


class ManualLimitReached(Exception):
    """ATLAS_MANUAL_PER_DAY manual investigations were already asked for today (UTC)."""


def queue_manual(conn, *, environment: str, symptom: str, window_start, window_end, requested_by: str,
                 per_day: int, budget_profile: str = "full") -> int:
    """"Investigate now" from the dashboard (Phase 8): a queued incident of source 'manual', for the
    next job run. At most `per_day` per UTC day and environment (each can spend a team budget).
    No alert rule, so it never deduplicates with alerts or with another manual request."""
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (MANUAL_LOCK,))     # two clicks at once: counted in turn
    today = _one(conn, """SELECT count(*) FROM incidents WHERE environment = %s AND source = 'manual'
                          AND created_at >= date_trunc('day', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'""",
                 (environment,))
    if today >= per_day:
        conn.rollback()
        raise ManualLimitReached(f"{today} manual investigations already today (UTC); the limit is {per_day} "
                                 "(ATLAS_MANUAL_PER_DAY)")
    incident_id = _one(conn, """
        INSERT INTO incidents (environment, source, symptom, window_start, window_end, status, requested_by,
                               budget_profile)
        VALUES (%s, 'manual', %s, %s, %s, 'queued', %s, %s) RETURNING incident_id""",
        (environment, symptom, window_start, window_end, requested_by, budget_profile))
    conn.commit()
    return incident_id


MANUAL_LOCK = 7_000_702             # serializes the daily count (any fixed number; DRAIN_LOCK is 7_000_701)


def claim_next(conn) -> dict | None:
    """Take the oldest queued incident (or None), marking it 'investigating'."""
    cur = conn.execute("""
        UPDATE incidents SET status = 'investigating', claimed_at = now()
        WHERE incident_id = (SELECT incident_id FROM incidents WHERE status = 'queued'
                             ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED)
        RETURNING incident_id, environment, source, symptom, alert_payload, window_start, window_end, alert_rule,
                  budget_profile""")
    row = cur.fetchone()
    conn.commit()
    return dict(zip([c.name for c in cur.description], row)) if row else None


MAX_ABANDONED = 2


def requeue_stale(conn, older_than: timedelta) -> tuple[int, int]:
    """Incidents a stopped worker left 'investigating': their running investigation marked failed,
    then the incident back to 'queued', or 'incomplete' after MAX_ABANDONED failed investigations.
    Returns (requeued, given up)."""
    ids = [r[0] for r in conn.execute(
        """SELECT incident_id FROM incidents WHERE status = 'investigating' AND claimed_at < now() - %s
           FOR UPDATE""", (older_than,)).fetchall()]
    if not ids:
        conn.commit()
        return 0, 0
    conn.execute("""UPDATE investigations SET status = 'failed', stop_reason = 'error', finished_at = now(),
                           error_message = 'the worker stopped during the investigation'
                    WHERE status = 'running' AND incident_id = ANY(%s)""", (ids,))
    given_up = conn.execute("""
        UPDATE incidents AS n SET status = 'incomplete', claimed_at = NULL
        WHERE n.incident_id = ANY(%s)
          AND (SELECT count(*) FROM investigations AS i WHERE i.incident_id = n.incident_id
               AND i.status = 'failed') >= %s
        RETURNING n.incident_id""", (ids, MAX_ABANDONED)).fetchall()
    requeued = conn.execute("""UPDATE incidents SET status = 'queued', claimed_at = NULL
                               WHERE incident_id = ANY(%s) AND status = 'investigating' RETURNING incident_id""",
                            (ids,)).fetchall()
    conn.commit()
    return len(requeued), len(given_up)
