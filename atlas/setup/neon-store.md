# Neon: the Atlas store (Phase 6, Part C1)

Every investigation, every step of it, and every diagnosis is stored in Postgres on **Neon**, in its
own project, far from the monitored server. The Atlas dashboard (Phase 8) will read it.

> **You do every step here in the Neon console** (https://console.neon.tech). Claude Code doesn't
> create or change Neon resources.

| What | Name | State |
|---|---|---|
| Project | `atlas-store`, **AWS US East 2**, free plan | exists |
| Branch for **local** runs | `dev` | exists; migration `001` applied (2026-12-01) |
| Branch for **production** runs | `production` (the project's default branch, renamed) | exists; tables not created yet |
| Database (on each branch) | `neondb` (Neon's default database, present on every branch) | exists; `dev` migrated |

**Not the vendor's project:** the vendor's Neon project is ShopLite's supplier; the Atlas store is
Atlas's own. Separate projects, separate roles and passwords.

---

## 1. The database: `neondb`

The store uses Neon's default database, **`neondb`**, which every branch has (branches created from
`production` start with it). Nothing to create: `ATLAS_STORE_DB=neondb`. (`dev` is already migrated
there, 2026-12-01.)

## 2. The connection: DIRECT, not pooled

Neon → the branch → **Connect** → turn **Connection pooling OFF**. Copy the **host** (no `-pooler` in
it), the **role**, and the **password**.

**Why direct:** Atlas's Postgres driver (psycopg) prepares statements on the server, and migrations
need a session; Neon's pooler (PgBouncer, transaction mode) keeps neither. Atlas **refuses a pooled
host** with a message saying so. (The Phase 8 dashboard on Vercel can use the pooled string later.)

Root `.env`, for the **dev** branch (local runs):

```
ATLAS_STORE_HOST=ep-....us-east-2.aws.neon.tech     # the dev branch's DIRECT host
ATLAS_STORE_USER=neondb_owner
ATLAS_STORE_PASSWORD=...                            # secret
ATLAS_STORE_DB=neondb
```

The `production` branch's values go only into the hosted Atlas's own settings in Phase 7, never into
the local root `.env`.

## 3. The tables (migrations)

From the repo root, with the settings above:

```bash
atlas/.venv/bin/python -m atlas.common.store.migrate --status     # what's pending
atlas/.venv/bin/python -m atlas.common.store.migrate              # apply
```

Each numbered file in `atlas/common/store/migrations/` runs once, in its own transaction, recorded in
`schema_migrations` with a checksum; an applied file must never be edited (add a new number instead).
The tables: `incidents`, `investigations`, `steps`, `diagnoses`.

**On `production`** (when Phase 7 needs it): point the settings at the production branch's direct
host for one run of `migrate`, then put the dev values back.

## 4. Check (optional)

```bash
ATLAS_STORE_INTEGRATION=1 ATLAS_STORE_DEV_HOST_HINT=<part of the dev host, e.g. ep-xxxx> \
  atlas/.venv/bin/python -m pytest atlas/tests/test_store_neon.py -v
```

One investigation written and read back inside a transaction that's rolled back: nothing stays. The
host hint makes it refuse anything but `dev`.

## Housekeeping

- **Size:** a step stores at most 20,000 characters of tool output; an investigation is typically a
  few hundred KB. Check the project's storage on the Neon dashboard now and then against the free
  plan's limit (Neon's pricing page has the current numbers).
- **Neon's free compute sleeps** after a few minutes idle; the first connection after that takes a
  few seconds (Atlas waits up to 15).
- **Starting over on dev:** Neon → `dev` → **Reset from parent** (or delete and recreate the branch
  from `production`), then run the migrations again.

## Checklist

- [ ] `ATLAS_STORE_DB=neondb` (nothing to create)
- [ ] Root `.env`: the **dev** branch's **direct** host, role, password, database
- [ ] `migrate --status` shows nothing pending on `dev`
- [ ] (Optional) the round-trip test passes
