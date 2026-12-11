"""SQL Server over time: wait-statistics deltas and Query Store (queries, plans, plan changes).

Query Store keeps, per database, every query, every plan it used, and runtime
statistics per interval (here: 15 minutes), so it answers "what got slower,
since when, and did the plan change?" even after the incident is over.
Needs: atlas_reader's VIEW DATABASE STATE in SalesDB and ReportingDB, and
VIEW SERVER PERFORMANCE STATE for the wait statistics.
"""

from __future__ import annotations

import time
import xml.etree.ElementTree as ET

from .base import DATABASE, DEFAULT_ROWS, SINCE, TOP, UNTIL, ToolError, evidence, parse_window, tool
from .sql import server

# Waits that are always there and say nothing about load (background threads
# sleeping until there's work): the usual list, the same as the collector's.
BENIGN_WAITS = frozenset("""
BROKER_EVENTHANDLER BROKER_RECEIVE_WAITFOR BROKER_TASK_STOP BROKER_TO_FLUSH BROKER_TRANSMITTER
CHECKPOINT_QUEUE CHKPT CLR_AUTO_EVENT CLR_MANUAL_EVENT CLR_SEMAPHORE DBMIRROR_DBM_EVENT
DBMIRROR_EVENTS_QUEUE DBMIRROR_WORKER_QUEUE DBMIRRORING_CMD DIRTY_PAGE_POLL
DISPATCHER_QUEUE_SEMAPHORE EXECSYNC FSAGENT FT_IFTS_SCHEDULER_IDLE_WAIT FT_IFTSHC_MUTEX
HADR_CLUSAPI_CALL HADR_FILESTREAM_IOMGR_IOCOMPLETION HADR_LOGCAPTURE_WAIT
HADR_NOTIFICATION_DEQUEUE HADR_TIMER_TASK HADR_WORK_QUEUE KSOURCE_WAKEUP LAZYWRITER_SLEEP
LOGMGR_QUEUE MEMORY_ALLOCATION_EXT ONDEMAND_TASK_QUEUE PARALLEL_REDO_DRAIN_WORKER
PARALLEL_REDO_LOG_CACHE PARALLEL_REDO_TRAN_LIST PARALLEL_REDO_WORKER_SYNC
PARALLEL_REDO_WORKER_WAIT_WORK PREEMPTIVE_XE_GETTARGETSTATE PWAIT_ALL_COMPONENTS_INITIALIZED
PWAIT_DIRECTLOGCONSUMER_GETNEXT PWAIT_EXTENSIBILITY_CLEANUP_TASK
QDS_PERSIST_TASK_MAIN_LOOP_SLEEP QDS_ASYNC_QUEUE QDS_CLEANUP_STALE_QUERIES_TASK_MAIN_LOOP_SLEEP
QDS_SHUTDOWN_QUEUE REDO_THREAD_PENDING_WORK REQUEST_FOR_DEADLOCK_SEARCH RESOURCE_QUEUE
SERVER_IDLE_CHECK SLEEP_BPOOL_FLUSH SLEEP_DBSTARTUP SLEEP_DCOMSTARTUP SLEEP_MASTERDBREADY
SLEEP_MASTERMDREADY SLEEP_MASTERUPGRADED SLEEP_MSDBSTARTUP SLEEP_SYSTEMTASK SLEEP_TASK
SLEEP_TEMPDBSTARTUP SNI_HTTP_ACCEPT SOS_WORK_DISPATCHER SP_SERVER_DIAGNOSTICS_SLEEP
SQLTRACE_BUFFER_FLUSH SQLTRACE_INCREMENTAL_FLUSH_SLEEP SQLTRACE_WAIT_ENTRIES VDI_CLIENT_OTHER
WAIT_FOR_RESULTS WAITFOR WAITFOR_TASKSHUTDOWN WAIT_XTP_RECOVERY WAIT_XTP_HOST_WAIT
WAIT_XTP_OFFLINE_CKPT_NEW_LOG WAIT_XTP_CKPT_CLOSE XE_DISPATCHER_JOIN XE_DISPATCHER_WAIT
XE_TIMER_EVENT XE_LIVE_TARGET_TVF
""".split())

