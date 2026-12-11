"""The routine work and its records: SQL Agent jobs, backups and the log chain, the
vendor ETL, ReportingDB refreshes, restore tests, Ola's maintenance log, and
Extended Events (deadlock graphs, blocked-process reports, slow statements, errors).

Each tool reads its own fixed table (the model never names one). Times in the
tables are SQL Server's local time; returned as UTC.
Needs: atlas_reader's SELECT on exactly these tables, EXECUTE on
msdb.dbo.agent_datetime, and VIEW SERVER PERFORMANCE STATE for the XE files.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET

from .base import DEFAULT_ROWS, SINCE, TOP, UNTIL, evidence, parse_window, tool
from .sql import server

DEFAULT_OPS_WINDOW_DAYS = 1      # job, backup, run history: the last day unless asked otherwise

JOB_RUNS = """
SELECT TOP (?)
       h.instance_id, j.name AS job_name, c.name AS category,
       CASE h.run_status WHEN 0 THEN 'failed' WHEN 1 THEN 'succeeded' WHEN 2 THEN 'retry'
                         WHEN 3 THEN 'cancelled' ELSE 'in progress' END AS outcome,
       msdb.dbo.agent_datetime(h.run_date, h.run_time) AS started_at,
       (h.run_duration / 10000) * 3600 + (h.run_duration / 100 % 100) * 60 + h.run_duration % 100 AS duration_seconds,
       h.message, fs.step_id AS failed_step_id, fs.step_name AS failed_step_name, fs.message AS failed_step_message
FROM msdb.dbo.sysjobhistory AS h
JOIN msdb.dbo.sysjobs AS j ON j.job_id = h.job_id
JOIN msdb.dbo.syscategories AS c ON c.category_id = j.category_id
OUTER APPLY (
    SELECT TOP 1 s.step_id, s.step_name, s.message
    FROM msdb.dbo.sysjobhistory AS s
    WHERE s.job_id = h.job_id AND s.step_id > 0 AND s.run_status = 0
      AND s.instance_id < h.instance_id
      AND s.instance_id > ISNULL((SELECT MAX(p.instance_id) FROM msdb.dbo.sysjobhistory AS p
                                  WHERE p.job_id = h.job_id AND p.step_id = 0
                                    AND p.instance_id < h.instance_id), 0)
    ORDER BY s.instance_id DESC) AS fs
WHERE h.step_id = 0
  AND msdb.dbo.agent_datetime(h.run_date, h.run_time) >= ?
  AND msdb.dbo.agent_datetime(h.run_date, h.run_time) < ?
  AND (? IS NULL OR j.name = ?)
  AND (? = 0 OR h.run_status = 0)
ORDER BY h.instance_id DESC;
"""

BACKUPS = """
SELECT TOP (?)
       b.backup_set_id, b.database_name,
       CASE b.type WHEN 'D' THEN 'FULL' WHEN 'I' THEN 'DIFF' WHEN 'L' THEN 'LOG' ELSE b.type END AS backup_type,
       b.backup_start_date, b.backup_finish_date,
       DATEDIFF(SECOND, b.backup_start_date, b.backup_finish_date) AS duration_seconds,
       b.backup_size / 1048576.0 AS size_mb, b.compressed_backup_size / 1048576.0 AS compressed_mb,
       b.is_copy_only, b.has_backup_checksums, b.recovery_model,
       b.first_lsn, b.last_lsn, b.database_backup_lsn, m.physical_device_name
FROM msdb.dbo.backupset AS b
JOIN msdb.dbo.backupmediafamily AS m ON m.media_set_id = b.media_set_id AND m.family_sequence_number = 1
WHERE b.database_name = ? AND b.backup_finish_date >= ? AND b.backup_finish_date < ?
ORDER BY b.backup_finish_date DESC;
"""

ETL_RUNS = """
SELECT TOP (?)
       run_id, feed, contract_version, started_at, finished_at, status,
       DATEDIFF(SECOND, started_at, finished_at) AS duration_seconds,
       rows_read, rows_skipped, rows_inserted, rows_updated, rows_discontinued, rows_unchanged,
       vendor_newest_price_at, error_stage, error_message
