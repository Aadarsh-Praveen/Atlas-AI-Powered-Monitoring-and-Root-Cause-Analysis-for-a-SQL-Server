"""Atlas's ONE read-only MCP server: every tool in the registry, over stdio.

    atlas/.venv/bin/python -m atlas.mcp.server            (from the repo root)

Used by the investigator (B4) through an MCP client, and by you from Claude
Desktop or Claude Code for manual testing (atlas/README.md shows the config).

Built on the low-level Server of the `mcp` package (2.x), which takes each
tool's EXPLICIT JSON schema: the registry's own (atlas/mcp/tools/base.py). The
protocol advertises schemas but doesn't enforce them, so every call goes
through Tool.call(), which validates first. A refused or failed call is
returned as an error RESULT (is_error=True) the model can read and react to,
never as a protocol error.

Audit: every call appends one JSON line to atlas/.audit/mcp-YYYY-MM-DD.jsonl
(git-ignored; ATLAS_AUDIT_DIR overrides): time, tool, arguments, duration,
outcome, rows and output size. Not the output itself: the investigation's
store keeps that (truncated).

Tools are offered according to the settings (offered_tools): e.g. Log
Analytics isn't listed locally. Grouped by module, so splitting into one
server per group later is a filter on Tool.group.
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import anyio
from mcp.server import Server
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool as McpTool

from atlas.common.settings import load_settings
from atlas.mcp.tools import REGISTRY, ToolContext, ToolError, offered_tools, to_json

ATLAS_DIR = Path(__file__).resolve().parent.parent
SERVER_NAME = "atlas"


class Audit:
    """One JSON line per call. Never raises: auditing mustn't break an investigation."""

    def __init__(self, directory: Path | None = None):
        self.directory = Path(directory or os.environ.get("ATLAS_AUDIT_DIR") or ATLAS_DIR / ".audit")

    def record(self, entry: dict) -> None:
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            with open(self.directory / f"mcp-{day}.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, default=str) + "\n")
        except OSError as error:
            print(f"atlas mcp: audit not written: {error}", file=sys.stderr)


def call_tool_sync(ctx: ToolContext, audit: Audit, name: str, arguments: dict | None) -> tuple[str, bool]:
    """Run one tool: (text for the model, is_error). Shared by the server and the tests."""
    started = time.monotonic()
    entry = {"time": datetime.now(timezone.utc).isoformat(timespec="seconds"), "tool": name,
             "arguments": arguments or {}}
    tool = REGISTRY.get(name)
    try:
        if tool is None or not tool.enabled(ctx.settings):
            raise ToolError(f"no tool named {name!r} is offered here")
        result = tool.call(ctx, arguments or {})
        text, is_error = to_json(result), False
        entry.update(outcome="ok", rows=result.get("row_count"), truncated=result.get("truncated"))
    except ToolError as error:
        text, is_error = f"REFUSED: {error}", True
        entry.update(outcome="refused", error=str(error))
    except Exception as error:                                  # a bug or an outage: still an answer, never a crash
        text, is_error = f"FAILED: {type(error).__name__}: {error}", True
        entry.update(outcome="failed", error=f"{type(error).__name__}: {error}")
    entry.update(duration_ms=round((time.monotonic() - started) * 1000), output_chars=len(text))
    audit.record(entry)
    return text, is_error


def build_server(settings=None, audit: Audit | None = None, ctx: ToolContext | None = None) -> Server:
    settings = settings or load_settings()
    ctx = ctx or ToolContext(settings)
    audit = audit or Audit()
    one_at_a_time = None                    # created on first call, inside the event loop

    async def list_tools(request_ctx, params) -> ListToolsResult:
        return ListToolsResult(tools=[
            McpTool(name=t.name, description=t.description, input_schema=t.parameters)
            for t in offered_tools(settings)])

    async def call_tool(request_ctx, params) -> CallToolResult:
        # Tools are blocking (database and HTTP calls): run them off the event loop,
        # one at a time (limiter) so one connection per source is enough.
        nonlocal one_at_a_time
        one_at_a_time = one_at_a_time or anyio.CapacityLimiter(1)
        text, is_error = await anyio.to_thread.run_sync(
            call_tool_sync, ctx, audit, params.name, params.arguments, limiter=one_at_a_time)
        return CallToolResult(content=[TextContent(type="text", text=text)], is_error=is_error)

    return Server(SERVER_NAME, on_list_tools=list_tools, on_call_tool=call_tool)


async def _main() -> None:
    from mcp.server.stdio import stdio_server
    server = build_server()
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


if __name__ == "__main__":
    anyio.run(_main)
