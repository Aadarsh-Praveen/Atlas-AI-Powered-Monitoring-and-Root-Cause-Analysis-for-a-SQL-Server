"""SQL Server structure facts: databases, indexes (disabled or not, and how they're used),
missing-index suggestions, files and the transaction log.

Metadata only: atlas_reader sees the structure through VIEW DEFINITION and the
usage DMVs through VIEW DATABASE STATE, never a row of business data. Row
COUNTS (sys.dm_db_partition_stats) are sizes, not contents.
"""

from __future__ import annotations

from .base import DATABASE, DEFAULT_ROWS, TOP, evidence, tool
from .sql import server

TABLE = {"type": "string", "pattern": r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?$", "maxLength": 128,
         "description": "A table, as name or schema.name (e.g. orders or dbo.orders). Omit for every table."}

# Every database: state, recovery model, why the log can't be reused yet, last backups.
# sys.databases is visible to every login; backupset through atlas_reader's SELECT.
DATABASE_STATE = """
SELECT d.name, d.state_desc, d.recovery_model_desc, d.log_reuse_wait_desc, d.is_query_store_on,
       d.compatibility_level, d.is_read_only,
       (SELECT MAX(b.backup_finish_date) FROM msdb.dbo.backupset AS b
        WHERE b.database_name = d.name AND b.type = 'D' AND b.is_copy_only = 0) AS last_full_backup,
       (SELECT MAX(b.backup_finish_date) FROM msdb.dbo.backupset AS b
        WHERE b.database_name = d.name AND b.type = 'I' AND b.is_copy_only = 0) AS last_diff_backup,
       (SELECT MAX(b.backup_finish_date) FROM msdb.dbo.backupset AS b
        WHERE b.database_name = d.name AND b.type = 'L' AND b.is_copy_only = 0) AS last_log_backup
FROM sys.databases AS d
ORDER BY d.name;
"""

# Run inside the database. Parameters: the table filter three times (NULL = all).
INDEX_LIST = """
SELECT TOP (?)
       OBJECT_SCHEMA_NAME(i.object_id) + N'.' + OBJECT_NAME(i.object_id) AS table_name,
       i.index_id, i.name AS index_name, i.type_desc, i.is_unique, i.is_primary_key,
       i.is_disabled, i.has_filter, i.filter_definition, i.fill_factor,
       (SELECT STRING_AGG(c.name + CASE WHEN ic.is_descending_key = 1 THEN N' DESC' ELSE N'' END, N', ')
               WITHIN GROUP (ORDER BY ic.key_ordinal)
        FROM sys.index_columns AS ic JOIN sys.columns AS c ON c.object_id = ic.object_id AND c.column_id = ic.column_id
        WHERE ic.object_id = i.object_id AND ic.index_id = i.index_id AND ic.key_ordinal > 0) AS key_columns,
       (SELECT STRING_AGG(c.name, N', ')
        FROM sys.index_columns AS ic JOIN sys.columns AS c ON c.object_id = ic.object_id AND c.column_id = ic.column_id
        WHERE ic.object_id = i.object_id AND ic.index_id = i.index_id AND ic.is_included_column = 1) AS included_columns,
       ps.row_count, ps.used_page_count * 8 / 1024.0 AS used_mb,
       us.user_seeks, us.user_scans, us.user_lookups, us.user_updates,
       us.last_user_seek, us.last_user_scan, us.last_user_update,
       STATS_DATE(i.object_id, i.index_id) AS statistics_updated
FROM sys.indexes AS i
JOIN sys.objects AS o ON o.object_id = i.object_id AND o.type = 'U' AND o.is_ms_shipped = 0
OUTER APPLY (SELECT SUM(p.row_count) AS row_count, SUM(p.used_page_count) AS used_page_count
             FROM sys.dm_db_partition_stats AS p
             WHERE p.object_id = i.object_id AND p.index_id = i.index_id) AS ps
LEFT JOIN sys.dm_db_index_usage_stats AS us
       ON us.database_id = DB_ID() AND us.object_id = i.object_id AND us.index_id = i.index_id
WHERE i.index_id > 0
  AND (? IS NULL OR o.name = ? OR OBJECT_SCHEMA_NAME(o.object_id) + N'.' + o.name = ?)
ORDER BY table_name, i.index_id;
"""

# Server-wide DMVs, filtered to one database. Parameter: the database name.
MISSING_INDEXES = """
SELECT TOP (?)
       d.statement AS table_name, d.equality_columns, d.inequality_columns, d.included_columns,
       s.user_seeks, s.user_scans, s.last_user_seek,
       s.avg_total_user_cost, s.avg_user_impact AS avg_user_impact_pct,
       CAST(s.avg_total_user_cost * s.avg_user_impact * (s.user_seeks + s.user_scans) AS DECIMAL(18, 1))
           AS improvement_measure
FROM sys.dm_db_missing_index_details AS d
JOIN sys.dm_db_missing_index_groups AS g ON g.index_handle = d.index_handle
JOIN sys.dm_db_missing_index_group_stats AS s ON s.group_handle = g.index_group_handle
WHERE d.database_id = DB_ID(?)
ORDER BY improvement_measure DESC;
"""

