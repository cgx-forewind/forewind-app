# Databricks integration report

Forewind (formerly RotorIQ), 30 November 2026. Workspace `https://diggibyte.databricks.com`, workspace ID
`7474658283989058`, CLI profile `rotoriq`, team catalog `team_skf`.

Every line below is one of four states: **cloud verified** (observed on the workspace), **locally tested**,
**implemented** (code exists, not exercised on the workspace) or **blocked**.

## Summary

| Service | State | Evidence |
|---|---|---|
| Model Serving: Claude Sonnet 5.5 (`databricks-claude-sonnet-5-5`) | **Cloud verified** | `scripts/check_llm.py --full` passes against the real endpoint: tool calling, three roles, multi-turn |
| Unity Catalog schema, volume, Bronze / Silver / Gold tables | **Cloud verified** | created and read back; row counts below |
| MLflow experiment with the existing models and metrics | **Cloud verified** | run `47935c9c6a83418693639aaaed843f97` |
| Unity Catalog model registry | **Cloud verified**, one model | `team_skf.forewind.nbm_farm_b_rotor_bearing_1` version 1 |
| Bundle (`databricks.yml`) | **Cloud verified**: validates, files uploaded, job definition created | `databricks bundle validate -t dev` → `Validation OK!` |
| Databricks App `forewind` (frontend + backend + models + assistant) | **BLOCKED** | deploy refused: 403, our login lacks CAN_MANAGE on the app |
| App service principal → serving endpoint permission | **Blocked** with the app | declared in the bundle (`CAN_QUERY`); applied only when the deploy succeeds |
| Training job `forewind-training` (Bronze → Silver → Gold → train → register on the full dataset) | **Implemented**, not run | definition exists in the workspace; running it is a full cloud training and was not authorized |
| Lakebase | **Not provisioned** by decision | opt-in in `app.yaml` / `databricks.yml`; connection code tested against a fake client only |

## 1. The HTTP 303 problem

- **Cause.** `diggibyte.databricks.com` is a hostname shared by several workspaces. A REST request that does not say
  which workspace it is for is answered with `303 → /login`, or `401`/`403` on other APIs, even with a valid
  credential. The Databricks CLI sends the workspace ID from its profile; our Python client did not.
- **Proof.** The same request with the same token: without the header `303`; with
  `X-Databricks-Org-Id: 7474658283989058` → `200` and a real completion. This held for the personal access token
  and for the CLI's OAuth token alike. The token itself was valid (36 characters, correct format, no whitespace).
- **Fix.** New setting `DATABRICKS_WORKSPACE_ID`; when set, the client sends that header on the inference request
  and on the service-principal token request. Databricks Apps injects this variable, so the deployed app needs no
  extra configuration. A redirect now produces a clear message naming the setting.
- **Second local obstacle.** This machine's antivirus inspects TLS (certificates are issued by "Norton Web/Mail
  Shield"). On Windows the client now trusts the operating-system certificate store. Verification is never
  disabled.

Two further defects appeared only against the real model, and are fixed:

- Claude Sonnet 5.5 rejects the `temperature` parameter (HTTP 400). The client drops it after the first refusal.
- The model spends part of its output budget on reasoning. With the old limit of 700 tokens, long answers came back
  with reasoning only and no text ("empty answer"). The limit is now `LLM_MAX_TOKENS`, default 4000.

Authentication in the deployed app does not use the personal token: it uses the app's own service principal
(`DATABRICKS_CLIENT_ID` / `DATABRICKS_CLIENT_SECRET`, injected by the platform), with the Databricks SDK's unified
authentication as a fallback. The local `.env` is git-ignored and is not in the upload set (checked in the
workspace file listing).

## 2. Unity Catalog — `team_skf.forewind`

Created by `python scripts/databricks_native.py`, read back by its `verify` step
(`logs/databricks_native_status.json`).

