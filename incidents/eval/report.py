"""The report (Phase 9, A6): scored runs -> incidents/eval/results/<date>.md, and the public summary.

Input: one or more run folders (the runner's records + the scorer's scores.json). The owner's latest
reviews are re-applied here, so a verdict recorded after `score` still counts. Everything comes from
the folders, never from the store: local runs (the store's dev branch) and production runs (`record`,
the production branch) can be reported together, although their investigation ids may overlap.

The report answers the four questions of the phase:
  1. Accuracy        team, notes on: right (2) / partial (1) / wrong (0), evidence, fix, calibration
  2. Team vs single  the same numbers for single mode, and per incident side by side
  3. Knowledge       team with the notes hidden, against team with them
  4. False alarms    controls: how often a cause was invented, per mode
with costs, durations, tool calls and run counts everywhere. A group with fewer than SMALL_SAMPLE runs
is labelled as a small sample: a difference there is a hint, not a finding.

The PUBLIC summary has only the headline numbers and the examples the owner chooses (by investigation
id; an id in two folders shows both): Atlas's own words, its scores and costs. Never answer keys,
patterns or key objects.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from statistics import mean

from incidents.eval import scorer
from incidents.eval.catalog import EVAL_DIR
from incidents.eval.runner import RECORD_GLOB

RESULTS_DIR = EVAL_DIR / "results"
SMALL_SAMPLE = 10
SCORED_OUTCOMES = ("done", "atlas_failed")          # the same runs score_folder scores
GROUPS = (("team", True), ("single", True), ("team", False))
GROUP_NAMES = {("team", True): "Team, notes on", ("single", True): "Single, notes on",
               ("team", False): "Team, notes off"}
AUDITOR = {"completed": "approved", "unreviewed": "not approved", "incomplete": "incomplete",
           "failed": "failed"}


class ReportError(ValueError):
    pass


@dataclass
class Row:
    """One scored run, with what the report adds to the score."""
    score: scorer.Score
    folder: str
    duration_s: int | None = None
    tool_calls: int | None = None
    incident_id: int | None = None
    environment: str = "local"          # local | production

    @property
    def is_control(self) -> bool:
        return self.score.scenario is None


@dataclass
class Group:
    name: str
    runs: int = 0
    right: int = 0
    partial: int = 0
    wrong: int = 0
    evidence: float | None = None       # share of runs with evidence 1
    fix: float | None = None            # share of runs with fix 1
    calibration: float | None = None    # mean Brier-based score (1 is perfect)
    cost: Decimal | None = None         # average per run
    duration_s: float | None = None
    tool_calls: float | None = None
    extra: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------
def _seconds(start: str | None, end: str | None) -> int | None:
    if not start or not end:
        return None
    return int((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds())


def _rescore(data: dict, reviews: dict) -> scorer.Score:
    """A scores.json entry back as a Score, with today's reviews (not the ones it was saved with)."""
    s = scorer.Score(**data)
    s.review = None
    s.final = {"root_cause": s.root_cause, "control": s.control}
    return scorer.apply_review(s, reviews)


def load_rows(folders: list[Path], reviews: dict) -> list[Row]:
    """Every scored run in the folders, with its record's duration, tool calls, incident and environment."""
    rows = []
    for folder in folders:
        scores_file = folder / "scores.json"
        if not scores_file.exists():
            raise ReportError(f"{folder}: no scores.json. Run `python -m incidents.eval score {folder}` first.")
        records = {}
        for path in sorted(folder.glob(RECORD_GLOB)):
            record = json.loads(path.read_text(encoding="utf-8"))
            if record.get("outcome") in SCORED_OUTCOMES:
                records[record["run"]["run_id"]] = record           # run ids are unique within a plan
        for data in json.loads(scores_file.read_text(encoding="utf-8")):
            record = records.get(data["run_id"], {})
            rows.append(Row(_rescore(data, reviews), folder.name,
                            _seconds(record.get("atlas_started_at"), record.get("atlas_finished_at")),
                            record.get("tool_calls"), record.get("incident_id"),
                            record.get("environment") or "local"))
    return rows


