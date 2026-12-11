# Foundry: the model for Atlas (Phase 6, Part C1)

Atlas's investigator calls **Claude Sonnet 5.5** on **Microsoft Foundry** through Anthropic's
Messages API, signed in with **your Azure login** (Microsoft Entra ID). There is **no API key**
anywhere: not in `.env`, not in code.

> **You do every step here in the portal** (https://ai.azure.com and https://portal.azure.com).
> Claude Code doesn't create or change Azure resources.

| What | Name | State |
|---|---|---|
| Resource group | `rg-atlas` | exists |
| Foundry resource | `foundry-ai-atlas` | exists |
| Foundry project | `atlas` | exists |
| Model | `claude-sonnet-5-5` (Messages API, hosted on Azure, 1M context, 128K output) | available in the project |
| Deployment | `claude-sonnet-5-5`, **Global Standard**, 50,000 tokens/min, 50 requests/min | **deployed** (sign-in check passed 2026-12-09) |
| Role for your account | **Cognitive Services User** on `foundry-ai-atlas` | done |
| Budget alert | on `rg-atlas` | **step 4** (recommended) |

Sources (read 2026-12-01): Anthropic, "Claude in Microsoft Foundry"
(platform.claude.com/docs/en/build-with-claude/claude-in-microsoft-foundry); Microsoft, "Use Claude
models in Foundry" (learn.microsoft.com/azure/ai-foundry/foundry-models/how-to/use-foundry-models-claude).

---

## 1. Deploy the model

Foundry portal → project **`atlas`** → the model catalog → **Claude Sonnet 5.5** → **Deploy**:

| Setting | Value | Why |
|---|---|---|
| Deployment name | `claude-sonnet-5-5` (the default) | It's what Atlas sends as `model` (`ATLAS_MODEL_DEPLOYMENT`). If you choose another name, also set `ATLAS_MODEL_ID=claude-sonnet-5-5` so Atlas can price it. |
| Deployment type | **Global Standard** (the cheaper choice) | A **US Data Zone Standard** deployment keeps processing in the US but costs **1.1×**: if you pick it, set `ATLAS_PRICE_MULTIPLIER=1.1`. |
| Rate limit / quota | ShopLite's: **50,000 tokens per minute, 50 requests per minute** | Atlas makes one call at a time; a call carries up to ~40,000 tokens late in an investigation, so 50K/min is enough (the SDK retries a 429 with backoff). |

Claude models are billed through **Azure Marketplace** at Anthropic's standard per-token rates
($2 per million input tokens, $10 per million output for Sonnet 5.5, read 2026-12-01). The portal may
ask you to accept the offer's terms the first time: that's expected.

Deploying needs **Contributor** (or Owner) on `rg-atlas` (Microsoft's prerequisite).

**Quota and the free trial (seen 2026-12-09):** on the Azure free-trial subscription the quota for
Claude was **zero**, so nothing could be deployed. It became available after upgrading the
subscription to **pay-as-you-go**. If the deploy dialog offers no quota, check the subscription type
first.

## 2. Let your account call it

Azure portal → **`foundry-ai-atlas`** (the resource, not the resource group) → **Access control (IAM)**
→ **Add role assignment** → **Cognitive Services User** → **User, group, or service principal** → your
account → **Review + assign**. (Anthropic's page also names **Foundry User** as an alternative; either
is enough to call a deployment. Phase 7 gives Atlas's hosted version its own managed identity
instead.)

It can take a few minutes to take effect.

## 3. Settings, then a one-cent check

In the **root `.env`**:

```
ATLAS_FOUNDRY_RESOURCE=foundry-ai-atlas
ATLAS_MODEL_DEPLOYMENT=claude-sonnet-5-5
ATLAS_PRICE_MULTIPLIER=1.0        # 1.1 for a US Data Zone Standard deployment
```

Sign in (`az login`, the same account as step 2), then from the repo root:

```bash
ATLAS_FOUNDRY_INTEGRATION=1 atlas/.venv/bin/python -m pytest atlas/tests/test_investigator_live.py -k foundry -v -s
```

It makes **one** tiny call (about 40 input and 5 output tokens: a fraction of a cent) and prints the
model, the tokens, and the cost.

| Error | Cause and fix |
|---|---|
| `ATLAS_FOUNDRY_RESOURCE is not set` | The root `.env` line is missing or still `replace-me` |
| `401` / `DefaultAzureCredential failed` | Not signed in: `az login` (and `az account show` is the right tenant) |
| `403` | The role from step 2 is missing on **this** resource, or not in effect yet (wait 5–10 minutes) |
| `404` / "deployment not found" | `ATLAS_MODEL_DEPLOYMENT` isn't the deployment's exact name |
| `No price for model ...` (from Atlas, before any call) | The deployment has another name: set `ATLAS_MODEL_ID=claude-sonnet-5-5` |
| `400` naming a feature | Hosted-on-Azure deployments don't support some features (code execution, newer web tools, Files API); Atlas uses none of them, so report it |

## 4. A budget alert (recommended)

Atlas caps each investigation at **$1.00** (`ATLAS_MAX_COST_USD`), but a cap per investigation isn't a
cap per month. Azure portal → **Cost Management** → **Budgets** → **Add**, scope **`rg-atlas`**, a
monthly amount you're comfortable with (e.g. **$15**), alerts at 50%, 80% and 100% to your email.
Azure's cost data lags by several hours, so it's a backstop, not a brake.

## 5. Record it

In the runbook (`knowledge/runbooks/shoplite-production.md`, section 23): the deployment name and type,
the date, and your budget amount.

## Checklist

- [ ] `claude-sonnet-5-5` deployed in project `atlas` (name and type noted)
- [ ] Your account: **Cognitive Services User** on `foundry-ai-atlas`
- [ ] Root `.env`: `ATLAS_FOUNDRY_RESOURCE`, `ATLAS_MODEL_DEPLOYMENT` (and `ATLAS_MODEL_ID` / `ATLAS_PRICE_MULTIPLIER` if needed)
- [ ] The one-cent check passes
- [ ] Budget alert on `rg-atlas`
