"""SQL Server, right now: the server, running requests, blocking chains, current waits.

Live DMVs only show the present: use these while an incident is happening.
For the past, use sqlserver_history (Query Store, wait deltas), operations
(job and run history, Extended Events), or Log Analytics (B3; production only).
Atlas's own sessions (program name "Atlas/...") are left out of every result.
Needs: atlas_reader's VIEW SERVER PERFORMANCE STATE.
"""

from __future__ import annotations

from .base import DEFAULT_ROWS, TOP, evidence, tool
from .sql import APP_NAME, server

NOT_ATLAS = "ISNULL(s.program_name, N'') NOT LIKE N'Atlas/%'"

SERVER_OVERVIEW = """
SELECT CAST(SERVERPROPERTY('MachineName') AS NVARCHAR(128))   AS machine_name,
       CAST(SERVERPROPERTY('ProductVersion') AS NVARCHAR(64))  AS product_version,
       CAST(SERVERPROPERTY('Edition') AS NVARCHAR(128))        AS edition,
       i.sqlserver_start_time, i.cpu_count, i.scheduler_count,
       i.physical_memory_kb / 1024                             AS physical_memory_mb,
       i.committed_kb / 1024                                   AS committed_memory_mb,
       i.committed_target_kb / 1024                            AS target_memory_mb,
       SYSDATETIME()                                           AS server_time
FROM sys.dm_os_sys_info AS i;
"""

# Current values only (cntr_type 65792): rates need two samples (see wait_stats_delta).
CURRENT_COUNTERS = """
SELECT RTRIM(counter_name) AS counter_name, cntr_value AS value
FROM sys.dm_os_performance_counters
WHERE cntr_type = 65792
  AND counter_name IN (N'User Connections', N'Processes blocked', N'Page life expectancy',
                       N'Memory Grants Pending', N'Memory Grants Outstanding',
                       N'Total Server Memory (KB)', N'Target Server Memory (KB)')
  AND (RTRIM(object_name) LIKE N'%:General Statistics' OR RTRIM(object_name) LIKE N'%:Memory Manager'
       OR (RTRIM(object_name) LIKE N'%:Buffer Manager' AND counter_name = N'Page life expectancy'));
"""

ACTIVE_REQUESTS = f"""
SELECT TOP (?)
       r.session_id, r.status, r.command, DB_NAME(r.database_id) AS database_name,
       s.program_name, s.login_name, s.host_name,
       r.start_time, DATEDIFF_BIG(MILLISECOND, r.start_time, SYSDATETIME()) AS elapsed_ms,
       r.cpu_time AS cpu_ms, r.logical_reads, r.reads AS physical_reads, r.writes,
       r.wait_type, r.wait_time AS wait_ms, r.wait_resource, r.last_wait_type,
       NULLIF(r.blocking_session_id, 0) AS blocking_session_id,
       r.open_transaction_count, r.granted_query_memory * 8 AS granted_memory_kb, r.dop,
       CONVERT(VARCHAR(18), r.query_hash, 1) AS query_hash,
       CONVERT(VARCHAR(18), r.query_plan_hash, 1) AS plan_hash,
       SUBSTRING(t.text, r.statement_start_offset / 2 + 1,
           (CASE r.statement_end_offset WHEN -1 THEN DATALENGTH(t.text)
                 ELSE r.statement_end_offset END - r.statement_start_offset) / 2 + 1) AS statement_text
FROM sys.dm_exec_requests AS r
JOIN sys.dm_exec_sessions AS s ON s.session_id = r.session_id
OUTER APPLY sys.dm_exec_sql_text(r.sql_handle) AS t
WHERE s.is_user_process = 1 AND r.session_id <> @@SPID AND {NOT_ATLAS}
ORDER BY elapsed_ms DESC;
"""

# Every waiting request and who it waits on. Positive IDs only (negative ones
# are special cases, e.g. orphaned distributed transactions).
BLOCKED_REQUESTS = """
SELECT r.session_id, r.blocking_session_id, r.wait_type, r.wait_time AS wait_ms, r.wait_resource
FROM sys.dm_exec_requests AS r
WHERE r.blocking_session_id > 0 AND r.blocking_session_id <> r.session_id;
"""

