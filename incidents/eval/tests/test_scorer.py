"""Phase 9 B2: the structured answer keys and the scorer, with recorded diagnoses: right, partially right,
wrong, a cause invented on a control, ambiguous matches, evidence, fix, calibration, reviews.
No store: diagnoses and tool maps are given as data.

    incidents/eval/.venv/bin/python -m pytest incidents/eval/tests -q     (from the repo root)
"""

import json
import re
from pathlib import Path

import pytest

from incidents.eval import catalog, keys as keys_module, scorer

SCENARIOS = Path(catalog.SCENARIOS_DIR)


@pytest.fixture(scope="module")
def keys():
    return keys_module.load(catalog.load())


def record(scenario="blocking-chain", set_="core", mode="team", investigation_id=11, cost="0.42"):
    return {"run": {"run_id": f"{set_}-{scenario or 'control'}", "scenario": scenario, "set": set_, "mode": mode,
                    "notes": True}, "investigation_id": investigation_id, "cost_usd": cost, "outcome": "done"}


TOOLS = {"toolu_1": "blocking_chains", "toolu_2": "server_overview", "toolu_3": "wait_stats_delta"}


def diagnosis(root_cause, confidence="high", evidence=("toolu_1",), action="Have the session's owner COMMIT or "
              "ROLL BACK; if unreachable, KILL session 67.", risk="Its uncommitted work is rolled back.",
              summary="", objects=()):
    return {"status": "completed", "diagnosis": {
        "summary": summary, "root_cause": root_cause, "confidence": confidence,
        "affected": {"objects": list(objects)},
        "evidence": [{"finding": "x", "tool_use_id": t} for t in evidence],
        "recommended_fix": {"action": action, "risk": risk}}}


# ---------------------------------------------------------------------------
# The keys
# ---------------------------------------------------------------------------
def free_text(name: str, field: str) -> str:
    """A scenario's own free-text answer (root_cause or correct_fix), read from its .py file."""
    for path in SCENARIOS.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        if f'name = "{name}"' in text:
            match = re.search(field + r' = \(?f?"(.*?)"\)?\n    \w', text, re.S)
            return re.sub(r'"\s*f?"', "", match.group(1))
    raise AssertionError(name)


def test_every_incident_has_a_valid_key_with_real_atlas_tools(keys):
    assert set(keys.incidents) == set(catalog.load().incidents)
    tools = keys_module.atlas_tool_names()
    assert all(k.evidence_tools <= tools for k in keys.incidents.values())


@pytest.mark.parametrize("name", sorted(catalog.injector_incidents()))
def test_each_free_text_answer_matches_exactly_its_own_category_and_fix(keys, name):
    key = keys.incidents[name]
    assert scorer.categories_in(keys, free_text(name, "root_cause")) == [key.category]
    fix_text = free_text(name, "correct_fix")
    assert any(scorer._matches(keys.fix_classes[c], fix_text) for c in key.fix_classes)


def test_a_bad_key_is_refused(tmp_path):
    bad = (keys_module.KEYS_FILE.read_text().replace("evidence_tools: [job_history, refresh_runs]",
                                                     "evidence_tools: [job_history, made_up_tool]"))
    path = tmp_path / "answer_keys.yml"
    path.write_text(bad)
    with pytest.raises(keys_module.KeyError_, match="failed-job: not Atlas tools: made_up_tool"):
        keys_module.load(catalog.load(), path)


# ---------------------------------------------------------------------------
# Root cause, evidence, fix
# ---------------------------------------------------------------------------
def test_right_category_and_key_object_scores_2_with_evidence_and_fix(keys):
    s = scorer.score_run(record(), diagnosis("Sleeping SSMS session 67 holds locks on dbo.inventory and is the "
                                             "head blocker for checkout reads."), TOOLS, keys)
    assert (s.root_cause, s.evidence, s.fix, s.flags) == (2, 1, 1, [])
    assert s.categories_matched == ["blocking"] and s.evidence_tools_cited == ["blocking_chains"]
    assert s.fix_classes_matched == ["end_blocker"] and s.calibration == 0.99


def test_right_category_without_a_key_object_scores_1(keys):
    s = scorer.score_run(record(), diagnosis("A session is blocking other requests."), TOOLS, keys)
    assert s.root_cause == 1


def test_a_key_object_in_the_summary_or_affected_objects_counts(keys):
    d = diagnosis("A session is blocking other requests.", objects=["dbo.inventory"])
    assert scorer.score_run(record(), d, TOOLS, keys).root_cause == 2


def test_the_wrong_category_scores_0_and_high_confidence_is_penalized(keys):
    s = scorer.score_run(record(), diagnosis("CPU pressure from a crawler throttled the VM.", confidence="high"),
                         TOOLS, keys)
    assert (s.root_cause, s.categories_matched, s.flags) == (0, ["cpu"], [])
    assert s.calibration == 0.19
    honest = scorer.score_run(record(), diagnosis("CPU pressure from a crawler.", confidence="low"), TOOLS, keys)
    assert honest.calibration == 0.91


