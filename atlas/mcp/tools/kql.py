"""KQL over Log Analytics (the collector's tables, Application Insights, the VM agent; 31 days),
restricted to allow-listed tables, with time and row caps. (ADX was removed on 2026-12-12: production
is Log Analytics only.)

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

Reads use DefaultAzureCredential: Log Analytics Reader on the workspace (hosted, the Container
App's managed identity). Log Analytics is OFF locally (ATLAS_LA_WORKSPACE_ID empty): its data is
production's, so locally there's no KQL tool and the SQL Server tools do the work.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from .base import DEFAULT_ROWS, MAX_ROWS, SINCE, UNTIL, ToolError, evidence, iso, parse_window, tool

# Every column of the collector's tables, exactly as observability/schema.yml defines them (a test
# keeps the two identical; the image doesn't carry observability/, so they're written out here).
# Shown in the tool's description: production run 2 guessed a column (CounterValue, which is
# Perf's; SqlPerfCounters_CL's is Value) and spent calls on the refusals.
COLLECTOR_COLUMNS = {
    "CollectorHeartbeat_CL": ("TimeGenerated", "Computer", "CollectorVersion", "CycleSeconds", "QueriesRun",
        "QueriesFailed", "FailedCollections", "LastError", "BufferedRecords", "SqlOk", "LogAnalyticsOk"),
    "SqlWaitStats_CL": ("TimeGenerated", "Computer", "WaitType", "WaitTimeMs", "SignalWaitTimeMs",
        "WaitingTasks", "IntervalSeconds"),
    "SqlPerfCounters_CL": ("TimeGenerated", "Computer", "ObjectName", "CounterName", "InstanceName", "Value"),
    "SqlSessions_CL": ("TimeGenerated", "Computer", "DatabaseName", "ProgramName", "LoginName", "HostName",
        "Sessions", "RunningRequests", "BlockedRequests", "OpenTransactionSessions", "LongestRequestSeconds"),
    "SqlBlocking_CL": ("TimeGenerated", "Computer", "Role", "SessionId", "BlockedBy", "HeadBlocker",
        "WaitType", "WaitSeconds", "WaitResource", "DatabaseName", "ProgramName", "LoginName", "HostName",
        "SessionStatus", "OpenTransactions", "TransactionSeconds", "StatementText"),
    "SqlXEvents_CL": ("TimeGenerated", "Computer", "EventId", "EventName", "SessionId", "DatabaseName",
        "ClientApp", "LoginName", "ClientHost", "QueryHash", "DurationMs", "CpuMs", "LogicalReads",
        "ErrorNumber", "Severity", "Message", "SqlText", "EventXml", "EventXmlTruncated"),
    "SqlDatabases_CL": ("TimeGenerated", "Computer", "DatabaseName", "State", "RecoveryModel", "LogReuseWait",
        "DataSizeMB", "DataUsedMB", "LogSizeMB", "LogUsedPercent", "LastFullBackupAt", "LastDiffBackupAt",
        "LastLogBackupAt"),
    "SqlFileIo_CL": ("TimeGenerated", "Computer", "DatabaseName", "FileLogicalName", "FileType", "Reads",
        "Writes", "ReadBytes", "WriteBytes", "ReadStallMs", "WriteStallMs", "IntervalSeconds"),
    "SqlTopQueries_CL": ("TimeGenerated", "Computer", "EventId", "DatabaseName", "WindowStart", "QueryId",
        "PlanId", "QueryHash", "PlanHash", "IsForcedPlan", "Executions", "TotalDurationMs", "TotalCpuMs",
        "TotalLogicalReads", "MaxDurationMs", "PlansForQuery", "QueryText"),
    "SqlAgentJobRuns_CL": ("TimeGenerated", "Computer", "JobName", "Category", "Outcome", "StartedAt",
        "DurationSeconds", "Message", "FailedStepName", "FailedStepMessage", "HistoryId"),
    "SqlBackups_CL": ("TimeGenerated", "Computer", "DatabaseName", "BackupType", "StartedAt", "SizeMB",
        "CompressedMB", "IsCopyOnly", "Device", "BackupSetId"),
    "OpsEtlRuns_CL": ("TimeGenerated", "Computer", "RunId", "Feed", "ContractVersion", "StartedAt", "Status",
        "DurationSeconds", "RowsRead", "RowsSkipped", "RowsInserted", "RowsUpdated", "RowsDiscontinued",
        "RowsUnchanged", "VendorNewestPriceAt", "ErrorStage", "ErrorMessage"),
    "OpsRefreshRuns_CL": ("TimeGenerated", "Computer", "RunId", "Mode", "FromDate", "CutoffAt", "StartedAt",
        "Status", "DurationSeconds", "SaleLines", "DaysRebuilt", "RowsWritten", "ErrorMessage"),
    "DbaRestoreTests_CL": ("TimeGenerated", "Computer", "RunId", "StartedAt", "Status", "FullBackupFinishedAt",
        "LogBackupsRestored", "RestoredTo", "RestoreSeconds", "CheckdbSeconds", "ErrorMessage"),
    "DbaCommandLog_CL": ("TimeGenerated", "Computer", "CommandLogId", "DatabaseName", "CommandType",
        "ObjectName", "IndexName", "StartedAt", "DurationSeconds", "ErrorNumber", "ErrorMessage", "Command"),
    "VendorFeed_CL": ("TimeGenerated", "Computer", "Reachable", "ConnectMs", "NewestPriceAt", "FreshnessHours",
        "CatalogItems", "Error"),
}
COLLECTOR_TABLES = tuple(COLLECTOR_COLUMNS)
# Azure's own tables: the columns Atlas needs (Microsoft's schemas have more).
AZURE_COLUMNS = {
    "AppRequests": ("TimeGenerated", "Name", "Url", "ResultCode", "Success", "DurationMs", "ItemCount",
                    "OperationId", "AppRoleName", "Properties"),
    "AppDependencies": ("TimeGenerated", "Target", "DependencyType", "Name", "Data", "Success", "ResultCode",
                        "DurationMs", "ItemCount", "OperationId", "AppRoleName"),
    "AppExceptions": ("TimeGenerated", "ExceptionType", "OuterMessage", "ProblemId", "ItemCount", "OperationId",
                      "AppRoleName"),
    "Perf": ("TimeGenerated", "Computer", "ObjectName", "CounterName", "InstanceName", "CounterValue"),
    "Event": ("TimeGenerated", "Computer", "EventLog", "Source", "EventID", "EventLevelName", "RenderedDescription"),
    "Heartbeat": ("TimeGenerated", "Computer", "Category", "OSType", "Version"),
}
LA_TABLES = COLLECTOR_TABLES + tuple(AZURE_COLUMNS)

# Names that KQL refuses (or misreads) as a column you create with extend/summarize/project:
# production run 2 lost 7 calls to "Query could not be parsed at 'first'". Checked before sending.
# Only KQL keywords and the two seen failing in production; function names (count, sum, ...) stay
# allowed, so no valid query is refused here.
RESERVED_NAMES = ("first", "last", "and", "or", "not", "in", "has", "contains", "between", "by", "on", "to",
                  "from", "step", "with", "asc", "desc", "range", "true", "false", "null", "where", "project",
                  "extend", "summarize", "take", "top")
RESERVED_ASSIGNMENT = re.compile(r"(?<![\w.])(" + "|".join(RESERVED_NAMES) + r")\s*=(?!=)", re.IGNORECASE)

# "adx" stays forbidden: Log Analytics itself can call adx() (a cross-service query).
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
    reserved = sorted({m.group(1).lower() for m in RESERVED_ASSIGNMENT.finditer(code)})
    if reserved:
        raise ToolError(f"{', '.join(reserved)} can't name a column (a KQL reserved word): rename it, "
                        f"e.g. FirstSeen, LastSeen, Total, Rows")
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


def run_log_analytics(ctx, query: str, window) -> list[dict]:
    from azure.core.exceptions import HttpResponseError
    from azure.monitor.query import LogsQueryClient, LogsQueryStatus
    client = ctx.cache.setdefault("la_client", LogsQueryClient(_credential(ctx)))
    try:
        response = client.query_workspace(ctx.settings.la_workspace_id, query, timespan=window,
                                          server_timeout=int(QUERY_TIMEOUT.total_seconds()))
    except HttpResponseError as error:
        raise ToolError(f"Log Analytics refused the query: {error.message}{error_hint(str(error))}") from None
    if response.status == LogsQueryStatus.SUCCESS:
        tables = response.tables
    else:                                                   # partial: say so, keep what came back
        raise ToolError(f"Log Analytics returned a partial result: {response.partial_error.message}")
    return _table_rows(tables[0]) if tables else []


def error_hint(text: str) -> str:
    """A short "what to change" after Log Analytics' own message, for the errors that cost calls."""
    lowered = text.lower()
    if "syn0002" in lowered or "could not be parsed" in lowered:
        return (" HINT: a syntax error, often a KQL reserved word used as a name (first, last, range, ...): "
                "rename what you create (FirstSeen, LastSeen, ...) and keep to the syntax in the tool's description.")
    if "sem0100" in lowered or "failed to resolve" in lowered:
        return " HINT: a column or function that doesn't exist on this table: use the columns listed in the tool's description."
    return ""


