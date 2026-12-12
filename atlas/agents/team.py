"""Atlas's team (Phase 7): a Commander and four specialists, on the shared engine.

    the Commander reads the incident, asks specialists questions (ask_<specialist>),
    compares their findings, and proposes the diagnosis (submit_diagnosis);
    each specialist runs its OWN bounded loop with its own tool subset and returns
    findings (submit_findings), never a verdict.

One budget per incident (the Ledger), shared by everyone, minus shares reserved for the
auditor and the scribe (B2). Each question to a specialist gets at most
ATLAS_SPECIALIST_MAX_TOOL_CALLS calls and ATLAS_SPECIALIST_MAX_COST_USD, and never eats
into what the Commander needs to finish. Every step is recorded with the agent's name;
call numbers are global, so the Commander cites a specialist's call as "#7".

Then the review (B2):
    the AUDITOR (no data tools) checks the diagnosis against the cited tool results and
    the findings: approve, or send it back once with objections; the Commander revises
    (it may ask specialists again) and the auditor reviews again. Not approved after
    that = stored as "unreviewed", with the objections (Phase 7 A7: the auditor can't be
    skipped). The SCRIBE writes the report's prose only.
The auditor's and scribe's shares stay reserved until their turn. An approved diagnosis
becomes incident MEMORY (when ATLAS_MEMORY is on), per environment.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import jsonschema

from atlas.agents.engine import Agent, CallBook, Ledger, Recorder, run_agent, schema_problems
from atlas.agents.model import error_detail
from atlas.agents.investigator import (PROMPTS_DIR, STOP_REASON, Incident, InvestigationResult, diagnosis_problems,
                                       fallback_diagnosis, first_message, load_prompt, load_schema, record_finish,
                                       record_start, resolved, submit_tool)
from atlas.common.store import store as store_module
from atlas.common.store.cost import price_for

AGENTS_DIR = Path(__file__).resolve().parent
FINDINGS_SCHEMA_FILE = AGENTS_DIR / "findings.schema.json"
REVIEW_SCHEMA_FILE = AGENTS_DIR / "review.schema.json"
PROSE_SCHEMA_FILE = AGENTS_DIR / "prose.schema.json"
SUBMIT_FINDINGS = "submit_findings"
SUBMIT_REVIEW = "submit_review"
SUBMIT_PROSE = "submit_report_prose"
MEMORY_GROUP = "memory"
EVIDENCE_EXCERPT_CHARS = 3000                 # each cited result, as the auditor sees it
KNOWLEDGE_GROUP = "knowledge"

# Kept free for the Commander while a specialist works: its own final diagnosis must fit.
COMMANDER_RESERVE_COST = Decimal("0.15")
COMMANDER_RESERVE_TOKENS = 40_000
# Kept for the auditor and the scribe (B2), out of the incident's tokens.
REVIEW_RESERVE_TOKENS = 60_000
MIN_SPECIALIST_COST = Decimal("0.03")         # below this, a question isn't worth asking


@dataclass(frozen=True)
class Budget:
    """One investigation's budgets. FULL comes from the settings; ROUTINE is fixed (2026-12-12)."""
    profile: str                            # 'full' or 'routine', stored on the investigation
    max_cost: Decimal
    max_tool_calls: int
    max_tokens: int
    specialist_cost: Decimal                # per question
    specialist_calls: int
    auditor_cost: Decimal
    scribe_cost: Decimal
    max_questions: int | None               # specialist questions per investigation (None: no cap)


# A routine health check: a quick look, not a deep dig. Chosen ONLY by an explicit flag
# ("routine": true on POST /investigate, --routine on the command line), never by an incident's
# source: alert incidents, game days and the evaluation keep the full budget.
ROUTINE = dict(max_cost=Decimal("0.50"), max_tool_calls=30, specialist_cost=Decimal("0.12"), specialist_calls=6,
               auditor_cost=Decimal("0.10"), scribe_cost=Decimal("0.05"), max_questions=2)


