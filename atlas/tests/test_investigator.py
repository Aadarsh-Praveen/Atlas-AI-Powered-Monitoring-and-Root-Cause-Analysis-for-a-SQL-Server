"""Unit tests for B4: the model client, the investigation loop, budgets, the diagnosis
check, the prompt. A scripted model and fake tools: no Foundry, no database, no .env.

    .venv/bin/python -m pytest atlas/tests -m "not integration" -v     (from the repo root)
"""

from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from atlas.agents import investigator as inv
from atlas.agents.model import AnthropicFoundryClient, ENTRA_SCOPE
from atlas.agents.testing import FakeGateway, ScriptedModel, reply
from atlas.common.settings import SettingsError, load_settings
from atlas.common.store.cost import Usage, UnknownModelPrice

WINDOW = (datetime(2026, 12, 4, 14, 0, tzinfo=timezone.utc), datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc))
INCIDENT = inv.Incident("checkout is slow since 14:20", *WINDOW)
BLOCKING = '{"tool":"blocking_chains","rows":[{"head":{"session_id":57,"program_name":"SQLCMD"},"blocked_count":4}]}'


def settings(**env):
    return load_settings(environ=dict(env), load_files=False)


def good_diagnosis(tool_use_id="toolu_1") -> dict:
    return {
        "summary": "Session 57 (SQLCMD) held an open transaction from 14:18 UTC and blocked 4 checkout sessions.",
        "root_cause": "An open transaction in session 57 holding locks on dbo.inventory.",
        "confidence": "high",
        "evidence": [{"finding": "Session 57 is the head blocker, 4 sessions blocked.", "tool_use_id": tool_use_id,
                      "supports": "root_cause"}],
        "recommended_fix": {"action": "Ask the owner of session 57 to commit or roll back; otherwise KILL 57.",
                            "commands": "KILL 57;", "risk": "Its uncommitted work is rolled back.", "urgency": "now"},
        "verify_fix": ["blocking_chains returns no chains", "API p95 back under 1.5 s"],
        "open_questions": [],
    }


# ---------------------------------------------------------------------------
# The loop
# ---------------------------------------------------------------------------
def test_a_normal_investigation_tools_then_a_valid_diagnosis():
    model = ScriptedModel([
        reply("Checking blocking first.", [("toolu_1", "blocking_chains", {})]),
        reply("", [("toolu_2", inv.SUBMIT, good_diagnosis("toolu_1"))]),
    ])
    gateway = FakeGateway({"blocking_chains": BLOCKING})
    result = inv.investigate(INCIDENT, settings(), model, gateway)
    assert (result.status, result.stop_reason, result.complete) == ("completed", "diagnosed", True)
    assert result.diagnosis["root_cause"].startswith("An open transaction")
    assert [(s.kind, s.tool_name) for s in result.steps] == [
        ("model_turn", None), ("tool_call", "blocking_chains"), ("model_turn", None), ("tool_call", inv.SUBMIT)]
    assert result.steps[3].output_text == "ACCEPTED" and result.steps[3].error is None
    assert result.steps[1].tool_use_id == "toolu_1" and result.steps[1].output_text == BLOCKING
    assert result.tool_calls == 1 and result.tokens == 2 * 2200
    # 2 calls x (2000 in x $2 + 200 out x $10) / 1M = 2 x $0.006
    assert result.cost_usd == Decimal("0.012000")
    # The model saw every offered tool plus submit_diagnosis, and the tool's result came back to it.
    tools = {t["name"] for t in model.requests[0]["tools"]}
    assert tools == {"blocking_chains", inv.SUBMIT}
    results = model.requests[1]["messages"][-1]["content"]
    assert results[0]["tool_use_id"] == "toolu_1"
    assert results[0]["content"] == "Call #1 (blocking_chains, id toolu_1):\n" + BLOCKING     # the citable number


