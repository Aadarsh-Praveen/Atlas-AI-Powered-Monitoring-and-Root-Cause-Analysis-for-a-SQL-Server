# Grafana setup (Phase 5, Part C2)

The dashboards. They don't need the VM, but they do need the Log Analytics workspace
`law-shoplite-prod` (`observability/azure-setup.md` step 1), which holds everything they show for
**31 days**. Grafana only **shows** data: it stores nothing.

```
Grafana Cloud ──(app registration: read only)──▶ Log Analytics law-shoplite-prod
               ONE data source: Azure Monitor      the collector's tables, Application Insights, the agent
                                              └──▶ prod-sql-01's platform metrics (CPU credits, CPU)
```

| What | Name | Notes |
|---|---|---|
| App registration | `app-shoplite-grafana` | Grafana's identity: **Log Analytics Reader** on `law-shoplite-prod`, **Monitoring Reader** on `prod-sql-01` (VM metrics), nothing else |
| Grafana Cloud stack | your choice, e.g. `shoplite` | Free tier |

**Why an app registration:** Grafana Cloud runs outside Azure, so it can't use a managed identity. It
gets one identity that can read and change nothing.

**The secret expires.** It's created with a 12-month expiry: record the date in the runbook (section 3).
An expired secret empties every Grafana panel.

> **ADX removed (2026-12-12).** This guide used to set up an ADX free cluster for 12 months of history,
> with `app-shoplite-collector-adx` and Viewer roles for Grafana. Production is Log Analytics only now,
> so dashboards cover 31 days. If you created them: delete the ADX cluster (and its databases), the app
> registration `app-shoplite-collector-adx`, and Grafana's ADX Viewer roles go with the cluster.

---

## 1. Grafana's read-only app registration

**1a. Create it:** App registrations → **New registration** → `app-shoplite-grafana`, single tenant
→ **Register**. Note its application and tenant IDs. **Certificates & secrets** → new secret
`grafana`, **12 months**; copy the Value; note the expiry.

**1b. Read access to Log Analytics**, on the workspace only: Azure portal → `law-shoplite-prod` →
**Access control (IAM)** → **Add role assignment** → role **Log Analytics Reader** → **User, group, or
service principal** → select `app-shoplite-grafana` → **Review + assign**. (Read-only, and only this
workspace: Grafana can't see or change anything else in the subscription.)

**1c. Read access to the VM's metrics** (the CPU credits and CPU charts): Virtual machines →
`prod-sql-01` → **Access control (IAM)** → **Add role assignment** → role **Monitoring Reader** →
select `app-shoplite-grafana` → **Review + assign**. Monitoring Reader can read monitoring data and
settings only: it can't start, stop, or change the VM.

## 2. Grafana Cloud and its one data source

**2a. The stack.** Sign up at **https://grafana.com** (free tier) and create a stack, e.g. `shoplite`,
in a US region. Open it (`https://<stack>.grafana.net`).

**2b. Azure Monitor data source.** **Connections** → **Data sources** → **Add data source** → **Azure
Monitor**:

| Field | Value |
|---|---|
| Name | `Azure Monitor shoplite` |
| Authentication | **App Registration**: the tenant ID, client ID, client secret from 1a |
| Default subscription | the one holding `rg-shoplite-prod` |

**Save & test** → it lists the subscription; "Successfully queried" for Log Analytics.

**2c. Check it** (**Explore** → `Azure Monitor shoplite` → **Logs** → resource `law-shoplite-prod`):
`CollectorHeartbeat_CL | top 5 by TimeGenerated desc` (the collector) and `Heartbeat | take 5` (the agent).

The dashboards use this one data source: `observability/tools/make_dashboards.py` writes them, with your
workspace and subscription (`observability/grafana/README.md`). Grafana stores the client secret
encrypted; it isn't in the repo or in any dashboard JSON.

## 3. Checklist

- [ ] `app-shoplite-grafana`: Log Analytics Reader on the workspace, Monitoring Reader on `prod-sql-01` (nothing else); secret saved; expiry noted
- [ ] Grafana stack with **only** `Azure Monitor shoplite`; `CollectorHeartbeat_CL` and `Heartbeat` both work in Explore
- [ ] (If they existed) the ADX cluster and `app-shoplite-collector-adx` deleted
