"""Atlas's settings, read once into one object.

Layered like every component (tools/envconfig.py): real environment variables
> atlas/.env if present > the repo's root .env. Locally the root .env is
enough; a hosted Atlas (Phase 7) gets its own file with LOAD_ROOT_ENV=false.

Nothing is required just to load the settings: each part (the model, the
store, SQL Server, Log Analytics, ADX, the vendor) is checked when it's USED,
with a message naming the missing variable. So unit tests, `atlas show`, or a
tool that doesn't need the model all work with a partial .env.

No model API key exists anywhere: Atlas signs in to Foundry with Microsoft
Entra ID (DefaultAzureCredential: your `az login` locally).
"""

import os
import sys
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

ATLAS_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = ATLAS_DIR.parent
sys.path.insert(0, str(REPO_ROOT / "tools"))
from envconfig import load_layers, postgres_url, setting, vendor_url  # noqa: E402

# The local defaults. Production values come from the hosted Atlas's own .env (Phase 7).
DEFAULT_MODEL = "claude-sonnet-5-5"            # Foundry's deployment name defaults to the model ID
# ADX database by environment: locally the test database the local collector feeds, never history.
DEFAULT_ADX_DATABASE = {"local": "shoplite_dev", "prod": "shoplite"}
# The ShopLite_Diagnostics session's files (server/jobs/sql/010_server_settings_and_xe.sql).
DEFAULT_XE_FILES = {"local": "/var/opt/mssql/xe/ShopLite_Diagnostics*.xel",
                    "prod": "F:\\XE\\ShopLite_Diagnostics*.xel"}
DEFAULT_MAX_TOOL_CALLS = 40
DEFAULT_MAX_TOKENS = 300_000
DEFAULT_MAX_COST_USD = Decimal("1.00")
# The team (Phase 7): one budget per incident, shares per agent.
DEFAULT_TEAM = {"ATLAS_TEAM_MAX_TOOL_CALLS": 80, "ATLAS_TEAM_MAX_TOKENS": 600_000,
                "ATLAS_TEAM_MAX_COST_USD": Decimal("2.00"), "ATLAS_SPECIALIST_MAX_TOOL_CALLS": 15,
                "ATLAS_SPECIALIST_MAX_COST_USD": Decimal("0.40"), "ATLAS_AUDITOR_MAX_COST_USD": Decimal("0.20"),
                "ATLAS_SCRIBE_MAX_COST_USD": Decimal("0.15")}
# The service (Phase 7 A6): which alerts wake Atlas. Rule names as in observability/alerts/;
# every other alert stays email-only. Not Sev1: those rules are cost alerts (decision 15).
DEFAULT_WAKE_SEVERITIES = ("Sev2",)
DEFAULT_WAKE_RULES = ("shoplite-sql-blocking", "shoplite-sql-deadlocks", "shoplite-ops-etl-failed",
                      "shoplite-sql-job-failed")
# How atlas-api checks who calls its webhook: Entra (the action group's secure webhook) in
# production; a shared token locally (no Entra app needed to test).
DEFAULT_WEBHOOK_AUTH = {"local": "token", "prod": "entra"}
# The app role the secure-webhook script creates and gives the action group (observability/alerts/action-group.md).
DEFAULT_WEBHOOK_ROLE = "ActionGroupsSecureWebhook"
# When the worker polls (decision 14): the VM's business hours (the Logic Apps start it at
# 13:00 and deallocate it at 23:00 UTC, weekdays), every 15 minutes: each poll keeps Neon's
# compute awake for its ~5-minute idle suspend, so it sleeps about two thirds of business
# hours, and an alert waits at most 15 minutes.
DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DEFAULT_WORKER_DAYS = (0, 1, 2, 3, 4)
DEFAULT_WORKER_HOURS = "12:55-23:05"
DEFAULT_WORKER_POLL_SECONDS = 900