FROM SalesDB.ops.etl_runs
WHERE started_at >= ? AND started_at < ?
ORDER BY run_id DESC;
"""

REFRESH_RUNS = """
SELECT TOP (?)
       run_id, mode, from_date, cutoff_at, started_at, finished_at, status,
       DATEDIFF(SECOND, started_at, finished_at) AS duration_seconds,
       sale_lines, days_rebuilt, rows_written, error_message
FROM ReportingDB.ops.refresh_runs
WHERE started_at >= ? AND started_at < ?
ORDER BY run_id DESC;
"""

RESTORE_TESTS = """
SELECT TOP (?)
       run_id, started_at, finished_at, status, source_database, restore_database,
       full_backup_finished_at, log_backups_restored, restored_to, restore_seconds, checkdb_seconds,
       error_message
FROM DBA.dbo.restore_test_runs
WHERE started_at >= ? AND started_at < ?
ORDER BY run_id DESC;
"""

COMMAND_LOG = """
SELECT TOP (?)
       ID AS command_log_id, DatabaseName AS database_name, CommandType AS command_type,
       CASE WHEN ObjectName IS NULL THEN NULL ELSE CONCAT(SchemaName, N'.', ObjectName) END AS object_name,
       IndexName AS index_name, StartTime AS started_at, EndTime AS finished_at,
       DATEDIFF(SECOND, StartTime, EndTime) AS duration_seconds, ErrorNumber AS error_number,
       ErrorMessage AS error_message, LEFT(Command, 1000) AS command
FROM DBA.dbo.CommandLog
WHERE StartTime >= ? AND StartTime < ?
  AND (? = 0 OR ErrorNumber <> 0)
ORDER BY ID DESC;
"""

# timestamp_utc is already UTC (SQL Server 2017+). Parameters: pattern, event
# names (comma-separated), since, until (UTC).
XE_EVENTS = """
SELECT TOP (?) object_name AS event_name, timestamp_utc, CAST(event_data AS NVARCHAR(MAX)) AS event_data
FROM sys.fn_xe_file_target_read_file(?, NULL, NULL, NULL)
WHERE object_name IN (SELECT value FROM STRING_SPLIT(?, ','))
  AND timestamp_utc >= ? AND timestamp_utc < ?
ORDER BY timestamp_utc DESC;
"""

XE_KINDS = {
    "deadlock": ["xml_deadlock_report"],
    "blocked_process": ["blocked_process_report"],
    "slow_statement": ["rpc_completed", "sql_batch_completed"],
    "error": ["error_reported"],
}


def _ops_window(since, until):
    from datetime import timedelta
    return parse_window(since, until, default=timedelta(days=DEFAULT_OPS_WINDOW_DAYS), maximum=timedelta(days=14))


@tool("job_history", "operations", """
SQL Agent job runs in a time window (default: the last day), newest first: job, outcome
(succeeded / failed / retry / cancelled), start (UTC), duration (s), the job's message, and for a
failed run the failing step's number, name and error message. Filter by job name or failures only.""",
      {"since": SINCE, "until": UNTIL, "top": TOP,
       "job_name": {"type": "string", "maxLength": 128, "description": "Exact job name, e.g. 'ShopLite - Vendor ETL'."},
       "failed_only": {"type": "boolean", "description": "Only failed runs (default false)."}})
def job_history(ctx, since=None, until=None, top: int = 50, job_name: str | None = None,
                failed_only: bool = False) -> dict:
    sql = server(ctx)
    window = _ops_window(since, until)
    rows = sql.rows(JOB_RUNS, top + 1, sql.to_server(window[0]), sql.to_server(window[1]),
                    job_name, job_name, 1 if failed_only else 0)
    return evidence("job_history", sql.utc_fields(rows, "started_at"), source="msdb.dbo.sysjobhistory",
                    window=window, limit=top)


