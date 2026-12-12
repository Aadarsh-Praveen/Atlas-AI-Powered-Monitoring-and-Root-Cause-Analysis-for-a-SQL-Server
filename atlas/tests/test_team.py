"""Unit tests for Phase 7 B1: the team on the shared engine, with a scripted model (one
script for every agent, in call order) and fake tools. No Foundry, no database, no .env.

    .venv/bin/python -m pytest atlas/tests -m "not integration" -v     (from the repo root)
"""

import json
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from atlas.agents import investigator as inv
from atlas.agents import team
from atlas.agents.testing import FakeGateway, ScriptedModel, reply
from atlas.common.settings import load_settings
from atlas.common.store.cost import Usage

WINDOW = (datetime(2026, 12, 10, 14, 0, tzinfo=timezone.utc), datetime(2026, 12, 10, 14, 30, tzinfo=timezone.utc))
INCIDENT = inv.Incident("checkout is slow", *WINDOW)
BLOCKING = '{"tool":"blocking_chains","rows":[{"head":{"session_id":67,"program_name":"SSMS"}}]}'
WAITS = '{"tool":"current_waits","rows":[{"wait_type":"LCK_M_S","waiting_tasks":2}]}'
JOBS = '{"tool":"job_history","rows":[]}'
TOOLS = {"blocking_chains": BLOCKING, "current_waits": WAITS, "job_history": JOBS,
         "vendor_feed_freshness": '{"tool":"vendor_feed_freshness"}', "knowledge_search": '{"rows":[]}'}


def settings(**env):
    return load_settings(environ=dict(env), load_files=False)


def findings(*refs, summary="Session 67 (SSMS) holds locks that block the API's reads."):
    return {"summary": summary,
            "findings": [{"finding": f"A fact shown by call {r}, with its numbers.", "tool_use_id": r,
                          "bearing": "supports"} for r in refs],
            "ruled_in": ["an open transaction holding locks"], "ruled_out": [], "open_questions": []}


def diagnosis(*refs):
    return {"summary": "Session 67 (SSMS) held an open transaction from 14:05 UTC that blocked checkout reads.",
            "root_cause": "An uncommitted UPDATE on dbo.inventory in session 67.", "confidence": "high",
            "evidence": [{"finding": f"Shown by call {r}: the head blocker and its locks.", "tool_use_id": r,
                          "supports": "root_cause"} for r in refs],
            "recommended_fix": {"action": "Have session 67 commit or roll back; otherwise KILL 67.",
                                "risk": "Its uncommitted work is rolled back."},
            "verify_fix": ["blocking_chains returns no chains"], "open_questions": []}


APPROVE = reply("", [("toolu_review", "submit_review",
                        {"verdict": "approve", "objections": [],
                         "summary": "Every claim is backed by the cited results; alternatives were checked."})])
PROSE = reply("", [("toolu_prose", "submit_report_prose",
                    {"narrative": "Checkout slowed because an open SSMS transaction held locks on inventory rows. "
                                  "Ending that transaction restores normal service.",
                     "dashboard_summary": "Open SSMS transaction blocking checkout reads; commit, roll back or end it."})])
REVIEWED = [APPROVE, PROSE]                     # the auditor approves, the scribe writes


def ask(call_id, specialist, question="Who is blocking whom right now, and since when?"):
    return reply("", [(call_id, f"ask_{specialist}", {"question": question})])


def run(model, gateway=None, **env):
    return team.investigate_team(INCIDENT, settings(**env), model, gateway or FakeGateway(TOOLS))


