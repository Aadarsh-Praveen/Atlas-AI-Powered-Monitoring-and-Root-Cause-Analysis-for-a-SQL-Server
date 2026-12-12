# Atlas: AI-Powered Monitoring and Root-Cause Analysis for a SQL Server

## Summary

Atlas is a team of AI agents built on Microsoft Foundry that watches a production SQL Server around
the clock. When something goes wrong, Atlas investigates on its own, records every debugging step,
explains the root cause with evidence, and recommends how to fix it. **Atlas never changes the
server.** A human reviews the diagnosis, applies the fix manually, and Atlas verifies that it worked.

The monitored system is **ShopLite**, a small hardware store that behaves like a real company's
production system: a storefront real browsers click through, an API, a SQL Server database under
continuous simulated traffic, nightly jobs, backups, and a dependency on an outside vendor database.

## Goals

- Build a realistic production environment worth monitoring.
- Explore Microsoft Foundry deeply: agents, workflows, tools (MCP), knowledge, memory, model routing,
  evaluations, tracing, and guardrails.
- Have Atlas detect, investigate, and explain real incidents with evidence.
- Keep a human in control of every change.
- Measure Atlas honestly: diagnosis accuracy, time to diagnosis, false alarms, and cost per incident.
- Stay within a budget of about $300 in Azure.

## Non-goals

- Automatic fixes (Atlas recommends only).
- Monitoring more than one server.
- Fine-tuning models.
- A forecasting phase (Grafana forecast panels, CPU-credit and traffic forecasts, a proactive capacity
  agent): dropped 2026-12-10. The only forecasting is Phase 7's `capacity_forecast` tool (log used % and
  data size, in ADX), which the telemetry specialist uses during an investigation.

---

## Architecture

```
                         ┌──────────────── Users ────────────────┐
                         │ Real browsers (Playwright shoppers,   │
                         │ friends, you) + Locust background load │
                         └───────────────┬───────────────────────┘
                                         │ HTTPS
       Vercel                            ▼
  ┌──────────────────┐        ┌──────────────────────┐
  │ ShopLite         │──────▶ │ Azure VM prod-sql-01 │  Windows Server 2022, B2as_v2
  │ storefront       │ HTTPS  │  Caddy (HTTPS)       │
  └──────────────────┘        │  ShopLite API        │  FastAPI, Windows service
                              │  SQL Server 2022 Dev │  SalesDB, ReportingDB, Agent jobs
                              └──────┬──────────▲────┘
                    telemetry        │          │ nightly ETL
                                     ▼          │
                    ┌────────────────────┐   ┌──┴──────────────────┐
                    │ Azure Monitor      │   │ Vendor Postgres     │
                    │ Log Analytics,     │   │ (free Neon/Supabase)│
                    │ App Insights,alerts│   └─────────────────────┘
                    └─────────┬──────────┘
                              │ alert webhook
                              ▼
  ┌──────────────────────────────────────────────────────────────────────┐
  │ Atlas                                                                │
  │  atlas-api + atlas-worker (Container Apps) ── Atlas store (Neon)     │
  │  Agents (our own loop, Claude on Foundry): Commander, Database /     │
  │    Operations / Data-feed / Telemetry specialists, Auditor, Scribe   │
  │  Read-only MCP server: SQL, KQL (Log Analytics, ADX), Postgres       │
  └──────────────────────────────────┬───────────────────────────────────┘
                                     │
       Vercel                        ▼
  ┌───────────────────────────────────────────────┐
  │ Atlas dashboard: incidents, diagnosis,        │
  │ investigation trail, recommendations, human   │
  │ decisions, chat assistant (text)              │
  └───────────────────────────────────────────────┘
```

### Components

**ShopLite (the monitored system)**
- **Storefront:** Next.js on Vercel. Catalog, search, product pages, cart, checkout, order history,
  admin reports. The browser calls the API directly, so every click is real traffic.
- **API:** Python FastAPI running as a Windows service on the VM, behind Caddy for HTTPS.
- **SQL Server 2022 Developer edition** on the same VM:
  - **SalesDB:** customers, products, inventory, carts, orders, payments, plus a `vendor` schema whose
    supplier prices and stock come from the vendor database through the ETL (since Phase 4; the
    Phase 1 seed only put placeholders there).
  - **ReportingDB:** daily sales aggregates rebuilt from SalesDB, for Grafana reports. The
    storefront's admin reports keep querying SalesDB directly (realistic contention).
  - **DBA:** Ola Hallengren's maintenance procedures and their `CommandLog`, plus restore test results.
  - SQL Agent jobs, all inside the VM's weekday business hours: backups to Blob Storage (full,
    differential, log every 15 minutes), a weekly restore test, index and statistics maintenance,
    `DBCC CHECKDB`, the ETL, and the ReportingDB refreshes.
  - Query Store and an Extended Events session (deadlocks, blocking, long queries, errors).
