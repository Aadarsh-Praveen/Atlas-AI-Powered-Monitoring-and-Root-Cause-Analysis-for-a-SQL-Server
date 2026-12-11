"""KQL over Log Analytics (recent data, Application Insights, the agent) and ADX (the
collector's history), restricted to allow-listed tables, with time and row caps.

Unlike the SQL Server tools, the model WRITES these queries (summarize, bin,
percentile...: too many shapes to pre-write). So each query is checked before
it's sent, conservatively: it must be ONE query on ONE allow-listed table
(it starts with the table name), with no way to reach anything else:
  - no `let` or `;` (no second statement), no management commands (`.show`);
  - no union, join, lookup, search, find (other tables), no evaluate/invoke
    (plugins, e.g. sql_request, could reach other systems), no cross-resource
    functions (workspace(), app(), adx(), cluster(), database(), arg(),
    resource(), table(), external_table(), externaldata, materialized_view()),
    no toscalar/materialize (sub-queries).
Then Atlas itself adds the time window right after the table (so it applies to
the source rows, whatever the model wrote) and a final `take`.

Reads use YOUR Azure login locally (DefaultAzureCredential): Log Analytics
Reader on the workspace and ADX Viewer on the database. Log Analytics is OFF
locally (ATLAS_LA_WORKSPACE_ID empty): its data is production's.
Hosted (Phase 7), Log Analytics uses the Container App's managed identity, but the
free ADX cluster can't grant a managed identity, so ADX signs in as the app
registration app-atlas-reader (ATLAS_ADX_CLIENT_ID/_SECRET/_TENANT_ID). Its own
credential on purpose: the standard AZURE_CLIENT_SECRET variables would make
DefaultAzureCredential sign in as that app for EVERYTHING, Foundry included.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from .base import DEFAULT_ROWS, MAX_ROWS, SINCE, UNTIL, ToolError, evidence, iso, parse_window, tool

COLLECTOR_TABLES = (
    "CollectorHeartbeat_CL", "SqlWaitStats_CL", "SqlPerfCounters_CL", "SqlSessions_CL", "SqlBlocking_CL",
    "SqlXEvents_CL", "SqlDatabases_CL", "SqlFileIo_CL", "SqlTopQueries_CL", "SqlAgentJobRuns_CL",
    "SqlBackups_CL", "OpsEtlRuns_CL", "OpsRefreshRuns_CL", "DbaRestoreTests_CL", "DbaCommandLog_CL",
    "VendorFeed_CL",
)
LA_TABLES = COLLECTOR_TABLES + ("AppRequests", "AppDependencies", "AppExceptions", "Perf", "Event", "Heartbeat")
ADX_TABLES = COLLECTOR_TABLES + ("SqlWaitStats_Hourly", "SqlPerfCounters_Hourly", "SqlFileIo_Hourly",
                                 "SqlTopQueries_Hourly", "SqlSessions_Hourly")

FORBIDDEN = {"let", "union", "join", "lookup", "search", "find", "evaluate", "invoke", "workspace", "app", "adx",
             "cluster", "database", "arg", "resource", "table", "external_table", "externaldata",
             "materialized_view", "toscalar", "materialize", "set", "view", "declare", "pattern", "alias",
             "restrict"}
STRING = re.compile(r"""@?(?:h|H)?'(?:[^'\\\n]|\\.)*'|@?(?:h|H)?"(?:[^"\\\n]|\\.)*"|```.*?```""", re.S)
COMMENT = re.compile(r"//[^\n]*")
WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
MAX_QUERY_CHARS = 4000
QUERY_TIMEOUT = timedelta(seconds=60)


