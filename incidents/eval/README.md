# incidents/eval: Atlas's evaluation (Phase 9)

Real incidents injected into ShopLite, investigated by Atlas with no hint of the cause, and scored
**automatically** against the answer keys. It answers four questions (Phase 9's design):
how accurate Atlas is, whether the team beats `--single`, what the diagnostic notes add, and whether
Atlas invents a cause when nothing is wrong.

> **This folder is part of the answer key**, like the rest of `incidents/`. Atlas never imports or
> reads anything here: the evaluation starts Atlas as a separate process (memory off), reads its results
> from the store afterwards, read-only, and only then compares them with the keys.

| File | What it does |
|---|---|
| `scenarios.yml`, `catalog.py` | The catalog: each incident's local mode, duration, warm-up, window, neutral symptom phrasings, alert rule; the controls |
| `plan.py` | The run list (pilot or full) and its cost estimate; refuses a plan over budget |
| `runner.py` | Each run: preflight, inject, warm-up, Atlas, revert, verify clean, record. Stops on a dirty system |
| `../scenarios/answer_keys.yml`, `keys.py`, `scorer.py` | The structured keys and the deterministic scorer (root cause 0–2, evidence, fix, calibration, control; flags) |
| `report.py` | `results/<date>.md` (the full report) and `results/<date>-summary.md` (the public summary) |
| `__main__.py` | The commands below |
| `runs/`, `reviews.yml`, `results/` | What a run leaves behind: records and scores, your verdicts, the reports. **All committed** (decision 7; no secrets in any of them) |

## Setup (once)

```bash
python3.12 -m venv incidents/eval/.venv
incidents/eval/.venv/bin/pip install -r incidents/eval/requirements.txt
incidents/eval/.venv/bin/python -m pytest incidents/eval/tests -q          # no store, no Atlas, no injector
```

Settings: the root `.env` already has the store (`ATLAS_STORE_*`, the **dev** branch's direct host).
Its own settings are listed, commented out with their defaults, in the root `.env.example`
("Atlas's evaluation"); set one in the root `.env` only to change it. The evaluation
starts Atlas, the injector and the local ETL with the root `.venv` (`requirements-dev.txt`); only the
evaluation itself keeps its own, isolated venv.

Every command below runs from the repo root as `incidents/eval/.venv/bin/python -m incidents.eval …`
(shortened to `eval …` here).

## Before each session (local)

- [ ] Docker's SQL Server and the local vendor Postgres are up; the local ShopLite API runs.
- [ ] **Local traffic** (Locust) runs: symptoms need shoppers (locally the injector only warns without them).
- [ ] `python incidents/injector.py status`: nothing active, nothing left over.
- [ ] For alert runs: the local atlas-api running in token mode on port 8001 (`atlas/README.md`, "The
      service locally"). The evaluation reads the same `ATLAS_WEBHOOK_TOKEN` from the root `.env`, and
      starts the worker itself. Without atlas-api, alert runs are recorded as failed and the rest go on.
- [ ] Atlas's own local settings point at the **dev** store, and the code is current (prompts
      commander-1.2 and investigator-1.5 or later: "no fault" reporting, which the controls need, and
      no forced tool_choice, which Foundry refuses).
- [ ] Time: a run takes the incident's warm-up, then Atlas (5–15 minutes), then the revert. The
      `assisted` incident (`api-fault`) stops and asks you to restart the local API: stay at the terminal.

## The procedure

**1. The pilot** (4 runs: 3 team, 1 single). It measures real costs before anything bigger.

```bash
eval plan pilot              # the runs and the estimate; runs nothing
eval run pilot               # asks y/N, then runs; prints the folder at the end
eval score incidents/eval/runs/<date>/<time>-pilot
```

Read the scores and the flagged runs before going on. A pilot that fails for a reason other than
Atlas (a dirty preflight, a revert that didn't finish) is a harness problem: fix it first.

**2. The full plan, in sets.** After the pilot, the estimate uses real averages for any mode with 3+
past runs (otherwise the caps). The worst case is always printed too.

```bash
eval plan full                                                  # the whole list and estimate
eval run full --sets core                                       # every incident, team, notes on, two phrasings
eval run full --sets single,notes_off,alert --folder <folder>   # the comparisons, in the SAME folder
eval run full --sets control --folder <folder>                  # nothing injected: 3 team + 3 single
```

The first command prints its folder (`incidents/eval/runs/<date>/<time>-full-core`); pass it to the
later ones with `--folder`. Then score it once at the end (`eval score <folder>`), or after each set.

> **One budget for the whole evaluation folder.** `ATLAS_EVAL_BUDGET_USD` covers everything recorded in
> the folder: with `--folder`, `plan` and `run` add what earlier commands already spent there to the
> estimate and refuse if the total passes the budget, and during a run no run starts if its worst case
> could take the folder's total over it. A run id the folder already has is refused (no accidental
> repeats). Without `--folder`, a command starts a new folder with its own budget, so keep one
> evaluation in one folder.

**3. Review the flagged runs.** `score` lists them with their investigation ids: no category, several
categories, "no fault" with a cause named, no diagnosis, or a ground truth for another incident. Open the
investigation in the dashboard, decide, and record why:

```bash
eval review 41 --root-cause 2 --note "named the staging table and the open SSMS transaction"
eval review 57 --control 1 --note "the blocking it reported was the traffic's own, harmless"
```

Verdicts go in `reviews.yml` and override the automatic score; both stay in the report (`1* (auto 0)`).
For a production run (below), add `--production`: the production store's ids overlap the local ones.

**4. The report.**

```bash
eval report incidents/eval/runs/<date>/<time>-pilot incidents/eval/runs/<date>/<time>-full-core … \
    --example 41 --example 63
```

Local and production folders can be reported together: the report reads only the folders, never the
store. It writes `results/<date>.md` (accuracy; team vs single; notes on vs off; false alarms; every run with
its dashboard link; the failure analysis with the auditor's verdict) and `results/<date>-summary.md`,
the public summary: the headline numbers and only the investigations you chose with `--example`, in
Atlas's own words. Nothing from the answer keys. A report with unreviewed flags says **Provisional**
at the top; review, then run `report` again.

**5. Commit** `runs/`, `reviews.yml` and `results/`. Use the public summary for the project README
and the demo (Phase 10).

## The production subset (with a game day)

Decision 8: a small set, e.g. 3 incidents in team mode, through the **hosted** path (alert → webhook →
job → report), in the **same session as a game day** (the hosted environment only exists for planned
sessions: `atlas/setup/azure-hosting.md` §13). Follow `../game-day-procedure.md` for everything; in
addition, for each incident:

- before it: the Atlas memory for production is **off** for the session (`ATLAS_MEMORY=off` on the job), so
  no run learns from another;
- after it: note the investigation id (the dashboard, or the alert's incident) in `../run-log.md` ("Atlas runs"),
  with the incident and the time.

`eval run` doesn't drive production (the injector and the game-day procedure do); **`eval record`** turns
each hosted investigation into a run record afterwards, so it's scored and reported like a local run.
`record` and `score` read the investigation from the store, so for those two commands point the store
settings at the **production** branch (in `incidents/eval/.env`, which overrides the root `.env`; put
them back afterwards):

```bash
eval record 15 --scenario blocking-chain        # default folder: incidents/eval/runs/<date>/production
eval record 16 --scenario missing-index
eval record 17 --scenario control               # if you ran a no-incident check too
eval score incidents/eval/runs/<date>/production
eval review 16 --production --root-cause 1 --note "..."     # flagged production runs
```

`record` refuses an unfinished investigation, an unknown incident and a duplicate; it notes a run whose
memory wasn't off. `--notes off` if the diagnostic notes were hidden for that run. Set
`ATLAS_EVAL_PROD_DASHBOARD_URL` (the hosted dashboard) so the report links production runs there; then
report the production folder with the local ones.