def test_evidence_must_point_at_a_real_tool_call_of_this_investigation():
    model = ScriptedModel([
        reply("", [("toolu_1", "blocking_chains", {})]),
        reply("", [("toolu_2", inv.SUBMIT, good_diagnosis("toolu_999"))]),     # made-up id: rejected
        reply("", [("toolu_3", inv.SUBMIT, good_diagnosis("toolu_1"))]),       # fixed: accepted
    ])
    result = inv.investigate(INCIDENT, settings(), model, FakeGateway({"blocking_chains": BLOCKING}))
    assert result.status == "completed"
    rejection = model.requests[2]["messages"][-1]["content"][0]
    assert rejection["is_error"] is True and "toolu_999" in rejection["content"] and "REJECTED" in rejection["content"]


def test_a_schema_violation_is_explained_and_too_many_rejections_end_it():
    bad = good_diagnosis()
    bad["confidence"] = "certain"
    model = ScriptedModel([reply("", [("toolu_1", "blocking_chains", {})])] +
                          [reply("", [(f"toolu_s{i}", inv.SUBMIT, bad)]) for i in range(inv.MAX_SUBMIT_ATTEMPTS)])
    result = inv.investigate(INCIDENT, settings(), model, FakeGateway({"blocking_chains": BLOCKING}))
    assert (result.status, result.stop_reason, result.complete) == ("incomplete", "invalid_diagnosis", False)
    assert "confidence" in model.requests[2]["messages"][-1]["content"][0]["content"]


def test_the_tool_call_budget_asks_for_a_final_submit_marked_incomplete():
    calls = [reply("", [(f"toolu_{i}", "blocking_chains", {})]) for i in range(1, 3)]
    final = reply("", [("toolu_f", inv.SUBMIT, good_diagnosis("toolu_2"))])
    model = ScriptedModel(calls + [final])
    result = inv.investigate(INCIDENT, settings(ATLAS_MAX_TOOL_CALLS="2"), model,
                             FakeGateway({"blocking_chains": BLOCKING}))
    assert (result.status, result.stop_reason, result.complete) == ("incomplete", "budget_tool_calls", False)
    assert result.tool_calls == 2
    assert model.requests[-1]["tool_choice"] is None                       # never forced (Foundry refuses it)
    assert "Budget nearly spent" in model.requests[-1]["messages"][-1]["content"]


def test_the_dollar_cap_holds():
    heavy = Usage(input_tokens=60_000, output_tokens=2_000)                   # $0.14 per call
    model = ScriptedModel([reply("", [(f"toolu_{i}", "blocking_chains", {})], usage=heavy) for i in range(1, 20)]
                          + [reply("", [("toolu_f", inv.SUBMIT, good_diagnosis("toolu_1"))], usage=heavy)] * 2)
    result = inv.investigate(INCIDENT, settings(ATLAS_MAX_COST_USD="0.50"), model,
                             FakeGateway({"blocking_chains": BLOCKING}))
    assert result.stop_reason == "budget_cost" and result.complete is False
    assert result.cost_usd <= Decimal("0.50")


def test_the_token_budget_holds():
    model = ScriptedModel([reply("", [(f"toolu_{i}", "blocking_chains", {})], usage=Usage(30_000, 1_000))
                           for i in range(1, 20)] + [reply("", [("toolu_f", inv.SUBMIT, good_diagnosis())])] * 2)
    result = inv.investigate(INCIDENT, settings(ATLAS_MAX_TOKENS="100000"), model,
                             FakeGateway({"blocking_chains": BLOCKING}))
    assert result.stop_reason == "budget_tokens" and result.tokens <= 100_000


def test_a_model_that_stops_without_tools_is_nudged_once_then_recorded_as_giving_up():
    model = ScriptedModel([reply("I think it's blocking."), reply("Yes, blocking.")])
    result = inv.investigate(INCIDENT, settings(), model, FakeGateway({"blocking_chains": BLOCKING}))
    assert (result.status, result.stop_reason) == ("incomplete", "model_gave_up")
    assert result.diagnosis["root_cause"] is None and result.diagnosis["confidence"] == "low"
    assert "submit_diagnosis" in model.requests[1]["messages"][-1]["content"]


