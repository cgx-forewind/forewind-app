# RotorIQ — predictive maintenance intelligence engine (Team CGX)

Wind-turbine predictive maintenance for the SKF hackathon: a Python engine trained on **real public SCADA data**
behind the existing role-based web app (technician · senior maintenance manager · executive).

```
real SCADA rows ─► XGBoost normal-behaviour models ─► residuals ─► anomaly detectors ─► calibrated risk index
      (historical replay)                                               │ green / yellow / red (hysteresis)
                                                                        ▼
   maintenance-window optimiser ◄─ yellow ─ orchestrator ─ red ─► emergency dispatch (simulated calls, escalation)
              │ senior approval                │
              ▼                                ▼
     technician dispatch ─► task state machine ─► reports · finance · AI assistant (typed tools) ─► existing React app
```

## Quick start

Requirements: Python ≥ 3.10, Node ≥ 18. The trained models and the replay data are already in `ml/artifacts/`.

```bash
python scripts/rotoriq.py setup          # .venv + Python deps + frontend deps, creates .env
python scripts/rotoriq.py start-all      # builds the frontend, serves UI + API on http://127.0.0.1:8787
```
Open http://127.0.0.1:8787 (API docs at `/docs`). Then follow [docs/DEMO_GUIDE.md](docs/DEMO_GUIDE.md).

Development mode (hot reload): `python scripts/rotoriq.py start-backend` and, in a second terminal,
`python scripts/rotoriq.py start-frontend` → http://localhost:5173 (Vite proxies `/api` to the engine).

| Command (`python scripts/rotoriq.py …`) | What it does |
|---|---|
| `setup` | virtual env, dependencies (pip uses the OS certificate store), `.env` |
| `download-data` | CARE (5.5 GB), Siemens, Greek — resumable, checksum-verified, manifests in `data/manifests/` |
| `prepare-data` | inspection + Bronze → Silver → Gold |
| `train-models [--quick]` | train, calibrate, evaluate, build the replay pack, MLflow run (`--quick` = bounded subset, not full validation) |
| `evaluate-models` | print the stored evaluation summary |
| `start-backend` / `start-frontend` / `start-all` | run the app |
| `run-tests` | pytest (models + backend) + frontend type-check + production build |
| `e2e` | Playwright browser tests against a running `:8787` |
| `verify-installation` | artifacts, API health and an end-to-end replay scenario |
| `all [--quick]` | everything from scratch |

Wrappers: `scripts/rotoriq.ps1`, `scripts/rotoriq.sh`. On Windows run npm builds through the script (or PowerShell):
Git Bash rewrites the `/api/engine` setting into a Windows path.

## What is real, what is not

| | |
|---|---|
| **Real** | CARE to Compare SCADA data (CC BY-SA 4.0); models trained and evaluated on it; alerts fire only when the model output crosses thresholds calibrated on validation events; all metrics in the docs |
| **Simulated, labelled** | technicians, calls, electricity prices, cost assumptions and past-months ledger, maintenance outcomes, rated power (CARE power is normalised), wind beyond the end of the dataset |
| **Unavailable (returned as null)** | failure probability, failure horizon, remaining useful life, uncertainty band — there are only 7 independent documented bearing failures, far too few to train and calibrate such models |

Headline results on held-out test events (small samples — read [docs/MODEL_EVALUATION.md](docs/MODEL_EVALUATION.md)):
bearing-temperature models reach 0.7–3.6 °C test MAE (one poorly modelled channel at 7.0 °C); the alert logic
detected 3 of 5 (Farm A) and 2 of 2 (Farm B) test anomalies, including a generator bearing failure and a rotor
bearing damage about 30 days before the end of the labelled event, **but also raised false alarms on 6 of 9 normal
test windows**; an external Siemens gearbox-bearing failure was **not** detected.

## Repository layout

```
Frontend/cgx-connect/   existing React app (design unchanged; now wired to the engine)
backend/app/            FastAPI engine: api/, schemas/, database/, services/, intelligence/
backend/tests/          API + workflow + unit tests
ml/datasets/            download.py, inspect_data.py, preprocess.py (Bronze → Silver)
ml/features/            build_features.py (Gold)
ml/training/            normal behaviour, anomaly detector, failure/RUL gates, external validation, train_all.py
ml/inference/           engine.py (one scoring path for training and serving), build_replay.py
ml/artifacts/           trained models, thresholds, metrics, model cards, replay pack, model_manifest.json (SHA-256)
ml/notebooks/           Databricks notebooks (Bronze/Silver/Gold Delta, training, registration)
data/manifests/         dataset provenance (raw / processed data are git-ignored)
e2e/                    Playwright tests
scripts/                task runner
docs/                   architecture, datasets, training, evaluation, API, Databricks, demo, implementation report
app.yaml, databricks.yml, package.json    Databricks Apps / bundle configuration (prepared, not deployed)
```

## Configuration

Copy `.env.example` to `.env`. Important keys: `ROTORIQ_AUTH_MODE` (`demo` | `databricks`), `ROTORIQ_USER_ROLES`,
`DATABASE_URL` (SQLite by default; Lakebase on Databricks), `DATABRICKS_HOST` / `DATABRICKS_TOKEN` / `LLM_ENDPOINT`
(assistant LLM; without them the assistant prints labelled deterministic tool output — live check:
`python scripts/check_llm.py`, details in `docs/LLM_INTEGRATION.md`), `MAINT_*` (simulated safety
policy), `ROTORIQ_RATED_KW`, `FIN_*`.

## Documentation

[Architecture](docs/ARCHITECTURE.md) · [Dataset report](docs/DATASET_REPORT.md) · [Model training](docs/MODEL_TRAINING.md) ·
[Model evaluation](docs/MODEL_EVALUATION.md) · [API reference](docs/API_REFERENCE.md) ·
[Databricks deployment](docs/DATABRICKS_DEPLOYMENT.md) · [Demo guide](docs/DEMO_GUIDE.md) ·
[Implementation plan](docs/IMPLEMENTATION_PLAN.md) · [Implementation report](docs/IMPLEMENTATION_REPORT.md)

## Data licences and attribution

- CARE to Compare — Gück, Roelofs, Faulstich, *Wind Turbine SCADA Data For Early Fault Detection*, Zenodo,
  doi:10.5281/zenodo.10958774, CC BY-SA 4.0. The replay pack in `ml/artifacts/replay/` is a derived extract of this
  dataset and is shared under the same licence.
- Siemens 2 MW SCADA dataset (wind farm on the Baltic coast, Poland) — Mendeley Data, doi:10.17632/3sys4562ny.2, CC BY 4.0.
- Greek wind farm monitoring dataset — Zenodo, doi:10.5281/zenodo.14546480, CC BY 4.0.