WAIT_STATS = """
SELECT wait_type, waiting_tasks_count, wait_time_ms, signal_wait_time_ms
FROM sys.dm_os_wait_stats
WHERE wait_time_ms > 0;
"""

# Query Store's window filter: intervals overlapping [since, until). Its times
# are datetimeoffset, which pyodbc can't read: compared here as UTC, and any
# returned time converted to plain UTC datetime2 (SWITCHOFFSET, then CONVERT).
IN_WINDOW = """i.end_time > TODATETIMEOFFSET(CAST(? AS DATETIME2), '+00:00')
               AND i.start_time < TODATETIMEOFFSET(CAST(? AS DATETIME2), '+00:00')"""

PER_PLAN = f"""
    SELECT p.query_id, rs.plan_id,
           SUM(rs.count_executions)                               AS executions,
           SUM(rs.avg_duration * rs.count_executions) / 1000.0    AS total_duration_ms,
           SUM(rs.avg_cpu_time * rs.count_executions) / 1000.0    AS total_cpu_ms,
           SUM(rs.avg_logical_io_reads * rs.count_executions)     AS total_logical_reads,
           MAX(rs.max_duration) / 1000.0                          AS max_duration_ms,
           CONVERT(DATETIME2(0), SWITCHOFFSET(MIN(i.start_time), '+00:00')) AS first_interval_utc,
           CONVERT(DATETIME2(0), SWITCHOFFSET(MAX(i.end_time), '+00:00'))   AS last_interval_utc
    FROM sys.query_store_runtime_stats AS rs
    JOIN sys.query_store_runtime_stats_interval AS i ON i.runtime_stats_interval_id = rs.runtime_stats_interval_id
    JOIN sys.query_store_plan AS p ON p.plan_id = rs.plan_id
    WHERE {IN_WINDOW}
    GROUP BY p.query_id, rs.plan_id"""

# The model chooses the order by NAME; each name maps to fixed SQL here.
TOP_QUERY_ORDER = {"duration": "total_duration_ms", "cpu": "total_cpu_ms", "reads": "total_logical_reads",
                   "executions": "executions"}

TOP_QUERIES = """
WITH per_plan AS ({per_plan}),
per_query AS (
    SELECT query_id, SUM(executions) AS executions, SUM(total_duration_ms) AS total_duration_ms,
           SUM(total_cpu_ms) AS total_cpu_ms, SUM(total_logical_reads) AS total_logical_reads,
           MAX(max_duration_ms) AS max_duration_ms, COUNT(*) AS plans_in_window
    FROM per_plan GROUP BY query_id)
SELECT TOP (?)
       pq.query_id, OBJECT_NAME(q.object_id) AS object_name,
       pq.executions, pq.total_duration_ms, pq.total_duration_ms / NULLIF(pq.executions, 0) AS avg_duration_ms,
       pq.max_duration_ms, pq.total_cpu_ms, pq.total_logical_reads,
       pq.total_logical_reads / NULLIF(pq.executions, 0) AS avg_logical_reads,
       pq.plans_in_window,
       (SELECT COUNT(*) FROM sys.query_store_plan AS fp
        WHERE fp.query_id = pq.query_id AND fp.is_forced_plan = 1)  AS forced_plans,
       CONVERT(VARCHAR(18), q.query_hash, 1)                       AS query_hash,
       t.query_sql_text                                            AS query_text
FROM per_query AS pq
JOIN sys.query_store_query AS q ON q.query_id = pq.query_id
JOIN sys.query_store_query_text AS t ON t.query_text_id = q.query_text_id
ORDER BY {order_by} DESC;
"""

