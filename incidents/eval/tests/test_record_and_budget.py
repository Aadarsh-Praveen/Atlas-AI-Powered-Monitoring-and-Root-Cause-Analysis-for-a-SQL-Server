"""Phase 9 B3: one budget for the whole evaluation folder (across `run --sets ...` commands), and
production runs recorded from the store (`record`) so they're scored and reported like local ones.
Fakes only: no store, no Atlas, no injector; everything under tmp_path.

    incidents/eval/.venv/bin/python -m pytest incidents/eval/tests -q     (from the repo root)
"""

import json
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from incidents.eval import __main__ as cli
from incidents.eval import catalog, keys as keys_module, plan, report, runner, scorer
from incidents.eval.tests.test_runner import FakeStore, make, setup  # noqa: F401 (setup: the fixture)

ENV = {"ATLAS_STORE_HOST": "", "ATLAS_EVAL_BUDGET_USD": "40"}


def earlier(folder, cost, run_id="core-blocking-chain-team-1", index=1, investigation_id=5):
    """What an earlier `run` command left in the folder."""
    folder.mkdir(parents=True, exist_ok=True)
    record = {"run": {"run_id": run_id}, "investigation_id": investigation_id, "cost_usd": cost, "outcome": "done"}
    (folder / f"{index:03d}-{run_id}.json").write_text(json.dumps(record))
    return folder


# ---------------------------------------------------------------------------
# One budget per evaluation folder
# ---------------------------------------------------------------------------
def test_folder_state_adds_up_what_earlier_commands_spent(tmp_path):
    folder = earlier(tmp_path / "eval", "1.25")
    earlier(folder, "0.75", "single-blocking-chain-single", 2, 6)
    (folder / "plan.json").write_text("[]")                              # not a record
    state = runner.folder_state(folder)
    assert (state.spent, state.last_index) == (Decimal("2.00"), 2)
    assert state.run_ids == {"core-blocking-chain-team-1", "single-blocking-chain-single"}
    assert runner.folder_state(tmp_path / "missing").spent == 0


def test_a_continued_folder_counts_its_earlier_spend_against_the_budget(setup, tmp_path):
    folder = earlier(tmp_path / "eval", "3.00")
    r, _, _ = make(setup, budget_usd=Decimal("4.00"))                   # team cap $2: 3.00 + 2.00 > 4.00
    summary = r.run(plan.build(catalog.load(), "pilot")[:1], "pilot", folder)
    assert summary.completed == 0 and summary.spent == Decimal("3.00")
    assert summary.stopped.startswith("budget: $3.00 spent; run 1 could cost up to $2.00")


def test_a_continued_folder_numbers_on_and_keeps_both_plans(setup, tmp_path):
    folder = earlier(tmp_path / "eval", "0.50", run_id="pilot-x")
    (folder / "plan.json").write_text("[]")
    r, _, _ = make(setup, store=FakeStore(cost="0.50"))
    summary = r.run(plan.build(catalog.load(), "pilot")[:1], "pilot", folder)
    assert summary.spent == Decimal("1.00") and summary.folder == folder
    assert (folder / "002-pilot-blocking-chain-team.json").exists()
    assert len(list(folder.glob("plan-*-pilot.json"))) == 1             # the first plan.json untouched


def test_a_run_already_in_the_folder_is_refused(setup, tmp_path):
    folder = earlier(tmp_path / "eval", "0.50", run_id="pilot-blocking-chain-team")
    r, _, _ = make(setup)
    with pytest.raises(ValueError, match="already has: pilot-blocking-chain-team"):
        r.run(plan.build(catalog.load(), "pilot")[:1], "pilot", folder)


def test_plan_refuses_when_the_folders_spend_plus_the_estimate_passes_the_budget(tmp_path, capsys):
    folder = earlier(tmp_path / "eval", "39.00", run_id="other")
    code = cli.main(["plan", "pilot", "--folder", str(folder)], environ=dict(ENV), load_files=False)
    out = capsys.readouterr().out
    assert code == 2 and "Already spent in" in out and "$39.00 already spent + estimated $7.00" in out


def test_plan_with_a_folder_that_already_ran_those_runs_is_an_error(tmp_path, capsys):
    folder = earlier(tmp_path / "eval", "1.00", run_id="pilot-blocking-chain-team")
    assert cli.main(["plan", "pilot", "--folder", str(folder)], environ=dict(ENV), load_files=False) == 1
    assert "already has: pilot-blocking-chain-team" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Production runs: record, score, report
