"""Every Atlas tool, registered by importing its module.

    from atlas.mcp.tools import REGISTRY, ToolContext
    REGISTRY["blocking_chains"].call(ToolContext(settings), {})

Modules (= groups): sqlserver_live, sqlserver_history, sqlserver_schema,
operations (B2); kql (group log_analytics), vendor, knowledge (B3); memory (Phase 7).
"""

from .base import REGISTRY, Tool, ToolContext, ToolError, to_json  # noqa: F401
from .base import offered_tools  # noqa: F401
from . import sqlserver_live, sqlserver_history, sqlserver_schema, operations  # noqa: F401,E402  (registers the tools)
from . import kql, vendor, knowledge, memory  # noqa: F401,E402

# Every SQL query of every module, for the static FROM/JOIN allow-list test.
SQL_QUERIES = {f"{module.__name__.rsplit('.', 1)[-1]}.{name}": text
               for module in (sqlserver_live, sqlserver_history, sqlserver_schema, operations)
               for name, text in module.QUERIES.items()}