# Details of the sessions in the chains. For an idle head blocker (sleeping,
# transaction still open) the statement is the LAST one it ran, from its
# connection: usually the clue. Parameter: comma-separated session IDs.
SESSION_DETAILS = """
SELECT s.session_id, DB_NAME(s.database_id) AS database_name, s.program_name, s.login_name,
       s.host_name, s.status, s.open_transaction_count, s.last_request_end_time,
       (SELECT MIN(at.transaction_begin_time)
        FROM sys.dm_tran_session_transactions AS st
        JOIN sys.dm_tran_active_transactions AS at ON at.transaction_id = st.transaction_id
        WHERE st.session_id = s.session_id)                          AS oldest_transaction_begin,
       CASE WHEN r.session_id IS NULL THEN 'last statement (session idle)' ELSE 'running now' END
                                                                    AS statement_kind,
       COALESCE(current_stmt.text, last_batch.text)                 AS statement_text
FROM sys.dm_exec_sessions AS s
LEFT JOIN sys.dm_exec_requests AS r ON r.session_id = s.session_id
LEFT JOIN sys.dm_exec_connections AS c ON c.session_id = s.session_id
OUTER APPLY (
    SELECT SUBSTRING(t.text, r.statement_start_offset / 2 + 1,
               (CASE r.statement_end_offset WHEN -1 THEN DATALENGTH(t.text)
                     ELSE r.statement_end_offset END - r.statement_start_offset) / 2 + 1) AS text
    FROM sys.dm_exec_sql_text(r.sql_handle) AS t) AS current_stmt
OUTER APPLY (SELECT t.text FROM sys.dm_exec_sql_text(c.most_recent_sql_handle) AS t) AS last_batch
WHERE s.session_id IN (SELECT CAST(value AS INT) FROM STRING_SPLIT(?, ','));
"""

CURRENT_WAITS = f"""
SELECT wt.wait_type, COUNT(*) AS waiting_tasks, SUM(wt.wait_duration_ms) AS total_wait_ms,
       MAX(wt.wait_duration_ms) AS longest_wait_ms,
       SUM(CASE WHEN wt.blocking_session_id IS NOT NULL THEN 1 ELSE 0 END) AS tasks_blocked_by_a_session
FROM sys.dm_os_waiting_tasks AS wt
JOIN sys.dm_exec_sessions AS s ON s.session_id = wt.session_id
WHERE s.is_user_process = 1 AND wt.session_id <> @@SPID AND {NOT_ATLAS}
GROUP BY wt.wait_type
ORDER BY total_wait_ms DESC;
"""


@tool("server_overview", "sqlserver_live", """
SQL Server's identity and state now: version, start time (a recent restart resets every
cumulative statistic), CPUs, memory committed vs target, and current counters (user
connections, processes blocked, page life expectancy, memory grants pending).""")
def server_overview(ctx) -> dict:
    sql = server(ctx)
    info = sql.utc_fields(sql.rows(SERVER_OVERVIEW), "sqlserver_start_time", "server_time")
    counters = {r["counter_name"]: r["value"] for r in sql.rows(CURRENT_COUNTERS)}
    return evidence("server_overview", info, source="sys.dm_os_sys_info, sys.dm_os_performance_counters",
                    counters=counters)


@tool("active_requests", "sqlserver_live", """
Requests running right now (user sessions), longest first: status, elapsed and CPU time (ms),
reads, wait type and wait time, who blocks it (blocking_session_id), memory grant, the
statement text, and query/plan hashes (to look up in Query Store).""",
      {"top": TOP})
def active_requests(ctx, top: int = DEFAULT_ROWS) -> dict:
    sql = server(ctx)
    rows = sql.utc_fields(sql.rows(ACTIVE_REQUESTS, top + 1), "start_time")
    return evidence("active_requests", rows, source="sys.dm_exec_requests", limit=top)


