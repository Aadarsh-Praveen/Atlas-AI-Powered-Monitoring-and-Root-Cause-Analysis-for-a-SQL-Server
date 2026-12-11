"""Unit tests for the SQL Server and operations tools: no database, no .env.

    atlas/.venv/bin/python -m pytest atlas/tests -m "not integration" -v     (from the repo root)

What they prove without a server: every tool is well formed; arguments are
checked (no injection through a database name, no unknown arguments); time
windows are bounded; the pure helpers (blocking chains, log-chain gaps, plan,
deadlock and blocked-process summaries) are right; and, statically, every
query reads only allowed objects and writes nothing.
"""

import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import jsonschema
import pytest

from atlas.mcp.tools import REGISTRY, SQL_QUERIES, ToolContext, ToolError
from atlas.mcp.tools.base import evidence, parse_window, plain
from atlas.mcp.tools.operations import log_chain_gaps, summarize_blocked_process, summarize_deadlock
from atlas.mcp.tools.sqlserver_history import summarize_plan
from atlas.mcp.tools.sqlserver_live import build_chains

NOW = datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# The registry
# ---------------------------------------------------------------------------
def test_every_tool_is_well_formed():
    assert len(REGISTRY) >= 20
    for tool in REGISTRY.values():
        assert re.fullmatch(r"[a-z][a-z_]{2,63}", tool.name), tool.name       # also a valid Claude tool name
        assert len(tool.description) > 60, tool.name
        jsonschema.Draft202012Validator.check_schema(tool.parameters)
        assert tool.parameters["additionalProperties"] is False, tool.name


@pytest.mark.parametrize("name, arguments", [
    ("index_list", {"database": "SalesDB; DROP TABLE dbo.orders"}),
    ("index_list", {"database": "master"}),
    ("index_list", {"database": "SalesDB", "table": "orders; SELECT 1"}),
    ("query_store_top_queries", {"database": "SalesDB", "order_by": "1; --"}),
    ("blocking_chains", {"unexpected": 1}),
    ("query_plans", {"database": "SalesDB"}),                       # query_id is required
    ("wait_stats_delta", {"seconds": 600}),
    ("extended_events", {"kind": "everything"}),
])
def test_bad_arguments_are_refused_before_anything_runs(name, arguments):
    ctx = ToolContext(settings=None)          # no SQL Server: a refusal must come first
    with pytest.raises(ToolError, match="invalid arguments"):
        REGISTRY[name].call(ctx, arguments)


def test_the_time_window_is_bounded():
    start, end = parse_window(None, None, now=NOW)
    assert (start, end) == (NOW - timedelta(hours=1), NOW)
    with pytest.raises(ToolError, match="reversed"):
        parse_window("2026-12-01T15:00:00Z", "2026-12-01T14:00:00Z", now=NOW)
    with pytest.raises(ToolError, match="narrow it down"):
        parse_window("2026-11-01T00:00:00Z", "2026-12-01T00:00:00Z", now=NOW)
    with pytest.raises(ToolError, match="time zone"):
        parse_window("2026-12-01T14:00:00", None, now=NOW)
    start, _ = parse_window("2026-12-01T09:20:00-05:00", "2026-12-01T15:00:00Z", now=NOW)
    assert start == datetime(2026, 12, 1, 14, 20, tzinfo=timezone.utc)


def test_evidence_is_plain_json_with_utc_times_and_a_truncation_flag():
    rows = [{"t": datetime(2026, 12, 1, 14, 20), "n": Decimal("1.5"), "h": b"\x01\xab", "s": "x" * 5000}] * 3
    result = evidence("x", rows, source="test", limit=2)
    assert (result["row_count"], result["truncated"]) == (2, True)
    row = result["rows"][0]
    assert row["t"] == "2026-12-01T14:20:00Z" and row["n"] == 1.5 and row["h"] == "0x01AB"
    assert "more characters" in row["s"] and len(row["s"]) < 5000
    assert plain({"a": [Decimal("2")]}) == {"a": [2.0]}