def log_chain_gaps(backups: list[dict]) -> list[dict]:
    """Breaks in the LOG backup chain: each log backup must start (first_lsn) where
    the previous one ended (last_lsn). Pure function (unit-tested). Input: any order."""
    logs = sorted((b for b in backups if b["backup_type"] == "LOG" and not b.get("is_copy_only")),
                  key=lambda b: b["first_lsn"])
    gaps = []
    for previous, current in zip(logs, logs[1:]):
        if current["first_lsn"] != previous["last_lsn"]:
            gaps.append({"after_backup_set_id": previous["backup_set_id"],
                         "before_backup_set_id": current["backup_set_id"],
                         "previous_last_lsn": previous["last_lsn"], "next_first_lsn": current["first_lsn"]})
    return gaps


@tool("backup_history", "operations", """
A database's backups in a time window (default: the last day), newest first: type (FULL, DIFF,
LOG), start and finish (UTC), duration (s), size and compressed size (MB), checksums, recovery
model at the time, and where it was written. Also checks the LOG chain in the window
(log_chain_gaps: each log backup must start where the previous ended; a gap means
point-in-time restore across it is impossible).""",
      {"database": {"type": "string", "enum": ["SalesDB", "ReportingDB", "DBA", "master", "msdb", "model"]},
       "since": SINCE, "until": UNTIL, "top": TOP}, required=["database"])
def backup_history(ctx, database: str, since=None, until=None, top: int = 100) -> dict:
    sql = server(ctx)
    window = _ops_window(since, until)
    rows = sql.utc_fields(sql.rows(BACKUPS, top + 1, database, sql.to_server(window[0]), sql.to_server(window[1])),
                          "backup_start_date", "backup_finish_date")
    gaps = log_chain_gaps(rows[:top])
    return evidence("backup_history", rows, source="msdb.dbo.backupset", window=window, limit=top,
                    database=database, log_chain_gaps=gaps)


def _runs(ctx, name: str, query: str, source: str, since, until, top: int, *time_fields: str) -> dict:
    sql = server(ctx)
    window = _ops_window(since, until)
    rows = sql.rows(query, top + 1, sql.to_server(window[0]), sql.to_server(window[1]))
    return evidence(name, sql.utc_fields(rows, *time_fields), source=source, window=window, limit=top)


@tool("etl_runs", "operations", """
The vendor ETL's runs (SalesDB.ops.etl_runs) in a time window (default: the last day), newest
first: status (succeeded / failed / running), duration (s), rows read / inserted / updated /
discontinued / skipped, the vendor's newest price time, and for a failure the stage (connect,
validate, extract, stage, merge) and the error, e.g. the contract violation.""",
      {"since": SINCE, "until": UNTIL, "top": TOP})
def etl_runs(ctx, since=None, until=None, top: int = DEFAULT_ROWS) -> dict:
    return _runs(ctx, "etl_runs", ETL_RUNS, "SalesDB.ops.etl_runs", since, until, top,
                 "started_at", "finished_at", "vendor_newest_price_at")


@tool("refresh_runs", "operations", """
ReportingDB's refresh runs (ReportingDB.ops.refresh_runs) in a time window (default: the last
day), newest first: mode (incremental / full), status, duration (s), days rebuilt, rows written,
and the error of a failed run.""",
      {"since": SINCE, "until": UNTIL, "top": TOP})
def refresh_runs(ctx, since=None, until=None, top: int = DEFAULT_ROWS) -> dict:
    return _runs(ctx, "refresh_runs", REFRESH_RUNS, "ReportingDB.ops.refresh_runs", since, until, top,
                 "started_at", "finished_at", "cutoff_at")


