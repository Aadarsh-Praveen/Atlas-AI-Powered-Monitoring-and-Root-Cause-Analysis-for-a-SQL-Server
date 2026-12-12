"""What production investigation 2 (2026-12-12) ran into, each fixed and kept fixed:

  - log_analytics_query refused 7 times for a KQL reserved word used as a name ("first", "last"),
    and once for a column that table doesn't have (CounterValue on SqlPerfCounters_CL);
  - the vendor tools couldn't connect: Neon resolves to IPv6 first, Container Apps has no IPv6 out;
  - submit_diagnosis got evidence as text holding tool-call markup ('<invoke ...>');
  - the auditor's summary was over its length limit.
(The image missing server/etl/contract.py is test_image_contents.py.)
No Azure, no database, no Foundry, no .env.

    .venv/bin/python -m pytest atlas/tests -m "not integration" -q      (from the repo root)
"""

import json
import socket
from pathlib import Path

import pytest
import yaml

from atlas.agents import engine
from atlas.agents import investigator as inv
from atlas.agents import team
from atlas.agents.testing import FakeGateway, ScriptedModel, reply
from atlas.common import pg
from atlas.mcp.tools import REGISTRY, ToolContext, ToolError
from atlas.mcp.tools import kql
from atlas.tests.test_investigator import BLOCKING, INCIDENT, good_diagnosis, settings

REPO_ROOT = Path(__file__).resolve().parents[2]
PROD_LIKE = settings(ATLAS_LA_WORKSPACE_ID="00000000-0000-0000-0000-000000000000")


# ---------------------------------------------------------------------------
# KQL: the real columns, reserved words, and hints on Log Analytics' own errors
# ---------------------------------------------------------------------------
def test_the_tool_lists_exactly_the_columns_of_schema_yml():
    schema = yaml.safe_load((REPO_ROOT / "observability" / "schema.yml").read_text(encoding="utf-8"))
    assert {t: tuple(c["name"] for c in s["columns"]) for t, s in schema["tables"].items()} == kql.COLLECTOR_COLUMNS


def test_the_description_shows_each_tables_columns_and_the_reserved_words():
    text = REGISTRY["log_analytics_query"].description
    assert "SqlPerfCounters_CL: TimeGenerated, Computer, ObjectName, CounterName, InstanceName, Value" in text
    assert "Perf: TimeGenerated, Computer, ObjectName, CounterName, InstanceName, CounterValue" in text
    assert "first, last" in text and "FirstSeen, LastSeen" in text


@pytest.mark.parametrize("query", [
    "SqlBlocking_CL | summarize first = min(TimeGenerated), last = max(TimeGenerated) by SessionId",
    "SqlWaitStats_CL | extend range = WaitTimeMs - SignalWaitTimeMs",
    "SqlXEvents_CL | project Last=TimeGenerated",
])
def test_a_reserved_word_as_a_name_is_refused_before_anything_is_sent(query):
    sent = []
    ctx = ToolContext(PROD_LIKE, cache={"log_analytics_runner": lambda *a: sent.append(a) or []})
    with pytest.raises(ToolError, match="can't name a column .* rename it, e.g. FirstSeen, LastSeen"):
        REGISTRY["log_analytics_query"].call(ctx, {"query": query})
    assert sent == []                                       # no Log Analytics call, no cost


@pytest.mark.parametrize("query", [
    'SqlXEvents_CL | where EventName == "first" | take 5',          # a VALUE, not a name
    "SqlBlocking_CL | summarize FirstSeen = min(TimeGenerated) by SessionId",
    "SqlWaitStats_CL | where WaitTimeMs >= 100 and WaitType != 'x'",
])
def test_ordinary_queries_still_pass(query):
    table, _ = kql.check_query(query, kql.LA_TABLES)
    assert table in kql.LA_TABLES


def test_log_analytics_errors_come_back_with_a_hint():
    from azure.core.exceptions import HttpResponseError

    class Refusing:
        def __init__(self, message):
            self.message = message

        def query_workspace(self, *a, **k):
            raise HttpResponseError(message=self.message)
    syntax = "Query could not be parsed at 'first' on line [1,40] Code: SYN0002"
    with pytest.raises(ToolError, match="HINT: a syntax error, often a KQL reserved word used as a name"):
        kql.run_log_analytics(ToolContext(PROD_LIKE, cache={"la_client": Refusing(syntax)}), "q", None)
    column = "'project' operator: Failed to resolve scalar expression named 'CounterValue' Code: SEM0100"
    with pytest.raises(ToolError, match="HINT: a column or function that doesn't exist on this table"):
        kql.run_log_analytics(ToolContext(PROD_LIKE, cache={"la_client": Refusing(column)}), "q", None)


def test_the_telemetry_specialist_is_told_the_same():
    telemetry = next(s for s in team.SPECIALISTS if s.name == "telemetry_specialist")
    assert "reserved" in telemetry.scope and "columns the tool lists" in telemetry.scope


