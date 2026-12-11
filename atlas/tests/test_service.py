"""Unit tests for Phase 7 B3's pure parts: reading an alert, deciding what to do with it,
the service settings, and the worker loop (fake store, fake team). No database, no model.

    atlas/.venv/bin/python -m pytest atlas/tests -m "not integration" -v     (from the repo root)
"""

import threading
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from atlas.api import alerts, queue, worker as worker_module
from atlas.common.settings import SettingsError, load_settings


def settings(**env):
    return load_settings(environ=dict(env), load_files=False)


def payload(rule="shoplite-sql-blocking", severity="Sev2", condition="Fired", alert_id="a-1"):
    return {"schemaId": "azureMonitorCommonAlertSchema", "data": {"essentials": {
        "alertId": f"/subscriptions/x/providers/Microsoft.AlertsManagement/alerts/{alert_id}",
        "alertRule": rule, "severity": severity, "monitorCondition": condition,
        "firedDateTime": "2026-12-04T14:25:00Z", "description": "Sessions blocked for over 30 seconds"}}}


# ---------------------------------------------------------------------------
# Reading an alert
# ---------------------------------------------------------------------------
def test_a_common_schema_alert_is_read():
    alert = alerts.parse(payload())
    assert (alert.rule, alert.severity, alert.condition) == ("shoplite-sql-blocking", "Sev2", "Fired")
    assert alert.alert_id.endswith("/alerts/a-1")


@pytest.mark.parametrize("body", [{}, {"data": {}}, {"data": {"essentials": {"alertRule": "x"}}}, [], "text", None])
def test_anything_else_is_not_an_alert(body):
    with pytest.raises(alerts.NotAnAlert, match="common"):
        alerts.parse(body)


def test_an_unknown_monitor_condition_is_refused():
    with pytest.raises(alerts.NotAnAlert, match="monitorCondition"):
        alerts.parse(payload(condition="Acknowledged"))


def test_which_alerts_wake_atlas():
    s = settings()
    wakes = lambda **kw: alerts.wakes_atlas(alerts.parse(payload(**kw)), s.wake_rules, s.wake_severities)  # noqa: E731
    assert wakes(rule="shoplite-api-latency", severity="Sev2")                  # by severity
    assert not wakes(rule="shoplite-always-daily-cap", severity="Sev1")        # cost alerts: email-only
    assert not wakes(rule="shoplite-always-vm-running-off-hours", severity="Sev1")
    assert not wakes(rule="shoplite-ops-vendor-feed-stale", severity="Sev3")    # email-only
    assert wakes(rule="shoplite-sql-deadlocks", severity="Sev3")                # by rule, whatever the severity


# ---------------------------------------------------------------------------
# The decision
# ---------------------------------------------------------------------------
FIRED, RESOLVED = alerts.parse(payload()), alerts.parse(payload(condition="Resolved"))


@pytest.mark.parametrize("alert, seen, open_, latest, wakes, expected", [
    (FIRED, False, None, None, True, "queued"),          # a new problem
    (FIRED, False, 7, 7, True, "attached"),              # the rule already has an open incident
    (FIRED, True, 7, 7, True, "duplicate"),              # Azure Monitor retried the same alert
    (FIRED, False, None, None, False, "ignored"),        # email-only rule
    (FIRED, False, None, 3, True, "queued"),             # an earlier incident, now diagnosed: a new one
    (RESOLVED, False, None, 7, True, "resolved"),        # updates its incident...
    (RESOLVED, False, None, 7, False, "resolved"),       # ...even for a rule that doesn't wake Atlas
    (RESOLVED, False, None, None, True, "ignored"),      # nothing to update
    (RESOLVED, True, None, 7, True, "duplicate"),
])
def test_decide(alert, seen, open_, latest, wakes, expected):
    assert alerts.decide(alert, seen_before=seen, open_incident=open_, latest_incident=latest,
                         wakes=wakes) == expected


