# atlas

The Atlas system itself: given a symptom or an alert, it gathers evidence with **read-only** tools,
reasons about it, and writes a diagnosis with a recommended fix that a person may apply. Every step is
stored.

- **Phase 6** built one **Database Investigator** (still here: `atlas investigate --single`, the Phase 9
  baseline).
- **Phase 7** made it a **team** (commander, database, operations, data-feed and telemetry specialists,
  auditor, scribe; the default) and **hosted** it in Azure: `api/` receives alerts and serves a read API;
  a scheduled job drains the queue (`setup/azure-hosting.md`).
- **Phase 8** added the **dashboard** (`dashboard/`, Next.js on Vercel: `dashboard/README.md`), the
  **Assistant** (`agents/assistant.py`, answers about stored work with citations), decisions, and
  "Investigate now" (`setup/vercel-dashboard.md`).

```
atlas investigate --symptom "checkout is slow since 14:20"
   │
   ├─ the investigator (agents/investigator.py) ── Claude Sonnet 5.5 on Foundry (Entra sign-in, no key)
   │      │ asks for tools                           agents/model.py
   │      ▼
   │  Atlas's MCP server (mcp/server.py, a subprocess over stdio, audited)
   │      ├─ SQL Server as atlas_reader: live state, Query Store, schema facts, jobs, backups, runs, XE
   │      ├─ Log Analytics (production only, 31 days), KQL with allow-listed tables
   │      ├─ the vendor's Postgres as shoplite_reader: freshness, the data contract
   │      └─ knowledge/ only: the runbook and the contracts
   │
   ├─ every model turn and tool call ─▶ the Atlas store (Neon Postgres, branch dev locally)
   └─ the report ─▶ atlas/reports/<id>.md
```

Hosted (Phase 7), the same agents and tools, woken by alerts:

```
Azure Monitor alert ─secure webhook─▶ api/app.py (atlas-api) ─dedup, queue─▶ Neon `production`
                                                                                  │
every 15 min, weekdays 13:00–22:45 UTC: api/worker.py --drain (atlas-worker job) ◀┘
      └─ the team (agents/team.py), tools in process (same checks, same audit) ─▶ report in the store
```

## Safety, in four lines

- **Read-only, twice over:** the logins can't write (`sql/001_atlas_reader_login.sql`, `shoplite_reader`),
  and the tools only run fixed queries (SQL) or checked single-table queries (KQL). No tool changes anything.
- **knowledge/ only:** Atlas never reads `incidents/`, the ground truth, or anything else in the repo
  (real-path check, no symlinks).
- **Bounded:** per incident at most $2.00, 80 tool calls, 600,000 tokens for the team (the single
  investigator: $1.00, 40, 300,000), all settings, enforced before each model call; time windows and
  row counts capped per tool; the auditor can't be skipped (unapproved means **unreviewed**).
- **A person decides:** the diagnosis recommends a fix, with its risk and how to verify it; Atlas never applies it.

## Layout

| Path | What |
|---|---|
| `__main__.py`, `cli.py` | The command line: `investigate` (team by default, `--single`), `show`, `list` |
| `common/settings.py` | All `ATLAS_*` settings (layered: root `.env` locally) |
| `common/store/` | The Atlas store: `migrations/` (tables), `migrate.py`, `store.py`, `cost.py` (prices, the $ cap) |
| `mcp/tools/` | The 26 tools, one module per group: `sqlserver_live`, `sqlserver_history`, `sqlserver_schema`, `operations`, `kql` (Log Analytics), `vendor`, `knowledge`, `memory` (past incidents) |
| `mcp/server.py` | The one MCP server (stdio), with the call audit in `.audit/` |
| `agents/model.py` | The model client (Claude on Foundry), behind a small interface |
| `agents/gateway.py` | How the investigator reaches the tools (the MCP server; in-process for tests) |
| `agents/engine.py` | The shared loop: an agent = prompt + tool subset + budget share; the ledger, call numbers, recording |
| `agents/investigator.py` | The single investigator on that loop (`--single`) |
| `agents/team.py` | The team: commander, specialists, auditor, scribe; memory written from approved diagnoses |
| `agents/prompts/` | The system prompts, one per agent (versioned; method only, no heuristics) |
| `agents/*.schema.json` | What a diagnosis, findings, a review and the prose must contain (versioned) |
| `agents/report.py` | The Markdown report |
| `api/alerts.py`, `api/queue.py` | Reading an alert and deciding (queue, attach, duplicate, resolved, ignored); the queue in the store |
| `api/app.py`, `api/auth.py` | atlas-api: the webhook (Entra token, or a token locally), the read API, `/health` |
| `api/worker.py` | atlas-worker: `--drain` (the job) or a polling loop (local) |
| `Dockerfile`, `Dockerfile.dockerignore` | One image for both (built by `.github/workflows/atlas-image.yml`) |
| `sql/001_atlas_reader_login.sql` | The `atlas_reader` SQL login |
| `setup/foundry.md`, `setup/neon-store.md` | Setting up the model and the store (portal steps) |
| `setup/azure-hosting.md` | Hosting it in Azure: cost checklist, network, registry, identities, app, job, teardown |
| `tests/` | Unit tests (no network, no database) and `@integration` tests (local Docker, Neon dev, Foundry opt-in) |