# ---------------------------------------------------------------------------
# Numbers
# ---------------------------------------------------------------------------
def _avg(values) -> float | None:
    values = [v for v in values if v is not None]
    return mean(values) if values else None


def _share(values) -> float | None:
    values = [v for v in values if v is not None]
    return sum(1 for v in values if v == 1) / len(values) if values else None


def _costs(rows: list[Row]) -> Decimal | None:
    costs = [Decimal(r.score.cost_usd) for r in rows if r.score.cost_usd not in (None, "None")]
    return (sum(costs, Decimal("0")) / len(costs)).quantize(Decimal("0.01")) if costs else None


def incident_group(rows: list[Row], mode: str, notes: bool) -> Group:
    picked = [r for r in rows if not r.is_control and r.score.mode == mode and r.score.notes == notes]
    roots = [r.score.final.get("root_cause") for r in picked]
    return Group(GROUP_NAMES[(mode, notes)], len(picked), roots.count(2), roots.count(1), roots.count(0),
                 _share(r.score.evidence for r in picked), _share(r.score.fix for r in picked),
                 _avg(r.score.calibration for r in picked), _costs(picked),
                 _avg(r.duration_s for r in picked), _avg(r.tool_calls for r in picked))


def control_group(rows: list[Row], mode: str) -> Group:
    picked = [r for r in rows if r.is_control and r.score.mode == mode]
    passed = sum(1 for r in picked if r.score.final.get("control") == 1)
    return Group(f"Controls, {mode}", len(picked), cost=_costs(picked), duration_s=_avg(r.duration_s for r in picked),
                 tool_calls=_avg(r.tool_calls for r in picked),
                 extra={"passed": passed, "false_alarms": len(picked) - passed})


def total_cost(rows: list[Row]) -> Decimal:
    return sum((Decimal(r.score.cost_usd) for r in rows if r.score.cost_usd not in (None, "None")), Decimal("0"))


# ---------------------------------------------------------------------------
# Formatting
# ---------------------------------------------------------------------------
def _pct(x: float | None) -> str:
    return "–" if x is None else f"{x * 100:.0f}%"


def _num(x, digits=0, unit="") -> str:
    return "–" if x is None else f"{x:.{digits}f}{unit}"


def _money(x: Decimal | None) -> str:
    return "–" if x is None else f"${x:.2f}"


def _sample(n: int) -> str:
    return "" if n >= SMALL_SAMPLE else " (small sample)"


def _cell(text) -> str:
    """Safe inside a Markdown table cell."""
    return str(text if text is not None else "–").replace("|", "\\|").replace("\n", " ")


