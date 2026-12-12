"""Unit tests for the Assistant (Phase 8, B1): scope, citations, limits (rounds, budget, time),
failures, and its prompt. A scripted model, fake records and fake tools: no store, no Foundry.

    .venv/bin/python -m pytest atlas/tests/test_assistant.py -v     (from the repo root)
"""

from decimal import Decimal

import pytest

from atlas.agents import assistant
from atlas.agents.testing import FakeGateway, ScriptedModel, reply
from atlas.common.settings import load_settings
from atlas.tests.test_investigator import HEURISTIC_PHRASES, INCIDENT_NAMES


def settings(**env):
    return load_settings(environ=dict(env), load_files=False)


class FakeRecords:
    """Two incidents in 'local': incident 1 with investigation 3, incident 2 with investigation 4;
    investigation 9 belongs to 'prod' (another environment)."""

    investigations = {
        3: {"investigation_id": 3, "incident_id": 1, "environment": "local", "status": "completed",
            "mode": "team", "symptom": "checkout is slow",
            "diagnosis": {"summary": "Session 67 blocked checkout.", "root_cause": "an open transaction"}},
        4: {"investigation_id": 4, "incident_id": 2, "environment": "local", "status": "completed", "mode": "team"},
        9: {"investigation_id": 9, "incident_id": 7, "environment": "prod", "status": "completed", "mode": "team"},
    }
    step_rows = {
        3: [{"seq": 1, "agent": "commander", "kind": "model_turn", "tool_name": None, "output_text": "planning"},
            {"seq": 2, "agent": "database_specialist", "kind": "tool_call", "tool_name": "blocking_chains",
             "input": {}, "output_text": '{"head": {"session_id": 67}, "blocked_count": 4}', "error": None}],
        4: [{"seq": 1, "agent": "commander", "kind": "model_turn", "tool_name": None, "output_text": "x"}],
    }

    def investigation(self, number):
        return self.investigations.get(number)

    def steps(self, number):
        return self.step_rows.get(number, [])

    def incident(self, number):
        return {"incident_id": number, "symptom": "checkout is slow", "source": "alert", "shown_status": "completed",
                "investigations": [{"investigation_id": 3, "status": "completed", "mode": "team",
                                    "confidence": "high", "root_cause": "an open transaction"}]}


RECORDS = FakeRecords()
KNOWLEDGE = {"runbooks/shoplite-production.md"}
INCIDENT_1 = assistant.Scope("local", 1)


def submit(answer="Session 67 held the locks.", citations=None, unknowns=None, call_id="s1"):
    return reply("", [(call_id, assistant.SUBMIT, {
        "answer": answer, "citations": citations if citations is not None else [{"kind": "step", "ref": "3/2"}],
        "unknowns": unknowns or []})])


def ask(model, question="Who was blocking?", scope=INCIDENT_1, history=None, budget=Decimal("0.10"),
        gateway=None, **env):
    return assistant.answer_question(question, scope=scope, history=history or [], records=RECORDS,
                                     settings=settings(**env), model=model, gateway=gateway or FakeGateway({}),
                                     budget=budget, knowledge_paths=KNOWLEDGE)


# ---------------------------------------------------------------------------
# Answering
# ---------------------------------------------------------------------------
def test_an_answer_reads_the_record_and_cites_a_step():
    model = ScriptedModel([reply("", [("t1", "read_investigation", {"investigation_id": 3})]),
                           reply("", [("t2", "read_step", {"investigation_id": 3, "seq": 2})]),
                           submit()])
    result = ask(model)
    assert result.status == "answered" and result.message is None
    assert result.answer["citations"] == [{"kind": "step", "ref": "3/2"}]
    assert result.prompt_version == "assistant-1.1" and result.tool_calls == 2
    assert result.cost_usd > 0 and result.input_tokens > 0
    assert [s["tool"] for s in result.steps if s["kind"] == "tool_call"] == \
        ["read_investigation", "read_step", assistant.SUBMIT]
    shown = model.requests[1]["messages"][-1]["content"][0]["content"]
    assert '"ref": "3/2"' in shown and "blocking_chains" in shown            # the step list, with refs to cite
    assert model.requests[0]["max_tokens"] == assistant.MAX_OUTPUT_TOKENS


def test_the_first_message_carries_the_incident_the_history_and_the_limits():
    model = ScriptedModel([submit()])
    history = [{"question": "What happened?", "answer": {"answer": "Checkout was blocked."}},
               {"question": "Why?", "answer": None, "message": "The Assistant ran out of time"}]
    ask(model, history=history)
    first = model.requests[0]["messages"][0]["content"]
    assert "incident 1" in first and "investigation 3: completed" in first
    assert "Q: What happened?\nA: Checkout was blocked." in first and "ran out of time" in first
    assert "about 4 tool rounds, $0.10, 90 s" in first and first.endswith("Who was blocking?")


def test_only_knowledge_and_memory_tools_are_offered():
    gateway = FakeGateway({"knowledge_search": "[]", "similar_past_incidents": "[]", "blocking_chains": "{}",
                           "log_analytics_query": "{}"})
    model = ScriptedModel([submit()])
    ask(model, gateway=gateway)
    offered = {t["name"] for t in model.requests[0]["tools"]}
    assert offered == {"knowledge_search", "similar_past_incidents", "read_investigation", "read_step",
                       assistant.SUBMIT}