def budget_for(settings, routine: bool) -> Budget:
    full = Budget("full", settings.team_max_cost_usd, settings.team_max_tool_calls, settings.team_max_tokens,
                  settings.specialist_max_cost_usd, settings.specialist_max_tool_calls,
                  settings.auditor_max_cost_usd, settings.scribe_max_cost_usd, None)
    if not routine:
        return full
    return Budget("routine", max_tokens=full.max_tokens, **ROUTINE)


@dataclass(frozen=True)
class Specialist:
    name: str                       # the agent's name on every step, and ask_<name>'s suffix
    title: str
    scope: str                      # what its tools cover: facts, not heuristics
    groups: tuple[str, ...]         # tool groups (atlas/mcp/tools modules)
    extra_tools: tuple[str, ...] = ()


SPECIALISTS = (
    Specialist("database_specialist", "Database specialist",
               "SQL Server right now and over time: sessions and running requests, blocking chains, waits, "
               "Query Store queries, plans and plan changes, indexes, database files and the transaction log, "
               "and Extended Events records (deadlocks, blocked-process reports, slow statements, errors).",
               ("sqlserver_live", "sqlserver_history", "sqlserver_schema"), ("extended_events",)),
    Specialist("operations_specialist", "Operations specialist",
               "Scheduled work and its records: SQL Agent job runs (with the failing step), backups and the log "
               "backup chain, restore tests, maintenance commands (CommandLog), the vendor ETL's runs, "
               "ReportingDB refresh runs, and Extended Events records.",
               ("operations",)),
    Specialist("data_feed_specialist", "Data-feed specialist",
               "The outside vendor's Postgres feed, read-only: how fresh it is, whether it still matches the "
               "data contract, and the vendor ETL's runs that read it.",
               ("vendor",), ("etl_runs",)),
    Specialist("telemetry_specialist", "Telemetry specialist",
               "Telemetry: Log Analytics, production only, up to 31 days: the collector's tables (SQL Server "
               "internals and operations, every minute), the API's requests, dependencies and exceptions "
               "from Application Insights, and the VM agent's counters and events. Its KQL uses only the "
               "columns the tool lists for each table, and never names a new column with a KQL reserved "
               "word (first, last, range, ...).",
               ("log_analytics",)),
)


def _group_of(name: str) -> str | None:
    from atlas.mcp.tools import REGISTRY
    tool = REGISTRY.get(name)
    return tool.group if tool else None


def tools_for(definitions: list[dict], groups: tuple[str, ...], extra: tuple[str, ...] = ()) -> list[dict]:
    """The offered tools an agent may use: its groups, its extras, and the knowledge tools."""
    allowed = set(groups) | {KNOWLEDGE_GROUP}
    return [d for d in definitions if _group_of(d["name"]) in allowed or d["name"] in extra]


def load_findings_schema() -> dict:
    schema = json.loads(FINDINGS_SCHEMA_FILE.read_text(encoding="utf-8"))
    schema.pop("$comment", None)
    return schema


def findings_problems(findings: dict, schema: dict, book: CallBook) -> list[str]:
    problems = schema_problems(findings, schema)
    return problems + book.citation_problems(findings.get("findings"), "findings")


def team_description() -> str:
    return "\n".join(f"- **{s.title}** (`ask_{s.name}`): {s.scope}" for s in SPECIALISTS)


def findings_for_commander(specialist: Specialist, findings: dict, status: str, reason: str, book: CallBook,
                           calls_used: int, cost: Decimal) -> str:
    """A specialist's accepted findings as the Commander sees them: citations as #N."""
    shown = {**findings, "findings": [{**f, "tool_use_id": f"#{book.number(f['tool_use_id'])}"}
                                      for f in findings.get("findings", [])]}
    for f in shown["findings"]:
        f.pop("cited_as", None)
    header = {"specialist": specialist.name, "status": "complete" if status == "completed" else f"partial ({reason})",
              "tool_calls": calls_used, "cost_usd": str(cost.quantize(Decimal("0.0001")))}
    return json.dumps({**header, **shown}, ensure_ascii=False)


