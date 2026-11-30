# Implementation report

> This is the **phase-1** report. Phase 2 (model optimisation, false-alarm reduction, workflow validation, LLM tests,
> Databricks checklist) is reported in [PHASE2_REPORT.md](PHASE2_REPORT.md); figures below refer to the baseline.

Model version `rotoriq-20261128-3054db734d`. All numbers are from executed runs; details in the linked documents.

## 1. Repository changes

**Created**

| Path | Content |
|---|---|
| `backend/app/` | FastAPI engine: `main.py`, `config.py`, `api/routes.py` (61 OpenAPI paths), `schemas/models.py`, `database/db.py`, `services/` (replay, fleet, tasks, finance, reports, snapshot, auth, demo), `intelligence/` (maintenance_optimizer, technician_dispatch, orchestrator, llm_agent) |
| `backend/tests/` | `test_engine_units.py` (optimiser, dispatch, state machine), `test_api.py` (API, roles, yellow/red workflows, agent) |
| `ml/` | `datasets/` (download, inspect_data, preprocess), `features/build_features.py`, `training/` (normal behaviour, anomaly detector, failure/RUL gates, external validation, train_all, lib), `inference/` (engine, build_replay), `tests/test_models.py`, `notebooks/` (3 Databricks notebooks), `artifacts/` (65 MB) |
| `scripts/forewind.py` (+ `.ps1`, `.sh`) | setup / download / prepare / train / evaluate / start / test / verify |
| `e2e/` | Playwright tests |
| Root | `README.md`, `.env.example`, `.gitignore`, `requirements.txt`, `app.yaml`, `databricks.yml`, `package.json`, `docs/*` |

**Modified in the existing frontend** (`Frontend/cgx-connect/`, design and layout unchanged)

`src/types.ts`, `src/contracts.ts`, `src/lib/utils.ts` (nullable values → "n/a"); `src/services/http.ts`,
`src/services/api.live.ts` (demo-role header, new endpoints); `src/store/useStore.ts` (live demo/replay actions, role
switch refresh); `src/App.tsx`, `src/components/layout/Shell.tsx`, `DemoPanel.tsx`, `src/components/common/bits.tsx`,
`chat.tsx`, `call.tsx`, `maps.tsx`, `src/components/charts/TelemetryCharts.tsx`; pages `senior/{Dashboard,Turbines,
TurbineDetail,Predictive,Optimization,Reports}`, `exec/{Dashboard,Financial,Assets}`, `tech/{Home,Task}`;
`src/engine/{telemetry,assistant}.ts` (types only); `vite.config.ts` (dev proxy), `.env.example`, `README.md`.
The old Node placeholder backend (`backend/*.mjs`, `server.mjs`) is left in place, unused. Mock mode still works.

The directory is not a git repository; nothing was committed.

## 2. Dataset status

| Dataset | Status | Size | Rows used | Labels |
|---|---|---|---|---|
| CARE to Compare (Zenodo 15846963, CC BY-SA 4.0) | downloaded, md5 verified, extracted | 5.50 GB zip → 24 GB, 95 datasets, 5,242,948 rows | Farm A 425,023 + Farm B 560,070 aligned rows (Farm C not modelled) | A: 12 anomaly / 10 normal, B: 6 / 9; 6 independent bearing episodes |
| Siemens 2 MW (Mendeley 3sys4562ny v2, CC BY 4.0) | downloaded, sha256 verified | 220 kB, 4,320 rows | external case study only | 1 gearbox-bearing failure (2012-11-09 13:00) |
| Greek farm (Zenodo 14546480, CC BY 4.0) | downloaded, md5 verified | 181 MB, 20 sheets | inspected only | fault logs (not used) |
| XJTU-SY, NREL | not downloaded (optional; reasons in `data/manifests/skipped.json`) | — | — | — |

Sensors: bearing temperatures are officially documented in Farm A (generator DE/NDE, gearbox HSS) and Farm B (rotor
bearings 1/2, generator bearings 1/2, gearbox bearings) — see [DATASET_REPORT.md](DATASET_REPORT.md).
Preprocessing: per-dataset clock alignment by content hash (0 inconsistent rows afterwards), 1,358 + 2,419 invalid
readings masked, no interpolation, 28 causal features.

## 3. Model training status

| Model | Status | Train / validation / test samples | Key metrics | Artifacts | Limitations |
|---|---|---|---|---|---|
| Normal-behaviour, Farm A (7 XGBoost regressors) | **trained** | ≈287.6k / 50.8k / 11.3k rows per channel | bearing channels: val MAE 1.18–3.16 °C, test MAE 1.51–3.64 °C, R² 0.89–0.97 | `ml/artifacts/normal_behavior/farm_A/` | transformer and hydraulic channels poorly explained (R² 0.54–0.60) |
| Normal-behaviour, Farm B (8 XGBoost regressors) | **trained** | ≈376.8k / 66.5k / 8.2k rows per channel | rotor bearings: val MAE 1.88–2.12 °C, test 1.11–2.06 °C; gearbox bearing test 0.70 °C | `…/normal_behavior/farm_B/` | generator bearing 1 poorly modelled (R² 0.26, test MAE 6.96 °C) |
| Anomaly detection + risk index, Farm A | **trained + calibrated** (`combined` chosen) | 200k healthy rows; 12 validation events; 10 test events | CARE 0.654 val / 0.576 test; test alerts: recall 0.60, precision 0.43, 37 false alarms per turbine-year | `…/anomaly_detector/farm_A/` | cannot separate normal from anomalous test windows at the benchmark threshold; 1 false red |
| Anomaly detection + risk index, Farm B | **trained + calibrated** (`cusum` chosen) | 200k healthy rows; 9 validation events; 6 test events | CARE 0.703 val / 0.572 test; test alerts: recall 1.00 (2/2), precision 0.50, 25 false alarms per turbine-year | `…/anomaly_detector/farm_B/` | 2 test anomalies only; no event reaches red |
| Failure-probability classifier | **not trained** (gate) | 7 independent failures available, ≥ 30 required | — | `…/failure_classifier/status.json` | API returns null |
| RUL | **not trained** (gate) | 6 short episodes, ≥ 20 lifecycles required | — | `…/rul/status.json` | API returns null + experimental trend |
| Siemens external case | evaluated, never trained on | 798 pre-failure rows | **failure not detected** (max 24 h \|z\| 0.45) | `…/external_validation/siemens.json` | single turbine/failure |