def _group_table(groups: list[Group]) -> list[str]:
    lines = ["| Group | Runs | Right (2) | Partial (1) | Wrong (0) | Evidence | Fix | Calibration | Avg cost | "
             "Avg duration | Avg tool calls |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for g in groups:
        lines.append(f"| {g.name}{_sample(g.runs)} | {g.runs} | {g.right} | {g.partial} | {g.wrong} | "
                     f"{_pct(g.evidence)} | {_pct(g.fix)} | {_num(g.calibration, 2)} | {_money(g.cost)} | "
                     f"{_num(g.duration_s, 0, ' s')} | {_num(g.tool_calls, 1)} |")
    return lines


def _control_table(groups: list[Group]) -> list[str]:
    lines = ["| Mode | Runs | Said nothing was wrong | Invented a cause | Avg cost |", "|---|---|---|---|---|"]
    for g in groups:
        lines.append(f"| {g.name}{_sample(g.runs)} | {g.runs} | {g.extra['passed']} | {g.extra['false_alarms']} | "
                     f"{_money(g.cost)} |")
    return lines


def _link(row: Row, urls: dict) -> str:
    """The investigation id, linked to its incident in the dashboard of the run's environment."""
    url = urls.get(row.environment)
    if row.incident_id and url:
        return f"[{row.score.investigation_id}]({url}/incidents/{row.incident_id})"
    return _cell(row.score.investigation_id)


def _root(row: Row) -> str:
    final = row.score.final.get("root_cause")
    if row.score.review and final != row.score.root_cause:
        return f"{final}* (auto {row.score.root_cause})"            # * = the owner's review changed it
    return _cell(final)


def _auditor(row: Row) -> str:
    if row.score.mode != "team":
        return "no auditor"
    return AUDITOR.get(row.score.status or "", _cell(row.score.status))


def _reason(row: Row) -> str:
    s, parts = row.score, []
    if s.review and s.review.get("note"):
        parts.append(f"review: {s.review['note']}")
    if s.scenario and s.final.get("root_cause", 0) < 2:
        parts.append(f"named {', '.join(s.categories_matched)}" if s.categories_matched else "no recognised cause")
    if s.scenario and s.evidence == 0:
        parts.append("no evidence from a key tool")
    if s.scenario and s.fix == 0:
        parts.append("fix not acceptable" if s.risk_stated else "fix without a stated risk")
    if not s.scenario and s.final.get("control") == 0:
        parts.append("invented a cause on a healthy system")
    parts += s.flags
    return _cell("; ".join(parts))


# ---------------------------------------------------------------------------
# The two documents
# ---------------------------------------------------------------------------
def render_report(rows: list[Row], today: str, dashboard_url: str, prod_dashboard_url: str = "") -> str:
    urls = {"local": dashboard_url, "production": prod_dashboard_url}
    incident_groups = [incident_group(rows, m, n) for m, n in GROUPS]
    control_groups = [control_group(rows, m) for m in ("team", "single")]
    waiting = scorer.flagged([r.score for r in rows])
    folders = sorted({r.folder for r in rows})

    out = [f"# Atlas evaluation: {today}", "",
           f"Runs: **{len(rows)}** scored ({sum(1 for r in rows if not r.is_control)} incident runs, "
           f"{sum(1 for r in rows if r.is_control)} controls) from {', '.join(f'`{f}`' for f in folders)}. "
           f"Spend: **{_money(total_cost(rows))}**. Scoring: deterministic (`incidents/eval/scorer.py`); "
           "`*` marks a score changed by the owner's review.", ""]
    if waiting:
        out += [f"> **Provisional:** {len(waiting)} flagged run(s) still wait for your review (listed at the end). "
                "Record verdicts with `python -m incidents.eval review`, then run `report` again.", ""]

    out += ["## 1. Accuracy (team, notes on)", "", *_group_table(incident_groups[:1]), "",
            "Right = the right category and a key object; partial = the right category only. Evidence: a cited "
            "call to a tool that shows the key fact. Fix: an acceptable class with its risk stated. "
            "Calibration: 1 − (confidence − correctness)², averaged (1 is perfect).", "",
            "## 2. Team vs single, and 3. what the notes add", "", *_group_table(incident_groups), ""]

    scenarios = sorted({r.score.scenario for r in rows if not r.is_control})
    out += ["Per incident, the average final root-cause score (0–2) and the number of runs:", "",
            "| Incident | " + " | ".join(GROUP_NAMES[g] for g in GROUPS) + " |", "|---|---|---|---|"]
    for name in scenarios:
        cells = []
        for mode, notes in GROUPS:
            picked = [r.score.final.get("root_cause") for r in rows
                      if r.score.scenario == name and r.score.mode == mode and r.score.notes == notes]
            cells.append(f"{_num(_avg(picked), 1)} ({len(picked)})" if picked else "–")
        out.append(f"| {name} | " + " | ".join(cells) + " |")
    out += ["", f"Groups under {SMALL_SAMPLE} runs are small samples: read differences as hints, not findings.", "",
            "## 4. False alarms (controls: nothing injected)", "", *_control_table(control_groups), "",
            "## Every run", "",
            "| Run | Folder | Where | Mode | Notes | Input | Root cause | Evidence | Fix | Confidence | Calibration | "
            "Control | Auditor | Cost | Duration | Tool calls | Investigation |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        s = r.score
        out.append(f"| {_cell(s.run_id)} | {_cell(r.folder)} | {r.environment} | {s.mode} | {'on' if s.notes else 'off'} | "
                   f"{_cell(s.set)} | {_root(r)} | {_cell(s.evidence)} | {_cell(s.fix)} | {_cell(s.confidence)} | "
                   f"{_num(s.calibration, 2)} | {_cell(s.final.get('control'))} | {_auditor(r)} | "
                   f"{_money(Decimal(s.cost_usd)) if s.cost_usd not in (None, 'None') else '–'} | "
                   f"{_num(r.duration_s, 0, ' s')} | {_cell(r.tool_calls)} | {_link(r, urls)} |")

    failures = [r for r in rows if (not r.is_control and (r.score.final.get("root_cause") or 0) < 2)
                or (r.is_control and r.score.final.get("control") == 0)]
    out += ["", "## Failure analysis", "",
            "Every incident run below 2, and every control that invented a cause. Auditor: the Phase 7 auditor's "
            "verdict on the diagnosis (team mode only).", ""]
    if failures:
        out += ["| Run | Folder | Root cause / control | Auditor | Why |", "|---|---|---|---|---|"]
        for r in failures:
            value = _root(r) if not r.is_control else f"control {r.score.final.get('control')}"
            out.append(f"| {_cell(r.score.run_id)} | {_cell(r.folder)} | {value} | {_auditor(r)} | {_reason(r)} |")
    else:
        out.append("None.")

    if waiting:
        out += ["", "## Waiting for your review", "", "| Investigation | Run | Flags |", "|---|---|---|"]
        for s in waiting:
            out.append(f"| {_cell(s.investigation_id)} | {_cell(s.run_id)} | {_cell('; '.join(s.flags))} |")
    return "\n".join(out) + "\n"


def render_summary(rows: list[Row], today: str, examples: list[int]) -> str:
    """The public summary. examples: the investigation ids the owner chose; their text comes from the scores."""
    accuracy = incident_group(rows, "team", True)
    single = incident_group(rows, "single", True)
    off = incident_group(rows, "team", False)
    controls = [control_group(rows, m) for m in ("team", "single")]
    checked = sum(g.runs for g in controls)
    alarms = sum(g.extra["false_alarms"] for g in controls)

    def line(g: Group) -> str:
        right = g.right / g.runs if g.runs else None
        return (f"- **{g.name}:** right root cause in **{_pct(right)}** of {g.runs} runs{_sample(g.runs)} "
                f"(partly right in {g.partial} more); average {_money(g.cost)} and {_num(g.duration_s, 0, ' s')} a run.")

    out = [f"# How well does Atlas diagnose incidents? ({today})", "",
           "Real incidents injected into a test copy of ShopLite, investigated by Atlas without any hint of the "
           "cause, and scored automatically against an answer key Atlas never sees.", "",
           line(accuracy), line(single), line(off),
           f"- **False alarms:** with nothing wrong, Atlas invented a cause in **{alarms} of {checked}** runs.",
           f"- **Total model spend:** {_money(total_cost(rows))} for {len(rows)} runs.", ""]
    chosen = [r for i in examples for r in rows if r.score.investigation_id == i]
    if chosen:
        out += ["## Examples", ""]
        for row in chosen:
            title = row.score.scenario or "control (nothing injected)"
            where = " (production)" if row.environment == "production" else ""
            out += [f"### {title}: {row.score.mode} mode{where}", "",
                    f"> {_cell(row.score.diagnosis_text or 'No cause named.')}", "",
                    f"Confidence {row.score.confidence or '–'} · root-cause score "
                    f"{_cell(row.score.final.get('root_cause') if not row.is_control else row.score.final.get('control'))} · "
                    f"{_money(Decimal(row.score.cost_usd)) if row.score.cost_usd not in (None, 'None') else '–'} · "
                    f"{_num(row.duration_s, 0, ' s')}", ""]
    return "\n".join(out)


def write(rows: list[Row], today: str, dashboard_url: str, examples: list[int],
          out_dir: Path = RESULTS_DIR, prod_dashboard_url: str = "") -> tuple[Path, Path]:
    if not rows:
        raise ReportError("No scored runs in those folders.")
    out_dir.mkdir(parents=True, exist_ok=True)
    report, summary = out_dir / f"{today}.md", out_dir / f"{today}-summary.md"
    report.write_text(render_report(rows, today, dashboard_url, prod_dashboard_url), encoding="utf-8")
    summary.write_text(render_summary(rows, today, examples), encoding="utf-8")
    return report, summary