# ---------------------------------------------------------------------------
# Static checks on every query: allowed objects only, no writes
# ---------------------------------------------------------------------------
ALLOWED_PREFIXES = ("sys.", "msdb.dbo.", "DBA.dbo.", "SalesDB.ops.", "ReportingDB.ops.")
CTES_AND_FUNCTIONS = {"per_plan", "per_query", "multi", "STRING_SPLIT"}
SOURCE = re.compile(r"\b(?:FROM|JOIN|APPLY)\s+([A-Za-z_][\w.]*)")
WRITES = re.compile(r"\b(INSERT|UPDATE|DELETE|MERGE|DROP|ALTER|CREATE|TRUNCATE|EXEC|EXECUTE|GRANT|REVOKE|DENY|"
                    r"KILL|BACKUP|RESTORE|DBCC|RECONFIGURE|SHUTDOWN|BULK|OPENROWSET|OPENQUERY|xp_\w+)\b")


@pytest.mark.parametrize("name", sorted(SQL_QUERIES))
def test_every_query_reads_only_allowed_objects(name):
    sql = SQL_QUERIES[name]
    for target in SOURCE.findall(sql):
        assert target.startswith(ALLOWED_PREFIXES) or target in CTES_AND_FUNCTIONS, f"{name} reads {target}"


@pytest.mark.parametrize("name", sorted(SQL_QUERIES))
def test_no_query_writes_or_runs_anything(name):
    assert not WRITES.findall(SQL_QUERIES[name]), name


def test_the_static_check_would_catch_a_business_table():
    assert SOURCE.findall("SELECT * FROM SalesDB.dbo.orders AS o JOIN sys.objects AS s ON 1=1") == \
        ["SalesDB.dbo.orders", "sys.objects"]
    assert WRITES.findall("SELECT 1; EXEC sp_who")


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------
def test_blocking_chains_find_the_head_and_everyone_behind_it():
    # 51 blocks 52 and 53; 53 blocks 54. Separately, 60 blocks 61.
    blocked = [{"session_id": 52, "blocking_session_id": 51}, {"session_id": 53, "blocking_session_id": 51},
               {"session_id": 54, "blocking_session_id": 53}, {"session_id": 61, "blocking_session_id": 60}]
    assert build_chains(blocked) == [{"head_session_id": 51, "blocked_session_ids": [52, 53, 54]},
                                     {"head_session_id": 60, "blocked_session_ids": [61]}]


def test_a_blocking_cycle_doesnt_loop_forever():
    chains = build_chains([{"session_id": 1, "blocking_session_id": 2}, {"session_id": 2, "blocking_session_id": 1}])
    assert chains and all(isinstance(c["blocked_session_ids"], list) for c in chains)


def test_log_chain_gaps():
    def log(i, first, last):
        return {"backup_set_id": i, "backup_type": "LOG", "first_lsn": Decimal(first), "last_lsn": Decimal(last)}
    unbroken = [log(1, 100, 200), log(2, 200, 300), log(3, 300, 400)]
    assert log_chain_gaps(list(reversed(unbroken))) == []
    broken = [log(1, 100, 200), log(3, 350, 400)]
    assert log_chain_gaps(broken) == [{"after_backup_set_id": 1, "before_backup_set_id": 3,
                                       "previous_last_lsn": Decimal(200), "next_first_lsn": Decimal(350)}]


PLAN = """<ShowPlanXML xmlns="http://schemas.microsoft.com/sqlserver/2004/07/showplan"><BatchSequence><Batch>
<Statements><StmtSimple StatementSubTreeCost="12.5"><QueryPlan>
<MissingIndexes><MissingIndexGroup Impact="87.3"><MissingIndex Database="[SalesDB]" Schema="[dbo]" Table="[orders]">
<ColumnGroup Usage="EQUALITY"><Column Name="[customer_id]"/></ColumnGroup>
<ColumnGroup Usage="INCLUDE"><Column Name="[total]"/></ColumnGroup></MissingIndex></MissingIndexGroup></MissingIndexes>
<ParameterList><ColumnReference Column="@email" ParameterCompiledValue="'jane@example.com'"/></ParameterList>
<RelOp PhysicalOp="Clustered Index Scan" EstimateRows="1000000" EstimatedTotalSubtreeCost="12.4">
<Warnings><PlanAffectingConvert/></Warnings>
<IndexScan><Object Database="[SalesDB]" Schema="[dbo]" Table="[orders]" Index="[PK_orders]"/></IndexScan></RelOp>
</QueryPlan></StmtSimple></Statements></Batch></BatchSequence></ShowPlanXML>"""


