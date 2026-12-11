"""The planner (Phase 9, A3): which runs, in what order, and what they should cost.

Plans:
  pilot   about 3 team runs and 1 single run (decision 3): measures real costs before the rest
  full    per runnable incident: core x2 (team, notes on, two phrasings), single x1, notes-off x1 (team),
          alert x1 (team, a synthetic alert, if the incident has an alert rule); plus controls:
          3 team + 3 single

The estimate per mode is the average of past runs once there are at least MIN_SAMPLES of them,
otherwise the per-run cap (the worst a run can cost); the worst case (every run at its cap) is always
shown too. A plan whose estimate is over the budget is refused before anything runs.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from incidents.eval.catalog import Catalog

MIN_SAMPLES = 3
PILOT_TEAM_RUNS = 3


class OverBudget(Exception):
    pass


@dataclass(frozen=True)
class PlannedRun:
    run_id: str                 # unique in the plan, e.g. core-blocking-chain-2
    set: str                    # pilot | core | single | notes_off | alert | control
    scenario: str | None        # None: a control (nothing injected)
    mode: str                   # team | single
    notes: bool                 # False: the diagnostic notes are hidden (ATLAS_KNOWLEDGE_EXCLUDE)
    input: str                  # symptom | alert
    phrasing: str               # the symptom text (for alerts, the alert's description)
    local: str                  # auto | assisted | control


@dataclass(frozen=True)
class Estimate:
    expected: Decimal
    worst: Decimal
    basis: dict                 # mode -> "average of N past runs ($x.xx)" or "cap ($x.xx): fewer than 3 past runs"
    per_run: dict               # mode -> the cost used per run


def _run(set_, scenario, mode, notes, input_, phrasing, local, n=None) -> PlannedRun:
    suffix = f"-{n}" if n is not None else ""
    run_id = f"{set_}-{scenario.name}-{mode}{suffix}" if scenario else f"{set_}-{mode}{suffix}"
    return PlannedRun(run_id, set_, scenario.name if scenario else None, mode, notes,
                      input_, phrasing, local if scenario else "control")


def build(catalog: Catalog, kind: str = "full", where: str = "local") -> list[PlannedRun]:
    scenarios = catalog.runnable(where)
    if kind == "pilot":
        auto = [s for s in scenarios if s.local == "auto"][:PILOT_TEAM_RUNS]
        runs = [_run("pilot", s, "team", True, "symptom", s.phrasings[0], s.local) for s in auto]
        if auto:
            runs.append(_run("pilot", auto[0], "single", True, "symptom", auto[0].phrasings[0], auto[0].local))
        return runs
    if kind != "full":
        raise ValueError("kind must be pilot or full")
    runs = []
    for s in scenarios:
        runs += [_run("core", s, "team", True, "symptom", s.phrasings[i], s.local, i + 1) for i in range(2)]
        runs.append(_run("single", s, "single", True, "symptom", s.phrasings[0], s.local))
        runs.append(_run("notes_off", s, "team", False, "symptom", s.phrasings[0], s.local))
        if s.alert:
            runs.append(_run("alert", s, "team", True, "alert", s.phrasings[0], s.local))
    for mode in ("team", "single"):
        runs += [_run("control", None, mode, True, "symptom", p, "control", i + 1)
                 for i, p in enumerate(catalog.control_phrasings[:3])]
    return runs


def estimate(runs: list[PlannedRun], averages: dict, caps: dict) -> Estimate:
    """averages: mode -> (average, count) from past runs; caps: mode -> the per-run worst case."""
    per_run, basis = {}, {}
    for mode, cap in caps.items():
        avg, count = averages.get(mode, (None, 0))
        if avg is not None and count >= MIN_SAMPLES:
            per_run[mode], basis[mode] = Decimal(avg), f"average of {count} past runs (${Decimal(avg):.2f})"
        else:
            per_run[mode], basis[mode] = Decimal(cap), f"cap (${Decimal(cap):.2f}): fewer than {MIN_SAMPLES} past runs"
    expected = sum((per_run[r.mode] for r in runs), Decimal("0"))
    worst = sum((Decimal(caps[r.mode]) for r in runs), Decimal("0"))
    return Estimate(expected, worst, basis, per_run)


def check_budget(est: Estimate, budget: Decimal, already: Decimal = Decimal("0")) -> None:
    """already: what the evaluation folder being continued has spent (earlier `run --sets ...` commands)."""
    if already + est.expected > budget:
        spent = f"${already:.2f} already spent + " if already else ""
        raise OverBudget(f"{spent}estimated ${est.expected:.2f} is over the evaluation budget ${budget:.2f} "
                         "(ATLAS_EVAL_BUDGET_USD). Run the pilot first, or a smaller plan.")


def describe(runs: list[PlannedRun], est: Estimate, budget: Decimal) -> str:
    lines = [f"{'#':>3}  {'run':38}  {'mode':6}  {'notes':5}  {'input':7}  phrasing"]
    for i, r in enumerate(runs, start=1):
        flag = "  [needs you]" if r.local == "assisted" else ""
        lines.append(f"{i:>3}  {r.run_id:38}  {r.mode:6}  {'on' if r.notes else 'off':5}  {r.input:7}  {r.phrasing}{flag}")
    counts = {m: sum(1 for r in runs if r.mode == m) for m in ("team", "single")}
    lines += ["", f"{len(runs)} runs: {counts['team']} team, {counts['single']} single.",
              *(f"  {mode}: {basis}" for mode, basis in est.basis.items()),
              f"Estimated ${est.expected:.2f}; worst case ${est.worst:.2f}; budget ${budget:.2f}."]
    return "\n".join(lines)