class SettingsError(Exception):
    """A setting is missing or invalid. The message names the variable."""


@dataclass(frozen=True)
class Settings:
    environment: str                    # "local" or "prod": where the investigated system is

    # The model (Claude on Microsoft Foundry, Anthropic's Messages API)
    foundry_resource: str | None        # the Foundry resource name: https://<resource>.services.ai.azure.com/anthropic/
    model_deployment: str               # passed as `model`: the DEPLOYMENT name, not necessarily the model ID
    model_id: str                       # the model behind it, for pricing (atlas/common/store/cost.py)
    price_multiplier: Decimal           # 1.0; 1.1 for a US Data Zone Standard deployment

    # SQL Server, as atlas_reader
    sql_host: str
    sql_port: int
    sql_user: str
    sql_password: str | None
    sql_trust_certificate: bool
    xe_file_pattern: str                # the Extended Events files, as SQL Server sees them (its own path)

    # The Atlas store (Neon Postgres, project atlas-store: branch "dev" locally, "production" in
    # production). The DIRECT endpoint, never the pooled "-pooler" one (store_url refuses it).
    store_host: str | None
    store_port: int
    store_database: str
    store_user: str | None
    store_password: str | None
    store_sslmode: str

    # Log Analytics: None = the tools are OFF (locally: no local workspace, and
    # production's data would send a local investigation the wrong way)
    la_workspace_id: str | None

    # ADX (query URI, not the collector's ingest- URI)
    adx_cluster_uri: str | None
    adx_database: str

    # The vendor's Postgres, as the read-only shoplite_reader
    vendor_reader_url: str | None

    # knowledge/ files the knowledge tools skip (relative paths), e.g. to measure an
    # investigation without the diagnostic notes (Phase 9)
    knowledge_exclude: tuple[str, ...]

    # Budgets per investigation: the first one reached stops it (marked incomplete).
    # These are the single investigator's (atlas investigate --single, Phase 6).
    max_tool_calls: int
    max_tokens: int
    max_cost_usd: Decimal

    # The team's (Phase 7): one budget per INCIDENT, shared by every agent, with a cap per
    # specialist call, and shares reserved for the auditor and the scribe.
    team_max_tool_calls: int = DEFAULT_TEAM["ATLAS_TEAM_MAX_TOOL_CALLS"]
    team_max_tokens: int = DEFAULT_TEAM["ATLAS_TEAM_MAX_TOKENS"]
    team_max_cost_usd: Decimal = DEFAULT_TEAM["ATLAS_TEAM_MAX_COST_USD"]
    specialist_max_tool_calls: int = DEFAULT_TEAM["ATLAS_SPECIALIST_MAX_TOOL_CALLS"]
    specialist_max_cost_usd: Decimal = DEFAULT_TEAM["ATLAS_SPECIALIST_MAX_COST_USD"]
    auditor_max_cost_usd: Decimal = DEFAULT_TEAM["ATLAS_AUDITOR_MAX_COST_USD"]
    scribe_max_cost_usd: Decimal = DEFAULT_TEAM["ATLAS_SCRIBE_MAX_COST_USD"]
    # Incident memory (Phase 7): read with similar_past_incidents, written from approved
    # diagnoses. Off for evaluation runs (Phase 9); recorded on every investigation.
    memory_enabled: bool = True

    # ---- the service (Phase 7 B3): atlas-api and atlas-worker ----
    webhook_auth: str = "token"                     # "entra" or "token"
    webhook_token: str | None = None                # ATLAS_WEBHOOK_TOKEN (auth "token")
    entra_tenant_id: str | None = None              # ATLAS_ENTRA_TENANT_ID (auth "entra")
    webhook_audiences: tuple[str, ...] = ()         # the Atlas API app's client ID and/or App ID URI
    webhook_role: str | None = DEFAULT_WEBHOOK_ROLE  # None: no role check
    read_token: str | None = None                   # ATLAS_READ_TOKEN: the read API's bearer token
    wake_severities: tuple[str, ...] = DEFAULT_WAKE_SEVERITIES
    wake_rules: tuple[str, ...] = DEFAULT_WAKE_RULES
    worker_enabled: bool = True                     # the kill switch: false = start no new investigation
    worker_poll_seconds: int = DEFAULT_WORKER_POLL_SECONDS
    worker_days: tuple[int, ...] = DEFAULT_WORKER_DAYS      # UTC weekdays it polls on, Monday = 0
    worker_hours: tuple[int, int] | None = (12 * 60 + 55, 23 * 60 + 5)   # UTC minutes [start, end); None: all day
    # An 'investigating' incident claimed longer ago than this was abandoned: just over the job's
    # 30-minute replicaTimeout, after which the platform has stopped the run.
    worker_stale_minutes: int = 35
    # ADX as the app registration app-atlas-reader (hosted; the free cluster can't grant a managed
    # identity). All three or none; none = the shared Azure login.
    adx_tenant_id: str | None = None
    adx_client_id: str | None = None
    adx_client_secret: str | None = None

    # ---- the dashboard (Phase 8) ----
    write_token: str | None = None                  # ATLAS_WRITE_TOKEN: decisions, "Investigate now", chat
    manual_per_day: int = 5                         # "Investigate now" per UTC day (each may spend a team budget)
    chat_message_max_cost_usd: Decimal = Decimal("0.10")
    chat_conversation_max_cost_usd: Decimal = Decimal("0.50")
    # The Assistant's wall clock: below Vercel's function limit (Hobby: 300 s, 2026-12-10) with room for
    # the dashboard's own wait (110 s) and its route's maxDuration (120 s).
    chat_timeout_seconds: int = 90
    chat_max_rounds: int = 4                        # tool rounds before the answer is forced

    # ---- each part, checked when used ----
    def require_model(self) -> None:
        if not self.foundry_resource:
            raise SettingsError("ATLAS_FOUNDRY_RESOURCE is not set (the Foundry resource name; root .env)")

    def store_url(self) -> str:
        missing = [name for name, value in (("ATLAS_STORE_HOST", self.store_host),
                                            ("ATLAS_STORE_USER", self.store_user),
                                            ("ATLAS_STORE_PASSWORD", self.store_password)) if not value]
        if missing:
            raise SettingsError(f"The Atlas store isn't configured: set {', '.join(missing)} (root .env)")
        if "-pooler" in self.store_host:
            raise SettingsError(
                f"ATLAS_STORE_HOST is Neon's POOLED endpoint ({self.store_host}). Use the direct one (the same "
                "host without '-pooler'; Neon -> Connect -> Connection pooling off): psycopg prepares "
                "statements on the server, and migrations need a session, which the pooler doesn't keep.")
        return postgres_url(self.store_user, self.store_password, self.store_host, self.store_port,
                            self.store_database, sslmode=self.store_sslmode)

    def require_sql(self) -> None:
        if not self.sql_password:
            raise SettingsError("ATLAS_READER_PASSWORD is not set (the atlas_reader login's password; root .env)")

    @property
    def log_analytics_enabled(self) -> bool:
        return bool(self.la_workspace_id)

    @property
    def adx_enabled(self) -> bool:
        return bool(self.adx_cluster_uri)

    def adx_app(self) -> tuple[str, str, str] | None:
        """(tenant, client ID, secret) for app-atlas-reader, or None to use the shared login."""
        parts = {"ATLAS_ADX_TENANT_ID": self.adx_tenant_id, "ATLAS_ADX_CLIENT_ID": self.adx_client_id,
                 "ATLAS_ADX_CLIENT_SECRET": self.adx_client_secret}
        if not any(parts.values()):
            return None
        missing = [name for name, value in parts.items() if not value]
        if missing:
            raise SettingsError(f"ADX's app registration is half configured: set {', '.join(missing)} too "
                                "(or none of the three, to use your Azure login)")
        return self.adx_tenant_id, self.adx_client_id, self.adx_client_secret


