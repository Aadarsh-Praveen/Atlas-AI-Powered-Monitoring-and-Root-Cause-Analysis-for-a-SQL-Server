"""Unit tests for Phase 7 B2: the auditor, the scribe, incident memory, the capacity forecast,
and the command line's team default. Scripted model, fake tools: no Foundry, no database.

    atlas/.venv/bin/python -m pytest atlas/tests -m "not integration" -v     (from the repo root)
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from atlas import cli
from atlas.agents import investigator as inv
from atlas.agents import team
from atlas.agents.report import render
from atlas.agents.testing import FakeGateway, ScriptedModel, reply
from atlas.common.settings import SettingsError, load_settings
from atlas.mcp.tools import REGISTRY, ToolContext, ToolError, offered_tools
from atlas.mcp.tools.forecast import analyse
from atlas.tests.test_team import (APPROVE, BLOCKING, INCIDENT, PROSE, REVIEWED, TOOLS, ask, diagnosis, findings,
                                   settings)


def investigation_until_diagnosis():
    """The commander asks once, the specialist finds #1, the commander diagnoses citing #1."""
    return [ask("toolu_c1", "database_specialist"),
            reply("", [("toolu_d1", "blocking_chains", {})]),
            reply("", [("toolu_d2", team.SUBMIT_FINDINGS, findings("#1"))]),
            reply("", [("toolu_c2", inv.SUBMIT, diagnosis("#1"))])]


def send_back(about="alternative_not_ruled_out"):
    return reply("", [("toolu_sb", team.SUBMIT_REVIEW, {
        "verdict": "send_back", "summary": "The lock evidence is solid but one alternative was never checked.",
        "objections": [{"about": about, "issue": "A failed job holding locks wasn't ruled out.",
                        "to_fix": "Ask the operations specialist about job runs in the window."}]})])


def run(script, **env):
    return team.investigate_team(INCIDENT, settings(**env), ScriptedModel(script), FakeGateway(TOOLS))


# ---------------------------------------------------------------------------
# The auditor
# ---------------------------------------------------------------------------
def test_approved_by_the_auditor_means_completed():
    result = run(investigation_until_diagnosis() + REVIEWED)
    assert (result.status, result.stop_reason) == ("completed", "diagnosed")
    assert result.diagnosis["review"]["approved"] is True and result.diagnosis["review"]["rounds"] == 1


def test_the_auditor_sees_the_cited_results_and_the_findings():
    model = ScriptedModel(investigation_until_diagnosis() + REVIEWED)
    team.investigate_team(INCIDENT, settings(), model, FakeGateway(TOOLS))
    auditor_request = model.requests[4]
    message = auditor_request["messages"][0]["content"]
    assert "PROPOSED DIAGNOSIS" in message and '"tool_use_id": "#1"' in message
    assert "#1 blocking_chains {} (by database_specialist):" in message and BLOCKING in message
    assert "THE SPECIALISTS' FINDINGS" in message and '"specialist": "database_specialist"' in message
    assert {t["name"] for t in auditor_request["tools"]} == {team.SUBMIT_REVIEW}        # no data tools


def test_sent_back_once_then_revised_and_approved():
    script = (investigation_until_diagnosis() + [send_back()]
              + [ask("toolu_c3", "operations_specialist", "Did any job run or fail in the window?"),
                 reply("", [("toolu_o1", "job_history", {})]),
                 reply("", [("toolu_o2", team.SUBMIT_FINDINGS, findings("#2", summary="No job ran in the window."))]),
                 reply("", [("toolu_c4", inv.SUBMIT, diagnosis("#1", "#2"))])]
              + REVIEWED)
    model = ScriptedModel(script)
    result = team.investigate_team(INCIDENT, settings(), model, FakeGateway(TOOLS))
    assert result.status == "completed"
    assert result.diagnosis["review"]["rounds"] == 2 and result.diagnosis["review"]["approved"]
    revision = model.requests[5]["messages"][0]["content"]
    assert "The Auditor sent your diagnosis back" in revision and "A failed job holding locks" in revision
    assert [e["tool_use_id"] for e in result.diagnosis["evidence"]] == ["toolu_d1", "toolu_o1"]


def test_sent_back_twice_is_stored_unreviewed_with_the_objections():
    script = (investigation_until_diagnosis() + [send_back()]
              + [reply("", [("toolu_c3", inv.SUBMIT, diagnosis("#1"))])]           # the revision changes nothing
              + [send_back("confidence"), PROSE])
    result = run(script)
    assert result.status == "unreviewed"
    review = result.diagnosis["review"]
    assert (review["approved"], review["rounds"]) == (False, 2)
    text = render({"status": result.status, "stop_reason": result.stop_reason}, result.diagnosis, result.steps)
    assert "> **Unreviewed**" in text
    section = text[text.index("## Review"):text.index("## Evidence")]
    assert "NOT approved, after 2 review(s)" in section and section.count("A failed job holding locks") == 2


