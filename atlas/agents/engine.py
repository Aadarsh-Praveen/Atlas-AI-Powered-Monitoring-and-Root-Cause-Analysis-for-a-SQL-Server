"""The agent engine: one bounded loop that every Atlas agent runs on (Phase 7, A2).

    an agent = a prompt + a tool subset + a budget share + the tool it finishes with

run_agent() is Phase 6's investigation loop, generalized: the model plans and asks for
tools, they run (through the gateway, or locally for delegation tools such as
ask_database_specialist), results go back numbered ("Call #N"), and the agent finishes
by calling its finish tool (submit_diagnosis, submit_findings, ...), whose input is
checked (`validate`) before it's accepted. Every model turn and tool call is recorded
as a step, tagged with the agent's name.

Budgets, all checked BEFORE each model call, with the next call's cost projected:
  - the Ledger: ONE budget per incident, shared by every agent, minus a reserve kept
    for agents that run later (the auditor and the scribe);
  - the agent's own caps for this run (e.g. a specialist's 15 calls and $0.40).
When one is nearly spent, the agent is TOLD to call its finish tool now, and the final turn
runs no more data tools. tool_choice is never forced: Claude on Foundry refuses a tool_choice of
type "tool" or "any" (400 invalid_request_error, production 2026-12-12), so every request is
"auto". If the final turn doesn't produce a valid finish, ONE short follow-up asks for it again,
only while the tokens, cost and time budgets still fit it (FINAL_RETRIES); then the run stops,
incomplete. Two optional limits for interactive agents (the Assistant, Phase 8): a cap on model
turns (max_turns: the last one is the final turn; its one retry may be one turn past it) and a
wall-clock deadline (run_agent's `deadline`: no turn starts without `turn_allowance` seconds
left; with less than two allowances left, the next turn is the final one).

Call numbers are global across the incident (the CallBook), so a specialist's call
shows up as "#7" to everyone, and the commander's diagnosis can cite it.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Callable

from atlas.common.store import store as store_module
from atlas.common.store.cost import MILLION, cost_usd, price_for

MAX_OUTPUT_TOKENS = 4096            # per model call: room for reasoning plus a full answer
MAX_RESULT_CHARS_TO_MODEL = 30_000  # a tool result is cut before it goes back (tokens are money)
CHARS_PER_TOKEN = 3                 # a cautious estimate for projecting the next call's input
MAX_SUBMIT_ATTEMPTS = 3             # rejected finishes before giving up
EMPTY_TEXT = "(no text)"            # stands in for a reply with no content at all
EMPTY_RESULT = "(empty result)"     # stands in for a tool result with no text
FINAL_RETRIES = 1                   # follow-ups when the final turn doesn't call the finish tool


JSON_KINDS = {"array": list, "object": dict}
TYPE_WORDS = {"array": "a JSON array (a list)", "object": "a JSON object", "string": "text", "integer": "a whole number",
              "number": "a number", "boolean": "true or false", "null": "null"}
GOT_WORDS = {str: "text", list: "an array", dict: "an object", int: "a number", float: "a number", bool: "true/false",
             type(None): "null"}


def coerce_json_strings(value, schema: dict):
    """A finish input with array/object fields sent as JSON TEXT parsed back into arrays/objects
    (one level of nesting deep). The model sometimes quotes a list; a valid one is accepted as it
    was meant. Anything that doesn't parse to the right kind is left as is, for the schema to explain."""
    if not isinstance(value, dict) or not isinstance(schema, dict):
        return value
    out = dict(value)
    for name, spec in (schema.get("properties") or {}).items():
        kinds = spec.get("type") if isinstance(spec, dict) else None
        kinds = kinds if isinstance(kinds, list) else [kinds]
        wanted = [JSON_KINDS[k] for k in kinds if k in JSON_KINDS]
        field = out.get(name)
        if wanted and isinstance(field, str) and field.strip()[:1] in "[{":
            try:
                parsed = json.loads(field)
            except ValueError:
                parsed = None
            if isinstance(parsed, tuple(wanted)):
                out[name] = parsed
        if isinstance(out.get(name), dict) and "object" in kinds:
            out[name] = coerce_json_strings(out[name], spec)
    return out