def test_a_refused_tool_goes_back_to_the_model_as_an_error_and_is_recorded():
    model = ScriptedModel([
        reply("", [("toolu_1", "log_analytics_query", {"query": "Heartbeat"})]),
        reply("", [("toolu_2", "blocking_chains", {})]),
        reply("", [("toolu_3", inv.SUBMIT, good_diagnosis("toolu_2"))]),
    ])
    result = inv.investigate(INCIDENT, settings(), model, FakeGateway({"blocking_chains": BLOCKING}))
    assert result.status == "completed"
    assert result.steps[1].error and "REFUSED" in result.steps[1].error
    assert model.requests[1]["messages"][-1]["content"][0]["is_error"] is True


def test_an_unknown_model_price_is_refused_before_spending_anything():
    model = ScriptedModel([])
    with pytest.raises(UnknownModelPrice):
        inv.investigate(INCIDENT, settings(ATLAS_MODEL_DEPLOYMENT="mystery"), model, FakeGateway())
    assert model.requests == []


def test_a_model_outage_is_recorded_as_failed():
    def outage(messages):
        raise ConnectionError("Foundry unreachable")
    result = inv.investigate(INCIDENT, settings(), ScriptedModel([outage]), FakeGateway())
    assert (result.status, result.stop_reason) == ("failed", "error")


def test_a_huge_tool_result_is_cut_before_it_goes_back_to_the_model():
    model = ScriptedModel([reply("", [("toolu_1", "blocking_chains", {})]),
                           reply("", [("toolu_2", inv.SUBMIT, good_diagnosis())])])
    inv.investigate(INCIDENT, settings(), model, FakeGateway({"blocking_chains": "x" * 100_000}))
    shown = model.requests[1]["messages"][-1]["content"][0]["content"]
    assert len(shown) < 31_000 and "[cut:" in shown


class RecordingConn:
    """Enough of a psycopg connection to see the store calls and the commits."""

    def __init__(self):
        self.sql, self.commits = [], 0

    def execute(self, sql, params=None):
        self.sql.append(" ".join(sql.split())[:40])
        return SimpleNamespace(fetchone=lambda: (1,))

    def commit(self):
        self.commits += 1


def test_every_step_is_stored_and_committed_as_it_happens():
    conn = RecordingConn()
    model = ScriptedModel([reply("", [("toolu_1", "blocking_chains", {})]),
                           reply("", [("toolu_2", inv.SUBMIT, good_diagnosis())])])
    result = inv.investigate(INCIDENT, settings(), model, FakeGateway({"blocking_chains": BLOCKING}), conn=conn)
    assert result.investigation_id == 1
    assert sum(s.startswith("INSERT INTO steps") for s in conn.sql) == 4          # 2 turns, 1 tool, 1 submission
    assert any(s.startswith("INSERT INTO diagnoses") for s in conn.sql)
    assert conn.commits >= 6                       # start, 4 steps, finish


# ---------------------------------------------------------------------------
# Inputs, prompt, schema
# ---------------------------------------------------------------------------
def test_an_alert_becomes_an_incident_with_a_window_around_it():
    alert = {"schemaId": "azureMonitorCommonAlertSchema", "data": {"essentials": {
        "alertRule": "shoplite-sql-blocking", "severity": "Sev2", "firedDateTime": "2026-12-04T14:25:00Z",
        "description": "Sessions blocked for over 30 seconds"}}}
    incident = inv.incident_from_alert(alert, "prod", now=datetime(2026, 12, 4, 16, 0, tzinfo=timezone.utc))
    assert incident.source == "alert" and "shoplite-sql-blocking" in incident.symptom
    assert incident.window_start == datetime(2026, 12, 4, 13, 25, tzinfo=timezone.utc)
    assert incident.window_end == datetime(2026, 12, 4, 14, 40, tzinfo=timezone.utc)
    with pytest.raises(ValueError, match="common-schema"):
        inv.incident_from_alert({"data": {}}, "prod")


