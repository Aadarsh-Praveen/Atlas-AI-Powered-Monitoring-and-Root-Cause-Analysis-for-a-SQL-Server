# Business-hours suppression (alert processing rule)

> **Parked 2026-12-12:** created as described below, then **disabled** while no alert rules exist
> (`README.md`). Enable it again before creating rules.

The VM runs **Monday–Friday 13:00–23:00 UTC** and is deallocated the rest of the time. While it's off,
many rules would fire on purpose (no heartbeat, `/health` failing, backups "late"). This **alert
processing rule** removes the email from alerts fired outside business hours, without changing the
rules themselves. The alerts are still recorded in Azure (Monitor → Alerts), just not sent.

**Severity decides:** it suppresses **severities 2, 3, and 4**. The two always-on rules use
**severity 1**, so they reach you at any hour (`always-vm-running-off-hours`, `always-daily-cap`).
(Filtering by rule name "does not contain" isn't documented by Microsoft; filtering by severity is.)

Portal: **Monitor** → **Alerts** → **Alert processing rules** → **Create**.

| Tab | Field | Value |
|---|---|---|
| Scope | Scope | the resource group `rg-shoplite-prod` |
| Scope | Filter | **Severity** · Equals · **Sev2, Sev3, Sev4** |
| Rule settings | Rule type | **Suppress notifications** |
| Scheduling | Apply the rule | **Recurring** · time zone **(UTC) Coordinated Universal Time** |
| Scheduling | Recurrence | **Daily**, from **22:55** to **13:30** (10:55 PM to 1:30 PM, overnight, every night). The only recurrence: **no weekend recurrence** |
| Details | Name | `apr-shoplite-outside-business-hours` |
| Details | Description | Suppress Sev2-4 notifications overnight: daily 22:55-13:30 UTC |
| Tags | | as above |

**Why these times:**
- **22:55:** the VM deallocates at 23:00; five minutes before, so its shutdown doesn't email you.
- **13:30:** the VM starts at 13:00 and the services need a few minutes; the first log backup runs at
  13:15 and needs to appear in a collector snapshot before the backup-age rule checks.
- **The weekend (as created, 2026-12-11):** only the daily window, so Friday night to Saturday 13:30 and
  Sunday night to Monday 13:30 are suppressed, but **Saturday and Sunday 13:30–22:55 are not**, although
  the VM is off then. A severity-2 or 3 rule that **newly fires** in those afternoons emails you. A
  stateful rule that already fired on Friday night (suppressed) stays fired over the weekend and doesn't
  send again until it resolves; watch the first weekend to see what actually arrives. To suppress
  weekends too, add a second recurrence: **Weekly**, Saturday and Sunday, all day.

**Good to know:** changes take up to 30 minutes to apply. A suppressed alert sends nothing later, even
when the window ends. An alert that is still firing at 13:30 doesn't re-send by itself; the stateful
rules send when a new problem starts.
