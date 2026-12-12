"""Every request Atlas sends the model must be one the Messages API (Claude on Foundry) accepts; and
when the service refuses one anyway, the failure says why. Production, 2026-12-12: a team run got four
200s, then 400 'tool_choice: type "tool" and "any" are not supported for this model' when a specialist
reached its call cap (the final turn forced submit_findings), and the record said only "stopped (error)".

The strict fake model (atlas.agents.testing.StrictScriptedModel) refuses requests by the API's rules:
no empty or whitespace-only text blocks, no empty tool results, every tool_use answered by a
tool_result immediately after. No Foundry, no database, no .env.

    .venv/bin/python -m pytest atlas/tests -m "not integration" -q      (from the repo root)
"""

import logging
from types import SimpleNamespace

import pytest

from atlas.agents import engine
from atlas.agents import investigator as inv
from atlas.agents import team
from atlas.agents.model import error_detail
from atlas.agents.testing import FakeBadRequest, FakeGateway, StrictScriptedModel, reply, request_problems
from atlas.tests.test_investigator import good_diagnosis
from atlas.tests.test_service import fake_queue, make_worker, row  # noqa: F401 (fake_queue: the fixture)
from atlas.tests.test_team import BLOCKING, INCIDENT, REVIEWED, TOOLS, ask, diagnosis, findings, settings


def run_team(model):
    return team.investigate_team(INCIDENT, settings(), model, FakeGateway(TOOLS))


def every_request_was_valid(model):
    for request in model.requests:
        assert "refused" not in request, request.get("refused")
        assert request_problems(request["messages"]) == []


# ---------------------------------------------------------------------------
# The cause: an assistant turn echoed back with a whitespace-only text block
# ---------------------------------------------------------------------------
def test_the_api_rule_a_whitespace_text_block_echoed_back_is_refused():
    """What happened before the fix: the specialist's turn, sent back exactly as received."""
    turn = reply("\n\n", [("toolu_d1", "blocking_chains", {}), ("toolu_d2", "current_waits", {})])
    messages = [{"role": "user", "content": "Who is blocking?"},
                {"role": "assistant", "content": turn.raw_content},                    # as received
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_d1", "content": "x"},
                                             {"type": "tool_result", "tool_use_id": "toolu_d2", "content": "y"}]}]
    assert request_problems(messages) == ["messages.1.content.0: text content blocks must contain non-whitespace text"]
    assert engine.assistant_content(turn) == turn.raw_content[1:]                  # the fix: only the tool_use blocks


def test_a_team_run_whose_specialist_writes_whitespace_before_parallel_calls_now_succeeds():
    model = StrictScriptedModel([
        ask("toolu_c1", "database_specialist"),                                                  # commander
        reply("\n\n", [("toolu_d1", "blocking_chains", {}), ("toolu_d2", "current_waits", {})]),  # specialist
        reply(" ", [("toolu_d3", team.SUBMIT_FINDINGS, findings("#1", "#2"))]),                   # specialist
        reply("\n", [("toolu_c2", inv.SUBMIT, diagnosis("#1", "#2"))]),                           # commander
    ] + REVIEWED)
    result = run_team(model)
    assert (result.status, result.stop_reason, result.error) == ("completed", "diagnosed", None)
    every_request_was_valid(model)
    specialist_second_turn = model.requests[2]["messages"]
    assert specialist_second_turn[1]["content"] == [
        {"type": "tool_use", "id": "toolu_d1", "name": "blocking_chains", "input": {}},
        {"type": "tool_use", "id": "toolu_d2", "name": "current_waits", "input": {}}]


def test_an_empty_reply_goes_back_as_a_placeholder_not_an_empty_block():
    model = StrictScriptedModel([
        reply(""),                                                                 # nothing at all: nudged
        reply("", [("toolu_1", "blocking_chains", {})]),
        reply("", [("toolu_2", inv.SUBMIT, diagnosis("#1"))]),
    ])
    result = inv.investigate(INCIDENT, settings(), model, FakeGateway(TOOLS))
    assert result.status == "completed"
    every_request_was_valid(model)
    assert model.requests[1]["messages"][1] == {"role": "assistant", "content": [{"type": "text", "text": engine.EMPTY_TEXT}]}


