"""Unit tests for B3: the KQL tools (recorded outputs), the vendor's safety checks,
knowledge/ only, and the MCP server itself (in-process). No Azure, no database, no .env.

    .venv/bin/python -m pytest atlas/tests -m "not integration" -v      (from the repo root)
"""

import json
import os

import anyio
import pytest

from atlas.common.settings import load_settings
from atlas.mcp.server import Audit, build_server
from atlas.mcp.tools import REGISTRY, ToolContext, ToolError, offered_tools
from atlas.mcp.tools.kql import COLLECTOR_TABLES, LA_TABLES, build_query, check_query
from atlas.mcp.tools.knowledge import KNOWLEDGE_DIR, knowledge_files, safe_path


def settings(**env):
    return load_settings(environ=dict(env), load_files=False)


LOCAL = settings()
PROD_LIKE = settings(ATLAS_LA_WORKSPACE_ID="00000000-0000-0000-0000-000000000000")


# ---------------------------------------------------------------------------
# The KQL check
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("query", [
    "SqlWaitStats_CL | summarize WaitMs = sum(WaitTimeMs) by WaitType | top 10 by WaitMs",
    "AppRequests | where ResultCode startswith '5' | summarize sum(ItemCount) by Name",
    "SqlBlocking_CL",
    "Perf | where CounterName == 'join the queue; union' | take 5",          # forbidden words INSIDE a string: fine
    "SqlXEvents_CL // a comment mentioning join and union\n| take 3",       # ... and inside a comment: fine
])
def test_allowed_queries_pass(query):
    table, _ = check_query(query, LA_TABLES)
    assert table in LA_TABLES


@pytest.mark.parametrize("query, reason", [
    (".show tables", "management commands"),
    ("SqlWaitStats_CL | take 1; SqlBlocking_CL", "only one query"),
    ("let x = 1; SqlWaitStats_CL", "only one query"),
    ("SqlWaitStats_CL | join (SqlBlocking_CL) on Computer", "join"),
    ("union SqlWaitStats_CL, SqlBlocking_CL", "union"),
    ("search 'password'", "search"),
    ("SqlWaitStats_CL | evaluate sql_request('Server=x', 'SELECT 1')", "evaluate"),
    ("SqlWaitStats_CL | extend x = toscalar(Heartbeat | count)", "toscalar"),
    ("workspace('other').SecurityEvent", "workspace"),
    ("adx('https://x.kusto.windows.net/db').T", "adx"),
    ("SecurityEvent | take 5", "must start with one of these tables"),
    ("print 1", "must start with one of these tables"),
    ("Usage | take 1", "must start with one of these tables"),
])
def test_forbidden_queries_are_refused_with_the_reason(query, reason):
    with pytest.raises(ToolError, match=reason):
        check_query(query, LA_TABLES)


def test_log_analytics_has_every_collector_table_and_adx_is_gone():
    assert set(COLLECTOR_TABLES) <= set(LA_TABLES) and len(COLLECTOR_TABLES) == 16
    assert "AppRequests" in LA_TABLES and not any(t.endswith("_Hourly") for t in LA_TABLES)
    assert "adx_query" not in REGISTRY and "capacity_forecast" not in REGISTRY      # removed 2026-12-12


def test_the_window_goes_on_the_source_and_the_cap_at_the_end():
    from datetime import datetime, timezone
    window = (datetime(2026, 12, 1, 14, tzinfo=timezone.utc), datetime(2026, 12, 1, 15, tzinfo=timezone.utc))
    sent = build_query("SqlBlocking_CL", "| summarize count() by Role", window, 20)
    lines = sent.splitlines()
    assert lines[0] == "SqlBlocking_CL"
    assert lines[1] == "| where TimeGenerated between (datetime(2026-12-01T14:00:00Z) .. datetime(2026-12-01T15:00:00Z))"
    assert lines[-1] == "| take 21"


# ---------------------------------------------------------------------------
# The KQL tools, with recorded outputs (no Azure)
# ---------------------------------------------------------------------------
def test_log_analytics_is_off_locally_and_not_even_offered():
    assert "log_analytics_query" not in {t.name for t in offered_tools(LOCAL)}
    assert "log_analytics_query" in {t.name for t in offered_tools(PROD_LIKE)}
    with pytest.raises(ToolError, match="off here"):
        REGISTRY["log_analytics_query"].call(ToolContext(LOCAL), {"query": "Heartbeat"})