QUERY_PLANS = """
WITH per_plan AS ({per_plan})
SELECT p.plan_id, p.query_id, CONVERT(VARCHAR(18), p.query_plan_hash, 1) AS plan_hash,
       p.is_forced_plan, p.force_failure_count, p.last_force_failure_reason_desc,
       p.plan_forcing_type_desc, p.is_parallel_plan, p.count_compiles,
       CONVERT(DATETIME2(0), SWITCHOFFSET(p.initial_compile_start_time, '+00:00')) AS first_compiled_utc,
       CONVERT(DATETIME2(0), SWITCHOFFSET(p.last_execution_time, '+00:00'))       AS last_execution_utc,
       pp.executions, pp.total_duration_ms, pp.total_duration_ms / NULLIF(pp.executions, 0) AS avg_duration_ms,
       pp.max_duration_ms, pp.total_cpu_ms, pp.total_logical_reads / NULLIF(pp.executions, 0) AS avg_logical_reads,
       pp.first_interval_utc, pp.last_interval_utc
FROM sys.query_store_plan AS p
LEFT JOIN per_plan AS pp ON pp.plan_id = p.plan_id
WHERE p.query_id = ?
ORDER BY p.plan_id;
"""

PLAN_XML = """
SELECT p.plan_id, p.query_id, p.is_forced_plan, CONVERT(VARCHAR(18), p.query_plan_hash, 1) AS plan_hash,
       TRY_CAST(p.query_plan AS NVARCHAR(MAX)) AS query_plan
FROM sys.query_store_plan AS p
WHERE p.plan_id = ?;
"""

# Queries that ran with MORE THAN ONE plan in the window, each plan's numbers
# side by side: the classic plan-regression signal.
PLAN_CHANGES = """
WITH per_plan AS ({per_plan}),
multi AS (SELECT query_id FROM per_plan GROUP BY query_id HAVING COUNT(*) > 1)
SELECT TOP (?)
       pp.query_id, pp.plan_id, CONVERT(VARCHAR(18), p.query_plan_hash, 1) AS plan_hash, p.is_forced_plan,
       pp.executions, pp.total_duration_ms / NULLIF(pp.executions, 0) AS avg_duration_ms,
       pp.total_logical_reads / NULLIF(pp.executions, 0) AS avg_logical_reads,
       pp.first_interval_utc, pp.last_interval_utc,
       OBJECT_NAME(q.object_id) AS object_name, LEFT(t.query_sql_text, 300) AS query_text_start
FROM per_plan AS pp
JOIN multi AS m ON m.query_id = pp.query_id
JOIN sys.query_store_plan AS p ON p.plan_id = pp.plan_id
JOIN sys.query_store_query AS q ON q.query_id = pp.query_id
JOIN sys.query_store_query_text AS t ON t.query_text_id = q.query_text_id
ORDER BY pp.query_id, pp.first_interval_utc;
"""


def _window_params(sql, since, until):
    start, end = parse_window(since, until)
    # Query Store compares in UTC (IN_WINDOW), so naive UTC datetimes, not server-local.
    return (start, end), [start.replace(tzinfo=None), end.replace(tzinfo=None)]


@tool("wait_stats_delta", "sqlserver_history", """
What SQL Server waited on DURING the next few seconds: two snapshots of sys.dm_os_wait_stats,
`seconds` apart (default 10), and the difference per wait type (wait ms, signal ms = time waiting
for a CPU after the resource was free, tasks), largest first, harmless background waits left out.
What the wait-type families wait FOR: LCK_M_* a lock, PAGEIOLATCH_* a data page being read from
disk, WRITELOG a transaction log write, RESOURCE_SEMAPHORE a memory grant, SOS_SCHEDULER_YIELD a
task giving up the CPU at the end of its time slice.""",
      {"seconds": {"type": "integer", "minimum": 2, "maximum": 30,
                   "description": "How long to sample (default 10)."}, "top": TOP})