def test_parallel_calls_are_answered_in_one_turn_in_order():
    model = StrictScriptedModel([
        reply("", [("toolu_1", "blocking_chains", {}), ("toolu_2", "current_waits", {}), ("toolu_3", "job_history", {})]),
        reply("", [("toolu_4", inv.SUBMIT, diagnosis("#1"))]),
    ])
    inv.investigate(INCIDENT, settings(), model, FakeGateway(TOOLS))
    every_request_was_valid(model)
    results = model.requests[1]["messages"][2]["content"]
    assert [r["tool_use_id"] for r in results] == ["toolu_1", "toolu_2", "toolu_3"]


# ---------------------------------------------------------------------------
# When the service refuses anyway: the reason is recorded and logged
# ---------------------------------------------------------------------------
def refuses_on_the_second_turn():
    def refuse(messages):
        raise FakeBadRequest("messages.4.content.0: text content blocks must contain non-whitespace text")
    return StrictScriptedModel([ask("toolu_c1", "database_specialist"), refuse])


def test_a_refusal_is_recorded_with_the_services_own_message():
    result = run_team(refuses_on_the_second_turn())
    assert (result.status, result.stop_reason) == ("failed", "error")
    assert result.error == ("model service refused the request: 400 invalid_request_error: messages.4.content.0: "
                            "text content blocks must contain non-whitespace text (request id req_fake)")
    summary = result.diagnosis["summary"]
    assert "stopped (error)" in summary and "Cause: model service refused the request: 400" in summary
    assert INCIDENT.symptom not in result.error                     # the request itself is never in it


def test_error_detail_reads_only_the_response():
    refusal = FakeBadRequest("messages.2: tool_use ids were found without tool_result blocks")
    assert error_detail(refusal).startswith("model service refused the request: 400 invalid_request_error: messages.2")
    assert error_detail(TimeoutError("read timed out")) == "TimeoutError: read timed out"
    assert len(error_detail(RuntimeError("x" * 5000))) < 600


def test_the_worker_logs_a_failed_investigation_at_error(fake_queue, caplog):  # noqa: F811
    fake_queue["queued"] = [row(7)]

    def failed(incident, conn, incident_id):
        return SimpleNamespace(status="failed", stop_reason="error", cost_usd=0.09, investigation_id=42,
                               tool_calls=15, error="model service refused the request: 400 invalid_request_error: x")
    w, _ = make_worker(fake_queue, investigate=failed)
    with caplog.at_level(logging.ERROR, logger="atlas.worker"):
        w.run_once()
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert errors == ["incident 7: investigation 42 failed after 15 tool call(s): "
                      "model service refused the request: 400 invalid_request_error: x"]


# ---------------------------------------------------------------------------
# No forced tool_choice: Foundry refuses type "tool" and "any" (production, 2026-12-12)
# ---------------------------------------------------------------------------


def test_the_strict_model_refuses_a_forced_tool_choice_like_foundry():
    for forced in ({"type": "tool", "name": inv.SUBMIT}, {"type": "any"}):
        with pytest.raises(FakeBadRequest, match='tool_choice: type "tool" and "any" are not supported'):
            StrictScriptedModel([reply("x")]).create(system="s", messages=[{"role": "user", "content": "hi"}],
                                                     tools=[], max_tokens=10, tool_choice=forced)


def no_forced_choice(model):
    assert all(r.get("tool_choice") is None for r in model.requests)
    every_request_was_valid(model)


def test_a_single_run_reaching_its_call_budget_finishes_with_auto_only():
    model = StrictScriptedModel([reply("", [(f"toolu_{i}", "blocking_chains", {})]) for i in (1, 2)]
                                + [reply("", [("toolu_f", inv.SUBMIT, good_diagnosis("toolu_2"))])])
    result = inv.investigate(INCIDENT, settings(ATLAS_MAX_TOOL_CALLS="2"), model, FakeGateway({"blocking_chains": BLOCKING}))
    assert (result.status, result.stop_reason, result.error) == ("incomplete", "budget_tool_calls", None)
    assert result.diagnosis["root_cause"]                       # the model's own diagnosis, not the fallback
    no_forced_choice(model)


