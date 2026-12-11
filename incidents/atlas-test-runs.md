# Atlas test runs

One row per Atlas investigation run against a known, injected incident (locally in Phase 6; in
production from Phase 6 C3), judged by hand against the incident's answer key. **This file is part of
the answer key** (it says which incident each investigation was about and whether Atlas got it right),
so it lives here in `incidents/`, which Atlas never reads; production game days are logged in
`game-days.md` (this folder).

Every run is recorded, including the failures: a baseline for Phase 9's evaluation, which scores these
automatically from the ground truth.

- **Verdict against the key:** `matched` (root cause and evidence agree with the answer key),
  `partial` (the right area but a wrong or missing link), `wrong`, or `incomplete` (no valid diagnosis;
  the reason in Notes).
- **Calls, tokens, cost:** from `atlas list` / the report (budget: 40 calls, 300,000 tokens, $1.00).

| Date (UTC) | Incident | Investigation id | Symptom given | Verdict against the key | Calls | Tokens | Cost | Notes |
|---|---|---|---|---|---|---|---|---|
| 2026-12-10 | blocking-chain (local) | 2 | "checkout is slow", last 30 min | **incomplete** (`invalid_diagnosis`) | 5 | 75,492 | $0.198 | The right evidence (head blocker: the SSMS session with an open transaction on `dbo.inventory`; LCK_M_S waits), but all 3 submissions rejected: the first malformed, then invented ids, then the right calls cited by number, which only exact `tool_use_id`s were accepted. The citation bug, fixed in prompt `investigator-1.2` / schema 1.1 (evidence cites `#N`). |
| 2026-12-10 | blocking-chain (local) | 3 | "checkout is slow", last 30 min | **matched** (diagnosed, high confidence) | 6 | 74,481 | $0.19 | Named the SSMS session (67, sa), the uncommitted UPDATE on `dbo.inventory`, its exclusive key locks, and the LCK_M_S waits on the API's reads. First run after the citation fix. |