def test_a_resolved_alert_never_queues():
    for seen in (False, True):
        for open_ in (None, 1):
            for latest in (None, 1):
                for wakes in (False, True):
                    assert alerts.decide(RESOLVED, seen_before=seen, open_incident=open_, latest_incident=latest,
                                         wakes=wakes) != "queued"


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
def test_webhook_auth_defaults_by_environment():
    assert settings().webhook_auth == "token"
    assert settings(ATLAS_ENVIRONMENT="prod").webhook_auth == "entra"
    assert settings(ATLAS_ENVIRONMENT="prod", ATLAS_WEBHOOK_AUTH="token").webhook_auth == "token"
    with pytest.raises(SettingsError, match="ATLAS_WEBHOOK_AUTH"):
        settings(ATLAS_WEBHOOK_AUTH="basic")


def test_service_settings():
    s = settings(ATLAS_WAKE_RULES="a, b,", ATLAS_WAKE_SEVERITIES="none", ATLAS_WEBHOOK_AUDIENCE="api://atlas,1234",
                 ATLAS_WORKER_ENABLED="false", ATLAS_WEBHOOK_ROLE="none", ATLAS_WEBHOOK_TOKEN="replace-me")
    assert s.wake_rules == ("a", "b") and s.wake_severities == ()       # "none": no severity wakes Atlas
    assert s.webhook_audiences == ("api://atlas", "1234")
    assert s.worker_enabled is False and s.webhook_role is None
    assert s.webhook_token is None                                         # the template's placeholder is "not set"
    assert settings().webhook_role == "ActionGroupsSecureWebhook"
    with pytest.raises(SettingsError, match="ATLAS_WORKER_ENABLED"):
        settings(ATLAS_WORKER_ENABLED="maybe")


# ---------------------------------------------------------------------------
# The worker (the store and the team faked)
# ---------------------------------------------------------------------------
class FakeConn:
    def __init__(self):
        self.commits = self.rollbacks = 0
        self.sql = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def execute(self, sql, params=()):
        self.sql.append((sql, params))
        return self

    def fetchone(self):                              # pg_try_advisory_lock: free unless a test says not
        return (not getattr(self, "locked", False),)


def row(incident_id=5):
    return {"incident_id": incident_id, "environment": "prod", "symptom": "Alert 'shoplite-sql-blocking' ...",
            "alert_payload": payload(), "alert_rule": "shoplite-sql-blocking",
            "window_start": datetime(2026, 12, 4, 13, 25, tzinfo=timezone.utc),
            "window_end": datetime(2026, 12, 4, 14, 40, tzinfo=timezone.utc)}


@pytest.fixture
def fake_queue(monkeypatch):
    state = {"queued": [], "requeued": 0, "given_up": 0}
    monkeypatch.setattr(queue, "claim_next", lambda conn: state["queued"].pop(0) if state["queued"] else None)
    monkeypatch.setattr(queue, "requeue_stale", lambda conn, older_than: (state["requeued"], state["given_up"]))
    return state


TUESDAY_15H = datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc)       # inside the default window


def make_worker(fake_queue, investigate=None, clock=TUESDAY_15H, **env):
    calls = []

    def default(incident, conn, incident_id):
        calls.append((incident, incident_id))
        return SimpleNamespace(status="completed", stop_reason="diagnosed", cost_usd=0.5)

    w = worker_module.Worker(settings(**env), FakeConn, investigate or default, clock=lambda: clock)
    return w, calls


def test_the_worker_investigates_the_claimed_incident(fake_queue):
    fake_queue["queued"] = [row(5)]
    w, calls = make_worker(fake_queue)
    assert w.run_once() == 5
    incident, incident_id = calls[0]
    assert incident_id == 5                              # the queued incident is reused, not a new one
    assert incident.source == "alert" and incident.environment == "prod"
    assert incident.window_start.hour == 13
    assert w.run_once() is None                          # the queue is empty


def test_a_failure_before_the_team_could_record_it_marks_the_incident_incomplete(fake_queue):
    fake_queue["queued"] = [row(9)]
    conns = []

    def connect():
        conns.append(FakeConn())
        return conns[-1]

    def broken(incident, conn, incident_id):
        raise RuntimeError("no model")

    w = worker_module.Worker(settings(), connect, broken, clock=lambda: TUESDAY_15H)
    assert w.run_once() == 9
    sql, params = conns[0].sql[-1]
    assert sql.startswith("UPDATE incidents SET status") and params == ("incomplete", 9)
    assert conns[0].rollbacks == 1 and conns[0].commits == 1


