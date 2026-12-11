"""Integration test: the store functions against the REAL Atlas store, on the
Neon branch `dev`, inside one transaction that's rolled back (nothing stays).

Runs only when you ask for it, with ATLAS_STORE_INTEGRATION=1, after
`python -m atlas.common.store.migrate` has created the tables on dev:

    ATLAS_STORE_INTEGRATION=1 atlas/.venv/bin/python -m pytest atlas/tests/test_store_neon.py -v

Refuses a host that doesn't look like a Neon dev branch, so it can't touch
the `production` branch by mistake: set ATLAS_STORE_DEV_HOST_HINT to a piece of
your dev branch's host name (Neon names each branch's endpoint differently).
"""

import os
from datetime import timedelta
from decimal import Decimal

import pytest

from atlas.common.settings import SettingsError, load_settings
from atlas.common.store import store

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
        connection.rollback()              # nothing from this test stays


def test_an_investigation_round_trip(conn):
    now = store.utc_now()
    incident = store.create_incident(conn, environment="local", source="symptom", symptom="test: checkout is slow",
                                     window_start=now - timedelta(minutes=30), window_end=now)
    investigation = store.start_investigation(conn, incident_id=incident, model_provider="fake",
                                              model_deployment="fake", model_id="claude-sonnet-5-5",
                                              prompt_version="test", max_tool_calls=40, max_tokens=300_000,
                                              max_cost_usd=Decimal("1.00"))
    store.add_step(conn, investigation, store.Step(kind="model_turn", started_at=now, duration_ms=900,
                                                   input={"turn": 1}, output_text="I'll look at blocking.",
                                                   input_tokens=1200, output_tokens=40, cost_usd=Decimal("0.0028")))
    assert store.add_step(conn, investigation, store.Step(kind="tool_call", started_at=now, duration_ms=15,
                                                          input={}, output_text="z" * 25_000,
                                                          tool_name="blocking_chains", tool_use_id="toolu_1")) == 2
    store.save_diagnosis(conn, investigation, schema_version="test", complete=True,
                         diagnosis={"summary": "test", "root_cause": "test", "confidence": "low"})
    store.finish_investigation(conn, investigation, status="completed", stop_reason="diagnosed")

    steps = store.get_steps(conn, investigation)
    assert [s["seq"] for s in steps] == [1, 2] and steps[1]["output_truncated"] is True
    listed = next(i for i in store.list_investigations(conn) if i["investigation_id"] == investigation)
    assert (listed["status"], listed["tool_calls"], listed["cost_usd"]) == ("completed", 1, Decimal("0.0028"))
