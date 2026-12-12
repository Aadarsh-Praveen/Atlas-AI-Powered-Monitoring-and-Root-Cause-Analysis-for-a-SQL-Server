# observability/alerts

> **Parked 2026-12-12:** only the action group `ag-shoplite-email` and the processing rule (disabled)
> exist; no alert rules are created. Atlas investigations are started manually (CLI/dashboard) for game
> days and evaluation. The "Created" column shows the plan if alerts are resumed.

The alert rules for ShopLite, one file each, with everything needed to create them by hand in the
Azure portal: the KQL query, threshold, how often it runs, how far back it looks, severity, and how it
behaves outside business hours. The rules themselves live in Azure; these files are their versioned
definitions. When a rule changes in Azure, change its file here in the same sitting.

**Detection is simple and independent of Atlas** (Phase 5 decision): these rules fire even if Atlas is
down. Azure Monitor sends the emails; Atlas will explain alerts (Phase 7), never decide whether to send them.

## Create them in this order

1. [`action-group.md`](action-group.md): `ag-shoplite-email`, and test it.
2. [`business-hours-suppression.md`](business-hours-suppression.md): the alert processing rule.
3. Every rule below. The log search rules need data in their tables (`observability/azure-setup.md`
   first); the two `api-` rules need API 1.2.0 (B4) sending to Application Insights.
4. One end-to-end test: [Testing the alert path end to end](#testing-the-alert-path-end-to-end-phase-5-part-c3-step-4), below.

## The rules

| File | Rule name | Signal | Every | Sev | Outside business hours | Created |
|---|---|---|---|---|---|---|
| [sql-blocking](sql-blocking.md) | `shoplite-sql-blocking` | `SqlBlocking_CL` | 5 min | 2 | suppressed | not yet |
| [sql-deadlocks](sql-deadlocks.md) | `shoplite-sql-deadlocks` | `SqlXEvents_CL` | 15 min | 2 | suppressed | not yet |
| [sql-log-backup-age](sql-log-backup-age.md) | `shoplite-sql-log-backup-age` | `SqlDatabases_CL` | 15 min | 2 | suppressed | not yet |
| [sql-full-backup-missing](sql-full-backup-missing.md) | `shoplite-sql-full-backup-missing` | `SqlDatabases_CL` | 1 h | 2 | suppressed | not yet |
| [sql-job-failed](sql-job-failed.md) | `shoplite-sql-job-failed` | `SqlAgentJobRuns_CL` | 15 min | 2 | suppressed | not yet |
| [sql-restore-test-failed](sql-restore-test-failed.md) | `shoplite-sql-restore-test-failed` | `DbaRestoreTests_CL` | 15 min | 2 | suppressed | not yet |
| [sql-restore-test-missed](sql-restore-test-missed.md) | `shoplite-sql-restore-test-missed` | `DbaRestoreTests_CL` | 1 h | 2 | suppressed | not yet |
| [sql-log-full](sql-log-full.md) | `shoplite-sql-log-full` | `SqlDatabases_CL` | 15 min | 2 | suppressed | not yet |
| [ops-etl-failed](ops-etl-failed.md) | `shoplite-ops-etl-failed` | `OpsEtlRuns_CL` | 15 min | 2 | suppressed | not yet |
| [ops-vendor-feed-stale](ops-vendor-feed-stale.md) | `shoplite-ops-vendor-feed-stale` | `VendorFeed_CL` | 15 min | 3 | suppressed | not yet |
| [ops-refresh-failed](ops-refresh-failed.md) | `shoplite-ops-refresh-failed` | `OpsRefreshRuns_CL` | 15 min | 3 | suppressed | not yet |
| [vm-cpu-credits](vm-cpu-credits.md) | `shoplite-vm-cpu-credits` | VM metric | 5 min | 2 | suppressed | not yet |
| [vm-data-disk](vm-data-disk.md) | `shoplite-vm-data-disk` | `Perf` (agent) | 15 min | 2 | suppressed | not yet |
| [api-error-rate](api-error-rate.md) | `shoplite-api-error-rate` | `AppRequests` | 15 min | 2 | suppressed | not yet |
| [api-latency](api-latency.md) | `shoplite-api-latency` | `AppRequests` | 15 min | 2 | suppressed | not yet |
| [api-health-availability](api-health-availability.md) | `shoplite-api-health` | ping test (free) | 5 min | 2 | suppressed | not yet |
| [monitoring-collector-heartbeat](monitoring-collector-heartbeat.md) | `shoplite-monitoring-collector-heartbeat` | `CollectorHeartbeat_CL` | 5 min | 2 | suppressed | not yet |
| [traffic-shoppers-missing](traffic-shoppers-missing.md) | `shoplite-traffic-shoppers-missing` | `AppRequests` (`playwright/`) | 1 h | 3 | suppressed (and only fires 15:00–23:00 UTC on weekdays) | not yet |
| [always-vm-running-off-hours](always-vm-running-off-hours.md) | `shoplite-always-vm-running-off-hours` | `Heartbeat` (agent) | 15 min | **1** | **always sent** | not yet |
| [always-daily-cap](always-daily-cap.md) | `shoplite-always-daily-cap` | `_LogOperation` | 15 min | **1** | **always sent** | not yet |

## Conventions

- **Names:** `shoplite-<area>-<what>`; the always-on rules are `shoplite-always-...`.
- **Severity:** **1** = always-on (any hour); **2** = needs attention during business hours; **3** =
  can wait (no shopper impact yet). The suppression rule silences 2–4 outside business hours.
- **Symptoms, not causes:** each rule watches something that's wrong for the business (blocking,
  errors, a missed backup), not a statistic that might be fine. The "First checks" in each file are the
  start of the investigation, which is what Atlas will automate later.