def _load(path: Path) -> dict:
    schema = json.loads(path.read_text(encoding="utf-8"))
    schema.pop("$comment", None)
    return schema


def review_problems(review: dict, schema: dict) -> list[str]:
    problems = schema_problems(review, schema)
    if review.get("verdict") == "send_back" and not review.get("objections"):
        problems.append("objections: a send_back needs at least one objection (what's wrong, and what would fix it)")
    return problems


def as_cited(diagnosis: dict, book: CallBook) -> dict:
    """The diagnosis with evidence citations shown as #N (how the auditor and the Commander read it)."""
    shown = json.loads(json.dumps(diagnosis))
    for item in shown.get("evidence") or []:
        n = book.number(item.get("tool_use_id"))
        item["tool_use_id"] = f"#{n}" if n else item.get("tool_use_id")
        item.pop("cited_as", None)
    for key in ("review", "prose"):
        shown.pop(key, None)
    return shown


def cited_evidence(diagnosis: dict, book: CallBook, steps) -> str:
    """Each cited call's tool, arguments and (excerpt of the) result, from the recorded steps."""
    by_id = {s.tool_use_id: s for s in steps if s.kind == "tool_call" and s.tool_use_id}
    blocks = []
    for item in diagnosis.get("evidence") or []:
        step = by_id.get(item.get("tool_use_id"))
        n = book.number(item.get("tool_use_id"))
        if step is None:
            blocks.append(f"#{n or '?'}: (no recorded result)")
            continue
        text = step.output_text or ""
        cut = "" if len(text) <= EVIDENCE_EXCERPT_CHARS else f" ... [{len(text) - EVIDENCE_EXCERPT_CHARS} more characters]"
        blocks.append(f"#{n} {step.tool_name} {json.dumps(step.input, ensure_ascii=False)} (by {step.agent}):\n"
                      f"{text[:EVIDENCE_EXCERPT_CHARS]}{cut}")
    return "\n\n".join(blocks)


def memory_record(incident: Incident, diagnosis: dict, book: CallBook, steps) -> dict | None:
    """What incident memory keeps of an approved diagnosis (None if it has no root cause)."""
    if not diagnosis.get("root_cause"):
        return None
    tools = {s.tool_use_id: s.tool_name for s in steps if s.kind == "tool_call"}
    affected = diagnosis.get("affected") or {}
    objects = list(dict.fromkeys((affected.get("databases") or []) + (affected.get("objects") or [])))
    fix = (diagnosis.get("recommended_fix") or {}).get("action", "")
    words = " ".join([incident.symptom, diagnosis["root_cause"], fix, " ".join(objects)]).lower()
    return {"symptom": incident.symptom, "root_cause": diagnosis["root_cause"], "fix": fix,
            "evidence_tools": sorted({tools[e["tool_use_id"]] for e in diagnosis.get("evidence") or []
                                      if e.get("tool_use_id") in tools}),
            "objects": objects, "keywords": " ".join(sorted(set(re.findall(r"[a-z0-9_.]{3,}", words))))}


