"""Unit tests for atlas-api (Phase 7 B3): the webhook's caller checks (token and Entra),
parsing and status codes, and the read API. A fake store and locally made keys and
tokens: no Postgres, no Entra, no .env.

Needs the service packages (fastapi, PyJWT[crypto], httpx2 from atlas/requirements.txt);
skipped until they're installed.

    atlas/.venv/bin/python -m pytest atlas/tests/test_api.py -v     (from the repo root)
"""

import time
from datetime import datetime, timezone
from decimal import Decimal

import pytest

pytest.importorskip("fastapi")
jwt = pytest.importorskip("jwt")
pytest.importorskip("cryptography")

from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from atlas.api import auth  # noqa: E402
from atlas.api.app import create_app  # noqa: E402
from atlas.common.settings import load_settings  # noqa: E402

TENANT = "11111111-2222-3333-4444-555555555555"
AUDIENCE = "api://atlas-api"
WEBHOOK_TOKEN = "test-webhook-token-0123456789"
READ_TOKEN = "test-read-token-0123456789"


def settings(**env):
    base = {"ATLAS_WEBHOOK_TOKEN": WEBHOOK_TOKEN, "ATLAS_READ_TOKEN": READ_TOKEN}
    return load_settings(environ={**base, **env}, load_files=False)


def payload(rule="shoplite-sql-blocking", severity="Sev2", condition="Fired", alert_id="a-1"):
    return {"schemaId": "azureMonitorCommonAlertSchema", "data": {"essentials": {
        "alertId": alert_id, "alertRule": rule, "severity": severity, "monitorCondition": condition,
        "firedDateTime": "2026-12-04T14:25:00Z", "description": "Sessions blocked for over 30 seconds"}}}


class FakeBackend:
    """The store, as atlas-api sees it, with the decision logic left to the real alerts.decide()."""

    def __init__(self, fail=None):
        self.received = []
        self.fail = fail

    def receive(self, alert, wakes):
        if self.fail:
            raise self.fail
        self.received.append((alert, wakes))
        return ("queued" if wakes else "ignored"), (1 if wakes else None)

    def incidents(self, limit, status=None, since=None, until=None):
        return [{"incident_id": 1, "status": "queued", "created_at": datetime(2026, 12, 4, tzinfo=timezone.utc)}]

    def investigations(self, limit):
        return [{"investigation_id": 3, "cost_usd": Decimal("0.19"), "limit": limit}]

    def investigation(self, investigation_id):
        if investigation_id != 3:
            return None, []
        row = {"investigation_id": 3, "status": "completed", "stop_reason": "diagnosed", "symptom": "slow checkout",
               "environment": "prod", "window_start": datetime(2026, 12, 4, 13, 25, tzinfo=timezone.utc),
               "window_end": datetime(2026, 12, 4, 14, 40, tzinfo=timezone.utc), "tool_calls": 6, "tokens": 74481,
               "cost_usd": Decimal("0.19"), "diagnosis": None}
        return row, []


def client(backend=None, keys=None, **env):
    s = settings(**env)
    backend = backend or FakeBackend()
    app = create_app(s, backend, auth.WebhookAuth(s, keys=keys))
    return TestClient(app), backend


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------
def test_health_needs_no_store_and_no_token():
    c, backend = client(backend=FakeBackend(fail=RuntimeError("the store must not be touched")))
    r = c.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"


def test_no_docs_are_published():
    c, _ = client()
    assert c.get("/docs").status_code == 404 and c.get("/openapi.json").status_code == 404


# ---------------------------------------------------------------------------
# The webhook, token mode (local)
# ---------------------------------------------------------------------------
def post(c, body, token=WEBHOOK_TOKEN, **kwargs):
    headers = {auth.TOKEN_HEADER: token} if token else {}
    return c.post("/alerts", json=body, headers=headers, **kwargs)


def test_an_alert_with_the_right_token_is_queued():
    c, backend = client()
    r = post(c, payload())
    assert r.status_code == 202 and r.json() == {"action": "queued", "incident_id": 1}
    alert, wakes = backend.received[0]
    assert alert.rule == "shoplite-sql-blocking" and wakes is True


def test_an_email_only_alert_is_received_but_does_not_wake_atlas():
    c, backend = client()
    r = post(c, payload(rule="shoplite-ops-vendor-feed-stale", severity="Sev3"))
    assert r.status_code == 202 and r.json()["action"] == "ignored"
    assert backend.received[0][1] is False


@pytest.mark.parametrize("token", [None, "wrong", WEBHOOK_TOKEN + "x", ""])
def test_a_missing_or_wrong_token_is_refused(token):
    c, backend = client()
    r = post(c, payload(), token=token)
    assert r.status_code == 401 and backend.received == []
    assert WEBHOOK_TOKEN not in r.text


def test_token_mode_without_a_token_configured_is_a_server_error_not_an_open_door():
    c, backend = client(ATLAS_WEBHOOK_TOKEN="replace-me")
    r = post(c, payload(), token="replace-me")
    assert r.status_code == 500 and backend.received == []


def test_the_fallback_token_in_the_query_string():
    c, backend = client()
    assert c.post(f"/alerts?token={WEBHOOK_TOKEN}", json=payload()).status_code == 202
    assert c.post("/alerts?token=wrong", json=payload()).status_code == 401
    assert len(backend.received) == 1


def test_entra_mode_ignores_a_query_string_token():
    c, backend = entra_client()
    assert c.post(f"/alerts?token={WEBHOOK_TOKEN}", json=payload()).status_code == 401


