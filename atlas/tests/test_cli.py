"""Unit tests for B5: the command line and the Markdown report, with the scripted model
and fake tools. No Foundry, no database, no .env.

    .venv/bin/python -m pytest atlas/tests -m "not integration" -v     (from the repo root)
"""

import json
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from atlas import cli
from atlas.agents.investigator import SUBMIT
from atlas.agents.report import render
from atlas.agents.testing import FakeGateway, ScriptedModel, reply
from atlas.common.settings import load_settings
from atlas.common.store.store import Step

BLOCKING = '{"tool":"blocking_chains","rows":[{"head":{"session_id":57}}]}'
SETTINGS = load_settings(environ={}, load_files=False)


def diagnosis(tool_use_id="toolu_1"):
    return {"summary": "Session 57 held an open transaction and blocked four sessions from 14:18 UTC.",
            "root_cause": "An open transaction in session 57.", "confidence": "high",
            "affected": {"databases": ["SalesDB"], "objects": ["dbo.inventory", "session 57"]},
            "evidence": [{"finding": "Session 57 is the head blocker of 4 sessions.", "tool_use_id": tool_use_id,
                          "supports": "root_cause"}],
            "recommended_fix": {"action": "Have session 57 commit or roll back.", "commands": "KILL 57;",
                                "risk": "Its uncommitted work is lost.", "urgency": "now"},
            "verify_fix": ["blocking_chains is empty"], "open_questions": ["Who opened session 57?"]}


def args(*argv):
    return cli.parser().parse_args(["investigate", *argv])


def run(argv, model, tmp_path, gateway=None):
    return cli.cmd_investigate(args("--single", *argv), SETTINGS, model=model,
                               gateway=gateway or FakeGateway({"blocking_chains": BLOCKING}),
                               reports_dir=tmp_path)


def test_investigate_diagnoses_writes_a_report_and_exits_0(tmp_path, capsys):
    model = ScriptedModel([reply("", [("toolu_1", "blocking_chains", {})]),
                           reply("", [("toolu_2", SUBMIT, diagnosis())])])
    code = run(["--symptom", "checkout is slow", "--minutes", "30", "--no-store"], model, tmp_path)
    assert code == 0
    out = capsys.readouterr().out
    assert "COMPLETED (diagnosed), confidence high: An open transaction in session 57." in out
    report = next(tmp_path.glob("unstored-*.md")).read_text()
    assert report.index("## Diagnosis") < report.index("## Evidence") < report.index("## Steps")
    assert "from step 2: `blocking_chains`" in report and '"session_id":57' in report
    assert "KILL 57;" in report and "Atlas never applies it" in report


def test_an_incomplete_investigation_exits_1_and_says_so_at_the_top(tmp_path):
    model = ScriptedModel([reply("hmm"), reply("still hmm")])
    code = run(["--symptom", "something is off", "--no-store"], model, tmp_path)
    assert code == 1
    report = next(tmp_path.glob("unstored-*.md")).read_text()
    assert report.splitlines()[2].startswith("> **Incomplete** (model_gave_up)")


def test_budget_overrides_apply_to_one_run(tmp_path):
    model = ScriptedModel([reply("", [("toolu_1", "blocking_chains", {})]),
                           reply("", [("toolu_f", SUBMIT, diagnosis())])])
    code = run(["--symptom", "slow", "--no-store", "--max-tool-calls", "1", "--max-cost", "0.25"], model, tmp_path)
    assert code == 1                                         # stopped by the 1-call budget, final submit asked for
    assert model.requests[-1]["tool_choice"] is None and SUBMIT in model.requests[-1]["messages"][-1]["content"]
    assert "$0.25" in model.requests[0]["messages"][0]["content"]


def test_an_alert_file_sets_the_symptom_and_window(tmp_path):
    alert = tmp_path / "alert.json"
    alert.write_text(json.dumps({"data": {"essentials": {
        "alertRule": "shoplite-sql-blocking", "severity": "Sev2", "firedDateTime": "2026-12-04T14:25:00Z",
        "description": "Sessions blocked"}}}))
    incident = cli.build_incident(args("--alert", str(alert)), SETTINGS,
                                  now=datetime(2026, 12, 4, 18, 0, tzinfo=timezone.utc))
    assert incident.source == "alert" and "shoplite-sql-blocking" in incident.symptom
    assert incident.window_end == datetime(2026, 12, 4, 14, 40, tzinfo=timezone.utc)


