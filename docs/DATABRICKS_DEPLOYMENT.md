# Databricks deployment — prepared and checked locally, NOT deployed

> **Update, 30 November 2026 (evening).** This document describes the state before workspace access. Since then: the
> live Claude Sonnet 5.5 endpoint is connected and verified, Unity Catalog and MLflow are populated, and the app
> deployment is blocked only on a permission. Current state: [DATABRICKS_INTEGRATION_REPORT.md](DATABRICKS_INTEGRATION_REPORT.md)
> and [FINAL_HACKATHON_READINESS.md](FINAL_HACKATHON_READINESS.md).

**Status: not deployed. Nothing below has run against a workspace.** No workspace URL, credential or CLI profile was
available. Everything that can be checked without a workspace is checked by one command:

```
python scripts/forewind.py databricks-preflight
```

It is read-only. With a logged-in CLI it also runs the workspace checks (identity, `bundle validate`, the LLM
endpoint, the catalog, whether the app already exists). It never deploys or creates anything.

## What is validated, and how

| Item | State | Evidence |
|---|---|---|
| `databricks.yml` + `app.yaml` parse, `valueFrom` references resolve to declared app resources | passed locally | preflight |
| Bundle configuration is accepted by Databricks CLI v1.28.0 | **partly**: `bundle validate` loaded the configuration and stopped at authentication (its only error) | run on 2026-11-30 without credentials |
| **Model artifact synchronisation**: every model file of both manifests is in the upload set and matches its SHA-256 | passed locally | preflight: 39 primary + 29 advisory files |
| No file over the 10 MB Databricks Apps limit | passed locally after packaging | three model files (10.4–11.1 MB) ship gzip-compressed; the engine inflates them and verifies the SHA-256 of the original bytes (`test_gzip_packed_model_file_loads_and_is_hash_verified`) |
| **Frontend build synchronisation**: `dist/` is in the upload set, its assets resolve, and it was built from the current sources | passed locally | `dist/build-info.json` holds a hash of the sources; preflight recomputes it |
| App listens on `0.0.0.0:$DATABRICKS_APP_PORT` | unit-tested | `python -m backend.app` (`backend/app/__main__.py`) |
| Role mapping from `X-Forwarded-Email` | covered by backend tests | `FOREWIND_AUTH_MODE=databricks` |
| LLM client: request shape, OAuth M2M, tool-schema restrictions | mock transport only | **no live call** — see [LLM_INTEGRATION.md](LLM_INTEGRATION.md) |
| App build and start on the Apps runtime (Python 3.11, `pip install -r requirements.txt`) | **not validated** | needs a workspace |
| Unity Catalog, MLflow registration, the training job | **not validated** | needs a workspace |
| Lakebase | **not validated** — connection code is unit-tested against a fake SDK client only | needs a database instance (paid) |

Packaging problems found and fixed in phase 3 (each would have failed the first deployment):

1. `app.yaml` used `valueFrom` names that no app resource declared. The bundle now declares the serving-endpoint
   resource, and the workspace host and the credential come from what the platform injects.
2. Three model files exceed the 10 MB per-file limit of Databricks Apps.
3. The root `package.json` would have made Apps run `npm install` and `npm run build`; the UI ships pre-built, so the
   file and the frontend sources are excluded from the upload.
4. The start command hard-coded port 8000 instead of reading `DATABRICKS_APP_PORT`.
5. The LLM tool schemas contained `pattern`, which Databricks function calling documents as unsupported.

## Exactly what is needed

| # | Item | Requirement |
|---|---|---|
| 1 | Workspace | Databricks workspace with **Databricks Apps** enabled. Unity Catalog and serverless jobs only for the optional training job |
| 2 | CLI | Databricks CLI ≥ 0.239 (apps resources in bundles). Windows: `winget install Databricks.DatabricksCLI`, or the zip from github.com/databricks/cli/releases (v1.28.0 was used for the local check; a copy is in the git-ignored `tools/` folder) |
| 3 | Login | `databricks auth login --host https://<workspace-url>` (user or service principal) |
| 4 | Deployer permissions | create apps; `CAN_MANAGE` or permission to grant `CAN_QUERY` on the LLM endpoint. Training job only: `USE CATALOG`, `USE SCHEMA`, `CREATE TABLE`, `CREATE VOLUME`, `CREATE MODEL` on the target schema, and permission to create jobs |
| 5 | App service principal | created by the platform with the app. Receives `CAN_QUERY` on the endpoint through the bundle resource. Nothing else is required for the default configuration |
| 6 | LLM endpoint | an approved chat endpoint with function calling. Default `databricks-meta-llama-3-3-70b-instruct`; override with `--var llm_endpoint=<name>`. Billed per token |
| 7 | Storage | default: SQLite on the app's local disk — **no extra resource, not persistent** (workflow state and the audit log are lost on restart or redeploy; acceptable for a resettable demo). Persistent option: Lakebase, opt-in below |
| 8 | Roles | `FOREWIND_USER_ROLES` in `app.yaml` (`a@corp.com=senior,b@corp.com=executive,c@corp.com=technician:T-01`); remove `FOREWIND_DEFAULT_ROLE=senior` outside a demo. To present all three role views from one account, set `FOREWIND_AUTH_MODE=demo` (every signed-in workspace user can then act as any role — demonstration only) |