@tool("restore_tests", "operations", """
The weekly restore tests (DBA.dbo.restore_test_runs) in a time window (default: the last day;
widen it to see last week's), newest first: status, the full backup used, log backups restored,
how recent the restored copy is (restored_to, UTC), restore time (s, the measured RTO), CHECKDB
time (s), and the error of a failed test.""",
      {"since": SINCE, "until": UNTIL, "top": TOP})
def restore_tests(ctx, since=None, until=None, top: int = DEFAULT_ROWS) -> dict:
    return _runs(ctx, "restore_tests", RESTORE_TESTS, "DBA.dbo.restore_test_runs", since, until, top,
                 "started_at", "finished_at", "full_backup_finished_at", "restored_to")


@tool("maintenance_log", "operations", """
What Ola Hallengren's maintenance did (DBA.dbo.CommandLog) in a time window (default: the last
day), newest first: backups, integrity checks, index rebuilds/reorganizes and statistics updates,
with database, object, index, duration (s), and error number and message (0 = fine). Set
errors_only for failures.""",
      {"since": SINCE, "until": UNTIL, "top": TOP,
       "errors_only": {"type": "boolean", "description": "Only commands that failed (default false)."}})
def maintenance_log(ctx, since=None, until=None, top: int = 50, errors_only: bool = False) -> dict:
    sql = server(ctx)
    window = _ops_window(since, until)
    rows = sql.rows(COMMAND_LOG, top + 1, sql.to_server(window[0]), sql.to_server(window[1]),
                    1 if errors_only else 0)
    return evidence("maintenance_log", sql.utc_fields(rows, "started_at", "finished_at"),
                    source="DBA.dbo.CommandLog", window=window, limit=top)


# ---------------------------------------------------------------------------
# Extended Events
# ---------------------------------------------------------------------------
def _text(element) -> str | None:
    if element is None:
        return None
    value = element.find("value")
    return (value.text if value is not None else element.text) or None


def _process(p) -> dict:
    """One <process> of a deadlock graph or blocked-process report: who it was, what it ran."""
    stack = [f.text.strip() for f in p.iter("frame") if f.text and f.text.strip()]
    inputbuf = p.find("inputbuf")
    return {"spid": p.get("spid"), "client_app": p.get("clientapp"), "login": p.get("loginname"),
            "host": p.get("hostname"), "database_id": p.get("currentdb"),
            "isolation_level": p.get("isolationlevel"), "status": p.get("status"),
            "wait_resource": p.get("waitresource"), "wait_ms": p.get("waittime"), "lock_mode": p.get("lockMode"),
            "transaction_count": p.get("trancount"), "last_batch_started": p.get("lastbatchstarted"),
            "statement": (stack[0] if stack else None),
            "input_buffer": (inputbuf.text.strip() if inputbuf is not None and inputbuf.text else None)}


def summarize_deadlock(event_xml: str) -> dict:
    """The deadlock graph inside an xml_deadlock_report event: the victim, each process
    (app, login, statement, what it waited for) and each resource (object, index, who
    held it and who wanted it). Pure function (unit-tested)."""
    root = ET.fromstring(event_xml)
    deadlock = root.find(".//deadlock")
    if deadlock is None:
        return {"note": "no deadlock graph in the event"}
    victims = [v.get("id") for v in deadlock.iter("victimProcess")]
    processes = {p.get("id"): _process(p) for p in deadlock.iter("process")}
    resources = []
    for resource_list in deadlock.iter("resource-list"):
        for r in resource_list:
            resources.append({
                "type": r.tag, "object": r.get("objectname"), "index": r.get("indexname"), "mode": r.get("mode"),
                "held_by": [processes.get(o.get("id"), {}).get("spid") for o in r.iter("owner")],
                "wanted_by": [processes.get(w.get("id"), {}).get("spid") for w in r.iter("waiter")]})
    return {"victim_spids": [processes.get(v, {}).get("spid") for v in victims],
            "processes": list(processes.values()), "resources": resources}