def _value(name: str, environ, default: str | None = None, secret: bool = False) -> str | None:
    """A setting, with .env.example's placeholders counted as NOT set: a copied
    template should say "missing", not fail later. For a secret only the exact
    "replace-me" counts (a real password may well contain "<")."""
    value = setting(name, environ=environ)
    if value is None or value == "replace-me":
        return default
    if not secret and ("<" in value or value.startswith("replace-me.")):
        return default
    return value


def _int(name: str, default: int, environ) -> int:
    raw = setting(name, environ=environ)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise SettingsError(f"{name} must be a whole number, found '{raw}'") from None
    if value <= 0:
        raise SettingsError(f"{name} must be greater than 0, found {value}")
    return value


def _decimal(name: str, default: Decimal, environ) -> Decimal:
    raw = setting(name, environ=environ)
    if raw is None:
        return default
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise SettingsError(f"{name} must be a number, found '{raw}'") from None
    if value <= 0:
        raise SettingsError(f"{name} must be greater than 0, found {value}")
    return value


def _flag(name: str, fallback: str, default: str, environ) -> bool:
    value = (setting(name, fallback, default=default, environ=environ) or "").lower()
    if value not in ("true", "false"):
        raise SettingsError(f"{name} must be true or false, found '{value}'")
    return value == "true"


