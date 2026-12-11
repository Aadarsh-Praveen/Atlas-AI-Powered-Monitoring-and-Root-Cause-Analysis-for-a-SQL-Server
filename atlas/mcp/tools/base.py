"""What every Atlas tool shares: the registry, input checks, and the evidence format.

A tool is a plain Python function registered with @tool(...). The registry is
the ONE definition of each tool: the MCP server (B3) exposes it, the
investigator (B4) hands its JSON schema to the model. A tool:
  - takes a ToolContext and keyword arguments that already passed its JSON schema;
  - runs only FIXED queries written in this package: there is no "run any
    SQL" or "run any KQL" tool, so the model can't send its own statements;
  - returns EVIDENCE, not conclusions: rows with units in their names
    (_ms, _seconds, _mb, _pct) and times in UTC (ISO 8601, ending in Z).

Read-only twice over: the login can't write (atlas/sql/001_atlas_reader_login.sql),
and no query here does. tests/test_tools_unit.py checks every query's FROM and
JOIN targets against an allow-list, so a business table can't sneak in.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Callable

import jsonschema

# Databases a SQL Server tool may be pointed at. Operations tools read DBA,
# msdb and the ops tables themselves; the model never chooses those.
INVESTIGATED_DATABASES = ("SalesDB", "ReportingDB")

DEFAULT_WINDOW = timedelta(hours=1)
MAX_WINDOW = timedelta(days=7)          # a wider window is refused: narrow down first
DEFAULT_ROWS = 20
MAX_ROWS = 200
MAX_TEXT = 4000                         # any single text value (SQL text, messages) in a result


class ToolError(Exception):
    """A refused or failed call, said plainly. The investigator records it as a
    step: a refusal is evidence too (e.g. "Log Analytics is off locally")."""


@dataclass
class Tool:
    name: str
    group: str                          # module: sqlserver_live, sqlserver_history, ... (B3 can split by it)
    description: str                    # for the model: what it returns and when to use it
    parameters: dict                    # JSON schema of the arguments
    function: Callable[..., dict]
    enabled_when: Callable[[Any], bool] | None = None    # settings -> offered at all? (None: always)

    def enabled(self, settings) -> bool:
        """Whether to OFFER the tool (e.g. Log Analytics is off locally). A tool that's
        not offered isn't in the model's tool list, so it can't waste a call on it."""
        return self.enabled_when is None or bool(self.enabled_when(settings))

    def call(self, ctx: "ToolContext", arguments: dict | None) -> dict:
        arguments = arguments or {}
        try:
            jsonschema.validate(arguments, self.parameters)
        except jsonschema.ValidationError as error:
            raise ToolError(f"{self.name}: invalid arguments: {error.message}") from None
        return self.function(ctx, **arguments)


REGISTRY: dict[str, Tool] = {}


def offered_tools(settings) -> list[Tool]:
    """The tools to offer for these settings, in registry order."""
    return [t for t in REGISTRY.values() if t.enabled(settings)]


def tool(name: str, group: str, description: str, properties: dict | None = None,
         required: list[str] | None = None, enabled_when: Callable[[Any], bool] | None = None) -> Callable:
    """Register a tool. properties: JSON schema properties of its arguments.
    enabled_when: settings -> bool, for tools that depend on configuration."""
    schema = {"type": "object", "properties": properties or {}, "required": required or [],
              "additionalProperties": False}

    def register(function: Callable) -> Callable:
        if name in REGISTRY:
            raise ValueError(f"two tools named {name}")
        REGISTRY[name] = Tool(name, group, description.strip(), schema, function, enabled_when)
        return function
    return register


@dataclass
class ToolContext:
    """What a tool may use. Built once per investigation (or per MCP server)."""
    settings: Any                       # atlas.common.settings.Settings
    sql: Any = None                     # atlas.mcp.tools.sql.SqlServer, created on first use
    cache: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Common argument schemas (so every tool words them the same way)
# ---------------------------------------------------------------------------
DATABASE = {"type": "string", "enum": list(INVESTIGATED_DATABASES),
            "description": "The database to look at."}
SINCE = {"type": "string", "description": "Start of the time window, ISO 8601 UTC (e.g. 2026-12-01T14:20:00Z). "
                                          "Default: 1 hour before `until`."}
UNTIL = {"type": "string", "description": "End of the time window, ISO 8601 UTC. Default: now."}
TOP = {"type": "integer", "minimum": 1, "maximum": MAX_ROWS,
       "description": f"How many rows at most (default {DEFAULT_ROWS})."}


def parse_window(since: str | None, until: str | None, now: datetime | None = None,
                 default: timedelta = DEFAULT_WINDOW, maximum: timedelta = MAX_WINDOW) -> tuple[datetime, datetime]:
    """(since, until) as aware UTC datetimes. Refuses reversed or too-wide windows."""
    now = now or datetime.now(timezone.utc)
    end = _parse_time(until, "until") if until else now
    start = _parse_time(since, "since") if since else end - default
    if start >= end:
        raise ToolError(f"the window is empty or reversed: since {iso(start)} is not before until {iso(end)}")
    if end - start > maximum:
        raise ToolError(f"the window is {end - start}, more than the {maximum} allowed: narrow it down")
    return start, end


def _parse_time(text: str, name: str) -> datetime:
    try:
        value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise ToolError(f"{name}: '{text}' is not an ISO 8601 time (e.g. 2026-12-01T14:20:00Z)") from None
    if value.tzinfo is None:
        raise ToolError(f"{name}: '{text}' has no time zone; give UTC with a Z")
    return value.astimezone(timezone.utc)


def iso(value: datetime) -> str:
    """UTC, seconds precision, ending in Z."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def plain(value: Any, max_text: int = MAX_TEXT) -> Any:
    """A JSON-friendly copy: datetimes in UTC ISO, Decimals as numbers, long text cut."""
    if isinstance(value, datetime):
        return iso(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, bytes):
        return "0x" + value.hex().upper()
    if isinstance(value, str) and len(value) > max_text:
        return value[:max_text] + f" ... [{len(value) - max_text} more characters]"
    if isinstance(value, dict):
        return {k: plain(v, max_text) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v, max_text) for v in value]
    return value


def evidence(tool_name: str, rows: list[dict], *, source: str, window: tuple[datetime, datetime] | None = None,
             limit: int | None = None, notes: list[str] | None = None, max_text: int = MAX_TEXT, **extra) -> dict:
    """The shape every tool returns. `truncated` says rows were cut at `limit`."""
    truncated = limit is not None and len(rows) > limit
    rows = rows[:limit] if limit is not None else rows
    result = {"tool": tool_name, "as_of": iso(datetime.now(timezone.utc)), "source": source}
    if window:
        result["window"] = {"since": iso(window[0]), "until": iso(window[1])}
    result.update({k: plain(v, max_text) for k, v in extra.items()})
    result.update({"row_count": len(rows), "truncated": truncated, "rows": plain(rows, max_text)})
    if notes:
        result["notes"] = notes
    return result


def to_json(result: dict) -> str:
    """How a result is handed to the model and stored: compact, stable key order."""
    return json.dumps(result, ensure_ascii=False, sort_keys=False, separators=(",", ":"))