- **Cheap shapes:** no dimensions (one time series per rule), and the slowest frequency that still
  catches the problem in time. Log search alerts are priced by frequency; 1-minute rules cost the most
  and none is used.
- **Every query handles "no rows":** a `summarize` without `by` returns one row even when nothing
  matched, so each query ends with a `where` that removes that empty row; "missing" checks use
  `print ... toscalar(...)` so they can fire on the absence of data.
- **Duplicates:** event-table queries group by the table's `unique_id` (the collector delivers at least
  once; `observability/schema.yml`).
- **Lookback max 2 days:** a log search alert scans at most 48 hours, whatever the query says.

## Creating a log search alert (most rules)

**Monitor** → **Alerts** → **Create** → **Alert rule**:

| Tab | Field | Value |
|---|---|---|
| Scope | Resource | the workspace `law-shoplite-prod` |
| Condition | Signal | **Custom log search** |
| Condition | Search query | the rule file's KQL (paste it as is) → **Run** to see it works (it usually returns no rows: nothing is wrong) |
| Condition | Measure / Aggregation type | **Table rows** / **Count** |
| Condition | Aggregation granularity | the rule's lookback |
| Condition | Split by dimensions | none |
| Condition | Operator / Threshold | **Greater than** / **0** |
| Condition | Frequency of evaluation | the rule's "every" |
| Condition | Number of violations | 1 of 1 (Advanced options) |
| Condition | Override query time range | the rule's lookback, when it's longer than the frequency |
| Actions | Action group | `ag-shoplite-email` |
| Details | Severity / Alert rule name / Description | from the file (the description: its "Meaning" line) |
| Details | Region | North Central US |
| Details | **Automatically resolve alerts** | **On** (stateful: one email when it starts, one when it ends) |
| Details | Mute actions | Off |
| Tags | | `project=atlas`, `env=prod`, `app=shoplite` |

The metric alert (`vm-cpu-credits`) and the availability test have their own steps in their files.

## Cost

**While parked (2026-12-12): no rules, so no alert-rule cost.** The first batch planned for a resume is 7
rules, about $5 a month: 2 log search rules every 5 minutes (`sql-blocking`,
`monitoring-collector-heartbeat`, about $3.00), 4 every 15 minutes (`sql-log-full`, `sql-job-failed`,
`api-error-rate`, `always-daily-cap`, about $2.00), and the `vm-cpu-credits` metric alert (within the
free time series). The table below is the full plan for all 20.

Log search alerts are billed per rule per month by how often they run: roughly **$1.50 at 5 minutes
and $0.50 at 15 minutes** (owner's figures; confirm in **https://azure.microsoft.com/pricing/calculator**,
Azure Monitor → Alert rules, and record the real total in the runbook in B7). So only the two rules
where minutes matter run every 5 minutes; everything else every 15 minutes or slower.

| Kind | Rules | Rough monthly cost |
|---|---|---|
| Log search, every 5 min | 2: **blocking** (shoppers are stuck right now), **collector heartbeat** (every other alert is blind without it) | about $3.00 |
| Log search, every 15 min | 13: deadlocks, job failed, log full, API errors, API latency, log backup age, restore failed, ETL, vendor, refresh, data disk, VM off-hours, daily cap | about $6.50 |
| Log search, every 1 h | 3: full backup missing, restore missed, shoppers missing (added 2026-11-25) | at most about $1.50 (no more than the 15-minute price) |
| Metric | 2: CPU credits; the availability test's alert | within the free monthly time series |
| Availability test | 1 classic URL ping test | free |
| **Total, all 20 rules (the plan)** | | **about $10.50 a month** (the first batch of 7: about $5, above) |

