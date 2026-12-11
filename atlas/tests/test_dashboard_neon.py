"""Integration test: migration 005 and the dashboard's store functions against the REAL Atlas
store on the Neon branch `dev`: decisions, the incident list and detail, the overview, the manual
cap, and one chat turn through atlas-api's StoreBackend (a scripted model, no Foundry).

Its rows carry a symptom unique to the run and are deleted at the end, whatever happens.

    ATLAS_STORE_INTEGRATION=1 ATLAS_STORE_DEV_HOST_HINT=<part of the dev host> \
        atlas/.venv/bin/python -m pytest atlas/tests/test_dashboard_neon.py -v
"""

import os
import uuid
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from atlas.api import queue
from atlas.common.settings import SettingsError, load_settings
from atlas.common.store import dashboard, store

pytestmark = pytest.mark.integration


@pytest.fixture
def settings():
    if os.environ.get("ATLAS_STORE_INTEGRATION") != "1":
        pytest.skip("set ATLAS_STORE_INTEGRATION=1 to run against the Neon dev branch")
    s = load_settings()
    try:
        s.store_url()
    except SettingsError as error:
        pytest.skip(str(error))
    hint = os.environ.get("ATLAS_STORE_DEV_HOST_HINT", "")
    if not hint or hint not in (s.store_host or ""):
        pytest.exit("ATLAS_STORE_DEV_HOST_HINT must be set to part of the dev branch's host name, "
                    f"and ATLAS_STORE_HOST must contain it (now: {s.store_host}).", returncode=2)
    return replace(s, environment="local")


@pytest.fixture
def conn(settings):
    import psycopg
    with psycopg.connect(settings.store_url(), connect_timeout=15) as connection:
        yield connection


@pytest.fixture
def tag(conn):
    name = f"test-dashboard-{uuid.uuid4().hex[:10]}"
    yield name
    conn.rollback()
    mine = "SELECT incident_id FROM incidents WHERE symptom LIKE %s"
    like = (name + "%",)
    conn.execute(f"""DELETE FROM chat_turns WHERE conversation_id IN
                     (SELECT conversation_id FROM chat_conversations WHERE incident_id IN ({mine}))""", like)
    conn.execute(f"DELETE FROM chat_conversations WHERE incident_id IN ({mine})", like)
    conn.execute(f"DELETE FROM decisions WHERE incident_id IN ({mine})", like)
    for table in ("steps", "diagnoses"):
        conn.execute(f"""DELETE FROM {table} WHERE investigation_id IN
                         (SELECT investigation_id FROM investigations WHERE incident_id IN ({mine}))""", like)
    conn.execute(f"DELETE FROM investigations WHERE incident_id IN ({mine})", like)
    conn.execute("DELETE FROM incidents WHERE symptom LIKE %s", like)
    conn.commit()


def investigated(conn, tag) -> tuple[int, int]:
    """An incident with one completed team investigation: two steps and a diagnosis."""
    now = store.utc_now()
    incident = store.create_incident(conn, environment="local", source="symptom", symptom=f"{tag} checkout is slow",
                                     window_start=now - timedelta(minutes=30), window_end=now)
    investigation = store.start_investigation(conn, incident_id=incident, model_provider="fake",
                                              model_deployment="fake", model_id="claude-sonnet-5-5",
                                              prompt_version="test", max_tool_calls=80, max_tokens=600_000,
                                              max_cost_usd=Decimal("2.00"), mode="team")
    store.add_step(conn, investigation, store.Step(kind="model_turn", started_at=now, duration_ms=5, input={},
                                                   output_text="plan", agent="commander"))
    store.add_step(conn, investigation, store.Step(kind="tool_call", started_at=now, duration_ms=5, input={},
                                                   output_text='{"head": 67}', tool_name="blocking_chains",
                                                   tool_use_id="t1", agent="database_specialist"))
    store.save_diagnosis(conn, investigation, schema_version="1.1", complete=True,
                         diagnosis={"summary": "blocked", "root_cause": "an open transaction", "confidence": "high"})
    store.finish_investigation(conn, investigation, status="completed", stop_reason="diagnosed")
    store.set_incident_status(conn, incident, "diagnosed")
    conn.commit()
    return incident, investigation