def test_a_team_run_whose_specialist_reaches_its_cap_finishes_with_auto_only():
    """Investigation 1's path: a specialist reached its call cap, and its final turn used to force
    submit_findings. Now it's asked for in words, and the run completes."""
    model = StrictScriptedModel([
        ask("toolu_c1", "database_specialist"),
        reply("", [("toolu_d1", "blocking_chains", {})]),
        reply("", [("toolu_d2", "current_waits", {})]),
        reply("", [("toolu_d3", team.SUBMIT_FINDINGS, findings("#1", "#2"))]),        # the final turn
        reply("", [("toolu_c2", inv.SUBMIT, diagnosis("#1"))]),
    ] + REVIEWED)
    result = team.investigate_team(INCIDENT, settings(ATLAS_SPECIALIST_MAX_TOOL_CALLS="2"), model, FakeGateway(TOOLS))
    assert (result.status, result.error) == ("completed", None)
    no_forced_choice(model)


def test_text_first_then_the_tool_after_one_follow_up():
    gateway = FakeGateway({"blocking_chains": BLOCKING})
    model = StrictScriptedModel([
        reply("", [("toolu_1", "blocking_chains", {})]),
        reply("I think session 67 is the head blocker; here is my diagnosis in words."),       # no tool call
        reply("", [("toolu_f", inv.SUBMIT, good_diagnosis("toolu_1"))]),                     # after the follow-up
    ])
    result = inv.investigate(INCIDENT, settings(ATLAS_MAX_TOOL_CALLS="1"), model, gateway)
    assert (result.status, result.stop_reason) == ("incomplete", "budget_tool_calls")
    assert result.diagnosis["root_cause"] and len(model.requests) == 3
    follow_up = model.requests[2]["messages"][-1]
    assert follow_up["role"] == "user" and f"You haven't called {inv.SUBMIT}" in follow_up["content"]
    no_forced_choice(model)


def test_a_data_tool_on_the_final_turn_is_refused_then_the_tool_is_asked_for_again():
    gateway = FakeGateway({"blocking_chains": BLOCKING, "current_waits": "{}"})
    model = StrictScriptedModel([
        reply("", [("toolu_1", "blocking_chains", {})]),
        reply("", [("toolu_2", "current_waits", {})]),                    # final turn: not run
        reply("", [("toolu_f", inv.SUBMIT, good_diagnosis("toolu_1"))]),
    ])
    result = inv.investigate(INCIDENT, settings(ATLAS_MAX_TOOL_CALLS="1"), model, gateway)
    assert result.diagnosis["root_cause"] and result.tool_calls == 1
    assert [name for name, _ in gateway.calls] == ["blocking_chains"]     # current_waits never ran
    last_user = model.requests[2]["messages"][-1]["content"]
    assert last_user[0]["is_error"] and "wasn't run" in last_user[0]["content"]
    assert last_user[-1] == {"type": "text", "text": f"You haven't called {inv.SUBMIT}. Call it now, once, "
                                                    "with what you have (say what's unconfirmed); no other tools."}
    no_forced_choice(model)


def test_the_follow_up_is_bounded_then_the_run_stops_incomplete():
    model = StrictScriptedModel([
        reply("", [("toolu_1", "blocking_chains", {})]),
        reply("Still thinking."),
        reply("Still thinking, again."),                                  # ignored the one follow-up
    ])
    result = inv.investigate(INCIDENT, settings(ATLAS_MAX_TOOL_CALLS="1"), model, FakeGateway({"blocking_chains": BLOCKING}))
    assert (result.status, result.stop_reason) == ("incomplete", "budget_tool_calls")
    assert len(model.requests) == 1 + 1 + engine.FINAL_RETRIES            # first turn, final turn, one retry
    assert "stopped (budget_tool_calls)" in result.diagnosis["summary"]    # Atlas's fallback record
    no_forced_choice(model)


def test_the_commander_answering_in_text_after_nearly_spent_still_submits_after_the_follow_up():
    model = StrictScriptedModel([
        ask("toolu_c1", "database_specialist"),
        reply("", [("toolu_d1", "blocking_chains", {}), ("toolu_d2", "current_waits", {})]),
        reply("", [("toolu_d3", team.SUBMIT_FINDINGS, findings("#1"))]),
        reply("The evidence points at session 67."),                     # commander, final turn: text only
        reply("", [("toolu_c2", inv.SUBMIT, diagnosis("#1"))]),          # after the follow-up
    ] + REVIEWED)
    result = team.investigate_team(INCIDENT, settings(ATLAS_TEAM_MAX_TOOL_CALLS="2"), model, FakeGateway(TOOLS))
    assert result.diagnosis["root_cause"] and result.status == "incomplete"     # submitted under a spent budget
    assert result.diagnosis["review"]["approved"] is True
    no_forced_choice(model)
