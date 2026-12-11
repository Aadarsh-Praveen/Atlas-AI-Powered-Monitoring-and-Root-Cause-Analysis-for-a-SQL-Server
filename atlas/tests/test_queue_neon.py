"""Integration test: the queue's SQL (atlas/api/queue.py) against the REAL Atlas store on
the Neon branch `dev`, after migration 004.

The queue functions commit (that's their job), so this test can't roll back like
test_store_neon.py: it uses an alert rule name unique to this run and deletes its own
rows at the end, whatever happens.

    ATLAS_STORE_INTEGRATION=1 ATLAS_STORE_DEV_HOST_HINT=<part of the dev host> \
        atlas/.venv/bin/python -m pytest atlas/tests/test_queue_neon.py -v
"""

import os
import uuid
from datetime import timedelta

import pytest

from atlas.api import alerts, queue
from atlas.common.settings import SettingsError, load_settings

pytestmark = pytest.mark.integration


@pytest.fixture
def conn():
    if os.environ.get("ATLAS_STORE_INTEGRATION") != "1":
        pytest.skip("set ATLAS_STORE_INTEGRATION=1 to run against the Neon dev branch")
    settings = load_settings()
    try:
        url = settings.store_url()
    except SettingsError as error:
        pytest.skip(str(error))
    hint = os.environ.get("ATLAS_STORE_DEV_HOST_HINT", "")
    if not hint or hint not in (settings.store_host or ""):
        pytest.exit("ATLAS_STORE_DEV_HOST_HINT must be set to part of the dev branch's host name, "
                    f"and ATLAS_STORE_HOST must contain it (now: {settings.store_host}).", returncode=2)
    import psycopg
    with psycopg.connect(url, connect_timeout=15) as connection:
        yield connection


@pytest.fixture
def rule(conn):
    name = f"test-queue-{uuid.uuid4().hex[:12]}"
    yield name
    conn.rollback()
    conn.execute("DELETE FROM incident_alerts WHERE alert_rule = %s", (name,))
    conn.execute("""DELETE FROM investigations WHERE incident_id IN
                    (SELECT incident_id FROM incidents WHERE alert_rule = %s)""", (name,))
    conn.execute("DELETE FROM incidents WHERE alert_rule = %s", (name,))
    conn.commit()


def alert(rule, condition="Fired", alert_id=None):
    return alerts.parse({"schemaId": "azureMonitorCommonAlertSchema", "data": {"essentials": {
        "alertId": alert_id or f"{rule}-{uuid.uuid4().hex[:8]}", "alertRule": rule, "severity": "Sev2",
        "monitorCondition": condition, "firedDateTime": "2026-12-04T14:25:00Z", "description": "test"}}})


def status(conn, incident_id):
    return conn.execute("SELECT status, alert_count, resolved_at IS NOT NULL FROM incidents WHERE incident_id = %s",
                        (incident_id,)).fetchone()


def test_receive_queue_attach_duplicate_resolve(conn, rule):
    first = alert(rule, alert_id=f"{rule}-1")
    action, incident = queue.receive(conn, first, "local", wakes=True)
    assert action == "queued" and status(conn, incident) == ("queued", 1, False)

    assert queue.receive(conn, first, "local", wakes=True) == ("duplicate", incident)      # a retry
    assert queue.receive(conn, alert(rule), "local", wakes=True) == ("attached", incident)  # a repeat firing
    assert status(conn, incident) == ("queued", 2, False)

    resolved = alert(rule, "Resolved", alert_id=f"{rule}-1")    # same alertId, other condition: not a duplicate
    assert queue.receive(conn, resolved, "local", wakes=True) == ("resolved", incident)
    assert status(conn, incident)[2] is True
    assert queue.receive(conn, resolved, "local", wakes=True)[0] == "duplicate"

    kept = conn.execute("SELECT action FROM incident_alerts WHERE alert_rule = %s ORDER BY alert_row_id",
                        (rule,)).fetchall()
    assert [k[0] for k in kept] == ["queued", "attached", "resolved"]   # duplicates aren't stored twice


def test_an_email_only_alert_is_kept_but_never_queued(conn, rule):
    assert queue.receive(conn, alert(rule), "local", wakes=False) == ("ignored", None)
    assert conn.execute("SELECT count(*) FROM incidents WHERE alert_rule = %s", (rule,)).fetchone()[0] == 0


def test_the_database_allows_one_open_incident_per_rule(conn, rule):
    import psycopg
    queue.receive(conn, alert(rule), "local", wakes=True)
    with pytest.raises(psycopg.errors.UniqueViolation):
        conn.execute("""INSERT INTO incidents (environment, source, symptom, alert_payload, window_start, window_end,
                                               status, alert_rule)
                        VALUES ('local', 'alert', 'x', '{}', now() - interval '1 hour', now(), 'queued', %s)""",
                     (rule,))
    conn.rollback()


def test_claim_then_requeue_when_abandoned(conn, rule):
    others = conn.execute("SELECT count(*) FROM incidents WHERE status = 'queued'").fetchone()[0]
    if others:
        pytest.skip(f"{others} other queued incident(s) on dev: claim_next would take those first")
    _, incident = queue.receive(conn, alert(rule), "local", wakes=True)

    claimed = queue.claim_next(conn)
    assert claimed["incident_id"] == incident and claimed["alert_payload"]["data"]["essentials"]["alertRule"] == rule
    assert status(conn, incident)[0] == "investigating"
    assert queue.claim_next(conn) is None                            # nothing else queued

    assert queue.requeue_stale(conn, timedelta(hours=1)) == (0, 0)   # claimed just now: not stale
    conn.execute("UPDATE incidents SET claimed_at = now() - interval '2 hours' WHERE incident_id = %s", (incident,))
    conn.commit()
    assert queue.requeue_stale(conn, timedelta(hours=1)) == (1, 0)
    assert status(conn, incident)[0] == "queued"


def abandon(conn, incident):
    """What a run killed by the job's timeout leaves: a running investigation, an old claim."""
    conn.execute("""INSERT INTO investigations (incident_id, model_provider, model_deployment, model_id,
                                               prompt_version, max_tool_calls, max_tokens, max_cost_usd)
                    VALUES (%s, 'test', 'test', 'claude-sonnet-5-5', 'test', 1, 1, 1)""", (incident,))
    conn.execute("""UPDATE incidents SET status = 'investigating', claimed_at = now() - interval '2 hours'
                    WHERE incident_id = %s""", (incident,))
    conn.commit()


def test_an_incident_stopped_twice_is_given_up(conn, rule):
    stale = conn.execute("""SELECT count(*) FROM incidents WHERE status = 'investigating'
                            AND claimed_at < now() - interval '1 hour'""").fetchone()[0]
    if stale:
        pytest.skip(f"{stale} other stale incident(s) on dev would be counted too")
    _, incident = queue.receive(conn, alert(rule), "local", wakes=True)
    abandon(conn, incident)
    assert queue.requeue_stale(conn, timedelta(hours=1)) == (1, 0)       # first time: back in the queue
    abandon(conn, incident)
    assert queue.requeue_stale(conn, timedelta(hours=1)) == (0, 1)       # second: given up
    assert status(conn, incident)[0] == "incomplete"
    failed = conn.execute("SELECT count(*) FROM investigations WHERE incident_id = %s AND status = 'failed'",
                          (incident,)).fetchone()[0]
    assert failed == 2
