# Databricks deployment — checklist (prepared, NOT deployed)

**Status: not deployed.** This machine has no Databricks CLI, workspace URL, token or profile, so nothing below has
run against a workspace. What could be checked locally was checked; the rest is listed as open.

## What was validated locally

| Check | Result |
|---|---|
| `app.yaml`, `databricks.yml` parse as YAML | passed |
| The three notebooks compile (`py_compile`) | passed |
| The app command (`uvicorn backend.app.main:app`) serves UI + API from one process | passed (this is how the local server and all tests run) |
| `ROTORIQ_AUTH_MODE=databricks` role mapping from `X-Forwarded-Email` | covered by backend tests |
| Model artifacts load only after SHA-256 verification | covered by model tests |
| LLM client against the model-serving wire format | 38 mock-transport tests; **no live call** |
| `databricks bundle validate` | **not run** (no CLI, no credentials) |
| Lakebase / Postgres | **not run** (driver `psycopg` installed; no Postgres available locally) |
| Apps build of a mixed Node + Python tree | **not run** |

Fixed in phase 2 while reviewing the configuration:

- `databricks.yml` now has a `sync` block. Bundle sync honours `.gitignore`, which excludes model binaries and the
  frontend build; without the explicit `include` the app would deploy without models or UI.
- `requirements.txt` gained `lightgbm`, `catboost` (two channels use them), `psycopg[binary]` and `pyyaml`.

## Required before deployment

| # | Item | Exact requirement |
|---|---|---|
| 1 | Workspace | Databricks workspace with **Databricks Apps**, **Unity Catalog**, serverless jobs and **Lakebase** enabled |
| 2 | CLI | Databricks CLI ≥ 0.229 (bundles with `apps` resources): `databricks -v` |
| 3 | Login | `databricks auth login --host https://<workspace-url>` (user or service principal) |
| 4 | Permissions (deployer) | `USE CATALOG` on the target catalog; `CREATE SCHEMA` (or an existing schema with `CREATE TABLE`, `CREATE VOLUME`, `CREATE MODEL`); permission to create jobs and apps |
| 5 | Permissions (app service principal) | `CAN QUERY` on the LLM serving endpoint; connect + `CREATE` on the Lakebase database; `READ VOLUME` if artifacts are read from the Volume |
| 6 | Catalog / schema / volume | defaults `main` / `rotoriq` / `raw` — override with `--var catalog=... --var schema=... --var volume=...` |
| 7 | Lakebase | a database instance and database; connection string `postgresql+psycopg://<user>:<password>@<host>:5432/<db>?sslmode=require` |
| 8 | LLM endpoint | an approved chat endpoint with tool calling; default name in `app.yaml`: `databricks-meta-llama-3-3-70b-instruct` |
| 9 | App secrets (referenced by `valueFrom` in `app.yaml`) | `rotoriq-lakebase-url` (item 7), `rotoriq-workspace-host` (workspace URL), `rotoriq-serving-token` (token allowed to query item 8) — or drop the token entry and rely on the app's own `DATABRICKS_CLIENT_ID` / `DATABRICKS_CLIENT_SECRET`, which the client supports |
| 10 | Roles | set `ROTORIQ_USER_ROLES` in `app.yaml` (`a@corp.com=senior,b@corp.com=executive,c@corp.com=technician:T-01`) and remove `ROTORIQ_DEFAULT_ROLE=senior` outside a demo |
| 11 | Data volume | ≈ 30 GB free in the Volume for the raw CARE download and extraction |

## Commands, in order

```bash
# 0. local build so the bundle can ship the UI and the verified models
python scripts/rotoriq.py build-frontend
python scripts/rotoriq.py verify-installation

# 1. validate and deploy the bundle
databricks bundle validate -t dev
databricks bundle deploy -t dev

# 2. data + training on Databricks (Bronze -> Silver -> Gold Delta, train, MLflow, register in Unity Catalog)
databricks bundle run rotoriq_training -t dev

# 3. start the app, then check it
databricks bundle run rotoriq_app -t dev
databricks apps get rotoriq                      # shows the URL and state
curl -H "Authorization: Bearer $(databricks auth token | jq -r .access_token)" https://<app-url>/api/health
curl -H "Authorization: Bearer ..." https://<app-url>/api/models/status      # expect "loaded": true and the model version

# 4. live LLM check (from a shell with DATABRICKS_HOST, LLM_ENDPOINT and a credential set)
python scripts/check_llm.py                      # must print PASS
```

## Verify after deployment (acceptance)

1. `/api/models/status` returns `loaded: true`, `artifact_integrity: "sha256 verified at load"` and version
   `rotoriq-20261129-6ee117aa70` (or the version trained on Databricks).
2. Signing in as a mapped senior, technician and executive shows three different role views; an unmapped user gets 403.
3. Demo panel → "Auto: yellow" completes; the task survives an app restart (proves Lakebase persistence).
4. The assistant answers with `llm: true` and lists the tools it used.
5. The training job run shows three green tasks, Delta tables `bronze_*`, `silver_*`, `gold_*` in the schema, an
   MLflow run, and registered models in Unity Catalog.

## Open points to resolve on first deployment

1. Whether the Apps build runs the root `npm install` / `npm run build` for a mixed tree. The checklist avoids the
   question by shipping the locally built `dist/` (step 0 + `sync.include`).
2. Size of the synced source: `ml/artifacts/` is about 120 MB (models and the replay pack).
3. Notebook 03 trains with the stored `model_selection.json` and `alert_design.json` if they are present in the
   artifacts directory on the Volume; otherwise it falls back to the phase-1 procedure plus the alert benchmark.
   Copy `ml/artifacts/normal_behavior/farm_*/model_selection.json` and `anomaly_detector/alert_design.json` there to
   reproduce the local models.
4. Notebook 03 registers only models logged as MLflow models (plain-XGBoost bearing channels); the complete artifact
   directory is logged as run artifacts. Serving happens in-process in the app, not through Model Serving.
5. `mlflow.MlflowClient.search_logged_models` needs MLflow 3; on MLflow 2 register with `runs:/<run_id>/<name>`.
6. The SQLAlchemy schema has only been exercised on SQLite. JSON columns map to Postgres `JSON`; verify table
   creation on Lakebase at first start.
7. The exact format of `DATABRICKS_HOST` injected by Apps (with or without scheme) — the client accepts both.
8. Licences: CARE is CC BY-SA 4.0 (the replay pack is a derived extract under the same licence); Siemens and Greek
   data are CC BY 4.0. Attribution is in the README and in API responses (`data_source`).