def wait_stats_delta(ctx, seconds: int = 10, top: int = DEFAULT_ROWS) -> dict:
    sql = server(ctx)
    before = {r["wait_type"]: r for r in sql.rows(WAIT_STATS)}
    time.sleep(seconds)
    after = sql.rows(WAIT_STATS)
    rows = []
    for r in after:
        if r["wait_type"] in BENIGN_WAITS:
            continue
        b = before.get(r["wait_type"], {"wait_time_ms": 0, "signal_wait_time_ms": 0, "waiting_tasks_count": 0})
        wait_ms = r["wait_time_ms"] - b["wait_time_ms"]
        if wait_ms <= 0:
            continue
        rows.append({"wait_type": r["wait_type"], "wait_ms": wait_ms,
                     "signal_wait_ms": r["signal_wait_time_ms"] - b["signal_wait_time_ms"],
                     "tasks": r["waiting_tasks_count"] - b["waiting_tasks_count"],
                     "wait_ms_per_second": round(wait_ms / seconds, 1)})
    rows.sort(key=lambda r: r["wait_ms"], reverse=True)
    return evidence("wait_stats_delta", rows, source="sys.dm_os_wait_stats (two snapshots)", limit=top,
                    sample_seconds=seconds)


@tool("query_store_top_queries", "sqlserver_history", """
The top queries in a database over a time window, from Query Store: executions, total and average
duration (ms), max duration, CPU (ms), logical reads, how many plans each used in the window
(more than 1 = it ran with more than one plan), and how many of its plans are FORCED in Query
Store (forced_plans). Order by duration (default), cpu, reads, or executions.""",
      {"database": DATABASE, "since": SINCE, "until": UNTIL, "top": TOP,
       "order_by": {"type": "string", "enum": list(TOP_QUERY_ORDER), "description": "Default: duration."}},
      required=["database"])
def query_store_top_queries(ctx, database: str, since: str | None = None, until: str | None = None,
                            top: int = 10, order_by: str = "duration") -> dict:
    sql = server(ctx)
    window, params = _window_params(sql, since, until)
    query = TOP_QUERIES.format(per_plan=PER_PLAN, order_by=TOP_QUERY_ORDER[order_by])
    rows = sql.rows(query, *params, top + 1, database=database)
    return evidence("query_store_top_queries", rows, source=f"{database} Query Store", window=window,
                    limit=top, database=database, order_by=order_by)


@tool("query_plans", "sqlserver_history", """
Every plan Query Store has for one query (query_id from query_store_top_queries or
plan_changes), with each plan's numbers in the window side by side: executions, average duration
(ms), average logical reads, first and last interval it ran in, when it was first compiled, and
whether it's FORCED (and any forcing failures).""",
      {"database": DATABASE, "query_id": {"type": "integer", "minimum": 1}, "since": SINCE, "until": UNTIL},
      required=["database", "query_id"])
def query_plans(ctx, database: str, query_id: int, since: str | None = None, until: str | None = None) -> dict:
    sql = server(ctx)
    window, params = _window_params(sql, since, until)
    rows = sql.rows(QUERY_PLANS.format(per_plan=PER_PLAN), *params, query_id, database=database)
    if not rows:
        raise ToolError(f"Query Store in {database} has no query {query_id}")
    return evidence("query_plans", rows, source=f"{database} Query Store", window=window,
                    database=database, query_id=query_id)


SHOWPLAN = "{http://schemas.microsoft.com/sqlserver/2004/07/showplan}"