def test_a_plan_summary_shows_scans_missing_indexes_and_warnings_but_no_parameter_values():
    summary = summarize_plan(PLAN)
    assert summary["estimated_statement_cost"] == 12.5
    assert summary["data_access"][0] == {"operator": "Clustered Index Scan", "object": "dbo.orders",
                                         "index": "PK_orders", "estimated_rows": 1000000.0, "estimated_cost": 12.4}
    assert summary["missing_indexes"][0]["equality"] == ["customer_id"]
    assert summary["missing_indexes"][0]["impact_pct"] == 87.3
    assert summary["warnings"] == ["PlanAffectingConvert"]
    assert "jane@example.com" not in str(summary)         # compiled parameter values are customer data


DEADLOCK_EVENT = """<event name="xml_deadlock_report"><data name="xml_report"><value>
<deadlock><victim-list><victimProcess id="process1"/></victim-list>
<process-list>
<process id="process1" spid="57" clientapp="SQLCMD" loginname="sa" lockMode="U" waitresource="KEY: 5:1" isolationlevel="read committed (2)">
<executionStack><frame procname="adhoc">UPDATE dbo.inventory SET quantity = quantity - 1 WHERE product_id = 2</frame></executionStack>
<inputbuf>BEGIN TRAN; UPDATE dbo.inventory ...</inputbuf></process>
<process id="process2" spid="58" clientapp="ShopLite-API/1.2.0" loginname="shoplite_app" lockMode="U">
<executionStack><frame procname="adhoc">UPDATE dbo.inventory SET quantity = quantity - 1 WHERE product_id = 1</frame></executionStack></process>
</process-list>
<resource-list>
<keylock objectname="SalesDB.dbo.inventory" indexname="PK_inventory" mode="X">
<owner-list><owner id="process2" mode="X"/></owner-list><waiter-list><waiter id="process1" mode="U"/></waiter-list></keylock>
</resource-list></deadlock></value></data></event>"""


def test_a_deadlock_summary_names_the_victim_the_processes_and_the_resources():
    summary = summarize_deadlock(DEADLOCK_EVENT)
    assert summary["victim_spids"] == ["57"]
    assert {p["client_app"] for p in summary["processes"]} == {"SQLCMD", "ShopLite-API/1.2.0"}
    assert summary["processes"][0]["statement"].startswith("UPDATE dbo.inventory")
    assert summary["resources"] == [{"type": "keylock", "object": "SalesDB.dbo.inventory", "index": "PK_inventory",
                                     "mode": "X", "held_by": ["58"], "wanted_by": ["57"]}]


BLOCKED_EVENT = """<event name="blocked_process_report"><data name="blocked_process"><value>
<blocked-process-report><blocked-process><process spid="61" waittime="15000" waitresource="KEY: 5:7"
clientapp="ShopLite-API/1.2.0"><inputbuf>SELECT ...</inputbuf></process></blocked-process>
<blocking-process><process spid="60" status="sleeping" trancount="1" clientapp="Microsoft SQL Server Management Studio - Query">
<inputbuf>BEGIN TRAN; UPDATE dbo.products SET price = price</inputbuf></process></blocking-process>
</blocked-process-report></value></data></event>"""


def test_a_blocked_process_summary_shows_both_sides():
    summary = summarize_blocked_process(BLOCKED_EVENT)
    assert (summary["blocked"]["spid"], summary["blocked"]["wait_ms"]) == ("61", "15000")
    assert (summary["blocking"]["spid"], summary["blocking"]["status"], summary["blocking"]["transaction_count"]) == \
        ("60", "sleeping", "1")
    assert summary["blocking"]["input_buffer"].startswith("BEGIN TRAN")