def test_a_send_back_without_objections_is_rejected():
    empty = reply("", [("toolu_r1", team.SUBMIT_REVIEW, {"verdict": "send_back", "objections": [],
                                                         "summary": "Something is off but I won't say what."})])
    model = ScriptedModel(investigation_until_diagnosis() + [empty] + REVIEWED)
    result = team.investigate_team(INCIDENT, settings(), model, FakeGateway(TOOLS))
    assert result.status == "completed"                                     # it fixed its review and approved
    rejected = model.requests[5]["messages"][-1]["content"][0]["content"]
    assert "a send_back needs at least one objection" in rejected


def test_an_auditor_without_budget_leaves_the_diagnosis_unreviewed():
    result = run(investigation_until_diagnosis() + [PROSE], ATLAS_AUDITOR_MAX_COST_USD="0.001")
    assert result.status == "unreviewed"
    assert result.diagnosis["review"]["note"] == "the auditor couldn't complete its review"


# ---------------------------------------------------------------------------
# The scribe
# ---------------------------------------------------------------------------
def test_the_scribe_writes_prose_only_and_the_report_shows_it_first():
    model = ScriptedModel(investigation_until_diagnosis() + REVIEWED)
    result = team.investigate_team(INCIDENT, settings(), model, FakeGateway(TOOLS))
    assert result.diagnosis["prose"]["dashboard_summary"].startswith("Open SSMS transaction")
    assert {t["name"] for t in model.requests[5]["tools"]} == {team.SUBMIT_PROSE}       # no data tools
    text = render({"status": "completed", "stop_reason": "diagnosed"}, result.diagnosis, result.steps)
    assert text.index("## Summary") < text.index("## Diagnosis") < text.index("## Review") < text.index("## Evidence")


def test_a_failed_scribe_doesnt_change_the_verdict():
    result = run(investigation_until_diagnosis() + [APPROVE], ATLAS_SCRIBE_MAX_COST_USD="0.001")
    assert result.status == "completed" and result.diagnosis["prose"] == {"note": "the scribe couldn't write the prose"}


# ---------------------------------------------------------------------------
# Memory
# ---------------------------------------------------------------------------
class RecordingConn:
    def __init__(self):
        self.sql = []

    def execute(self, sql, params=None):
        self.sql.append((" ".join(sql.split())[:50], params))
        return SimpleNamespace(fetchone=lambda: (1,))

    def commit(self):
        pass


def memory_rows(conn):
    return [p for s, p in conn.sql if s.startswith("INSERT INTO incident_memory")]


def test_an_approved_diagnosis_becomes_memory():
    conn = RecordingConn()
    team.investigate_team(INCIDENT, settings(), ScriptedModel(investigation_until_diagnosis() + REVIEWED),
                          FakeGateway(TOOLS), conn=conn)
    rows = memory_rows(conn)
    assert len(rows) == 1
    environment, _, symptom, root_cause, fix, tools, objects, keywords = rows[0]
    assert (environment, symptom, tools) == ("local", "checkout is slow", ["blocking_chains"])
    assert "inventory" in keywords and root_cause.startswith("An uncommitted UPDATE")
    started = next(p for s, p in conn.sql if s.startswith("INSERT INTO investigations"))
    assert started[-2:] == ("team", "on")                                   # mode and memory recorded


@pytest.mark.parametrize("script, env", [
    (investigation_until_diagnosis() + [send_back(), reply("", [("toolu_c3", inv.SUBMIT, diagnosis("#1"))]),
                                        send_back("confidence"), PROSE], {}),   # unreviewed
    (investigation_until_diagnosis() + REVIEWED, {"ATLAS_MEMORY": "off"}),      # memory off
])
def test_no_memory_unless_approved_and_switched_on(script, env):
    conn = RecordingConn()
    team.investigate_team(INCIDENT, settings(**env), ScriptedModel(script), FakeGateway(TOOLS), conn=conn)
    assert memory_rows(conn) == []


def test_memory_off_is_recorded_on_the_investigation():
    conn = RecordingConn()
    team.investigate_team(INCIDENT, settings(ATLAS_MEMORY="off"),
                          ScriptedModel(investigation_until_diagnosis() + REVIEWED), FakeGateway(TOOLS), conn=conn)
    started = next(p for s, p in conn.sql if s.startswith("INSERT INTO investigations"))
    assert started[-1] == "off"
    with pytest.raises(SettingsError, match="ATLAS_MEMORY"):
        settings(ATLAS_MEMORY="maybe")