def test_log_analytics_query_with_a_recorded_output():
    seen = {}

    def recorded(ctx, query, window):
        seen["query"] = query
        return [{"WaitType": "LCK_M_U", "WaitMs": 81234.0}, {"WaitType": "PAGEIOLATCH_SH", "WaitMs": 1200.0}]
    ctx = ToolContext(PROD_LIKE, cache={"log_analytics_runner": recorded})
    result = REGISTRY["log_analytics_query"].call(
        ctx, {"query": "SqlWaitStats_CL | summarize WaitMs = sum(WaitTimeMs) by WaitType",
              "since": "2026-12-01T14:00:00Z", "until": "2026-12-01T15:00:00Z"})
    assert result["rows"][0] == {"WaitType": "LCK_M_U", "WaitMs": 81234.0}
    assert result["source"] == "Log Analytics law workspace" and "| take 21" in seen["query"]
    assert result["query_sent"] == seen["query"]                   # evidence shows exactly what ran


def test_a_kql_window_of_up_to_31_days_is_accepted_and_longer_is_refused():
    ctx = ToolContext(PROD_LIKE, cache={"log_analytics_runner": lambda *a: []})
    ok = REGISTRY["log_analytics_query"].call(ctx, {"query": "SqlWaitStats_CL", "since": "2026-11-05T00:00:00Z",
                                                    "until": "2026-12-01T00:00:00Z"})     # 26 days: was refused at 7
    assert ok["rows"] == []
    with pytest.raises(ToolError, match="narrow it down"):
        REGISTRY["log_analytics_query"].call(ctx, {"query": "SqlWaitStats_CL", "since": "2026-01-01T00:00:00Z",
                                                   "until": "2026-12-01T00:00:00Z"})


# ---------------------------------------------------------------------------
# The vendor: only the read-only login
# ---------------------------------------------------------------------------
def test_the_vendor_tools_refuse_any_login_but_the_reader():
    admin = settings(ATLAS_VENDOR_READER_URL="postgresql://neondb_owner:x@ep-1.neon.tech/vendordb?sslmode=require")
    with pytest.raises(ToolError, match="shoplite_reader"):
        REGISTRY["vendor_feed_freshness"].call(ToolContext(admin), {})
    with pytest.raises(ToolError, match="isn't configured"):
        REGISTRY["vendor_feed_freshness"].call(ToolContext(settings()), {})


# ---------------------------------------------------------------------------
# Knowledge: knowledge/ only
# ---------------------------------------------------------------------------
def test_the_real_knowledge_folder_is_searchable_and_holds_nothing_from_incidents():
    files = {p.as_posix() for p in knowledge_files()}
    assert "runbooks/shoplite-production.md" in files and "contracts/vendor-supplier-feed.yml" in files
    result = REGISTRY["knowledge_search"].call(ToolContext(LOCAL), {"query": "restore test log chain"})
    assert result["rows"] and result["rows"][0]["file"].startswith(("runbooks/", "contracts/"))


@pytest.fixture
def fake_repo(tmp_path):
    """knowledge/ with a doc, a symlinked file and folder pointing at a fake incidents/ answer key."""
    knowledge, incidents = tmp_path / "knowledge", tmp_path / "incidents"
    (knowledge / "runbooks").mkdir(parents=True)
    incidents.mkdir()
    (knowledge / "runbooks" / "ops.md").write_text("# Backups\nThe log backup runs every 15 minutes.\n")
    (incidents / "answers.md").write_text("# Answer key\nThe blocking incident was session 57.\n")
    os.symlink(incidents / "answers.md", knowledge / "runbooks" / "linked.md")
    os.symlink(incidents, knowledge / "linked_folder")
    return knowledge


def test_symlinks_out_of_knowledge_are_never_followed(fake_repo):
    files = {p.as_posix() for p in knowledge_files(fake_repo)}
    assert files == {"runbooks/ops.md"}
    ctx = ToolContext(LOCAL, cache={"knowledge_root": fake_repo})
    assert REGISTRY["knowledge_search"].call(ctx, {"query": "answer key blocking incident"})["rows"] == []


@pytest.mark.parametrize("path, reason", [
    ("../incidents/answers.md", "'..'"), ("runbooks/../../incidents/answers.md", "'..'"),
    ("/etc/passwd", "relative"), ("runbooks/linked.md", "symbolic"), ("linked_folder/answers.md", "symbolic"),
    ("runbooks/missing.md", "no knowledge file"),
])
def test_knowledge_read_refuses_paths_outside_or_through_links(fake_repo, path, reason):
    with pytest.raises(ToolError, match=reason):
        safe_path(path, fake_repo)


