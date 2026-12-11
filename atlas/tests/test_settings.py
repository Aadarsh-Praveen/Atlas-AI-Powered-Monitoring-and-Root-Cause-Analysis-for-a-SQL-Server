"""Unit tests for atlas/common/settings.py. No .env file is read (load_files=False):
every test passes its own environment as a dict.

    atlas/.venv/bin/python -m pytest atlas/tests -m "not integration" -v     (from the repo root)
"""

from decimal import Decimal

import pytest

from atlas.common.settings import SettingsError, load_settings


def settings(**env):
    return load_settings(environ=dict(env), load_files=False)


def test_an_empty_environment_loads_with_local_defaults():
    s = settings()
    assert (s.environment, s.model_deployment, s.model_id) == ("local", "claude-sonnet-5-5", "claude-sonnet-5-5")
    assert (s.sql_host, s.sql_port, s.sql_user, s.sql_trust_certificate) == ("localhost", 1433, "atlas_reader", True)
    assert (s.max_tool_calls, s.max_tokens, s.max_cost_usd) == (40, 300_000, Decimal("1.00"))
    assert s.adx_database == "shoplite_dev"


def test_log_analytics_is_off_unless_a_workspace_is_set():
    assert settings().log_analytics_enabled is False
    assert settings(ATLAS_LA_WORKSPACE_ID="00000000-0000-0000-0000-000000000000").log_analytics_enabled is True


def test_production_defaults_to_the_history_database():
    assert settings(ATLAS_ENVIRONMENT="prod").adx_database == "shoplite"
    assert settings(ATLAS_ENVIRONMENT="prod", ATLAS_ADX_DATABASE="shoplite_dev").adx_database == "shoplite_dev"


def test_the_model_id_follows_the_deployment_unless_set():
    assert settings(ATLAS_MODEL_DEPLOYMENT="atlas-sonnet").model_id == "atlas-sonnet"
    s = settings(ATLAS_MODEL_DEPLOYMENT="atlas-sonnet", ATLAS_MODEL_ID="claude-sonnet-5-5")
    assert (s.model_deployment, s.model_id) == ("atlas-sonnet", "claude-sonnet-5-5")


def test_certificate_trust_falls_back_to_the_root_name_and_refuses_typos():
    assert settings(SQL_TRUST_SERVER_CERTIFICATE="false").sql_trust_certificate is False
    with pytest.raises(SettingsError, match="true or false"):
        settings(ATLAS_SQL_TRUST_SERVER_CERTIFICATE="yes")


@pytest.mark.parametrize("name, value", [("ATLAS_MAX_TOOL_CALLS", "0"), ("ATLAS_MAX_TOKENS", "many"),
                                         ("ATLAS_MAX_COST_USD", "-1"), ("ATLAS_MAX_COST_USD", "a dollar")])
def test_budgets_must_be_positive_numbers(name, value):
    with pytest.raises(SettingsError, match=name):
        settings(**{name: value})


def test_budgets_are_settings():
    s = settings(ATLAS_MAX_TOOL_CALLS="10", ATLAS_MAX_TOKENS="50000", ATLAS_MAX_COST_USD="0.25")
    assert (s.max_tool_calls, s.max_tokens, s.max_cost_usd) == (10, 50_000, Decimal("0.25"))


def test_each_part_names_what_is_missing_only_when_used():
    s = settings()
    with pytest.raises(SettingsError, match="ATLAS_FOUNDRY_RESOURCE"):
        s.require_model()
    with pytest.raises(SettingsError, match="ATLAS_STORE_HOST, ATLAS_STORE_USER, ATLAS_STORE_PASSWORD"):
        s.store_url()
    with pytest.raises(SettingsError, match="ATLAS_READER_PASSWORD"):
        s.require_sql()


def test_a_pooled_neon_host_is_refused():
    s = settings(ATLAS_STORE_HOST="ep-cool-dev-123-pooler.us-east-2.aws.neon.tech", ATLAS_STORE_USER="u",
                 ATLAS_STORE_PASSWORD="p")
    with pytest.raises(SettingsError, match="POOLED"):
        s.store_url()


def test_the_store_url_is_encoded_and_requires_tls():
    from psycopg.conninfo import conninfo_to_dict
    s = settings(ATLAS_STORE_HOST="ep-dev-123.us-east-2.aws.neon.tech", ATLAS_STORE_USER="atlas_owner",
                 ATLAS_STORE_PASSWORD="p@ss#word%")
    parsed = conninfo_to_dict(s.store_url())
    assert (parsed["password"], parsed["sslmode"], parsed["dbname"]) == ("p@ss#word%", "require", "neondb")


def test_the_vendor_url_is_built_from_the_root_parts_or_used_as_given():
    from psycopg.conninfo import conninfo_to_dict
    built = settings(SHOPLITE_READER_PASSWORD="r@1", POSTGRES_DB="vendordb").vendor_reader_url
    assert conninfo_to_dict(built)["user"] == "shoplite_reader"
    given = "postgresql://shoplite_reader:x@ep-1.neon.tech/vendordb?sslmode=require"
    assert settings(ATLAS_VENDOR_READER_URL=given).vendor_reader_url == given


def test_an_unknown_environment_is_refused():
    with pytest.raises(SettingsError, match="ATLAS_ENVIRONMENT"):
        settings(ATLAS_ENVIRONMENT="staging")


def test_template_placeholders_count_as_not_set():
    s = settings(ATLAS_FOUNDRY_RESOURCE="replace-me", ATLAS_READER_PASSWORD="replace-me",
                 ATLAS_STORE_HOST="replace-me.neon.tech", ATLAS_ADX_CLUSTER_URI="https://<cluster>.kusto.windows.net")
    assert (s.foundry_resource, s.sql_password, s.store_host, s.adx_enabled) == (None, None, None, False)
    with pytest.raises(SettingsError, match="ATLAS_FOUNDRY_RESOURCE"):
        s.require_model()


def test_a_real_password_with_angle_brackets_is_kept():
    assert settings(ATLAS_READER_PASSWORD="Pa<ss>w0rd!").sql_password == "Pa<ss>w0rd!"
