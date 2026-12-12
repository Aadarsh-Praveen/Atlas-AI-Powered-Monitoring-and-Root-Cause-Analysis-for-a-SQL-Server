"""The single Database Investigator (Phase 6), on the shared agent engine (Phase 7).

    symptom or alert + time window
      -> one agent with every offered tool -> ... -> submit_diagnosis
      -> the diagnosis is validated (schema + every evidence item cites a real tool call)
         and stored.

Since Phase 7 it runs on atlas/agents/engine.py (the same loop the team uses), and stays
as the single-agent baseline: `atlas investigate --single` (Phase 9 compares it with the
team). Behaviour unchanged from Phase 6.

Also here, shared with the team (atlas/agents/team.py): the incident, alert parsing, the
diagnosis schema and its check, and recording an investigation's start and end.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import jsonschema

from atlas.agents.engine import (MAX_SUBMIT_ATTEMPTS, Agent, CallBook, Ledger, Recorder, schema_problems,  # noqa: F401
                                 run_agent)
from atlas.agents.model import error_detail
from atlas.common.store import store as store_module
from atlas.common.store.cost import price_for

AGENTS_DIR = Path(__file__).resolve().parent
PROMPTS_DIR = AGENTS_DIR / "prompts"
PROMPT_FILE = PROMPTS_DIR / "investigator.md"
SCHEMA_FILE = AGENTS_DIR / "diagnosis.schema.json"
DIAGNOSIS_SCHEMA_VERSION = "1.1"
SUBMIT = "submit_diagnosis"


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------
@dataclass
class Incident:
    symptom: str
    window_start: datetime
    window_end: datetime
    environment: str = "local"
    source: str = "symptom"                 # or "alert"
    alert_payload: dict | None = None
    routine: bool = False                   # the routine-check budget profile (team.ROUTINE); only an explicit flag sets it


def incident_from_alert(payload: dict, environment: str, now: datetime | None = None) -> Incident:
    """An Azure Monitor alert (common alert schema, JSON) -> an Incident. Window: from
    an hour before it fired to 15 minutes after (or now, if that's sooner)."""
    try:
        essentials = payload["data"]["essentials"]
        fired = datetime.fromisoformat(essentials["firedDateTime"].replace("Z", "+00:00"))
    except (KeyError, TypeError, ValueError):
        raise ValueError("not an Azure Monitor common-schema alert (data.essentials.firedDateTime missing)") from None
    now = now or datetime.now(timezone.utc)
    symptom = (f"Alert '{essentials.get('alertRule', '?')}' ({essentials.get('severity', '?')}) fired at "
               f"{fired.isoformat()}: {essentials.get('description') or 'no description'}")
    return Incident(symptom=symptom, window_start=fired - timedelta(hours=1),
                    window_end=min(fired + timedelta(minutes=15), now), environment=environment,
                    source="alert", alert_payload=payload)


def load_prompt(path: Path = PROMPT_FILE) -> tuple[str, str]:
    """(prompt text as SENT, version from its first line). HTML comments (the version
    line, editing notes for maintainers) are stripped: they're not for the model."""
    text = path.read_text(encoding="utf-8")
    match = re.search(r"prompt_version:\s*([\w.\-]+)", text.splitlines()[0])
    if not match:
        raise ValueError(f"{path} must start with <!-- prompt_version: ... -->")
    return re.sub(r"<!--.*?-->\s*", "", text, flags=re.S).strip(), match.group(1)


def load_schema() -> dict:
    schema = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))
    schema.pop("$comment", None)                      # documentation, not something the model needs
    return schema


def submit_tool(schema: dict) -> dict:
    return {"name": SUBMIT, "input_schema": schema,
            "description": "Finish the investigation: submit the diagnosis. Call exactly once, when one "
                           "explanation fits all the evidence (or when told the budget is nearly spent). "
                           "Every evidence item cites the tool call that showed it by its call number, shown at "
                           "the top of each tool result (e.g. \"#3\")."}


