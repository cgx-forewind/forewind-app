# Databricks deployment (prepared — not deployed)

**Status: NOT deployed.** No Databricks workspace, token or CLI profile was available in the development
environment, so nothing below has been executed against a workspace. The configuration follows the public Databricks
documentation and must be validated on first deployment.

## What is prepared

| Track requirement | Prepared asset |
|---|---|
| Databricks Apps (frontend + backend together) | `app.yaml` (uvicorn serves API + built React app on one origin), root `package.json` (builds the frontend), `requirements.txt` |
| Unity Catalog, Volumes | `ml/notebooks/01_bronze_ingest.py` creates schema + Volume, downloads datasets into the Volume |
| Bronze / Silver / Gold Delta tables | notebooks 01 and 02 (`bronze_care_farm_*`, `silver_care_farm_*`, `gold_care_farm_*_features`) |
| Training job | `databricks.yml` job `rotoriq_training` (3 notebook tasks, serverless environment) |
| MLflow tracking + registration | `train_all.py` logs params/metrics/artifacts/models with signatures (`MLFLOW_TRACKING_URI=databricks`); notebook 03 registers to UC |
| Model Serving | optional: the registered XGBoost models can be served; the app itself scores in-process (CPU, milliseconds) |
| Lakebase | set `DATABASE_URL=postgresql+psycopg://…`; SQLAlchemy creates the tables on startup |
| LLM | `LLM_ENDPOINT` = approved Foundation Model / AI Gateway chat endpoint with tool calling |
| Auth | `ROTORIQ_AUTH_MODE=databricks`: role from `X-Forwarded-Email` via `ROTORIQ_USER_ROLES`; the demo header is ignored |

## Steps

```bash
databricks auth login --host https://<workspace>
databricks bundle validate -t dev
databricks bundle deploy -t dev
databricks bundle run rotoriq_training -t dev     # Bronze → Silver → Gold → train → register, copies ml/artifacts
databricks bundle run rotoriq_app -t dev
```

App resources / secrets to create first (referenced by `app.yaml` `valueFrom`):

| Key | Content |
|---|---|
| `rotoriq-lakebase-url` | Lakebase connection string (`postgresql+psycopg://user:pass@host:5432/rotoriq`) |
| `rotoriq-workspace-host` | workspace URL |
| `rotoriq-serving-token` | token/service-principal secret allowed to query `LLM_ENDPOINT` |

Then set `ROTORIQ_USER_ROLES` in `app.yaml` (remove `ROTORIQ_DEFAULT_ROLE=senior` outside a demo).

## Known gaps to verify on a real workspace

1. Whether the Apps build step runs the root `npm install`/`npm run build` before `pip install` for a mixed
   Node + Python source tree. Fallback: run `python scripts/rotoriq.py build-frontend` and deploy with `dist/` included.
2. `ml/artifacts/` must be present in the app source (≈ tens of MB incl. the replay pack). Notebook 03 copies it; if
   the workspace forbids that path, sync it from the Volume in an init step.
3. The notebooks import the repo as a package from the workspace files path; adjust `repo` if they are moved.
4. `mlflow.MlflowClient.search_logged_models` (MLflow 3) is used for registration; on MLflow 2 register with
   `runs:/<run_id>/<name>` instead.
5. Lakebase was not exercised (SQLite locally). The schema is plain SQLAlchemy; JSON columns map to `JSON`.
6. The LLM tool-calling loop targets the OpenAI-compatible `/serving-endpoints/<name>/invocations` API and has not
   been exercised against a live endpoint (mock-transport tests only). `python scripts/check_llm.py` performs the live
   check once credentials exist; see `docs/LLM_INTEGRATION.md`. OAuth M2M (`DATABRICKS_CLIENT_ID` /
   `DATABRICKS_CLIENT_SECRET`, injected by Databricks Apps) is supported as an alternative to `DATABRICKS_TOKEN`.
7. Dataset licences: CARE is CC BY-SA 4.0, Siemens and Greek are CC BY 4.0 — attribution is included in the docs and
   in API responses (`data_source`).
