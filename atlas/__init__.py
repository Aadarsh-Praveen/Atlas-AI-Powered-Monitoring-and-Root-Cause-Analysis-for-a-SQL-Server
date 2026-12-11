"""Atlas: AI-powered monitoring and root-cause analysis for ShopLite's SQL Server.

Run from the repo root (so `atlas` is importable as a package):

    atlas/.venv/bin/python -m atlas ...

Layout (docs/00-project-overview.md):
    common/   settings and the Atlas store
    mcp/      the read-only tools and the MCP server (Phase 6 B2-B3)
    agents/   the model client and the investigator (Phase 6 B4)
    sql/      SQL Server scripts (the atlas_reader login)

Atlas is read-only (CLAUDE.md rule 16), and its knowledge is limited to
knowledge/: nothing in this package reads incidents/ or the ground truth.
"""