def first_message(incident: Incident, max_tool_calls, max_tokens, max_cost, finish: str = SUBMIT) -> str:
    return (f"Investigate this problem on ShopLite's {'production' if incident.environment == 'prod' else 'LOCAL test'} "
            f"SQL Server.\n\nSymptom: {incident.symptom}\n"
            f"Time window (UTC): {incident.window_start.isoformat(timespec='seconds')} to "
            f"{incident.window_end.isoformat(timespec='seconds')}\n"
            f"Current time (UTC): {datetime.now(timezone.utc).isoformat(timespec='seconds')}\n\n"
            f"Budget for this investigation: at most {max_tool_calls} tool calls, "
            f"{max_tokens} tokens, ${max_cost}. Spend calls on evidence that discriminates "
            f"between explanations. Finish by calling {finish}.")


# ---------------------------------------------------------------------------
# The diagnosis check (shared with the team's commander)
# ---------------------------------------------------------------------------
def _book(calls) -> CallBook:
    if isinstance(calls, CallBook):
        return calls
    book = CallBook()
    for call in calls:
        book.add(call[0], call[1], call[2] if len(call) > 2 else "investigator")
    return book


def resolve_ref(ref, calls) -> str | None:
    """An evidence reference -> the real tool_use_id (exact id or call number), or None."""
    return _book(calls).resolve(ref)


def diagnosis_problems(diagnosis: dict, schema: dict, calls) -> list[str]:
    """Why a submitted diagnosis is rejected ([] = accepted). Each problem says what to change.
    calls: a CallBook, or [(tool_use_id, tool name), ...] in call order."""
    problems = schema_problems(diagnosis, schema)
    evidence = diagnosis.get("evidence") if isinstance(diagnosis, dict) else None
    return problems + _book(calls).citation_problems(evidence, "evidence")


def resolved(diagnosis: dict, calls) -> dict:
    """The accepted diagnosis with each evidence reference replaced by the real id (cited_as kept)."""
    out = json.loads(json.dumps(diagnosis))
    out["evidence"] = _book(calls).resolved(out.get("evidence") or [])
    return out


# ---------------------------------------------------------------------------
# An investigation's record (shared with the team)
# ---------------------------------------------------------------------------
@dataclass
class InvestigationResult:
    status: str                      # completed, unreviewed (team), incomplete, failed
    stop_reason: str
    diagnosis: dict | None
    complete: bool
    tool_calls: int
    tokens: int
    cost_usd: Decimal
    investigation_id: int | None = None
    steps: list = field(default_factory=list)
    mode: str = "single"
    prompt_version: str = ""
    error: str | None = None         # why a failed investigation failed (the model service's own words)


def fallback_diagnosis(stop_reason: str, last_text: str, tool_ids: list[str], last_problems: list[str] | None = None,
                       error: str | None = None) -> dict:
    """Atlas's own minimal record when no valid diagnosis was submitted. Not schema-checked.
    error: for a failed run, what failed (error_detail), so the summary says why."""
    why = (f"Cause: {error[:900]}" if error
           else f"The last submission was rejected: {'; '.join(last_problems)[:900]}" if last_problems
           else f"Last reasoning: {last_text[:600] or '(none)'}")
    return {"summary": f"The investigation stopped ({stop_reason}) before the model submitted a valid diagnosis. {why}",
            "root_cause": None, "confidence": "low",
            "evidence": [{"finding": "See the recorded tool calls.", "tool_use_id": i} for i in tool_ids[-3:]],
            "recommended_fix": {"action": "Review the recorded steps, then investigate further by hand.",
                                "risk": "none (no change proposed)"},
            "verify_fix": ["n/a"], "open_questions": ["The root cause wasn't determined within the budget."]}


