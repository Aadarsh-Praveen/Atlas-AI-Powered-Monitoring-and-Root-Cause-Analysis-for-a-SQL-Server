"""Prompt caching and the routine-check budget profile (2026-12-12).

Caching: every request marks the last tool, the system prompt and the latest message with
cache_control (1 hour for the commander, which waits on specialists; 5 minutes for the others), and
a turn's cached tokens are recorded and priced from the existing table.
The routine profile: $0.50 and 30 calls, $0.12 and 6 calls per specialist question, auditor $0.10,
scribe $0.05, at most 2 specialist questions; chosen ONLY by an explicit flag, stored on the incident
and the investigation. No Foundry, no database, no .env.

    .venv/bin/python -m pytest atlas/tests -m "not integration" -q      (from the repo root)
"""

import copy
from decimal import Decimal
from types import SimpleNamespace

import pytest

from atlas import cli
from atlas.agents import investigator as inv
from atlas.agents import team
from atlas.agents.model import AnthropicFoundryClient, with_cache_markers
from atlas.agents.testing import FakeGateway, ScriptedModel, reply
from atlas.api import worker as worker_module
from atlas.common.store.cost import Usage, cost_usd
from atlas.tests.test_dashboard_api import ME, client
from atlas.tests.test_team import INCIDENT, REVIEWED, TOOLS, ask, diagnosis, findings, settings
from atlas.tests.test_team_b2 import RecordingConn

FIVE_MINUTES, ONE_HOUR = {"type": "ephemeral"}, {"type": "ephemeral", "ttl": "1h"}


# ---------------------------------------------------------------------------
# Prompt caching: where the markers go
# ---------------------------------------------------------------------------
def test_the_markers_go_on_the_last_tool_the_system_and_the_latest_message():
    tools = [{"name": "a", "input_schema": {}}, {"name": "b", "input_schema": {}}]
    messages = [{"role": "user", "content": "Investigate."},
                {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "a", "input": {}}]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "x"},
                                             {"type": "text", "text": "Budget nearly spent."}]}]
    before = copy.deepcopy((tools, messages))
    system, sent, marked = with_cache_markers("You are Atlas.", messages, tools, "5m")
    assert system == [{"type": "text", "text": "You are Atlas.", "cache_control": FIVE_MINUTES}]
    assert "cache_control" not in marked[0] and marked[1]["cache_control"] == FIVE_MINUTES
    assert "cache_control" not in sent[2]["content"][0] and sent[2]["content"][1]["cache_control"] == FIVE_MINUTES
    assert sent[:2] == messages[:2]                                       # only the latest message is marked
    assert (tools, messages) == before                                    # the engine's own copies untouched
    breakpoints = str((system, sent, marked)).count("cache_control")
    assert breakpoints == 3                                               # within the API's 4


def test_a_string_message_becomes_a_marked_block_and_one_hour_is_asked_for_by_name():
    system, sent, _ = with_cache_markers("s", [{"role": "user", "content": "Investigate."}],
                                         [{"name": "a", "input_schema": {}}], "1h")
    assert sent[0]["content"] == [{"type": "text", "text": "Investigate.", "cache_control": ONE_HOUR}]
    assert system[0]["cache_control"] == ONE_HOUR
    assert with_cache_markers("s", [], [], None) == ("s", [], [])          # None: no caching at all


def test_the_foundry_client_sends_the_markers():
    sent = {}
    message = SimpleNamespace(content=[SimpleNamespace(type="text", text="ok")], stop_reason="end_turn",
                              model="claude-sonnet-5-5",
                              usage=SimpleNamespace(input_tokens=10, output_tokens=2, cache_creation_input_tokens=900,
                                                    cache_read_input_tokens=0))
    sdk = SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: sent.update(kw) or message))
    client_ = AnthropicFoundryClient(settings(ATLAS_FOUNDRY_RESOURCE="foundry-ai-atlas"), sdk_client=sdk)
    out = client_.create(system="s", messages=[{"role": "user", "content": "hi"}],
                         tools=[{"name": "a", "input_schema": {}}], max_tokens=10, cache_ttl="1h")
    assert sent["system"][0]["cache_control"] == ONE_HOUR and sent["tools"][-1]["cache_control"] == ONE_HOUR
    assert sent["messages"][-1]["content"][-1]["cache_control"] == ONE_HOUR and "tool_choice" not in sent
    assert out.usage.cache_creation_input_tokens == 900