def test_the_prompt_has_a_version_and_the_schema_is_valid():
    import jsonschema
    text, version = inv.load_prompt()
    assert version == "investigator-1.5" and inv.SUBMIT in text
    assert "<!--" not in text and "prompt_version" not in text          # maintainer notes aren't sent
    jsonschema.Draft202012Validator.check_schema(inv.load_schema())
    assert inv.diagnosis_problems(good_diagnosis(), inv.load_schema(), [("toolu_1", "blocking_chains")]) == []


# The injector's incident names (as identifiers), and where its answers live. Two names are
# left out on purpose because they're ordinary DBA vocabulary that tools legitimately use:
# "missing-index" (SQL Server's own "missing index suggestions") and "blocking-chain"
# (the blocking_chains tool). A text check can't tell those apart from the incident names.
INCIDENT_NAMES = ["deadlock-storm", "plan-regression", "log-growth", "cpu-exhaustion", "failed-job",
                  "api-fault", "vendor-schema-change", "stale-vendor-feed",
                  "deadlock_storm", "plan_regression", "log_growth", "cpu_exhaustion", "failed_job",
                  "api_fault", "vendor_schema_change", "stale_vendor_feed",
                  "incidents/", "ground truth", "ground-truth", "injector"]


# Diagnostic heuristics ("X usually means Y", suspect rankings) belong in the runbook under
# knowledge/, where Atlas has to search for them; the prompt teaches method, and tool
# descriptions state what the tool returns. (Owner's decision, 2026-12-04.)
HEURISTIC_PHRASES = ["classic", "suspect", "often means", "usually means", "often the clue", "good first call",
                     "forcing mistake", "= a plan regression", "means log backups stopped", "explains an etl failure",
                     "= the vendor's daily changes stopped", "high signal = cpu"]


def test_nothing_atlas_tells_the_model_ranks_suspects_or_gives_heuristics():
    from atlas.mcp.tools import REGISTRY
    text, _ = inv.load_prompt()
    told = (text + " ".join(t.description for t in REGISTRY.values())).lower()
    assert [p for p in HEURISTIC_PHRASES if p in told] == []


def test_nothing_atlas_tells_the_model_names_an_incident_or_the_injector():
    from atlas.mcp.tools import REGISTRY
    text, _ = inv.load_prompt()
    told = (text + inv.SCHEMA_FILE.read_text() + " ".join(t.description for t in REGISTRY.values())).lower()
    assert [name for name in INCIDENT_NAMES if name in told] == []


# ---------------------------------------------------------------------------
# The Foundry client (with a fake SDK: nothing leaves the machine)
# ---------------------------------------------------------------------------
def test_the_foundry_client_sends_the_deployment_name_and_parses_tool_calls():
    sent = {}
    message = SimpleNamespace(
        content=[SimpleNamespace(type="text", text="Looking."),
                 SimpleNamespace(type="tool_use", id="toolu_1", name="blocking_chains", input={})],
        stop_reason="tool_use", model="claude-sonnet-5-5",
        usage=SimpleNamespace(input_tokens=100, output_tokens=20, cache_creation_input_tokens=0,
                              cache_read_input_tokens=0))
    sdk = SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: sent.update(kw) or message))
    client = AnthropicFoundryClient(settings(ATLAS_FOUNDRY_RESOURCE="foundry-ai-atlas",
                                             ATLAS_MODEL_DEPLOYMENT="atlas-sonnet"), sdk_client=sdk)
    out = client.create(system="s", messages=[], tools=[], max_tokens=10)
    assert sent["model"] == "atlas-sonnet" and "tool_choice" not in sent           # auto: the parameter left out
    with pytest.raises(ValueError, match="isn't supported on Foundry"):           # a forced one never leaves Atlas
        client.create(system="s", messages=[], tools=[], max_tokens=10, tool_choice={"type": "tool", "name": inv.SUBMIT})
    assert out.tool_calls[0].id == "toolu_1" and out.usage.total_tokens == 120
    assert ENTRA_SCOPE == "https://ai.azure.com/.default"