# ---------------------------------------------------------------------------
# Delegation
# ---------------------------------------------------------------------------
def test_the_commander_delegates_and_diagnoses_from_the_specialists_findings():
    model = ScriptedModel([
        ask("toolu_c1", "database_specialist"),                                    # commander
        reply("", [("toolu_d1", "blocking_chains", {}), ("toolu_d2", "current_waits", {})]),   # specialist
        reply("", [("toolu_d3", team.SUBMIT_FINDINGS, findings("#1", "#2"))]),       # specialist
        reply("", [("toolu_c2", inv.SUBMIT, diagnosis("#1", "#2"))]),                # commander
    ] + REVIEWED)
    result = run(model)
    assert (result.status, result.stop_reason, result.mode) == ("completed", "diagnosed", "team")
    assert [e["tool_use_id"] for e in result.diagnosis["evidence"]] == ["toolu_d1", "toolu_d2"]
    # What the commander was handed: the findings, citations as #N, marked complete.
    handed = json.loads(model.requests[3]["messages"][-1]["content"][0]["content"])
    assert handed["specialist"] == "database_specialist" and handed["status"] == "complete"
    assert [f["tool_use_id"] for f in handed["findings"]] == ["#1", "#2"] and handed["tool_calls"] == 2
    assert result.tool_calls == 2                       # data calls only: not the ask, not the submissions


def test_every_step_is_tagged_with_its_agent():
    model = ScriptedModel([
        ask("toolu_c1", "database_specialist"),
        reply("", [("toolu_d1", "blocking_chains", {})]),
        reply("", [("toolu_d2", team.SUBMIT_FINDINGS, findings("#1"))]),
        reply("", [("toolu_c2", inv.SUBMIT, diagnosis("#1"))]),
    ] + REVIEWED)
    steps = [(s.agent, s.kind, s.tool_name) for s in run(model).steps]
    assert steps == [
        ("commander", "model_turn", None),
        ("database_specialist", "model_turn", None),
        ("database_specialist", "tool_call", "blocking_chains"),
        ("database_specialist", "model_turn", None),
        ("database_specialist", "tool_call", team.SUBMIT_FINDINGS),
        ("commander", "tool_call", "ask_database_specialist"),
        ("commander", "model_turn", None),
        ("commander", "tool_call", inv.SUBMIT),
        ("auditor", "model_turn", None),
        ("auditor", "tool_call", "submit_review"),
        ("scribe", "model_turn", None),
        ("scribe", "tool_call", "submit_report_prose"),
    ]


def test_call_numbers_are_global_across_specialists():
    model = ScriptedModel([
        ask("toolu_c1", "database_specialist"),
        reply("", [("toolu_d1", "blocking_chains", {}), ("toolu_d2", "current_waits", {})]),
        reply("", [("toolu_d3", team.SUBMIT_FINDINGS, findings("#1"))]),
        ask("toolu_c2", "operations_specialist", "Did any SQL Agent job fail or run long in the window?"),
        reply("", [("toolu_o1", "job_history", {})]),                              # this is call #3
        reply("", [("toolu_o2", team.SUBMIT_FINDINGS, findings("#3", summary="No job ran or failed in the window."))]),
        reply("", [("toolu_c3", inv.SUBMIT, diagnosis("#1", "#3"))]),
    ] + REVIEWED)
    result = run(model)
    assert result.status == "completed"
    handed = json.loads(model.requests[6]["messages"][-1]["content"][0]["content"])
    assert handed["specialist"] == "operations_specialist" and handed["findings"][0]["tool_use_id"] == "#3"
    assert [e["tool_use_id"] for e in result.diagnosis["evidence"]] == ["toolu_d1", "toolu_o1"]


def test_a_specialist_can_only_use_its_own_tools():
    gateway = FakeGateway(TOOLS)
    model = ScriptedModel([
        ask("toolu_c1", "database_specialist"),
        reply("", [("toolu_d1", "vendor_feed_freshness", {})]),                    # not a database tool
        reply("", [("toolu_d2", "blocking_chains", {})]),
        reply("", [("toolu_d3", team.SUBMIT_FINDINGS, findings("#1"))]),
        reply("", [("toolu_c2", inv.SUBMIT, diagnosis("#1"))]),
    ] + REVIEWED)
    result = run(model, gateway)
    assert ("vendor_feed_freshness", {}) not in gateway.calls                      # never reached the tools
    refused = model.requests[2]["messages"][-1]["content"][0]
    assert refused["is_error"] and "isn't one of your tools" in refused["content"]
    assert result.status == "completed"


