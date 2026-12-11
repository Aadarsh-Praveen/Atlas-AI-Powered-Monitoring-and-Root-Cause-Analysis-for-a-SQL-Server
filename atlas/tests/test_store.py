"""Unit tests for the Atlas store: migrations, data access, cost. No database: a
fake connection records every statement and its parameters.

    atlas/.venv/bin/python -m pytest atlas/tests -m "not integration" -v     (from the repo root)
"""

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from atlas.common.store import cost, migrate, store


class FakeCursor:
    def __init__(self, row=(1,), rows=None):
        self._row, self._rows, self.description = row, rows or [], []

    def fetchone(self):
        return self._row

    def fetchall(self):
        return self._rows


class FakeConn:
    """Records (sql, params). `applied` simulates rows already in schema_migrations."""

    def __init__(self, applied=None):
        self.statements, self.commits, self.rollbacks = [], 0, 0
        self.applied = applied or []

    def execute(self, sql, params=None):
        self.statements.append((sql, params))
        if "FROM schema_migrations" in sql:
            return FakeCursor(rows=self.applied)
        return FakeCursor()

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


NOW = datetime(2026, 12, 1, 14, 20, tzinfo=timezone.utc)


# ---- migrations ----
def test_the_real_migrations_are_well_formed():
    files = migrate.migration_files()
    assert files[0][0] == "001" and files[0][1].name == "001_initial.sql"


def test_a_badly_named_file_is_refused(tmp_path):
    (tmp_path / "001_initial.sql").write_text("SELECT 1;")
    (tmp_path / "2_oops.sql").write_text("SELECT 1;")
    with pytest.raises(migrate.MigrationError, match="NNN_"):
        migrate.migration_files(tmp_path)


def test_apply_runs_pending_files_in_order_each_committed(tmp_path):
    (tmp_path / "002_second.sql").write_text("SELECT 2;")
    (tmp_path / "001_first.sql").write_text("SELECT 1;")
    conn = FakeConn()
    assert migrate.apply(conn, tmp_path) == ["001_first.sql", "002_second.sql"]
    ran = [sql for sql, _ in conn.statements if sql in ("SELECT 1;", "SELECT 2;")]
    assert ran == ["SELECT 1;", "SELECT 2;"]
    assert conn.commits == 3            # the tracking table, then one per file


def test_an_applied_file_is_skipped_and_an_edited_one_stops_everything(tmp_path):
    first = tmp_path / "001_first.sql"
    first.write_text("SELECT 1;")
    conn = FakeConn(applied=[("001", "001_first.sql", migrate.checksum(first))])
    assert migrate.pending(conn, tmp_path) == []
    first.write_text("SELECT 'edited';")
    with pytest.raises(migrate.MigrationError, match="changed after it was applied"):
        migrate.pending(conn, tmp_path)


def test_a_failing_file_is_rolled_back(tmp_path):
    (tmp_path / "001_bad.sql").write_text("BROKEN")

    class Failing(FakeConn):
        def execute(self, sql, params=None):
            if sql == "BROKEN":
                raise RuntimeError("syntax error")
            return super().execute(sql, params)

    conn = Failing()
    with pytest.raises(RuntimeError):
        migrate.apply(conn, tmp_path)
    assert conn.rollbacks == 1


# ---- data access ----
def test_values_go_in_as_parameters_never_into_the_sql():
    conn = FakeConn()
    tricky = "checkout is slow'); DROP TABLE incidents; --"
    store.create_incident(conn, environment="local", source="symptom", symptom=tricky,
                          window_start=NOW, window_end=NOW.replace(hour=15))
    sql, params = conn.statements[0]
    assert tricky not in sql and tricky in params


def test_a_long_tool_output_is_truncated_and_its_full_length_kept():
    text, full, truncated = store.truncate("x" * 25_000)
    assert truncated and full == 25_000 and len(text) < 25_000 and "truncated: 5000 more" in text
    assert store.truncate("short") == ("short", 5, False)
    assert store.truncate(None) == (None, None, False)


def test_add_step_stores_the_truncated_output():
    conn = FakeConn()
    step = store.Step(kind="tool_call", started_at=NOW, duration_ms=12, input={"database": "SalesDB"},
                      output_text="y" * 30_000, tool_name="blocking_chains", tool_use_id="toolu_1")
    store.add_step(conn, 7, step)
    params = conn.statements[0][1]
    assert params[0] == 7 and "blocking_chains" in params
    assert 30_000 in params and True in params      # full length, truncated flag


# ---- cost ----
def test_cost_of_a_call_uses_the_published_prices():
    usage = cost.Usage(input_tokens=100_000, output_tokens=10_000)
    # 0.1 MTok x $2 + 0.01 MTok x $10 = $0.20 + $0.10
    assert cost.cost_usd("claude-sonnet-5-5", usage) == Decimal("0.300000")


def test_cache_tokens_and_the_data_zone_multiplier():
    usage = cost.Usage(cache_creation_input_tokens=1_000_000, cache_read_input_tokens=1_000_000)
    assert cost.cost_usd("claude-sonnet-5-5", usage) == Decimal("2.600000")
    assert cost.cost_usd("claude-sonnet-5-5", usage, Decimal("1.1")) == Decimal("2.860000")


def test_the_token_budget_counts_everything_sent_and_received():
    assert cost.Usage(1, 2, 3, 4).total_tokens == 10


def test_an_unknown_model_is_refused_not_guessed():
    with pytest.raises(cost.UnknownModelPrice, match="ATLAS_MODEL_ID"):
        cost.cost_usd("some-other-model", cost.Usage(input_tokens=1))
