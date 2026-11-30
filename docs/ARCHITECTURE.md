# Forewind architecture

```
                        ┌──────────────────────── Layer 1: Unified Intelligence Engine (Python) ───────────────────────┐
 public datasets        │                                                                                               │
 CARE / Siemens / Greek │  ml/datasets      ml/features        ml/training                 ml/artifacts                 │
   data/raw (Bronze) ───┼─► preprocess ───► build_features ──► normal behaviour (XGBoost)  ├ normal_behavior/farm_X     │
                        │   (Silver)         (Gold, causal)    anomaly detectors + calib.  ├ anomaly_detector/farm_X    │
                        │                                       failure / RUL gates         ├ failure_classifier, rul    │
                        │                                       external case study         ├ replay/ (Gold rows)        │
                        │                                       MLflow run                  └ model_manifest.json (sha)  │
                        │                                                                           │ loaded once        │
                        │  backend/app                                                              ▼                    │
                        │   services/replay.py ── ml/inference/engine.py (one scoring path for training AND serving)    │
                        │   services/fleet.py        prediction contract, explanation (TreeSHAP + channel deviations)   │
                        │   intelligence/maintenance_optimizer.py   deterministic window ranking                        │
                        │   intelligence/technician_dispatch.py     eligibility gates → ranking                         │
                        │   services/tasks.py                        task state machine + history                       │
                        │   intelligence/orchestrator.py             yellow / red workflows, events, notices, audit     │
                        │   intelligence/llm_agent.py                typed tools → Databricks LLM endpoint              │
                        │   services/finance.py, reports.py, snapshot.py, auth.py, demo.py                              │
                        │   api/routes.py   /api/*  (REST)   +   /api/engine/*  (existing frontend contract)            │
                        └───────────────────────────────────────────────┬───────────────────────────────────────────────┘
                                                                        │ same origin (FastAPI serves dist/) or Vite proxy
                        ┌───────────────────────────────────────────────▼───────────────────────────────────────────────┐
                        │ Layer 2: existing Forewind web app (React) — technician / senior / executive role experiences  │
                        └───────────────────────────────────────────────────────────────────────────────────────────────┘
```

## Modules (independently testable)

| Concern | Module | Notes |
|---|---|---|
| Ingestion | `ml/datasets/download.py`, `inspect_data.py` | Zenodo / Mendeley APIs, resume, md5/sha256, safe unzip, manifests |
| Silver | `ml/datasets/preprocess.py` | per-dataset clock alignment by content hash, masking of invalid readings, partition flags |
| Gold | `ml/features/build_features.py` | right-aligned rolling/lag features on a regular 10-min grid; power/rpm curves fit on training rows |
| Normal behaviour | `ml/training/train_normal_behavior.py` | one gradient-boosted model per channel, family chosen by `benchmark_nbm.py` (XGBoost, XGBoost median, LightGBM, regime-specific); baselines; LOTO; out-of-fold residuals |
| Anomaly | `ml/training/train_anomaly_detector.py` | residual rule, forgetting CUSUM, IF on raw sensors, IF on residual features; calibration |
| Risk | `ml/inference/engine.py::add_risk` | 12 h persistent score → index 0..1; green/yellow/red with hysteresis |
| Failure prob. / RUL | `train_failure_classifier.py`, `train_rul.py` | data-sufficiency gates; currently *not trained* |
| Explainability | `engine.shap_expected`, `engine.channel_deviations`, `services/fleet.explanation` | exact TreeSHAP (XGBoost / LightGBM / CatBoost native) via XGBoost `pred_contribs` |
| Optimiser | `backend/app/intelligence/maintenance_optimizer.py` | `Σ kW × h × €/kWh`, hard constraints, never grants clearance |
| Dispatch | `technician_dispatch.py` | qualification / access / availability gates, ETA estimate labelled as estimate |
| Workflow | `orchestrator.py`, `services/tasks.py` | approval gate, bounded emergency calls, escalation, audit |
| Agent | `llm_agent.py` | 18 tools, pydantic-validated, role allow-list per tool; see `docs/LLM_INTEGRATION.md` |

## Runtime data flow (one replay step)

1. `POST /api/demo/advance` moves the replay cursor over real dataset rows (already scored at scenario start).
2. `Replay.transitions()` returns the model's level changes between the old and the new cursor.
3. `orchestrator.process_transitions()` raises alerts → yellow: windows + ranking + plan awaiting approval;
   red: emergency task + simulated call queue. Everything is written to the DB with an audit trail.