# ---------------------------------------------------------------------------
# Postgres over IPv4, the name kept for TLS
# ---------------------------------------------------------------------------
NEON = "postgresql://shoplite_reader:p%40ss@ep-calm-pine-123.us-east-1.aws.neon.tech/vendordb?sslmode=require"


def fake_resolve(addresses):
    def resolve(host, port, family, kind):
        assert family == socket.AF_INET                    # only an IPv4 (A record) is asked for
        if not addresses:
            raise socket.gaierror("no A record")
        return [(socket.AF_INET, kind, 6, "", (a, port)) for a in addresses]
    return resolve


@pytest.fixture
def opened(monkeypatch):
    import psycopg
    calls = []
    monkeypatch.setattr(psycopg, "connect", lambda conninfo, **options: calls.append((conninfo, options)) or "conn")
    return calls


def test_a_neon_host_is_reached_over_ipv4_with_its_name_kept(opened):
    assert pg.connect(NEON, resolve=fake_resolve(["3.215.10.20", "3.215.10.21"]), connect_timeout=15) == "conn"
    conninfo, options = opened[0]
    assert conninfo == NEON                                 # host (for SNI and the certificate) and password unchanged
    assert options == {"connect_timeout": 15, "hostaddr": "3.215.10.20"}


@pytest.mark.parametrize("conninfo, addresses", [
    ("postgresql://u:p@127.0.0.1:5433/db", ["9.9.9.9"]),                     # already an address
    ("postgresql://u:p@db.example/db", []),                                  # no A record: as given
    ("postgresql://u:p@db.example/db?hostaddr=10.0.0.5", ["9.9.9.9"]),       # an explicit hostaddr wins
])
def test_nothing_is_added_when_there_is_nothing_to_do(opened, conninfo, addresses):
    pg.connect(conninfo, resolve=fake_resolve(addresses))
    assert "hostaddr" not in opened[0][1]


def test_the_vendor_tools_and_the_store_connect_through_it(monkeypatch):
    used = []
    monkeypatch.setattr(pg, "connect", lambda conninfo, **options: used.append(conninfo) or (_ for _ in ()).throw(
        __import__("psycopg").OperationalError("stop here")))
    s = settings(ATLAS_VENDOR_READER_URL=NEON, ATLAS_STORE_HOST="ep-x.us-east-2.aws.neon.tech",
                 ATLAS_STORE_USER="atlas", ATLAS_STORE_PASSWORD="pw")
    with pytest.raises(ToolError, match="the vendor is unreachable: stop here"):
        REGISTRY["vendor_feed_freshness"].call(ToolContext(s), {})
    with pytest.raises(ToolError, match="the Atlas store is unreachable"):
        REGISTRY["similar_past_incidents"].call(ToolContext(s), {"query": "checkout is slow"})
    assert used[0] == NEON and "ep-x.us-east-2.aws.neon.tech" in used[1]


# ---------------------------------------------------------------------------
# Finish inputs: JSON text accepted, markup explained, lengths stated
# ---------------------------------------------------------------------------
def run_single(*submissions):
    model = ScriptedModel([reply("", [("toolu_1", "blocking_chains", {})])]
                          + [reply("", [(f"toolu_s{i}", inv.SUBMIT, d)]) for i, d in enumerate(submissions)])
    return inv.investigate(INCIDENT, settings(), model, FakeGateway({"blocking_chains": BLOCKING})), model


def test_an_array_sent_as_json_text_is_accepted_as_the_array():
    diagnosis = good_diagnosis("#1")
    diagnosis["evidence"] = json.dumps(diagnosis["evidence"])                       # quoted by the model
    diagnosis["recommended_fix"] = json.dumps(diagnosis["recommended_fix"])
    result, _ = run_single(diagnosis)
    assert result.status == "completed" and isinstance(result.diagnosis["evidence"], list)


def test_markup_in_a_field_is_rejected_with_what_to_send_instead():
    broken = good_diagnosis("#1")
    broken["evidence"] = '\n<invoke name="submit_diagnosis">\n</invoke>\n'           # production run 2's commander
    result, model = run_single(broken, good_diagnosis("#1"))
    assert result.status == "completed"                                              # the retry was clean
    rejection = model.requests[2]["messages"][-1]["content"][0]["content"]
    assert ("evidence: must be a JSON array (a list), not text (the field held tool-call markup: put the value "
            "itself in the field" in rejection)
    assert "<invoke" not in rejection                                                # the bad value isn't echoed back


def test_length_problems_say_how_long_and_the_limit():
    review_schema = json.loads((REPO_ROOT / "atlas" / "agents" / "review.schema.json").read_text())
    fits = {"verdict": "approve", "objections": [], "summary": "x" * 1900}            # over the old 1,200: fine now
    assert engine.schema_problems(fits, review_schema) == []
    too_long = dict(fits, summary="x" * 2100)
    assert engine.schema_problems(too_long, review_schema) == ["summary: 2100 characters, at most 2000: shorten it"]