# ---------------------------------------------------------------------------
# Scope and citations
# ---------------------------------------------------------------------------
def test_another_incidents_investigation_is_refused():
    model = ScriptedModel([reply("", [("t1", "read_investigation", {"investigation_id": 4})]), submit()])
    ask(model)
    refused = model.requests[1]["messages"][-1]["content"][0]
    assert refused["is_error"] and "isn't one of incident 1's investigations" in refused["content"]


def test_the_general_chat_reads_any_investigation_of_its_environment_only():
    model = ScriptedModel([reply("", [("a", "read_investigation", {"investigation_id": 4}),
                                      ("b", "read_investigation", {"investigation_id": 9})]),
                           submit(citations=[{"kind": "step", "ref": "4/1"}])])
    result = ask(model, scope=assistant.Scope("local"))
    results = model.requests[1]["messages"][-1]["content"]
    assert not results[0]["is_error"] and results[1]["is_error"]          # 9 is production's
    assert result.status == "answered"


@pytest.mark.parametrize("citation, problem", [
    ({"kind": "step", "ref": "3/7"}, "has no step 7"),
    ({"kind": "step", "ref": "4/1"}, "isn't one of incident 1's"),
    ({"kind": "step", "ref": "step 2"}, "'<investigation id>/<step number>'"),
    ({"kind": "knowledge", "ref": "runbooks/made-up.md"}, "no knowledge file"),
    ({"kind": "memory", "ref": "9"}, "isn't a past investigation of this environment"),
])
def test_citations_that_dont_resolve_are_rejected_then_fixed(citation, problem):
    model = ScriptedModel([submit(citations=[citation], call_id="bad"), submit(call_id="good")])
    result = ask(model)
    rejection = model.requests[1]["messages"][-1]["content"][0]["content"]
    assert problem in rejection
    assert result.status == "answered" and result.answer["citations"] == [{"kind": "step", "ref": "3/2"}]


def test_knowledge_and_memory_citations_that_resolve_are_accepted():
    model = ScriptedModel([submit(citations=[{"kind": "knowledge", "ref": "runbooks/shoplite-production.md"},
                                             {"kind": "memory", "ref": "4"}])])
    assert ask(model).status == "answered"


def test_no_answer_after_three_bad_ones_is_invalid():
    bad = [{"kind": "step", "ref": "3/99"}]
    model = ScriptedModel([submit(citations=bad, call_id=f"s{i}") for i in range(3)])
    result = ask(model)
    assert result.status == "invalid" and "citations check out" in result.message and result.answer is None


# ---------------------------------------------------------------------------
# Limits: rounds, budget, time; failures
# ---------------------------------------------------------------------------
def test_after_the_last_round_the_answer_is_asked_for_never_forced():
    looking = [reply("", [(f"t{i}", "read_investigation", {"investigation_id": 3})]) for i in range(2)]
    model = ScriptedModel(looking + [submit()])
    result = ask(model, ATLAS_CHAT_MAX_ROUNDS="2")
    assert result.status == "answered"
    assert [r["tool_choice"] for r in model.requests] == [None, None, None]       # Foundry refuses a forced one
    assert assistant.SUBMIT in model.requests[-1]["messages"][-1]["content"]


def test_a_budget_too_small_for_one_answer_says_so_without_calling_the_model():
    model = ScriptedModel([])
    result = ask(model, budget=Decimal("0.001"))
    assert result.status == "budget" and "$0.001" in result.message and model.requests == []


def test_out_of_time_says_so_plainly():
    model = ScriptedModel([])
    result = ask(model, ATLAS_CHAT_TIMEOUT_SECONDS="1")      # less than one model call's allowance
    assert result.status == "timeout" and result.answer is None and model.requests == []
    assert result.message.startswith("The Assistant ran out of time (1 s)")


def test_a_model_failure_is_an_answer_not_an_exception():
    def boom(messages):
        raise TimeoutError("Foundry didn't answer")
    result = ask(ScriptedModel([boom]))
    assert result.status == "failed" and "TimeoutError" in result.message and "Nothing was changed" in result.message


# ---------------------------------------------------------------------------
# The prompt and schema
# ---------------------------------------------------------------------------
def test_the_prompt_is_versioned_and_free_of_incident_names_and_heuristics():
    from atlas.agents.investigator import load_prompt
    text, version = load_prompt(assistant.PROMPT_FILE)
    assert version == "assistant-1.1" and "<!--" not in text
    lowered = text.lower()
    assert not [n for n in INCIDENT_NAMES if n.lower() in lowered]
    assert not [p for p in HEURISTIC_PHRASES if p in lowered]
    assert "cannot** see the live system" in text and "Investigate now" in text


def test_the_answer_schema_requires_citations():
    schema = assistant.load_answer_schema()
    assert schema["required"] == ["answer", "citations", "unknowns"]
    assert schema["properties"]["citations"]["items"]["properties"]["kind"]["enum"] == ["step", "knowledge", "memory"]
