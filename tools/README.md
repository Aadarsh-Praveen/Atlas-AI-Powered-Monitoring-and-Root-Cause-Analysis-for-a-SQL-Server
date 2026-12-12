# tools

Small shared helpers, used from the repo root with the root `.venv` (`requirements-dev.txt`).

| File | What it does |
|---|---|
| `check_local.py` | Confirms Python can reach the local SQL Server and Postgres containers: prints each server's version and time, or the most likely cause of a failure (`python tools/check_local.py`). Phase 0. |
| `envconfig.py` | **Layered settings for every component:** real environment > the component's own `.env` > the root `.env`, never overriding what's set. On the VM each service's own `.env` says `LOAD_ROOT_ENV=false`, so it's that service's only source. Also builds Postgres URLs with percent-encoded credentials. Imported by the API, ETL, collector, injector, traffic, Atlas and the evaluation. |
| `requirements.txt` | `check_local.py`'s packages (included in the root `requirements-dev.txt`) |
| `tests/test_envconfig.py` | The layering rules and the URL encoding (`.venv/bin/python -m pytest tools/tests -q`) |
