# Forewind — implementation plan and frontend integration inventory

Written after the Phase 1 audit; the checklist at the bottom was updated as work progressed.

## 1. What was in the repository

| Item | Finding |
|---|---|
| Layout | Only `Frontend/cgx-connect/` (React 18 + TypeScript + Vite 5 + Tailwind + Radix + Recharts + Zustand). Not a git repository. |
| Routing | Hash router (`src/lib/router.ts`): `#/senior/*`, `#/exec/*`, `#/tech/*`; role is derived from the route area. |
| State | One Zustand store (`src/store/useStore.ts`). Live mode: polls `GET /snapshot`, re-reads after every command. Mock mode: built-in simulator (`src/engine/*`). |
| API seam | `src/services/api.ts` picks `api.live.ts` (HTTP) or `api.mock.ts` (simulator) by `VITE_DATA_MODE`. Contract in `src/contracts.ts`, `src/types.ts`, `backend/openapi.yaml`. |
| Existing backend | `Frontend/cgx-connect/backend/*.mjs`: a zero-dependency Node **placeholder** (empty snapshot, every command "not implemented", `model.mjs` throws). No model, no data. |
| Auth | None. Mock mode has a demo role switcher; live mode expected the role from the backend. |
| Baseline | `npm install` + `tsc --noEmit` pass; mock mode runs; live mode shows empty states because the placeholder backend returns nothing. |

Decision: keep the frontend and its contract, replace the placeholder with a Python/FastAPI engine that serves the
same `/api/engine/*` contract **plus** the full `/api/*` REST surface, and trains real models on real data.

## 2. Frontend integration inventory

| UI element | Before (data source) | Now (backend source) |
|---|---|---|
| Dashboard KPI cards (senior) | derived from `snapshot.fleet` (empty in live; simulator in mock) | `snapshot.fleet` built from replayed CARE rows + model levels (`services/fleet.py`); `GET /api/dashboard/senior` |
| Turbine monitoring (list, map, detail) | simulator `buildTurbineView` | `fleet.ui_turbine`: latest real sensor row, status, risk level from the trained detector |
| Sensor charts | `simulateTelemetry` (synthetic) | `GET /api/engine/turbines/{id}/telemetry` → real readings + XGBoost expectation + residual + detector score |
| Failure predictions | `predict()` closed-form surrogate | risk index + level from the calibrated anomaly stage; `failure_probability = null` (no validated classifier) |
| Anomaly detection | `1 − exp(−(r/8)²)` formula | Isolation Forest / residual / CUSUM detectors, chosen and calibrated on validation events |
| Remaining useful life | `20·(1−d)^1.3` formula | **Unavailable** (null) + experimental degradation trend; UI shows "Unavailable" |
| Maintenance scheduling | hard-coded `SPECS` windows | deterministic optimiser (`maintenance_optimizer.py`): power curve × wind × price, constraint checks |
| Technician selection | `engine/dispatch.ts` on constants | `technician_dispatch.py` on the DB roster (synthetic), eligibility gates then ranking |
| Task management | local store mutations | server-side state machine (`services/tasks.py`), persisted history, role checks |
| Senior approvals | local flag | `POST /plans/approve|reject` (senior only; ineligible windows rejected with 409) |
| Emergency dispatch | timers in the store | red workflow in `orchestrator.py`: bounded simulated calls, escalation, audit |
| Executive financial reports | `engine/finance.ts` constants | `services/finance.py`: session jobs + clearly labelled synthetic ledger and cost assumptions |
| AI chat | regex responder `engine/assistant.ts` | `llm_agent.py`: typed tools + Databricks LLM endpoint; without credentials → labelled deterministic tool output |
| Voice call simulation | store timers | `Call` rows + `/calls/respond`; overlay unchanged, always labelled simulated |
| Agent activity timeline | store `events` | `engine_events` table written by the orchestrator |
| Demo controls | store actions on the simulator | `/api/demo/*`: start / advance the **real** sensor replay; only human responses are simulated |
| Reports page | static arrays in `engine/history.ts` | `GET /reports` (session tasks, alerts, held-out test results, real KPIs) + `POST /api/reports/generate` |

Frontend edits were limited to: nullable fields (`n/a` / "Unavailable" instead of invented numbers), honest labels in
live mode (risk *index*, service-by *policy* deadline, data-mode tag), wiring demo controls and the role switcher to
the backend, and replacing leftover hard-coded demo text in live mode. Layout, styling and components are unchanged;
mock mode (`VITE_DATA_MODE=mock`) still works as an isolated UI fixture.

## 3. Architecture decisions

1. **Data** — CARE to Compare is the primary dataset. Farms A and B have officially documented bearing sensors and
   bearing failure events; Farm C has none and is not modelled. Siemens = external case study. Greek = inspected only.
2. **Leakage** — CARE anonymises timestamps per dataset → datasets of a turbine are aligned by sensor-content matching
   into one timeline; every prediction window is excluded from fitting; events are split into validation / test by
   overlapping-episode groups.
3. **Models** — XGBoost normal-behaviour model per channel → residuals → four detectors compared → calibrated
   yellow/red levels with persistence + hysteresis. Failure classifier and RUL are gated on data sufficiency and are
   *not trained* (too few independent failures) — the API returns null for them.
4. **Runtime** — models load once; a scenario frame is scored once (batch) and cached; all features are causal so
   reading up to the replay cursor equals online scoring.
5. **Operations** — deterministic services (optimiser, dispatch, state machine, finance); the LLM can only call typed,
   role-checked tools.
6. **Deployment** — one FastAPI process serves API + built frontend (Databricks Apps); SQLite locally, Lakebase via
   `DATABASE_URL`; notebooks + bundle prepared for Unity Catalog / MLflow.

## 4. Checklist

P0
- [x] Repository audit, baseline run
- [x] Dataset download script (resumable, checksums, manifests) — CARE, Siemens, Greek downloaded and verified
- [x] Dataset inspection from the actual files; sensor semantics from official metadata only
- [x] Bronze → Silver (alignment, cleaning, partitions) → Gold (causal features)
- [x] Normal-behaviour models (XGBoost) with baselines, LOTO CV, OOF residuals, held-out test
- [x] Anomaly detectors + validation-only calibration + untouched test evaluation (CARE score, alert metrics)
- [x] Calibrated risk index / levels with hysteresis
- [x] Maintenance window optimiser, technician dispatch, task state machine
- [x] Backend API (spec endpoints + existing frontend contract), role enforcement, audit log
- [x] Frontend integration (all pages), honest unavailable states
- [x] Yellow and red workflows, historical replay scenarios, reset
- [x] Model, backend and browser tests

P1
- [x] Failure-probability gate (not trained — documented), RUL gate (not trained — documented)
- [x] SHAP (TreeSHAP) explanation of the expectation + channel deviation ranking
- [x] LLM tool-calling layer with Databricks provider (not exercised: no credentials) + labelled fallback
- [x] Reports, simulated voice call, MLflow tracking, model cards, hashed manifest

P2 / not done
- [ ] LSTM, XJTU-SY and NREL vibration models (not downloaded — different domain, documented)
- [ ] Wind Farm C models (no bearing events; 957 features)
- [ ] Greek farm modelling (inspected only)
- [ ] Actual Databricks deployment (no workspace credentials) — configuration and notebooks prepared, unverified
