"""Phase 9 B1: the catalog's checks and the planner (run lists, estimates, budget refusal).
No injector, no Atlas, no store.

    incidents/eval/.venv/bin/python -m pytest incidents/eval/tests -q     (from the repo root)
"""

from decimal import Decimal
from pathlib import Path

import pytest

from incidents.eval import catalog, plan

CAPS = {"team": Decimal("2.00"), "single": Decimal("1.00")}


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "scenarios.yml"
    path.write_text(text, encoding="utf-8")
    return path


def fake_scenarios(tmp_path: Path, names=("blocking-chain", "missing-index")) -> Path:
    folder = tmp_path / "scenarios"
    folder.mkdir()
    for n in names:
        (folder / f"{n.replace('-', '_')}.py").write_text(
            f'class X:\n    name = "{n}"\n    default_minutes = 15\n    max_minutes = 30\n', encoding="utf-8")
    return folder


GOOD = """
incidents:
  blocking-chain: {local: auto, minutes: 25, warmup: 5, window: 30, alert: shoplite-sql-blocking,
                   phrasings: ["Checkout is slow for shoppers.", "Product pages are timing out."]}
  missing-index: {local: auto, minutes: 25, warmup: 6, window: 30,
                  phrasings: ["Product pages have become slow.", "Browsing feels sluggish today."]}
controls: {window: 30, phrasings: ["The site feels slow today.", "Checkout seemed slow earlier.",
                                    "Can you check the database is healthy?"]}
"""


# ---------------------------------------------------------------------------
# The catalog
# ---------------------------------------------------------------------------
def test_the_real_catalog_is_valid_and_covers_every_injector_incident():
    c = catalog.load()
    assert set(c.incidents) == set(catalog.injector_incidents())
    assert {s.name for s in c.runnable("local")} == {
        "blocking-chain", "missing-index", "plan-regression", "deadlock-storm", "log-growth", "failed-job",
        "vendor-schema-change", "api-fault"}
    assert c.incidents["api-fault"].local == "assisted"
    assert c.incidents["vendor-schema-change"].after_start == "run_etl"
    assert len(c.control_phrasings) >= 3


@pytest.mark.parametrize("text, words", [
    ("Checkout is slow because of blocking.", ["blocking"]),
    ("A long transaction holds locks.", ["locks", "transaction"]),
    ("The missing INDEX hurts.", ["index"]),
    ("The ETL job failed.", ["etl", "job"]),
    ("The catalog and login pages are slow.", []),          # whole words: catalog isn't log
    ("Disk usage keeps climbing.", []),
])
def test_cause_words_are_whole_words_without_case(text, words):
    assert catalog.cause_words_in(text) == words


def test_a_phrasing_that_names_a_cause_is_refused(tmp_path):
    bad = GOOD.replace("Checkout is slow for shoppers.", "Checkout is slow: a blocking chain.")
    with pytest.raises(catalog.CatalogError, match=r"names a cause \(blocking\)"):
        catalog.load(write(tmp_path, bad), fake_scenarios(tmp_path))


@pytest.mark.parametrize("change, problem", [
    (("minutes: 25, warmup: 5", "minutes: 45, warmup: 5"), "minutes must be 1..30"),
    (("minutes: 25, warmup: 5", "minutes: 25, warmup: 25"), "warmup must be shorter"),
    (("local: auto, minutes: 25, warmup: 5", "local: sometimes, minutes: 25, warmup: 5"), "local must be one of"),
    (("blocking-chain:", "made-up-incident:"), "not an injector incident"),
    (('"Product pages are timing out."', '"Checkout is slow for shoppers."'), "phrasings repeat"),
])
def test_catalog_problems_are_named(tmp_path, change, problem):
    with pytest.raises(catalog.CatalogError, match=problem):
        catalog.load(write(tmp_path, GOOD.replace(*change, 1)), fake_scenarios(tmp_path))


def test_an_injector_incident_left_out_of_the_catalog_is_an_error(tmp_path):
    with pytest.raises(catalog.CatalogError, match="deadlock-storm: an injector incident missing"):
        catalog.load(write(tmp_path, GOOD), fake_scenarios(tmp_path, ("blocking-chain", "missing-index",
                                                                       "deadlock-storm")))


# ---------------------------------------------------------------------------
# The planner
# ---------------------------------------------------------------------------
@pytest.fixture
def small(tmp_path):
    return catalog.load(write(tmp_path, GOOD), fake_scenarios(tmp_path))


def test_the_pilot_is_three_team_runs_and_one_single_on_auto_incidents():
    runs = plan.build(catalog.load(), "pilot")
    assert [(r.mode, r.set) for r in runs] == [("team", "pilot")] * 3 + [("single", "pilot")]
    assert all(r.local == "auto" and r.notes and r.input == "symptom" for r in runs)
    assert len({r.run_id for r in runs}) == 4


def test_the_full_plan(small):
    runs = plan.build(small, "full")
    by_set = {}
    for r in runs:
        by_set.setdefault(r.set, []).append(r)
    assert len(by_set["core"]) == 4 and {r.phrasing for r in by_set["core"] if r.scenario == "blocking-chain"} == {
        "Checkout is slow for shoppers.", "Product pages are timing out."}
    assert len(by_set["single"]) == 2 and all(r.mode == "single" for r in by_set["single"])
    assert len(by_set["notes_off"]) == 2 and not any(r.notes for r in by_set["notes_off"])
    assert [r.scenario for r in by_set["alert"]] == ["blocking-chain"]          # only incidents with an alert rule
    assert [(r.mode, r.scenario) for r in by_set["control"]] == [("team", None)] * 3 + [("single", None)] * 3
    assert len({r.run_id for r in runs}) == len(runs)


def test_the_real_full_local_plan_has_no_prod_only_incident():
    runs = plan.build(catalog.load(), "full")
    assert not {"cpu-exhaustion", "stale-vendor-feed"} & {r.scenario for r in runs}


def test_estimates_use_caps_until_three_runs_then_averages(small):
    runs = plan.build(small, "full")             # 10 team (4 core, 2 notes-off, 1 alert, 3 controls) and 5 single
    team = sum(1 for r in runs if r.mode == "team")
    single = len(runs) - team
    few = plan.estimate(runs, {"single": (Decimal("0.20"), 2)}, CAPS)
    assert few.expected == few.worst == team * Decimal("2.00") + single * Decimal("1.00")
    assert "fewer than 3" in few.basis["single"]
    known = plan.estimate(runs, {"team": (Decimal("0.60"), 3), "single": (Decimal("0.20"), 4)}, CAPS)
    assert known.expected == team * Decimal("0.60") + single * Decimal("0.20")
    assert known.worst == few.worst                                         # the worst case is always the caps
    assert known.basis["team"] == "average of 3 past runs ($0.60)"


def test_a_plan_over_budget_is_refused_and_the_description_shows_both_numbers(small):
    runs = plan.build(small, "full")
    est = plan.estimate(runs, {}, CAPS)
    with pytest.raises(plan.OverBudget, match="over the evaluation budget"):
        plan.check_budget(est, Decimal("10"))
    plan.check_budget(est, est.expected)                                     # exactly the budget is fine
    text = plan.describe(runs, est, Decimal("40"))
    assert f"Estimated ${est.expected:.2f}; worst case ${est.worst:.2f}; budget $40.00." in text


def test_assisted_runs_are_marked_in_the_plan():
    text = plan.describe(plan.build(catalog.load(), "full"), plan.estimate([], {}, CAPS), Decimal("40"))
    assert "core-api-fault-team-1" in text and "[needs you]" in text