- **Vendor database:** an outside supplier network's Postgres (Neon free tier) holding supplier
  catalog, prices, and stock. It changes every day on its own; ShopLite reads it with a read-only
  login and a written data contract, and loads it into SalesDB each weekday afternoon (the business-
  hours "nightly" ETL).
- **Traffic:** Playwright shopper personas in real browsers (scheduled in GitHub Actions) plus
  Locust background load, following a daily curve with a Friday flash sale.

**Monitoring pipeline** (built in Phase 5)
- **A collector service** on the VM (not a SQL Agent job, so it keeps reporting when SQL Server is
  down) with its own read-only login: SQL Server internals every minute (waits, sessions, blocking,
  counters, Extended Events), database and file state every 5 minutes, Query Store every 15, plus job
  runs, backups, restore tests, the ETL, ReportingDB refreshes, maintenance, the vendor's freshness, and a
  heartbeat. Sent to **Log Analytics** (31 days; signed in with the VM's managed identity) and to an
  **ADX free cluster** (12 months), with the same table names in both.
- **Azure Monitor Agent:** performance counters and Windows event logs, including SQL Server's entries
  in the Application log (the agent can't read the UTF-16 ERRORLOG file).
- **Application Insights for the API** (OpenTelemetry): requests, SQL calls as dependencies, exceptions,
  sampled, tagged with the synthetic-source header. (Browser telemetry and deployment markers: later.)
- **Azure Monitor alert rules**: simple, symptom-based thresholds that email the owner, suppressed
  outside business hours except two always-on rules; the webhook to the Atlas API is added in Phase 7.
- **Grafana Cloud** dashboards (as code) over Log Analytics, and over ADX through Log Analytics'
  `adx()` cross-service queries (one free data source; Grafana's ADX plugin is Enterprise-only).
- **An incident injector** that causes realistic problems on purpose and reverts them, recording a
  hidden ground truth in its own storage account; Atlas's knowledge is limited to `knowledge/` and it
  never sees the injector or its answers.

**Atlas**
- **Agents.** Phase 6: **our own Python loop** calls the model (Claude Sonnet 5.5 on Foundry, Anthropic's
  Messages API, behind a small model interface) and runs the tools on our side. **Phase 7 keeps our
  own loop** (decided 2026-12-10; Microsoft Agent Framework not adopted: no concrete gain worth the
  dependency).
  **As built in Phase 6** (`atlas/README.md`): the Database Investigator as a command line on the Mac
  (`atlas investigate | show | list`); 26 read-only tools in one MCP server; budgets per investigation
  (40 tool calls, 300,000 tokens, $1.00); every step stored in Neon; a Markdown report per
  investigation; prompt `investigator-1.2` (method only; 1.3 since Phase 9: "no fault" reporting) and diagnosis schema 1.1. It stays as the
  single-agent baseline (`atlas investigate --single`, Phase 9).
  **The team (Phase 7)**, one budget per incident:
  - *Commander:* reads the incident, forms hypotheses, asks specialists, proposes the diagnosis.
  - *Database specialist:* sessions, blocking, waits, Query Store and plans, indexes, files and log.
  - *Operations specialist:* jobs, backups and the log chain, restore tests, maintenance, ETL and refresh runs.
  - *Data-feed specialist:* vendor freshness, the data contract, ETL failures caused upstream.
  - *Telemetry specialist:* API requests and dependencies, Log Analytics and ADX history, a short capacity forecast
    (`capacity_forecast`: log used % and data size; Atlas's only forecasting).
  - *Auditor:* challenges the proposed diagnosis before it's accepted (may send it back once).
  - *Scribe:* writes the report's prose and a dashboard summary.
  Specialists return findings, not verdicts. Later: the *Assistant* (dashboard chat, Phase 8) and,
  optionally, a scheduled-checks auditor (backups, restores, logins, configuration).
  **As built in Phase 7** (`atlas/README.md`, `atlas/setup/azure-hosting.md`): the team on a shared loop
  (`agents/engine.py`), one budget per incident ($2.00, 80 tool calls, 600,000 tokens); an unapproved
  diagnosis is stored as *unreviewed*; incident memory per environment; 28 tools. Hosted in
  `rg-atlas` (North Central US): `ca-atlas-api` and the job `job-atlas-worker` in a Container Apps
  environment inside the VM's VNet (subnet `snet-atlas`, the only source allowed to reach SQL Server
  on 1433, read-only), images in ACR Basic, built by GitHub Actions.
  **As built in Phase 8** (`atlas/dashboard/README.md`, `atlas/setup/vercel-dashboard.md`): the dashboard on
  Vercel (Next.js 16, Node 24), Entra sign-in with an allow-list of object IDs, all atlas-api calls from
  its server (read and write tokens); decisions recorded with who and when, never changing a status; the
  Assistant in atlas-api (stored work, `knowledge/`, memory; cited; $0.10 and 90 s per answer); "Investigate
  now" capped at 5 per day.
- **One read-only MCP server** (local, stdio), its tools grouped by module (SQL Server, Log Analytics,
  ADX, vendor Postgres, knowledge) so it can be split into separate servers later.
- **Atlas store:** **Neon Postgres** (free tier, its own project `atlas-store`; branch `dev` for local
  runs, `production` for production), holding incidents, investigation steps, recommendations, human
  decisions, and chat history. Kept off the monitored server on purpose.
- **Atlas service (Phase 7):** on Azure Container Apps, **`atlas-api`** (receives alert webhooks,
  deduplicates and queues them, read API for the dashboard; a Container App) and **`atlas-worker`** (a
  scheduled Container Apps Job, every 15 minutes in the VM's business hours, that drains the queue one
  investigation at a time; the queue is the Atlas store). Images in Azure Container Registry (Basic).
  The dashboard polls the read API.
- **Knowledge:** plain-text search over `knowledge/` (no embeddings or search service unless search
  quality becomes the bottleneck).
- **Atlas dashboard:** Next.js on Vercel with Entra ID sign-in and a chat widget.

---

## Key decisions

| # | Decision | Why |
|---|---|---|
| 1 | One VM runs SQL Server and the ShopLite API | Fits the budget; common in small companies; app and database contention becomes something to diagnose |
| 2 | SQL Server 2022 **Developer** edition on Windows | Full features with no SQL license cost; Windows gives richer server telemetry |
| 3 | Storefront and dashboard on **Vercel** free tier | No hosting cost; realistic separation of frontend and backend |
| 4 | Build and test locally in Docker (on a Mac) before using Azure; Azure starts in Phase 2, Foundry in Phase 6 | One focus per phase, and no cloud cost while code is unfinished |
| 5 | Atlas is **read-only**, enforced three ways | Database permissions, tool design that only allows reads, and Foundry guardrails |
| 6 | Statistics detect, agents investigate | Alert rules and KQL anomaly detection decide when something is wrong; agents explain why |
| 7 | Atlas data lives off the monitored server | If the server fails, the dashboard and incident history stay available |
| 8 | Human-in-the-loop for every incident | Atlas recommends; the human decides, fixes, and confirms |
| 9 | Chat requests steer live investigations | Requests join the plan at the next step and are attributed to the person who asked |
| 10 | Incidents are injected on purpose | Every scenario has a known root cause, which makes evaluation trustworthy |

### Incident lifecycle

**Detected → Investigating → Awaiting review → Acknowledged → Fix planned → Fixed by human →
Verifying → Resolved** (or **Reopened**)

---

## Tech stack

| Area | Choice |
|---|---|
| Database | SQL Server 2022 Developer (Windows), Postgres for the vendor database |
| Backends | Python 3.12, FastAPI, SQLAlchemy, pyodbc |
| Frontends | Next.js (JavaScript), hosted on Vercel |
| Traffic | Playwright (Python), Locust, GitHub Actions schedules |
| Infrastructure | Bicep, Azure CLI, Azure Developer CLI |
| Monitoring | Azure Monitor Agent, Log Analytics, Application Insights, KQL |
| AI | Microsoft Foundry (Claude via the Messages API), our own agent loop, MCP, plain-text knowledge search |
| Atlas data | Neon Postgres (free tier; project `atlas-store`, branches `dev` and `production`) |
| CI/CD | GitHub Actions |

## Repository layout

```
atlas/                      repo root
├── CLAUDE.md               rules for Claude Code
├── docs/                   overview, phase files, build log
├── infra/                  Bicep templates
├── shoplite/
│   ├── db/                 schema and seed data
│   ├── api/                FastAPI backend
│   ├── web/                Next.js storefront
│   └── traffic/            Playwright personas, Locust
├── server/                 SQL Agent jobs, Extended Events, collector, vendor ETL, backups, ReportingDB
├── observability/          table schema, Azure setup guides, alert definitions, ADX, Grafana dashboards
├── incidents/              the incident injector (an answer key: never given to Atlas)
│   └── eval/               the evaluation (Phase 9): catalog, runner, scorer, report; python -m incidents.eval
├── atlas/
│   ├── mcp/                read-only MCP servers
│   ├── agents/             agent definitions and workflows
│   ├── api/                Atlas API
│   └── dashboard/          Atlas dashboard (Next.js)
├── knowledge/              runbooks and documents for grounding
├── tools/                  small helper scripts
└── .github/workflows/      CI/CD and scheduled traffic
```

---

## Roadmap (about 18 weeks)

Each phase has its own file in `docs/`. A phase starts only when the previous one meets its
"Done when" checklist.

| Phase | Weeks | Focus |
|---|---|---|
| 0 | 1 | Setup: tools, GitHub repo, local SQL Server and Postgres in Docker (no Azure) |
| 1 | 2–4 | ShopLite built locally: database, API, storefront |
| 2 | 5 | Production on Azure: budget alerts first, then VM, SQL Server configuration, API deployment, Vercel |
| 3 | 6 | Traffic: Playwright personas and Locust |
| 4 | 7 | Operations: vendor Postgres and ETL, ReportingDB, Agent jobs, backups, Extended Events |
| 5 | 8–9 | Monitoring: Azure Monitor, collector, Application Insights, alerts, incident injector |
| 6 | 10–11 | First Atlas slice: Foundry project and models, read-only MCP tools, Atlas store, Database Investigator |
| 7 | 12–13 | Full agent team: Commander, investigators, Auditor, Scribe, knowledge, memory |
| 8 | 14–15 | Atlas dashboard: incidents, diagnosis, trail, recommendations, human decisions, chat Assistant (built in parallel with Phase 7's hosting) |
| 9 | 16–17 | Evaluation: every incident scenario, the team vs `--single`, with and without the diagnostic notes, no-incident controls, scored against the answer keys |
| 10 | 18 | Hardening and demo: cost tuning, docs, write-up, demo video |

**Roadmap changes, 2026-12-10:** the forecasting phase is dropped (Phase 7 decision 21); investigation
steering, tasks and voice are dropped (see "Future ideas"); evaluation is Phase 9.
**Evaluation, 2026-12-10:** it lives in `incidents/eval/` (with the answer keys, never given to Atlas),
not in a top-level `evals/`; Atlas never imports it (Phase 9 decision 1). Procedure: `incidents/eval/README.md`.

## Future ideas (not planned)

- **Steering a live investigation:** a chat request ("also check whether the ETL was running") queued
  to the commander's inbox, run as its next step, recorded as the requester's.
- **Tasks:** follow-up work items created from a diagnosis and tracked to done.
- **Voice output and voice agents:** the Assistant speaking back, spoken conversations (e.g. Voice Live).
  (Built: **voice input for chat**, Phase 8 decision 9: the browser's speech recognition dictates the
  question into the chat box; you review it and press Ask, so the Assistant still receives text only.)
- **Forecasting:** Grafana forecast panels, CPU-credit and traffic forecasts, a proactive capacity agent.

## Budget (about four months)

| Item | Estimate |
|---|---|
| VM on a schedule, plus disk | ~$130 |
| Log Analytics and alert rules | ~$35 |
| Foundry model tokens | ~$90 |
| Storage, Key Vault, misc | ~$10 |
| Atlas hosting (Phase 7): ACR Basic, the environment's static IP and load balancer, job runs | ~$27/month if left running (2026-12-11); **on demand** (sessions, game days, the demo), so ~$5/month (ACR) plus the days it's up |
| Buffer | ~$35 (the voice line it replaces, 2026-12-10) |
| **Total** | **~$300** |

Vercel, the Neon free tier (the vendor and the Atlas store), Container Apps free grant, and GitHub
Actions are expected to cost nothing. Confirm current prices and free-tier
limits before each phase.

## Main risks

- **Cost overrun:** budget alerts, token caps, VM schedule, evaluating on samples.
- **Wrong diagnoses:** evidence required for every root cause, confidence levels, human corrections.
- **Preview features changing:** keep agent logic in our own code; isolate Foundry APIs.
- **Security mistakes:** SQL port never public; read-only guarantees tested.
- **Scope creep:** finish each phase's checklist before starting the next.