def schema_problems(value, schema: dict) -> list[str]:
    """Why a finish input breaks its schema, one line each, saying what to send instead. Never echoes
    a long bad value back (jsonschema's own messages quote it whole)."""
    import jsonschema
    problems = []
    for e in jsonschema.Draft202012Validator(schema).iter_errors(value):
        where = "/".join(map(str, e.absolute_path)) or "(top)"
        if e.validator == "type":
            wanted = e.validator_value if isinstance(e.validator_value, list) else [e.validator_value]
            text = f"{where}: must be {' or '.join(TYPE_WORDS.get(w, w) for w in wanted)}, not {GOT_WORDS.get(type(e.instance), 'that')}"
            if isinstance(e.instance, str) and ("<invoke" in e.instance or "<parameter" in e.instance):
                text += " (the field held tool-call markup: put the value itself in the field, e.g. [{...}, ...])"
        elif e.validator == "maxLength":
            text = f"{where}: {len(e.instance)} characters, at most {e.validator_value}: shorten it"
        elif e.validator == "minLength":
            text = f"{where}: {len(e.instance)} characters, at least {e.validator_value}"
        elif e.validator == "maxItems":
            text = f"{where}: {len(e.instance)} items, at most {e.validator_value}: keep the most important"
        else:
            text = f"{where}: {e.message[:300]}"
        problems.append(text)
    return problems


def assistant_content(reply) -> list[dict]:
    """The assistant turn to send back. The Messages API refuses a text block that is empty or only
    whitespace (400 invalid_request_error), and Claude can write one, e.g. "\\n\\n" before parallel
    tool calls: echoing it as-is broke the NEXT request (production, 2026-12-12). So whitespace-only
    text blocks are dropped (tool_use blocks are kept, in order), and a reply left with nothing gets
    a short placeholder."""
    blocks = [b for b in (reply.raw_content or [{"type": "text", "text": reply.text}])
              if not (b.get("type") == "text" and not (b.get("text") or "").strip())]
    return blocks or [{"type": "text", "text": EMPTY_TEXT}]


# ---------------------------------------------------------------------------
# Who, with what
# ---------------------------------------------------------------------------
@dataclass
class Agent:
    name: str                                   # recorded on every step: commander, database_specialist, ...
    prompt: str                                 # the system prompt, as sent
    prompt_version: str
    tools: list[dict]                           # data and knowledge tools offered (gateway), already filtered
    finish: dict                                # {"name", "description", "input_schema"}
    validate: Callable[[dict], list[str]]       # problems with a finish input ([] = accepted)
    accept: Callable[[dict], dict] = lambda output: output      # e.g. resolve citations to real ids
    handlers: dict[str, tuple[dict, Callable[[dict], tuple[str, bool]]]] = field(default_factory=dict)
    # ^ local tools: name -> (definition, function(input) -> (text, is_error)); delegation, not data
    max_tool_calls: int | None = None           # this run's caps (None: only the incident's)
    max_cost: Decimal | None = None
    max_tokens: int | None = None
    max_turns: int | None = None                # model turns, the forced finish included (None: no cap)
    max_output_tokens: int = MAX_OUTPUT_TOKENS  # per model call; smaller for a short answer on a small budget
    cache_ttl: str | None = "5m"                # prompt caching: "5m", "1h" (the commander waits on specialists), None


# ---------------------------------------------------------------------------
# One budget per incident
# ---------------------------------------------------------------------------
@dataclass
class Ledger:
    max_tool_calls: int
    max_tokens: int
    max_cost: Decimal
    model_id: str
    multiplier: Decimal
    reserved_cost: Decimal = Decimal("0")       # kept for agents that run later (auditor, scribe)
    reserved_tokens: int = 0
    tool_calls: int = 0
    tokens: int = 0
    cost: Decimal = Decimal("0")

    @property
    def available_cost(self) -> Decimal:
        return self.max_cost - self.reserved_cost - self.cost

    @property
    def available_tokens(self) -> int:
        return self.max_tokens - self.reserved_tokens - self.tokens

    @property
    def available_tool_calls(self) -> int:
        return self.max_tool_calls - self.tool_calls


@dataclass
class Run:
    """One agent's run: its own counters, for its own caps."""
    agent: Agent
    tool_calls: int = 0
    tokens: int = 0
    cost: Decimal = Decimal("0")
    last_input_tokens: int = 0
    turns: int = 0


def projected(ledger: Ledger, run: Run, added_chars: int) -> tuple[int, Decimal]:
    """Worst case for the next call: (tokens, dollars)."""
    est_input = run.last_input_tokens + added_chars // CHARS_PER_TOKEN + 2000   # + the new turn's framing
    price = price_for(ledger.model_id)
    output = run.agent.max_output_tokens
    dollars = (est_input * price.input + output * price.output) / MILLION * ledger.multiplier
    return est_input + output, dollars