# Run inside the database.
DATABASE_FILES = """
SELECT f.file_id, f.name AS file_name, f.type_desc, f.physical_name,
       CAST(f.size AS BIGINT) * 8 / 1024.0                                       AS size_mb,
       CAST(FILEPROPERTY(f.name, 'SpaceUsed') AS BIGINT) * 8 / 1024.0            AS used_mb,
       CASE f.max_size WHEN -1 THEN NULL ELSE CAST(f.max_size AS BIGINT) * 8 / 1024.0 END AS max_size_mb,
       CASE WHEN f.is_percent_growth = 1 THEN CONCAT(f.growth, N'%')
            ELSE CONCAT(CAST(f.growth AS BIGINT) * 8 / 1024, N' MB') END         AS growth
FROM sys.database_files AS f
ORDER BY f.file_id;
"""

# Run inside the database: log usage now, and the number of virtual log files
# (thousands of VLFs = slow recovery and log backups, from many small growths).
LOG_STATE = """
SELECT l.total_log_size_in_bytes / 1048576.0 AS log_size_mb, l.used_log_space_in_percent AS log_used_pct,
       l.log_space_in_bytes_since_last_backup / 1048576.0 AS log_since_last_backup_mb,
       (SELECT COUNT(*) FROM sys.dm_db_log_info(DB_ID())) AS virtual_log_files,
       d.recovery_model_desc, d.log_reuse_wait_desc
FROM sys.dm_db_log_space_usage AS l
JOIN sys.databases AS d ON d.database_id = DB_ID();
"""


@tool("database_state", "sqlserver_schema", """
Every database: online or not, recovery model (FULL / SIMPLE), log_reuse_wait_desc (why the log
can't be reused yet: LOG_BACKUP = waiting for a log backup, ACTIVE_TRANSACTION = an open
transaction holds it), Query Store on, compatibility level, and the last full, differential, and
log backup times (UTC).""")
def database_state(ctx) -> dict:
    sql = server(ctx)
    rows = sql.utc_fields(sql.rows(DATABASE_STATE), "last_full_backup", "last_diff_backup", "last_log_backup")
    return evidence("database_state", rows, source="sys.databases, msdb.dbo.backupset")


@tool("index_list", "sqlserver_schema", """
The indexes of a database (or one table): type, unique/primary key, is_disabled (a DISABLED index
is never used by any query), key and included columns, rows and size (MB),
how it's been used since SQL Server started (seeks, scans, lookups, updates, last use, UTC), and
when its statistics were last updated.""",
      {"database": DATABASE, "table": TABLE, "top": TOP}, required=["database"])
def index_list(ctx, database: str, table: str | None = None, top: int = 100) -> dict:
    sql = server(ctx)
    rows = sql.utc_fields(sql.rows(INDEX_LIST, top + 1, table, table, table, database=database),
                          "last_user_seek", "last_user_scan", "last_user_update", "statistics_updated")
    return evidence("index_list", rows, source=f"{database} sys.indexes, sys.dm_db_index_usage_stats", limit=top,
                    database=database, table=table)


@tool("missing_index_suggestions", "sqlserver_schema", """
SQL Server's own missing-index suggestions for a database since it started: the table, equality,
inequality and included columns, how often a query wanted it (seeks, scans), the estimated
improvement (%) and a combined measure (highest first). SQL Server's estimates, not verified
recommendations.""",
      {"database": DATABASE, "top": TOP}, required=["database"])
def missing_index_suggestions(ctx, database: str, top: int = DEFAULT_ROWS) -> dict:
    sql = server(ctx)
    rows = sql.utc_fields(sql.rows(MISSING_INDEXES, top + 1, database), "last_user_seek")
    return evidence("missing_index_suggestions", rows, source="sys.dm_db_missing_index_*", limit=top,
                    database=database)


@tool("database_files_and_log", "sqlserver_schema", """
A database's files (size, used, maximum and growth, MB) and its transaction log now: size, percent
used, MB written since the last log backup, number of virtual log files, recovery model, and
log_reuse_wait_desc (why the log can't be reused yet, e.g. LOG_BACKUP: waiting for a log backup;
ACTIVE_TRANSACTION: an open transaction still needs it).""",
      {"database": DATABASE}, required=["database"])
def database_files_and_log(ctx, database: str) -> dict:
    sql = server(ctx)
    files = sql.rows(DATABASE_FILES, database=database)
    log = sql.rows(LOG_STATE, database=database)
    return evidence("database_files_and_log", files, source=f"{database} sys.database_files, sys.dm_db_log_*",
                    database=database, log=log[0] if log else None)


QUERIES = {"DATABASE_STATE": DATABASE_STATE, "INDEX_LIST": INDEX_LIST, "MISSING_INDEXES": MISSING_INDEXES,
           "DATABASE_FILES": DATABASE_FILES, "LOG_STATE": LOG_STATE}
