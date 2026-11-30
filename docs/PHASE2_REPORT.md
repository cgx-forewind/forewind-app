# Phase 2 report — model optimisation and production readiness

Model version `rotoriq-20261129-6ee117aa70` (baseline: `rotoriq-20261128-3054db734d`, preserved in
`ml/baselines/` and tagged `baseline-phase1` in git). Every number below was produced by executed code and is stored
in `ml/artifacts/` (`phase2_comparison.json`, `anomaly_detector/alert_design.json`,
`normal_behavior/farm_*/model_selection.json`, `untouched_evaluation/farm_C.json`, `evaluation_metrics.json`).

## 1. Summary

| | Baseline | Improved |
|---|---|---|
| Alerts on healthy data, Farm A / Farm B (per turbine-year) | 31.1 / 10.1 | **3.9 / 4.0** |
| Critical alerts on healthy data, A / B (per turbine-year) | 2.6 / 2.0 | **0.16 / 0.24** |
| False alarms in normal test windows, A / B (per turbine-year, exposed test set) | 36.9 / 24.5 | **9.2 / 6.1** |
| False critical alerts in normal test windows | 1 | **0** |
| Test bearing events detected (exposed test set) | 2 of 2 | 2 of 2 |
| Test anomalies of any kind detected | 5 of 7 | **2 of 7** |
| Untouched farm C: false alarms in 29 normal windows (per turbine-year) | not run | **4.2**, 0 false critical |

- **False alarms fell by roughly a factor of four** on the exposed test windows and to the calibrated budget on
  healthy data and on the untouched farm.
- **The price is sensitivity.** Both test bearing events are still detected (425 h and 860 h before the end of the
  labelled event), but hydraulic, transformer and gearbox anomalies that the baseline caught are now mostly missed.
  At the baseline's alert rate those detections were not separable from false alarms.
- **4 alerts per turbine-year is still not a level at which unattended dispatch is defensible.** The system therefore
  keeps a human in the loop for every yellow alert, and a critical alert triggers automatic call-out only when it
  rests on a reliable bearing channel (section 6).
- Temperature models improved on 8 of 15 channels; 7 keep the baseline configuration because no challenger met the
  improvement rule.

## 2. Evaluation integrity

| Data | Role | Used for |
|---|---|---|
| Healthy fit rows (training parts minus every prediction window, normal status) | model selection, calibration | model-family benchmark, out-of-fold residuals, **threshold calibration** (false-alarm budget) |
| Validation events (A: 12, B: 9) | design selection | ranking alert techniques, choosing the budget |
| Test events (A: 10, B: 6) | **exposed benchmark** | reported only; they were visible in phase 1, so they are not an independent estimate |
| Wind Farm C (58 events, 22 turbines) | **untouched final evaluation** | run once after the design was frozen |
| Siemens turbine | external case study | never trained on |

- Thresholds are no longer fitted to labelled events at all. They are set so that the alert logic raises at most a
  budgeted number of alerts on the healthy timeline, scored with out-of-fold residuals.
- The design was committed to git (`phase2-design-frozen`) **before** test-partition events and Farm C were scored.
  The Farm C script refuses to run a second time without `--force` and records the commit it ran on.
