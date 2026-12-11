"""Phase 9 B1: the runner with a fake injector, a fake Atlas and a fake store: the order of steps,
stopping on preflight and revert failures, the budget, Atlas's settings, the records.
No injector, no Atlas, no store, no sleeping.

    incidents/eval/.venv/bin/python -m pytest incidents/eval/tests -q     (from the repo root)
"""

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from incidents.eval import catalog, plan, runner, settings as eval_settings

T0 = datetime(2026, 12, 10, 14, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += timedelta(seconds=seconds)


class FakeProcess:
    def __init__(self, exits_early=False):
        self.returncode = 3 if exits_early else None

    def poll(self):
        return self.returncode


class FakeInjector:
    def __init__(self, statuses=None, exits_early=False, revert_code=0):
        self.statuses = list(statuses or [])
        self.exits_early, self.revert_code = exits_early, revert_code
        self.log = []

    def status(self):
        self.log.append("status")
        clean = self.statuses.pop(0) if self.statuses else True
        return clean, "Active incident: none recorded\nNo persistent incident changes found." if clean else "dirty"

    def start(self, name, minutes, interactive):
        self.log.append(("start", name, minutes, interactive))
        return FakeProcess(self.exits_early)

    def stop(self, process):
        self.log.append("stop")
        return self.revert_code


class FakeAtlas:
    def __init__(self, fail=False):
        self.fail, self.calls = fail, []
        self.next_id = 100

    def investigate(self, run, since, until):
        self.calls.append(("investigate", run.run_id, since, until))
        if self.fail:
            return runner.AtlasOutcome(None, 2, error="no investigation id in Atlas's output")
        self.next_id += 1
        return runner.AtlasOutcome(self.next_id, 0)

    def alert(self, run, rule, fired, store):
        self.calls.append(("alert", run.run_id, rule))
        self.next_id += 1
        return runner.AtlasOutcome(self.next_id, 0, incident_id=7)


class FakeStore:
    def __init__(self, cost="0.50"):
        self.cost = cost

    def investigation(self, investigation_id):
        return {"investigation_id": investigation_id, "status": "completed", "cost_usd": Decimal(self.cost)}


@pytest.fixture
def setup(tmp_path):
    s = eval_settings.load(environ={"ATLAS_EVAL_RUNS_DIR": str(tmp_path)}, load_files=False)
    return catalog.load(), s


def make(setup, injector=None, atlas=None, store=None, **overrides):
    cat, s = setup
    s = replace(s, **overrides)
    clock = Clock()
    lines = []
    r = runner.Runner(cat, s, injector or FakeInjector(), atlas or FakeAtlas(), store or FakeStore(),
                      sleep=clock.sleep, clock=clock, say=lines.append)
    return r, clock, lines


def pilot():
    return plan.build(catalog.load(), "pilot")


def test_a_run_preflights_injects_warms_up_investigates_reverts_verifies_and_records(setup):
    injector, atlas = FakeInjector(), FakeAtlas()
    r, clock, _ = make(setup, injector, atlas)
    summary = r.run(pilot()[:1], "pilot")
    assert injector.log == ["status", ("start", "blocking-chain", 25, False), "stop", "status"]
    _, run_id, since, until = atlas.calls[0]
    assert until == T0 + timedelta(minutes=5) and since == until - timedelta(minutes=30)   # warm-up, then the window
    assert (summary.completed, summary.spent, summary.stopped) == (1, Decimal("0.50"), None)
    record = json.loads((summary.folder / "001-pilot-blocking-chain-team.json").read_text())
    assert record["outcome"] == "done" and record["investigation_id"] == 101 and record["cost_usd"] == "0.50"
    assert record["injected_at"] == T0.isoformat() and record["reverted_at"]
    assert (summary.folder / "plan.json").exists() and (summary.folder / "summary.json").exists()


def test_a_dirty_system_before_a_run_stops_everything(setup):
    injector, atlas = FakeInjector(statuses=[False]), FakeAtlas()
    r, _, _ = make(setup, injector, atlas)
    summary = r.run(pilot(), "pilot")
    assert summary.stopped.startswith("preflight_failed") and summary.completed == 0
    assert atlas.calls == [] and injector.log == ["status"]


def test_a_failed_revert_stops_everything_after_that_run(setup):
    injector = FakeInjector(statuses=[True, False])                # clean before, dirty after
    r, _, _ = make(setup, injector)
    summary = r.run(pilot(), "pilot")
    assert summary.stopped.startswith("revert_failed in pilot-blocking-chain-team")
    assert injector.log.count(("start", "blocking-chain", 25, False)) == 1 and summary.completed == 0


def test_an_injector_that_refuses_to_start_stops_everything_and_atlas_never_runs(setup):
    atlas = FakeAtlas()
    r, _, _ = make(setup, FakeInjector(exits_early=True), atlas)
    summary = r.run(pilot(), "pilot")
    assert summary.stopped.startswith("inject_failed") and atlas.calls == []


def test_an_atlas_failure_is_recorded_and_the_evaluation_goes_on(setup):
    injector = FakeInjector()
    r, _, _ = make(setup, injector, FakeAtlas(fail=True))
    summary = r.run(pilot()[:2], "pilot")
    assert summary.stopped is None and summary.completed == 2
    assert injector.log.count("stop") == 2                              # reverted every time anyway
    record = json.loads(next(summary.folder.glob("001-*.json")).read_text())
    assert record["outcome"] == "atlas_failed" and "no investigation id" in record["notes"][-1]


def test_no_run_starts_if_its_worst_case_could_pass_the_budget(setup):
    r, _, _ = make(setup, store=FakeStore(cost="1.50"), budget_usd=Decimal("4.00"))
    summary = r.run(pilot(), "pilot")                                   # team cap $2: 1.50 + 2.00 ok, 3.00 + 2.00 not
    assert summary.completed == 2 and summary.spent == Decimal("3.00")
    assert summary.stopped.startswith("budget: $3.00 spent; run 3 could cost up to $2.00")


def test_controls_inject_nothing_and_use_the_control_window(setup):
    injector, atlas = FakeInjector(), FakeAtlas()
    r, clock, _ = make(setup, injector, atlas)
    controls = [x for x in plan.build(catalog.load(), "full") if x.set == "control"][:1]
    summary = r.run(controls, "controls")
    assert injector.log == ["status"] and summary.completed == 1        # preflight only, nothing to revert
    _, _, since, until = atlas.calls[0]
    assert until == T0 and since == T0 - timedelta(minutes=30)


def test_alert_runs_go_through_the_webhook_path_with_the_rule(setup):
    atlas = FakeAtlas()
    r, _, _ = make(setup, atlas=atlas)
    alert = [x for x in plan.build(catalog.load(), "full") if x.set == "alert" and x.scenario == "blocking-chain"]
    r.run(alert, "alert")
    assert atlas.calls == [("alert", "alert-blocking-chain-team", "shoplite-sql-blocking")]


def test_assisted_incidents_keep_the_terminal_and_say_so(setup):
    injector = FakeInjector()
    r, _, lines = make(setup, injector)
    api = [x for x in plan.build(catalog.load(), "full") if x.scenario == "api-fault"][:1]
    r.run(api, "assisted")
    assert ("start", "api-fault", 30, True) in injector.log
    assert any("needs you" in line for line in lines)


def test_atlas_runs_with_memory_off_and_the_notes_hidden_only_for_notes_off(setup):
    _, s = setup
    atlas = runner.AtlasProcess(s)
    on = plan.PlannedRun("a", "core", "blocking-chain", "team", True, "symptom", "x", "auto")
    off = replace(on, notes=False)
    assert atlas._env(on)["ATLAS_MEMORY"] == "off" and atlas._env(on)["ATLAS_KNOWLEDGE_EXCLUDE"] == ""
    assert atlas._env(off)["ATLAS_KNOWLEDGE_EXCLUDE"] == "runbooks/diagnostic-notes.md"


def test_the_investigation_id_is_read_from_atlas_output():
    out = "Investigating...\n\nCOMPLETED (diagnosed)\n2 tool calls\nReport: /repo/atlas/reports/42.md\n"
    assert runner.REPORT_ID.search(out).group(1) == "42"
    assert runner.REPORT_ID.search("Report: atlas/reports/unstored-20261210T140000Z.md") is None


def test_eval_settings_only_build_local_runs_so_far():
    with pytest.raises(eval_settings.SettingsError, match="only local runs"):
        eval_settings.load(environ={"ATLAS_EVAL_ENVIRONMENT": "prod"}, load_files=False)
    s = eval_settings.load(environ={}, load_files=False)
    assert s.budget_usd == Decimal("40") and s.store_url is None