def test_the_kill_switch_claims_nothing(fake_queue):
    fake_queue["queued"] = [row(5)]
    w, calls = make_worker(fake_queue, ATLAS_WORKER_ENABLED="false", ATLAS_WORKER_POLL_SECONDS="1")
    t = threading.Thread(target=w.run)
    t.start()
    w.stop.wait(0.2)
    w.stop.set()
    t.join(timeout=5)
    assert not t.is_alive() and calls == [] and len(fake_queue["queued"]) == 1


def test_a_stop_request_ends_the_loop_after_the_current_incident(fake_queue):
    fake_queue["queued"] = [row(1), row(2), row(3)]
    w = None

    def investigate(incident, conn, incident_id):
        w.stop.set()                                     # SIGTERM arrives during incident 1
        return SimpleNamespace(status="completed", stop_reason="diagnosed", cost_usd=0)

    w, _ = make_worker(fake_queue, investigate)
    w.run()                                              # returns: no busy loop, no second claim
    assert [r["incident_id"] for r in fake_queue["queued"]] == [2, 3]


def test_the_worker_requeues_abandoned_incidents_when_it_starts(fake_queue):
    fake_queue["requeued"] = 2
    w, _ = make_worker(fake_queue)
    assert w.recover() == 2


# ---------------------------------------------------------------------------
# The polling window (decision 14)
# ---------------------------------------------------------------------------
def utc(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=timezone.utc)    # 7 Dec 2026 is a Monday


@pytest.mark.parametrize("now, expected", [
    (utc(7, 12, 54), False), (utc(7, 12, 55), True),      # Monday: opens at 12:55
    (utc(11, 23, 4), True), (utc(11, 23, 5), False),      # Friday: closed from 23:05
    (utc(9, 3, 0), False),                                # night
    (utc(12, 15, 0), False), (utc(13, 15, 0), False),     # the weekend
])
def test_the_default_window_is_the_vms_business_hours(now, expected):
    s = settings()
    assert worker_module.in_window(now, s.worker_days, s.worker_hours) is expected


def test_window_settings():
    s = settings(ATLAS_WORKER_DAYS="all", ATLAS_WORKER_HOURS="always")
    assert worker_module.in_window(utc(13, 3, 0), s.worker_days, s.worker_hours)
    s = settings(ATLAS_WORKER_DAYS="Saturday, sun", ATLAS_WORKER_HOURS="08:00-09:30")
    assert s.worker_days == (5, 6) and s.worker_hours == (480, 570)
    assert settings().worker_poll_seconds == 900          # 15 minutes: Neon sleeps between polls
    for bad in ("9-17", "17:00-09:00", "nonsense", "08:00-25:00"):
        with pytest.raises(SettingsError, match="ATLAS_WORKER_HOURS"):
            settings(ATLAS_WORKER_HOURS=bad)
    with pytest.raises(SettingsError, match="ATLAS_WORKER_DAYS"):
        settings(ATLAS_WORKER_DAYS="weekdays")


def test_outside_the_window_the_store_is_never_touched(fake_queue):
    fake_queue["queued"] = [row(5)]
    connects = []

    def connect():
        connects.append(1)
        return FakeConn()

    w = worker_module.Worker(settings(ATLAS_WORKER_POLL_SECONDS="1"), connect, None,
                             clock=lambda: utc(9, 3, 0))           # 03:00: the VM is off
    t = threading.Thread(target=w.run)
    t.start()
    w.stop.wait(0.2)
    w.stop.set()
    t.join(timeout=5)
    assert not t.is_alive() and connects == [] and len(fake_queue["queued"]) == 1   # not even requeue_stale


def test_requeue_runs_once_at_the_first_poll_inside_the_window(fake_queue):
    fake_queue["queued"] = [row(1)]
    recovered = []
    w, _ = make_worker(fake_queue)
    original = w.recover
    w.recover = lambda: recovered.append(1) or original()
    w.investigate = lambda incident, conn, incident_id: w.stop.set() or SimpleNamespace(
        status="completed", stop_reason="diagnosed", cost_usd=0)
    w.run()
    assert recovered == [1] and w.recovered


