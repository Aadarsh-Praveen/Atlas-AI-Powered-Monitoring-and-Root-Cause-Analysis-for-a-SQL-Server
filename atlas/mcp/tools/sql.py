"""SQL Server, as atlas_reader: the one way the SQL tools reach the server.

Every query:
  - runs on a connection opened as atlas_reader (never anyone else), named
    "Atlas/<version>" so Atlas's own sessions are easy to tell apart in the
    very DMVs it reads (and excluded from what it reports);
  - with READ UNCOMMITTED (never waits behind a writer, never blocks one;
    DMVs ignore it anyway), LOCK_TIMEOUT 5 seconds, and a 30-second query
    timeout: an investigation must never add load or wait on the incident
    it's investigating;
  - as ONE statement that returns rows, with a database switch (USE) in its
    own execute() first: the trap where pyodbc only raises a later
    statement's error on nextset() can't happen (same rule as the
    collector's run_query).

Times: SQL Server's own clock times (msdb, ops.*, DMVs) are server-local.
The VM and the container run in UTC, but the offset is read once and applied
anyway, so a server in another time zone would still give correct UTC.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pyodbc

from .base import INVESTIGATED_DATABASES, ToolError

ODBC_DRIVER = "ODBC Driver 18 for SQL Server"
APP_NAME = "Atlas/0.1"
QUERY_TIMEOUT_SECONDS = 30
CONNECT_TIMEOUT_SECONDS = 10

SESSION_SETUP = """
SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED;
SET LOCK_TIMEOUT 5000;
SET NOCOUNT ON;
"""

SERVER_CLOCK = """
SELECT DATEDIFF(MINUTE, SYSUTCDATETIME(), SYSDATETIME()) AS utc_offset_minutes;
"""

# Databases a query may switch into: the investigated ones, plus those the
# operations tools read (never chosen by the model: fixed in the tool's code).
ALLOWED_USE = set(INVESTIGATED_DATABASES) | {"master", "msdb", "DBA"}


class SqlServer:
    def __init__(self, settings):
        settings.require_sql()
        self.settings = settings
        self._conn = None
        self._offset = None

    # ---- connection ----
    def _connect(self):
        s = self.settings

        def braced(value: str) -> str:
            return "{" + value.replace("}", "}}") + "}"
        try:
            conn = pyodbc.connect(
                f"DRIVER={{{ODBC_DRIVER}}};SERVER={s.sql_host},{s.sql_port};DATABASE=master;"
                f"UID={braced(s.sql_user)};PWD={braced(s.sql_password)};Encrypt=yes;"
                f"TrustServerCertificate={'yes' if s.sql_trust_certificate else 'no'};APP={APP_NAME};",
                timeout=CONNECT_TIMEOUT_SECONDS, autocommit=True)
        except pyodbc.Error as error:
            raise ToolError(f"SQL Server unreachable as atlas_reader at {s.sql_host},{s.sql_port}: "
                            f"{error.args[-1]}") from None
        conn.timeout = QUERY_TIMEOUT_SECONDS
        conn.cursor().execute(SESSION_SETUP)
        return conn

    @property
    def conn(self):
        if self._conn is None:
            self._conn = self._connect()
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    # ---- queries ----
    def rows(self, sql: str, *params, database: str | None = None) -> list[dict]:
        """One query's rows as dicts (column name -> value)."""
        cursor = self.conn.cursor()
        # Always switch, master by default: a USE from the previous tool call
        # stays on the connection, and a server-level query must not inherit it.
        database = database or "master"
        try:
            if database not in ALLOWED_USE:
                raise ToolError(f"database {database!r} isn't one Atlas reads")
            cursor.execute(f"USE [{database}];")
            cursor.execute(sql, *params)
            while cursor.description is None:          # a row count or SET result: skip to the rows
                if not cursor.nextset():
                    raise ToolError("the query returned no result set")
            columns = [c[0] for c in cursor.description]
            return [dict(zip(columns, row)) for row in cursor.fetchall()]
        except pyodbc.Error as error:
            message = str(error.args[-1]) if error.args else str(error)
            if "timeout" in message.lower() or "HYT00" in message:
                raise ToolError(f"the query took longer than {QUERY_TIMEOUT_SECONDS} s and was stopped") from None
            raise ToolError(f"SQL Server refused or failed the query: {message}") from None
        finally:
            cursor.close()

    # ---- time ----
    @property
    def utc_offset(self) -> timedelta:
        if self._offset is None:
            self._offset = timedelta(minutes=self.rows(SERVER_CLOCK)[0]["utc_offset_minutes"])
        return self._offset

    def to_server(self, value: datetime) -> datetime:
        """A UTC time as the server's local, naive datetime (for msdb and ops.* filters)."""
        return (value.astimezone(timezone.utc) + self.utc_offset).replace(tzinfo=None)

    def from_server(self, value: datetime | None) -> datetime | None:
        """A server-local naive datetime as aware UTC."""
        if value is None:
            return None
        return (value - self.utc_offset).replace(tzinfo=timezone.utc)

    def utc_fields(self, rows: list[dict], *names: str) -> list[dict]:
        """Convert the named server-local columns of every row to UTC, in place."""
        for row in rows:
            for name in names:
                if isinstance(row.get(name), datetime):
                    row[name] = self.from_server(row[name])
        return rows


def server(ctx) -> SqlServer:
    """The context's SQL Server connection, opened on first use."""
    if ctx.sql is None:
        ctx.sql = SqlServer(ctx.settings)
    return ctx.sql
