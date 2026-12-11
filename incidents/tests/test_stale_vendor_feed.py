"""The stale-vendor-feed incident prints the right steps for where it runs: GitHub and the
VM in production, vendor/activity.py and the local ETL when SQL Server is localhost.
No database, no .env, nothing executed (input() is answered by the test).

    incidents/.venv/bin/python -m pytest incidents/tests -v      (from the repo root)
"""

import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from framework import Context  # noqa: E402
from scenarios.stale_vendor_feed import INCIDENT  # noqa: E402


def context(sql_host):
    settings = SimpleNamespace(sql_host=sql_host, environment="local" if sql_host == "localhost" else "prod")
    return Context(settings=settings, dry_run=False, minutes=1, deadline=datetime.now(timezone.utc))


@pytest.mark.parametrize("step", ["start", "revert"])
def test_local_mode_prints_the_local_steps(step, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda prompt="": "DONE")
    getattr(INCIDENT, step)(context("localhost"))
    out = capsys.readouterr().out
    assert "GitHub" not in out and "on the VM" not in out
    assert "vendor/activity.py" in out
    if step == "revert":
        assert "server/etl/run_etl.py" in out


@pytest.mark.parametrize("step", ["start", "revert"])
def test_production_prints_the_github_steps(step, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda prompt="": "DONE")
    getattr(INCIDENT, step)(context("prod-sql-01"))
    out = capsys.readouterr().out
    assert "GitHub" in out and "VENDOR_ACTIVITY_ENABLED" in out