## Setup (local)

1. **Packages:** the root `.venv` (`.venv/bin/pip install -r requirements-dev.txt`, root README). The
   Docker image installs only `requirements.txt` (this folder).
2. **The SQL login** on local Docker: the command in `sql/001_atlas_reader_login.sql`'s header, with
   `ATLAS_READER_PASSWORD` in the root `.env`.
3. **The store:** `setup/neon-store.md` (the `dev` branch, its **direct** host; `migrate`).
4. **The model:** `setup/foundry.md` (deploy, your role, the one-cent check).
5. **No KQL locally:** Log Analytics (production's data) stays off, so local investigations use the
   SQL Server, operations, vendor and knowledge tools. (ADX was removed on 2026-12-12.)

Every setting is in the root `.env.example`, section "Atlas (Phase 6)" (with the Phase 7 service settings).

## Running it

From the repo root (`alias atlas=".venv/bin/python -m atlas"` saves typing):

```bash
atlas investigate --symptom "checkout is slow since 14:20" --minutes 60
atlas investigate --symptom "..." --since 2026-12-04T14:00:00Z --until 2026-12-04T15:00:00Z
atlas investigate --alert alert.json          # an Azure Monitor alert, common alert schema
atlas investigate ... --max-cost 0.30         # a tighter budget for one run (also --max-tool-calls, --max-tokens)
atlas investigate ... --routine              # the routine-check budget ($0.50, 30 calls, 2 specialist questions)
atlas show 12                                 # a stored investigation's report (saved to atlas/reports/12.md)
atlas list                                    # recent investigations: status, cost, root cause
```

`investigate` prints the verdict, the calls, tokens and cost, and the report's path. Exit codes: **0**
completed (diagnosed and, for the team, approved by the auditor), **1** unreviewed or incomplete (the
report says what was found and why), **2** configuration problem or failure. `--single` runs the
Phase 6 investigator instead of the team.

**The report**: the diagnosis first (root cause, confidence, the recommended fix with its risk, how to
verify it, open questions), then the **evidence**, each finding next to the tool call that showed it
(with an excerpt of the raw result), then the run (model, prompt version, budget used) and every step.

**Without the diagnostic notes** (Phase 9 compares both): `ATLAS_KNOWLEDGE_EXCLUDE=runbooks/diagnostic-notes.md`.

## The service locally (Phase 7)

To try atlas-api and the worker against the `dev` branch before Azure (packages from
`requirements.txt`; `ATLAS_WEBHOOK_TOKEN` and `ATLAS_READ_TOKEN` set in the root `.env`):

```bash
.venv/bin/uvicorn --factory atlas.api.app:create_app --port 8001     # 8000 is ShopLite's API locally
curl -s localhost:8001/health
curl -s -X POST localhost:8001/alerts -H "X-Atlas-Webhook-Token: $ATLAS_WEBHOOK_TOKEN" \
     -H "Content-Type: application/json" --data @alert.json                  # {"action":"queued",...}
.venv/bin/python -m atlas.api.worker --drain                          # investigates it (costs a team budget)
curl -s -H "Authorization: Bearer $ATLAS_READ_TOKEN" localhost:8001/investigations
```

Locally the webhook checks the shared token (`ATLAS_WEBHOOK_AUTH=token`, the local default); hosted it
checks the action group's Entra token. In Azure: `setup/azure-hosting.md`.

## The tools by hand: Claude Desktop or Claude Code

The MCP server works with any MCP client, handy for trying a tool by hand (it reads the same root
`.env`; local Docker must be running for the SQL tools). Use absolute paths:

**Claude Desktop** (Settings → Developer → Edit Config, `claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "atlas": {
      "command": "/ABSOLUTE/PATH/TO/REPO/.venv/bin/python",
      "args": ["-m", "atlas.mcp.server"],
      "env": { "PYTHONPATH": "/ABSOLUTE/PATH/TO/REPO" }
    }
  }
}
```

**Claude Code:** `claude mcp add atlas --env PYTHONPATH=/ABSOLUTE/PATH/TO/REPO -- /ABSOLUTE/PATH/TO/REPO/.venv/bin/python -m atlas.mcp.server`
(check `claude mcp add --help` for your version's flags).

Every call is audited in `atlas/.audit/mcp-YYYY-MM-DD.jsonl` (tool, arguments, outcome, duration;
not the output).

## Tests

```bash
.venv/bin/python -m pytest atlas/tests -m "not integration" -q     # unit: no network, no database
.venv/bin/python -m pytest atlas/tests -m integration -v           # local Docker, vendor-pg, MCP over stdio
```

Opt-in extras: `ATLAS_STORE_INTEGRATION=1` (+ `ATLAS_STORE_DEV_HOST_HINT`) for the Neon dev round-trip
and the queue (`test_queue_neon.py`),
`ATLAS_FOUNDRY_INTEGRATION=1` for the one-cent model call.