# ---------------------------------------------------------------------------
STARTED = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)
RIGHT = "Sleeping SSMS session 67 holds locks on dbo.inventory and is the head blocker for checkout reads."


class ProductionStore:
    """The production branch: investigation 15 overlaps a local id on purpose."""

    def __init__(self, memory="off", finished=True):
        self.memory, self.finished = memory, finished

    def investigation(self, investigation_id):
        return {"investigation_id": investigation_id, "incident_id": 9, "status": "completed", "mode": "team",
                "memory": self.memory, "cost_usd": Decimal("1.10"), "tool_calls": 12, "started_at": STARTED,
                "finished_at": STARTED.replace(minute=7) if self.finished else None}

    def diagnosis(self, investigation_id):
        return {"status": "completed", "diagnosis": {
            "summary": "", "root_cause": RIGHT, "confidence": "high", "affected": {"objects": []},
            "evidence": [{"finding": "x", "tool_use_id": "toolu_1"}],
            "recommended_fix": {"action": "KILL session 67 if its owner can't commit.", "risk": "Rolls back."}}}

    def tool_names(self, investigation_id):
        return {"toolu_1": "blocking_chains"}


def record(tmp_path, *args, store=None):
    return cli.main(["record", "15", "--scenario", "blocking-chain", "--folder", str(tmp_path / "prod"), *args],
                    environ=dict(ENV), load_files=False, store=store or ProductionStore())


def test_record_writes_a_production_run_record_from_the_store(tmp_path, capsys):
    assert record(tmp_path) == 0
    saved = json.loads((tmp_path / "prod" / "001-prod-blocking-chain-team-15.json").read_text())
    assert saved["environment"] == "production" and saved["run"]["set"] == "production"
    assert (saved["cost_usd"], saved["tool_calls"], saved["incident_id"], saved["outcome"]) == ("1.10", 12, 9, "done")
    assert saved["atlas_started_at"] == STARTED.isoformat() and saved["notes"] == []
    assert "score" in capsys.readouterr().out


def test_record_refuses_an_unfinished_run_an_unknown_incident_and_a_duplicate(tmp_path, capsys):
    assert record(tmp_path, store=ProductionStore(finished=False)) == 1
    assert cli.main(["record", "15", "--scenario", "made-up", "--folder", str(tmp_path / "prod")],
                    environ=dict(ENV), load_files=False, store=ProductionStore()) == 1
    assert record(tmp_path) == 0 and record(tmp_path) == 1
    err = capsys.readouterr().err
    assert "hasn't finished" in err and "unknown incident 'made-up'" in err and "already recorded" in err


def test_a_run_with_memory_on_is_recorded_with_a_note(tmp_path, capsys):
    assert record(tmp_path, store=ProductionStore(memory="on")) == 0
    assert "memory was 'on'" in capsys.readouterr().out


def test_a_recorded_run_is_scored_and_reported_with_the_production_link(tmp_path):
    assert record(tmp_path) == 0
    folder = tmp_path / "prod"
    scores = scorer.score_folder(folder, ProductionStore(), keys_module.load(catalog.load()), reviews={})
    assert (scores[0].set, scores[0].root_cause, scores[0].evidence) == ("production", 2, 1)
    rows = report.load_rows([folder], {})
    assert (rows[0].environment, rows[0].duration_s, rows[0].tool_calls) == ("production", 420, 12)
    text = report.render_report(rows, "2026-12-14", "http://localhost:3002", "https://atlas.example")
    assert "[15](https://atlas.example/incidents/9)" in text and "| production |" in text
    assert "(production)" in report.render_summary(rows, "2026-12-14", [15])


def test_a_production_review_never_touches_the_local_run_with_the_same_id(tmp_path):
    path = tmp_path / "reviews.yml"
    scorer.record_review(15, root_cause=0, note="prod verdict", path=path, today="2026-12-14", production=True)
    reviews = scorer.load_reviews(path)
    assert "production:15" in reviews and 15 not in reviews
    local = scorer.Score("core-x", "blocking-chain", "core", "team", True, 15, "completed", "high", "0.5",
                         root_cause=2, final={"root_cause": 2, "control": None})
    prod = scorer.Score("prod-x", "blocking-chain", "production", "team", True, 15, "completed", "high", "1.1",
                        root_cause=2, final={"root_cause": 2, "control": None})
    assert scorer.apply_review(local, reviews).final["root_cause"] == 2
    assert scorer.apply_review(prod, reviews).final["root_cause"] == 0