def _table_rows(table) -> list[dict]:
    columns = [getattr(c, "name", c) for c in table.columns]      # names, whether strings or column objects
    return [dict(zip(columns, row)) for row in table.rows]


def _run(ctx, kind: str, query: str, since, until, top: int, allowed, maximum: timedelta) -> dict:
    table, rest = check_query(query, allowed)
    window = parse_window(since, until, maximum=maximum)
    sent = build_query(table, rest, window, top)
    runner = ctx.cache.get(f"{kind}_runner") or run_log_analytics
    rows = runner(ctx, sent, window)
    return evidence(f"{kind}_query", rows, source="Log Analytics law workspace", window=window, limit=top,
                    query_sent=sent)


QUERY = {"type": "string", "minLength": 3, "maxLength": MAX_QUERY_CHARS,
         "description": "ONE KQL query starting with an allowed table, e.g. "
                        "\"SqlWaitStats_CL | summarize sum(WaitTimeMs) by WaitType | top 10 by sum_WaitTimeMs\". "
                        "Don't filter time yourself: the window is added for you. No let/join/union."}
TOP_KQL = {"type": "integer", "minimum": 1, "maximum": MAX_ROWS, "description": f"Rows at most (default {DEFAULT_ROWS})."}


def _columns_text() -> str:
    return "\n".join(f"  {table}: {', '.join(cols)}" for table, cols in {**COLLECTOR_COLUMNS, **AZURE_COLUMNS}.items())


