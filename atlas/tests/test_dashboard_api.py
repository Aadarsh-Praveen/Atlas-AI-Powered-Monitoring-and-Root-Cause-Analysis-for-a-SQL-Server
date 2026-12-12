"""Unit tests for atlas-api's dashboard endpoints (Phase 8, B1): the read endpoints' checks, the
write token and the signed-in person, decisions, "Investigate now" (window, daily cap), and the
chat's status codes. A fake store; no Postgres, no model.

    .venv/bin/python -m pytest atlas/tests/test_dashboard_api.py -v     (from the repo root)
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from atlas.api import app as app_module  # noqa: E402
from atlas.api.queue import ManualLimitReached  # noqa: E402
from atlas.common.settings import load_settings  # noqa: E402
from atlas.common.store.dashboard import DecisionError  # noqa: E402

READ, WRITE, WEBHOOK = "read-token-0123456789", "write-token-0123456789", "webhook-token-0123456789"
NOW = datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc)
ME = {"Authorization": f"Bearer {WRITE}", "X-Atlas-User": "aadarsh@example.com"}
READER = {"Authorization": f"Bearer {READ}"}


class FakeBackend:
    def __init__(self):
        self.calls = []
        self.fail = None

    def _record(self, name, *args):
        self.calls.append((name, *args))
        if self.fail:
            raise self.fail

    def incidents(self, limit, status=None, since=None, until=None):
        self._record("incidents", limit, status, since, until)
        return []

    def incident(self, incident_id):
        return {"incident_id": 1, "investigations": [], "decisions": [], "alerts": []} if incident_id == 1 else None

    def overview(self, since):
        self._record("overview", since)
        return {"since": since}

    def conversation(self, conversation_id):
        return {"conversation_id": 5, "environment": "local", "turns": []} if conversation_id == 5 else None

    def decide(self, incident_id, body, user):
        self._record("decide", incident_id, body.decision, body.note, user)
        return {"decision_id": 1, "decision": body.decision, "decided_by": user}

    def queue_manual(self, symptom, since, until, user, routine=False):
        self._record("queue_manual", symptom, since, until, user)
        self.routine = routine                          # the budget profile asked for (default: full)
        return 42

    def chat(self, body, user):
        self._record("chat", body.message, body.conversation_id, body.incident_id, user)
        return {"conversation_id": 5, "turn": {"seq": 1, "status": "answered"}}


def client(**env):
    s = load_settings(environ={"ATLAS_READ_TOKEN": READ, "ATLAS_WRITE_TOKEN": WRITE,
                               "ATLAS_WEBHOOK_TOKEN": WEBHOOK, **env}, load_files=False)
    backend = FakeBackend()
    return TestClient(app_module.create_app(s, backend, clock=lambda: NOW)), backend


# ---------------------------------------------------------------------------
# Who may do what
# ---------------------------------------------------------------------------
WRITES = [("post", "/incidents/1/decisions", {"decision": "approve_fix"}),
          ("post", "/investigate", {"symptom": "checkout is slow"}),
          ("post", "/chat", {"message": "why?"})]


@pytest.mark.parametrize("method, path, body", WRITES)
def test_writes_need_the_write_token_and_a_person(method, path, body):
    c, backend = client()
    call = getattr(c, method)
    assert call(path, json=body).status_code == 401
    assert call(path, json=body, headers={**READER, "X-Atlas-User": "me"}).status_code == 401   # read token: no
    assert call(path, json=body, headers={"Authorization": f"Bearer {WRITE}"}).status_code == 401  # no person
    assert call(path, json=body, headers={**ME, "X-Atlas-User": "x" * 201}).status_code == 401
    assert backend.calls == []
    assert call(path, json=body, headers=ME).status_code in (200, 201, 202)


@pytest.mark.parametrize("path", ["/incidents", "/incidents/1", "/overview", "/chat/5"])
def test_the_write_token_doesnt_open_reads(path):
    c, _ = client()
    assert c.get(path, headers=ME).status_code == 401
    assert c.get(path, headers=READER).status_code == 200


def test_writes_are_off_without_a_write_token():
    c, _ = client(ATLAS_WRITE_TOKEN="replace-me")
    assert c.post("/chat", json={"message": "hi"}, headers=ME).status_code == 503


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------
def test_incident_filters():
    c, backend = client()
    r = c.get("/incidents?status=unreviewed&since=2026-12-01T00:00:00Z&limit=10", headers=READER)
    assert r.status_code == 200
    _, limit, status, since, until = backend.calls[-1]
    assert (limit, status, since, until) == (10, "unreviewed", datetime(2026, 12, 1, tzinfo=timezone.utc), None)
    assert c.get("/incidents?status=closed", headers=READER).status_code == 400
    assert c.get("/incidents?since=2026-12-01", headers=READER).status_code == 400          # no time zone
    assert c.get("/incidents?since=yesterday", headers=READER).status_code == 400


def test_incident_detail_and_overview():
    c, backend = client()
    assert c.get("/incidents/1", headers=READER).json()["decisions"] == []
    assert c.get("/incidents/2", headers=READER).status_code == 404
    assert c.get("/overview?days=7", headers=READER).status_code == 200
    assert backend.calls[-1] == ("overview", NOW - timedelta(days=7))
    for bad in ("0", "366", "week"):
        assert c.get(f"/overview?days={bad}", headers=READER).status_code == 400


def test_a_conversation_is_read_with_the_read_token():
    c, _ = client()
    assert c.get("/chat/5", headers=READER).json()["conversation_id"] == 5
    assert c.get("/chat/6", headers=READER).status_code == 404


# ---------------------------------------------------------------------------
# Decisions
# ---------------------------------------------------------------------------
def test_a_decision_records_the_signed_in_person():
    c, backend = client()
    r = c.post("/incidents/1/decisions", json={"decision": "reject_fix", "note": "wrong index"}, headers=ME)
    assert r.status_code == 201 and r.json()["decided_by"] == "aadarsh@example.com"
    assert backend.calls[-1] == ("decide", 1, "reject_fix", "wrong index", "aadarsh@example.com")


def test_decision_errors():
    c, backend = client()
    backend.fail = DecisionError("a rejection needs a reason")
    assert c.post("/incidents/1/decisions", json={"decision": "reject_fix"}, headers=ME).status_code == 400
    backend.fail = LookupError("no incident 9")
    assert c.post("/incidents/9/decisions", json={"decision": "approve_fix"}, headers=ME).status_code == 404
    assert c.post("/incidents/1/decisions", json={"note": "no decision"}, headers=ME).status_code == 422


# ---------------------------------------------------------------------------
# "Investigate now"
# ---------------------------------------------------------------------------
def test_investigate_now_queues_the_last_hour_and_says_it_waits_for_the_job():
    c, backend = client()
    r = c.post("/investigate", json={"symptom": "  checkout is slow  "}, headers=ME)
    assert r.status_code == 202
    assert backend.calls[-1] == ("queue_manual", "checkout is slow", NOW - timedelta(minutes=60), NOW,
                                 "aadarsh@example.com")
    assert "incident 42" in r.json()["message"] and "next weekday job run" in r.json()["message"]


@pytest.mark.parametrize("body, status", [
    ({"symptom": "slow", "minutes": 30}, 202),
    ({"symptom": "slow", "since": "2026-12-10T13:00:00Z", "until": "2026-12-10T14:00:00Z"}, 202),
    ({"symptom": "slow", "minutes": 4}, 422),                                                 # under 5 minutes
    ({"symptom": "slow", "minutes": 30, "since": "2026-12-10T13:00:00Z"}, 400),               # both
    ({"symptom": "slow", "since": "2026-12-10T13:00:00Z"}, 400),                              # since only
    ({"symptom": "slow", "since": "2026-12-10T14:00:00Z", "until": "2026-12-10T13:00:00Z"}, 400),
    ({"symptom": "slow", "since": "2026-12-10T15:00:00Z", "until": "2026-12-10T17:00:00Z"}, 400),  # future
    ({"symptom": "slow", "since": "2026-12-08T13:00:00Z", "until": "2026-12-10T14:00:00Z"}, 400),  # > 24 h
    ({"symptom": "slow", "since": "2026-12-10T13:00:00", "until": "2026-12-10T14:00:00"}, 400),    # no zone
    ({"symptom": "x"}, 422),
])
def test_investigate_now_windows(body, status):
    c, _ = client()
    assert c.post("/investigate", json=body, headers=ME).status_code == status


def test_the_daily_cap_answers_429():
    c, backend = client()
    backend.fail = ManualLimitReached("5 manual investigations already today (UTC); the limit is 5")
    r = c.post("/investigate", json={"symptom": "checkout is slow"}, headers=ME)
    assert r.status_code == 429 and "the limit is 5" in r.json()["detail"]


# ---------------------------------------------------------------------------
# The chat's status codes
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("error, status", [
    (LookupError("no conversation 9"), 404),
    (ValueError("conversation 5 isn't about incident 2"), 400),
    (app_module.ConversationSpent("this conversation has spent its $0.50; start a new one"), 409),
])
def test_chat_errors(error, status):
    c, backend = client()
    backend.fail = error
    r = c.post("/chat", json={"message": "why?", "conversation_id": 9}, headers=ME)
    assert r.status_code == status and str(error) in r.json()["detail"]


def test_chat_passes_the_person_and_the_conversation():
    c, backend = client()
    r = c.post("/chat", json={"message": "why was the fix risky?", "incident_id": 1}, headers=ME)
    assert r.status_code == 200 and r.json()["turn"]["status"] == "answered"
    assert backend.calls[-1] == ("chat", "why was the fix risky?", None, 1, "aadarsh@example.com")


def test_chat_settings_defaults_fit_under_vercels_limit():
    s = load_settings(environ={}, load_files=False)
    assert s.chat_timeout_seconds == 90 and s.chat_timeout_seconds < 110 < 300    # the dashboard waits 110 s
    assert (s.chat_message_max_cost_usd, s.chat_conversation_max_cost_usd) == (Decimal("0.10"), Decimal("0.50"))
    assert s.manual_per_day == 5 and s.chat_max_rounds == 4
