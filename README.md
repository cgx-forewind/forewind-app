# Forewind — predictive maintenance intelligence engine (Team CGX)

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

Requirements: Python ≥ 3.10, Node ≥ 18. The trained models and the replay data are in `ml/artifacts/` on this machine. Model binaries are git-ignored:
after a fresh clone run `download-data`, `prepare-data` and `train-models` (or copy `ml/artifacts/`) first.

```bash
python scripts/forewind.py setup          # .venv + Python deps + frontend deps, creates .env
python scripts/forewind.py start-all      # builds the frontend, serves UI + API on http://127.0.0.1:8787
```
Open http://127.0.0.1:8787 (API docs at `/docs`). Then follow [docs/DEMO_GUIDE.md](docs/DEMO_GUIDE.md).

Development mode (hot reload): `python scripts/forewind.py start-backend` and, in a second terminal,
`python scripts/forewind.py start-frontend` → http://localhost:5173 (Vite proxies `/api` to the engine).

| Command (`python scripts/forewind.py …`) | What it does |
|---|---|
| `setup` | virtual env, dependencies (pip uses the OS certificate store), `.env` |
| `download-data` | CARE (5.5 GB), Siemens, Greek — resumable, checksum-verified, manifests in `data/manifests/` |
| `prepare-data` | inspection + Bronze → Silver → Gold |
| `train-models [--quick] [--benchmark]` | train, calibrate, evaluate, build the replay pack, MLflow run (`--quick` = bounded subset, not full validation; `--benchmark` = re-run the model-family and alert-design benchmarks first) |
| `evaluate-untouched` | one-shot evaluation of the frozen procedure on Wind Farm C |
| `compare-baseline` | baseline-versus-improved tables (`ml/artifacts/phase2_comparison.md`) |
| `check-llm [--full]` | live round trip to the Databricks LLM endpoint; `--full` also runs the assistant on the real engine as every role |
| `evaluate-models` | print the stored evaluation summary |
| `start-backend` / `start-frontend` / `start-all` | run the app |
| `run-tests` | pytest (models + backend) + frontend type-check + production build |
| `e2e` | Playwright browser tests against a running `:8787` |
| `verify-installation` | artifacts, API health and an end-to-end replay scenario |
| `demo-check` | the three final demo scenarios, twice, through the API of a running `:8787`; compares both runs and resets |
| `evidence` | rebuild `docs/TECHNICAL_EVIDENCE.md` from the stored artifacts |
| `pack-artifacts` / `databricks-preflight` | gzip model files over the 10 MB Databricks Apps limit / read-only deployment checks |
| `all [--quick]` | everything from scratch |

Wrappers: `scripts/forewind.ps1`, `scripts/forewind.sh`. On Windows run npm builds through the script (or PowerShell):
Git Bash rewrites the `/api/engine` setting into a Windows path.

## What is real, what is not

| | |
|---|---|
| **Real** | CARE to Compare SCADA data (CC BY-SA 4.0); models trained and evaluated on it; alerts fire only when the model output crosses thresholds calibrated on validation events; all metrics in the docs |
| **Simulated, labelled** | technicians, calls, electricity prices, cost assumptions and past-months ledger, maintenance outcomes, rated power (CARE power is normalised), wind beyond the end of the dataset |
| **Unavailable (returned as null)** | failure probability, failure horizon, remaining useful life, uncertainty band — there are only 7 independent documented bearing failures, far too few to train and calibrate such models |

Headline results after phase 2 (small samples — read [docs/PHASE2_REPORT.md](docs/PHASE2_REPORT.md)):

| | Phase 1 | Phase 2 |
|---|---|---|
| Alerts on healthy data, Farm A / B (per turbine-year) | 31.1 / 10.1 | 3.9 / 4.0 |
| False alarms in normal test windows, Farm A / B (per turbine-year) | 36.9 / 24.5 | 9.2 / 6.1 |
| False critical alerts in normal test windows | 1 | 0 |
| Test bearing events detected | 2 of 2 | 2 of 2 |
| Test anomalies of any kind detected | 5 of 7 | 2 of 7 |
| Untouched Farm C, false alarms in 29 normal windows (per turbine-year) | — | 4.2 |

False alarms fell about four-fold, at the cost of missing most non-bearing anomalies. The test events were already
seen in phase 1 (exposed benchmark); Farm C is the only untouched evaluation and contains no bearing failure. An
external Siemens gearbox-bearing failure is **not** detected — it leaves no trace in that dataset's channels
([docs/EXTERNAL_VALIDATION.md](docs/EXTERNAL_VALIDATION.md)).

