# knowledge

Runbooks and reference documents that ground the Atlas agents' answers, found by plain-text search
(Atlas's `knowledge_search` tool; no index service). Written for people first: plain language, exact
names, paths, and ports.

| Document | Written in | What it covers |
|---|---|---|
| [runbooks/shoplite-production.md](runbooks/shoplite-production.md) | Phase 2 | How production runs: components, ports, logins, start/stop, health, logs, the "site is down" checklist, routine tasks |
| [runbooks/diagnostic-notes.md](runbooks/diagnostic-notes.md) | Phase 6 | Generic SQL Server and data-feed diagnosis: reading waits, blocking, deadlocks, plan changes vs forced plans, scans vs seeks, log reuse waits, jobs, feed freshness, burstable CPU. Rules of thumb to test, not conclusions. Atlas can be run without it (`ATLAS_KNOWLEDGE_EXCLUDE`) |