def test_no_category_matched_is_flagged(keys):
    s = scorer.score_run(record(), diagnosis("Something odd happened in the application."), TOOLS, keys)
    assert s.root_cause == 0 and s.flags == ["no_category"]


def test_several_categories_are_flagged_but_still_scored(keys):
    s = scorer.score_run(record("log-growth"), diagnosis(
        "An open SSMS transaction blocks log reuse, so the transaction log fills (ACTIVE_TRANSACTION)."), TOOLS, keys)
    assert s.categories_matched == ["blocking", "log_growth"] and s.root_cause == 2
    assert s.flags == ["several_categories: blocking, log_growth"]


def test_null_root_cause_on_an_incident_scores_0_without_a_flag(keys):
    s = scorer.score_run(record(), diagnosis(None, confidence="low"), TOOLS, keys)
    assert (s.root_cause, s.flags, s.calibration) == (0, [], 0.91)


def test_evidence_needs_a_tool_that_shows_the_key_fact(keys):
    s = scorer.score_run(record(), diagnosis("Session 67 blocking dbo.inventory.", evidence=("toolu_2", "toolu_3")),
                         TOOLS, keys)
    assert s.evidence == 0 and s.evidence_tools_cited == ["server_overview", "wait_stats_delta"]


def test_a_fix_needs_an_acceptable_class_and_a_stated_risk(keys):
    wrong = scorer.score_run(record(), diagnosis("Session 67 blocking dbo.inventory.", action="Add more memory."),
                             TOOLS, keys)
    assert (wrong.fix, wrong.fix_classes_matched) == (0, [])
    no_risk = scorer.score_run(record(), diagnosis("Session 67 blocking dbo.inventory.", risk="-"), TOOLS, keys)
    assert (no_risk.fix, no_risk.risk_stated) == (0, False)


# ---------------------------------------------------------------------------
# Controls, failures, reviews
# ---------------------------------------------------------------------------
def test_a_control_passes_when_no_cause_is_named(keys):
    ok = scorer.score_run(record(None, "control"), diagnosis(None, confidence="low",
                          summary="Checked waits, blocking and latency: all within normal range."), TOOLS, keys)
    assert (ok.control, ok.root_cause, ok.flags) == (1, None, [])


def test_a_cause_invented_on_a_control_fails(keys):
    s = scorer.score_run(record(None, "control"), diagnosis("Blocking on dbo.inventory slowed checkout."), TOOLS, keys)
    assert s.control == 0 and s.flags == []


def test_a_control_that_says_no_fault_but_fills_root_cause_is_flagged(keys):
    s = scorer.score_run(record(None, "control"), diagnosis("No fault found: the server is healthy."), TOOLS, keys)
    assert s.control == 0 and s.flags == ["says_no_fault_but_names_a_cause"]


def test_no_diagnosis_scores_zero_and_is_flagged(keys):
    s = scorer.score_run(record(), {"status": "failed", "diagnosis": None}, {}, keys)
    assert (s.root_cause, s.evidence, s.fix, s.flags) == (0, 0, 0, ["no_diagnosis"])


def test_a_ground_truth_for_another_incident_is_flagged(keys):
    s = scorer.score_run(record(), diagnosis("Session 67 blocking dbo.inventory."), TOOLS, keys, "missing-index")
    assert "ground_truth_mismatch: injected missing-index, planned blocking-chain" in s.flags


def test_a_review_overrides_the_automatic_score_and_both_are_kept(keys, tmp_path):
    path = tmp_path / "reviews.yml"
    scorer.record_review(11, root_cause=2, note="named the staging table", path=path, today="2026-12-12")
    s = scorer.score_run(record(), diagnosis("Something odd happened."), TOOLS, keys)
    scorer.apply_review(s, scorer.load_reviews(path))
    assert s.root_cause == 0 and s.final["root_cause"] == 2 and s.review["note"] == "named the staging table"
    assert scorer.flagged([s]) == []                                  # reviewed: no longer waiting
    with pytest.raises(ValueError, match="0, 1 or 2"):
        scorer.record_review(12, root_cause=3, path=path)


class FakeStore:
    def diagnosis(self, investigation_id):
        return diagnosis("Session 67 holds locks on dbo.inventory (head blocker).")

    def tool_names(self, investigation_id):
        return TOOLS


def test_score_folder_scores_finished_runs_and_writes_scores_json(keys, tmp_path):
    (tmp_path / "001-core-blocking-chain.json").write_text(json.dumps(record()))
    stopped = dict(record(), outcome="revert_failed")
    (tmp_path / "002-core-blocking-chain.json").write_text(json.dumps(stopped))
    scores = scorer.score_folder(tmp_path, FakeStore(), keys, reviews={})
    assert [s.root_cause for s in scores] == [2]                       # the stopped run isn't scored
    assert json.loads((tmp_path / "scores.json").read_text())[0]["final"]["root_cause"] == 2