def check_query(query: str, allowed: tuple[str, ...]) -> tuple[str, str]:
    """(table, the rest after it), or ToolError saying exactly what was refused."""
    query = (query or "").strip()
    if not query:
        raise ToolError("the query is empty")
    if len(query) > MAX_QUERY_CHARS:
        raise ToolError(f"the query is longer than {MAX_QUERY_CHARS} characters")
    if query.startswith("."):
        raise ToolError("management commands (starting with '.') aren't allowed: queries only")
    code = COMMENT.sub(" ", STRING.sub("''", query))         # judge the code, not the strings or comments in it
    if ";" in code:
        raise ToolError("only one query: no ';' and no let statements")
    words = {w.lower() for w in WORD.findall(code)}
    refused = sorted(words & FORBIDDEN)
    if refused:
        raise ToolError(f"not allowed in Atlas's queries: {', '.join(refused)} "
                        f"(one table per query; no joins, unions, plugins, or cross-resource functions)")
    # The table, judged on the comment-free code; then everything after it in the ORIGINAL
    # query (so string contents stay exactly as written).
    match = re.match(r"([A-Za-z_][A-Za-z0-9_]*)\s*(\|.*)?$", code.strip(), re.S)
    if not match or match.group(1) not in allowed:
        raise ToolError(f"the query must start with one of these tables: {', '.join(allowed)}")
    table = match.group(1)
    rest = query[len(table):].strip()
    if rest and not COMMENT.sub("", rest).strip().startswith("|"):
        raise ToolError("after the table name, the query continues with '|' (a pipe) or ends")
    return table, rest


def build_query(table: str, rest: str, window: tuple[datetime, datetime], top: int) -> str:
    """The query actually sent: the window on the source table first, the row cap last."""
    return (f"{table}\n| where TimeGenerated between (datetime({iso(window[0])}) .. datetime({iso(window[1])}))\n"
            f"{rest}\n| take {top + 1}")


# ---------------------------------------------------------------------------
# Runners: how a checked query is executed. Replaceable in ctx.cache (tests use
# recorded outputs, so they never sign in to Azure).
# ---------------------------------------------------------------------------
def _credential(ctx):
    if "azure_credential" not in ctx.cache:
        from azure.identity import DefaultAzureCredential
        ctx.cache["azure_credential"] = DefaultAzureCredential()
    return ctx.cache["azure_credential"]


def _adx_credential(ctx):
    """app-atlas-reader when configured (hosted), else the shared login (your az login locally)."""
    app = ctx.settings.adx_app()
    if app is None:
        return _credential(ctx)
    if "adx_credential" not in ctx.cache:
        from azure.identity import ClientSecretCredential
        tenant_id, client_id, secret = app
        ctx.cache["adx_credential"] = ClientSecretCredential(tenant_id, client_id, secret)
    return ctx.cache["adx_credential"]


def run_log_analytics(ctx, query: str, window) -> list[dict]:
    from azure.core.exceptions import HttpResponseError
    from azure.monitor.query import LogsQueryClient, LogsQueryStatus
    client = ctx.cache.setdefault("la_client", LogsQueryClient(_credential(ctx)))
    try:
        response = client.query_workspace(ctx.settings.la_workspace_id, query, timespan=window,
                                          server_timeout=int(QUERY_TIMEOUT.total_seconds()))
    except HttpResponseError as error:
        raise ToolError(f"Log Analytics refused the query: {error.message}") from None
    if response.status == LogsQueryStatus.SUCCESS:
        tables = response.tables
    else:                                                   # partial: say so, keep what came back
        raise ToolError(f"Log Analytics returned a partial result: {response.partial_error.message}")
    return _table_rows(tables[0]) if tables else []


def run_adx(ctx, query: str, window) -> list[dict]:
    from azure.kusto.data import ClientRequestProperties, KustoClient, KustoConnectionStringBuilder
    from azure.kusto.data.exceptions import KustoServiceError
    if "adx_client" not in ctx.cache:
        kcsb = KustoConnectionStringBuilder.with_azure_token_credential(ctx.settings.adx_cluster_uri, _adx_credential(ctx))
        ctx.cache["adx_client"] = KustoClient(kcsb)
    properties = ClientRequestProperties()
    properties.set_option(properties.request_timeout_option_name, QUERY_TIMEOUT)    # "servertimeout"
    properties.set_option("truncationmaxrecords", MAX_ROWS + 1)                      # the server's own row cap
    try:
        response = ctx.cache["adx_client"].execute(ctx.settings.adx_database, query, properties=properties)
    except KustoServiceError as error:
        raise ToolError(f"ADX refused the query: {str(error).splitlines()[0]}") from None
    table = response.primary_results[0]
    return [row.to_dict() for row in table]