def test_similar_past_incidents_ranks_by_keywords_and_is_offered_only_with_memory_on():
    rows = [{"memory_id": 1, "created_at": datetime(2026, 12, 1), "investigation_id": 3, "symptom": "checkout is slow",
             "root_cause": "An open transaction on dbo.inventory.", "fix": "End the session.",
             "evidence_tools": ["blocking_chains"], "objects": ["dbo.inventory"],
             "keywords": "checkout slow open transaction inventory locks"},
            {"memory_id": 2, "created_at": datetime(2026, 12, 2), "investigation_id": 4, "symptom": "etl failed",
             "root_cause": "The vendor renamed a column.", "fix": "Contact the vendor.",
             "evidence_tools": ["vendor_contract_check"], "objects": ["supply.prices"],
             "keywords": "etl failed vendor contract column"}]
    s = settings(ATLAS_STORE_HOST="ep-x.neon.tech", ATLAS_STORE_USER="u", ATLAS_STORE_PASSWORD="p")
    result = REGISTRY["similar_past_incidents"].call(ToolContext(s, cache={"memory_rows": rows}),
                                                     {"query": "checkout slow dbo.inventory"})
    assert [r["memory_id"] for r in result["rows"]] == [1] and "keywords" not in result["rows"][0]
    assert result["notes"] == ["Hints to test, not conclusions."]
    assert "similar_past_incidents" in {t.name for t in offered_tools(s)}
    assert "similar_past_incidents" not in {t.name for t in offered_tools(settings(ATLAS_MEMORY="off"))}


# ---------------------------------------------------------------------------
# The capacity forecast
# ---------------------------------------------------------------------------
T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)


def test_analyse_finds_the_first_crossing():
    times = [T0 + timedelta(hours=i) for i in range(120)]
    actual = [40.0 + i * 0.1 for i in range(100)] + [0.0] * 20          # 100 hours of history
    forecast = [0.0] * 100 + [50.0 + i for i in range(20)]               # crosses 60 at the 11th future hour
    result = analyse(times, actual, forecast, 100, 60.0)
    assert result["last_value"] == 49.9 and result["crosses_at"] == times[110] and result["already_above"] is False
    assert analyse(times, actual, forecast, 100, 99.0)["crosses_at"] is None


def test_too_little_history_is_refused():
    with pytest.raises(ToolError, match="at least 72"):
        analyse([T0], [1.0], [1.0], 24, 70.0)


def test_capacity_forecast_runs_a_fixed_query_through_adx():
    seen = {}
    hours = 14 * 24 + 7 * 24 + 1

    def recorded(ctx, query, window):
        seen["query"] = query
        times = [(T0 + timedelta(hours=i)).isoformat() for i in range(hours)]
        return [{"TimeGenerated": times, "v": [30.0] * hours, "f": [30.0 + i * 0.05 for i in range(hours)],
                 "actual_points": 14 * 24 + 1}]
    s = settings(ATLAS_ADX_CLUSTER_URI="https://test.region.kusto.windows.net")
    result = REGISTRY["capacity_forecast"].call(ToolContext(s, cache={"adx_runner": recorded}),
                                                {"database": "SalesDB", "metric": "log_used_pct"})
    row = result["rows"][0]
    assert row["threshold"] == 70.0 and row["unit"] == "%" and row["horizon_days"] == 7
    assert "series_decompose_forecast(v, 168)" in seen["query"] and "DatabaseName == 'SalesDB'" in seen["query"]
    assert "LogUsedPercent" in seen["query"]
    with pytest.raises(ToolError, match="invalid arguments"):
        REGISTRY["capacity_forecast"].call(ToolContext(s), {"database": "SalesDB'; drop", "metric": "log_used_pct"})


def test_the_telemetry_specialist_gets_the_forecast_and_the_commander_gets_memory():
    gw = FakeGateway({n: "x" for n in REGISTRY})
    telemetry = next(s for s in team.SPECIALISTS if s.name == "telemetry_specialist")
    assert "capacity_forecast" in {d["name"] for d in team.tools_for(gw.definitions(), telemetry.groups)}
    assert "similar_past_incidents" in {d["name"] for d in team.tools_for(gw.definitions(), (team.MEMORY_GROUP,))}


# ---------------------------------------------------------------------------
# The command line: the team by default, --single for the baseline
# ---------------------------------------------------------------------------
def test_the_command_line_runs_the_team_by_default(tmp_path, capsys):
    model = ScriptedModel(investigation_until_diagnosis() + REVIEWED)
    code = cli.cmd_investigate(cli.parser().parse_args(["investigate", "--symptom", "checkout is slow", "--no-store"]),
                               settings(), model=model, gateway=FakeGateway(TOOLS), reports_dir=tmp_path)
    assert code == 0
    out = capsys.readouterr().out
    assert "team" in out and "$2.00 for the team" in out
    report = next(tmp_path.glob("unstored-*.md")).read_text()
    assert "## Summary" in report and "## Review" in report and "| commander |" in report


def test_unreviewed_exits_1(tmp_path):
    script = (investigation_until_diagnosis() + [send_back(), reply("", [("toolu_c3", inv.SUBMIT, diagnosis("#1"))]),
                                                 send_back("confidence"), PROSE])
    code = cli.cmd_investigate(cli.parser().parse_args(["investigate", "--symptom", "slow", "--no-store"]),
                               settings(), model=ScriptedModel(script), gateway=FakeGateway(TOOLS), reports_dir=tmp_path)
    assert code == 1
