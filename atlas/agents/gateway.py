"""How the investigator reaches the tools: list them, call one, get (text, is_error).

  McpGateway        the real path: starts Atlas's MCP server (atlas/mcp/server.py)
                    as a subprocess over stdio and keeps ONE session open for the
                    investigation, so the tools run (and are audited) in the server,
                    exactly as Claude Desktop or the Phase 7 team would use them.
  InProcessGateway  calls the registry directly (the same call_tool_sync the
                    server uses): for tests, no subprocess.

The investigator code is synchronous (simple to follow); the MCP client is
async, so McpGateway runs it in an anyio blocking portal (a background event
loop the sync code can call into).
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Protocol

REPO_ROOT = Path(__file__).resolve().parents[2]


class ToolGateway(Protocol):
    def definitions(self) -> list[dict]: ...           # [{"name", "description", "input_schema"}]
    def call(self, name: str, arguments: dict) -> tuple[str, bool]: ...
    def close(self) -> None: ...


class InProcessGateway:
    def __init__(self, settings, ctx=None, audit=None):
        from atlas.mcp.server import Audit
        from atlas.mcp.tools import ToolContext
        self.settings = settings
        self.ctx = ctx or ToolContext(settings)
        self.audit = audit or Audit()

    def definitions(self) -> list[dict]:
        from atlas.mcp.tools import offered_tools
        return [{"name": t.name, "description": t.description, "input_schema": t.parameters}
                for t in offered_tools(self.settings)]

    def call(self, name: str, arguments: dict) -> tuple[str, bool]:
        from atlas.mcp.server import call_tool_sync
        return call_tool_sync(self.ctx, self.audit, name, arguments)

    def close(self) -> None:
        if self.ctx.sql:
            self.ctx.sql.close()


class McpGateway:
    """The MCP server as a subprocess, one session for the whole investigation."""

    def __init__(self, extra_env: dict | None = None):
        from anyio.from_thread import start_blocking_portal
        from mcp import Client, StdioServerParameters
        params = StdioServerParameters(command=sys.executable, args=["-m", "atlas.mcp.server"],
                                       cwd=str(REPO_ROOT), env=extra_env or {})
        # The child doesn't inherit our environment (MCP's stdio rule): it reads the
        # layered settings (the root .env) itself, from its working directory.
        self._portal_cm = start_blocking_portal()
        self._portal = self._portal_cm.__enter__()
        self._client_cm = self._portal.wrap_async_context_manager(Client(params))
        self._client = self._client_cm.__enter__()

    def definitions(self) -> list[dict]:
        listed = self._portal.call(self._client.list_tools)
        return [{"name": t.name, "description": t.description or "", "input_schema": t.input_schema}
                for t in listed.tools]

    def call(self, name: str, arguments: dict) -> tuple[str, bool]:
        result = self._portal.call(self._client.call_tool, name, arguments)
        text = "\n".join(getattr(block, "text", "") for block in result.content)
        return text, bool(result.is_error)

    def close(self) -> None:
        try:
            self._client_cm.__exit__(None, None, None)
        finally:
            self._portal_cm.__exit__(None, None, None)