Phase 3 (hackathon readiness) keeps these models unchanged and adds: the phase-1 detector as an **advisory-only**
second pathway, a configurable **human authorization** before any emergency call-out, a multi-turn assistant, a
reproducible three-scenario demo (`demo-check`) and Databricks packaging that passes a local preflight. Not done,
because no workspace credentials exist: the Databricks deployment and any live LLM call
([docs/PHASE3_REPORT.md](docs/PHASE3_REPORT.md)).

## Repository layout

```
Frontend/cgx-connect/   existing React app (design unchanged; now wired to the engine)
backend/app/            FastAPI engine: api/, schemas/, database/, services/, intelligence/
backend/tests/          API + workflow + unit tests
ml/datasets/            download.py, inspect_data.py, preprocess.py (Bronze → Silver)
ml/features/            build_features.py (Gold)
ml/training/            normal behaviour, anomaly detector, benchmarks (model families, alert design), untouched
                        evaluation, baseline comparison, failure/RUL gates, external validation, train_all.py
ml/inference/           engine.py (one scoring path for training and serving), evidence.py (alert logic), build_replay.py
ml/artifacts/           trained models, thresholds, metrics, model cards, replay pack, model_manifest.json (SHA-256)
ml/baselines/           phase-1 artifacts kept as the versioned baseline
ml/notebooks/           Databricks notebooks (Bronze/Silver/Gold Delta, training, registration)
data/manifests/         dataset provenance (raw / processed data are git-ignored)
e2e/                    Playwright tests
scripts/                task runner
docs/                   architecture, datasets, training, evaluation, API, Databricks, demo, implementation report
app.yaml, databricks.yml, package.json    Databricks Apps / bundle configuration (see docs/DATABRICKS_INTEGRATION_REPORT.md)
tools/                  git-ignored local tools (Databricks CLI used for the offline bundle check)
```

## Configuration

Copy `.env.example` to `.env`. Important keys: `FOREWIND_AUTH_MODE` (`demo` | `databricks`), `FOREWIND_USER_ROLES`,
`DATABASE_URL` (SQLite by default; Lakebase on Databricks), `DATABRICKS_HOST` / `DATABRICKS_TOKEN` / `LLM_ENDPOINT`
(assistant LLM; without them the assistant prints labelled deterministic tool output — live check:
`python scripts/check_llm.py`, details in `docs/LLM_INTEGRATION.md`), `MAINT_*` (simulated safety
policy), `FOREWIND_RATED_KW`, `FIN_*`, `PRICE_SOURCE`, `AUTO_DISPATCH_ENABLED`, `FOREWIND_OPERATIONS_MODE` (`simulated` | `real`),
`DISPATCH_REQUIRE_HUMAN_AUTHORIZATION`, `GENERAL_DETECTOR_ENABLED`. `GET /api/assumptions` lists every assumed value.

## Documentation

[Architecture](docs/ARCHITECTURE.md) · [Dataset report](docs/DATASET_REPORT.md) · [Model training](docs/MODEL_TRAINING.md) ·
[Model evaluation](docs/MODEL_EVALUATION.md) · [API reference](docs/API_REFERENCE.md) ·
[Databricks deployment](docs/DATABRICKS_DEPLOYMENT.md) · [Demo guide](docs/DEMO_GUIDE.md) ·
[Implementation plan](docs/IMPLEMENTATION_PLAN.md) · [Implementation report](docs/IMPLEMENTATION_REPORT.md) ·
[**Final readiness**](docs/FINAL_HACKATHON_READINESS.md) · [**Final demo guide**](docs/FINAL_DEMO_GUIDE.md) · [**Databricks integration**](docs/DATABRICKS_INTEGRATION_REPORT.md) · [**Final test results**](docs/FINAL_TEST_RESULTS.md) · [**Phase 2 report**](docs/PHASE2_REPORT.md) · [**Phase 3 readiness report**](docs/PHASE3_REPORT.md) ·
[**Technical evidence**](docs/TECHNICAL_EVIDENCE.md) · [External validation](docs/EXTERNAL_VALIDATION.md) · [LLM integration](docs/LLM_INTEGRATION.md)

## Data licences and attribution

- CARE to Compare — Gück, Roelofs, Faulstich, *Wind Turbine SCADA Data For Early Fault Detection*, Zenodo,
  doi:10.5281/zenodo.10958774, CC BY-SA 4.0. The replay pack in `ml/artifacts/replay/` is a derived extract of this
  dataset and is shared under the same licence.
- Siemens 2 MW SCADA dataset (wind farm on the Baltic coast, Poland) — Mendeley Data, doi:10.17632/3sys4562ny.2, CC BY 4.0.
- Greek wind farm monitoring dataset — Zenodo, doi:10.5281/zenodo.14546480, CC BY 4.0.
