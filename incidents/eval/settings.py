"""The evaluation's settings (Phase 9), layered like every component (tools/envconfig.py): real
environment > incidents/eval/.env > the root .env.

The evaluation is a separate program from Atlas: it starts Atlas as a process (its own settings,
its own .env) and reads Atlas's results from the store afterwards, read-only. Nothing here is
handed to Atlas except the few variables a run sets on purpose (ATLAS_MEMORY, ATLAS_KNOWLEDGE_EXCLUDE).
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVAL_DIR.parent.parent
sys.path.insert(0, str(REPO_ROOT / "tools"))
from envconfig import load_layers, postgres_url, setting  # noqa: E402

DIAGNOSTIC_NOTES = "runbooks/diagnostic-notes.md"      # what a notes-off run hides (relative to knowledge/)


class SettingsError(ValueError):
    pass


@dataclass(frozen=True)
class EvalSettings:
    environment: str                 # local (production runs come later, Part C3)
    budget_usd: Decimal              # ATLAS_EVAL_BUDGET_USD: the whole evaluation's spend
    team_cap_usd: Decimal            # one team run's worst case (Atlas's ATLAS_TEAM_MAX_COST_USD)
    single_cap_usd: Decimal          # one single run's worst case (ATLAS_MAX_COST_USD)
    atlas_python: str                # the interpreter that runs Atlas (its own venv)
    injector_python: str             # the interpreter that runs the injector (its own venv)
    etl_command: str                 # the local ETL, for incidents with after_start: run_etl
    api_url: str                     # local atlas-api, for alert-shaped runs
    webhook_token: str | None        # local atlas-api's ATLAS_WEBHOOK_TOKEN (token mode)
    store_url: str | None            # the Atlas store, to read results (read-only queries)
    runs_dir: Path                   # where run records go (incidents/eval/runs/<date>/)
    dashboard_url: str = "http://localhost:3002"   # the report links each run to its incident page here
    prod_dashboard_url: str = ""                   # the same for production runs (`record`); empty: no links


def _decimal(name: str, default: str, env) -> Decimal:
    raw = setting(name, default=default, environ=env)
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise SettingsError(f"{name} must be a number, found {raw!r}") from None
    if value <= 0:
        raise SettingsError(f"{name} must be greater than 0")
    return value


def load(environ=None, load_files: bool = True) -> EvalSettings:
    if load_files:
        load_layers(EVAL_DIR, environ=environ)
    env = os.environ if environ is None else environ
    host, user, password = (setting(n, environ=env) for n in ("ATLAS_STORE_HOST", "ATLAS_STORE_USER", "ATLAS_STORE_PASSWORD"))
    store = None
    if host and user and password and "replace-me" not in (host + user + password):
        if "-pooler" in host:
            raise SettingsError("ATLAS_STORE_HOST is Neon's pooled endpoint; use the direct host")
        store = postgres_url(user, password, host, setting("ATLAS_STORE_PORT", default="5432", environ=env),
                             setting("ATLAS_STORE_DB", default="neondb", environ=env),
                             sslmode=setting("ATLAS_STORE_SSLMODE", default="require", environ=env))
    environment = (setting("ATLAS_EVAL_ENVIRONMENT", default="local", environ=env) or "").lower()
    if environment != "local":
        raise SettingsError("ATLAS_EVAL_ENVIRONMENT: only local runs are built so far (production comes with Part C3)")
    return EvalSettings(
        environment=environment,
        budget_usd=_decimal("ATLAS_EVAL_BUDGET_USD", "40", env),
        team_cap_usd=_decimal("ATLAS_TEAM_MAX_COST_USD", "2.00", env),
        single_cap_usd=_decimal("ATLAS_MAX_COST_USD", "1.00", env),
        atlas_python=setting("ATLAS_EVAL_ATLAS_PYTHON", default=str(REPO_ROOT / "atlas/.venv/bin/python"), environ=env),
        injector_python=setting("ATLAS_EVAL_INJECTOR_PYTHON", default=str(REPO_ROOT / "incidents/.venv/bin/python"),
                                environ=env),
        etl_command=setting("ATLAS_EVAL_ETL_COMMAND",
                            default="server/etl/.venv/bin/python server/etl/run_etl.py", environ=env),
        api_url=(setting("ATLAS_EVAL_API_URL", default="http://localhost:8001", environ=env) or "").rstrip("/"),
        webhook_token=setting("ATLAS_WEBHOOK_TOKEN", environ=env),
        store_url=store,
        runs_dir=Path(setting("ATLAS_EVAL_RUNS_DIR", default=str(EVAL_DIR / "runs"), environ=env)),
        dashboard_url=(setting("ATLAS_EVAL_DASHBOARD_URL", default="http://localhost:3002", environ=env)
                       or "").rstrip("/"),
        prod_dashboard_url=(setting("ATLAS_EVAL_PROD_DASHBOARD_URL", default="", environ=env) or "").rstrip("/"),
    )