What the 15-minute rules give up: a deadlock burst, a failed job, a filling log, or an API error or
latency spike is reported up to about 15 minutes later than at 5 minutes. The CPU-credits alert stays
a metric alert evaluated every 5 minutes (metric alerts are priced per time series, not by frequency).
Change a rule's frequency only together with its file here.

## Testing the alert path end to end (Phase 5, Part C3, step 4)

Proves the whole chain works end to end, the way a real incident would travel:

```
something goes wrong ─▶ data stops or changes ─▶ Log Analytics ─▶ alert rule fires ─▶ action group ─▶ your email
                                                                       └─ and resolves ─▶ "Resolved" email
```

The action group's own **Test** button (`action-group.md`) only proves the last step. This test
proves every step, including the stateful "resolved" email.

**When:** a weekday between **13:30 and 22:30 UTC**. Outside that, the business-hours suppression rule
holds back severity-2 emails, and the test would look like a failure.

### The test: stop the collector for 10 minutes

The collector heartbeat alert (`monitoring-collector-heartbeat.md`, every 5 minutes) fires when
no heartbeat has arrived for 5 minutes. Stopping the collector is harmless: shoppers aren't affected,
and the collector's watermarks mean the event tables catch up when it starts again. Only the minute-by-
minute snapshots (waits, sessions) have a gap, which is fine.

1. **Note the time** (UTC). On the VM, PowerShell as Administrator:

   ```powershell
   Stop-Service shoplite-collector
   ```

2. **Wait.** Within about 10–12 minutes (5 minutes without heartbeats, then up to 5 more until the
   rule's next run, plus a minute or two of Log Analytics delay), an email arrives from Azure Monitor:
   **Fired: Sev2 · shoplite-monitoring-collector-heartbeat**. In the portal, **Monitor** → **Alerts**
   shows it as **Fired**.

3. **Start it again:**

   ```powershell
   Start-Service shoplite-collector
   ```

4. **Wait for the resolution.** The rule is stateful: once heartbeats are back, it resolves after three
   clean evaluations (about 15 minutes) and sends **Resolved: Sev2 · shoplite-monitoring-collector-heartbeat**.

5. **Record the result in the runbook** (section 20, "Testing the chain end to end"): when you stopped it, when the email arrived, when the
   resolved email arrived. That's the alerting delay you can expect for a real problem.

| Didn't happen | Check |
|---|---|
| No "Fired" email after 15 minutes | Monitor → Alerts: does the alert show as Fired? If yes, the problem is the action group (spam folder, the email address in `ag-shoplite-email`) or the suppression rule (wrong time window or time zone). If no, the rule: open it, run its query by hand; check the rule is enabled and its scope is the workspace. |
| "Fired" arrives, "Resolved" never does | **Automatically resolve alerts** is off on the rule (Details tab): turn it on. |
| Fired immediately when you started the test | Heartbeats were already missing: check the collector was healthy before (`CollectorHeartbeat_CL | top 5 by TimeGenerated desc`). |

### Alternative: a temporary rule that is always true

If you'd rather not stop the collector, create a throwaway rule whose query always returns a row:

| Field | Value |
|---|---|
| Scope / signal | `law-shoplite-prod` / Custom log search |
| Query | `print Test = "This is a test alert from observability/alerts/README.md"` |
| Condition | Table rows, greater than 0; every 5 minutes; lookback 5 minutes |
| Action group / severity / name | `ag-shoplite-email` / **2** / `shoplite-test-alert` |

It fires at its first evaluation and emails you. **Delete the rule straight afterwards** (Monitor →
Alerts → Alert rules → `shoplite-test-alert` → Delete): it keeps firing and costs money while it
exists. This proves rule → action group → email, but not "data stops → alert", which the collector
test does.

### The always-on path (severity 1)

The two severity-1 rules aren't suppressed, so they're worth seeing once too. The natural test comes for
free: the next time you start the VM by hand outside business hours (for maintenance, say),
`shoplite-always-vm-running-off-hours` should email you within about 15–30 minutes. Note it in the
runbook when it happens. Don't hit the daily cap on purpose: it stops all data for the rest of the day.

## Atlas (Phase 7)

The Atlas API's webhook is added to `ag-shoplite-email` then; the common alert schema is already on.
Atlas files its investigation under the alert's ID, so the email and the dashboard incident match.