def _on_off(name: str, default: str, environ) -> bool:
    value = (setting(name, default=default, environ=environ) or "").lower()
    if value not in ("on", "off"):
        raise SettingsError(f"{name} must be on or off, found '{value}'")
    return value == "on"


def _list(name: str, default: tuple[str, ...], environ) -> tuple[str, ...]:
    """A comma-separated list. Unset or empty: the default; "none": an empty list."""
    raw = setting(name, environ=environ)
    if raw is None:
        return default
    if raw.strip().lower() == "none":
        return ()
    return tuple(p.strip() for p in raw.split(",") if p.strip())


def load_settings(environ=None, load_files: bool = True) -> Settings:
    """Read the settings. environ: a dict instead of os.environ (tests).
    load_files=False: read only `environ`, no .env file at all (unit tests)."""
    if load_files:
        load_layers(ATLAS_DIR, environ=environ)
    env = os.environ if environ is None else environ

    environment = (setting("ATLAS_ENVIRONMENT", default="local", environ=env) or "").lower()
    if environment not in ("local", "prod"):
        raise SettingsError(f"ATLAS_ENVIRONMENT must be local or prod, found '{environment}'")

    deployment = setting("ATLAS_MODEL_DEPLOYMENT", default=DEFAULT_MODEL, environ=env)
    return Settings(
        environment=environment,
        foundry_resource=_value("ATLAS_FOUNDRY_RESOURCE", env),
        model_deployment=deployment,
        # The model behind the deployment: the same name unless you named the deployment differently.
        model_id=setting("ATLAS_MODEL_ID", default=deployment, environ=env),
        price_multiplier=_decimal("ATLAS_PRICE_MULTIPLIER", Decimal("1.0"), env),
        sql_host=setting("ATLAS_SQL_HOST", default="localhost", environ=env),
        sql_port=_int("ATLAS_SQL_PORT", 1433, env),
        sql_user="atlas_reader",            # fixed on purpose: Atlas never connects as anyone else
        sql_password=_value("ATLAS_READER_PASSWORD", env, secret=True),
        # Local default true (the container's self-signed certificate), like the ETL and collector.
        sql_trust_certificate=_flag("ATLAS_SQL_TRUST_SERVER_CERTIFICATE", "SQL_TRUST_SERVER_CERTIFICATE", "true", env),
        # The path is SQL SERVER's, not this machine's: the container's locally, F:\XE on the VM.
        xe_file_pattern=setting("ATLAS_XE_FILE_PATTERN", default=DEFAULT_XE_FILES[environment], environ=env),
        store_host=_value("ATLAS_STORE_HOST", env),
        store_port=_int("ATLAS_STORE_PORT", 5432, env),
        store_database=setting("ATLAS_STORE_DB", default="neondb", environ=env),   # Neon's default database
        store_user=_value("ATLAS_STORE_USER", env),
        store_password=_value("ATLAS_STORE_PASSWORD", env, secret=True),
        store_sslmode=setting("ATLAS_STORE_SSLMODE", default="require", environ=env),   # Neon requires TLS
        la_workspace_id=_value("ATLAS_LA_WORKSPACE_ID", env),
        adx_cluster_uri=_value("ATLAS_ADX_CLUSTER_URI", env),
        adx_database=setting("ATLAS_ADX_DATABASE", default=DEFAULT_ADX_DATABASE[environment], environ=env),
        # Neon's URL as given in production; locally built from the root .env's parts (encoded).
        vendor_reader_url=vendor_url("reader", explicit="ATLAS_VENDOR_READER_URL", environ=env),
        # Comma-separated paths relative to knowledge/, e.g. runbooks/diagnostic-notes.md
        knowledge_exclude=tuple(p.strip().strip("/") for p in
                                (setting("ATLAS_KNOWLEDGE_EXCLUDE", default="", environ=env) or "").split(",")
                                if p.strip()),
        max_tool_calls=_int("ATLAS_MAX_TOOL_CALLS", DEFAULT_MAX_TOOL_CALLS, env),
        max_tokens=_int("ATLAS_MAX_TOKENS", DEFAULT_MAX_TOKENS, env),
        max_cost_usd=_decimal("ATLAS_MAX_COST_USD", DEFAULT_MAX_COST_USD, env),
        team_max_tool_calls=_int("ATLAS_TEAM_MAX_TOOL_CALLS", DEFAULT_TEAM["ATLAS_TEAM_MAX_TOOL_CALLS"], env),
        team_max_tokens=_int("ATLAS_TEAM_MAX_TOKENS", DEFAULT_TEAM["ATLAS_TEAM_MAX_TOKENS"], env),
        team_max_cost_usd=_decimal("ATLAS_TEAM_MAX_COST_USD", DEFAULT_TEAM["ATLAS_TEAM_MAX_COST_USD"], env),
        specialist_max_tool_calls=_int("ATLAS_SPECIALIST_MAX_TOOL_CALLS",
                                       DEFAULT_TEAM["ATLAS_SPECIALIST_MAX_TOOL_CALLS"], env),
        specialist_max_cost_usd=_decimal("ATLAS_SPECIALIST_MAX_COST_USD",
                                         DEFAULT_TEAM["ATLAS_SPECIALIST_MAX_COST_USD"], env),
        auditor_max_cost_usd=_decimal("ATLAS_AUDITOR_MAX_COST_USD", DEFAULT_TEAM["ATLAS_AUDITOR_MAX_COST_USD"], env),
        scribe_max_cost_usd=_decimal("ATLAS_SCRIBE_MAX_COST_USD", DEFAULT_TEAM["ATLAS_SCRIBE_MAX_COST_USD"], env),
        memory_enabled=_on_off("ATLAS_MEMORY", "on", env),
        webhook_auth=_webhook_auth(environment, env),
        webhook_token=_value("ATLAS_WEBHOOK_TOKEN", env, secret=True),
        entra_tenant_id=_value("ATLAS_ENTRA_TENANT_ID", env),
        webhook_audiences=_list("ATLAS_WEBHOOK_AUDIENCE", (), env),
        # "none" turns the role check off (only if a real token turns out to carry no roles claim).
        webhook_role=(lambda r: None if r.lower() == "none" else r)(
            setting("ATLAS_WEBHOOK_ROLE", default=DEFAULT_WEBHOOK_ROLE, environ=env) or "none"),
        read_token=_value("ATLAS_READ_TOKEN", env, secret=True),
        wake_severities=_list("ATLAS_WAKE_SEVERITIES", DEFAULT_WAKE_SEVERITIES, env),
        wake_rules=_list("ATLAS_WAKE_RULES", DEFAULT_WAKE_RULES, env),
        worker_enabled=_flag("ATLAS_WORKER_ENABLED", "ATLAS_WORKER_ENABLED", "true", env),
        worker_poll_seconds=_int("ATLAS_WORKER_POLL_SECONDS", DEFAULT_WORKER_POLL_SECONDS, env),
        worker_days=_days(setting("ATLAS_WORKER_DAYS", default="mon,tue,wed,thu,fri", environ=env)),
        worker_hours=_hours(setting("ATLAS_WORKER_HOURS", default=DEFAULT_WORKER_HOURS, environ=env)),
        worker_stale_minutes=_int("ATLAS_WORKER_STALE_MINUTES", 35, env),
        adx_tenant_id=_value("ATLAS_ADX_TENANT_ID", env),
        adx_client_id=_value("ATLAS_ADX_CLIENT_ID", env),
        adx_client_secret=_value("ATLAS_ADX_CLIENT_SECRET", env, secret=True),
        write_token=_value("ATLAS_WRITE_TOKEN", env, secret=True),
        manual_per_day=_int("ATLAS_MANUAL_PER_DAY", 5, env),
        chat_message_max_cost_usd=_decimal("ATLAS_CHAT_MESSAGE_MAX_COST_USD", Decimal("0.10"), env),
        chat_conversation_max_cost_usd=_decimal("ATLAS_CHAT_CONVERSATION_MAX_COST_USD", Decimal("0.50"), env),
        chat_timeout_seconds=_int("ATLAS_CHAT_TIMEOUT_SECONDS", 90, env),
        chat_max_rounds=_int("ATLAS_CHAT_MAX_ROUNDS", 4, env),
    )