- Leave-one-turbine-out calibration (threshold from the other turbines' healthy data) gave the same event results
  as the fleet-wide calibration on both farms.
- One validation normal window (Farm B event 87) lies inside the window of a main-bearing damage on the same turbine
  (event 27). It is reported as "contested" and not counted as a false alarm; the baseline is re-counted with the
  same rule. Farm C has two such windows.
- Remaining weakness: event counts are tiny (7 test anomalies, 9 test normal windows), and Farm C has no documented
  bearing failure, so **no untouched data confirms bearing detection**.

## 3. Temperature models: benchmark and selection

`ml/training/benchmark_nbm.py`, healthy data only. Per channel: 150k-row training sample, forward-in-time validation
(last 15 % per turbine). Rule fixed before the run: replace the baseline only if the best challenger improves
validation MAE by ≥ 3 % **and** grouped 3-fold CV MAE by ≥ 2 %.

Validation MAE (°C; vibration in mG):

| Farm · channel | Baseline XGB | Tuned XGB (best of 3) | Quantile (median) | LightGBM | CatBoost | Regime-specific | Selected | CV gain |
|---|---|---|---|---|---|---|---|---|
| A · generator bearing DE | 2.994 | 2.982 | **2.850** | 3.025 | 3.044 | 3.007 | quantile median | +2.5 % |
| A · generator bearing NDE | 3.160 | 3.040 | **2.587** | 3.129 | 3.137 | 3.052 | quantile median | +10.5 % |
| A · gearbox HSS bearing | 1.191 | 1.139 | 1.168 | 1.168 | 1.177 | **1.131** | regime-specific | +3.6 % |
| A · gearbox oil | 1.058 | 1.030 | 1.067 | 1.031 | 1.067 | 1.039 | baseline (gain 2.7 %) | — |
| A · hydraulic oil | 3.132 | 3.041 | **3.035** | 3.099 | 3.163 | 3.042 | quantile median | +4.6 % |
| A · generator stator | 2.534 | 2.351 | 2.406 | **2.321** | 2.609 | 2.346 | LightGBM | +6.9 % |
| A · transformer | 7.481 | 7.105 | 7.884 | 7.097 | 7.487 | **6.960** | regime-specific | +7.0 % |
| B · rotor bearing 1 | 2.113 | 2.107 | 2.177 | 2.105 | 2.113 | 2.106 | baseline (0.3 %) | — |
| B · rotor bearing 2 | 1.883 | 1.877 | 1.967 | 1.869 | 1.897 | 1.889 | baseline (0.8 %) | — |
| B · generator bearing 1 | 6.043 | 5.275 | **5.227** | 6.259 | 6.025 | 6.055 | quantile median | +14.2 % |
| B · generator bearing 2 | 3.811 | 3.801 | 3.813 | 3.802 | 3.811 | 3.810 | baseline (0.3 %) | — |
| B · gearbox bearing | 0.881 | 0.880 | 0.876 | 0.882 | 0.885 | 0.886 | baseline (0.6 %) | — |
| B · gearbox oil | 1.068 | 1.065 | 1.045 | 1.058 | 1.062 | 1.067 | baseline (2.1 %) | — |
| B · transformer cell | 8.012 | 7.960 | 7.835 | 8.099 | 8.077 | 7.973 | baseline (2.2 %) | — |
| B · drivetrain vibration | 0.061 | 0.061 | **0.054** | 0.062 | 0.063 | 0.061 | quantile median | +11.4 % |

- The quantile models also give a 5–95 % band. Its forward-validation coverage is 0.77–0.87 against a nominal 0.90,
  so the band is too narrow and is not shown as an uncertainty interval anywhere.
- CatBoost never won; LightGBM won once; tuned XGBoost came close on several channels but never cleared both
  thresholds as the best challenger.

Final models, held-out test rows of normal test events (exposed): see `ml/artifacts/phase2_comparison.md` for the
full table. Bearing channels: Farm A generator DE 2.95 → 3.05, NDE 3.63 → 3.20, gearbox HSS 1.51 → 1.39; Farm B
generator bearing 1 6.96 → 5.14; unchanged channels within ± 0.02. Note that the median models lower MAE but not
RMSE (generator bearing NDE test RMSE 4.70 → 4.84): they deliberately ignore rare large excursions.

### Farm B generator bearing 1

`ml/training/investigate_gen_bearing_1.py` → `normal_behavior/farm_B/gen_bearing_1_investigation.json`.

- No missing values, and input features are complete (≤ 0.4 % missing). The problem is the signal itself.
- 5.4 % of healthy-status readings are above 80 °C and 2.3 % above 100 °C, up to 124.9 °C. The sister sensor
  (generator bearing 2) exceeds 80 °C in 0.01 % of rows and never passes 84.8 °C.
- These hot episodes occur on every turbine (58–186 episodes each, longest 14–108 h; turbine 12 spends 16 % of its
  time in them). They happen at higher load (mean 0.57 vs 0.37 of rated) but at the same ambient temperature, and
  bearing 2 is only 4 °C warmer during them.
- They account for 59 % of the baseline's squared error. Excluding them from scoring, a robust model reaches R² 0.52
  instead of −0.28 for the squared-error baseline.
- Adding bearing 2 as an input does not help (MAE 6.83 → 6.63).
- Conclusion: the episodes are not explained by any available operating variable. Whether they are a real thermal
  state (for example a cooling or lubrication cycle) or a sensor artefact is **undocumented**. A median model is the
  right estimator (selected: −13.5 % validation MAE), but the channel stays **unreliable** (out-of-fold R² 0.20) and
  is excluded from critical alerts.

## 4. False-alarm reduction

`ml/training/benchmark_alerts.py`. Every technique is compared **at the same false-alarm budget** (2 alerts per
turbine-year on the healthy timeline), then ranked by what it still detects on validation events (both farms pooled:
4 bearing events, 11 anomalies, 9 uncontested normal windows). Ranking key fixed in advance: bearing events
detected, anomalies detected, fewer false-alarm onsets, longer lead time.

| Technique (one change to the phase-1 logic) | Bearing | Anomalies | Normal windows alerted | Median lead |
|---|---|---|---|---|
| Phase-1 logic at the matched budget | 1/4 | 2/11 | 0/9 | 246 h |
| Operating-condition-specific thresholds (per load bin) | 1/4 | 1/11 | 1/9 | 516 h |
| Adaptive residual threshold (trailing 30-day baseline) | 1/4 | 2/11 | 0/9 | 244 h |
| Quantile prediction-interval scaling | 1/4 | 3/11 | 1/9 | 216 h |
| EWMA smoothing (half-life 12 h) | 1/4 | 3/11 | 0/9 | 218 h |
| CUSUM change detection | 1/4 | 3/11 | 2/9 | 284 h |
| One-sided evidence (hotter than expected) | 2/4 | 3/11 | 1/9 | 683 h |
| **Channel reliability weighting** | **2/4** | **3/11** | **0/9** | **683 h** |
| Reliable channels only | 2/4 | 3/11 | 0/9 | 683 h |
| Multi-sensor aggregation (mean of top-2 channels) | 1/4 | 2/11 | 0/9 | 448 h |
| Data-quality gate (producing turbine only) | 1/4 | 3/11 | 0/9 | 207 h |
| Persistence 24 h | 1/4 | 2/11 | 1/9 | 448 h |
| Persistence 48 h | 2/4 | 3/11 | 2/9 | 914 h |
| Alert cooldown 3 days / 7 days | 1/4 | 2/11 | 0/9 | 246 h / 449 h |

- Greedy combination: after adding reliability weighting, no second technique improved the ranking key, so the
  selected design is the phase-1 statistic (24 h mean of the standardised residual, 12 h persistence, hysteresis)
  **with unreliable channels weighted 0.5**, calibrated to a budget.
- Operating point (rule: smallest budget that keeps every bearing detection achievable at 8 per turbine-year):

| Budget (alerts / turbine-year, healthy data) | Bearing | Anomalies | Normal windows alerted |
|---|---|---|---|
| 1 | 1/4 | 2/11 | 0/9 |
| 2 | 2/4 | 3/11 | 0/9 |
| **4 (chosen)** | **3/4** | **4/11** | **1/9** |
| 8 | 3/4 | 4/11 | 1/9 |

- The same phase-1 logic without weighting needs a budget of 8 to reach 3/4 bearing events and alerts 2/9 normal
  windows there.
- Critical (red) level: only reliable bearing channels, 24 h persistence, budget 0.25 per turbine-year.
- Channel reliability = normal-behaviour R² ≥ 0.70 on healthy data (out-of-fold and forward validation).
  Unreliable: Farm A hydraulic oil, transformer; Farm B generator bearings 1 and 2, transformer cell, vibration.
- Where the false alarms came from: the baseline thresholds were fitted to a handful of validation events and sat
  inside the healthy distribution — the baseline was in alert 12 % (A) and 8 % (B) of healthy time.
- Remaining false alarms on test windows (3 onsets in 9 windows): Farm A events 71 (gearbox oil) and 92 (generator
  stator), Farm B event 21 (gearbox bearing). All are yellow and driven by reliable channels, so the reliability
  rule does not remove them.
- Alert deduplication and cooldown are implemented (exit hysteresis; one alert per level, turbine and run in the
  backend) but a longer cooldown did not change validation results, so the 6 h exit hold was kept.

Per-event outcomes, baseline vs improved, are in `ml/artifacts/phase2_comparison.md`. Notable losses: Farm A
validation event 51 (gearbox bearings damaged — the baseline alerted 0.7 h before the end, i.e. not usefully), Farm A
hydraulic events 26, 45, 73, 84, Farm B transformer event 7. Notable gain: Farm B event 77 (rotor bearing damage)
now reaches the critical level 1,468 h before the end of the labelled event.

CARE score (our implementation) for the serving detector, validation / test: Farm A 0.654 / 0.576 → 0.619 / 0.483;
Farm B 0.703 / 0.572 → 0.679 / 0.582. The CARE score rewards point-wise coverage of anomalies, which a
low-false-alarm operating point gives up; the other detectors' scores are in `evaluation_metrics.json`.

## 5. Untouched evaluation — Wind Farm C

`ml/training/evaluate_untouched.py`, run once on commit `5c71878`. Channels were fixed from the official sensor
descriptions before any Farm C data was read; thresholds were calibrated on Farm C's own healthy timeline to the
frozen budgets.

| | Result |
|---|---|
| Temperature models (validation MAE / out-of-fold R²) | rotor bearing 0.95 °C / 0.92; planetary bearing 1.15 / 0.94; axial bearing 3.72 / 0.76; gearbox oil 1.12 / 0.90; stator 2.24 / 0.96; hydraulic oil 2.53 / 0.59; transformer oil 3.04 / 0.54 |
| Healthy timeline (27.8 turbine-years) | 3.8 alerts and 0.07 critical alerts per turbine-year |
| Normal windows (29 counted, 2 contested) | 4 alerted, 6 onsets → **4.2 false alarms per turbine-year**; 0 false critical |
| Anomaly events (27) | 5 alerted (median lead 96 h), 1 reached critical |
| Serving and calibration code parity | 0 mismatching rows |

- The false-alarm behaviour transferred to a different turbine type almost exactly at the budget.
- Detected: a cooling-water valve left in the wrong position (axial bearing, 509 h lead), a hydraulic pump failure
  (hydraulic oil), a hub accumulator/carbon-brush fault (rotor bearing), and two electrical/pitch faults flagged
  through the planetary bearing channel. Most Farm C faults are electrical, pitch or communication faults with no
  drivetrain-temperature signature.
- Not shown here: bearing-failure detection (Farm C documents none).

## 6. Autonomous workflows

Verified by 17 new backend tests (`backend/tests/test_workflows_auto.py`) and 9 new browser tests
(`e2e/tests/auto.spec.ts`): automatic anomaly processing, the senior-approval gate for yellow alerts, emergency
orchestration, deterministic technician ranking, accepted / declined / unanswered calls with the 3-attempt bound and
escalation, duplicate prevention, the safety checklist, and synchronised role dashboards.

Eight defects were found and fixed, including two snapshot crashes that took every dashboard offline, an approval
that could act on another turbine's plan, an auto-run that resumed after Stop, a call overlay that could skip a
candidate, and safety-checklist ticks that carried over to the next task.

New in the engine: a critical level starts the automatic call-out only if it is driven by a **reliable bearing
channel with a current reading** (`fleet.dispatch_eligibility`). Otherwise the event "Automatic emergency dispatch
withheld" is logged and the case goes to the senior for approval (`backend/tests/test_phase2_backend.py`).
`AUTO_DISPATCH_ENABLED=0` disables automatic call-out entirely.

Known leftovers: the Auto runs have the simulated technician confirm the checklist through the validated API;
`demo/reset` does not restore technician availability; "No reply" with fewer than three eligible technicians shows an
error toast for the last attempt.

## 7. AI assistant

See [LLM_INTEGRATION.md](LLM_INTEGRATION.md). The client and tool layer pass 38 mock-transport tests against an
in-process fake endpoint (real agent, real tools, real engine output). Twelve defects were fixed, among them a write
tool that ran with empty arguments when the model sent unreadable JSON, and an approval that could hit the wrong
turbine. Eighteen typed tools now cover sensor readings, predictions, explanations, optimisation, technician
selection, task status, incident reports and financial summaries, with per-role allow-lists.

**No request has ever reached a real endpoint.** Blocker: `DATABRICKS_HOST`, `LLM_ENDPOINT` and a credential
(`DATABRICKS_TOKEN`, or `DATABRICKS_CLIENT_ID` + `DATABRICKS_CLIENT_SECRET`) are not set. Once they are:
`python scripts/check_llm.py` performs the live round trip and prints PASS or FAIL.

## 8. External validation (Siemens)

See [EXTERNAL_VALIDATION.md](EXTERNAL_VALIDATION.md). The failure is not detected because it is not visible in the
data: under matched load the gearbox temperature before the failure differs from the post-restart period by
+0.32 °C (0.10 σ), and no other channel shows it. The transfer model itself fits well after offset calibration
(MAE 5.37 → 0.79 °C; the temperature–load slope is 15.4 vs 15.7 °C per unit rated power). A model calibrated only on
the post-restart period does not make the failure visible either; CUSUM crossings there are matched by 91–100 % of
placebo windows. Recommendation: no Siemens-specific model; keep the case as an inconclusive negative study.

## 9. Financial and safety integrity

- `GET /api/assumptions` lists every assumed or simulated input with its status and the environment variable that
  overrides it. Farm B's 5,000 kW is labelled a placeholder, not a verified specification; the finance page shows it.
- `PRICE_SOURCE=csv:<path>` now works (it was documented but not implemented in phase 1).
- Risk index, service-by policy deadline and the null failure probability / RUL keep their explicit labels; the
  prediction API adds `automatic_dispatch` and `evidence` (leading channel, reliability).

## 10. Tests executed

| Command | Result |
|---|---|
| `pytest backend/tests ml/tests` | **110 passed**, 0 failed |
| `npm run typecheck`, production build | passed |
| `npx playwright test` (Chromium, :8787) | **14 passed** |
| `python scripts/forewind.py verify-installation` | all checks passed |
| `python scripts/check_llm.py` | exits 2: not configured (expected without credentials) |

Not tested: live LLM endpoint, anything on Databricks, Lakebase/Postgres (Docker was not running locally).

## 11. Reproduce

```bash
python scripts/forewind.py train-models --benchmark     # model benchmark, training, alert benchmark, calibration (≈ 3 h on 8 cores)
python scripts/forewind.py train-models                 # reuse the stored selection and alert design (≈ 1.5 h)
python ml/training/evaluate_untouched.py               # Farm C, once
python ml/training/compare_baseline.py                 # baseline-vs-improved tables
```