def summarize_plan(plan_xml: str) -> dict:
    """The parts of a showplan that matter for a diagnosis. Pure function (unit-tested).
    Deliberately NOT included: ParameterCompiledValue / runtime values, which can be
    real customer data (the plan's compile-time parameters)."""
    try:
        root = ET.fromstring(plan_xml)
    except ET.ParseError as error:
        raise ToolError(f"the plan XML couldn't be read: {error}") from None
    operators: dict[str, int] = {}
    accesses = []
    for op in root.iter(f"{SHOWPLAN}RelOp"):
        name = op.get("PhysicalOp", "?")
        operators[name] = operators.get(name, 0) + 1
        obj = op.find(f".//{SHOWPLAN}Object")
        if name in ("Index Scan", "Clustered Index Scan", "Table Scan", "Index Seek", "Clustered Index Seek",
                    "Key Lookup", "RID Lookup") and obj is not None:
            accesses.append({"operator": name,
                             "object": ".".join(p.strip("[]") for p in (obj.get("Schema"), obj.get("Table")) if p),
                             "index": (obj.get("Index") or "").strip("[]") or None,
                             "estimated_rows": float(op.get("EstimateRows", 0)),
                             "estimated_cost": float(op.get("EstimatedTotalSubtreeCost", 0))})
    missing = []
    for group in root.iter(f"{SHOWPLAN}MissingIndexGroup"):
        for index in group.iter(f"{SHOWPLAN}MissingIndex"):
            columns = {usage.get("Usage"): [c.get("Name", "").strip("[]") for c in usage.iter(f"{SHOWPLAN}Column")]
                       for usage in index.iter(f"{SHOWPLAN}ColumnGroup")}
            missing.append({"impact_pct": float(group.get("Impact", 0)),
                            "table": ".".join(p.strip("[]") for p in (index.get("Schema"), index.get("Table")) if p),
                            "equality": columns.get("EQUALITY", []), "inequality": columns.get("INEQUALITY", []),
                            "include": columns.get("INCLUDE", [])})
    warnings = sorted({child.tag.replace(SHOWPLAN, "") for w in root.iter(f"{SHOWPLAN}Warnings") for child in w})
    statement = root.find(f".//{SHOWPLAN}StmtSimple")
    return {
        "estimated_statement_cost": float(statement.get("StatementSubTreeCost", 0)) if statement is not None else None,
        "operators": dict(sorted(operators.items(), key=lambda kv: -kv[1])),
        "data_access": sorted(accesses, key=lambda a: -a["estimated_cost"])[:15],
        "missing_indexes": missing,
        "warnings": warnings,
    }


@tool("plan_details", "sqlserver_history", """
What one Query Store plan does (plan_id from query_plans): estimated cost, operator counts, how
it reads each table (index seeks vs scans vs lookups, which index, estimated rows), missing-index
hints with their estimated impact (%), and warnings (spills, implicit conversions, ...).""",
      {"database": DATABASE, "plan_id": {"type": "integer", "minimum": 1}}, required=["database", "plan_id"])
def plan_details(ctx, database: str, plan_id: int) -> dict:
    rows = server(ctx).rows(PLAN_XML, plan_id, database=database)
    if not rows:
        raise ToolError(f"Query Store in {database} has no plan {plan_id}")
    row = rows[0]
    summary = summarize_plan(row.pop("query_plan") or "<ShowPlanXML/>")
    return evidence("plan_details", [{**row, **summary}], source=f"{database} Query Store plan", database=database)


@tool("plan_changes", "sqlserver_history", """
Queries that ran with MORE THAN ONE plan in a time window, each plan's average duration (ms) and
reads side by side, and when each plan first and last ran: shows when a plan changed and whether
the new one is slower. Empty = no query changed plans in the window.""",
      {"database": DATABASE, "since": SINCE, "until": UNTIL, "top": TOP}, required=["database"])
def plan_changes(ctx, database: str, since: str | None = None, until: str | None = None,
                 top: int = 50) -> dict:
    sql = server(ctx)
    window, params = _window_params(sql, since, until)
    rows = sql.rows(PLAN_CHANGES.format(per_plan=PER_PLAN), *params, top + 1, database=database)
    return evidence("plan_changes", rows, source=f"{database} Query Store", window=window, limit=top,
                    database=database)


QUERIES = {"WAIT_STATS": WAIT_STATS,
           "TOP_QUERIES": TOP_QUERIES.format(per_plan=PER_PLAN, order_by="total_duration_ms"),
           "QUERY_PLANS": QUERY_PLANS.format(per_plan=PER_PLAN), "PLAN_XML": PLAN_XML,
           "PLAN_CHANGES": PLAN_CHANGES.format(per_plan=PER_PLAN)}
