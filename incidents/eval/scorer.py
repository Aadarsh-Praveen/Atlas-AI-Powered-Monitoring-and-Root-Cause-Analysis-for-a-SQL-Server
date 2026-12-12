"""The scorer (Phase 9, A5): Atlas's stored diagnosis against the structured answer key, AFTER the run,
in a separate process. Deterministic: patterns compared, no model judges anything.

Per run:
  root_cause   2 = exactly the right category matched in root_cause, and a key object named (root_cause,
               summary or affected.objects); 1 = right category, no key object; 0 = otherwise
  evidence     1 = a cited call used a tool that directly shows the key fact (the key's evidence_tools)
  fix          1 = the recommended fix (action + commands) is in an acceptable class AND its risk is stated
  calibration  1 - (p - y)^2 (a Brier score): p from the stated confidence (high .9, medium .6, low .3),
               y = 1 / .5 / 0 for root_cause 2 / 1 / 0. High confidence on a wrong answer scores .19;
               honest low confidence on it .91.
  control      controls only: 1 when no cause is named (root_cause null, Phase 9 decision 5)

Flags (for the owner's review; the automatic score stands until then):
  no_category, several_categories, says_no_fault_but_names_a_cause, no_diagnosis, ground_truth_mismatch,
  routine_budget (the investigation ran on the routine-check budget: the evaluation never asks for it, so
  such a run was started some other way and isn't comparable).
A review (incidents/eval/reviews.yml, by investigation id; "production:<id>" for a recorded production
run, since the two store branches' ids overlap) overrides root_cause / control; `final` holds what the
report uses.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path

import yaml

from incidents.eval.catalog import INCIDENTS_DIR
from incidents.eval.keys import Keys

REVIEWS_FILE = INCIDENTS_DIR / "eval" / "reviews.yml"
GROUND_TRUTH_DIR = INCIDENTS_DIR / ".ground-truth"
CONFIDENCE_P = {"high": 0.9, "medium": 0.6, "low": 0.3}
ROOT_Y = {2: 1.0, 1: 0.5, 0: 0.0}
NO_RISK = {"", "-", "none", "n/a", "unknown"}


@dataclass
class Score:
    run_id: str
    scenario: str | None
    set: str
    mode: str
    notes: bool
    investigation_id: int | None
    status: str | None
    confidence: str | None
    cost_usd: str | None
    categories_matched: list = field(default_factory=list)
    root_cause: int | None = None
    evidence: int | None = None
    evidence_tools_cited: list = field(default_factory=list)
    fix: int | None = None
    fix_classes_matched: list = field(default_factory=list)
    risk_stated: bool | None = None
    calibration: float | None = None
    control: int | None = None
    flags: list = field(default_factory=list)
    review: dict | None = None
    final: dict = field(default_factory=dict)       # root_cause / control after review
    diagnosis_text: str | None = None                # Atlas's root_cause (or summary): the public summary quotes it


def _matches(patterns, text: str) -> bool:
    return any(p.search(text or "") for p in patterns)


def categories_in(keys: Keys, text: str) -> list[str]:
    return [name for name, patterns in keys.categories.items() if _matches(patterns, text)]


def calibration(confidence: str | None, root: int) -> float | None:
    if confidence not in CONFIDENCE_P:
        return None
    return round(1 - (CONFIDENCE_P[confidence] - ROOT_Y[root]) ** 2, 3)


def score_run(record: dict, stored: dict | None, tool_map: dict, keys: Keys,
              ground_truth_name: str | None = None) -> Score:
    """One run. record: the runner's JSON; stored: StoreReader.diagnosis(); tool_map: tool_use_id -> tool."""
    run = record["run"]
    d = (stored or {}).get("diagnosis") or None
    s = Score(run_id=run["run_id"], scenario=run["scenario"], set=run["set"], mode=run["mode"], notes=run["notes"],
              investigation_id=record.get("investigation_id"), status=(stored or {}).get("status"),
              confidence=(d or {}).get("confidence"), cost_usd=record.get("cost_usd"))
    if record.get("budget_profile") == "routine":
        s.flags.append("routine_budget")
    if ground_truth_name and run["scenario"] and ground_truth_name != run["scenario"]:
        s.flags.append(f"ground_truth_mismatch: injected {ground_truth_name}, planned {run['scenario']}")

    if not d:
        s.flags.append("no_diagnosis")
        if run["scenario"]:
            s.root_cause, s.evidence, s.fix = 0, 0, 0
        else:
            s.control = 0
        s.final = {"root_cause": s.root_cause, "control": s.control}
        return s

    root_text = d.get("root_cause") or ""
    s.diagnosis_text = d.get("root_cause") or d.get("summary") or None
    s.categories_matched = categories_in(keys, root_text)

    if not run["scenario"]:                                           # a control
        s.control = 1 if not root_text.strip() else 0
        if s.control == 0 and _matches(keys.no_fault, root_text + " " + (d.get("summary") or "")):
            s.flags.append("says_no_fault_but_names_a_cause")
        s.final = {"root_cause": None, "control": s.control}
        return s

    key = keys.incidents[run["scenario"]]
    if not root_text.strip():
        s.root_cause = 0
    elif not s.categories_matched:
        s.root_cause = 0
        s.flags.append("no_category")
    else:
        if len(s.categories_matched) > 1:
            s.flags.append(f"several_categories: {', '.join(s.categories_matched)}")
        if key.category in s.categories_matched:
            object_text = " ".join([root_text, d.get("summary") or "",
                                    " ".join((d.get("affected") or {}).get("objects") or [])])
            s.root_cause = 2 if _matches(key.key_objects, object_text) else 1
        else:
            s.root_cause = 0

    cited = sorted({tool_map[e.get("tool_use_id")] for e in d.get("evidence") or [] if e.get("tool_use_id") in tool_map})
    s.evidence_tools_cited = cited
    s.evidence = 1 if key.evidence_tools & set(cited) else 0

    fix = d.get("recommended_fix") or {}
    fix_text = " ".join([fix.get("action") or "", fix.get("commands") or ""])
    s.fix_classes_matched = [c for c in key.fix_classes if _matches(keys.fix_classes[c], fix_text)]
    s.risk_stated = (fix.get("risk") or "").strip().lower() not in NO_RISK
    s.fix = 1 if s.fix_classes_matched and s.risk_stated else 0

    s.calibration = calibration(s.confidence, s.root_cause)
    s.final = {"root_cause": s.root_cause, "control": None}
    return s


