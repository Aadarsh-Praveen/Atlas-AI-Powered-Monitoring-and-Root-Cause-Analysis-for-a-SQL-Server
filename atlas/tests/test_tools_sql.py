"""Integration tests: every SQL Server and operations tool, run AS atlas_reader
against LOCAL Docker SQL Server, through the registry (exactly as the MCP
server and the investigator will call them).

Needs what test_reader_login.py needs (Phase 4 set up locally, the login, the
root .env's ATLAS_READER_PASSWORD), plus the root .env's SA_PASSWORD for ONE
test only: it creates real blocking on a scratch table in tempdb (no business
data touched) to see blocking_chains report it.

    atlas/.venv/bin/python -m pytest atlas/tests/test_tools_sql.py -v      (from the repo root)
"""

import os
import threading
import time

import pyodbc
import pytest

from atlas.common.settings import SettingsError, load_settings
from atlas.mcp.tools import REGISTRY, ToolContext, ToolError, to_json

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def ctx():
    settings = load_settings()
    try:
        settings.require_sql()
    except SettingsError as error:
        pytest.skip(str(error))
    if settings.sql_host not in ("localhost", "127.0.0.1"):
        pytest.exit(f"ATLAS_SQL_HOST is '{settings.sql_host}'. These tests run against local SQL Server only.",
                    returncode=2)
    context = ToolContext(settings)
    try:
        REGISTRY["server_overview"].call(context, {})
    except ToolError as error:
        pytest.skip(str(error))
    yield context
    if context.sql:
        context.sql.close()


def call(ctx, name, **arguments):
    result = REGISTRY[name].call(ctx, arguments)
    assert result["tool"] == name and isinstance(result["rows"], list)
    to_json(result)                                    # must serialize: it's what the model and the store get
    return result


# Every tool with harmless arguments: each must run as atlas_reader without a permission error.
EVERY_TOOL = [
    ("server_overview", {}), ("active_requests", {}), ("blocking_chains", {}), ("current_waits", {}),
    ("wait_stats_delta", {"seconds": 2}),
    ("query_store_top_queries", {"database": "SalesDB"}), ("query_store_top_queries", {"database": "ReportingDB"}),
    ("plan_changes", {"database": "SalesDB"}),
    ("database_state", {}), ("index_list", {"database": "SalesDB"}), ("index_list", {"database": "ReportingDB"}),
    ("missing_index_suggestions", {"database": "SalesDB"}),
    ("database_files_and_log", {"database": "SalesDB"}), ("database_files_and_log", {"database": "ReportingDB"}),
    ("job_history", {}), ("backup_history", {"database": "SalesDB"}), ("etl_runs", {}), ("refresh_runs", {}),
    ("restore_tests", {"since": "2026-01-01T00:00:00Z", "until": "2026-01-14T00:00:00Z"}),
    ("maintenance_log", {}),
    ("extended_events", {"kind": "deadlock"}), ("extended_events", {"kind": "blocked_process"}),
    ("extended_events", {"kind": "slow_statement"}), ("extended_events", {"kind": "error"}),
]


@pytest.mark.parametrize("name, arguments", EVERY_TOOL, ids=[f"{n}-{'-'.join(map(str, a.values()))}" for n, a in EVERY_TOOL])
def test_every_tool_runs_as_atlas_reader(ctx, name, arguments):
    call(ctx, name, **arguments)


def test_every_registered_tool_is_covered_here():
    sql_groups = {"sqlserver_live", "sqlserver_history", "sqlserver_schema", "operations"}
    covered = {name for name, _ in EVERY_TOOL} | {"query_plans", "plan_details"}      # those two need an ID: below
    assert {t.name for t in REGISTRY.values() if t.group in sql_groups} <= covered


def test_server_overview_reports_the_restart_time_in_utc(ctx):
    row = call(ctx, "server_overview")["rows"][0]
    assert row["sqlserver_start_time"].endswith("Z") and row["cpu_count"] >= 1