def test_bodies_that_are_not_alerts():
    c, _ = client()
    assert post(c, {"hello": "world"}).status_code == 400
    r = c.post("/alerts", content=b"{not json", headers={auth.TOKEN_HEADER: WEBHOOK_TOKEN})
    assert r.status_code == 400
    r = c.post("/alerts", content=b"x" * 1_000_001, headers={auth.TOKEN_HEADER: WEBHOOK_TOKEN})
    assert r.status_code == 413


def test_the_caller_is_checked_before_the_body_is_read():
    c, _ = client()
    r = c.post("/alerts", content=b"{not json", headers={auth.TOKEN_HEADER: "wrong"})
    assert r.status_code == 401                  # not 400: strangers learn nothing about what we accept


def test_a_store_outage_answers_503_so_azure_monitor_retries():
    import psycopg
    c, _ = client(backend=FakeBackend(fail=psycopg.OperationalError("connection refused")))
    assert post(c, payload()).status_code == 503


# ---------------------------------------------------------------------------
# The webhook, Entra mode (production: the action group's secure webhook)
# ---------------------------------------------------------------------------
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class FakeKeys:
    """Stands in for PyJWKClient: the tenant's published signing key."""

    def get_signing_key_from_jwt(self, token):
        return type("Key", (), {"key": KEY.public_key()})()


def entra_token(key=KEY, **overrides):
    now = int(time.time())
    claims = {"aud": AUDIENCE, "iss": f"https://sts.windows.net/{TENANT}/", "iat": now, "nbf": now,
              "exp": now + 3600, "appid": "461e8683-5575-4561-ac7f-899cc907d62a", "oid": "sp-object-id",
              "roles": ["ActionGroupsSecureWebhook"]}
    claims.update(overrides)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "test"})


def entra_client(**env):
    return client(keys=FakeKeys(), ATLAS_WEBHOOK_AUTH="entra", ATLAS_ENTRA_TENANT_ID=TENANT,
                  ATLAS_WEBHOOK_AUDIENCE=AUDIENCE, **env)


def post_bearer(c, token):
    return c.post("/alerts", json=payload(), headers={"Authorization": f"Bearer {token}"})


def test_a_valid_entra_token_is_accepted_v1_and_v2_issuers():
    c, backend = entra_client()
    assert post_bearer(c, entra_token()).status_code == 202
    v2 = entra_token(iss=f"https://login.microsoftonline.com/{TENANT}/v2.0")
    assert post_bearer(c, v2).status_code == 202
    assert len(backend.received) == 2


@pytest.mark.parametrize("token", [
    entra_token(key=OTHER_KEY),                                          # not signed by the tenant
    entra_token(exp=int(time.time()) - 600, iat=int(time.time()) - 4000),  # expired
    entra_token(aud="api://some-other-api"),                             # meant for another API
    entra_token(iss="https://sts.windows.net/99999999-0000-0000-0000-000000000000/"),   # another tenant
    entra_token(roles=["SomethingElse"]),                                # no webhook role
    entra_token(roles=None),
    entra_token(exp=None),                                               # no expiry at all
])
def test_bad_entra_tokens_are_refused(token):
    c, backend = entra_client()
    assert post_bearer(c, token).status_code == 401 and backend.received == []


def test_entra_mode_ignores_the_shared_token():
    c, backend = entra_client()
    assert post(c, payload()).status_code == 401


def test_the_role_check_can_be_turned_off():
    c, _ = entra_client(ATLAS_WEBHOOK_ROLE="none")
    assert post_bearer(c, entra_token(roles=None)).status_code == 202


def test_entra_mode_without_tenant_or_audience_is_a_server_error():
    c, _ = client(keys=FakeKeys(), ATLAS_WEBHOOK_AUTH="entra")
    assert post_bearer(c, entra_token()).status_code == 500


# ---------------------------------------------------------------------------
# The read API
# ---------------------------------------------------------------------------
def read(c, path, token=READ_TOKEN):
    return c.get(path, headers={"Authorization": f"Bearer {token}"} if token else {})


@pytest.mark.parametrize("path", ["/incidents", "/investigations", "/investigations/3", "/investigations/3/report"])
def test_the_read_api_needs_the_read_token(path):
    c, _ = client()
    assert read(c, path, token=None).status_code == 401
    assert read(c, path, token=WEBHOOK_TOKEN).status_code == 401       # the webhook's token doesn't open it
    assert read(c, path).status_code == 200


def test_the_read_api_is_off_without_a_read_token():
    c, _ = client(ATLAS_READ_TOKEN="replace-me")
    assert read(c, "/incidents", token="replace-me").status_code == 503


def test_read_endpoints():
    c, _ = client()
    assert read(c, "/incidents").json()[0]["status"] == "queued"
    assert read(c, "/investigations?limit=5000").json()[0]["limit"] == 200      # capped
    assert read(c, "/investigations?limit=abc").status_code == 400
    assert read(c, "/investigations/3").json()["investigation"]["tool_calls"] == 6
    assert read(c, "/investigations/4").status_code == 404
    r = read(c, "/investigations/3/report")
    assert r.headers["content-type"].startswith("text/markdown") and "slow checkout" in r.text


def test_the_read_api_has_no_write_methods():
    c, _ = client()
    for method in ("post", "put", "delete", "patch"):
        assert getattr(c, method)("/investigations/3", headers={"Authorization": f"Bearer {READ_TOKEN}"}) \
            .status_code == 405


def test_a_refused_token_is_explained_in_the_log_without_the_token(caplog):
    c, _ = entra_client()
    token = entra_token(aud="api://some-other-api")
    with caplog.at_level("WARNING", logger="atlas.api"):
        assert post_bearer(c, token).status_code == 401
    assert "aud='api://some-other-api'" in caplog.text and "iss=" in caplog.text
    assert token not in caplog.text