def exhausted(ledger: Ledger, run: Run, added_chars: int) -> str | None:
    """Which budget needs the final call NOW, leaving room for it (None: carry on)."""
    tokens, dollars = projected(ledger, run, added_chars)
    a = run.agent
    if a.max_turns is not None and run.turns >= a.max_turns - 1:
        return "budget_turns"                   # the next turn is the last one allowed: the forced finish
    if ledger.available_tool_calls <= 0 or (a.max_tool_calls is not None and run.tool_calls >= a.max_tool_calls):
        return "budget_tool_calls"
    if 2 * tokens > ledger.available_tokens or (a.max_tokens is not None and run.tokens + 2 * tokens > a.max_tokens):
        return "budget_tokens"                  # this call AND the final one must fit
    if 2 * dollars > ledger.available_cost or (a.max_cost is not None and run.cost + 2 * dollars > a.max_cost):
        return "budget_cost"
    return None


def final_fits(ledger: Ledger, run: Run, added_chars: int) -> bool:
    tokens, dollars = projected(ledger, run, added_chars)
    a = run.agent
    return (tokens <= ledger.available_tokens and dollars <= ledger.available_cost
            and (a.max_tokens is None or run.tokens + tokens <= a.max_tokens)
            and (a.max_cost is None or run.cost + dollars <= a.max_cost))


# ---------------------------------------------------------------------------
# Global call numbers
# ---------------------------------------------------------------------------
CALL_NUMBER = re.compile(r"^\s*(?:call\s*)?#?\s*(\d+)\s*$", re.I)


class CallBook:
    """Every data/knowledge tool call of the incident, numbered #1, #2, ... in order."""

    def __init__(self):
        self.calls: list[tuple[str, str, str]] = []           # (tool_use_id, tool name, agent)

    def add(self, call_id: str, name: str, agent: str) -> int:
        self.calls.append((call_id, name, agent))
        return len(self.calls)

    def number(self, call_id: str) -> int | None:
        for n, (i, _, _) in enumerate(self.calls, start=1):
            if i == call_id:
                return n
        return None

    def resolve(self, ref) -> str | None:
        """An evidence reference -> the real tool_use_id: the exact id, or a call NUMBER
        ("#3", "3", "call 3"). Investigation 2 (2026-12-10) showed why numbers are needed."""
        if not isinstance(ref, str):
            return None
        if any(i == ref for i, _, _ in self.calls):
            return ref
        match = CALL_NUMBER.match(ref)
        if match and 1 <= int(match.group(1)) <= len(self.calls):
            return self.calls[int(match.group(1)) - 1][0]
        return None

    def valid_refs(self) -> str:
        return ", ".join(f"#{n} {name}" for n, (_, name, _) in enumerate(self.calls, start=1)) or "(no tool calls yet)"

    def citation_problems(self, items, field_path: str) -> list[str]:
        """For a list of dicts with a tool_use_id: each must name a call of this incident."""
        problems = []
        for i, item in enumerate(items if isinstance(items, list) else []):
            ref = item.get("tool_use_id") if isinstance(item, dict) else None
            if ref is not None and self.resolve(ref) is None:
                problems.append(f"{field_path}/{i}: tool_use_id {ref!r} doesn't name a tool call of this investigation. "
                                f"Use a call number from the top of a tool result, e.g. \"#3\" (valid: {self.valid_refs()})")
        return problems

    def resolved(self, items: list) -> list:
        """A copy with each tool_use_id replaced by the real id (the citation kept as cited_as)."""
        out = json.loads(json.dumps(items))
        for item in out:
            real = self.resolve(item.get("tool_use_id"))
            if real and real != item["tool_use_id"]:
                item["cited_as"], item["tool_use_id"] = item["tool_use_id"], real
        return out


# ---------------------------------------------------------------------------
# Recording
# ---------------------------------------------------------------------------
class Recorder:
    """Writes steps to the Atlas store, committing after each. conn=None: memory only."""

    def __init__(self, conn=None):
        self.conn = conn
        self.steps: list[store_module.Step] = []
        self.incident_id = self.investigation_id = None

    def commit(self):
        if self.conn is not None:
            self.conn.commit()

    def step(self, step: store_module.Step) -> None:
        self.steps.append(step)
        if self.conn is not None:
            store_module.add_step(self.conn, self.investigation_id, step)
            self.commit()