def test_decisions_list_and_detail(conn, tag):
    import psycopg
    incident, investigation = investigated(conn, tag)
    dashboard.add_decision(conn, incident_id=incident, decision="approve_fix", decided_by="me",
                           investigation_id=investigation)
    dashboard.add_decision(conn, incident_id=incident, decision="applied", decided_by="me", note="committed 67")
    with pytest.raises(dashboard.DecisionError):
        dashboard.add_decision(conn, incident_id=incident, decision="reject_fix", decided_by="me")
    with pytest.raises(psycopg.errors.CheckViolation):           # the table itself refuses it too
        conn.execute("INSERT INTO decisions (incident_id, decided_by, decision) VALUES (%s, 'me', 'applied')",
                     (incident,))
    conn.rollback()

    row = next(r for r in dashboard.list_incidents(conn, 50) if r["incident_id"] == incident)
    assert (row["status"], row["latest_decision"], row["confidence"]) == ("completed", "applied", "high")
    assert row["incident_status"] == "diagnosed"                 # decisions don't change it (decision 4)
    assert any(r["incident_id"] == incident for r in dashboard.list_incidents(conn, 50, status="completed"))
    assert not any(r["incident_id"] == incident for r in dashboard.list_incidents(conn, 50, status="queued"))

    detail = dashboard.get_incident(conn, incident)
    assert [d["decision"] for d in detail["decisions"]] == ["applied", "approve_fix"]
    assert detail["investigations"][0]["investigation_id"] == investigation and detail["shown_status"] == "completed"

    numbers = dashboard.overview(conn, "local", store.utc_now() - timedelta(hours=1))
    assert numbers["investigations"] >= 1 and numbers["decisions"].get("applied", 0) >= 1


def test_the_manual_cap_per_day(conn, tag):
    now = store.utc_now()
    today = conn.execute("""SELECT count(*) FROM incidents WHERE environment = 'local' AND source = 'manual'
                            AND created_at >= date_trunc('day', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'""").fetchone()[0]
    for _ in range(2):
        queue.queue_manual(conn, environment="local", symptom=f"{tag} manual", window_start=now - timedelta(hours=1),
                           window_end=now, requested_by="me", per_day=today + 2)
    with pytest.raises(queue.ManualLimitReached):
        queue.queue_manual(conn, environment="local", symptom=f"{tag} manual", window_start=now - timedelta(hours=1),
                           window_end=now, requested_by="me", per_day=today + 2)
    rows = conn.execute("SELECT source, status, requested_by, alert_rule FROM incidents WHERE symptom = %s",
                        (f"{tag} manual",)).fetchall()
    assert rows == [("manual", "queued", "me", None)] * 2


def test_a_chat_turn_through_the_store(settings, conn, tag):
    from atlas.agents import assistant
    from atlas.agents.testing import FakeGateway, ScriptedModel, reply
    from atlas.api.app import ChatBody, ConversationSpent, StoreBackend
    incident, investigation = investigated(conn, tag)

    def submit(call_id):
        return reply("", [(call_id, assistant.SUBMIT, {"answer": "Session 67 blocked checkout.",
                                                      "citations": [{"kind": "step", "ref": f"{investigation}/2"}],
                                                      "unknowns": []})])

    backend = StoreBackend(replace(settings, chat_conversation_max_cost_usd=Decimal("0.50")))
    backend._model = ScriptedModel([reply("", [("t1", "read_step", {"investigation_id": investigation, "seq": 2})]),
                                    submit("s1")])
    backend._gateway = FakeGateway({})
    first = backend.chat(ChatBody(message="Who blocked checkout?", incident_id=incident), "me")
    assert first["turn"]["status"] == "answered" and first["turn"]["seq"] == 1
    conversation = dashboard.get_conversation(conn, first["conversation_id"])
    assert conversation["incident_id"] == incident and conversation["turns"][0]["answer"]["citations"][0]["ref"] \
        == f"{investigation}/2"
    assert conversation["spent_usd"] > 0

    # the conversation's budget nearly spent: what's left (< $0.02) can't pay for another answer
    conn.execute("UPDATE chat_conversations SET max_cost_usd = %s WHERE conversation_id = %s",
                 (conversation["spent_usd"] + Decimal("0.01"), first["conversation_id"]))
    conn.commit()
    with pytest.raises(ConversationSpent):
        backend.chat(ChatBody(message="And then?", conversation_id=first["conversation_id"]), "me")
    with pytest.raises(ValueError):
        backend.chat(ChatBody(message="x", conversation_id=first["conversation_id"], incident_id=incident + 1), "me")