def test_the_commander_has_no_data_tools_only_knowledge_and_its_team():
    model = ScriptedModel([reply("", [("toolu_c1", "blocking_chains", {})]), reply("hmm"), reply("still hmm")])
    run(model)
    offered = {t["name"] for t in model.requests[0]["tools"]}
    assert offered == {"knowledge_search", inv.SUBMIT} | {f"ask_{s.name}" for s in team.SPECIALISTS}
    refused = model.requests[1]["messages"][-1]["content"][0]
    assert refused["is_error"] and "isn't one of your tools" in refused["content"]


# ---------------------------------------------------------------------------
# Budgets: one per incident, a cap per specialist question
# ---------------------------------------------------------------------------
def test_a_specialist_hitting_its_cap_returns_partial_findings():
    model = ScriptedModel([
        ask("toolu_c1", "database_specialist"),
        reply("", [("toolu_d1", "blocking_chains", {})]),
        reply("", [("toolu_d2", "current_waits", {})]),
        reply("", [("toolu_d3", team.SUBMIT_FINDINGS, findings("#1", "#2"))]),     # forced final
        reply("", [("toolu_c2", inv.SUBMIT, diagnosis("#1"))]),
    ] + REVIEWED)
    result = run(model, ATLAS_SPECIALIST_MAX_TOOL_CALLS="2")
    assert model.requests[3]["tool_choice"] is None and "Budget nearly spent" in model.requests[3]["messages"][-1]["content"]
    handed = json.loads(model.requests[4]["messages"][-1]["content"][0]["content"])
    assert handed["status"] == "partial (budget_tool_calls)" and handed["tool_calls"] == 2
    assert result.status == "completed"


def test_the_incident_budget_is_shared_across_specialists():
    # 2 tool calls for the whole incident: the specialist uses both, is forced to return its findings,
    # and the Commander is then forced to submit: nothing is left for another question.
    model = ScriptedModel([
        ask("toolu_c1", "database_specialist"),
        reply("", [("toolu_d1", "blocking_chains", {}), ("toolu_d2", "current_waits", {})]),
        reply("", [("toolu_d3", team.SUBMIT_FINDINGS, findings("#1"))]),
        reply("", [("toolu_c2", inv.SUBMIT, diagnosis("#1"))]),
    ] + REVIEWED)
    result = run(model, ATLAS_TEAM_MAX_TOOL_CALLS="2")
    assert result.tool_calls == 2
    assert [r["tool_choice"] for r in model.requests[:4]] == [None] * 4      # asked for in words, never forced
    assert team.SUBMIT_FINDINGS in model.requests[2]["messages"][-1]["content"]
    assert inv.SUBMIT in model.requests[3]["messages"][-1]["content"]
    # Submitted under a spent budget: incomplete, even though the auditor approved it.
    assert (result.status, result.complete, result.diagnosis["review"]["approved"]) == ("incomplete", False, True)


def test_a_question_is_refused_when_too_little_money_is_left():
    # $0.16 for the incident, almost no review reserve: the Commander can still work, but after keeping
    # its own reserve ($0.15) a question would get under $0.03, so the ask is refused.
    model = ScriptedModel([
        ask("toolu_c1", "database_specialist"),
        reply("", [("toolu_c2", "knowledge_search", {"query": "inventory locks"})]),
        reply("", [("toolu_c3", inv.SUBMIT, diagnosis("#1"))]),
    ] + REVIEWED)
    result = run(model, ATLAS_TEAM_MAX_COST_USD="0.16", ATLAS_AUDITOR_MAX_COST_USD="0.001",
                 ATLAS_SCRIBE_MAX_COST_USD="0.001")
    assert result.status != "failed"
    refused = model.requests[1]["messages"][-1]["content"][0]
    assert refused["is_error"] and "budget is nearly spent" in refused["content"]
    assert not any(s.agent == "database_specialist" for s in result.steps)       # it never ran