def summarize_blocked_process(event_xml: str) -> dict:
    """A blocked_process_report: the blocked and the blocking process. Pure function."""
    root = ET.fromstring(event_xml)
    report = root.find(".//blocked-process-report")
    if report is None:
        return {"note": "no report in the event"}
    blocked = report.find("blocked-process/process")
    blocking = report.find("blocking-process/process")
    return {"blocked": _process(blocked) if blocked is not None else None,
            "blocking": _process(blocking) if blocking is not None else None}


def summarize_event(name: str, event_xml: str) -> dict:
    """Any captured event: common fields (app, database, duration ms, ...) plus a
    summary of a deadlock or blocked-process report. Raw XML isn't returned (size)."""
    try:
        root = ET.fromstring(event_xml)
    except ET.ParseError:
        return {"note": "event XML couldn't be read"}
    data = {d.get("name"): _text(d) for d in root.findall("data")}
    actions = {a.get("name"): _text(a) for a in root.findall("action")}
    out = {"database": actions.get("database_name") or data.get("database_name"),
           "client_app": actions.get("client_app_name"), "login": actions.get("server_principal_name"),
           "host": actions.get("client_hostname"), "session_id": actions.get("session_id")}
    if data.get("duration") is not None:
        out["duration_ms"] = round(int(data["duration"]) / 1000.0, 1)       # microseconds in XE
    if data.get("cpu_time") is not None:
        out["cpu_ms"] = round(int(data["cpu_time"]) / 1000.0, 1)
    if data.get("logical_reads") is not None:
        out["logical_reads"] = int(data["logical_reads"])
    if name == "error_reported":
        out.update({"error_number": data.get("error_number"), "severity": data.get("severity"),
                    "message": data.get("message")})
    text = data.get("statement") or data.get("batch_text") or actions.get("sql_text")
    if text:
        out["sql_text"] = text
    if name == "xml_deadlock_report":
        out["deadlock"] = summarize_deadlock(event_xml)
    elif name == "blocked_process_report":
        out["blocked_process"] = summarize_blocked_process(event_xml)
    return {k: v for k, v in out.items() if v is not None}


@tool("extended_events", "operations", """
Events captured by the ShopLite_Diagnostics Extended Events session in a time window (default: the
last hour), newest first. kind: deadlock (the deadlock graph summarized: victim, each process's
app, login and statement, each locked resource with who held and who wanted it), blocked_process
(blocking over 10 s: the blocked and the blocking process), slow_statement (RPCs and batches over
2 s: duration and CPU ms, reads, text), or error (severity 16 and up: number, message).""",
      {"kind": {"type": "string", "enum": list(XE_KINDS)}, "since": SINCE, "until": UNTIL, "top": TOP},
      required=["kind"])
def extended_events(ctx, kind: str, since=None, until=None, top: int = DEFAULT_ROWS) -> dict:
    sql = server(ctx)
    window = parse_window(since, until)
    raw = sql.rows(XE_EVENTS, top + 1, ctx.settings.xe_file_pattern, ",".join(XE_KINDS[kind]),
                   window[0].replace(tzinfo=None), window[1].replace(tzinfo=None))
    rows = [{"event": r["event_name"], "time": r["timestamp_utc"], **summarize_event(r["event_name"], r["event_data"])}
            for r in raw]
    return evidence("extended_events", rows, source="Extended Events ShopLite_Diagnostics", window=window,
                    limit=top, kind=kind)


QUERIES = {"JOB_RUNS": JOB_RUNS, "BACKUPS": BACKUPS, "ETL_RUNS": ETL_RUNS, "REFRESH_RUNS": REFRESH_RUNS,
           "RESTORE_TESTS": RESTORE_TESTS, "COMMAND_LOG": COMMAND_LOG, "XE_EVENTS": XE_EVENTS}