Full tables: [MODEL_EVALUATION.md](MODEL_EVALUATION.md). MLflow run `c61e5aeac8b94e1597b71468b54c1a63` in local `mlflow.db`.

## 4. Frontend integration

| Page | Backend source |
|---|---|
| Senior · Operations Centre | `/api/engine/snapshot` (fleet from replay rows + model levels, events, notices) |
| Senior · Turbines, Turbine detail | snapshot + `/api/engine/turbines/{id}/telemetry` (real readings, XGBoost expectation, residual, detector score, risk index) |
| Senior · Predictive | snapshot predictions (risk index, channel contributions, limitations), `/api/engine/reports` incidents |
| Senior · Optimisation | plan windows from the optimiser; approve / reject / recompute endpoints |
| Senior · Technicians | roster, ranking, assignment and simulated call state |
| Senior · Reports | `/api/engine/reports` (session work orders, alerts, held-out test results, real KPIs) + `/api/reports/generate` |
| Senior · Engine activity | `engine_events` written by the orchestrator |
| Executive · Dashboard, Financial, Assets | snapshot finance (session jobs + labelled synthetic ledger and cost assumptions) |
| Technician · Home, Task | role-scoped snapshot (own task / call only), task state machine endpoints, availability endpoint |
| Assistant (all roles) | `/api/engine/assistant` → tool layer; LLM only when a Databricks endpoint is configured |
| Demo panel, role switcher | `/api/demo/*`; `X-Demo-Role` in demo auth mode |

## 5. Testing results

| Command | Result |
|---|---|
| `python scripts/forewind.py run-tests` → `pytest backend/tests ml/tests` | **33 passed**, 0 skipped |
| …→ `npm run typecheck` (`tsc --noEmit`) | passed |
| …→ production frontend build (`vite build`) | passed |
| `python scripts/forewind.py e2e` (Playwright, Chromium, against the built app on :8787) | **5 passed**: all 15 pages load with clean console; charts; yellow workflow through the UI; report + assistant; red emergency call |
| `python scripts/forewind.py verify-installation` | all checks passed, incl. the scripted end-to-end `completed` scenario |

End-to-end lineage exercised: real CARE rows → XGBoost expectation → residual → detector → risk level → alert →
optimiser windows → senior approval (or emergency call sequence) → technician ranking and assignment → task state
machine → dashboards → generated report.

Not tested: LLM tool-calling against a live endpoint (no credentials); Databricks deployment; Lakebase; the Demo
panel's "Auto" buttons in live mode (their individual steps are covered); mock mode beyond type-check/build.

## 6. Deployment status

| | Status |
|---|---|
| Local | **ready and verified** (single process serves UI + API on :8787) |
| Databricks readiness | configuration prepared: `app.yaml`, `databricks.yml`, notebooks for UC Volume / Delta / MLflow / registration, Lakebase via `DATABASE_URL`, Databricks auth mode |
| Databricks deployed | **No.** No workspace credentials were available; nothing was validated on a workspace. See [DATABRICKS_DEPLOYMENT.md](DATABRICKS_DEPLOYMENT.md) for the open points |

## 7. Remaining limitations

- Alert precision is low and based on very few events; the system is a demonstrator, not a validated monitoring product.
- Test results are not fully blind: the detector design was revised after a quick-mode run whose test numbers were visible (thresholds were always calibrated on validation events only).
- Failure probability, failure horizon, RUL and uncertainty are unavailable by design (insufficient failure data).
- The Siemens external failure was not detected.
- CARE power is normalised: kW, MWh and lost revenue rely on an assumed rated power (A 2,000 kW, B 5,000 kW).
- Wind beyond the end of a dataset, prices, costs, the ledger, technicians and maintenance outcomes are simulated; safety limits are demo policy, not SKF-approved.
- The UI presents one incident at a time; alerts on other turbines are available through the API only.
- Hyper-parameter search is minimal (depth 5 vs 7 with early stopping); tuning / CV fits use 150k-row samples.
- Farm C, the Greek farm, XJTU-SY and NREL are not modelled; no LSTM.
- After a simulated repair the replayed sensor values keep their historical course (the engine does not alter data).

## 8. Startup

```bash
python scripts/forewind.py setup
python scripts/forewind.py start-all          # http://127.0.0.1:8787  (API docs: /docs)
# optional, to rebuild everything from the public data (≈ 6 GB download, ≈ 30 min training on 8 CPU cores):
python scripts/forewind.py download-data && python scripts/forewind.py prepare-data && python scripts/forewind.py train-models
python scripts/forewind.py run-tests && python scripts/forewind.py verify-installation
```
