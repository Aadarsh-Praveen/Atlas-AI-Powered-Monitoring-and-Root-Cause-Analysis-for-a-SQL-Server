"""Integration tests: the atlas_reader login (atlas/sql/001_atlas_reader_login.sql)
holds exactly the access Atlas needs, against LOCAL Docker SQL Server.

Both sides are tested: what it CAN read (DMVs, Query Store, structure through
VIEW DEFINITION, the operations tables, Extended Events) and what it can NOT
(business rows, writes, procedures, Agent control, the security DMVs).

Needs: Phase 4 set up locally (SalesDB, ReportingDB, DBA with Ola, the XE
session), the login script applied, and ATLAS_READER_PASSWORD in the root
.env. Anything not on localhost stops the run. SQL Server unreachable: SKIP.

    atlas/.venv/bin/python -m pytest atlas/tests/test_reader_login.py -v     (from the repo root)
"""

import pyodbc
import pytest

from atlas.common.settings import SettingsError, load_settings

pytestmark = pytest.mark.integration

ODBC_DRIVER = "ODBC Driver 18 for SQL Server"
LOCAL_XE_FILES = "/var/opt/mssql/xe/ShopLite_Diagnostics*.xel"   # the container's path (server/jobs/README.md)


@pytest.fixture(scope="session")
def settings():
    loaded = load_settings()
    try:
        loaded.require_sql()
    except SettingsError as error:
        pytest.skip(str(error))
    if loaded.sql_host not in ("localhost", "127.0.0.1"):
        pytest.exit(f"ATLAS_SQL_HOST is '{loaded.sql_host}'. These tests run against local SQL Server only.",
                    returncode=2)
    return loaded


@pytest.fixture
def reader(settings):
    def braced(value: str) -> str:
        return "{" + value.replace("}", "}}") + "}"
    try:
        conn = pyodbc.connect(
            f"DRIVER={{{ODBC_DRIVER}}};SERVER={settings.sql_host},{settings.sql_port};DATABASE=master;"
            f"UID={braced(settings.sql_user)};PWD={braced(settings.sql_password)};Encrypt=yes;"
            f"TrustServerCertificate={'yes' if settings.sql_trust_certificate else 'no'};APP=Atlas/tests;",
            timeout=10, autocommit=True)
    except pyodbc.Error as error:
        pytest.skip(f"SQL Server not reachable as atlas_reader: {error.args[-1]}")
    yield conn
    conn.close()


def scalar(conn, sql: str):
    return conn.cursor().execute(sql).fetchone()[0]


def run_all(conn, sql: str) -> None:
    """Run a batch and step through EVERY result set. pyodbc raises an error from a
    later statement only when nextset() reaches it: `USE SalesDB; CREATE TABLE ...`
    "succeeds" at the USE unless we keep going (the same trap as the collector's
    run_query). fetchall() only where a statement returned rows, so pyodbc's own
    "No results" error can't stand in for the server's refusal."""
    cursor = conn.cursor()
    cursor.execute(sql)
    while True:
        if cursor.description is not None:
            cursor.fetchall()
        if not cursor.nextset():
            break


# The server's refusal, whatever the wording: "permission was denied", "do not have
# permission", "does not have permission", "CREATE TABLE permission denied". Any OTHER
# error (a typo, a missing object or parameter) fails the test instead of passing it.
REFUSED = "(?i)permission"


# ---------------------------------------------------------------------------
# What it CAN do
# ---------------------------------------------------------------------------
def test_it_holds_only_the_narrow_server_permission(reader):
    assert scalar(reader, "SELECT HAS_PERMS_BY_NAME(NULL, NULL, 'VIEW SERVER PERFORMANCE STATE')") == 1
    assert scalar(reader, "SELECT HAS_PERMS_BY_NAME(NULL, NULL, 'VIEW SERVER SECURITY STATE')") == 0
    assert scalar(reader, "SELECT HAS_PERMS_BY_NAME(NULL, NULL, 'VIEW SERVER STATE')") == 0
    assert scalar(reader, "SELECT IS_SRVROLEMEMBER('sysadmin')") == 0


@pytest.mark.parametrize("sql", [
    "SELECT COUNT(*) FROM sys.dm_exec_sessions",
    "SELECT COUNT(*) FROM sys.dm_exec_requests",
    "SELECT COUNT(*) FROM sys.dm_os_wait_stats",
    "SELECT COUNT(*) FROM sys.dm_os_waiting_tasks",
    "SELECT COUNT(*) FROM sys.dm_tran_active_transactions",
    "SELECT COUNT(*) FROM sys.dm_db_missing_index_details",
    "SELECT COUNT(*) FROM sys.dm_io_virtual_file_stats(NULL, NULL)",
    "SELECT COUNT(*) FROM sys.dm_exec_query_stats",
])
def test_it_reads_the_performance_dmvs(reader, sql):
    assert scalar(reader, sql) >= 0


def test_it_sees_other_sessions_and_their_statements(reader):
    # Blocking is diagnosed from other sessions' current statements: it must see more than itself.
    assert scalar(reader, "SELECT COUNT(*) FROM sys.dm_exec_sessions WHERE is_user_process = 0") > 0