# ---------------------------------------------------------------------------
# The owner's reviews
# ---------------------------------------------------------------------------
def review_key(investigation_id, production: bool = False):
    """Local runs by id; production runs as "production:<id>" (the production branch's ids overlap the dev branch's)."""
    return f"production:{int(investigation_id)}" if production else int(investigation_id)


def load_reviews(path: Path = REVIEWS_FILE) -> dict:
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {(int(k) if str(k).isdigit() else str(k)): v for k, v in data.items()}


def record_review(investigation_id: int, *, root_cause: int | None = None, control: int | None = None,
                  note: str = "", reviewed_by: str = "owner", path: Path = REVIEWS_FILE, today=None,
                  production: bool = False) -> dict:
    if root_cause is not None and root_cause not in (0, 1, 2):
        raise ValueError("root_cause must be 0, 1 or 2")
    if control is not None and control not in (0, 1):
        raise ValueError("control must be 0 or 1")
    if root_cause is None and control is None:
        raise ValueError("give a root_cause (incidents) or control (controls) verdict")
    reviews = load_reviews(path)
    verdict = {k: v for k, v in {"root_cause": root_cause, "control": control}.items() if v is not None}
    verdict.update(note=note, reviewed_by=reviewed_by, reviewed_at=str(today or date.today()))
    reviews[review_key(investigation_id, production)] = verdict
    header = ("# incidents/eval/reviews.yml: the owner's verdicts on flagged runs (Phase 9, A5), by investigation id.\n"
              "# They override the automatic root_cause / control score; both stay in the scores.\n")
    ordered = dict(sorted(reviews.items(), key=lambda item: str(item[0])))
    path.write_text(header + yaml.safe_dump(ordered, sort_keys=False, allow_unicode=True),
                    encoding="utf-8")
    return verdict


def apply_review(score: Score, reviews: dict[int, dict]) -> Score:
    key = review_key(score.investigation_id, score.set == "production") if score.investigation_id else None
    review = reviews.get(key) if key is not None else None
    if review:
        score.review = review
        for key in ("root_cause", "control"):
            if key in review:
                score.final[key] = review[key]
    return score


# ---------------------------------------------------------------------------
# A whole evaluation folder
# ---------------------------------------------------------------------------
def ground_truth_name(files: list[str]) -> str | None:
    """The incident named in the run's -start.json ground-truth file (read here, after the run)."""
    for name in files:
        if name.endswith("-start.json") and (GROUND_TRUTH_DIR / name).exists():
            return json.loads((GROUND_TRUTH_DIR / name).read_text(encoding="utf-8")).get("name")
    return None


def score_folder(folder: Path, store, keys: Keys, reviews: dict | None = None) -> list[Score]:
    reviews = load_reviews() if reviews is None else reviews
    scores = []
    for path in sorted(folder.glob("[0-9][0-9][0-9]-*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        if record.get("outcome") not in ("done", "atlas_failed"):
            continue                                                  # stopped runs aren't scored
        investigation = record.get("investigation_id")
        stored = store.diagnosis(investigation) if investigation else None
        tool_map = store.tool_names(investigation) if investigation else {}
        score = score_run(record, stored, tool_map, keys, ground_truth_name(record.get("ground_truth_files") or []))
        scores.append(apply_review(score, reviews))
    (folder / "scores.json").write_text(json.dumps([asdict(s) for s in scores], indent=2, default=str), encoding="utf-8")
    return scores


def flagged(scores: list[Score]) -> list[Score]:
    """Runs waiting for the owner: flagged and not reviewed yet."""
    return [s for s in scores if s.flags and not s.review]