def test_each_agent_asks_for_its_own_cache_lifetime():
    model = ScriptedModel([
        ask("toolu_c1", "database_specialist"),
        reply("", [("toolu_d1", "blocking_chains", {})]),
        reply("", [("toolu_d2", team.SUBMIT_FINDINGS, findings("#1"))]),
        reply("", [("toolu_c2", inv.SUBMIT, diagnosis("#1"))]),
    ] + REVIEWED)
    team.investigate_team(INCIDENT, settings(), model, FakeGateway(TOOLS))
    assert [r["cache_ttl"] for r in model.requests] == ["1h", "5m", "5m", "1h", "5m", "5m"]
    single = ScriptedModel([reply("", [("toolu_f", inv.SUBMIT, diagnosis("toolu_1"))])])
    inv.investigate(INCIDENT, settings(), single, FakeGateway(TOOLS))
    assert single.requests[0]["cache_ttl"] == "5m"


# ---------------------------------------------------------------------------
# Prompt caching: tokens recorded and priced
# ---------------------------------------------------------------------------
CACHED = Usage(input_tokens=1_000, output_tokens=100, cache_creation_input_tokens=4_000, cache_read_input_tokens=20_000)


def test_cached_tokens_are_priced_from_the_table():
    # $2/M input, $10/M output, $2.50/M cache writes, $0.10/M cache reads (Sonnet 5.5)
    assert cost_usd("claude-sonnet-5-5", CACHED) == Decimal("0.015000")          # 0.002 + 0.001 + 0.010 + 0.002
    uncached = Usage(input_tokens=25_000, output_tokens=100)                     # the same input, no cache
    assert cost_usd("claude-sonnet-5-5", uncached) == Decimal("0.051000")


def test_a_turns_cache_tokens_are_recorded_on_its_step_and_in_the_store():
    conn = RecordingConn()
    model = ScriptedModel([reply("", [("toolu_f", inv.SUBMIT, diagnosis("toolu_1"))], usage=CACHED)])
    result = inv.investigate(INCIDENT, settings(), model, FakeGateway(TOOLS), conn=conn)
    turn = next(s for s in result.steps if s.kind == "model_turn")
    assert (turn.input_tokens, turn.cache_creation_tokens, turn.cache_read_tokens, turn.cost_usd) == \
        (1_000, 4_000, 20_000, Decimal("0.015000"))
    inserted = next(p for s, p in conn.sql if s.startswith("INSERT INTO steps"))
    assert inserted[-2:] == (4_000, 20_000)
    finished = next(s for s, _ in conn.sql if s.startswith("UPDATE investigations SET finished_at"))
    assert finished                                                              # totals include the cache columns


# ---------------------------------------------------------------------------
# The routine profile: only by an explicit flag
# ---------------------------------------------------------------------------
ROUTINE = INCIDENT.__class__(INCIDENT.symptom, INCIDENT.window_start, INCIDENT.window_end, routine=True)


def test_the_two_profiles():
    full, routine = team.budget_for(settings(), False), team.budget_for(settings(), True)
    assert (full.profile, full.max_cost, full.max_tool_calls, full.max_questions) == ("full", Decimal("2.00"), 80, None)
    assert (routine.profile, routine.max_cost, routine.max_tool_calls, routine.specialist_cost, routine.specialist_calls,
            routine.auditor_cost, routine.scribe_cost, routine.max_questions) == \
        ("routine", Decimal("0.50"), 30, Decimal("0.12"), 6, Decimal("0.10"), Decimal("0.05"), 2)