@tool("log_analytics_query", "log_analytics", f"""
KQL over Log Analytics (31 days, the only telemetry store): the collector's tables, Application
Insights (AppRequests, AppDependencies, AppExceptions; counts use sum(ItemCount), 25% sampling)
and the VM agent (Perf, Event, Heartbeat). One table per query; the time window (up to 31 days, the
retention) and a row cap are added for you. Off locally (no local workspace).
Never name a column you create with a KQL reserved word ({', '.join(RESERVED_NAMES[:12])}, ...):
use FirstSeen, LastSeen, Total, Rows instead. Use only these columns (each table's real ones):
{_columns_text()}""",
      {"query": QUERY, "since": SINCE, "until": UNTIL, "top": TOP_KQL}, required=["query"],
      enabled_when=lambda s: s.log_analytics_enabled)
def log_analytics_query(ctx, query: str, since=None, until=None, top: int = DEFAULT_ROWS) -> dict:
    if not ctx.settings.log_analytics_enabled:
        raise ToolError("Log Analytics is off here (ATLAS_LA_WORKSPACE_ID is empty; locally there's no "
                        "workspace, and production's data would mislead). Use the SQL Server tools.")
    # 31 days = the workspace's retention (decision B, 2026-12-12: it was 7 while ADX held the long history).
    return _run(ctx, "log_analytics", query, since, until, top, LA_TABLES, maximum=timedelta(days=31))