def _table_rows(table) -> list[dict]:
    columns = [getattr(c, "name", c) for c in table.columns]      # names, whether strings or column objects
    return [dict(zip(columns, row)) for row in table.rows]


def _run(ctx, kind: str, query: str, since, until, top: int, allowed, maximum: timedelta) -> dict:
    table, rest = check_query(query, allowed)
    window = parse_window(since, until, maximum=maximum)
    sent = build_query(table, rest, window, top)
    runner = ctx.cache.get(f"{kind}_runner") or (run_log_analytics if kind == "log_analytics" else run_adx)
    rows = runner(ctx, sent, window)
    source = ("Log Analytics law workspace" if kind == "log_analytics"
              else f"ADX {ctx.settings.adx_database}")
    return evidence(f"{kind}_query", rows, source=source, window=window, limit=top, query_sent=sent)


QUERY = {"type": "string", "minLength": 3, "maxLength": MAX_QUERY_CHARS,
         "description": "ONE KQL query starting with an allowed table, e.g. "
                        "\"SqlWaitStats_CL | summarize sum(WaitTimeMs) by WaitType | top 10 by sum_WaitTimeMs\". "
                        "Don't filter time yourself: the window is added for you. No let/join/union."}
TOP_KQL = {"type": "integer", "minimum": 1, "maximum": MAX_ROWS, "description": f"Rows at most (default {DEFAULT_ROWS})."}


@tool("log_analytics_query", "log_analytics", f"""
KQL over Log Analytics (31 days; the alerting store): the collector's tables, Application
Insights (AppRequests, AppDependencies, AppExceptions; counts use sum(ItemCount), 25% sampling)
and the VM agent (Perf, Event, Heartbeat). Allowed tables: {', '.join(LA_TABLES)}. One table per
query; the time window and a row cap are added for you. Off locally (no local workspace).""",
      {"query": QUERY, "since": SINCE, "until": UNTIL, "top": TOP_KQL}, required=["query"],
      enabled_when=lambda s: s.log_analytics_enabled)
def log_analytics_query(ctx, query: str, since=None, until=None, top: int = DEFAULT_ROWS) -> dict:
    if not ctx.settings.log_analytics_enabled:
        raise ToolError("Log Analytics is off here (ATLAS_LA_WORKSPACE_ID is empty; locally there's no "
                        "workspace, and production's data would mislead). Use the SQL Server tools or ADX.")
    return _run(ctx, "log_analytics", query, since, until, top, LA_TABLES, maximum=timedelta(days=7))


@tool("adx_query", "adx", f"""
KQL over ADX, the collector's history (12 months; locally the test database shoplite_dev):
the same {len(COLLECTOR_TABLES)} tables as Log Analytics (waits, counters, sessions, blocking, Extended Events,
databases, file I/O, top queries, jobs, backups, ETL, refresh, restore tests, CommandLog, vendor
feed, heartbeat) and 5 hourly rollups (*_Hourly) for long ranges. Allowed tables:
{', '.join(ADX_TABLES)}. Ingestion lags about 5 minutes. One table per query; the time window and a
row cap are added for you.""",
      {"query": QUERY, "since": SINCE, "until": UNTIL, "top": TOP_KQL}, required=["query"],
      enabled_when=lambda s: s.adx_enabled)
def adx_query(ctx, query: str, since=None, until=None, top: int = DEFAULT_ROWS) -> dict:
    if not ctx.settings.adx_enabled:
        raise ToolError("ADX isn't configured (ATLAS_ADX_CLUSTER_URI is empty).")
    return _run(ctx, "adx", query, since, until, top, ADX_TABLES, maximum=timedelta(days=31))