def test_a_routine_run_has_its_budget_at_most_two_questions_and_is_recorded_as_routine():
    conn = RecordingConn()
    model = ScriptedModel([
        ask("toolu_c1", "database_specialist"),
        reply("", [("toolu_d1", "blocking_chains", {})]),
        reply("", [("toolu_d2", team.SUBMIT_FINDINGS, findings("#1"))]),
        ask("toolu_c2", "operations_specialist", "Did any SQL Agent job fail or run long in the window?"),
        reply("", [("toolu_o1", "job_history", {})]),
        reply("", [("toolu_o2", team.SUBMIT_FINDINGS, findings("#2", summary="No job failed in the window."))]),
        ask("toolu_c3", "telemetry_specialist", "What did the API's requests look like in the window?"),   # a third
        reply("", [("toolu_c4", inv.SUBMIT, diagnosis("#1"))]),
    ] + REVIEWED)
    result = team.investigate_team(ROUTINE, settings(), model, FakeGateway(TOOLS), conn=conn)
    assert result.diagnosis["root_cause"]
    opening = model.requests[0]["messages"][0]["content"]
    assert "$0.50" in opening and "30 tool calls" in opening and "ROUTINE CHECK" in opening
    third = model.requests[7]["messages"][-1]["content"][0]
    assert third["is_error"] and "at most 2 specialist questions" in third["content"]
    assert not any(s.agent == "telemetry_specialist" for s in result.steps)      # never ran
    specialist_opening = model.requests[1]["messages"][0]["content"]
    assert "at most 6 tool calls and $0.12" in specialist_opening
    started = next(p for s, p in conn.sql if s.startswith("INSERT INTO investigations"))
    created = next(p for s, p in conn.sql if s.startswith("INSERT INTO incidents"))
    assert started[-1] == "routine" and created[-1] == "routine"


def test_without_the_flag_every_run_keeps_the_full_budget():
    conn = RecordingConn()
    model = ScriptedModel([reply("", [("toolu_c1", inv.SUBMIT, diagnosis("toolu_x"))])])
    team.investigate_team(INCIDENT, settings(), model, FakeGateway(TOOLS), conn=conn)
    assert "$2.00" in model.requests[0]["messages"][0]["content"]
    assert next(p for s, p in conn.sql if s.startswith("INSERT INTO investigations"))[-1] == "full"


def test_the_api_takes_routine_only_when_asked_and_the_worker_honours_it():
    c, backend = client()
    assert c.post("/investigate", json={"symptom": "routine check"}, headers=ME).json()["budget_profile"] == "full"
    assert backend.routine is False
    r = c.post("/investigate", json={"symptom": "routine check", "routine": True}, headers=ME)
    assert r.status_code == 202 and r.json()["budget_profile"] == "routine" and backend.routine is True
    assert c.post("/investigate", json={"symptom": "x check", "routine": "maybe"}, headers=ME).status_code == 422
    row = {"symptom": "s", "window_start": INCIDENT.window_start, "window_end": INCIDENT.window_end,
           "environment": "prod", "source": "manual", "alert_payload": None}
    assert worker_module.incident_of({**row, "budget_profile": "routine"}).routine is True
    assert worker_module.incident_of({**row, "budget_profile": "full"}).routine is False
    assert worker_module.incident_of(row).routine is False                       # an older row: full


def test_the_command_line_flag(tmp_path, capsys):
    model = ScriptedModel([reply("", [("toolu_c1", inv.SUBMIT, diagnosis("toolu_x"))])])
    cli.cmd_investigate(cli.parser().parse_args(["investigate", "--symptom", "routine check", "--no-store", "--routine"]),
                        settings(), model=model, gateway=FakeGateway(TOOLS), reports_dir=tmp_path)
    assert "ROUTINE CHECK" in capsys.readouterr().out
    report = next(tmp_path.glob("unstored-*.md")).read_text()
    assert "| Budget profile | routine |" in report
    with pytest.raises(SystemExit, match="not with --single"):
        cli.cmd_investigate(cli.parser().parse_args(["investigate", "--symptom", "x", "--routine", "--single"]),
                            settings(), model=model, gateway=FakeGateway(TOOLS), reports_dir=tmp_path)
