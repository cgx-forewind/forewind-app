# Model training

> **Phase 2 changes** (details and results: [PHASE2_REPORT.md](PHASE2_REPORT.md)).
> - **Model family per channel**: `ml/training/benchmark_nbm.py` compares the phase-1 XGBoost configuration with
>   tuned XGBoost, XGBoost quantile (median) regression, LightGBM, CatBoost and operating-regime-specific models on
>   healthy data, and writes `model_selection.json`. `train_normal_behavior.py` trains whatever was selected; models
>   are stored in native, non-pickle formats (`.json`, `.lgb.txt`, `.cbm`).
> - **Alert logic**: `ml/inference/evidence.py` (per-channel normalised evidence, reliability weighting, red only
>   through reliable bearing channels). `ml/training/benchmark_alerts.py` selects the design at a matched
>   false-alarm budget and writes `alert_design.json`; `train_anomaly_detector.py` calibrates the yellow and red
>   thresholds to that budget on the healthy timeline (no event labels) and checks serving/calibration parity.
> - **Order**: model benchmark → normal-behaviour training → alert benchmark → detector calibration → gates →
>   replay pack → manifest. `train_all.py --benchmark` runs all of it; without the flag the stored selection files
>   are reused. `evaluate_untouched.py` runs the frozen procedure on Wind Farm C once.
> - Sections 3 and 4 below describe the phase-1 procedure, which is still what runs when no selection files exist.

Reproduce: `python scripts/forewind.py train-models` (full: CARE farms A + B) or `… train-models --quick`
(farm A only, 60k-row samples, ≤150 trees — **not** a full validation). Run recorded here: model version
`rotoriq-20261128-3054db734d`, Python 3.11.9, xgboost 3.2.0, scikit-learn 1.9.1, pandas 3.1.1, 8 CPU cores, no GPU.
Normal-behaviour training took 647 s (A) + 927 s (B); detector calibration 44 s.

## 1. Partitions (leakage control)

1. **Alignment** — datasets of one turbine are aligned by sensor-content hash into one timeline (see DATASET_REPORT).
2. **Fit rows** — rows in an official CARE *training* part that are **not inside any prediction window** of that
   turbine and have a normal status. A: 338,419 rows, B: 443,258 rows.
3. **Events** — every CARE event is assigned to `validation` (model selection, thresholds) or `test` (final, scored
   once). Events of the same turbine with overlapping prediction windows form one group and never straddle
   partitions (e.g. A-51/A-72). Stratified by {bearing anomaly, other anomaly, normal}, seed 42.
   A: validation {0,3,10,13,17,24,25,26,42,45,51,72}, test {14,22,38,40,68,69,71,73,84,92}.
   B: validation {19,27,34,52,77,82,83,86,87}, test {2,7,21,23,53,74}. Files: `data/validation/partitions_farm_*.json`.
4. Preprocessing statistics (power/rpm curves, residual offsets and scales, Isolation-Forest scaler) are fitted on
   fit rows only. The Siemens file is never used for fitting.

## 2. Gold features (28, all causal)

Current wind, power, rotor rpm, generator rpm, ambient; lags (10 min, 1 h); rolling means over 1 h / 6 h / 24 h /
72 h; rolling std and min/max of power; power and rotor-speed deviation from the turbine's own binned curves;
24 h operating fraction. Windows are right-aligned on a regular 10-minute grid; gaps stay NaN (≥ half the window must
be observed). The target's own history is **not** a feature (it would let the model follow a fault).

## 3. Normal-behaviour models — XGBoost regressors (one per monitored channel)

Protocol per channel: (a) time-ordered 85/15 split of fit rows per turbine → depth ∈ {5, 7}, early stopping (≤ 400
trees, lr 0.05, subsample 0.8, colsample 0.8, seed 42) and comparison with baselines; (b) leave-one-turbine-out CV;
(c) grouped 5-fold (turbine × month) out-of-fold predictions; (d) final fit on all fit rows; (e) test on the
prediction windows of test-partition **normal** events. Tuning/CV/OOF fits use a 150,000-row sample per fit for
runtime; the final model uses every fit row.

Baselines: linear regression on the same features; rolling 7-day mean of the target (uses the target's own past —
shown for reference only, it cannot be used for fault detection).

Outputs: `ml/artifacts/normal_behavior/farm_<X>/<channel>.json` (native XGBoost), `config.json`,
`residual_stats.json` (per-turbine offset, robust σ and healthy 99th percentile of the 24 h mean |z| from
out-of-fold residuals), `metrics.json`, `MODEL_CARD.md`.

## 4. Anomaly detection

Residual `r = measured − expected − turbine offset`, `z = r/σ`. Four causal detectors are computed and compared:

| Detector | Definition |
|---|---|
| `residual` | max over channels of 24 h mean \|z\| ÷ that channel's healthy 99th percentile |
| `cusum` | two-sided CUSUM of z (k = 1σ) with exponential forgetting (λ = 0.995/step), max over channels |
| `iforest_raw` | Isolation Forest (200 trees, contamination auto, seed 42) on standardised raw sensors |
| `combined` | Isolation Forest on residual features (z, 6 h mean, 24 h mean per channel) — trained on out-of-fold residuals |

Isolation Forests are trained on 200,000 healthy rows per farm; scores are normalised so 0 = healthy median and
1 = healthy 99.9th percentile. Evidence mask: Farm B uses the operator status (normal = 0, 2); Farm A uses every row
with valid sensors (its status column is label-derived).

**Calibration (validation events only):** point-wise threshold = argmax CARE score; detector choice = highest
validation CARE score; yellow = threshold on the 12 h rolling-median score with the best event-level F0.5; red =
max(1.5 × yellow, 1.1 × highest validation *normal* peak). Hysteresis: a level is left only after 6 h below 0.8 × its
threshold. Risk index = piecewise-linear map (healthy median → 0, yellow → 0.35, red → 0.75).

| Farm | Chosen detector | Point-wise | Yellow | Red |
|---|---|---|---|---|
| A | combined | 0.087 | 0.324 | 0.727 |
| B | cusum | 278.6 | 516.1 | 1353.4 |

## 5. Failure probability classifier — not trained

Gate (`train_failure_classifier.py`): ≥ 30 independent documented bearing failures with ≥ 10 in each of validation and
test. Available: 6 CARE episodes + 1 Siemens = **7**. Training a classifier on this would be uncalibratable, so none
is trained; the API returns `failure_probability: null`. The label construction with censoring is implemented
(`build_horizon_labels`) for when data exists.

## 6. Remaining useful life — not trained

Gate (`train_rul.py`): ≥ 20 independent run-to-failure lifecycles with verified failure times. Available: 6 short
episodes with unverified failure times. The API returns `remaining_useful_life_days: null` and an experimental
degradation trend (slope of the 24 h mean z over 72 h, σ/day) that the optimiser never uses.

## 7. Tracking and artifacts

- MLflow: local store `sqlite:///mlflow.db`, experiment `forewind-predictive-maintenance` (params, per-channel
  metrics, detector metrics, all artifacts, one signed XGBoost model per farm). Last run id
  `c61e5aeac8b94e1597b71468b54c1a63` (the manifest was regenerated once afterwards with `--no-mlflow` when the replay
  pack gained fleet-context turbines; models and thresholds are identical).
- `ml/artifacts/model_manifest.json` lists every artifact with SHA-256; the backend refuses any file that is missing
  from it or does not match. `evaluation_metrics.json` holds all numbers quoted in MODEL_EVALUATION.md.
- `ml/artifacts/replay/` — Gold feature rows (no model outputs) for the three demo events, 65 MB total artifacts.