def test_the_foundry_client_needs_the_resource_name():
    with pytest.raises(SettingsError, match="ATLAS_FOUNDRY_RESOURCE"):
        AnthropicFoundryClient(settings(), sdk_client=object())


# ---------------------------------------------------------------------------
# Investigation 2 (2026-12-10, local blocking chain): the right evidence, three rejected
# submissions, INCOMPLETE. Reproduced with the model's real submissions (text shortened).
# Cause: evidence had to cite the exact tool_use_id, which the model never sees in the
# tool results; it cited invented ids, then the right calls BY NUMBER ("3", "2", "4").
# ---------------------------------------------------------------------------
REAL_IDS = ["toolu_01Overview", "toolu_01Requests", "toolu_01Blocking", "toolu_01Waits"]

INV2_SUMMARY = ("Checkout and cart reads are stalling. An SSMS session (session 75, login sa) opened a transaction "
                "at 00:35:22 UTC, ran an UPDATE on dbo.inventory for 34 product_ids and never committed; its "
                "exclusive locks make the API's reads of inventory wait on LCK_M_S.")
INV2_ROOT = ("Session 75 (SSMS, sa) is idle with an open transaction begun 00:35:22 UTC: UPDATE dbo.inventory "
             "SET reorder_level = reorder_level WHERE product_id IN (...), never committed.")


def inv2_submission(evidence_refs):
    """The model's real step-9/10 submission, with its evidence citing the given refs."""
    findings = [("Head blocker is session 75: SSMS, login sa, sleeping, 1 open transaction since 00:35:22Z, "
                 "last statement UPDATE dbo.inventory. It blocks 2 sessions.", "root_cause"),
                ("Session 62 (cart items join inventory) waited on LCK_M_S 2.5 s, blocked by 75; session 59 "
                 "1.1 s, blocked by 75.", "impact"),
                ("The only current wait type is LCK_M_S: 2 tasks, longest 2802 ms, both blocked by another "
                 "session. Nothing else is waiting.", "rules_out_alternative")]
    return {"summary": INV2_SUMMARY, "root_cause": INV2_ROOT, "confidence": "high",
            "evidence": [{"finding": f, "tool_use_id": r, "supports": s} for (f, s), r in zip(findings, evidence_refs)],
            "recommended_fix": {"action": "Ask the owner of session 75 to COMMIT or ROLLBACK; if unreachable, KILL 75.",
                                "commands": "-- in session 75: ROLLBACK;\nKILL 75;",
                                "risk": "KILL rolls back the open transaction; it's a no-op update, so low risk."},
            "verify_fix": ["Run blocking_chains: it should return empty.", "Run current_waits: no LCK_M_S waits."],
            "open_questions": ["No blocked-process report: each wait was under the 10 s threshold."]}


# Step 8: the four list/object fields sent as the string "\n".
INV2_ATTEMPT_1 = {"summary": INV2_SUMMARY, "root_cause": INV2_ROOT, "confidence": "high", "evidence": "\n",
                  "recommended_fix": "\n", "verify_fix": "\n", "open_questions": "\n"}
INV2_ATTEMPT_2 = inv2_submission(["toolu_blocking_chains", "toolu_active_requests", "toolu_current_waits"])
INV2_ATTEMPT_3 = inv2_submission(["3", "2", "4"])


def inv2_model(*attempts):
    first = reply("", [(REAL_IDS[0], "server_overview", {}), (REAL_IDS[1], "active_requests", {}),
                       (REAL_IDS[2], "blocking_chains", {}), (REAL_IDS[3], "current_waits", {})])
    xe = reply("", [("toolu_01Xe", "extended_events", {"kind": "blocked_process"})])
    return ScriptedModel([first, xe] + [reply("", [(f"toolu_sub{i}", inv.SUBMIT, a)]) for i, a in enumerate(attempts)])