def build_chains(blocked: list[dict]) -> list[dict]:
    """From (session_id, blocking_session_id) pairs to chains: every HEAD blocker
    (blocks others, waits on nobody) with the sessions it blocks, directly or
    through others. Pure function: unit-tested without a server."""
    blocker_of = {b["session_id"]: b["blocking_session_id"] for b in blocked}
    children: dict[int, list[int]] = {}
    for session, blocker in blocker_of.items():
        children.setdefault(blocker, []).append(session)

    def head_of(session: int) -> int:
        seen = set()
        while session in blocker_of and session not in seen:      # `seen`: a cycle is a deadlock in the making
            seen.add(session)
            session = blocker_of[session]
        return session

    heads = sorted({head_of(s) for s in blocker_of})
    chains = []
    for head in heads:
        blocked_sessions, stack = [], list(children.get(head, []))
        while stack:
            s = stack.pop()
            if s not in blocked_sessions and s != head:
                blocked_sessions.append(s)
                stack.extend(children.get(s, []))
        chains.append({"head_session_id": head, "blocked_session_ids": sorted(blocked_sessions)})
    return chains


@tool("blocking_chains", "sqlserver_live", """
Blocking right now: each HEAD blocker (blocks others, waits on nobody) with every session it
blocks, directly or through others. For each session: program, login, host, status, open
transactions and when the oldest began (how long locks have been held), and its statement (for an
idle head blocker: the LAST statement it ran, from its connection). For blocked sessions: wait type,
wait time (ms) and the resource. Empty = no blocking now.""")
def blocking_chains(ctx) -> dict:
    sql = server(ctx)
    blocked = sql.rows(BLOCKED_REQUESTS)
    if not blocked:
        return evidence("blocking_chains", [], source="sys.dm_exec_requests", notes=["No request is blocked right now."])
    chains = build_chains(blocked)
    ids = {b["session_id"] for b in blocked} | {c["head_session_id"] for c in chains}
    details = {d["session_id"]: d for d in sql.utc_fields(
        sql.rows(SESSION_DETAILS, ",".join(str(i) for i in sorted(ids))),
        "last_request_end_time", "oldest_transaction_begin")}
    waits = {b["session_id"]: b for b in blocked}
    rows = []
    for chain in chains:
        head = chain["head_session_id"]
        rows.append({
            "head": details.get(head, {"session_id": head, "note": "session ended"}),
            "blocked_count": len(chain["blocked_session_ids"]),
            "blocked": [{**details.get(s, {"session_id": s}),
                         "blocked_by": waits[s]["blocking_session_id"], "wait_type": waits[s]["wait_type"],
                         "wait_ms": waits[s]["wait_ms"], "wait_resource": waits[s]["wait_resource"]}
                        for s in chain["blocked_session_ids"] if s in waits],
        })
    rows.sort(key=lambda r: r["blocked_count"], reverse=True)
    return evidence("blocking_chains", rows, source="sys.dm_exec_requests, sys.dm_exec_sessions, sys.dm_tran_*")


@tool("current_waits", "sqlserver_live", """
What user requests are waiting on right now, grouped by wait type: tasks waiting, total and
longest wait (ms), and how many are blocked by another session. A snapshot of this moment;
for what the server waited on over the last seconds, use wait_stats_delta.""")
def current_waits(ctx) -> dict:
    return evidence("current_waits", server(ctx).rows(CURRENT_WAITS), source="sys.dm_os_waiting_tasks")


# Every query this module runs, for the static FROM/JOIN allow-list test.
QUERIES = {"SERVER_OVERVIEW": SERVER_OVERVIEW, "CURRENT_COUNTERS": CURRENT_COUNTERS,
           "ACTIVE_REQUESTS": ACTIVE_REQUESTS, "BLOCKED_REQUESTS": BLOCKED_REQUESTS,
           "SESSION_DETAILS": SESSION_DETAILS, "CURRENT_WAITS": CURRENT_WAITS}
assert APP_NAME.startswith("Atlas/")       # NOT_ATLAS above depends on it
