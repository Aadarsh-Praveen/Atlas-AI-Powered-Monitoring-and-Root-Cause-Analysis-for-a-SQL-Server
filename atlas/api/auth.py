"""Who may call atlas-api (Phase 7, A6 and A7).

The webhook, two ways (ATLAS_WEBHOOK_AUTH):
  entra  production. The action group's SECURE webhook sends an Entra access token
         (Authorization: Bearer ...), issued to Azure Monitor's own service principal
         ("AZNS AAD Webhook") for the Atlas API app registration. We check its signature
         against the tenant's published keys, its expiry, audience, issuer, and app role.
  token  a shared secret, in the X-Atlas-Webhook-Token header (local testing with curl) or
         in the URL's query string, ?token=... (decision 18: the production FALLBACK, because a
         plain action-group webhook can't send headers; Microsoft: credentials go "through the
         URI"). Weaker than Entra: a URL is stored in the action group and can end up in logs,
         so the image runs uvicorn without its access log, and atlas-api never logs URLs.
The read API: a bearer token (ATLAS_READ_TOKEN). The write endpoints (Phase 8: decisions,
"Investigate now", chat): their own bearer token (ATLAS_WRITE_TOKEN), held only by the dashboard's
server, which signs people in with Entra and passes who they are (X-Atlas-User). The read token
never opens a write endpoint, and the write token never opens a read one.

What Microsoft documents and what it doesn't: the action-groups page documents the app
registration, the app role and the service principal, but NOT the token's claims. The
audience, issuer and roles checks below follow Entra's usual access tokens for an app
role given to an application. Confirm them with the first real alert (the B4 guide says how);
ATLAS_WEBHOOK_ROLE=none turns the role check off if the token turns out to carry none.
"""

from __future__ import annotations

import hmac

import jwt

TOKEN_HEADER = "X-Atlas-Webhook-Token"
TOKEN_QUERY = "token"


class Unauthorized(Exception):
    """The caller isn't allowed. The message is logged, never returned in detail."""


class NotConfigured(Exception):
    """A setting the chosen check needs is missing: the server's fault, not the caller's."""


def same_secret(given: str | None, expected: str) -> bool:
    """Constant-time comparison: the time taken doesn't reveal how much of a guess was right."""
    return given is not None and hmac.compare_digest(given.encode(), expected.encode())


def bearer(authorization: str | None) -> str | None:
    if authorization and authorization[:7].lower() == "bearer ":
        return authorization[7:].strip() or None
    return None


def issuers(tenant_id: str) -> list[str]:
    """Entra's two issuer forms: v1.0 tokens (the default for an app registration) and v2.0."""
    return [f"https://sts.windows.net/{tenant_id}/", f"https://login.microsoftonline.com/{tenant_id}/v2.0"]


def jwks_url(tenant_id: str) -> str:
    return f"https://login.microsoftonline.com/{tenant_id}/discovery/v2.0/keys"


def unverified(token: str) -> str:
    """The claims a refusal log needs (decision 12: the first real alert shows what Azure Monitor
    sends). Read WITHOUT checking the signature, so only for the log: never trusted, and the token
    itself is never logged."""
    try:
        claims = jwt.decode(token, options={"verify_signature": False})
    except jwt.PyJWTError:
        return "unreadable token"
    return f"aud={claims.get('aud')!r}, iss={claims.get('iss')!r}, roles={claims.get('roles')!r}"


class WebhookAuth:
    """Checks one webhook request. keys: anything with get_signing_key_from_jwt (a
    PyJWKClient in production, which caches the keys; a fake in tests)."""

    def __init__(self, settings, keys=None):
        self.settings = settings
        self._keys = keys

    def keys(self):
        if self._keys is None:
            self._keys = jwt.PyJWKClient(jwks_url(self.settings.entra_tenant_id))
        return self._keys

    def check(self, headers, query=None) -> dict:
        """Returns what we know about the caller; raises Unauthorized or NotConfigured.
        query: the URL's query parameters (token mode only)."""
        s = self.settings
        if s.webhook_auth == "token":
            if not s.webhook_token:
                raise NotConfigured("ATLAS_WEBHOOK_AUTH=token but ATLAS_WEBHOOK_TOKEN is not set")
            given = headers.get(TOKEN_HEADER) or (query or {}).get(TOKEN_QUERY)
            if not same_secret(given, s.webhook_token):
                raise Unauthorized(f"missing or wrong token ({TOKEN_HEADER} header or ?{TOKEN_QUERY}=)")
            return {"auth": "token"}

        if not s.entra_tenant_id or not s.webhook_audiences:
            raise NotConfigured("ATLAS_WEBHOOK_AUTH=entra needs ATLAS_ENTRA_TENANT_ID and ATLAS_WEBHOOK_AUDIENCE")
        token = bearer(headers.get("authorization"))
        if token is None:
            raise Unauthorized("no bearer token")
        try:
            key = self.keys().get_signing_key_from_jwt(token)
            claims = jwt.decode(token, key.key, algorithms=["RS256"], audience=list(s.webhook_audiences),
                                issuer=issuers(s.entra_tenant_id),
                                options={"require": ["exp", "iat", "aud", "iss"]})
        except jwt.PyJWTError as error:            # bad signature, expired, wrong audience or issuer, unknown key
            raise Unauthorized(f"token rejected: {type(error).__name__}: {error} ({unverified(token)})") from None
        if s.webhook_role and s.webhook_role not in (claims.get("roles") or []):
            raise Unauthorized(f"token has no {s.webhook_role!r} role (roles={claims.get('roles')!r})")
        return {"auth": "entra", "appid": claims.get("appid") or claims.get("azp"), "oid": claims.get("oid")}


def check_read_token(settings, authorization: str | None) -> None:
    if not settings.read_token:
        raise NotConfigured("ATLAS_READ_TOKEN is not set: the read API is off")
    if not same_secret(bearer(authorization), settings.read_token):
        raise Unauthorized("missing or wrong read token")


USER_HEADER = "X-Atlas-User"
MAX_USER_CHARS = 200


def check_write_token(settings, authorization: str | None, user: str | None) -> str:
    """The dashboard's write access: its token, and the signed-in person's name. Returns the name."""
    if not settings.write_token:
        raise NotConfigured("ATLAS_WRITE_TOKEN is not set: the write endpoints are off")
    if not same_secret(bearer(authorization), settings.write_token):
        raise Unauthorized("missing or wrong write token")
    user = (user or "").strip()
    if not user or len(user) > MAX_USER_CHARS:
        raise Unauthorized(f"the {USER_HEADER} header must name the signed-in person")
    return user
