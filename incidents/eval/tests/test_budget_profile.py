"""The evaluation always runs Atlas on the FULL budget (2026-12-12): it never asks for the routine-check
profile, records which profile each investigation ran on, and flags a routine run (started some other
way, so not comparable). No Atlas, no store, no injector.

    incidents/eval/.venv/bin/python -m pytest incidents/eval/tests -q     (from the repo root)
"""

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from incidents.eval import catalog, keys as keys_module, plan, runner, scorer
from incidents.eval import settings as eval_settings
from incidents.eval.tests.test_runner import FakeInjector, make, setup  # noqa: F401 (setup: the fixture)
from incidents.eval.tests.test_scorer import TOOLS, diagnosis, record

EVAL_DIR = Path(__file__).resolve().parents[1]
WHEN = datetime(2026, 12, 12, 14, 0, tzinfo=timezone.utc)


def test_the_harness_never_asks_for_the_routine_profile(monkeypatch):
    s = eval_settings.load(environ={}, load_files=False)
    atlas = runner.AtlasProcess(s)
    sent = []
    monkeypatch.setattr(runner.subprocess, "run", lambda cmd, **kw: sent.append(cmd) or
                        type("Done", (), {"stdout": "Report: atlas/reports/7.md\n", "stderr": "", "returncode": 0})())
    for run in plan.build(catalog.load(), "full"):
        if run.input == "symptom":
            atlas.investigate(run, WHEN, WHEN)
    assert sent and not any("--routine" in cmd for cmd in sent)
    # ...and nothing in the harness's own code can send it (the alert body, an extra argument, ...)
    for path in EVAL_DIR.glob("*.py"):
        code = path.read_text(encoding="utf-8")
        assert "--routine" not in code and not re.search(r"""["']routine["']\s*:\s*(True|true|1)\b""", code), path.name


def test_the_profile_is_recorded_and_a_routine_run_is_flagged(setup):  # noqa: F811
    class Store:
        def investigation(self, investigation_id):
            return {"investigation_id": investigation_id, "status": "completed", "cost_usd": 0.4,
                    "tool_calls": 9, "budget_profile": "full"}
    r, _, _ = make(setup, store=Store())
    summary = r.run(plan.build(catalog.load(), "pilot")[:1], "pilot")
    saved = json.loads(next(summary.folder.glob("001-*.json")).read_text())
    assert saved["budget_profile"] == "full"

    keys = keys_module.load(catalog.load())
    good = diagnosis("Sleeping SSMS session 67 holds locks on dbo.inventory (head blocker).")
    assert "routine_budget" not in scorer.score_run(dict(record(), budget_profile="full"), good, TOOLS, keys).flags
    flagged = scorer.score_run(dict(record(), budget_profile="routine"), good, TOOLS, keys)
    assert "routine_budget" in flagged.flags and scorer.flagged([flagged]) == [flagged]