@pytest.mark.parametrize("argv, message", [
    (["--symptom", "x", "--since", "2026-12-04T14:00:00"], "time zone"),
    (["--symptom", "x", "--since", "yesterday"], "ISO 8601"),
    (["--symptom", "x", "--since", "2026-12-04T15:00:00Z", "--until", "2026-12-04T14:00:00Z"], "before"),
])
def test_bad_windows_are_refused(argv, message):
    with pytest.raises(SystemExit, match=message):
        cli.build_incident(args(*argv), SETTINGS)


def test_symptom_or_alert_is_required():
    with pytest.raises(SystemExit):
        cli.parser().parse_args(["investigate"])


def test_a_stored_investigation_renders_the_same_way():
    meta = {"investigation_id": 7, "symptom": "checkout is slow", "environment": "local",
            "window_start": datetime(2026, 12, 4, 14, tzinfo=timezone.utc),
            "window_end": datetime(2026, 12, 4, 15, tzinfo=timezone.utc), "status": "completed",
            "stop_reason": "diagnosed", "model_deployment": "claude-sonnet-5-5", "model_id": "claude-sonnet-5-5",
            "prompt_version": "investigator-1.1", "tool_calls": 1, "input_tokens": 4000, "output_tokens": 400,
            "cost_usd": Decimal("0.0120"), "max_tool_calls": 40, "max_tokens": 300000, "max_cost_usd": Decimal("1.00")}
    steps = [{"seq": 1, "kind": "model_turn", "duration_ms": 900, "input_tokens": 2000, "output_tokens": 200,
              "cost_usd": Decimal("0.006")},
             {"seq": 2, "kind": "tool_call", "tool_name": "blocking_chains", "tool_use_id": "toolu_1", "input": {},
              "output_text": BLOCKING, "duration_ms": 15, "started_at": datetime(2026, 12, 4, 14, 30, tzinfo=timezone.utc)}]
    text = render(meta, diagnosis(), steps)
    assert text.startswith("# Investigation 7") and "> **Incomplete**" not in text
    assert "| Tokens | 4400 of 300000 |" in text and "| Cost | $0.0120 of $1.0000 |" in text
    assert "2026-12-04 14:30:00 UTC" in text


def test_evidence_pointing_nowhere_is_shown_as_such():
    text = render({"status": "incomplete", "stop_reason": "error"}, diagnosis("toolu_x"), [])
    assert "tool call `toolu_x` (not found in the steps)" in text


def test_show_and_list_read_the_store(monkeypatch, tmp_path, capsys):
    from atlas.common.store import store
    row = {"investigation_id": 3, "symptom": "slow", "environment": "local", "status": "completed",
           "stop_reason": "diagnosed", "diagnosis": diagnosis(), "tool_calls": 0, "cost_usd": Decimal("0.01")}
    monkeypatch.setattr(store, "get_investigation", lambda conn, i: row if i == 3 else None)
    monkeypatch.setattr(store, "get_steps", lambda conn, i: [])
    monkeypatch.setattr(store, "list_investigations", lambda conn, limit: [
        {"investigation_id": 3, "started_at": datetime(2026, 12, 4, 14, 0), "status": "completed",
         "cost_usd": Decimal("0.01"), "tool_calls": 0, "confidence": "high", "symptom": "slow",
         "root_cause": "An open transaction in session 57."}])
    show = cli.parser().parse_args(["show", "3"])
    assert cli.cmd_show(show, SETTINGS, conn=object(), reports_dir=tmp_path) == 0
    assert (tmp_path / "3.md").exists()
    missing = cli.parser().parse_args(["show", "99"])
    assert cli.cmd_show(missing, SETTINGS, conn=object(), reports_dir=tmp_path) == 2
    assert cli.cmd_list(cli.parser().parse_args(["list"]), SETTINGS, conn=object()) == 0
    assert "An open transaction in session 57." in capsys.readouterr().out
