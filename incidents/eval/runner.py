"""The runner (Phase 9, A4): one planned run after another, each the same way.

    preflight (nothing active, nothing left over) -> inject -> [run the local ETL] -> warm-up ->
    Atlas investigates (a separate process; memory off; the notes hidden for notes-off runs) ->
    revert (stop the injector) -> verify clean -> record

Any preflight or revert failure STOPS the evaluation: a dirty system would contaminate the next
run. An Atlas failure (no investigation) is recorded and the evaluation goes on. A run never starts
when its worst case (the per-run cap) could take the spend over the budget, counting what the
evaluation folder already spent when a later command continues it (`run --folder`).

Production runs aren't driven from here: they happen through the hosted path during a game day, and
hosted_record() writes their run records afterwards (`record`), so they're scored like local ones.

Atlas and the injector run as their own processes with their own environments; the evaluation
reads Atlas's results from the store afterwards (store.py). Nothing here is importable by Atlas,
and Atlas gets nothing from here but its input and a few settings (memory off, notes hidden).
"""

from __future__ import annotations

import json
import os
import re
import shlex
import signal
import subprocess
import time
import urllib.request
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from incidents.eval.catalog import Catalog
from incidents.eval.plan import PlannedRun
from incidents.eval.settings import DIAGNOSTIC_NOTES, REPO_ROOT

GROUND_TRUTH_DIR = REPO_ROOT / "incidents" / ".ground-truth"
REPORT_ID = re.compile(r"Report:\s.*?/(\d+)\.md\s*$", re.M)
ATLAS_TIMEOUT_S = 40 * 60
START_GRACE_S = 15                   # an injector that refuses to start exits within this
REVERT_TIMEOUT_S = 5 * 60


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# The parts the runner drives (real ones here; fakes in the tests)
# ---------------------------------------------------------------------------
@dataclass
class AtlasOutcome:
    investigation_id: int | None
    exit_code: int | None
    output_tail: str = ""
    incident_id: int | None = None       # alert runs: the incident atlas-api queued
    error: str | None = None