@pytest.mark.parametrize("database", ["SalesDB", "ReportingDB"])
def test_it_reads_query_store(reader, database):
    assert scalar(reader, f"SELECT COUNT(*) FROM [{database}].sys.query_store_query") >= 0
    assert scalar(reader, f"SELECT COUNT(*) FROM [{database}].sys.query_store_plan WHERE is_forced_plan IN (0, 1)") >= 0


def test_view_definition_shows_structure_tables_indexes_procedures(reader):
    # Without VIEW DEFINITION these return 0: metadata visibility hides what it can't touch.
    assert scalar(reader, "SELECT COUNT(*) FROM SalesDB.sys.tables WHERE name = 'orders'") == 1
    assert scalar(reader, """SELECT COUNT(*) FROM SalesDB.sys.indexes
                             WHERE object_id = OBJECT_ID('SalesDB.dbo.orders') AND index_id > 0""") >= 1
    assert scalar(reader, "SELECT COUNT(*) FROM SalesDB.sys.indexes WHERE is_disabled IN (0, 1)") > 0
    assert scalar(reader, "SELECT COUNT(*) FROM SalesDB.sys.procedures WHERE name = 'usp_report_sales'") == 1
    assert scalar(reader, "SELECT COUNT(*) FROM ReportingDB.sys.tables WHERE name = 'daily_sales'") == 1


@pytest.mark.parametrize("sql", [
    "SELECT TOP 0 * FROM SalesDB.ops.etl_runs",
    "SELECT TOP 0 * FROM ReportingDB.ops.refresh_runs",
    "SELECT TOP 0 * FROM DBA.dbo.CommandLog",
    "SELECT TOP 0 * FROM DBA.dbo.restore_test_runs",
    "SELECT TOP 0 * FROM msdb.dbo.sysjobs",
    "SELECT TOP 0 * FROM msdb.dbo.sysjobhistory",
    "SELECT TOP 0 * FROM msdb.dbo.syscategories",
    "SELECT TOP 0 * FROM msdb.dbo.backupset",
    "SELECT TOP 0 * FROM msdb.dbo.backupmediafamily",
    "SELECT msdb.dbo.agent_datetime(20261201, 140000)",
])
def test_it_reads_the_operations_tables(reader, sql):
    reader.cursor().execute(sql).fetchall()


def test_it_reads_the_extended_events_files(reader):
    rows = reader.cursor().execute(
        f"SELECT COUNT(*) FROM sys.fn_xe_file_target_read_file(N'{LOCAL_XE_FILES}', NULL, NULL, NULL)").fetchone()
    assert rows[0] >= 0


# ---------------------------------------------------------------------------
# What it can NOT do
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("statement", [
    "SELECT TOP 1 * FROM SalesDB.dbo.orders",
    "SELECT TOP 1 * FROM SalesDB.dbo.order_items",
    "SELECT TOP 1 * FROM SalesDB.dbo.customers",
    "SELECT TOP 1 * FROM SalesDB.dbo.payments",
    "SELECT TOP 1 * FROM SalesDB.dbo.products",
    "SELECT TOP 1 * FROM SalesDB.dbo.inventory",
    "SELECT TOP 1 * FROM SalesDB.dbo.carts",
    "SELECT TOP 1 * FROM SalesDB.vendor.supplier_prices",
    "SELECT TOP 1 * FROM ReportingDB.rpt.daily_sales",
    "SELECT COUNT(*) FROM SalesDB.dbo.orders",
])
def test_it_cannot_read_business_rows(reader, statement):
    with pytest.raises(pyodbc.Error, match=REFUSED):
        run_all(reader, statement)


def test_it_cannot_read_rows_through_statistics(reader):
    # A histogram holds real values; DBCC SHOW_STATISTICS needs SELECT on the table.
    # PK_orders: a statistics object that certainly exists (the primary key's).
    with pytest.raises(pyodbc.Error, match=REFUSED):
        run_all(reader, "USE SalesDB; DBCC SHOW_STATISTICS ('dbo.orders', PK_orders) WITH HISTOGRAM;")


@pytest.mark.parametrize("statement", [
    "INSERT INTO SalesDB.ops.etl_runs (status) VALUES ('running')",
    "UPDATE DBA.dbo.CommandLog SET ErrorNumber = 0 WHERE 1 = 0",
    "DELETE FROM msdb.dbo.sysjobhistory WHERE 1 = 0",
    "EXEC SalesDB.dbo.usp_report_sales @start_date = '2026-01-01', @end_date = '2026-01-02'",
    "EXEC SalesDB.vendor.usp_merge_supplier_prices @min_rows = 2147483647",   # the required parameter: only permission can refuse it
    "EXEC ReportingDB.rpt.usp_refresh_sales",
    "EXEC msdb.dbo.sp_start_job N'ShopLite - Backup SalesDB LOG'",
    "SELECT TOP 0 * FROM msdb.dbo.sysjobsteps",
    "USE SalesDB; CREATE TABLE dbo.atlas_was_here (id int)",
])
def test_it_cannot_write_execute_or_control_agent(reader, statement):
    with pytest.raises(pyodbc.Error, match=REFUSED):
        run_all(reader, statement)


def test_it_cannot_kill_sessions(reader):
    with pytest.raises(pyodbc.Error, match=REFUSED):
        run_all(reader, "KILL 1")


def test_it_cannot_change_server_settings(reader):
    with pytest.raises(pyodbc.Error, match=REFUSED):
        run_all(reader, "EXEC sp_configure 'show advanced options', 1; RECONFIGURE;")