def test_index_list_sees_the_orders_indexes_through_view_definition(ctx):
    rows = call(ctx, "index_list", database="SalesDB", table="dbo.orders")["rows"]
    assert rows and all(r["table_name"] == "dbo.orders" for r in rows)
    assert any(r["is_primary_key"] for r in rows) and all("is_disabled" in r for r in rows)


def test_database_state_lists_the_shoplite_databases(ctx):
    names = {r["name"] for r in call(ctx, "database_state")["rows"]}
    assert {"SalesDB", "ReportingDB", "DBA"} <= names


def test_query_plans_and_plan_details_for_a_real_query(ctx):
    top = call(ctx, "query_store_top_queries", database="SalesDB",
               since="2026-01-01T00:00:00Z", until="2026-01-07T23:59:59Z")["rows"]
    if not top:
        top = call(ctx, "query_store_top_queries", database="SalesDB")["rows"]
    if not top:
        pytest.skip("Query Store in SalesDB has no queries in the last hour: run some local traffic first")
    plans = call(ctx, "query_plans", database="SalesDB", query_id=top[0]["query_id"])["rows"]
    assert plans and plans[0]["query_id"] == top[0]["query_id"]
    detail = call(ctx, "plan_details", database="SalesDB", plan_id=plans[0]["plan_id"])["rows"][0]
    assert "operators" in detail and "missing_indexes" in detail


def test_an_unknown_query_id_is_a_clear_refusal(ctx):
    with pytest.raises(ToolError, match="no query"):
        REGISTRY["query_plans"].call(ctx, {"database": "SalesDB", "query_id": 2_000_000_000})


def admin_connection(settings, app_name: str):
    password = os.getenv("SA_PASSWORD")
    if not password:
        pytest.skip("root .env has no SA_PASSWORD (needed only to create the test blocking)")
    user = (os.getenv("SQL_ADMIN_USER") or "sa").replace("}", "}}")
    return pyodbc.connect(
        f"DRIVER={{ODBC Driver 18 for SQL Server}};SERVER={settings.sql_host},{settings.sql_port};DATABASE=tempdb;"
        f"UID={{{user}}};PWD={{{password.replace('}', '}}')}}};Encrypt=yes;TrustServerCertificate=yes;APP={app_name};",
        timeout=10, autocommit=False)


def test_blocking_chains_reports_a_real_head_blocker(ctx):
    holder = admin_connection(ctx.settings, "atlas-test-holder")
    waiter = admin_connection(ctx.settings, "atlas-test-waiter")
    try:
        setup = holder.cursor()
        setup.execute("IF OBJECT_ID('tempdb..##atlas_block') IS NULL CREATE TABLE ##atlas_block (id INT PRIMARY KEY, v INT);")
        setup.execute("IF NOT EXISTS (SELECT 1 FROM ##atlas_block) INSERT ##atlas_block VALUES (1, 0);")
        holder.commit()
        setup.execute("UPDATE ##atlas_block SET v = v + 1 WHERE id = 1;")       # lock held: transaction left open

        def wait_for_lock():
            try:
                waiter.cursor().execute("SET LOCK_TIMEOUT 20000; UPDATE ##atlas_block SET v = v + 1 WHERE id = 1;")
            except pyodbc.Error:
                pass
        threading.Thread(target=wait_for_lock, daemon=True).start()
        time.sleep(3)                                                             # let it start waiting

        chains = call(ctx, "blocking_chains")["rows"]
        ours = [c for c in chains if c["head"].get("program_name") == "atlas-test-holder"]
        assert ours, f"head blocker not reported: {chains}"
        head, blocked = ours[0]["head"], ours[0]["blocked"]
        assert head["open_transaction_count"] >= 1 and "UPDATE ##atlas_block" in (head["statement_text"] or "")
        assert blocked and blocked[0]["program_name"] == "atlas-test-waiter"
        assert blocked[0]["wait_type"].startswith("LCK_M_")
        # Atlas never reports itself.
        assert not any((r.get("program_name") or "").startswith("Atlas/")
                       for r in call(ctx, "active_requests")["rows"])
    finally:
        holder.rollback()
        holder.close()
        waiter.close()