def investigate_team(incident: Incident, settings, model, gateway, conn=None,
                     incident_id: int | None = None) -> InvestigationResult:
    prompts = {name: load_prompt(PROMPTS_DIR / f"{name}.md") for name in ("commander", "specialist", "auditor", "scribe")}
    diagnosis_schema, findings_schema = load_schema(), load_findings_schema()
    review_schema, prose_schema = _load(REVIEW_SCHEMA_FILE), _load(PROSE_SCHEMA_FILE)
    prompt_version = "+".join(version for _, version in prompts.values())

    budget = budget_for(settings, incident.routine)
    auditor_share, scribe_share = budget.auditor_cost, budget.scribe_cost
    ledger = Ledger(budget.max_tool_calls, budget.max_tokens, budget.max_cost,
                    settings.model_id, settings.price_multiplier,
                    reserved_cost=auditor_share + scribe_share, reserved_tokens=REVIEW_RESERVE_TOKENS)
    price_for(ledger.model_id)                      # refuse an unknown price BEFORE recording anything
    book, recorder = CallBook(), Recorder(conn)
    definitions = gateway.definitions()
    findings_log: list[str] = []                    # every specialist answer, as the Commander saw it
    questions = 0                                   # specialist questions asked (the routine profile caps them)
    record_start(recorder, incident, model, ledger, prompt_version, "team",
                 "on" if settings.memory_enabled else "off", incident_id=incident_id)

    specialist_prompt, specialist_version = prompts["specialist"]

    def ask(specialist: Specialist):
        def handler(arguments: dict) -> tuple[str, bool]:
            nonlocal questions
            question = (arguments.get("question") or "").strip()
            if len(question) < 10:
                return "REFUSED: ask a specific question (at least a sentence).", True
            if budget.max_questions is not None and questions >= budget.max_questions:
                return (f"REFUSED: this is a routine check: at most {budget.max_questions} specialist questions. "
                        f"Submit the diagnosis with what you have."), True
            max_cost = min(budget.specialist_cost, ledger.available_cost - COMMANDER_RESERVE_COST)
            max_calls = min(budget.specialist_calls, ledger.available_tool_calls)
            max_tokens = ledger.available_tokens - COMMANDER_RESERVE_TOKENS
            if max_cost < MIN_SPECIALIST_COST or max_calls <= 0 or max_tokens <= 0:
                return ("REFUSED: the incident's budget is nearly spent; submit the diagnosis with what you have.",
                        True)
            questions += 1
            agent = Agent(
                name=specialist.name,
                prompt=specialist_prompt.replace("{title}", specialist.title).replace("{scope}", specialist.scope),
                prompt_version=specialist_version,
                tools=tools_for(definitions, specialist.groups, specialist.extra_tools),
                finish={"name": SUBMIT_FINDINGS, "input_schema": findings_schema,
                        "description": "Return your findings to the Commander (each citing a call number #N). "
                                       "Call exactly once, when the question is answered or the budget is nearly spent."},
                validate=lambda f: findings_problems(f, findings_schema, book),
                accept=lambda f: {**f, "findings": book.resolved(f.get("findings") or [])},
                max_tool_calls=max_calls, max_cost=max_cost, max_tokens=max_tokens)
            message = (f"Incident: {incident.symptom}\nTime window (UTC): "
                       f"{incident.window_start.isoformat(timespec='seconds')} to "
                       f"{incident.window_end.isoformat(timespec='seconds')}\n\n"
                       f"The Commander asks: {question}\n"
                       + (f"Context from the Commander: {arguments['context'].strip()}\n" if arguments.get("context") else "")
                       + f"\nYour budget for this question: at most {max_calls} tool calls and ${max_cost:.2f}. "
                         f"Finish by calling {SUBMIT_FINDINGS}.")
            result = run_agent(agent, message, model, gateway, ledger, book, recorder)
            if result.output is None:
                made = [f"#{n}" for n, (_, _, who) in enumerate(book.calls, start=1) if who == specialist.name]
                text = (f"The {specialist.title.lower()} stopped ({result.stop_reason}) without valid findings. "
                        f"Its calls: {', '.join(made) or 'none'}. "
                        + (f"Its last findings were rejected: {'; '.join(result.last_problems)[:600]}"
                           if result.last_problems else ""))
                findings_log.append(text)
                return text, True
            text = findings_for_commander(specialist, result.output, result.status, result.stop_reason, book,
                                          result.run.tool_calls, result.run.cost)
            findings_log.append(text)
            return text, False
        return handler

    ask_schema = {"type": "object", "additionalProperties": False, "required": ["question"],
                  "properties": {"question": {"type": "string", "minLength": 10, "maxLength": 1000,
                                              "description": "One specific question in this specialist's area."},
                                 "context": {"type": "string", "maxLength": 2000,
                                             "description": "What's already known that the specialist needs."}}}
    handlers = {f"ask_{s.name}": ({"name": f"ask_{s.name}", "input_schema": ask_schema,
                                   "description": f"Ask the {s.title.lower()} one question. Its area: {s.scope} "
                                                  f"Returns findings with call numbers (#N) you can cite."}, ask(s))
                for s in SPECIALISTS}
    commander_prompt, commander_version = prompts["commander"]
    commander = Agent(
        name="commander", prompt=commander_prompt.replace("{team}", team_description()),
        prompt_version=commander_version, tools=tools_for(definitions, (MEMORY_GROUP,)),
        finish=submit_tool(diagnosis_schema), validate=lambda d: diagnosis_problems(d, diagnosis_schema, book),
        accept=lambda d: resolved(d, book), handlers=handlers,
        cache_ttl="1h")                             # it waits while specialists work: a 5-minute cache would expire

    auditor_spent = Decimal("0")

    def audit(diagnosis: dict) -> dict | None:
        """One review, on the auditor's share. None if it couldn't finish (then: unreviewed)."""
        nonlocal auditor_spent
        remaining = auditor_share - auditor_spent
        ledger.reserved_cost = scribe_share                  # release the auditor's share for its turn
        prompt, version = prompts["auditor"]
        agent = Agent(name="auditor", prompt=prompt, prompt_version=version, tools=[],
                      finish={"name": SUBMIT_REVIEW, "input_schema": review_schema,
                              "description": "Your verdict on the proposed diagnosis: approve, or send_back with "
                                             "objections. Call exactly once."},
                      validate=lambda r: review_problems(r, review_schema), max_cost=remaining)
        message = (f"Incident: {incident.symptom}\nTime window (UTC): {incident.window_start.isoformat(timespec='seconds')}"
                   f" to {incident.window_end.isoformat(timespec='seconds')}\n\n"
                   f"PROPOSED DIAGNOSIS (evidence cites calls as #N):\n"
                   f"{json.dumps(as_cited(diagnosis, book), ensure_ascii=False, indent=1)}\n\n"
                   f"THE CITED TOOL RESULTS:\n{cited_evidence(diagnosis, book, recorder.steps)}\n\n"
                   f"THE SPECIALISTS' FINDINGS:\n" + ("\n\n".join(findings_log) or "(none)")
                   + f"\n\nReview it, then call {SUBMIT_REVIEW}.")
        result = run_agent(agent, message, model, gateway, ledger, book, recorder)
        auditor_spent += result.run.cost
        ledger.reserved_cost = scribe_share + max(Decimal("0"), auditor_share - auditor_spent)
        return result.output

    def revise(diagnosis: dict, review: dict):
        message = (first_message(incident, ledger.max_tool_calls, ledger.max_tokens, ledger.max_cost)
                   + f"\n\nThe Auditor sent your diagnosis back. YOUR DIAGNOSIS:\n"
                     f"{json.dumps(as_cited(diagnosis, book), ensure_ascii=False, indent=1)}\n\n"
                     f"THE AUDITOR'S OBJECTIONS:\n{json.dumps(review.get('objections'), ensure_ascii=False, indent=1)}\n\n"
                     f"THE FINDINGS SO FAR:\n" + ("\n\n".join(findings_log) or "(none)")
                   + "\n\nAddress every objection: ask specialists again if needed, then submit a revised diagnosis. "
                     "Calls already made keep their numbers (#N).")
        return run_agent(commander, message, model, gateway, ledger, book, recorder)

    def write_prose(diagnosis: dict, status: str) -> dict | None:
        ledger.reserved_cost = Decimal("0")                   # the scribe's turn: its share is released
        prompt, version = prompts["scribe"]
        agent = Agent(name="scribe", prompt=prompt, prompt_version=version, tools=[],
                      finish={"name": SUBMIT_PROSE, "input_schema": prose_schema,
                              "description": "The report's narrative and the dashboard summary. Call exactly once."},
                      validate=lambda p: schema_problems(p, prose_schema), max_cost=scribe_share)
        review = diagnosis.get("review") or {}
        message = (f"Incident: {incident.symptom}\nStatus: {status} "
                   f"({'approved by the auditor' if review.get('approved') else 'NOT approved by the auditor'})\n\n"
                   f"THE DIAGNOSIS:\n{json.dumps(as_cited(diagnosis, book), ensure_ascii=False, indent=1)}\n\n"
                   f"THE AUDITOR'S REVIEW:\n{json.dumps(review, ensure_ascii=False, indent=1)}\n\n"
                   f"Write the prose, then call {SUBMIT_PROSE}.")
        return run_agent(agent, message, model, gateway, ledger, book, recorder).output

    def finish(status, stop_reason, diagnosis, complete, error=None) -> InvestigationResult:
        record_finish(recorder, status, stop_reason, diagnosis, complete, error)
        return InvestigationResult(status, stop_reason, diagnosis, complete, ledger.tool_calls, ledger.tokens,
                                   ledger.cost, recorder.investigation_id, recorder.steps, "team", prompt_version,
                                   error)

    try:
        opening = first_message(incident, ledger.max_tool_calls, ledger.max_tokens, ledger.max_cost)
        if budget.max_questions is not None:
            opening += (f"\n\nThis is a ROUTINE CHECK on a small budget: at most {budget.max_questions} specialist "
                        "questions, so choose the areas that matter most.")
        result = run_agent(commander, opening, model, gateway, ledger, book, recorder)
        reason = STOP_REASON.get(result.stop_reason, result.stop_reason)
        if result.output is None:
            error = "; ".join(result.last_problems)[:2000] if reason == "invalid_diagnosis" else None
            return finish("incomplete", reason,
                          fallback_diagnosis("invalid diagnosis" if reason == "invalid_diagnosis" else reason,
                                             result.last_text, [i for i, _, _ in book.calls],
                                             result.last_problems or None), False, error=error)
        diagnosis, complete = result.output, result.complete

        # ---- the review: once, a revision if sent back, once more ----
        reviews = []
        review = audit(diagnosis)
        if review is not None:
            reviews.append(review)
        if review is not None and review["verdict"] == "send_back":
            revised = revise(diagnosis, review)
            if revised.output is not None:
                diagnosis, complete = revised.output, complete and revised.complete
                reason = STOP_REASON.get(revised.stop_reason, revised.stop_reason) if not revised.complete else reason
            review = audit(diagnosis)
            if review is not None:
                reviews.append(review)
        approved = review is not None and review["verdict"] == "approve"
        diagnosis["review"] = {"approved": approved, "rounds": len(reviews), "reviews": reviews,
                               **({} if review is not None else {"note": "the auditor couldn't complete its review"})}
        status = "incomplete" if not complete else ("completed" if approved else "unreviewed")

        # ---- the prose (never changes the verdict) ----
        prose = write_prose(diagnosis, status)
        diagnosis["prose"] = prose if prose is not None else {"note": "the scribe couldn't write the prose"}

        # ---- memory: only Atlas's own APPROVED diagnoses ----
        if status == "completed" and settings.memory_enabled and recorder.conn is not None:
            record = memory_record(incident, diagnosis, book, recorder.steps)
            if record:
                store_module.save_memory(recorder.conn, environment=incident.environment,
                                         investigation_id=recorder.investigation_id, **record)
        return finish(status, reason, diagnosis, complete)
    except Exception as error:                          # model or store outage: record it, never hide it
        message = error_detail(error)                   # the service's own words; never the request
        try:
            return finish("failed", "error",
                          fallback_diagnosis("error", "", [i for i, _, _ in book.calls], error=message),
                          False, error=message)
        except Exception:
            raise error