class InjectorProcess:
    """incidents/injector.py, as a separate process (its own venv and settings)."""

    def __init__(self, python: str):
        self.python = python

    def _cmd(self, *args) -> list[str]:
        return [self.python, str(REPO_ROOT / "incidents" / "injector.py"), *args]

    def status(self) -> tuple[bool, str]:
        done = subprocess.run(self._cmd("status"), cwd=REPO_ROOT, capture_output=True, text=True, timeout=120)
        text = (done.stdout + done.stderr).strip()
        clean = (done.returncode == 0 and "Active incident: none recorded" in text
                 and "No persistent incident changes found" in text)
        return clean, text

    def start(self, name: str, minutes: int, interactive: bool):
        # Interactive (assisted) incidents keep the terminal's input so the person can answer the prompt.
        return subprocess.Popen(self._cmd("start", name, "--minutes", str(minutes)), cwd=REPO_ROOT,
                                stdin=None if interactive else subprocess.DEVNULL, text=True)

    def stop(self, process) -> int | None:
        """Ctrl+C for the injector: it reverts, then exits."""
        if process.poll() is None:
            process.send_signal(signal.SIGINT)
        try:
            return process.wait(timeout=REVERT_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            return None


class AtlasProcess:
    """Atlas, as a separate process: `atlas investigate`, or the webhook + worker for alert runs."""

    def __init__(self, settings):
        self.s = settings

    def _env(self, run: PlannedRun) -> dict:
        env = dict(os.environ)
        env["ATLAS_MEMORY"] = "off"                                   # no run learns from another (A1)
        env["ATLAS_KNOWLEDGE_EXCLUDE"] = "" if run.notes else DIAGNOSTIC_NOTES
        return env

    def investigate(self, run: PlannedRun, since: datetime, until: datetime) -> AtlasOutcome:
        cmd = [self.s.atlas_python, "-m", "atlas", "investigate", "--symptom", run.phrasing,
               "--since", since.isoformat(), "--until", until.isoformat()]
        if run.mode == "single":
            cmd.append("--single")
        try:
            done = subprocess.run(cmd, cwd=REPO_ROOT, env=self._env(run), capture_output=True, text=True,
                                  timeout=ATLAS_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            return AtlasOutcome(None, None, error=f"no result within {ATLAS_TIMEOUT_S // 60} minutes")
        match = REPORT_ID.search(done.stdout)
        tail = (done.stdout + done.stderr)[-1500:]
        return AtlasOutcome(int(match.group(1)) if match else None, done.returncode, tail,
                            error=None if match else "no investigation id in Atlas's output")

    def alert(self, run: PlannedRun, rule: str, fired: datetime, store) -> AtlasOutcome:
        """A synthetic common-schema alert through the real path: local atlas-api, then the worker."""
        if not self.s.webhook_token:
            return AtlasOutcome(None, None, error="ATLAS_WEBHOOK_TOKEN isn't set (local atlas-api, token mode)")
        payload = {"schemaId": "azureMonitorCommonAlertSchema", "data": {"essentials": {
            "alertId": f"/eval/{uuid.uuid4()}", "alertRule": rule, "severity": "Sev2", "monitorCondition": "Fired",
            "firedDateTime": fired.isoformat().replace("+00:00", "Z"), "description": run.phrasing}}}
        request = urllib.request.Request(f"{self.s.api_url}/alerts", data=json.dumps(payload).encode(), method="POST",
                                         headers={"Content-Type": "application/json",
                                                  "X-Atlas-Webhook-Token": self.s.webhook_token})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                answer = json.loads(response.read())
        except Exception as error:                                   # noqa: BLE001: recorded, not raised
            return AtlasOutcome(None, None, error=f"atlas-api didn't accept the alert: {error}")
        if answer.get("action") != "queued":
            return AtlasOutcome(None, None, incident_id=answer.get("incident_id"),
                                error=f"atlas-api answered {answer.get('action')!r}, not 'queued' (an open incident for "
                                      f"{rule} already exists?)")
        try:
            done = subprocess.run([self.s.atlas_python, "-m", "atlas.api.worker", "--drain"], cwd=REPO_ROOT,
                                  env=self._env(run), capture_output=True, text=True, timeout=ATLAS_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            return AtlasOutcome(None, None, incident_id=answer["incident_id"], error="the worker didn't finish")
        investigation = store.latest_for_incident(answer["incident_id"])
        return AtlasOutcome(investigation, done.returncode, (done.stdout + done.stderr)[-1500:],
                            incident_id=answer["incident_id"],
                            error=None if investigation else "the worker left no investigation for the incident")


# ---------------------------------------------------------------------------
# One evaluation
# ---------------------------------------------------------------------------
@dataclass
class RunRecord:
    run: dict
    started_at: str
    injected_at: str | None = None
    atlas_started_at: str | None = None
    atlas_finished_at: str | None = None
    reverted_at: str | None = None
    window: dict = field(default_factory=dict)
    investigation_id: int | None = None
    incident_id: int | None = None
    atlas_exit_code: int | None = None
    status: str | None = None
    cost_usd: str | None = None
    ground_truth_files: list = field(default_factory=list)
    outcome: str = "pending"                # done | atlas_failed | preflight_failed | inject_failed | revert_failed
    notes: list = field(default_factory=list)
    tool_calls: int | None = None
    environment: str = "local"              # local | production (a hosted run, written by `record`)
    budget_profile: str | None = None       # full (always, from here) | routine (only if someone asked for it)


# ---------------------------------------------------------------------------
# An evaluation folder: what earlier commands left in it
# ---------------------------------------------------------------------------
RECORD_GLOB = "[0-9][0-9][0-9]-*.json"


@dataclass
class FolderState:
    spent: Decimal                          # every recorded run's cost, whatever its outcome
    run_ids: set                            # run ids already recorded (never run twice in one folder)
    investigation_ids: set
    last_index: int                         # the next record is last_index + 1


def folder_state(folder: Path | None) -> FolderState:
    state = FolderState(Decimal("0"), set(), set(), 0)
    if folder is None or not folder.is_dir():
        return state
    for path in sorted(folder.glob(RECORD_GLOB)):
        record = json.loads(path.read_text(encoding="utf-8"))
        state.last_index = max(state.last_index, int(path.name[:3]))
        state.run_ids.add(record.get("run", {}).get("run_id"))
        if record.get("investigation_id"):
            state.investigation_ids.add(record["investigation_id"])
        if record.get("cost_usd") not in (None, "None"):
            state.spent += Decimal(record["cost_usd"])
    return state


def write_record(folder: Path, index: int, record: RunRecord) -> Path:
    path = folder / f"{index:03d}-{record.run['run_id']}.json"
    path.write_text(json.dumps(asdict(record), indent=2, default=str), encoding="utf-8")
    return path


def hosted_record(stored: dict, scenario: str | None, notes: bool) -> RunRecord:
    """A production run's record, from its investigation in the store (StoreReader.investigation()).
    scenario None: a control. The hosted path is alert-shaped; the alert's own text isn't known here."""
    run = {"run_id": f"prod-{scenario or 'control'}-{stored['mode']}-{stored['investigation_id']}",
           "set": "production", "scenario": scenario, "mode": stored["mode"], "notes": notes, "input": "alert",
           "phrasing": "(the hosted alert)", "local": "production"}
    started, finished = stored.get("started_at"), stored.get("finished_at")
    record = RunRecord(run=run, started_at=str(started.isoformat() if started else ""),
                       atlas_started_at=started.isoformat() if started else None,
                       atlas_finished_at=finished.isoformat() if finished else None,
                       investigation_id=stored["investigation_id"], incident_id=stored.get("incident_id"),
                       status=stored.get("status"), tool_calls=stored.get("tool_calls"),
                       budget_profile=stored.get("budget_profile"),
                       cost_usd=str(stored["cost_usd"]) if stored.get("cost_usd") is not None else None,
                       outcome="done", environment="production")
    if stored.get("memory") != "off":
        record.notes.append(f"memory was {stored.get('memory')!r}: this run may have learned from earlier ones")
    return record


@dataclass
class Summary:
    folder: Path
    completed: int
    spent: Decimal
    stopped: str | None                     # why the evaluation stopped early, or None


class Runner:
    def __init__(self, catalog: Catalog, settings, injector, atlas, store, sleep=time.sleep, clock=utcnow,
                 say=print):
        self.catalog, self.s = catalog, settings
        self.injector, self.atlas, self.store = injector, atlas, store
        self.sleep, self.clock, self.say = sleep, clock, say
        self.caps = {"team": settings.team_cap_usd, "single": settings.single_cap_usd}

    def run(self, runs: list[PlannedRun], label: str = "eval", folder: Path | None = None) -> Summary:
        """folder: an evaluation folder to continue (its spend counts against the budget); None: a new one."""
        now = self.clock()
        if folder is None:
            folder = self.s.runs_dir / now.strftime("%Y-%m-%d") / f"{now.strftime('%H%M%S')}-{label}"
        state = folder_state(folder)
        again = sorted(r.run_id for r in runs if r.run_id in state.run_ids)
        if again:
            raise ValueError(f"{folder} already has: {', '.join(again)}. Choose other sets, or a new folder.")
        folder.mkdir(parents=True, exist_ok=True)
        plan_file = folder / ("plan.json" if not (folder / "plan.json").exists()
                              else f"plan-{now.strftime('%H%M%S')}-{label}.json")
        plan_file.write_text(json.dumps([asdict(r) for r in runs], indent=2), encoding="utf-8")
        spent, completed = state.spent, 0                          # spent: the whole folder, not just this command
        if spent:
            self.say(f"Continuing {folder}: ${spent:.2f} already spent there.")
        for number, run in enumerate(runs, start=1):
            index = state.last_index + number
            cap = Decimal(self.caps[run.mode])
            if spent + cap > self.s.budget_usd:
                return self._stop(folder, completed, spent,
                                  f"budget: ${spent:.2f} spent; run {number} could cost up to ${cap:.2f} "
                                  f"(budget ${self.s.budget_usd:.2f})")
            self.say(f"[{number}/{len(runs)}] {run.run_id}: {run.phrasing}")
            record = self._one(run)
            write_record(folder, index, record)
            if record.cost_usd:
                spent += Decimal(record.cost_usd)
            if record.outcome in ("preflight_failed", "inject_failed", "revert_failed"):
                return self._stop(folder, completed, spent, f"{record.outcome} in {run.run_id}: {record.notes[-1]}")
            completed += 1
            self.say(f"      -> {record.outcome}, investigation {record.investigation_id}, {record.status}, "
                     f"${record.cost_usd or '0'} (total ${spent:.2f})")
        return self._stop(folder, completed, spent, None)

    def _stop(self, folder, completed, spent, reason) -> Summary:
        summary = Summary(folder, completed, spent, reason)
        (folder / "summary.json").write_text(json.dumps(asdict(summary), indent=2, default=str), encoding="utf-8")
        self.say(f"{'STOPPED: ' + reason if reason else 'Finished'}. {completed} run(s), ${spent:.2f}. Records: {folder}")
        return summary

    def _one(self, run: PlannedRun) -> RunRecord:
        record = RunRecord(run=asdict(run), started_at=self.clock().isoformat())
        clean, text = self.injector.status()
        if not clean:
            record.outcome = "preflight_failed"
            record.notes.append("the system isn't clean before the run (injector status):\n" + text[-800:])
            return record

        scenario = self.catalog.incidents.get(run.scenario) if run.scenario else None
        window_minutes = scenario.window if scenario else self.catalog.control_window
        process = None
        try:
            if scenario:
                if scenario.local == "assisted":
                    self.say("      This incident needs you: answer the injector's prompts in this terminal.")
                injected = self.clock()
                process = self.injector.start(scenario.name, scenario.minutes, scenario.local == "assisted")
                self.sleep(START_GRACE_S)
                if process.poll() is not None:
                    record.outcome = "inject_failed"
                    record.notes.append(f"the injector exited ({process.returncode}) before the warm-up ended")
                    process = None
                    return record
                record.injected_at = injected.isoformat()
                if scenario.after_start == "run_etl":
                    etl = subprocess.run(shlex.split(self.s.etl_command), cwd=REPO_ROOT, capture_output=True,
                                         text=True, timeout=900)
                    record.notes.append(f"local ETL exit code {etl.returncode} (a failure is the point)")
                self.sleep(max(scenario.warmup * 60 - START_GRACE_S, 0))
                if process.poll() is not None:
                    record.outcome = "inject_failed"
                    record.notes.append(f"the injector exited ({process.returncode}) during the warm-up")
                    process = None
                    return record

            until = self.clock()
            since = until - timedelta(minutes=window_minutes)
            record.window = {"since": since.isoformat(), "until": until.isoformat()}
            record.atlas_started_at = until.isoformat()
            if run.input == "alert":
                outcome = self.atlas.alert(run, scenario.alert, until, self.store)
            else:
                outcome = self.atlas.investigate(run, since, until)
            record.atlas_finished_at = self.clock().isoformat()
            record.investigation_id, record.incident_id = outcome.investigation_id, outcome.incident_id
            record.atlas_exit_code = outcome.exit_code
            if outcome.error:
                record.notes.append(outcome.error)
        finally:
            if process is not None:
                exit_code = self.injector.stop(process)
                record.reverted_at = self.clock().isoformat()
                if exit_code != 0:
                    record.notes.append(f"the injector's revert ended with {exit_code}")

        if scenario:
            clean, text = self.injector.status()
            if not clean:
                record.outcome = "revert_failed"
                record.notes.append("the system isn't clean after the revert (injector status):\n" + text[-800:])
                return record
            record.ground_truth_files = self._ground_truth_since(record.injected_at)

        if record.investigation_id:
            stored = self.store.investigation(record.investigation_id) or {}
            record.status = stored.get("status")
            record.cost_usd = str(stored.get("cost_usd")) if stored.get("cost_usd") is not None else None
            record.tool_calls = stored.get("tool_calls")
            record.incident_id = record.incident_id or stored.get("incident_id")
            record.budget_profile = stored.get("budget_profile")
            record.outcome = "done"
        else:
            record.outcome = "atlas_failed"
        return record

    @staticmethod
    def _ground_truth_since(injected_at: str | None) -> list[str]:
        """The ground-truth files the injector wrote for this run: names only (the scorer reads them later)."""
        if not injected_at or not GROUND_TRUTH_DIR.is_dir():
            return []
        since = datetime.fromisoformat(injected_at).timestamp() - 5
        return sorted(str(p.relative_to(GROUND_TRUTH_DIR)) for p in GROUND_TRUTH_DIR.glob("*/*.json")
                      if p.stat().st_mtime >= since)