INV2_TOOLS = {"server_overview": '{"tool":"server_overview"}', "active_requests": '{"tool":"active_requests"}',
              "blocking_chains": BLOCKING, "current_waits": '{"tool":"current_waits","rows":[{"wait_type":"LCK_M_S"}]}',
              "extended_events": '{"tool":"extended_events","rows":[]}'}


def test_investigation_2_now_succeeds_on_its_third_submission():
    model = inv2_model(INV2_ATTEMPT_1, INV2_ATTEMPT_2, INV2_ATTEMPT_3)
    result = inv.investigate(INCIDENT, settings(), model, FakeGateway(INV2_TOOLS))
    assert (result.status, result.stop_reason, result.complete) == ("completed", "diagnosed", True)
    # "3", "2", "4" resolved to the real ids of calls #3, #2, #4; the model's citation is kept.
    assert [e["tool_use_id"] for e in result.diagnosis["evidence"]] == [REAL_IDS[2], REAL_IDS[1], REAL_IDS[3]]
    assert [e["cited_as"] for e in result.diagnosis["evidence"]] == ["3", "2", "4"]
    # Submissions are steps but not budgeted tool calls: 5 tools were called.
    assert result.tool_calls == 5
    submissions = [s for s in result.steps if s.tool_name == inv.SUBMIT]
    assert [s.output_text.split(":")[0].split("\n")[0] for s in submissions] == ["REJECTED", "REJECTED", "ACCEPTED"]


def test_investigation_2_rejections_say_why_and_list_the_valid_references():
    model = inv2_model(INV2_ATTEMPT_1, INV2_ATTEMPT_2, INV2_ATTEMPT_3)
    inv.investigate(INCIDENT, settings(), model, FakeGateway(INV2_TOOLS))
    first_rejection = model.requests[3]["messages"][-1]["content"][0]["content"]
    assert "evidence: must be a JSON array (a list), not text" in first_rejection
    assert "recommended_fix: must be a JSON object, not text" in first_rejection
    second_rejection = model.requests[4]["messages"][-1]["content"][0]["content"]
    assert "'toolu_blocking_chains' doesn't name a tool call" in second_rejection
    assert ("#1 server_overview, #2 active_requests, #3 blocking_chains, #4 current_waits, #5 extended_events"
            in second_rejection)
    # And every tool result told the model its number.
    results = model.requests[2]["messages"][-3]["content"]
    assert [r["content"].split(" (")[0] for r in results] == ["Call #1", "Call #2", "Call #3", "Call #4"]


def test_the_old_failure_three_bad_submissions_is_reported_with_every_problem():
    bad = inv2_submission(["toolu_blocking_chains", "toolu_x", "toolu_y"])
    model = inv2_model(INV2_ATTEMPT_1, bad, bad)
    result = inv.investigate(INCIDENT, settings(), model, FakeGateway(INV2_TOOLS))
    assert (result.status, result.stop_reason) == ("incomplete", "invalid_diagnosis")
    assert "The last submission was rejected" in result.diagnosis["summary"]
    assert "toolu_blocking_chains" in result.diagnosis["summary"]
    from atlas.agents.report import render
    text = render({"status": result.status, "stop_reason": result.stop_reason}, result.diagnosis, result.steps)
    section = text[text.index("## Rejected submissions"):text.index("## The run")]
    assert section.count("Step ") == 3
    assert "must be a JSON array (a list), not text" in section and "'toolu_y' doesn't name a tool call" in section


@pytest.mark.parametrize("ref, expected", [("#3", "c"), ("3", "c"), ("call 3", "c"), ("Call #3", "c"), ("c", "c"),
                                           ("#9", None), ("0", None), ("toolu_made_up", None), (None, None)])
def test_evidence_references_by_number_or_id(ref, expected):
    assert inv.resolve_ref(ref, [("a", "t1"), ("b", "t2"), ("c", "t3")]) == expected
