"""The evaluation's commands (Phase 9, decision 1). From the repo root, with the evaluation's own venv:

    incidents/eval/.venv/bin/python -m incidents.eval plan   [pilot|full]
    incidents/eval/.venv/bin/python -m incidents.eval run    pilot|full [--sets core,single,...] [--yes]
    incidents/eval/.venv/bin/python -m incidents.eval score  <run folder>
    incidents/eval/.venv/bin/python -m incidents.eval review <investigation id> --root-cause 0|1|2 --note "..."
                                                             (controls: --control 0|1)
    incidents/eval/.venv/bin/python -m incidents.eval report <run folder>... [--example <investigation id>]...

plan only prints (nothing runs, nothing is spent). run prints the same plan, refuses it over budget,
and asks before starting. score and report read the Atlas store READ-ONLY. review writes only
incidents/eval/reviews.yml.

Exit codes: 0 done; 1 a setting, the catalog or the keys are wrong; 2 refused or stopped early
(over budget, not confirmed, or the runner stopped on a dirty system).
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

from incidents.eval import catalog as catalog_module
from incidents.eval import keys as keys_module
from incidents.eval import plan as plan_module
from incidents.eval import report as report_module
from incidents.eval import scorer
from incidents.eval import settings as settings_module
from incidents.eval.runner import AtlasProcess, InjectorProcess, Runner
from incidents.eval.store import StoreReader

SETS = ("pilot", "core", "single", "notes_off", "alert", "control")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m incidents.eval", description="Atlas's evaluation (Phase 9).")
    sub = p.add_subparsers(dest="command", required=True)

    plan = sub.add_parser("plan", help="print the run list and its estimated cost (runs nothing)")
    plan.add_argument("kind", nargs="?", default="pilot", choices=("pilot", "full"))
    plan.add_argument("--sets", help="only these sets, comma-separated: " + ", ".join(SETS))

    run = sub.add_parser("run", help="run a plan: inject, investigate, revert, record")
    run.add_argument("kind", choices=("pilot", "full"))
    run.add_argument("--sets", help="only these sets, comma-separated: " + ", ".join(SETS))
    run.add_argument("--yes", action="store_true", help="don't ask before starting")

    score = sub.add_parser("score", help="score a run folder (writes its scores.json)")
    score.add_argument("folder", type=Path)

    review = sub.add_parser("review", help="record your verdict on a flagged run")
    review.add_argument("investigation_id", type=int)
    verdict = review.add_mutually_exclusive_group(required=True)
    verdict.add_argument("--root-cause", type=int, choices=(0, 1, 2))
    verdict.add_argument("--control", type=int, choices=(0, 1))
    review.add_argument("--note", required=True, help="why: kept next to the automatic score")

    report = sub.add_parser("report", help="write results/<date>.md and the public summary")
    report.add_argument("folders", type=Path, nargs="+")
    report.add_argument("--example", type=int, action="append", default=[],
                        help="an investigation id to show in the public summary (repeat for more)")
    return p


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")                  # UTC, like every date here


def _planned(cat, kind: str, sets: str | None) -> list:
    runs = plan_module.build(cat, kind)
    if sets:
        wanted = {s.strip() for s in sets.split(",") if s.strip()}
        unknown = wanted - set(SETS)
        if unknown:
            raise ValueError(f"unknown set(s): {', '.join(sorted(unknown))} (known: {', '.join(SETS)})")
        runs = [r for r in runs if r.set in wanted]
    if not runs:
        raise ValueError("the plan is empty")
    return runs


def _estimate(s, store, runs):
    """Past averages from the store when it's configured (else the caps), and the printed plan."""
    averages = {}
    if store is not None:
        try:
            averages = store.cost_averages(s.environment)
        except Exception as error:                                          # noqa: BLE001 - say why, use the caps
            print(f"(Couldn't read past costs from the store, so the estimate uses the caps: {error})")
    est = plan_module.estimate(runs, averages, {"team": s.team_cap_usd, "single": s.single_cap_usd})
    print(plan_module.describe(runs, est, s.budget_usd))
    return est


def main(argv=None, environ=None, load_files: bool = True, store=None, ask=input) -> int:
    args = _parser().parse_args(argv)
    try:
        s = settings_module.load(environ, load_files=load_files)
        if store is None and s.store_url:
            store = StoreReader(s.store_url)

        if args.command in ("plan", "run"):
            cat = catalog_module.load()
            runs = _planned(cat, args.kind, args.sets)
            est = _estimate(s, store, runs)
            try:
                plan_module.check_budget(est, s.budget_usd)
            except plan_module.OverBudget as error:
                print(f"\nREFUSED: {error}")
                return 2
            if args.command == "plan":
                return 0
            if store is None:
                raise settings_module.SettingsError("run needs the Atlas store (ATLAS_STORE_HOST, _USER, _PASSWORD) "
                                                    "to read each investigation's status and cost")
            if not args.yes and ask(f"\nStart these {len(runs)} runs? [y/N] ").strip().lower() != "y":
                print("Not started.")
                return 2
            label = args.kind + (f"-{args.sets.replace(',', '-')}" if args.sets else "")
            summary = Runner(cat, s, InjectorProcess(s.injector_python), AtlasProcess(s), store).run(runs, label)
            print(f"\nNext: python -m incidents.eval score {summary.folder}")
            return 2 if summary.stopped else 0

        if args.command == "score":
            if store is None:
                raise settings_module.SettingsError("score needs the Atlas store (ATLAS_STORE_HOST, _USER, _PASSWORD)")
            keys = keys_module.load(catalog_module.load())
            scores = scorer.score_folder(args.folder, store, keys, scorer.load_reviews(scorer.REVIEWS_FILE))
            for sc in scores:
                value = sc.final["root_cause"] if sc.scenario else f"control {sc.final['control']}"
                print(f"{sc.run_id:38}  {value!s:10}  {'; '.join(sc.flags)}")
            waiting = scorer.flagged(scores)
            print(f"\n{len(scores)} run(s) scored -> {args.folder / 'scores.json'}. "
                  f"{len(waiting)} flagged and waiting for your review.")
            for sc in waiting:
                print(f"  investigation {sc.investigation_id} ({sc.run_id}): {'; '.join(sc.flags)}")
            return 0

        if args.command == "review":
            verdict = scorer.record_review(args.investigation_id, root_cause=args.root_cause, control=args.control,
                                           note=args.note, path=scorer.REVIEWS_FILE, today=_today())
            print(f"Recorded for investigation {args.investigation_id}: {verdict}")
            return 0

        if args.command == "report":
            rows = report_module.load_rows(args.folders, scorer.load_reviews(scorer.REVIEWS_FILE), store)
            examples = {}
            for investigation_id in args.example:
                if store is None:
                    raise settings_module.SettingsError("--example needs the Atlas store, to read Atlas's own words")
                examples[investigation_id] = store.diagnosis(investigation_id)
            report_path, summary_path = report_module.write(rows, _today(), s.dashboard_url, examples,
                                                             report_module.RESULTS_DIR)
            print(f"Report: {report_path}\nPublic summary: {summary_path}")
            if scorer.flagged([r.score for r in rows]):
                print("Provisional: some flagged runs still wait for your review (see the report's last section).")
            return 0
    except (settings_module.SettingsError, catalog_module.CatalogError, keys_module.KeyError_,
            report_module.ReportError, ValueError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
