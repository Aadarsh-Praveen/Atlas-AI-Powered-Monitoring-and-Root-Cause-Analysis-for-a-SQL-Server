"""The Assistant: the dashboard's chat (Phase 8, A4).

It answers questions about Atlas's STORED work (incidents, investigations, the evidence, the
auditor's review) and ShopLite's knowledge, with citations. No live data: atlas-api, where it
runs, holds no SQL, ADX or vendor secrets (Phase 7's least privilege). Live questions go through
"Investigate now".

    the Assistant = prompts/assistant.md + its tools + answer.schema.json, on the shared engine:
      read_investigation, read_step   local readers of the store, limited to the conversation's scope
      knowledge_search, knowledge_read, similar_past_incidents   the same tools the team uses

Limits, per message (Phase 8 decision 1): about `chat_max_rounds` tool rounds (then the answer
is forced), `chat_message_max_cost_usd` (less if the conversation's budget has less left), and
`chat_timeout_seconds` of wall clock: no model turn starts without TURN_ALLOWANCE seconds left
(the chat's model client gives up on one call after that long), so an answer arrives inside the
dashboard's wait, or a plain "ran out of time" does.

An answer is accepted only if every citation resolves: a step of an investigation in scope, a
knowledge file Atlas may read, or a past investigation of the same environment.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from atlas.agents.engine import Agent, CallBook, Ledger, Recorder, run_agent
from atlas.agents.investigator import load_prompt
from atlas.agents.team import schema_problems, tools_for
from atlas.common.store.cost import price_for

AGENTS_DIR = Path(__file__).resolve().parent
PROMPT_FILE = AGENTS_DIR / "prompts" / "assistant.md"
SCHEMA_FILE = AGENTS_DIR / "answer.schema.json"
ANSWER_SCHEMA_VERSION = "1.0"
SUBMIT = "submit_answer"

MAX_OUTPUT_TOKENS = 1500            # a short answer; also what makes a $0.10 message afford tool rounds
TURN_ALLOWANCE = 30                 # seconds: the chat model client's per-call timeout
MAX_TOKENS = 200_000                # per message (the dollar cap binds first)
HISTORY_TURNS = 6                   # earlier questions and answers shown again
STEP_LIST_LIMIT = 300               # steps listed by read_investigation
STEP_TEXT_LIMIT = 6000              # characters of one step's result shown by read_step
STORED_STEP_CHARS = 2000            # characters of each result kept in chat_turns.steps
STEP_REF = re.compile(r"^\s*(\d+)\s*/\s*(\d+)\s*$")

MESSAGES = {
    "timeout": "The Assistant ran out of time ({seconds} s) before answering. Ask a narrower question, or try again.",
    "budget": "The Assistant reached this message's budget (${budget}) before answering. Ask a narrower question.",
    "invalid": "The Assistant couldn't give an answer whose citations check out. Try rephrasing the question.",
    "failed": "The Assistant failed ({error}). Nothing was changed; try again.",
}


@dataclass(frozen=True)
class Scope:
    """What the conversation may look at: one incident's investigations, or (incident_id None,
    the general chat page) any investigation of this environment."""
    environment: str
    incident_id: int | None = None


@dataclass
class AssistantResult:
    status: str                     # answered, timeout, budget, invalid, failed
    answer: dict | None             # {answer, citations, unknowns}
    message: str | None             # for the person, when there's no answer
    prompt_version: str
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: Decimal = Decimal("0")
    duration_ms: int = 0
    steps: list[dict] = field(default_factory=list)


def load_answer_schema() -> dict:
    schema = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))
    schema.pop("$comment", None)
    return schema


def submit_tool(schema: dict) -> dict:
    return {"name": SUBMIT, "input_schema": schema,
            "description": "Give your answer: plain text, the citations it relies on, and what the record can't tell."}


# ---------------------------------------------------------------------------
# The store, as the Assistant may see it
# ---------------------------------------------------------------------------
class Reader:
    """Reads through `records` (an object with investigation(id), steps(id) and incident(id):
    the store in atlas-api, a fake in tests), refusing anything outside the scope."""

    def __init__(self, records, scope: Scope):
        self.records, self.scope = records, scope
        self._steps: dict[int, list[dict]] = {}

    def allowed(self, investigation_id: int) -> dict | None:
        row = self.records.investigation(investigation_id)
        if row is None or row.get("environment") != self.scope.environment:
            return None
        if self.scope.incident_id is not None and row.get("incident_id") != self.scope.incident_id:
            return None
        return row

    def steps(self, investigation_id: int) -> list[dict]:
        if investigation_id not in self._steps:
            self._steps[investigation_id] = self.records.steps(investigation_id)
        return self._steps[investigation_id]

    # -- the two tools --
    def read_investigation(self, arguments: dict) -> tuple[str, bool]:
        number = arguments.get("investigation_id")
        row = self.allowed(number) if isinstance(number, int) else None
        if row is None:
            return self._refused(number), True
        steps = [{"ref": f"{number}/{s['seq']}", "agent": s.get("agent"), "kind": s.get("kind"),
                  "tool": s.get("tool_name"), "error": bool(s.get("error"))}
                 for s in self.steps(number)[:STEP_LIST_LIMIT]]
        shown = {k: row.get(k) for k in ("investigation_id", "incident_id", "status", "stop_reason", "mode",
                                          "prompt_version", "tool_calls", "cost_usd", "started_at", "finished_at",
                                          "symptom")}
        shown["diagnosis"] = row.get("diagnosis")
        shown["steps"] = steps
        return json.dumps(shown, default=str), False

    def read_step(self, arguments: dict) -> tuple[str, bool]:
        number, seq = arguments.get("investigation_id"), arguments.get("seq")
        if not isinstance(number, int) or self.allowed(number) is None:
            return self._refused(number), True
        step = next((s for s in self.steps(number) if s.get("seq") == seq), None)
        if step is None:
            return f"REFUSED: investigation {number} has no step {seq!r} (read_investigation lists them)", True
        text = step.get("output_text") or ""
        cut = len(text) > STEP_TEXT_LIMIT
        shown = {"ref": f"{number}/{seq}", "agent": step.get("agent"), "kind": step.get("kind"),
                 "tool": step.get("tool_name"), "input": step.get("input"), "error": step.get("error"),
                 "result": text[:STEP_TEXT_LIMIT] + (f"\n... [cut: {len(text) - STEP_TEXT_LIMIT} more characters]"
                                                     if cut else "")}
        return json.dumps(shown, default=str), False

    def _refused(self, number) -> str:
        where = (f"incident {self.scope.incident_id}'s investigations" if self.scope.incident_id is not None
                 else f"the {self.scope.environment} environment's investigations")
        return f"REFUSED: investigation {number!r} isn't one of {where}"


def local_tools(reader: Reader) -> dict:
    integer = {"type": "integer", "minimum": 1}
    return {
        "read_investigation": (
            {"name": "read_investigation",
             "description": "One stored investigation: status, cost, the diagnosis (with the auditor's review, if "
                            "any), and the numbered list of its steps (refs to cite: '<investigation>/<step>').",
             "input_schema": {"type": "object", "properties": {"investigation_id": integer},
                              "required": ["investigation_id"], "additionalProperties": False}},
            reader.read_investigation),
        "read_step": (
            {"name": "read_step",
             "description": "One step of a stored investigation in full: which agent, the tool, its arguments, "
                            "its result (cut at 6000 characters).",
             "input_schema": {"type": "object", "properties": {"investigation_id": integer, "seq": integer},
                              "required": ["investigation_id", "seq"], "additionalProperties": False}},
            reader.read_step),
    }


# ---------------------------------------------------------------------------
# Citations
# ---------------------------------------------------------------------------
def citation_problems(answer: dict, reader: Reader, knowledge_paths: set[str]) -> list[str]:
    problems = []
    for i, citation in enumerate(answer.get("citations") or []):
        kind, ref = citation.get("kind"), str(citation.get("ref", ""))
        where = f"/citations/{i}"
        if kind == "step":
            match = STEP_REF.match(ref)
            if not match:
                problems.append(f"{where}: a step is cited as '<investigation id>/<step number>', not {ref!r}")
                continue
            number, seq = int(match.group(1)), int(match.group(2))
            if reader.allowed(number) is None:
                problems.append(f"{where}: {reader._refused(number)}")
            elif not any(s.get("seq") == seq for s in reader.steps(number)):
                problems.append(f"{where}: investigation {number} has no step {seq}")
        elif kind == "knowledge":
            if ref.strip("/") not in knowledge_paths:
                problems.append(f"{where}: no knowledge file {ref!r} (cite the path the knowledge tools returned)")
        elif kind == "memory":
            number = int(ref) if ref.strip().isdigit() else None
            row = reader.records.investigation(number) if number else None
            if row is None or row.get("environment") != reader.scope.environment:
                problems.append(f"{where}: {ref!r} isn't a past investigation of this environment")
    return problems


def readable_knowledge(settings) -> set[str]:
    from atlas.mcp.tools.knowledge import knowledge_files
    return {p.as_posix() for p in knowledge_files(exclude=settings.knowledge_exclude)}


# ---------------------------------------------------------------------------
# The first message: scope, what's known, the conversation so far, the question
# ---------------------------------------------------------------------------
def first_message(question: str, scope: Scope, records, history: list[dict], rounds: int, budget: Decimal,
                  seconds: int) -> str:
    parts = []
    if scope.incident_id is not None:
        incident = records.incident(scope.incident_id) or {}
        lines = [f"This conversation is about **incident {scope.incident_id}** ({scope.environment}): "
                 f"{incident.get('symptom', '?')}",
                 f"Source: {incident.get('source', '?')}; created {incident.get('created_at', '?')}; "
                 f"status: {incident.get('shown_status', '?')}."]
        for inv in incident.get("investigations") or []:
            lines.append(f"- investigation {inv['investigation_id']}: {inv.get('status')} ({inv.get('mode')}), "
                         f"confidence {inv.get('confidence') or '-'}: {inv.get('root_cause') or 'no root cause'}")
        if not incident.get("investigations"):
            lines.append("- no investigation yet")
        parts.append("\n".join(lines))
    else:
        parts.append(f"This is the general chat ({scope.environment}): any stored investigation of this "
                     "environment may be read by its number.")
    if history:
        shown = []
        for turn in history[-HISTORY_TURNS:]:
            reply = (turn.get("answer") or {}).get("answer") or turn.get("message") or "(no answer)"
            shown.append(f"Q: {turn['question']}\nA: {reply}")
        parts.append("The conversation so far:\n\n" + "\n\n".join(shown))
    parts.append(f"Limits for this answer: about {rounds} tool rounds, ${budget}, {seconds} s.")
    parts.append(f"The question:\n{question}")
    return "\n\n".join(parts)


# ---------------------------------------------------------------------------
# Answering one message
# ---------------------------------------------------------------------------
def _stored(step) -> dict:
    text = step.output_text or ""
    return {"agent": step.agent, "kind": step.kind, "tool": step.tool_name, "input": step.input,
            "output": text[:STORED_STEP_CHARS] + ("…" if len(text) > STORED_STEP_CHARS else ""),
            "error": step.error, "input_tokens": step.input_tokens, "output_tokens": step.output_tokens,
            "cost_usd": str(step.cost_usd) if step.cost_usd is not None else None}


def answer_question(question: str, *, scope: Scope, history: list[dict], records, settings, model, gateway,
                    budget: Decimal, knowledge_paths: set[str] | None = None) -> AssistantResult:
    """One message. budget: what this message may spend (the per-message cap, or less if the
    conversation has less left). Never raises for a model or tool failure: the result says."""
    prompt, prompt_version = load_prompt(PROMPT_FILE)
    schema = load_answer_schema()
    started = time.monotonic()
    reader = Reader(records, scope)
    knowledge_paths = readable_knowledge(settings) if knowledge_paths is None else knowledge_paths
    rounds = settings.chat_max_rounds
    ledger = Ledger(max_tool_calls=rounds * 3, max_tokens=MAX_TOKENS, max_cost=budget,
                    model_id=settings.model_id, multiplier=settings.price_multiplier)
    recorder = Recorder(None)                       # kept in memory; stored as the turn's steps
    agent = Agent(name="assistant", prompt=prompt, prompt_version=prompt_version,
                  tools=tools_for(gateway.definitions(), ("memory",)), finish=submit_tool(schema),
                  validate=lambda a: schema_problems(a, schema) or citation_problems(a, reader, knowledge_paths),
                  handlers=local_tools(reader), max_turns=rounds + 1, max_output_tokens=MAX_OUTPUT_TOKENS)

    def result(status, answer=None, **message_values) -> AssistantResult:
        steps = recorder.steps
        return AssistantResult(
            status=status, answer=answer,
            message=None if status == "answered" else MESSAGES[status].format(**message_values),
            prompt_version=prompt_version,
            tool_calls=sum(1 for s in steps if s.kind == "tool_call" and s.tool_name != SUBMIT),
            input_tokens=sum(s.input_tokens or 0 for s in steps),
            output_tokens=sum(s.output_tokens or 0 for s in steps),
            cost_usd=ledger.cost, duration_ms=round((time.monotonic() - started) * 1000),
            steps=[_stored(s) for s in steps])

    try:
        price_for(ledger.model_id)
        run = run_agent(agent, first_message(question, scope, records, history, rounds, budget,
                                             settings.chat_timeout_seconds),
                        model, gateway, ledger, CallBook(), recorder,
                        deadline=started + settings.chat_timeout_seconds, turn_allowance=TURN_ALLOWANCE)
    except Exception as error:                      # the model or a tool failed: say so, record it
        return result("failed", error=type(error).__name__)
    if run.output is not None:
        return result("answered", run.output)       # also when the answer was forced by a limit
    if run.stop_reason in ("timeout", "budget_time"):
        return result("timeout", seconds=settings.chat_timeout_seconds)
    if run.stop_reason.startswith("budget_"):
        return result("budget", budget=budget)
    return result("invalid")