Costs that need authorization: the app's compute while it runs (default size: up to 2 vCPU, 6 GB), LLM tokens, the
serverless training job if it is run, and Lakebase if it is enabled. The bundle creates no Lakebase instance, no
catalog, no schema and no endpoint.

## Commands, in order

```bash
# 0. local build and packaging (the bundle ships the built UI and the verified models)
python scripts/forewind.py build-frontend
python scripts/forewind.py pack-artifacts
python scripts/forewind.py verify-installation

# 1. log in, then check everything read-only
databricks auth login --host https://<workspace-url>
python scripts/forewind.py databricks-preflight          # must end with PREFLIGHT PASSED

# 2. deploy and start the app
databricks bundle validate -t dev
databricks bundle deploy -t dev
databricks bundle run forewind_app -t dev
databricks apps get forewind                              # URL and state

# 3. check the deployed app (browser, signed in): /api/readiness and /api/models/status

# 4. live LLM check from a shell with DATABRICKS_HOST, LLM_ENDPOINT and a credential set
python scripts/check_llm.py --full                       # must print PASS; writes a transcript to logs/

# OPTIONAL: data + training on Databricks (Bronze -> Silver -> Gold Delta, train, MLflow, register in Unity Catalog)
databricks bundle run forewind_training -t dev --var catalog=<catalog> --var schema=<schema>
```

## Acceptance after deployment

1. `/api/models/status`: `loaded: true`, `artifact_integrity: "sha256 verified at load"`, version
   `rotoriq-20261129-6ee117aa70`; `general_anomaly_detector.status: "loaded"`.
2. `/api/readiness`: `llm_configured: true`, `operations_mode: "simulated"`, and `storage.backend` as intended.
3. Demo panel → **Auto: yellow** and **Auto: red** complete; **Reset demonstration** returns to the healthy replay.
4. The assistant answers with "Language model · tools: …" under the message.
5. Mapped senior, technician and executive accounts see three different views; an unmapped account gets 403
   (after `FOREWIND_DEFAULT_ROLE` is removed).

## Lakebase (opt-in, paid, not validated)

1. Create or choose a database instance (needs authorization).
2. In `databricks.yml`, uncomment the `database` resource and set `instance_name`.
3. In `app.yaml`, uncomment `FOREWIND_STORAGE=lakebase` and `LAKEBASE_INSTANCE`.

The platform then injects `PGHOST`, `PGUSER`, `PGDATABASE`, `PGPORT`, `PGSSLMODE`; the password is a one-hour OAuth
token of the app's service principal, fetched through the Databricks SDK at each new connection
(`backend/app/database/db.py`, `LakebaseToken`). For a Lakebase Autoscaling project use the `postgres` resource type
and set `LAKEBASE_ENDPOINT=projects/<p>/branches/<b>/endpoints/<e>` instead of `LAKEBASE_INSTANCE`.
Alternatively set `DATABASE_URL` to any Postgres connection string.

## Open points for the first deployment

1. `lightgbm` needs the system library `libgomp`; Apps containers do not allow `apt-get`. If the import fails, Farm A
   models do not load (one channel uses LightGBM) and `/api/models/status` reports the error. Not checked.
2. Cold start: loading and hash-verifying about 160 MB of models took 20–80 s locally. Whether that fits the Apps
   startup health check on the default compute size is not checked.
3. `requirements.txt` also installs the training stack (MLflow, SHAP, CatBoost). Install time on Apps is not checked.
4. Whether the app source directory is writable. The engine falls back to the temp directory for SQLite and inflates
   packed models into the temp directory, so a read-only source tree should work — not observed.
5. Whether `DATABRICKS_HOST` is injected with or without a scheme; the client accepts both.
6. The SQLAlchemy schema has only run on SQLite. JSON columns map to Postgres `JSON`; verify table creation on
   Lakebase at first start.
7. Notebook 03 registers only models logged as MLflow models; `search_logged_models` needs MLflow 3.
8. Licences: CARE is CC BY-SA 4.0 (the replay pack is a derived extract under the same licence); Siemens and Greek
   data are CC BY 4.0. Attribution is in the README and in API responses (`data_source`).