| Object | Content | Rows |
|---|---|---|
| Volume `raw` → `replay/` | the three demo events: real CARE to Compare SCADA rows, unchanged | 3 parquet files + catalog |
| Volume `raw` → `model_outputs/` | what the stored models compute for those rows (expected values, residuals, risk index, level) | 3 parquet files |
| Volume `raw` → `models/` | model manifest and recorded evaluation metrics | 2 files |
| `bronze_scada_replay` | raw rows + source file + ingestion time | 137,298 |
| `silver_scada_10min` | de-duplicated, with `turbine_id` and source event | 137,298 |
| `gold_model_outputs` | model outputs per turbine and timestamp | 137,298 |
| `gold_turbine_daily_risk` | daily maximum risk index and rows per level | 982 |

Honest scope: these tables cover the three demo events, not the full 26 GB training dataset. The model outputs in
Gold were computed on a laptop with the stored models and uploaded; no model ran on Databricks compute. The team
SQL warehouse (`team-skf-warehouse`, 2X-Small) was started for the table builds and stops by itself.

## 3. MLflow and model registry

- Experiment `/Users/yali@busch-peine.de/forewind-predictive-maintenance` (ID `1876187173050491`).
- Run `rotoriq-20261129-6ee117aa70`: the parameters and metrics recorded at training time, and the complete
  artifact folder. Tagged `retrained = false`. **Nothing was retrained.**
- Registered in Unity Catalog: `team_skf.forewind.nbm_farm_b_rotor_bearing_1` v1 (Farm B rotor-bearing
  normal-behaviour model, with signature). Only this model is registered as a separate entry; the Farm A models
  are inside the run's artifact folder.
- The running app does not load models from the registry. It loads the files listed in `model_manifest.json`,
  each checked against its SHA-256. The registry entry is for governance and lineage.

## 4. The app deployment — blocked

`databricks bundle deploy -t dev` uploads the files and then fails:

```
cannot update resources.apps.forewind_app: The user is not authorized to make the request,
please assign the user: 73285871014373 CAN_MANAGE permission for the app: forewind. (403 PERMISSION_DENIED)
```

The app `forewind` was created on 26 November by christian@busch-peine.de and has never had a deployment. Its
compute is running. The team confirmed it is ours.

**To unblock** (Christian, or a workspace admin): Compute → Apps → forewind → Permissions → add
`yali@busch-peine.de` as *Can manage*. Or:

```
databricks apps update-permissions forewind --json "{\"access_control_list\":[{\"user_name\":\"yali@busch-peine.de\",\"permission_level\":\"CAN_MANAGE\"}]}"
```

**Then, from the repository root:**

```
tools\databricks-cli\databricks.exe bundle deploy -t dev -p rotoriq
tools\databricks-cli\databricks.exe bundle run forewind_app -t dev -p rotoriq
tools\databricks-cli\databricks.exe apps get forewind -p rotoriq
```

Expected URL: `https://forewind-7474658283989058.aws.databricksapps.com` (it exists today but serves no code).

What is ready for that moment, all checked locally by `python scripts/forewind.py databricks-preflight`:

- upload set of 241 files, about 159 MB, no file over the 10 MB Apps limit;
- 39 primary and 29 advisory model files present and SHA-256 verified, three shipped gzip-compressed and inflated
  at load;
- the three replay files; the built frontend, matching the current sources;
- start command `python -m backend.app` on `DATABRICKS_APP_PORT`;
- the serving endpoint attached as an app resource with Can Query;
- role switcher enabled (`FOREWIND_AUTH_MODE=demo`) so one signed-in account can show all three roles;
- operations mode `simulated`; SQLite storage on the app's disk (state is lost on restart).

**Not verified, because nothing has run on the Apps runtime:** dependency installation time, the `lightgbm` native
library, cold-start time, page refresh on deep links, and the service-principal call to the endpoint. After the
first deploy, check in this order: app logs → `/api/readiness` → open the UI → ask the assistant one question →
Auto Yellow → Auto Red.

## 5. What was changed on the workspace

Created: schema `team_skf.forewind` with one volume, four tables and one registered model; one MLflow experiment
and run; the job definition `[dev …] forewind-training` (never run); bundle files under
`/Workspace/Users/yali@busch-peine.de/.bundle/forewind/dev`. Started: the team SQL warehouse, for the table builds.
Not touched: any other team's app or resource. The `forewind` app itself is unchanged.
