# Model evaluation

> **Phase 2 update.** The serving models are now version `rotoriq-20261129-6ee117aa70`. Current results, the
> baseline-versus-improved comparison, the false-alarm analysis and the untouched Farm C evaluation are in
> [PHASE2_REPORT.md](PHASE2_REPORT.md) and `ml/artifacts/phase2_comparison.md`. Everything below this note describes
> the **phase-1 baseline** (`rotoriq-20261128-3054db734d`, preserved in `ml/baselines/`) and is kept for reference.

All numbers come from `ml/artifacts/evaluation_metrics.json` (model version `rotoriq-20261128-3054db734d`), produced
by executing the training pipeline on the downloaded data. Nothing here is estimated or hand-edited.
Print them again with `python scripts/forewind.py evaluate-models` or `GET /api/models/metrics`.

**Read this first**

- Event counts are tiny (Farm A test: 5 anomaly + 5 normal events; Farm B test: 2 + 4). Every rate below has a very
  wide uncertainty; they describe these events, not expected field performance.
- The alert logic is **not** production-grade: it raises alerts on most normal test windows (false-alarm rates of
  roughly 25–37 per turbine-year on the test windows).
- Disclosure on test-set hygiene: the detector design (per-channel scaling of the persistent residual, forgetting
  CUSUM, not using Farm A's label-derived status as a mask, counting late alerts as misses) was fixed after a first
  quick-mode run whose test-partition numbers were visible. Thresholds and detector choice were always selected on
  validation events only, but the test results are therefore not a fully blind estimate.

## 1. Normal-behaviour models (XGBoost), °C unless stated

Validation = last 15 % (in time) of the fit rows per turbine; LOTO = leave-one-turbine-out mean MAE;
test = normal-status rows of the prediction windows of test-partition *normal* events (never fitted).

### Farm A (fit rows 338,419)

| Channel | n train | n val | n test | Val MAE | Val RMSE | Val R² | Linear MAE | Rolling-7d MAE | LOTO MAE | **Test MAE** |
|---|---|---|---|---|---|---|---|---|---|---|
| Generator bearing DE | 287,565 | 50,749 | 11,261 | 2.978 | 4.080 | 0.894 | 3.499 | 9.903 | 3.378 | **2.949** |
| Generator bearing NDE | 287,565 | 50,762 | 11,261 | 3.159 | 4.121 | 0.921 | 3.709 | 11.532 | 3.839 | **3.635** |
| Gearbox HSS bearing | 287,654 | 50,765 | 11,261 | 1.179 | 1.502 | 0.974 | 1.846 | 7.374 | 1.675 | **1.509** |
| Gearbox oil | 287,654 | 50,765 | 11,261 | 1.059 | 1.384 | 0.942 | 2.177 | 4.513 | 1.385 | **1.197** |
| Hydraulic oil | 287,654 | 50,765 | 11,261 | 3.133 | 4.002 | 0.538 | 4.167 | 3.413 | 4.795 | **2.472** |
| Generator stator | 287,565 | 50,765 | 11,261 | 2.557 | 3.641 | 0.981 | 3.927 | 20.301 | 3.537 | **2.721** |
| HV transformer | 287,654 | 50,765 | 11,261 | 7.487 | 9.058 | 0.601 | 9.051 | 8.634 | 10.710 | **7.423** |

### Farm B (fit rows 443,258)

| Channel | n train | n val | n test | Val MAE | Val RMSE | Val R² | Linear MAE | Rolling-7d MAE | LOTO MAE | **Test MAE** |
|---|---|---|---|---|---|---|---|---|---|---|
| Rotor (main) bearing 1 | 376,766 | 66,492 | 8,191 | 2.115 | 3.050 | 0.759 | 2.188 | 3.869 | 2.689 | **1.109** |
| Rotor (main) bearing 2 | 375,899 | 66,492 | 8,191 | 1.881 | 2.429 | 0.868 | 2.069 | 4.892 | 2.085 | **2.064** |
| Generator bearing 1 | 376,766 | 66,492 | 8,191 | 6.030 | 10.689 | 0.263 | 6.619 | 7.329 | 6.273 | **6.962** |
| Generator bearing 2 | 376,766 | 66,492 | 8,191 | 3.816 | 4.915 | 0.609 | 4.516 | 5.853 | 4.179 | **3.597** |
| Gearbox bearing (mean of 4) | 376,766 | 66,492 | 8,191 | 0.878 | 1.199 | 0.962 | 1.747 | 4.539 | 0.918 | **0.698** |
| Gearbox oil tank | 376,766 | 66,492 | 8,191 | 1.071 | 1.370 | 0.943 | 1.962 | 4.320 | 1.098 | **0.857** |
| Transformer cell | 376,766 | 66,492 | 8,191 | 8.002 | 11.277 | 0.568 | 8.469 | 10.921 | 9.320 | **5.930** |
| Drive-train vibration (mG) | 376,766 | 66,492 | 8,191 | 0.061 | 0.171 | 0.474 | 0.075 | 0.113 | 0.075 | **0.049** |

Observations: XGBoost has a lower validation MAE than both baselines on every channel (narrowly for Farm A hydraulic
oil, 3.13 vs 3.41 for the rolling mean, and Farm B rotor bearing 1, 2.12 vs 2.19 for linear regression). Gearbox and
rotor-bearing channels are modelled well; Farm B generator bearing 1 (R² 0.26), the transformer channels and
hydraulic oil are poorly explained by operating conditions alone. Held-out-turbine error (LOTO) is 3–53 % higher than
the in-farm validation error.
Residual stability by load and ambient bins is in `normal_behavior/farm_*/metrics.json`
(`residual_stability_validation`).

## 2. Detector comparison — CARE score

CARE score re-implemented from Gück et al. (Data 2024, 9(12):138): Coverage (point-wise F0.5 on anomaly datasets),
Accuracy (TN rate on normal datasets), Reliability (event-wise F0.5, criticality ≥ 72), Earliness (weighted score),
`CARE = (Cov + WS + Rel + 2·Acc)/5` with the special cases Acc < 0.5 → Acc and no detection → 0. This is our
implementation, not the authors' code; in Farm A we evaluate every row with valid sensors because the status column
is label-derived (the paper's status rule would leave most Farm A anomaly windows without evaluable points), so
scores are **not directly comparable** to published leaderboards. For orientation only, the paper reports 0.66 for
its autoencoder baseline over all three farms and < 0.5 for its isolation-forest baseline.

| Farm | Detector | CARE val | **CARE test** | Coverage | Accuracy | Reliability | Earliness | Test events TP / FP / FN |
|---|---|---|---|---|---|---|---|---|
| A | residual | 0.650 | 0.374 | 0.763 | 0.374 | 0.556 | 0.714 | 5 / 5 / 0 |
| A | cusum | 0.645 | 0.596 | 0.681 | 0.556 | 0.556 | 0.628 | 5 / 5 / 0 |
| A | iforest_raw | 0.631 | 0.604 | 0.697 | 0.633 | 0.556 | 0.501 | 5 / 5 / 0 |
| A | **combined (chosen)** | **0.654** | **0.576** | 0.609 | 0.649 | 0.556 | 0.418 | 5 / 5 / 0 |
| B | residual | 0.625 | 0.567 | 0.332 | 0.938 | 0.500 | 0.128 | 1 / 1 / 1 |
| B | **cusum (chosen)** | **0.703** | **0.572** | 0.462 | 0.755 | 0.556 | 0.331 | 2 / 2 / 0 |
| B | iforest_raw | 0.593 | 0.413 | 0.293 | 0.715 | 0.227 | 0.115 | 1 / 4 / 1 |
| B | combined | 0.684 | 0.655 | 0.480 | 0.842 | 0.714 | 0.400 | 2 / 1 / 0 |

The detector is chosen on validation, so Farm B uses `cusum` although `combined` happens to score higher on test.
With the benchmark's criticality rule every Farm A test dataset — anomaly **and** normal — is flagged (5 TP, 5 FP):
at the CARE-optimal point-wise threshold the Farm A detectors do not separate normal from anomalous windows.

## 3. Operational alert logic (yellow / red with 12 h persistence and hysteresis)

An anomaly event counts as detected only if an alert is active at or before the end of the labelled event.

| | Farm A validation | **Farm A test** | Farm B validation | **Farm B test** |
|---|---|---|---|---|
| Anomaly / normal events | 7 / 5 | 5 / 5 | 4 / 5 | 2 / 4 |
| Event detection rate (recall) | 0.57 | **0.60** | 0.75 | **1.00** |
| Event precision | 0.67 | **0.43** | 0.60 | **0.50** |
| Alert onsets in normal windows | 3 | 8 | 3 | 4 |
| False alarms per turbine-year (normal windows) | 10.7 | **37.3** | 6.2 | **24.5** |
| Median lead time before event end | 122 h | 216 h | 801 h | 755 h |
| Events reaching red (anomaly / normal) | 1 / 0 | 1 / **1** | 0 / 0 | 0 / 0 |

### Test events, one by one

| Farm | Event | Truth | Result |
|---|---|---|---|
| A | 40 | **Generator bearing failure** | detected, reaches **red**, first alert 715 h before event end |
| A | 73 | Hydraulic group | detected (alert already active before the labelled start), 209 h |
| A | 84 | Hydraulic group | detected (alert already active before the labelled start), 216 h |
| A | 22 | Hydraulic group | **missed** |
| A | 68 | Transformer failure | **missed** (alert only after the event end) |
| A | 14 | normal | quiet |
| A | 38, 71, 92 | normal | **false yellow alerts** (1, 2, 3 onsets) |
| A | 69 | normal | **false red alert** |
| B | 53 | **Rotor Bearing 2 – Damage** | detected (yellow), 742 h before event end |
| B | 7 | High temperature in transformer cell | detected (alert active before labelled start), 768 h |
| B | 21, 74 | normal | quiet |
| B | 2, 23 | normal | **false yellow alerts** (3, 1 onsets) |

Bearing events across both partitions: A-0 (validation) detected, red; A-40 (test) detected, red; A-51 (validation)
detected only 0.7 h before event end; B-53 (test) detected; B-27 / B-77 (validation) — see
`anomaly_detector/farm_B/metrics.json`. With 2 bearing events in test, no bearing-specific rate is claimed.

## 4. External case study — Siemens 2 MW gearbox-bearing failure (never used in training)

Zero-shot transfer of a reduced Farm A model (wind + power features → gearbox bearing temperature), power rescaled by
rated power, residual offset and scatter estimated on the first 72 h only.

| Quantity | Value |
|---|---|
| Zero-shot MAE in the first 72 h (operating rows, n = 428) | 5.54 °C (bias −5.54 °C) |
| Calibration offset / robust σ | 5.57 °C / 1.16 °C |
| Evaluated pre-failure period | 2012-11-04 00:00 → 2012-11-09 12:50 (798 rows) |
| Max 24 h mean \|z\| before the failure | 0.45 |
| Max CUSUM before the failure | 20.9 |
| Detected before the documented failure (\|z\| ≥ 2, ≥ 3, CUSUM ≥ 50, ≥ 100) | **No — not detected at any threshold** |

**Result: the approach did not detect this failure.** Possible reasons (not verified): only 5.5 days of pre-failure
data after calibration, a calibration window that may already contain the degradation, a different turbine type, no
ambient temperature. This is a negative result and is reported as such.

## 5. What is and is not supported

| Output | Status |
|---|---|
| Expected value / residual per documented channel | trained, validated on held-out periods and held-out turbines of the same farm |
| Anomaly score, risk index, green / yellow / red | trained + calibrated; weak precision, small-sample evidence |
| Failure probability, failure horizon | **unavailable** (7 independent failures; gate requires ≥ 30) |
| Remaining useful life | **unavailable**; experimental trend only |
| Prediction uncertainty band | **unavailable** (no calibrated estimate) |
| Farm C, Greek farm, vibration-waveform models | not modelled |