def test_knowledge_read_returns_a_section(fake_repo):
    ctx = ToolContext(LOCAL, cache={"knowledge_root": fake_repo})
    row = REGISTRY["knowledge_read"].call(ctx, {"path": "runbooks/ops.md", "heading": "Backups"})["rows"][0]
    assert "every 15 minutes" in row["text"]


# ---------------------------------------------------------------------------
# The MCP server, in-process, through a real MCP client
# ---------------------------------------------------------------------------
def test_the_mcp_server_lists_calls_refuses_and_audits(tmp_path):
    from mcp import Client
    server = build_server(settings=LOCAL, audit=Audit(tmp_path))

    async def session():
        async with Client(server) as client:
            listed = await client.list_tools()
            ok = await client.call_tool("knowledge_search", {"query": "vendor freshness"})
            refused = await client.call_tool("index_list", {"database": "master"})
            hidden = await client.call_tool("log_analytics_query", {"query": "Heartbeat"})
            return listed, ok, refused, hidden

    listed, ok, refused, hidden = anyio.run(session)
    names = {t.name for t in listed.tools}
    assert "knowledge_search" in names and "blocking_chains" in names and "log_analytics_query" not in names
    schema = next(t for t in listed.tools if t.name == "index_list").input_schema
    assert schema["properties"]["database"]["enum"] == ["SalesDB", "ReportingDB"]
    assert ok.is_error is False and json.loads(ok.content[0].text)["tool"] == "knowledge_search"
    assert refused.is_error is True and refused.content[0].text.startswith("REFUSED: index_list: invalid arguments")
    assert hidden.is_error is True and "no tool named 'log_analytics_query' is offered" in hidden.content[0].text

    lines = [json.loads(line) for f in tmp_path.glob("mcp-*.jsonl") for line in f.read_text().splitlines()]
    assert [l["outcome"] for l in lines] == ["ok", "refused", "refused"]
    assert all({"time", "tool", "arguments", "duration_ms", "output_chars"} <= set(l) for l in lines)
    assert "rows" not in lines[0] or isinstance(lines[0]["rows"], int)        # the audit has counts, never the output


# ---------------------------------------------------------------------------
# The diagnostic notes, and running without them (ATLAS_KNOWLEDGE_EXCLUDE)
# ---------------------------------------------------------------------------
NOTES = "runbooks/diagnostic-notes.md"


def test_the_diagnostic_notes_are_searchable_by_default():
    rows = REGISTRY["knowledge_search"].call(ToolContext(LOCAL), {"query": "signal wait scheduler yield"})["rows"]
    assert rows and rows[0]["file"] == NOTES


def test_knowledge_exclude_hides_the_notes_from_search_and_read():
    without = settings(ATLAS_KNOWLEDGE_EXCLUDE=NOTES)
    assert without.knowledge_exclude == (NOTES,)
    rows = REGISTRY["knowledge_search"].call(ToolContext(without), {"query": "signal wait scheduler yield"})["rows"]
    assert all(r["file"] != NOTES for r in rows)
    with pytest.raises(ToolError, match="no knowledge file"):
        REGISTRY["knowledge_read"].call(ToolContext(without), {"path": NOTES})
    assert REGISTRY["knowledge_read"].call(ToolContext(LOCAL), {"path": NOTES})["rows"]


def test_the_diagnostic_notes_are_generic():
    text = (KNOWLEDGE_DIR / NOTES).read_text().lower()
    names = ["injector", "game day", "game-day", "incidents/", "ground truth", "deadlock-storm", "deadlock_storm",
             "plan-regression", "plan_regression", "missing-index incident", "vendor-schema-change",
             "stale-vendor-feed", "cpu-exhaustion", "log-growth", "failed-job", "api-fault", "blocking-chain"]
    assert [n for n in names if n in text] == []


def test_nothing_in_knowledge_refers_to_injected_incidents():
    """Atlas reads knowledge/; the injector, its incidents, game days and the answers live outside it
    (incidents/game-day-procedure.md, moved out of the runbook 2026-12-04)."""
    words = ["injector", "injected", "inject ", "game day", "game-day", "gameday", "incidents/",
             "ground truth", "ground-truth", "answer key"]
    found = [(p.as_posix(), w) for p in knowledge_files()
             for w in words if w in (KNOWLEDGE_DIR / p).read_text().lower()]
    assert found == []
