/*
    atlas/sql/001_atlas_reader_login.sql
    The atlas_reader login: what Atlas's SQL Server tools (atlas/mcp/) connect
    as. Atlas is READ-ONLY (CLAUDE.md rule 16): this login can read SQL
    Server's health information, Query Store, the operational tables, and the
    STRUCTURE of the databases (tables, indexes, procedures), and nothing else.
    No business rows, no writes, no Agent control, no KILL.

    Run as the SQL admin, passing the password as a sqlcmd variable (never
    stored in this file; the same value goes into the root .env as
    ATLAS_READER_PASSWORD):

      Local:  docker exec -i -e AP="$ATLAS_READER_PASSWORD" shoplite-sql sh -c
                '/opt/mssql-tools18/bin/sqlcmd -S localhost -U sa -P "$MSSQL_SA_PASSWORD" -C -I -b
                 -v ATLAS_READER_PASSWORD="$AP"' < atlas/sql/001_atlas_reader_login.sql
      VM:     Phase 6 C3 (password asked for with Read-Host, like the other logins)

    Safe to re-run: the login is created if missing, otherwise its password is
    reset (also how to rotate it); users and grants are created only if
    missing. Needs Phase 4's databases and tables (DBA, ReportingDB, ops.*).

    The same as shoplite_monitor (server/collector/sql/001_monitor_login.sql),
    plus VIEW DEFINITION on SalesDB and ReportingDB. What each grant is for:
      Server      VIEW SERVER PERFORMANCE STATE
                                     sessions, requests, blocking, waits,
                                     transactions, missing-index DMVs, cached
                                     plans, file I/O; reading the Extended
                                     Events files (deadlock graphs, blocked
                                     process reports)
      SalesDB     VIEW DATABASE STATE   Query Store (queries, plans, forced
                                        plans, runtime stats), space used
                  VIEW DEFINITION       metadata visibility: see tables,
                                        indexes (disabled or not), statistics,
                                        procedure definitions. Without it, SQL
                                        Server hides every object the login has
                                        no permission on, and the index and
                                        schema tools would come back empty.
                                        It shows structure, never rows.
                  SELECT ops.etl_runs   ETL outcomes
      ReportingDB VIEW DATABASE STATE, VIEW DEFINITION (same reasons)
                  SELECT ops.refresh_runs
      DBA         VIEW DATABASE STATE
                  SELECT dbo.CommandLog, dbo.restore_test_runs
      msdb        SELECT on the job and backup history tables, EXECUTE on
                  dbo.agent_datetime

    Why a separate login and not shoplite_monitor: a different consumer with a
    different job (an AI investigator, not a collector), audited separately in
    the sessions it opens (program name "Atlas/..."), and revocable on its own.
*/

USE master;
GO
IF NOT EXISTS (SELECT 1 FROM sys.server_principals WHERE name = N'atlas_reader')
BEGIN
    CREATE LOGIN atlas_reader WITH
        PASSWORD = N'$(ATLAS_READER_PASSWORD)',
        DEFAULT_DATABASE = master,
        CHECK_POLICY = ON,          -- SQL Server's password complexity rules
        CHECK_EXPIRATION = OFF;     -- a service's password mustn't expire unannounced
END
ELSE
BEGIN
    ALTER LOGIN atlas_reader WITH
        PASSWORD = N'$(ATLAS_READER_PASSWORD)',
        DEFAULT_DATABASE = master,
        CHECK_POLICY = ON,
        CHECK_EXPIRATION = OFF;
    ALTER LOGIN atlas_reader ENABLE;
END;
GO

-- Server-wide: the performance DMVs. Shows other sessions' current statements
-- (that's how blocking is diagnosed), but grants no access to any table's data.
-- The narrower 2022 permission, as for shoplite_monitor: not VIEW SERVER STATE,
-- which would add the security DMVs.
GRANT VIEW SERVER PERFORMANCE STATE TO atlas_reader;
GO
IF EXISTS (SELECT 1 FROM sys.server_permissions AS p
           JOIN sys.server_principals AS l ON l.principal_id = p.grantee_principal_id
           WHERE l.name = N'atlas_reader' AND p.permission_name = N'VIEW SERVER STATE')
    REVOKE VIEW SERVER STATE FROM atlas_reader;
GO

-- ---------------------------------------------------------------------------
-- SalesDB
-- ---------------------------------------------------------------------------
USE SalesDB;
GO
IF NOT EXISTS (SELECT 1 FROM sys.database_principals WHERE name = N'atlas_reader')
    CREATE USER atlas_reader FOR LOGIN atlas_reader;
GO
GRANT VIEW DATABASE STATE TO atlas_reader;
GRANT VIEW DEFINITION TO atlas_reader;
GRANT SELECT ON OBJECT::ops.etl_runs TO atlas_reader;
GO

-- ---------------------------------------------------------------------------
-- ReportingDB
-- ---------------------------------------------------------------------------
USE ReportingDB;
GO
IF NOT EXISTS (SELECT 1 FROM sys.database_principals WHERE name = N'atlas_reader')
    CREATE USER atlas_reader FOR LOGIN atlas_reader;
GO
GRANT VIEW DATABASE STATE TO atlas_reader;
GRANT VIEW DEFINITION TO atlas_reader;
GRANT SELECT ON OBJECT::ops.refresh_runs TO atlas_reader;
GO

-- ---------------------------------------------------------------------------
-- DBA
-- ---------------------------------------------------------------------------
USE DBA;
GO
IF NOT EXISTS (SELECT 1 FROM sys.database_principals WHERE name = N'atlas_reader')
    CREATE USER atlas_reader FOR LOGIN atlas_reader;
GO
GRANT VIEW DATABASE STATE TO atlas_reader;
GRANT SELECT ON OBJECT::dbo.CommandLog        TO atlas_reader;
GRANT SELECT ON OBJECT::dbo.restore_test_runs TO atlas_reader;
GO

-- ---------------------------------------------------------------------------
-- msdb: job and backup history only (not SQLAgentReaderRole, which would
-- also let it see job step commands through the Agent procedures). The
-- failing step's name and message are in sysjobhistory.
-- ---------------------------------------------------------------------------
USE msdb;
GO
IF NOT EXISTS (SELECT 1 FROM sys.database_principals WHERE name = N'atlas_reader')
    CREATE USER atlas_reader FOR LOGIN atlas_reader;
GO
GRANT VIEW DATABASE STATE TO atlas_reader;
GRANT SELECT ON OBJECT::dbo.sysjobs           TO atlas_reader;
GRANT SELECT ON OBJECT::dbo.sysjobhistory     TO atlas_reader;
GRANT SELECT ON OBJECT::dbo.syscategories     TO atlas_reader;
GRANT SELECT ON OBJECT::dbo.backupset         TO atlas_reader;
GRANT SELECT ON OBJECT::dbo.backupmediafamily TO atlas_reader;
GRANT EXECUTE ON OBJECT::dbo.agent_datetime   TO atlas_reader;
GO

/*
    What atlas_reader can NOT do, because it was never granted (and
    atlas/tests/test_reader_login.py proves each):
      - Read any business rows: dbo.orders, order_items, customers, payments,
        products, inventory, carts, vendor.supplier_prices, ReportingDB's
        rpt tables. (It can see that they exist, their columns and indexes.)
      - Insert, update, or delete anything; create, alter, or drop anything;
        execute any business or ETL procedure.
      - Start, stop, or change SQL Agent jobs; read job step commands.
      - KILL sessions, change server settings, see the security DMVs.
*/
