# Diagnostic notes: reading SQL Server evidence

General SQL Server and data-feed diagnosis: what the common signals usually mean, what else they
can mean, and what to check next. These are rules of thumb, not proofs: each one is a hypothesis to
test against the evidence, never a conclusion on its own.

Written generically, for any SQL Server 2022 system. For how this particular system is set up
(components, schedules, jobs, the data contract), see `shoplite-production.md`.

---

## 1. Method before heuristics

- **Compare with normal.** A number means little alone: 2,000 ms of lock waits in 10 seconds is
  alarming on a quiet server and unremarkable during a nightly batch. Compare with the same hour on
  other days (the history store), or with the minutes before the problem started.
- **Find what changed.** Most incidents start with a change: a deployment, a new plan, a job that ran
  (or didn't), a schema change, a configuration change, a data volume jump. Look for the first
  moment things differed, then for what happened just before it.
- **Correlation isn't cause.** Two things rising together may share a third cause. A cause should
  explain all the evidence, including what *didn't* happen.
- **Rule out, not only in.** Note the plausible alternatives and the evidence that excludes each.

## 2. Reading wait statistics

A wait type says what a task was waiting FOR, not why. Common families:

| Wait | Waiting for | Commonly points to | Also check |
|---|---|---|---|
| `LCK_M_*` (e.g. `LCK_M_U`, `LCK_M_X`, `LCK_M_S`) | a lock another session holds | blocking: a long or idle open transaction, a large update, lock escalation | the head blocker and its open transaction; isolation levels |
| `PAGEIOLATCH_SH` / `_EX` | a data page to be read from disk into memory | more data being read than before (a scan, a new plan), memory pressure, slow storage | the top queries by reads; page life expectancy; disk latency |
| `WRITELOG` | the transaction log write to finish (commit) | many small transactions, slow log storage, a log on a busy disk | log flushes/sec; log file write latency |
| `SOS_SCHEDULER_YIELD` | its turn on a CPU after using up its time slice | CPU-heavy queries, too little CPU (on burstable VMs: throttling when credits run out) | signal wait share; top queries by CPU; the VM's CPU metrics |
| `CXPACKET` / `CXCONSUMER` | other threads of a parallel query | parallelism itself (usually benign); skewed parallel work | the parallel queries; their plans |
| `RESOURCE_SEMAPHORE` | a memory grant to start | queries asking for large grants (big sorts, hashes), often from a bad estimate | memory grants pending; the plans' estimated rows |
| `ASYNC_NETWORK_IO` | the client to read the results | an application reading rows slowly, or fetching far too many | the client side, not the server |
| `PAGELATCH_*` (no IO) | an in-memory page another thread is changing | hot pages: tempdb allocation contention, last-page inserts | tempdb configuration; the hot object |

- **Signal wait** = the time between the resource becoming free and the task getting a CPU. A high
  share of signal wait in the total (roughly over 20 to 25%) suggests CPU pressure.
- **Snapshot vs delta:** the cumulative wait statistics count since the last restart; compare two
  snapshots a few seconds apart (or the history store's per-minute deltas) to see what's happening now.

## 3. Blocking

- A blocking problem is about the **head blocker**: the session that blocks others and isn't
  waiting itself. The blocked sessions are the symptom.
- A head blocker that is **sleeping with an open transaction** isn't doing work: something began a
  transaction and never committed or rolled back (an interactive session left open, an application
  error path that skips the rollback). Its **last statement** shows what it changed; the oldest
  transaction's start time shows how long the locks have been held.
- A head blocker that is **running** is usually a long statement holding locks: a large update, a
  scan under a strict isolation level, a long batch.
- Blocked-process reports (when enabled) record blocking that lasted longer than a threshold, with
  both sides' statements: useful after the blocking has ended.
- The usual fixes: end the blocking transaction (commit, roll back, or as a last resort end the
  session, losing its uncommitted work), then fix the cause (the code path, the batch size, an index
  so fewer rows are locked).

## 4. Deadlocks

- A deadlock is two (or more) sessions each holding a lock the other needs. SQL Server picks a
  **victim**, rolls it back, and the other continues. The deadlock graph names the processes, their
  statements, and the resources (object, index) each held and wanted.
- Common shapes: two transactions updating the same rows **in opposite order**; a read and an update
  on the same index taking locks in different orders; a missing index forcing scans that lock more rows.
- Fixes: access objects in the same order everywhere, keep transactions short, add an index so fewer
  rows are touched, and make the application retry deadlock victims (error 1205).

## 5. Plan changes vs forced plans (Query Store)

- **A plan change**: the same query (same query_id) ran with a different plan, and the new one is
  slower (higher average duration or reads). Common causes: statistics updated or changed, a
  recompile with different parameter values (parameter sensitivity), an index created, dropped or
  disabled, a compatibility level change.
- **A forced plan**: Query Store can force a query to use one specific plan (`is_forced_plan`). Forcing
  is meant to pin a GOOD plan; a forced plan that is slow, or that was forced recently just before
  things got slower, is worth checking. Forcing can also fail (the plan is no longer valid, e.g. an
  index it uses is gone): `force_failure_count` and `last_force_failure_reason_desc` say so.
- To tell them apart: compare the query's plans side by side (averages per plan, when each first and
  last ran, which is forced). The fix for a bad forced plan is to unforce it (and possibly force the
  good one); for a regression, to address why the optimizer chose the worse plan (statistics, an
  index, parameter sensitivity) or to force the known good plan as a stopgap.

## 6. Scans vs seeks

- An **index seek** reads only the matching range; a **scan** reads the whole index or table. A scan
  is fine on a small table or when most rows are needed; on a large table for a few rows it means the
  query couldn't use a suitable index.
- Common reasons a seek turns into a scan:
  - **no suitable index** (check the missing-index suggestions and their estimated impact);
  - **the index exists but is disabled** (`is_disabled = 1`): a disabled index keeps its definition
    but isn't used or maintained until it's rebuilt;
  - **a non-sargable predicate**: a function on the column (`WHERE YEAR(created_at) = 2026`), a
    leading wildcard (`LIKE '%x'`), or an **implicit conversion** (comparing an `NVARCHAR` parameter
    with a `VARCHAR` column; the plan shows a conversion warning);
  - **stale statistics** leading to a poor estimate.
- **Key lookups**: a seek on a non-covering index followed by a lookup per row. Fine for a few rows;
  costly for many (consider included columns).

## 7. The transaction log and log reuse waits

`log_reuse_wait_desc` says why the log can't be reused (truncated) yet, so it keeps growing:

| Value | Means | Check |
|---|---|---|
| `NOTHING` | it can be reused | (if it's still large, it grew earlier and hasn't been shrunk) |
| `LOG_BACKUP` | in FULL recovery, waiting for the next log backup | are log backups running and succeeding? (job history, backup history) |
| `ACTIVE_TRANSACTION` | an open transaction still needs the log | the oldest open transaction: who, since when, doing what |
| `CHECKPOINT` | waiting for a checkpoint | usually transient |
| `REPLICATION`, `AVAILABILITY_REPLICA` | waiting for replication or a replica | the replication/AG state |

- A log that fills fast during a large modification (an update of many rows in one transaction) is
  the transaction's own size: it can't be cleared until it commits or rolls back.
- Many **virtual log files** (thousands) come from many small growths: slow recovery and backups;
  fixed by resizing the log in one step.
- In FULL recovery, a **gap in the log backup chain** (a log backup that doesn't start where the
  previous ended) means point-in-time restore across the gap is impossible; a new full backup starts
  a new chain.

## 8. Jobs and scheduled work

- A failed job's history row names the failing **step** and its error message: start there.
- A job that **didn't run** leaves no failure: compare the schedule with when the server (and SQL
  Agent) was running. A job scheduled while the server is off simply never runs.
- A job that ran but **took much longer** than usual is often waiting (locks, I/O) or processing more
  data: check its duration history and what it waited on.

## 9. External data feeds and data contracts

- **Freshness**: the newest change in the source compared with now. A feed that is older than its
  agreed maximum usually means the source's own update process stopped (paused, failing, or
  disabled), not that the reader is broken.
- **Contract violations**: a column missing, renamed or of a different type, keys duplicated, values
  out of range. A sudden schema violation usually means the source changed its structure; the reader
  should refuse the data and report exactly what differs (and does, at its validation stage).
- **Reachability vs content**: "can't connect" (network, credentials, the source being down or
  asleep) is a different problem from "connected, but the data is wrong or stale".

## 10. CPU on burstable VMs

- Burstable VM sizes earn CPU credits while idle and spend them above their baseline. When the
  credits run out, the VM is throttled to its baseline: everything slows at once, with high
  `SOS_SCHEDULER_YIELD` and high signal waits, and nothing in SQL Server itself looks wrong.
- Check the VM's credit balance and CPU over the window, and which workload spent the credits.