def record_start(recorder: Recorder, incident: Incident, model, ledger: Ledger, prompt_version: str, mode: str,
                 memory: str = "off", incident_id: int | None = None) -> None:
    profile = "routine" if incident.routine else "full"
    """incident_id: an incident already in the store (the worker's queued one); otherwise one is created."""
    if recorder.conn is None:
        return
    recorder.incident_id = incident_id or store_module.create_incident(
        recorder.conn, environment=incident.environment, source=incident.source, symptom=incident.symptom,
        window_start=incident.window_start, window_end=incident.window_end, alert_payload=incident.alert_payload,
        budget_profile=profile)
    recorder.investigation_id = store_module.start_investigation(
        recorder.conn, incident_id=recorder.incident_id, model_provider=model.provider,
        model_deployment=model.deployment, model_id=ledger.model_id, prompt_version=prompt_version,
        max_tool_calls=ledger.max_tool_calls, max_tokens=ledger.max_tokens, max_cost_usd=ledger.max_cost, mode=mode,
        memory=memory, budget_profile=profile)
    recorder.commit()


def record_finish(recorder: Recorder, status: str, stop_reason: str, diagnosis: dict | None, complete: bool,
                  error: str | None = None) -> None:
    if recorder.conn is None:
        return
    if diagnosis is not None:
        store_module.save_diagnosis(recorder.conn, recorder.investigation_id, schema_version=DIAGNOSIS_SCHEMA_VERSION,
                                    complete=complete, diagnosis=diagnosis)
    store_module.finish_investigation(recorder.conn, recorder.investigation_id, status=status, stop_reason=stop_reason,
                                      error_message=error)
    store_module.set_incident_status(recorder.conn, recorder.incident_id,
                                     {"completed": "diagnosed", "unreviewed": "unreviewed"}.get(status, "incomplete"))
    recorder.commit()


# The engine's generic stop reasons, in an investigation's words.
STOP_REASON = {"finished": "diagnosed", "invalid_output": "invalid_diagnosis"}


# ---------------------------------------------------------------------------
# The single investigator
# ---------------------------------------------------------------------------
def investigate(incident: Incident, settings, model, gateway, conn=None,
                incident_id: int | None = None) -> InvestigationResult:
    prompt, prompt_version = load_prompt()
    schema = load_schema()
    ledger = Ledger(settings.max_tool_calls, settings.max_tokens, settings.max_cost_usd, settings.model_id,
                    settings.price_multiplier)
    price_for(ledger.model_id)                       # refuse an unknown price BEFORE recording anything
    book, recorder = CallBook(), Recorder(conn)
    agent = Agent(name="investigator", prompt=prompt, prompt_version=prompt_version, tools=gateway.definitions(),
                  finish=submit_tool(schema), validate=lambda d: diagnosis_problems(d, schema, book),
                  accept=lambda d: resolved(d, book))
    record_start(recorder, incident, model, ledger, prompt_version, "single", incident_id=incident_id)

    def finish(status, stop_reason, diagnosis, complete, error=None) -> InvestigationResult:
        record_finish(recorder, status, stop_reason, diagnosis, complete, error)
        return InvestigationResult(status, stop_reason, diagnosis, complete, ledger.tool_calls, ledger.tokens,
                                   ledger.cost, recorder.investigation_id, recorder.steps, "single", prompt_version,
                                   error)

    try:
        result = run_agent(agent, first_message(incident, ledger.max_tool_calls, ledger.max_tokens, ledger.max_cost),
                           model, gateway, ledger, book, recorder)
        reason = STOP_REASON.get(result.stop_reason, result.stop_reason)
        if result.output is not None:
            return finish(result.status, reason, result.output, result.complete)
        tool_ids = [i for i, _, _ in book.calls]
        error = "; ".join(result.last_problems)[:2000] if reason == "invalid_diagnosis" else None
        return finish("incomplete", reason,
                      fallback_diagnosis("invalid diagnosis" if reason == "invalid_diagnosis" else reason,
                                         result.last_text, tool_ids, result.last_problems or None), False, error=error)
    except Exception as error:                          # model or store outage: record it, never hide it
        message = error_detail(error)                   # the service's own words; never the request
        try:
            return finish("failed", "error",
                          fallback_diagnosis("error", "", [i for i, _, _ in book.calls], error=message),
                          False, error=message)
        except Exception:
            raise error
