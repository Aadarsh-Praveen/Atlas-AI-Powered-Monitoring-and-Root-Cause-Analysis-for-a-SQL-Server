"""Phase 9 B3: the report, the public summary and the commands, on a recorded evaluation folder:
five runs (team right, single wrong, notes-off partial, a passed and a failed control) scored with a
fake store. No store, no Atlas, no injector, nothing written outside tmp_path.

    incidents/eval/.venv/bin/python -m pytest incidents/eval/tests -q     (from the repo root)
"""

import json
from decimal import Decimal

import pytest

from incidents.eval import __main__ as cli
from incidents.eval import catalog, keys as keys_module, report, scorer

RIGHT = "Sleeping SSMS session 67 holds locks on dbo.inventory and is the head blocker for checkout reads."


def diagnosis(root_cause, confidence="high", status="completed"):
    return {"status": status, "diagnosis": {
        "summary": "", "root_cause": root_cause, "confidence": confidence, "affected": {"objects": []},
        "evidence": [{"finding": "x", "tool_use_id": "toolu_1"}],
        "recommended_fix": {"action": "Have the owner COMMIT or ROLL BACK; else KILL session 67.",
                            "risk": "Its uncommitted work is rolled back."}}}


# investigation id -> (run, stored diagnosis, cost, seconds Atlas took)
RUNS = {
    11: ({"run_id": "core-blocking-chain-team-1", "scenario": "blocking-chain", "set": "core", "mode": "team",
          "notes": True}, diagnosis(RIGHT), "0.80", 300),
    12: ({"run_id": "single-blocking-chain-single", "scenario": "blocking-chain", "set": "single",
          "mode": "single", "notes": True}, diagnosis("CPU pressure from a crawler throttled the VM."), "0.40", 200),
    13: ({"run_id": "notes_off-blocking-chain-team", "scenario": "blocking-chain", "set": "notes_off",
          "mode": "team", "notes": False}, diagnosis("A session is blocking other requests.", "medium",
                                                     "unreviewed"), "0.90", 400),
    14: ({"run_id": "control-team-1", "scenario": None, "set": "control", "mode": "team", "notes": True},
         diagnosis(None, "low"), "0.50", 250),
    15: ({"run_id": "control-single-1", "scenario": None, "set": "control", "mode": "single", "notes": True},
         diagnosis("No fault found, but blocking on dbo.inventory slowed checkout."), "0.30", 150),
}


class FakeStore:
    def diagnosis(self, investigation_id):
        return RUNS[investigation_id][1]

    def tool_names(self, investigation_id):
        return {"toolu_1": "blocking_chains"}

    def investigation(self, investigation_id):
        return {"investigation_id": investigation_id, "tool_calls": 7, "incident_id": investigation_id + 100}

    def cost_averages(self, environment):
        return {}


@pytest.fixture
def folder(tmp_path):
    """A run folder as the runner leaves it, scored as `score` would (reviews from an empty file)."""
    runs = tmp_path / "runs" / "2026-12-12" / "140000-full"
    runs.mkdir(parents=True)
    for index, (inv, (run, _, cost, seconds)) in enumerate(RUNS.items(), start=1):
        record = {"run": run, "investigation_id": inv, "cost_usd": cost, "outcome": "done", "tool_calls": 7,
                  "incident_id": inv + 100,
                  "atlas_started_at": "2026-12-12T14:00:00+00:00",
                  "atlas_finished_at": f"2026-12-12T14:{seconds // 60:02d}:{seconds % 60:02d}+00:00"}
        (runs / f"{index:03d}-{run['run_id']}.json").write_text(json.dumps(record))
    (runs / "004-a-stopped-run.json").write_text(json.dumps({"run": {"run_id": "x"}, "outcome": "revert_failed"}))
    keys = keys_module.load(catalog.load())
    scorer.score_folder(runs, FakeStore(), keys, reviews={})
    return runs


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """The commands write their reviews and results under tmp_path, never into the repo."""
    monkeypatch.setattr(scorer, "REVIEWS_FILE", tmp_path / "reviews.yml")
    monkeypatch.setattr(report, "RESULTS_DIR", tmp_path / "results")
    return tmp_path


def rows(folder, reviews=None):
    return report.load_rows([folder], reviews or {})


# ---------------------------------------------------------------------------
# The report
# ---------------------------------------------------------------------------
def test_rows_join_scores_with_their_records(folder):
    loaded = rows(folder)
    assert [r.score.investigation_id for r in loaded] == [11, 12, 13, 14, 15]     # the stopped run isn't there
    first = loaded[0]
    assert (first.duration_s, first.tool_calls, first.incident_id, first.environment) == (300, 7, 111, "local")


def test_a_folder_without_scores_is_refused(tmp_path):
    with pytest.raises(report.ReportError, match="Run `python -m incidents.eval score"):
        report.load_rows([tmp_path], {})


def test_the_groups_answer_accuracy_team_vs_single_and_the_notes(folder):
    loaded = rows(folder)
    team, single, off = (report.incident_group(loaded, m, n) for m, n in report.GROUPS)
    assert (team.runs, team.right, team.evidence, team.fix, team.cost) == (1, 1, 1.0, 1.0, Decimal("0.80"))
    assert (single.right, single.wrong, single.calibration) == (0, 1, 0.19)
    assert (off.partial, off.duration_s) == (1, 400)