def test_the_team_cost_cap_holds_and_keeps_the_review_reserve():
    heavy = Usage(input_tokens=60_000, output_tokens=2_000)                        # $0.14 per call
    script = []
    for i in range(6):
        script += [ask(f"toolu_c{i}", "database_specialist", "Is anything blocking right now, and who?"),
                   reply("", [(f"toolu_d{i}", "blocking_chains", {})], usage=heavy),
                   reply("", [(f"toolu_f{i}", team.SUBMIT_FINDINGS, findings(f"#{i + 1}"))], usage=heavy)]
    script += [reply("", [("toolu_end", inv.SUBMIT, diagnosis("#1"))], usage=heavy)] * 3
    result = run(ScriptedModel(script + REVIEWED), ATLAS_TEAM_MAX_COST_USD="1.00")
    review = Decimal("0.20") + Decimal("0.15")
    investigation = sum(s.cost_usd or 0 for s in result.steps if s.agent not in ("auditor", "scribe"))
    assert investigation <= Decimal("1.00") - review       # the commander and specialists left the review's share
    assert result.cost_usd <= Decimal("1.00")              # and the whole incident stays under its cap
    assert result.diagnosis is not None


def test_the_specialist_is_told_its_budget_share():
    model = ScriptedModel([
        ask("toolu_c1", "database_specialist"),
        reply("", [("toolu_d1", "blocking_chains", {})]),
        reply("", [("toolu_d2", team.SUBMIT_FINDINGS, findings("#1"))]),
        reply("", [("toolu_c2", inv.SUBMIT, diagnosis("#1"))]),
    ] + REVIEWED)
    result = run(model)
    first = model.requests[1]["messages"][0]["content"]
    assert "at most 15 tool calls and $0.40" in first and "The Commander asks:" in first
    assert result.status == "completed"


# ---------------------------------------------------------------------------
# Prompts and definitions
# ---------------------------------------------------------------------------
def test_team_prompts_are_versioned_and_filled_in():
    text, version = inv.load_prompt(inv.PROMPTS_DIR / "commander.md")
    assert version == "commander-1.2" and "{team}" in text and "<!--" not in text
    text, version = inv.load_prompt(inv.PROMPTS_DIR / "specialist.md")
    assert version == "specialist-1.2" and "{scope}" in text
    model = ScriptedModel([reply("hmm"), reply("still hmm")])
    run(model)
    system = model.requests[0]["system"]
    assert "{team}" not in system and "ask_telemetry_specialist" in system


def test_every_prompt_and_scope_is_free_of_incident_names_and_heuristics():
    from atlas.tests.test_investigator import HEURISTIC_PHRASES, INCIDENT_NAMES
    told = " ".join(inv.load_prompt(p)[0] for p in inv.PROMPTS_DIR.glob("*.md"))
    told += " ".join(s.scope for s in team.SPECIALISTS)
    told = told.lower()
    assert [n for n in INCIDENT_NAMES if n in told] == []
    assert [h for h in HEURISTIC_PHRASES if h in told] == []


def test_single_mode_is_untouched_by_the_team():
    model = ScriptedModel([reply("", [("toolu_1", "blocking_chains", {})]),
                           reply("", [("toolu_2", inv.SUBMIT, diagnosis("#1"))])])
    result = inv.investigate(INCIDENT, settings(), model, FakeGateway(TOOLS))
    assert (result.status, result.mode) == ("completed", "single")
    assert {s.agent for s in result.steps} == {"investigator"}