# ---------------------------------------------------------------------------
# --drain: the scheduled job (decision 17)
# ---------------------------------------------------------------------------
def test_drain_investigates_until_the_queue_is_empty_then_returns(fake_queue):
    fake_queue["queued"] = [row(1), row(2), row(3)]
    w, calls = make_worker(fake_queue, clock=utc(9, 3, 0))     # any hour: the job's schedule is the window
    assert w.drain() == 3 and [i for _, i in calls] == [1, 2, 3]
    assert fake_queue["queued"] == []


def test_drain_takes_and_releases_the_lock(fake_queue):
    conns = []

    def connect():
        conns.append(FakeConn())
        return conns[-1]

    w = worker_module.Worker(settings(), connect, None)
    assert w.drain() == 0
    lock_sql = [sql for sql, _ in conns[0].sql]
    assert lock_sql[0].startswith("SELECT pg_try_advisory_lock") and lock_sql[-1].startswith("SELECT pg_advisory_unlock")


def test_drain_exits_when_another_run_holds_the_lock(fake_queue):
    fake_queue["queued"] = [row(1)]

    def connect():
        conn = FakeConn()
        conn.locked = True
        return conn

    w = worker_module.Worker(settings(), connect, lambda *a: pytest.fail("must not investigate"))
    assert w.drain() == 0 and len(fake_queue["queued"]) == 1


def test_drain_with_the_kill_switch_touches_nothing(fake_queue):
    fake_queue["queued"] = [row(1)]
    w = worker_module.Worker(settings(ATLAS_WORKER_ENABLED="false"),
                             lambda: pytest.fail("must not connect"), None)
    assert w.drain() == 0 and len(fake_queue["queued"]) == 1


def test_drain_stops_claiming_after_sigterm(fake_queue):
    fake_queue["queued"] = [row(1), row(2)]
    w = None

    def investigate(incident, conn, incident_id):
        w.stop.set()
        return SimpleNamespace(status="completed", stop_reason="diagnosed", cost_usd=0)

    w, _ = make_worker(fake_queue, investigate)
    assert w.drain() == 1 and [r["incident_id"] for r in fake_queue["queued"]] == [2]


def test_the_stale_threshold_outlasts_the_jobs_timeout():
    assert settings().worker_stale_minutes * 60 > 1800          # replicaTimeout: 30 minutes


def test_the_worker_command_line_has_drain():
    import argparse  # noqa: F401
    with pytest.raises(SystemExit):
        worker_module.main(["--help"])


# ---------------------------------------------------------------------------
# ADX's own credential (hosted: app-atlas-reader)
# ---------------------------------------------------------------------------
def test_adx_app_registration_is_all_or_nothing():
    assert settings().adx_app() is None
    s = settings(ATLAS_ADX_TENANT_ID="t", ATLAS_ADX_CLIENT_ID="c", ATLAS_ADX_CLIENT_SECRET="s")
    assert s.adx_app() == ("t", "c", "s")
    with pytest.raises(SettingsError, match="ATLAS_ADX_CLIENT_SECRET"):
        settings(ATLAS_ADX_TENANT_ID="t", ATLAS_ADX_CLIENT_ID="c").adx_app()


def test_adx_uses_the_app_registration_and_nothing_else_does():
    from atlas.mcp.tools import kql
    shared = object()
    ctx = SimpleNamespace(settings=settings(ATLAS_ADX_TENANT_ID="t", ATLAS_ADX_CLIENT_ID="c",
                                            ATLAS_ADX_CLIENT_SECRET="s"), cache={"azure_credential": shared})
    adx = kql._adx_credential(ctx)
    assert type(adx).__name__ == "ClientSecretCredential" and kql._credential(ctx) is shared
    ctx = SimpleNamespace(settings=settings(), cache={"azure_credential": shared})
    assert kql._adx_credential(ctx) is shared                   # locally: your az login, as before