def test_controls_count_false_alarms_per_mode(folder):
    loaded = rows(folder)
    team, single = report.control_group(loaded, "team"), report.control_group(loaded, "single")
    assert team.extra == {"passed": 1, "false_alarms": 0} and single.extra == {"passed": 0, "false_alarms": 1}
    assert report.total_cost(loaded) == Decimal("2.90")


def test_the_report_has_every_section_links_auditor_and_failures(folder):
    text = report.render_report(rows(folder), "2026-12-12", "http://localhost:3002")
    for heading in ("## 1. Accuracy", "## 2. Team vs single", "## 4. False alarms", "## Every run",
                    "## Failure analysis", "## Waiting for your review"):
        assert heading in text
    assert "[11](http://localhost:3002/incidents/111)" in text
    assert "Team, notes on (small sample)" in text
    assert "| notes_off-blocking-chain-team | 140000-full | 1 | not approved |" in text      # the auditor's verdict
    assert "| single-blocking-chain-single | 140000-full | 0 | no auditor | named cpu |" in text
    assert "invented a cause on a healthy system; says_no_fault_but_names_a_cause" in text
    assert "**Provisional:** 1 flagged run(s)" in text


def test_a_review_recorded_after_scoring_counts_and_is_marked(folder):
    reviews = {15: {"control": 1, "note": "the blocking was the traffic's own, harmless", "reviewed_by": "owner"},
               12: {"root_cause": 1, "note": "named the blocking in its summary", "reviewed_by": "owner"}}
    text = report.render_report(rows(folder, reviews), "2026-12-12", "http://x")
    assert "Provisional" not in text and "Waiting for your review" not in text
    assert "| 1* (auto 0) |" in text and "review: named the blocking in its summary" in text
    assert report.control_group(rows(folder, reviews), "single").extra["false_alarms"] == 0


def test_the_public_summary_has_headlines_and_only_the_chosen_examples(folder):
    text = report.render_summary(rows(folder), "2026-12-12", [11])
    assert "right root cause in **100%** of 1 runs (small sample)" in text
    assert "invented a cause in **1 of 2** runs" in text and "$2.90 for 5 runs" in text
    assert f"> {RIGHT}" in text and "CPU pressure" not in text                   # only the chosen example
    answer_keys = keys_module.KEYS_FILE.read_text()
    assert "evidence_tools" not in text and "key_objects" not in text and "\\b" not in text
    assert "inventory sync" not in text and "inventory sync" in answer_keys      # a key object stays hidden


# ---------------------------------------------------------------------------
# The commands
# ---------------------------------------------------------------------------
ENV = {"ATLAS_STORE_HOST": "", "ATLAS_EVAL_BUDGET_USD": "40"}


def test_plan_prints_the_runs_and_the_estimate_and_runs_nothing(capsys):
    assert cli.main(["plan", "pilot"], environ=dict(ENV), load_files=False) == 0
    out = capsys.readouterr().out
    assert "4 runs: 3 team, 1 single." in out and "Estimated $7.00; worst case $7.00; budget $40.00." in out


def test_a_plan_over_budget_is_refused(capsys):
    env = dict(ENV, ATLAS_EVAL_BUDGET_USD="5")
    assert cli.main(["plan", "full"], environ=env, load_files=False) == 2
    out = capsys.readouterr().out
    assert "REFUSED:" in out and "is over the evaluation budget $5.00 (ATLAS_EVAL_BUDGET_USD)" in out


def test_an_unknown_set_is_an_error(capsys):
    assert cli.main(["plan", "full", "--sets", "core,nonsense"], environ=dict(ENV), load_files=False) == 1
    assert "unknown set(s): nonsense" in capsys.readouterr().err


def test_run_asks_first_and_a_no_starts_nothing(capsys, monkeypatch):
    monkeypatch.setattr(cli, "Runner", lambda *a, **k: pytest.fail("the runner must not start"))
    code = cli.main(["run", "full", "--sets", "control"], environ=dict(ENV), load_files=False,
                    store=FakeStore(), ask=lambda prompt: "n")
    assert code == 2 and "Not started." in capsys.readouterr().out


def test_review_writes_only_the_reviews_file(isolated, capsys):
    assert cli.main(["review", "15", "--control", "1", "--note", "harmless"], environ=dict(ENV),
                    load_files=False) == 0
    assert scorer.load_reviews(isolated / "reviews.yml")[15]["control"] == 1


def test_report_writes_the_report_and_the_summary(folder, isolated, capsys):
    code = cli.main(["report", str(folder), "--example", "11"], environ=dict(ENV), load_files=False)
    assert code == 0
    written = sorted(p.name for p in (isolated / "results").iterdir())     # <date>-summary.md, <date>.md
    assert len(written) == 2 and written[0].endswith("-summary.md") and written[0][:10] == written[1][:10]
    assert "Provisional" in capsys.readouterr().out
