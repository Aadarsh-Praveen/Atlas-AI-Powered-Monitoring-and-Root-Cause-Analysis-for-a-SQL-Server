"""Integration tests for B3: the vendor tools against LOCAL vendor-pg, ADX against
shoplite_dev (opt-in), and the MCP server as a real stdio subprocess.

    atlas/.venv/bin/python -m pytest atlas/tests/test_tools_b3_live.py -v                         (vendor, MCP)
    ATLAS_ADX_INTEGRATION=1 atlas/.venv/bin/python -m pytest atlas/tests/test_tools_b3_live.py -v (also ADX)

Needs: vendor-pg running and seeded, SHOPLITE_READER_PASSWORD (and POSTGRES_DB)
in the root .env; for ADX, `az login` with Viewer on shoplite_dev and
ATLAS_ADX_CLUSTER_URI set; for the MCP test, ATLAS_READER_PASSWORD and local
SQL Server (it calls one SQL tool over stdio).
"""

import json
import os
import sys
from pathlib import Path

import anyio
import pytest

from atlas.common.settings import load_settings
from atlas.mcp.tools import REGISTRY, ToolContext, ToolError

pytestmark = pytest.mark.integration
REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def ctx():
    settings = load_settings()
    url = settings.vendor_reader_url or ""
    if "localhost" not in url and "127.0.0.1" not in url and settings.environment == "local":
        pytest.skip("the vendor URL isn't the local vendor-pg")
    return ToolContext(settings)


def test_vendor_freshness_reads_the_local_vendor(ctx):
    try:
        row = REGISTRY["vendor_feed_freshness"].call(ctx, {})["rows"][0]
    except ToolError as error:
        pytest.skip(str(error))
    assert row["catalog_items"] > 0 and row["price_change_age_hours"] >= 0


def test_vendor_contract_check_runs_the_etls_own_checks(ctx):
    try:
        row = REGISTRY["vendor_contract_check"].call(ctx, {})["rows"][0]
    except ToolError as error:
        pytest.skip(str(error))
    # ok may be False if the local vendor is stale; either way the problems are words, and counts are there.
    assert isinstance(row["ok"], bool) and isinstance(row["problems"], list) and row["row_counts"]


def test_the_vendor_session_is_read_only(ctx):
    from atlas.mcp.tools.vendor import connect
    import psycopg
    try:
        conn = connect(ctx)
    except ToolError as error:
        pytest.skip(str(error))
    with conn, pytest.raises(psycopg.Error, match="read-only|permission denied"):
        conn.execute("UPDATE supply.prices SET unit_cost = unit_cost WHERE false")


@pytest.mark.skipif(os.environ.get("ATLAS_ADX_INTEGRATION") != "1", reason="set ATLAS_ADX_INTEGRATION=1 (uses your az login)")
def test_adx_query_on_shoplite_dev(ctx):
    if not ctx.settings.adx_enabled or ctx.settings.adx_database != "shoplite_dev":
        pytest.skip("ATLAS_ADX_CLUSTER_URI not set, or the database isn't shoplite_dev")
    result = REGISTRY["adx_query"].call(ctx, {"query": "CollectorHeartbeat_CL | summarize Rows = count()",
                                              "since": "2026-11-01T00:00:00Z", "until": "2026-11-30T00:00:00Z"})
    assert result["rows"] and "Rows" in result["rows"][0]


def test_the_mcp_server_over_stdio(tmp_path):
    """Exactly how the investigator will start it: a subprocess speaking MCP on stdin/stdout."""
    from mcp import Client, StdioServerParameters
    params = StdioServerParameters(command=sys.executable, args=["-m", "atlas.mcp.server"], cwd=str(REPO_ROOT),
                                   env={"ATLAS_AUDIT_DIR": str(tmp_path)})

    async def session():
        async with Client(params) as client:
            tools = await client.list_tools()
            overview = await client.call_tool("server_overview", {})
            return tools, overview

    tools, overview = anyio.run(session)
    assert len(tools.tools) >= 20
    if overview.is_error:
        pytest.skip(f"SQL Server not reachable from the server process: {overview.content[0].text[:200]}")
    assert json.loads(overview.content[0].text)["tool"] == "server_overview"
    assert list(tmp_path.glob("mcp-*.jsonl")), "the server wrote no audit line"
