# The Atlas dashboard on Vercel, with Entra sign-in (Phase 8, B3)

This guide puts `atlas/dashboard/` on Vercel as a second project (the storefront is the first), with
Microsoft Entra ID sign-in limited to your account. You run every step. Decisions behind it: Phase 8
decisions 1–7 (the phase's planning notes; summarised in `docs/00-project-overview.md`).

```
 your browser ──HTTPS──▶ Vercel: atlas-dashboard (Next.js, Node 24)
                              │  sign-in: Entra (app-atlas-dashboard), allow-list of object IDs
                              │  server side only, with ATLAS_READ_TOKEN / ATLAS_WRITE_TOKEN:
                              ▼
                        atlas-api (locally :8001; hosted: ca-atlas-api, Phase 7 Part C)
```

Before you start: the dashboard works locally (`atlas/dashboard/README.md`), and you know your
**tenant ID** (Entra ID → Overview) and **your own object ID** (Entra ID → Users → you → Object ID).

---

## 1. The sign-in app registration (`app-atlas-dashboard`)

1. Entra ID → App registrations → **New registration**:
   - Name `app-atlas-dashboard`.
   - Supported account types: **Single tenant only** (Microsoft's recommendation for apps used only by
     your tenant).
   - Redirect URI: platform **Web**, `http://localhost:3002/api/auth/callback/microsoft-entra-id`
     (local; change the port if you run on another, see the dashboard README).
   - Register. Note the **Application (client) ID**.
2. **Authentication** → Add Redirect URI → **Web** → the production one, once Vercel gives you the
   domain (section 2): `https://<your-dashboard-domain>/api/auth/callback/microsoft-entra-id`.
   Leave "ID tokens (used for implicit and hybrid flows)" **unticked**: Auth.js uses the authorization
   code flow, where the ID token comes from the token endpoint; Microsoft only asks for that setting in
   the hybrid flow (its sign the setting is missing would be an `unsupported_response_type` error).
3. **Certificates & secrets** → Client secrets → **New client secret**, description `vercel`, expiry
   **6 months** (Microsoft recommends less than 12). Copy the value now: it's never shown again. Write
   the expiry date into runbook §23. (Microsoft prefers certificates or federated credentials over
   secrets in production; Auth.js's Entra provider takes a client secret, so the short expiry and the
   rotation step in the runbook are the mitigation.)
4. The issuer for single tenant: `https://login.microsoftonline.com/<tenant-id>/v2.0`.

Only the object IDs you list may use the dashboard, and only from this tenant. Not emails: Microsoft
says `email` and `preferred_username` must not be used for authorization (they can change); it
identifies a user by the object ID (`oid`) and tenant (`tid`).

---

## 2. The Vercel project

1. Vercel → **Add New → Project** → import this GitHub repository (the same one as the storefront).
2. **Root Directory** → **Edit** → `atlas/dashboard`. Framework: Next.js (detected).
3. **Node.js version: 24.x** (Project Settings → Build and Deployment). `package.json` also says
   `"node": "24.x"`, and Vercel lets `engines` override the setting, so both agree. (Vercel's default
   for new projects is 26.x; a range like `>=24` would have meant 26.)
4. **Environment variables** (Project Settings → Environment Variables). Scope them to **Production
   only**, so preview deployments (their URLs differ, and the Entra redirect URI wouldn't match) can't
   reach atlas-api at all. Type **Secret** for secrets: their values can't be read back, only replaced.

   | Name | Value | Type |
   |---|---|---|
   | `AUTH_SECRET` | `openssl rand -base64 33` (a new one, not your local one) | Secret |
   | `AUTH_MICROSOFT_ENTRA_ID_ID` | `app-atlas-dashboard`'s client ID | Config |
   | `AUTH_MICROSOFT_ENTRA_ID_SECRET` | the client secret from 1.3 | Secret |
   | `AUTH_MICROSOFT_ENTRA_ID_ISSUER` | `https://login.microsoftonline.com/<tenant-id>/v2.0` | Config |
   | `ATLAS_ALLOWED_OBJECT_IDS` | your object ID (comma-separated for more people) | Config |
   | `ATLAS_API_URL` | the hosted atlas-api: `https://<API_FQDN>` (Phase 7 guide §8) | Config |
   | `ATLAS_READ_TOKEN` | the same value as ca-atlas-api's `read-token` secret | Secret |
   | `ATLAS_WRITE_TOKEN` | the same value as ca-atlas-api's `write-token` secret (section 3) | Secret |
   | `ATLAS_GRAFANA_URL` | optional: your Grafana dashboards | Config |

   **Never** set `ATLAS_DEV_AUTH_BYPASS` on Vercel: the build refuses to run with it on.
   `AUTH_TRUST_HOST` isn't needed: Auth.js infers it on Vercel.
5. **Deploy**. Note the production domain (e.g. `atlas-dashboard-<you>.vercel.app`) and add its
   redirect URI (1.2). A variable changed later takes effect only after a **Redeploy** (Vercel keeps
   the values a deployment was built with).

Until Phase 7's Part C has a hosted atlas-api, the deployed dashboard has nothing to talk to: deploy
it after that, or expect "atlas-api is unreachable" on every page.

---

## 3. atlas-api's side (hosted)

The dashboard writes (decisions, "Investigate now", chat) with its own token, and the chat runs the
Assistant in atlas-api, which then needs the model. In the Phase 7 guide, §8 ("atlas-api") lists the
extra settings (identity client ID, Foundry, the write token). If ca-atlas-api already exists, add them:

```bash
WRITE_TOKEN=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")
echo "Write token (store it in your password manager, then in Vercel): $WRITE_TOKEN"
az containerapp secret set -g rg-atlas -n ca-atlas-api --secrets write-token="$WRITE_TOKEN"
az containerapp update -g rg-atlas -n ca-atlas-api \
  --set-env-vars ATLAS_WRITE_TOKEN=secretref:write-token AZURE_CLIENT_ID="$ID_ATLAS_CLIENT" \
                 ATLAS_FOUNDRY_RESOURCE=foundry-ai-atlas
```

(`id-atlas` already has Cognitive Services User on `foundry-ai-atlas`, Phase 7 guide §4.) The chat's
answer takes at most 90 s; Container Apps' ingress allows 240 s per request, so it fits.

---

## 4. Checks

| Check | Expect |
|---|---|
| Open the production URL, not signed in | Redirected to `/signin` |
| Sign in with your account | The incidents list |
| Sign in with another account of the tenant (or ask someone) | Back on `/signin`: "This account isn't allowed to use the Atlas dashboard." |
| Incident detail, a decision, a chat question | As locally (Phase 8 Part C); the decision shows your name |
| A preview deployment (push a branch) | No atlas-api variables there: pages say a setting is missing, nothing more |
| `curl -s https://<API_FQDN>/incidents` (no token) | `401`: the API isn't open just because the dashboard is |

---

## Rotating

- **The client secret** (before it expires): a new secret in `app-atlas-dashboard` → replace
  `AUTH_MICROSOFT_ENTRA_ID_SECRET` in Vercel → Redeploy → delete the old secret.
- **The read or write token:** a new value in ca-atlas-api's secret (`az containerapp secret set`) and
  in Vercel's variable, then Redeploy the dashboard. Between the two, the dashboard gets 401s.
- **`AUTH_SECRET`:** replace and Redeploy; everyone signs in again.
- **Someone leaves:** remove their object ID from `ATLAS_ALLOWED_OBJECT_IDS` and Redeploy. The check runs
  on every request, so they're out as soon as the new deployment is live (not when their cookie expires).
