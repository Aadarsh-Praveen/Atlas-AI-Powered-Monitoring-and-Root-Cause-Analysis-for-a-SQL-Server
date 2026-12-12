# Incident run log

What was injected when, and how Atlas did against it, by hand. **This file is part of the answer key**
(it says which incident each run was about), so it lives in `incidents/`, which Atlas never reads.
Merged on 2026-12-11 from `game-days.md` and `atlas-test-runs.md`.

Phase 9's evaluation scores Atlas from its own run records (`eval/runs/`, including production runs
added with `eval record`); this log is the human record next to them, failures included.

## Game days (production)

One row per incident run in production, with the procedure in `game-day-procedure.md` (this folder).

| Date | Incident | Started (UTC) | Reverted (UTC) | First alert (rule, time) | Detection delay | Dashboards showed it? | Reverted cleanly? | Ground truth files? | Notes |
|---|---|---|---|---|---|---|---|---|---|
| _(fill in)_ | | | | | | | | | |

## Atlas runs

One row per Atlas investigation against a known, injected incident (locally from Phase 6; in
production from Phase 6 C3, and the Phase 9 production subset), judged by hand against the incident's
answer key.

- **Verdict against the key:** `matched` (root cause and evidence agree with the answer key),
  `partial` (the right area but a wrong or missing link), `wrong`, or `incomplete` (no valid diagnosis;
  the reason in Notes).
- **Calls, tokens, cost:** from `atlas list` / the report (budget: 40 calls, 300,000 tokens, $1.00).

| Date (UTC) | Incident | Investigation id | Symptom given | Verdict against the key | Calls | Tokens | Cost | Notes |
|---|---|---|---|---|---|---|---|---|
| 2026-12-10 | blocking-chain (local) | 2 | "checkout is slow", last 30 min | **incomplete** (`invalid_diagnosis`) | 5 | 75,492 | $0.198 | The right evidence (head blocker: the SSMS session with an open transaction on `dbo.inventory`; LCK_M_S waits), but all 3 submissions rejected: the first malformed, then invented ids, then the right calls cited by number, which only exact `tool_use_id`s were accepted. The citation bug, fixed in prompt `investigator-1.2` / schema 1.1 (evidence cites `#N`). |
| 2026-12-10 | blocking-chain (local) | 3 | "checkout is slow", last 30 min | **matched** (diagnosed, high confidence) | 6 | 74,481 | $0.19 | Named the SSMS session (67, sa), the uncommitted UPDATE on `dbo.inventory`, its exclusive key locks, and the LCK_M_S waits on the API's reads. First run after the citation fix. |