# ---------------------------------------------------------------------------
# The loop
# ---------------------------------------------------------------------------
@dataclass
class AgentResult:
    status: str                     # completed, incomplete
    stop_reason: str                # finished, budget_*, model_gave_up, invalid_output
    output: dict | None             # the accepted finish input (after agent.accept), or None
    complete: bool
    last_text: str
    last_problems: list[str]
    run: Run


def run_agent(agent: Agent, first_message: str, model, gateway, ledger: Ledger, book: CallBook,
              recorder: Recorder, deadline: float | None = None, turn_allowance: float = 0.0) -> AgentResult:
    """deadline: a time.monotonic() value after which no answer is useful (None: no deadline)."""
    price_for(ledger.model_id)                      # refuse an unknown price BEFORE spending anything
    run = Run(agent)
    data_tools = {t["name"] for t in agent.tools}
    tools = agent.tools + [definition for definition, _ in agent.handlers.values()] + [agent.finish]
    finish_name = agent.finish["name"]

    messages: list[dict] = [{"role": "user", "content": first_message}]
    added_chars = len(agent.prompt) + len(json.dumps(tools)) + len(first_message)
    attempts, nudged, final, final_retries = 0, False, None, 0
    last_text, last_problems = "", []

    def done(status, reason, output, complete) -> AgentResult:
        return AgentResult(status, reason, output, complete, last_text, last_problems, run)

    def retry_final(results: list | None) -> bool:
        """After a final turn without a valid finish: ask once more, if a retry is left and the
        budgets still fit one more turn. The request goes in the same user turn as the tool results
        (or as its own turn after a text-only reply)."""
        nonlocal final_retries, added_chars
        if final_retries >= FINAL_RETRIES or not final_fits(ledger, run, added_chars):
            return False
        final_retries += 1
        ask_again = (f"You haven't called {finish_name}. Call it now, once, with what you have "
                     f"(say what's unconfirmed); no other tools.")
        if results:
            messages[-1]["content"].append({"type": "text", "text": ask_again})
        else:
            messages.append({"role": "user", "content": ask_again})
        added_chars += len(ask_again)
        return True

    while True:
        # ---- time, then budgets, before spending anything ----
        if deadline is not None:
            left = deadline - time.monotonic()
            if left < turn_allowance:
                return done("incomplete", "timeout", None, False)
            if final is None and left < 2 * turn_allowance:
                final = "budget_time"
                messages.append({"role": "user", "content":
                                 f"Time nearly up. Call {finish_name} NOW with what you have; say what's unconfirmed."})
        if final is None:
            final = exhausted(ledger, run, added_chars)
            if final:
                if not final_fits(ledger, run, added_chars):
                    return done("incomplete", final, None, False)
                messages.append({"role": "user", "content":
                                 f"Budget nearly spent ({final.replace('budget_', '').replace('_', ' ')}). "
                                 f"Call {finish_name} NOW with what you have; say what's unconfirmed."})
        # ---- one model turn ----
        started, t0 = datetime.now(timezone.utc), time.monotonic()
        reply = model.create(system=agent.prompt, messages=messages, tools=tools,
                             max_tokens=agent.max_output_tokens,           # tool_choice: auto, always
                             cache_ttl=agent.cache_ttl)
        run.turns += 1
        call_cost = cost_usd(ledger.model_id, reply.usage, ledger.multiplier)
        for counter in (ledger, run):
            counter.tokens += reply.usage.total_tokens
            counter.cost += call_cost
        run.last_input_tokens = (reply.usage.input_tokens + reply.usage.cache_read_input_tokens
                                 + reply.usage.cache_creation_input_tokens)
        added_chars = 0
        last_text = reply.text or last_text
        recorder.step(store_module.Step(
            kind="model_turn", started_at=started, duration_ms=round((time.monotonic() - t0) * 1000),
            input={"turn": sum(1 for s in recorder.steps if s.kind == "model_turn" and s.agent == agent.name) + 1,
                   "final_turn": bool(final), "stop_reason": reply.stop_reason, "model": reply.model},
            output_text=reply.text + ("\n" + json.dumps([{"id": c.id, "name": c.name, "input": c.input}
                                                         for c in reply.tool_calls]) if reply.tool_calls else ""),
            input_tokens=reply.usage.input_tokens, output_tokens=reply.usage.output_tokens, cost_usd=call_cost,
            cache_creation_tokens=reply.usage.cache_creation_input_tokens,
            cache_read_tokens=reply.usage.cache_read_input_tokens, agent=agent.name))
        messages.append({"role": "assistant", "content": assistant_content(reply)})

        # ---- no tool call: nudge once, then give up (the final turn: retry_final, below) ----
        if not reply.tool_calls:
            if final:
                if not retry_final(None):
                    return done("incomplete", final, None, False)
                continue
            if nudged:
                return done("incomplete", "model_gave_up", None, False)
            nudged = True
            messages.append({"role": "user", "content": f"Continue with tools, or finish by calling {finish_name}."})
            added_chars += 100
            continue

        # ---- run the calls, in order ----
        results = []
        for call in reply.tool_calls:
            when, t1 = datetime.now(timezone.utc), time.monotonic()
            if call.name == finish_name:
                attempts += 1
                call.input = coerce_json_strings(call.input, agent.finish.get("input_schema") or {})
                problems = agent.validate(call.input) if isinstance(call.input, dict) else ["the input must be an object"]
                recorder.step(store_module.Step(
                    kind="tool_call", started_at=when, duration_ms=0,
                    input=call.input if isinstance(call.input, dict) else {"raw": call.input},
                    output_text="ACCEPTED" if not problems else "REJECTED:\n- " + "\n- ".join(problems),
                    tool_name=finish_name, tool_use_id=call.id,
                    error=None if not problems else "; ".join(problems)[:2000], agent=agent.name))
                if not problems:
                    return done("incomplete" if final else "completed", final or "finished",
                                agent.accept(call.input), complete=not final)
                last_problems = problems
                if attempts >= MAX_SUBMIT_ATTEMPTS:
                    return done("incomplete", "invalid_output", None, False)
                shown, is_error = ("REJECTED, fix and submit again:\n- " + "\n- ".join(problems)
                                   + f"\nValid evidence references: {book.valid_refs()}"), True
            elif final:
                # The final turn runs no more tools (the budget is spent): only the finish is answered.
                shown, is_error = (f"REFUSED: the budget is spent, so {call.name!r} wasn't run. "
                                   f"Call {finish_name} now with what you have."), True
                recorder.step(store_module.Step(
                    kind="tool_call", started_at=when, duration_ms=0,
                    input=call.input if isinstance(call.input, dict) else {}, output_text=shown,
                    tool_name=call.name, tool_use_id=call.id, error=shown[:500], agent=agent.name))
            elif call.name in agent.handlers:
                _, handler = agent.handlers[call.name]
                text, is_error = handler(call.input if isinstance(call.input, dict) else {})
                recorder.step(store_module.Step(
                    kind="tool_call", started_at=when, duration_ms=round((time.monotonic() - t1) * 1000),
                    input=call.input if isinstance(call.input, dict) else {"raw": call.input}, output_text=text,
                    tool_name=call.name, tool_use_id=call.id, error=text[:500] if is_error else None,
                    agent=agent.name))
                shown = text
            elif call.name in data_tools:
                text, is_error = gateway.call(call.name, call.input)
                run.tool_calls += 1
                ledger.tool_calls += 1
                number = book.add(call.id, call.name, agent.name)
                recorder.step(store_module.Step(
                    kind="tool_call", started_at=when, duration_ms=round((time.monotonic() - t1) * 1000),
                    input=call.input, output_text=text, tool_name=call.name, tool_use_id=call.id,
                    error=text[:500] if is_error else None, agent=agent.name))
                # The model cites evidence by this number: show it at the top of the result.
                shown = f"Call #{number} ({call.name}, id {call.id}):\n{text}"
            else:
                shown, is_error = (f"REFUSED: {call.name!r} isn't one of your tools "
                                   f"(yours: {', '.join(sorted(data_tools | set(agent.handlers))) or 'none'})"), True
                recorder.step(store_module.Step(
                    kind="tool_call", started_at=when, duration_ms=0, input=call.input if isinstance(call.input, dict) else {},
                    output_text=shown, tool_name=call.name, tool_use_id=call.id, error=shown[:500], agent=agent.name))
            if not shown.strip():                       # an empty tool_result can be refused too
                shown = EMPTY_RESULT
            if len(shown) > MAX_RESULT_CHARS_TO_MODEL:
                shown = shown[:MAX_RESULT_CHARS_TO_MODEL] + \
                    f"\n... [cut: {len(shown) - MAX_RESULT_CHARS_TO_MODEL} more characters]"
            results.append({"type": "tool_result", "tool_use_id": call.id, "content": shown, "is_error": is_error})
            added_chars += len(shown)
        messages.append({"role": "user", "content": results})
        if final and not retry_final(results):          # the final turn didn't produce a valid finish
            return done("incomplete", final, None, False)
