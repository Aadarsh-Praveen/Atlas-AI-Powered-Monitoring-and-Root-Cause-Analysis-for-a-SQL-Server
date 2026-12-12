# Game day procedure

How to run a game day: causing problems in production on purpose, one at a time, to check that
monitoring notices them and that the response works. Moved here from the production runbook
(formerly its section 18) on 2026-12-04, so that nothing in `knowledge/`, which Atlas reads, refers
to injected incidents. Results go in `run-log.md`, next to this file.

**The rule:** problems are caused on purpose **only** through the incident injector, on a game day,
never by hand.

The incidents, their tooling, and their safety rules: `README.md` (this folder).

**With the Phase 9 production subset:** the same procedure, plus memory off for the session and each
investigation id noted in `run-log.md` ("Atlas runs") (`eval/README.md`, "The production subset").

### Before

- [ ] A weekday, **between 13:30 and 22:30 UTC** (the injector refuses outside that window).
- [ ] `TRAFFIC_ENABLED` is `true` and shoppers are active (the Overview dashboard shows requests).
- [ ] Everything is healthy beforehand: no alert firing, collector heartbeat current, no failed jobs
      today (runbook `knowledge/runbooks/shoplite-production.md`, sections 5 and 13).
- [ ] `python incidents/injector.py status` reports nothing active and nothing left over.
- [ ] Open the Grafana Overview dashboard and your email.

### During

- **One incident at a time.** Always a `--dry-run` first, then the real run.
- Note the **start time**, then the time each **alert email** arrives, and what the dashboards show.
- Don't fix the problem by hand while it's running: the injector reverts it at its deadline, or press
  **Ctrl+C** to revert early. (Practising the fix belongs to later phases, with Atlas.)
- If anything unexpected happens (real customers affected beyond the plan, data looking wrong), press
  Ctrl+C at once, run `revert`, and investigate.

### After each incident

- [ ] The injector printed "Reverted"; `status` shows nothing left over.
- [ ] Every alert that fired has **resolved** (stateful alerts send a "Resolved" email).
- [ ] The ground truth has a `-start.json` and an `-end.json` for it in the ground-truth container.
- [ ] Record the result in **`run-log.md`** (this folder, "Game days"): a log of what was injected when is part
      of the answer key, so it stays outside `knowledge/`.

### After a crash or VM shutdown mid-incident

Run `python incidents/injector.py status` (on the VM, and on the Mac for vendor-side incidents), then
`revert` for anything it reports. Persistent changes stay until reverted; session-based ones end with
their session.