4. The frontend polls `GET /api/engine/snapshot` (role-scoped) every 2 s (an SSE stream `/api/events/stream` is also
   available) and re-reads it after each command.

## Data modes shown in the UI

| Mode | Meaning |
|---|---|
| Historical replay | real CARE rows replayed; display time = source time shifted so the cursor is "now" (source timestamp always included) |
| Synthetic | technicians, calls, prices, cost assumptions, ledger history, maintenance outcomes, assumed rated power |
| Unavailable | models not loaded / output has no validated model (failure probability, RUL) |

## Security model

- Roles are resolved server-side (`services/auth.py`). Demo mode uses an explicit header and is refused unless
  `FOREWIND_AUTH_MODE=demo`; Databricks mode maps `X-Forwarded-Email` and ignores the demo header.
- Technician responses are filtered on the server (own task/call/notices only; no finance, no colleagues).
- All inputs are validated by pydantic; SQL goes through SQLAlchemy; there is no code-execution endpoint.
- LLM: tool allow-list per role, validated arguments, tool results treated as data, no DB/shell access, audit rows.
- Model files are loaded only if their SHA-256 matches `model_manifest.json` written by the training pipeline.
- Secrets only via environment / Databricks secrets; `.env`, datasets and local DBs are git-ignored.

## Phase 2 additions

- `ml/inference/evidence.py` — alert logic shared by benchmark, training and serving: per-channel normalised
  evidence, reliability weighting, yellow threshold calibrated to a false-alarm budget on healthy data, red only
  through reliable bearing channels (24 h persistence).
- `ml/training/benchmark_nbm.py`, `benchmark_alerts.py`, `evaluate_untouched.py`, `compare_baseline.py` — model-family
  selection, alert-design selection, one-shot Farm C evaluation, baseline comparison.
- `backend/app/services/fleet.dispatch_eligibility` + orchestrator gate — automatic emergency call-out only for a
  critical level driven by a reliable bearing channel with a current reading; otherwise senior approval.
- `backend/app/services/assumptions.py` — register of assumed inputs (`GET /api/assumptions`) and the price source.
- Results: [PHASE2_REPORT.md](PHASE2_REPORT.md).

## Phase 3 additions

```
replay rows ─┬─► PRIMARY  phase-2 models + evidence detector ─► green / yellow / red ─► orchestrator (plans, dispatch)
             └─► ADVISORY phase-1 models + general detector  ─► none / informational / senior review ─► Advisory rows,
                                                                senior notice, audit — no path to plans or dispatch
```

- **Dual detector.** `services/replay.py` loads the phase-1 artifact set (`ml/baselines/rotoriq-20261128-3054db734d`)
  with the same SHA-256 gate and scores each scenario a second time. `orchestrator.process_advisories` writes only
  `Advisory`, `Notice` and `AuditLog` rows. A load or scoring failure disables the advisory pathway and leaves the
  primary pathway untouched (`GENERAL_DETECTOR_ENABLED=0` switches it off).
- **Dispatch gate, in order:** critical level → reliable bearing channel with a current reading
  (`fleet.dispatch_eligibility`) → human authorization when configured (`orchestrator.decide_dispatch`) → bounded
  simulated call sequence → technician acceptance → on-site safety checklist (`tasks.transition`). No step can be
  skipped by the assistant, an approval or an authorization.
- **Operations mode** (`FOREWIND_OPERATIONS_MODE`): `simulated` for the demo; any other value enforces the human
  authorization and refuses the simulated actors. No telephony or workforce system is integrated in either mode.
- **Assistant memory.** `llm_agent` keeps the last user / assistant texts per identity, role and replay run in
  process memory; tool results are never replayed, so numbers are always fetched again.
- **Deployment packaging.** `python -m backend.app` listens on `DATABRICKS_APP_PORT`; model files over 10 MB ship
  gzip-compressed and are hash-verified after inflation; `database/db.py` supports SQLite (default), any Postgres
  URL, or Lakebase with a short-lived OAuth token.
- Results: [PHASE3_REPORT.md](PHASE3_REPORT.md), [TECHNICAL_EVIDENCE.md](TECHNICAL_EVIDENCE.md).
