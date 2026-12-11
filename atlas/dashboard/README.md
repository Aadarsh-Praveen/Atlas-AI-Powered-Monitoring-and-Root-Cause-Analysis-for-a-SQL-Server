# atlas/dashboard

The **Atlas dashboard** (Phase 8): where a person sees every incident Atlas handled, checks its
reasoning, records a decision, and asks the Assistant about it. Next.js (App Router) in JavaScript,
on Vercel in production (`atlas/setup/vercel-dashboard.md`).

**It changes nothing.** "Approve", "Reject", "Mark as applied" are records with your name and the time;
"Investigate now" queues work for Atlas, which is read-only; the Assistant answers from stored work.

```
browser ──▶ this app's server (Next.js) ──read token / write token + X-Atlas-User──▶ atlas-api ──▶ Atlas store
   │             │
   │             └─ sign-in: Microsoft Entra ID (Auth.js), allow-list of object IDs, checked on every request
   └─ sees only pages and answers: never a token, never atlas-api's address
```

## Running it locally

Prerequisites: **Node 24** (`.nvmrc`: `nvm use`), and **atlas-api on port 8001** against the Neon `dev`
branch (`atlas/README.md`, "The service locally"), with `ATLAS_READ_TOKEN` and `ATLAS_WRITE_TOKEN` set.

```bash
cd atlas/dashboard
nvm use
npm install
cp .env.example .env.local      # then fill it in (below)
npm run dev                     # http://localhost:3002
```

**The port:** **3002** by default (3001 is often taken, e.g. by Docker). For another, set `PORT`:
`PORT=3003 npm run dev` (also `npm start`). If you sign in with Entra locally, the app registration
needs a redirect URI with the same port: `http://localhost:<port>/api/auth/callback/microsoft-entra-id`.

**Settings** (`.env.local`, git-ignored; every name is in `.env.example`, none reaches the browser):

| Setting | What |
|---|---|
| `ATLAS_API_URL` | `http://localhost:8001` locally; the hosted atlas-api in production |
| `ATLAS_READ_TOKEN`, `ATLAS_WRITE_TOKEN` | The same values as atlas-api's |
| `AUTH_SECRET` | Encrypts the session cookie (`openssl rand -base64 33`) |
| `AUTH_MICROSOFT_ENTRA_ID_ID`, `_SECRET`, `_ISSUER` | The sign-in app registration (`atlas/setup/vercel-dashboard.md`) |
| `ATLAS_ALLOWED_OBJECT_IDS` | Who may sign in: Entra **object IDs** (not emails), of the issuer's tenant. Empty = nobody |
| `ATLAS_DEV_AUTH_BYPASS` | `true` skips sign-in as `dev@localhost`, **only** under `npm run dev`; a build or `npm start` refuses to run with it on |
| `ATLAS_GRAFANA_URL` | Optional: the overview's link to Grafana |

For a first look without Entra: `ATLAS_DEV_AUTH_BYPASS=true` and the two tokens are enough.

## Pages

| Page | What |
|---|---|
| `/` Incidents | Status (the latest investigation's, else the incident's), confidence, root cause, cost, the latest decision; filters by status and age |
| `/incidents/<id>` | Summary, diagnosis, recommended fix, the auditor's review, evidence next to its steps, steps by agent, decisions, the decision panel, the chat. Refreshes every 5 s while Atlas works on it |
| `/overview` | Incidents by status, investigations per day, average cost and duration, the auditor's approval rate, decisions |
| `/chat` | The Assistant about any stored investigation, or the runbooks |
| `/investigate` | "Investigate now": queues a manual incident for the next weekday job run (daily limit) |

## How it's built

| Path | What |
|---|---|
| `auth.js`, `proxy.js` | Entra sign-in (next-auth `5.0.0-beta.32`, pinned), JWT cookie; `proxy.js` sends strangers to `/signin` |
| `lib/session.js`, `lib/config.js` | Who's signed in, checked on **every** page, action and route; the allow-list; the dev bypass |
| `lib/atlas.js` | The only way to atlas-api: **server-only** (it refuses to load in a browser), tokens, errors as sentences |
| `lib/diagnosis.js`, `lib/format.js` | Reading a stored investigation (evidence ↔ steps, steps by agent, citation targets); formatting (UTC) |
| `app/actions.js` | Server actions: record a decision, "Investigate now", sign in/out |
| `app/api/chat/route.js` | The chat's endpoint (`maxDuration = 120` s: the Assistant's 90 s plus margin) |
| `components/` | The client parts: decision panel, chat box, "Investigate now" form, auto-refresh, status badge |
| `tests/` | Vitest: the API client, the helpers, the decision panel and chat box |

Everything Atlas or a tool wrote is rendered as **text** (React escapes it); nothing is rendered as HTML.

## Voice input (dictation)

The 🎤 next to **Ask** dictates your question into the box with the browser's **Web Speech API**:
speech becomes text, you read and edit it, and nothing is sent until you press **Ask**, so the Assistant
only ever receives text. Atlas doesn't speak back.

- **Where the audio goes depends on the browser.** Some browsers transcribe speech on their vendor's
  servers (MDN: "your audio is sent to a web service"); others on the device. Don't dictate anything you
  wouldn't want to leave your machine; type it instead.
- Where the browser has no speech recognition, the mic isn't shown. The first use asks for microphone
  permission.

## Tests

```bash
npm test          # Vitest (jsdom): the client, helpers and client components
```

Vitest can't render async server components, so the pages themselves are checked by hand (Phase 8,
Part C).

## Keep in mind

- **Next.js:** a security release was announced for **2026-12-15**; update (`npm install next@latest`,
  test, commit the lock file) after it.
- **next-auth** is pinned to a beta on purpose; Auth.js is now part of Better Auth, so a move may come later.