def _days(raw: str) -> tuple[int, ...]:
    """ATLAS_WORKER_DAYS: "mon,tue,..." or "all"."""
    if raw.strip().lower() == "all":
        return tuple(range(7))
    names = [d.strip().lower()[:3] for d in raw.split(",") if d.strip()]
    unknown = [d for d in names if d not in DAY_NAMES]
    if unknown or not names:
        raise SettingsError(f"ATLAS_WORKER_DAYS must be day names like mon,tue,wed or all, found '{raw}'")
    return tuple(sorted({DAY_NAMES.index(d) for d in names}))


def _hours(raw: str) -> tuple[int, int] | None:
    """ATLAS_WORKER_HOURS: "HH:MM-HH:MM" in UTC (end not included), or "always"."""
    if raw.strip().lower() == "always":
        return None
    try:
        start, end = (part.strip() for part in raw.split("-"))
        minutes = [int(t.split(":")[0]) * 60 + int(t.split(":")[1]) for t in (start, end)]
    except (ValueError, IndexError):
        minutes = None
    if not minutes or not all(0 <= m <= 24 * 60 for m in minutes) or minutes[0] >= minutes[1]:
        raise SettingsError(f"ATLAS_WORKER_HOURS must be HH:MM-HH:MM in UTC, start before end "
                            f"(or always), found '{raw}'")
    return minutes[0], minutes[1]


def _webhook_auth(environment: str, env) -> str:
    value = (setting("ATLAS_WEBHOOK_AUTH", default=DEFAULT_WEBHOOK_AUTH[environment], environ=env) or "").lower()
    if value not in ("entra", "token"):
        raise SettingsError(f"ATLAS_WEBHOOK_AUTH must be entra or token, found '{value}'")
    return value
