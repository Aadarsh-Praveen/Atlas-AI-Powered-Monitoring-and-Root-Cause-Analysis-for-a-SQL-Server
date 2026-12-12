# Hosting Atlas in Azure (Phase 7, B4)

This guide takes Atlas from your Mac to Azure: **atlas-api** (a Container App that receives alerts
and serves the read API) and **atlas-worker** (a scheduled Container Apps Job that drains the
queue). You run every step; nothing here is automated. Decisions behind it: Phase 7, decisions
11–22 (the phase's planning notes; the outcome is summarised in `docs/00-project-overview.md`).

```
  Azure Monitor alert ──secure webhook (Entra token)──▶ ca-atlas-api ──▶ Neon `production` (the queue)
                                                                               ▲
  every 15 min, weekdays 13:00–22:45 UTC:  job-atlas-worker --drain ───────────┘
      │  tools, in process, read-only
      ├──▶ prod-sql-01:1433 (atlas_reader)   private, from snet-atlas only
      ├──▶ Log Analytics law-shoplite-prod   managed identity id-atlas
      ├──▶ vendor Postgres (Neon)            shoplite_reader
      └──▶ Foundry foundry-ai-atlas          managed identity id-atlas
```

**Steps marked 🔧 change prod-sql-01 itself: do them in a maintenance window, with traffic paused**
(`TRAFFIC_ENABLED=false` before, `true` after: runbook section 12, "Pausing traffic"; then
`cd C:\atlas; git pull --ff-only` on the VM).

---

## 0. Price it first: the cost checklist

Open the **Azure pricing calculator** (azure.microsoft.com/pricing/calculator), region **North
Central US** (the VNet's region: the environment must be in it), and price each line. Decide
before you create anything; section 13 removes the expensive part if it turns out too costly.

| # | Item | What to enter | Notes |
|---|---|---|---|
| 1 | **Azure Container Registry, Basic** | 1 registry, 1 month | A daily price; includes 10 GB storage. Kept even when the environment is torn down. |
| 2 | **Static public IP (Standard)** | 1 IP, 730 h | Created by Container Apps for the environment's egress (and ingress, as it's external). Exists as long as the **environment** does. |
| 3 | **Standard Load Balancer** | 1 load balancer, rules: a few, data: small | Also created by Container Apps for a VNet environment; billed separately, as long as the environment exists. |
| 4 | **Container Apps environment** (workload profiles, Consumption profile only) | No Dedicated profile | No charge of its own in the Consumption profile; items 2 and 3 are what it brings. Microsoft also notes a "Dedicated Plan Management charge" for private endpoints and planned maintenance: we use neither, but read the line in the calculator. |
| 5 | **atlas-api** (Container App, Consumption) | 0.25 vCPU, 0.5 GiB, **min replicas 0** | Billed only while a replica runs (an alert, a dashboard poll). The monthly free grant (180,000 vCPU-s, 360,000 GiB-s, 2 million requests per subscription) likely covers it. |
| 6 | **job-atlas-worker** (Container Apps Job, Consumption) | 0.5 vCPU, 1 GiB; **up to 40 runs per weekday** (`*/15 13-22`), most lasting under a minute (empty queue), one up to 30 min per investigation | Jobs are billed at the **active** rate for each run, start to end. Estimate: 40 × 22 weekdays × ~30 s + your expected investigations × ~10 min. |
| 7 | Log Analytics ingestion | The environment's console logs into `law-shoplite-prod` | Small (a few lines per run). The workspace's **0.5 GB/day cap** stays as it is. |
| 8 | Model tokens | Unchanged | Per investigation, $2.00 at most (the team's budget). |

Write the monthly total into runbook §23 ("Hosted Atlas", B4-2) before going on.

> **Priced 2026-12-11:** about **$27/month** if left running (Standard Load Balancer ~$18, static IP ~$3–4,
> ACR Basic $5, Container Apps within the free grant). **Decision:** the environment exists only for
> production sessions, game days and the demo, and is torn down in between (section 13). Plan each session
> as: recreate (section 13), do the work, tear down.

---

## 1. Variables

From the repo root on your Mac, signed in with `az login` to the subscription that holds
`rg-shoplite-prod`:

```bash
LOCATION=northcentralus
RG_ATLAS=rg-atlas                      # Foundry is already here
RG_PROD=rg-shoplite-prod               # the VNet, the VM, Log Analytics
ACR=acratlas$RANDOM                    # registry name: 5-50 letters/digits, globally unique. Note the value!
SUB=$(az account show --query id -o tsv)
TENANT=$(az account show --query tenantId -o tsv)
echo "ACR=$ACR  SUB=$SUB  TENANT=$TENANT"
```

Keep these values (`ACR` especially) in a note: later sections reuse them, and so does the
GitHub variable in section 3. Every resource below gets the tags `project=atlas env=prod app=atlas`.

Check that the region offers Container Apps environments, and register the providers once:

```bash
az provider show -n Microsoft.App --query "resourceTypes[?resourceType=='managedEnvironments'].locations" -o tsv
az provider register -n Microsoft.App
az provider register -n Microsoft.ContainerRegistry
```

"North Central US" must be in the first list. If it isn't, stop: the environment must share the VNet's
region.

---

## 2. The network: the Atlas subnet and its 1433 rule (Bicep)

Decision 20: the subnet and the NSG rule live in `infra/modules/network.bicep`, switched on by
`atlasSubnetPrefix`. Not a maintenance-window step: adding a subnet and a rule doesn't touch the VM.

1. In **your** `infra/prod.parameters.local.json`, add (as in `infra/prod.parameters.example.json`):
   ```json
   "atlasSubnetPrefix": { "value": "10.10.2.0/27" }
   ```
2. Rebuild `main.json` (generated, ignored by Git): `az bicep build --file infra/main.bicep`
3. **What-if first**, with the same parameters as `infra/README.md`'s deployment (it asks for the two
   passwords, as a deployment does):
   ```bash
   az deployment group what-if --resource-group "$RG_PROD" \
     --template-file infra/main.bicep --parameters @infra/prod.parameters.local.json
   ```
   Don't pass `applySqlConnectivitySettings` (it stays `false`: this VM already exists).
   **Expect exactly two modified resources:**
   - `nsg-prod-sql-01`: **+** `Allow-SQL-From-Atlas-Subnet` (priority 150, source `10.10.2.0/27`,
     destination `10.10.1.0/24`, TCP 1433) and **~** `Deny-SQL-Inbound` priority `100 => 200` (nothing
     else in that rule changes);
   - `vnet-shoplite-prod`: **+** subnet `snet-atlas` (`10.10.2.0/27`, delegated to `Microsoft.App/environments`).

   Anything else listed as **Modify**, **Delete** or **Create** (above all the VM, its disks or the
   SQL VM resource): **stop**, don't deploy, and ask. "Ignore" or "NoChange" lines are fine.
   The VM `prod-sql-01` must show **no** identity change (its system-assigned identity is declared in
   `infra/modules/vm.bicep` since Phase 5). `nic-prod-sql-01` in particular must show **no** subnet change: its subnet is built by name
   (`.../subnets/snet-sql`), never by position in the subnet list (which Azure may return in any
   order: `snet-atlas` can appear as `+ 0:` in the VNet's diff, and that's fine). The SQL virtual
   machine resource `prod-sql-01` must not list `serverConfigurationsManagementSettings`,
   `sqlConnectivityUpdateSettings` or `sqlAuthUpdatePassword` as **changed or added**: if it does,
   `applySqlConnectivitySettings` is `true` somewhere, so stop. Shown as **removed** (`-`) is the
   what-if noise Microsoft describes for properties a template leaves out, and deploying doesn't
   send them; if you see that, check it's the only line under `prod-sql-01`.
4. Deploy with the command in `infra/README.md` (same parameters). Then:
   ```bash
   SUBNET_ID=$(az deployment group show -g "$RG_PROD" -n main --query properties.outputs.atlasSubnetId.value -o tsv)
   echo "$SUBNET_ID"            # .../virtualNetworks/vnet-shoplite-prod/subnets/snet-atlas
   ```

The NSG now allows 1433 from `snet-atlas`, but SQL Server still can't be reached: Windows Firewall
blocks it (section 10 opens that, in a maintenance window).

---

## 3. The registry and the image

```bash
az acr create -g "$RG_ATLAS" -n "$ACR" --sku Basic --location "$LOCATION" \
  --tags project=atlas env=prod app=atlas
ACR_ID=$(az acr show -n "$ACR" --query id -o tsv)
az acr config authentication-as-arm show -r "$ACR"     # must be enabled: managed-identity pulls need it
```

**The push identity** (`id-github-atlas`): like `infra/github-oidc.md`, but its own identity with
one role, **AcrPush on this registry**.

```bash
az identity create -g "$RG_ATLAS" -n id-github-atlas --location "$LOCATION" --tags project=atlas env=prod app=atlas
GH_CLIENT_ID=$(az identity show -g "$RG_ATLAS" -n id-github-atlas --query clientId -o tsv)
GH_PRINCIPAL_ID=$(az identity show -g "$RG_ATLAS" -n id-github-atlas --query principalId -o tsv)
az role assignment create --assignee-object-id "$GH_PRINCIPAL_ID" --assignee-principal-type ServicePrincipal \
  --role AcrPush --scope "$ACR_ID"
```

Federated credential: use **the same subject** as in `infra/github-oidc.md` section 3 (copy it from
there; it contains numeric IDs, so don't type it from memory):

```bash
SUBJECT="<the subject from infra/github-oidc.md>"
az identity federated-credential create -g "$RG_ATLAS" --identity-name id-github-atlas \
  --name github-atlas-main --issuer https://token.actions.githubusercontent.com \
  --subject "$SUBJECT" --audiences api://AzureADTokenExchange
```

**GitHub** → repository → Settings → Secrets and variables → Actions:
- secret **`ATLAS_IMAGE_CLIENT_ID`** = `$GH_CLIENT_ID`
- variable **`ATLAS_ACR_NAME`** = `$ACR` (the name only)
- `AZURE_TENANT_ID` and `AZURE_SUBSCRIPTION_ID` are already there (vm-schedule.yml).

Then **Actions → Atlas image → Run workflow** (main). Expect: tests green, then the image job, and
the summary shows `…azurecr.io/atlas:<sha>`. Keep that tag:

```bash
TAG=<the commit SHA from the summary>
IMAGE="$ACR.azurecr.io/atlas:$TAG"
```

If "Get a registry token" fails with an authorization error mentioning `registries/read`, add the
**Reader** role for `id-github-atlas` on the registry only (`--scope "$ACR_ID"`) and run it again.

---

## 4. The runtime identity and its roles

One user-assigned identity, `id-atlas`, for the app and the job (Microsoft recommends a
user-assigned identity for image pulls).

```bash
az identity create -g "$RG_ATLAS" -n id-atlas --location "$LOCATION" --tags project=atlas env=prod app=atlas
ID_ATLAS=$(az identity show -g "$RG_ATLAS" -n id-atlas --query id -o tsv)
ID_ATLAS_CLIENT=$(az identity show -g "$RG_ATLAS" -n id-atlas --query clientId -o tsv)
ID_ATLAS_PRINCIPAL=$(az identity show -g "$RG_ATLAS" -n id-atlas --query principalId -o tsv)

LAW_ID=$(az monitor log-analytics workspace show -g "$RG_PROD" -n law-shoplite-prod --query id -o tsv)
FOUNDRY_ID=$(az cognitiveservices account show -g "$RG_ATLAS" -n foundry-ai-atlas --query id -o tsv)

for pair in "AcrPull|$ACR_ID" "Log Analytics Reader|$LAW_ID" "Cognitive Services User|$FOUNDRY_ID"; do
  az role assignment create --assignee-object-id "$ID_ATLAS_PRINCIPAL" --assignee-principal-type ServicePrincipal \
    --role "${pair%%|*}" --scope "${pair#*|}"
done
```

| Role | On | For |
|---|---|---|
| AcrPull | the registry | pulling the image (no registry password) |
| Log Analytics Reader | `law-shoplite-prod` | the Log Analytics tools |
| Cognitive Services User | `foundry-ai-atlas` | the model (the same role your account has, `atlas/setup/foundry.md`) |

**No ADX** (removed 2026-12-12): Log Analytics is the only telemetry store, read with `id-atlas`'s
Log Analytics Reader role above. There's no `app-atlas-reader` any more: if you created it, delete it
(Entra ID → App registrations), and on an environment created before then remove its leftovers:
`az containerapp job update -g "$RG_ATLAS" -n job-atlas-worker --remove-env-vars ATLAS_ADX_CLUSTER_URI
ATLAS_ADX_TENANT_ID ATLAS_ADX_CLIENT_ID ATLAS_ADX_CLIENT_SECRET`, then
`az containerapp job secret remove -g "$RG_ATLAS" -n job-atlas-worker --secret-names adx-secret`.
(Atlas ignores those settings anyway; this only tidies.)

---

## 5. The webhook's Entra app (the secure webhook's audience)

> **Skip while alerts are parked** (2026-12-12: no alert rules exist; investigations are started by hand,
> from the CLI or the dashboard). Do this section when alerts are resumed.

The action group's secure webhook gets a token for an app registration you create; atlas-api accepts
only tokens for that app, from your tenant, with its app role (decision 12).

1. Entra ID → App registrations → **New registration** → `app-atlas-webhook`, single tenant. Note
   the **Application (client) ID** and the **Object ID**.
2. **Expose an API** → Application ID URI → **Add** → accept the default `api://<client-id>` → Save.
3. Run **Microsoft's script**: the Azure Monitor page *Action groups*, section "Secure webhook
   PowerShell script" (learn.microsoft.com/azure/azure-monitor/alerts/action-groups). It needs the
   Microsoft Graph PowerShell SDK and the **Application Administrator** role (you have more as the
   tenant's owner). Set its two variables: `$myTenantId` = your tenant ID,
   `$myMicrosoftEntraAppRegistrationObjectId` = the **Object ID** from step 1. It creates the app role
   **`ActionGroupsSecureWebhook`** and assigns it to Azure Monitor's own service principal ("AzNS AAD
   Webhook"). It assigns the app's **first** role: `app-atlas-webhook` must have no other roles.
4. Note for the app's settings:
   ```bash
   WEBHOOK_APP_ID=<application-client-id>
   ```

---

## 6. Secrets: collect them once

Paste each from the **Passwords app** into `read -s` (not shown, not in your shell history). Container
Apps stores them as secrets; they're never in the image or in Git. On a recreate (section 13), paste them
from the Passwords app again.

```bash
read -s -p "Neon production branch password (the store user): " STORE_PASSWORD; echo
read -s -p "atlas_reader password (as on prod-sql-01): " READER_PASSWORD; echo
read -s -p "Vendor reader URL (Neon, shoplite_reader): " VENDOR_READER_URL; echo
READ_TOKEN=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")
echo "Read token (store it in your password manager; the dashboard and curl need it): $READ_TOKEN"
STORE_HOST=<the production branch's DIRECT host, no -pooler>
STORE_USER=<the production branch's user>
LAW_CUSTOMER_ID=$(az monitor log-analytics workspace show -g "$RG_PROD" -n law-shoplite-prod --query customerId -o tsv)
```

**Apply the store migrations to the `production` branch** (001–006; `migrate --status` lists what's pending), from your Mac. The real
environment variables win over the root `.env`, so this run talks to production, not dev:

```bash
ATLAS_STORE_HOST="$STORE_HOST" ATLAS_STORE_USER="$STORE_USER" ATLAS_STORE_PASSWORD="$STORE_PASSWORD" \
  .venv/bin/python -m atlas.common.store.migrate --status
ATLAS_STORE_HOST="$STORE_HOST" ATLAS_STORE_USER="$STORE_USER" ATLAS_STORE_PASSWORD="$STORE_PASSWORD" \
  .venv/bin/python -m atlas.common.store.migrate
```

Check the host printed by `--status` is the **production** branch before running the second command.

---

## 7. The environment

```bash
LAW_KEY=$(az monitor log-analytics workspace get-shared-keys -g "$RG_PROD" -n law-shoplite-prod --query primarySharedKey -o tsv)

az containerapp env create -g "$RG_ATLAS" -n cae-atlas --location "$LOCATION" \
  --enable-workload-profiles true \
  --infrastructure-subnet-resource-id "$SUBNET_ID" \
  --logs-destination log-analytics --logs-workspace-id "$LAW_CUSTOMER_ID" --logs-workspace-key "$LAW_KEY" \
  --tags project=atlas env=prod app=atlas
```

**Not** `--internal-only`: the webhook must be reachable by Azure Monitor (Microsoft: "The webhook
endpoint must also be publicly accessible"). This creates the static public IP and the Standard Load
Balancer from the cost checklist (items 2–3), in a resource group Azure manages for the environment.
The network type can't be changed later: a mistake here means section 13 (delete and recreate).

---

## 8. atlas-api

It needs the store, its tokens, and (since Phase 8, for the dashboard's chat) the model: no SQL
password, no vendor URL (least privilege: the Assistant reads only stored work and
`knowledge/`). The write token is the dashboard's (decisions, "Investigate now", chat).

```bash
# The webhook's audience: ONLY if you did section 5. While alerts are parked, leave it empty:
# atlas-api starts and works without it, and POST /alerts answers 500 "the webhook is not configured"
# (expected: the endpoint is closed). The empty variable simply adds nothing to --env-vars below.
WEBHOOK_AUDIENCE=""
# WEBHOOK_AUDIENCE="ATLAS_WEBHOOK_AUDIENCE=api://$WEBHOOK_APP_ID,$WEBHOOK_APP_ID"     # section 5 done
WRITE_TOKEN=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")
echo "Write token (store it in your password manager; the dashboard needs it): $WRITE_TOKEN"
```

```bash
az containerapp create -g "$RG_ATLAS" -n ca-atlas-api --environment cae-atlas \
  --image "$IMAGE" --registry-server "$ACR.azurecr.io" --registry-identity "$ID_ATLAS" \
  --user-assigned "$ID_ATLAS" \
  --ingress external --target-port 8000 --min-replicas 0 --max-replicas 1 --cpu 0.25 --memory 0.5Gi \
  --secrets store-password="$STORE_PASSWORD" read-token="$READ_TOKEN" write-token="$WRITE_TOKEN" \
  --env-vars ATLAS_STORE_HOST="$STORE_HOST" ATLAS_STORE_USER="$STORE_USER" \
             ATLAS_STORE_PASSWORD=secretref:store-password ATLAS_READ_TOKEN=secretref:read-token \
             ATLAS_WRITE_TOKEN=secretref:write-token \
             AZURE_CLIENT_ID="$ID_ATLAS_CLIENT" ATLAS_FOUNDRY_RESOURCE=foundry-ai-atlas \
             ATLAS_WEBHOOK_AUTH=entra ATLAS_ENTRA_TENANT_ID="$TENANT" $WEBHOOK_AUDIENCE \
  --tags project=atlas env=prod app=atlas

API_FQDN=$(az containerapp show -g "$RG_ATLAS" -n ca-atlas-api --query properties.configuration.ingress.fqdn -o tsv)
curl -s "https://$API_FQDN/health"                                            # {"status":"ok","environment":"prod"}
curl -s -H "Authorization: Bearer $READ_TOKEN" "https://$API_FQDN/incidents"   # [] (or production's incidents)
curl -s -o /dev/null -w "%{http_code}\n" -X POST "https://$API_FQDN/alerts"    # 401 with section 5 done; 500 while alerts are parked (expected)
```

`ATLAS_ENVIRONMENT=prod` comes from the image. `AZURE_CLIENT_ID` and `ATLAS_FOUNDRY_RESOURCE` are for
the Assistant (Phase 8), which signs in to Foundry as `id-atlas`; an answer takes at most 90 s, and
Container Apps' ingress allows 240 s per request. Created before Phase 8? Add them as in
`atlas/setup/vercel-dashboard.md` section 3. **min replicas 0:** nothing runs (or costs) between
requests; the first request after a quiet spell waits a few seconds for a replica to start. If the
first real alert shows Azure Monitor giving up on that wait, set `--min-replicas 1` (idle billing).

---

## 9. job-atlas-worker

```bash
VM_PRIVATE_IP=$(az vm list-ip-addresses -g "$RG_PROD" -n prod-sql-01 \
  --query "[0].virtualMachine.network.privateIpAddresses[0]" -o tsv)
echo "$VM_PRIVATE_IP"             # in 10.10.1.0/24

az containerapp job create -g "$RG_ATLAS" -n job-atlas-worker --environment cae-atlas \
  --trigger-type Schedule --cron-expression "*/15 13-22 * * 1-5" \
  --replica-timeout 1800 --replica-retry-limit 1 --replica-completion-count 1 --parallelism 1 \
  --image "$IMAGE" --registry-server "$ACR.azurecr.io" --registry-identity "$ID_ATLAS" \
  --mi-user-assigned "$ID_ATLAS" --cpu 0.5 --memory 1.0Gi \
  --secrets store-password="$STORE_PASSWORD" reader-password="$READER_PASSWORD" \
            vendor-reader-url="$VENDOR_READER_URL" \
  --env-vars AZURE_CLIENT_ID="$ID_ATLAS_CLIENT" \
             ATLAS_FOUNDRY_RESOURCE=foundry-ai-atlas \
             ATLAS_SQL_HOST="$VM_PRIVATE_IP" ATLAS_SQL_TRUST_SERVER_CERTIFICATE=true \
             ATLAS_READER_PASSWORD=secretref:reader-password \
             ATLAS_STORE_HOST="$STORE_HOST" ATLAS_STORE_USER="$STORE_USER" ATLAS_STORE_PASSWORD=secretref:store-password \
             ATLAS_LA_WORKSPACE_ID="$LAW_CUSTOMER_ID" \
             ATLAS_VENDOR_READER_URL=secretref:vendor-reader-url \
             ATLAS_WORKER_ENABLED=true \
  --tags project=atlas env=prod app=atlas
```

**Then set its command** (`python -m atlas.api.worker --drain`). Not with `--command`/`--args` above: the
CLI reads the `-m` and `--drain` in `--args` as its own options ("unrecognized arguments: -m
atlas.api.worker --drain"). And not with `az resource update`: it re-sends the whole job, including
its secrets, whose values Azure never returns, so it fails. `az rest` PATCHes only the template's
containers (the same container, its image, resources, environment variables, now with a command); the
secrets aren't touched:

```bash
JOB_ID=$(az containerapp job show -g "$RG_ATLAS" -n job-atlas-worker --query id -o tsv)
az containerapp job show -g "$RG_ATLAS" -n job-atlas-worker --query "properties.template" -o json > job-template.json
python3 - <<'PY'
import json
template = json.load(open("job-template.json"))
container = template["containers"][0]
container["command"] = ["python"]
container["args"] = ["-m", "atlas.api.worker", "--drain"]
json.dump({"properties": {"template": template}}, open("job-patch.json", "w"))
PY
az rest --method patch --url "https://management.azure.com${JOB_ID}?api-version=2024-03-01" \
  --headers "Content-Type=application/json" --body @job-patch.json
az containerapp job show -g "$RG_ATLAS" -n job-atlas-worker \
  --query "properties.template.containers[0].{command:command, args:args}" -o json
rm job-template.json job-patch.json
```

Expect `{"command": ["python"], "args": ["-m", "atlas.api.worker", "--drain"]}`. (The template holds
environment variable NAMES and `secretref:` references only, never a secret's value.)

What each setting is for:
- **`AZURE_CLIENT_ID`**: tells the Azure sign-in library (DefaultAzureCredential) which
  user-assigned identity to use (Microsoft: you must name it explicitly). It's `id-atlas`'s client
  ID, **not** a secret.
- **`ATLAS_SQL_TRUST_SERVER_CERTIFICATE=true`**: SQL Server's certificate on the VM is self-signed
  (Phase 2); the connection is still encrypted, and it never leaves the VNet.
- **`--replica-retry-limit 1`**: Microsoft's advice for jobs that platform maintenance may interrupt.
  A retried run is harmless (the drain lock and the queue).
- **The schedule** runs from 13:00, as the VM starts. Sev2 alerts are suppressed outside business
  hours, so the queue is normally empty then; if an early investigation finds SQL Server still
  starting, its report says so.

Until section 10 is done, a job run can reach the store and the model but not SQL Server.

**The kill switch:** `az containerapp job update -g "$RG_ATLAS" -n job-atlas-worker --set-env-vars ATLAS_WORKER_ENABLED=false`
(each run then exits at once). Stronger: stop the schedule from running at all in the portal, or
section 13.

---

## 10. 🔧 Open SQL Server to snet-atlas only (maintenance window)

Two changes on prod-sql-01, in a maintenance window with traffic paused (runbook section 12,
"Pausing traffic"). Run the commands in **PowerShell as Administrator** on the VM,
after `cd C:\atlas; git pull --ff-only`.

**10.1 Does SQL Server listen on the network at all?** `infra/modules/sql-vm.bicep` keeps
`connectivityType: 'LOCAL'` (sent only on a brand-new VM's first deployment, with
`applySqlConnectivitySettings=true`; redeploys leave it out), and we don't change it: Microsoft doesn't document what switching to
PRIVATE does on an existing VM (nor whether it restarts SQL Server), changing it in the portal was
removed in April 2023, and the Developer image doesn't enable TCP/IP by itself. What matters is the
real state:

```powershell
Get-NetTCPConnection -LocalPort 1433 -State Listen | Select-Object LocalAddress, LocalPort
```

- `0.0.0.0` (or `::`) listed: SQL Server listens on every address, including the private IP. Go on.
- Only `127.0.0.1`, or nothing: TCP/IP isn't enabled for the network. **SQL Server Configuration
  Manager** → SQL Server Network Configuration → Protocols for MSSQLSERVER → **TCP/IP: Enabled**;
  IP Addresses → **IPAll: TCP Port 1433**. Then **restart the SQL Server service** (this is the one
  restart, and why traffic is paused), and run the command again.

**10.2 The firewall exception:**

```powershell
.\server\vm-setup\04-configure-firewall.ps1 -AtlasSubnet 10.10.2.0/27
```

Expect: `1433: blocked from 0.0.0.0-10.10.1.255, 10.10.2.32-255.255.255.255, ::-ffff:…; allowed from
10.10.2.0/27.` The block rule covers every remote address except snet-atlas (block still wins for
everyone else); one allow rule admits snet-atlas. If the script stops with an error, nothing about
1433 was loosened: the block rule is set first, the allow rule only after it.

**10.3 Check: refused from the internet, refused from snet-sql's neighbours, accepted only from snet-atlas.**

| Check | Command | Expect |
|---|---|---|
| Internet (your Mac) | `nc -vz -w 5 shoplite-aadarsh.northcentralus.cloudapp.azure.com 1433` | timed out / refused |
| NSG, a neighbour in snet-sql | `az network watcher test-ip-flow -g rg-shoplite-prod --vm prod-sql-01 --direction Inbound --protocol TCP --local $VM_PRIVATE_IP:1433 --remote 10.10.1.50:50000` | `Deny`, rule `Deny-SQL-Inbound` |
| NSG, the internet | same, `--remote 203.0.113.10:50000` | `Deny`, rule `Deny-SQL-Inbound` |
| NSG, snet-atlas | same, `--remote 10.10.2.5:50000` | `Allow`, rule `Allow-SQL-From-Atlas-Subnet` |
| Windows Firewall (on the VM) | `Get-NetFirewallRule -Group ShopLite \| Where-Object DisplayName -like '*1433*' \| ForEach-Object { "$($_.DisplayName): $($_.Action) from $((($_ \| Get-NetFirewallAddressFilter).RemoteAddress) -join ', ')" }` | Block from everything but `10.10.2.0/27`; Allow from `10.10.2.0/27` |
| From snet-atlas, end to end | see below | `open` |

There's no other machine in snet-sql to test from, so the neighbour check uses Network Watcher's IP
flow verify (it evaluates the NSG for a made-up source address) plus the Windows Firewall rule listing.

The end-to-end check runs **inside atlas-api** (it lives in snet-atlas). Wake a replica first with the
health URL, then:

```bash
curl -s "https://$API_FQDN/health" > /dev/null
az containerapp exec -g "$RG_ATLAS" -n ca-atlas-api \
  --command "python -c \"import socket; socket.create_connection(('$VM_PRIVATE_IP', 1433), 5); print('open')\""
```

`open` means both layers let snet-atlas through (a TCP connection only: no credentials, and the API
has none). The SQL login itself is proved by the first job run (section 11).

Resume traffic (step 10.1 of the maintenance window).

---

## 11. First runs

1. **Run the job by hand** (any hour: `--drain` doesn't check the window):
   ```bash
   az containerapp job start -g "$RG_ATLAS" -n job-atlas-worker
   az containerapp job execution list -g "$RG_ATLAS" -n job-atlas-worker -o table
   ```
   Expect **Succeeded**, and in the portal (job → Execution history → the run → Console logs):
   `queue drained: 0 incident(s) investigated`.

   **Queue a manual investigation** (how investigations start while alerts are parked; the dashboard's
   "Investigate now" sends the same). The write token **and** `X-Atlas-User` (who asked: recorded with
   the incident; without it atlas-api answers 401):
   ```bash
   curl -s -X POST "https://$API_FQDN/investigate" \
     -H "Authorization: Bearer $WRITE_TOKEN" -H "X-Atlas-User: <your name or email>" \
     -H "Content-Type: application/json" \
     -d '{"symptom": "routine check: is everything healthy?", "minutes": 60}'
   ```
   It answers `{"incident_id": N, ...}`. Add `"routine": true` for the routine-check budget ($0.50; a
   quick health check), or leave it out for the full budget (game days, evaluation, real problems).
   Then run the job again (above): its log says `investigating incident N`.
**Steps 2–3: skip while alerts are parked** (2026-12-12: no alert rules exist; they need section 5).

2. **Connect the action group** (`ag-shoplite-email`, Azure portal → Monitor → Alerts → Action
   groups → Edit → Actions): **+ Secure webhook**, name `atlas-api`, Object ID = **`app-atlas-webhook`'s
   Object ID**, URI = `https://<API_FQDN>/alerts`, **Enable the common alert schema: Yes**. Save. The
   email action stays.
3. **Test action group** (same page) → sample type **Log search alert** (any common-schema type) →
   Test. Expect the webhook to succeed. The sample's rule isn't in the wake list, so it's received
   and **ignored**: a test that proves the caller check without spending a model budget.

---

## 12. Confirm the secure webhook's token (decision 12)

> **Skip while alerts are parked** (2026-12-12: no alert rules exist; investigations are started by hand,
> from the CLI or the dashboard). Do this section when alerts are resumed.

Microsoft doesn't document the token's audience, issuer or roles, so the first call decides. In
the portal: `ca-atlas-api` → **Log stream** (or Monitoring → Logs), during the test in 11.3.

| You see | Meaning | Do |
|---|---|---|
| `alert … -> ignored, incident None [entra]` | Signature, audience, issuer and role all matched | Nothing. Note "confirmed <date>" in runbook §23. |
| `webhook refused: token rejected: InvalidAudienceError … (aud=…, iss=…, roles=…)` | The token's `aud` (shown, unverified) is a form of the app's ID we didn't list | If the shown `aud` is `app-atlas-webhook`'s client ID or App ID URI in another form, add it to `ATLAS_WEBHOOK_AUDIENCE`; anything else: stop and ask |
| `webhook refused: token rejected: InvalidIssuerError … (iss=…)` | An issuer form we didn't expect | Don't loosen the check by hand: bring the shown `iss` to Claude Code |
| `webhook refused: token has no 'ActionGroupsSecureWebhook' role` | No `roles` claim | Re-run Microsoft's script (step 5.3); only if it still fails, `ATLAS_WEBHOOK_ROLE=none` (and note it in §23) |

Change a setting with `az containerapp update -g "$RG_ATLAS" -n ca-atlas-api --set-env-vars NAME=value`
and test again.

**If the secure webhook can't be made to work** (decision 18's fallback, weaker): a plain **Webhook**
action with `https://<API_FQDN>/alerts?token=<a long random token>`, and on the app
`ATLAS_WEBHOOK_AUTH=token` plus `ATLAS_WEBHOOK_TOKEN` as a secret (`secretref:`). Weaker because the
token sits in the action group's configuration and in any log that records URLs (atlas-api's own
logs never do). Record the choice in runbook §23.

---

## Deploy a new image

After **Atlas image** pushed a new `<sha>`:

```bash
IMAGE="$ACR.azurecr.io/atlas:<sha>"
az containerapp update -g "$RG_ATLAS" -n ca-atlas-api --image "$IMAGE"
az containerapp job update -g "$RG_ATLAS" -n job-atlas-worker --image "$IMAGE"
```

The job's next run uses it. Roll back the same way with the previous SHA. Store migrations (a new
`NNN_*.sql`) go to the `production` branch **before** the new image, as in section 6.

---

## 13. Tear down and recreate the environment (the normal routine: up for a session, down after)

The environment is what carries the static public IP and the Standard Load Balancer (cost items 2–3).
Removing it stops those charges; everything slow to set up stays.

**Kept:** the registry and its images, `id-atlas` and `id-github-atlas` and their roles, the subnet
and the NSG rule (Bicep), the Windows Firewall rules, `app-atlas-webhook`, the
Neon store and its data.

**Tear down** (in this order; Microsoft doesn't say whether deleting an environment deletes its apps,
so delete them first):

1. Action group `ag-shoplite-email` → **remove the `atlas-api` webhook action** (otherwise every
   alert retries against a dead URL; the email keeps working). Skip while alerts are parked: there's
   no webhook action.
2. ```bash
   az containerapp job delete -g "$RG_ATLAS" -n job-atlas-worker --yes
   az containerapp delete -g "$RG_ATLAS" -n ca-atlas-api --yes
   az containerapp env delete -g "$RG_ATLAS" -n cae-atlas --yes
   ```
3. Check nothing billable remains: `az resource list --tag app=atlas -o table` and the portal's
   resource groups (the environment's managed resource group, with the IP and the load balancer,
   should be gone).

Alerts meanwhile are email-only; nothing is queued.

**Recreate:** the environment gets a **new address** every time, so everything that points at it follows:

1. Section 6: paste the secrets from the Passwords app (migrations are already applied).
2. Sections 7, 8, 9: the environment, atlas-api, the job.
3. Sections 11.2–11.3: the action group's secure webhook with the **new** `https://<API_FQDN>/alerts`
   (skip while alerts are parked).
4. **Vercel → the dashboard project → Environment Variables → `ATLAS_API_URL` = the new `https://<API_FQDN>`
   → Redeploy** (a deployment keeps the values it was built with; `atlas/setup/vercel-dashboard.md`).
5. Section 12 if the token check isn't confirmed yet (skip while alerts are parked); section 10's VM changes stay done, repeat only its
   10.3 checks.

About 20 minutes. No custom domain for now (decided 2026-12-11): the address changes and these steps follow it.

---

## Checklist

- [ ] 0. Priced; monthly total written into runbook §23
- [ ] 2. What-if showed only the NSG rule and the subnet; deployed; `SUBNET_ID` noted
- [ ] 3. Registry; `id-github-atlas` (AcrPush); GitHub secret and variable; first image pushed
- [ ] 4. `id-atlas` with AcrPull, Log Analytics Reader, Cognitive Services User (no ADX: Log Analytics only)
- [ ] 5. `app-atlas-webhook`, App ID URI, Microsoft's script run (**skip while alerts are parked**)
- [ ] 6. Migrations 001–006 on the `production` branch
- [ ] 7–9. Environment, atlas-api (health 200; `/alerts` 401 without a token, or 500 while alerts are parked), the job
- [ ] 10. 🔧 Maintenance window: listener checked, firewall exception, all six checks as expected
- [ ] 11. Job run succeeded (secure webhook and test: **skip while alerts are parked**)
- [ ] 12. Token claims confirmed (or the fallback chosen and recorded) (**skip while alerts are parked**)
