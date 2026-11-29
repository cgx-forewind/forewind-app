# External case study — why the Siemens failure was not detected

Investigation of the negative result in `docs/MODEL_EVALUATION.md` §4 (Siemens 2 MW, Mendeley Data
10.17632/3sys4562ny.2, documented gearbox-bearing failure 2012-11-09 13:00; max 24 h mean |z| before the failure = 0.45).

- Script: `ml/training/siemens_investigation.py` (seed 42; reads the raw file, CARE Farm A gold features and the
  transfer-model predictions in `data/processed/gold/siemens_scored.parquet`; changes nothing else).
- Numbers: `ml/artifacts/external_validation/siemens_investigation.json`. Every figure below is taken from that file.
- Reproduce: `.venv\Scripts\python.exe ml/training/siemens_investigation.py` (two consecutive runs gave byte-identical output).

**Status of this document: retrospective root-cause analysis of one event. Nothing here is a validation of the
method, and section 7 in particular is non-causal (it uses data recorded after the failure).**

## Conclusion

1. **The failure is not visible in the only drivetrain temperature the file contains.** The gearbox temperature
   follows load in the 8.5 days before the documented failure exactly as it does in the 19 days after the restart:
   under matched 6 h-mean power the pre-failure median is +0.32 °C (0.10 reference σ) relative to the post-restart
   period, and the transfer-model residual differs by +0.15 °C (0.07 σ). No detector built on this channel can find
   what is not in it.
2. **The transferred model was not the problem.** After removing a constant offset (5.57 °C) the Farm A model
   reproduces the Siemens temperature with MAE 0.79 °C on the pre-failure operating rows (88 % of the variance) —
   the load response of the two machines is similar (15.4 vs 15.7 °C per unit of rated power). Domain shift exists but
   is almost entirely this constant offset.
3. **The calibration window was not the problem either.** The offset from the first 72 h (5.57 °C) and from the
   post-restart period (5.19 °C) differ by 0.38 °C; recalibrating on the post-restart period does not make the
   failure visible.
4. **A separately calibrated Siemens-only model does not make the failure visible.** Fitted only on the post-restart
   period and applied backwards, it gives pre-failure median residuals between −0.35 and +0.14 °C and never reaches a
   24 h mean |z| of 2 in any of four variants. Its CUSUM crossings are not evidence: placebo windows inside the
   reference period cross the same thresholds in 82–100 % of cases.
5. **What limits the case study is the dataset, not the model:** one undocumented "gearbox temperature" sensor, no
   oil / vibration / ambient channel, 8.5 days of history, a 5.8 h stop after which the turbine runs on with unchanged
   thermal behaviour, and no documentation of the failure mode, the bearing position or any repair.

The earlier "possible reasons" (short pre-failure window, contaminated calibration window, different turbine type, no
ambient temperature) are therefore **not** what caused the miss. The honest reading is: *this SCADA channel carries no
detectable precursor of this event at 10-minute resolution*, and the case can neither support nor refute the method.

## 1. Sensor compatibility

| | CARE Farm A (training) | Siemens file |
|---|---|---|
| Target | `sensor_11_avg` "gearbox bearing on high-speed shaft" temperature, °C, 1 °C steps (52 distinct values) | `Gearbox temperature`; described only as "gearbox bearing temperature"; 4,315 distinct values |
| Sensor location / shaft | documented (HSS bearing) | **undocumented** |
| Units | documented | **undocumented** for all 12 parameters |
| Ambient, nacelle, gearbox oil, vibration, status | ambient + oil + status available | **none** |

- File: 4,320 rows × 13 columns (`UNIX-TS`, Active Power, Reactive power, Wind speed, Rotor speed, Generator speed,
  Voltage, Current, Generator temperature 1/2, Gearbox temperature, Active/Reactive power delivered).
- Silver and scored targets match the raw column exactly (`silver_matches_raw`, `scored_target_matches_raw` = true).
- Inferred from the data, not documented: `Rotor speed` ≈ generator speed (median ratio 1.00328), so it is not a
  low-speed-shaft rpm; `Active Power` / `Active power delivered` = 6.0 (consistent with energy per 10 min); Active
  Power reaches 2,516 (p99.5 = 2,380; 2.5 % of rows above 2,000) although the turbine is described as 2 MW.
- Documented sample 1232 is, counted from 1, the 13:10 row (first zero-power row); the 13:00 row has zero-based index 1230.
- **Other signals** (pre-failure vs post-restart, steady rows, matched on 6 h-mean power; in reference-period σ):
  generator temperature 1 / 2 +0.32 / +0.32 σ (+1.27 / +1.26 °C), generator temperature 1 − 2 +0.15 σ, gearbox −
  generator temperature −0.32 σ, generator speed +0.11 σ, wind at equal power +0.10 σ, power / wind³ −0.32 σ,
  voltage +0.25 σ, current / power +0.11 σ, reactive / active power +0.61 σ (+1.13 σ in the last 24 h — an electrical
  set-point quantity, not a drivetrain signal). **No channel in the file separates the pre-failure days from the later
  period by even 1 σ on the full pre-failure window.** No ambient channel exists, so the small temperature
  differences are confounded with weather.
- Final hours: the gearbox temperature was 62.8–64.7 °C at 481–788 kW between 10:00 and 12:30 (last 6 h mean 62.6 °C, max
  64.65 °C; pre-failure maximum 70.55 °C occurred on 2012-11-07 11:40 at full load). The largest 10-minute rise before
  the failure was 2.37 °C, smaller than in the reference period (5.33 °C, restarts). The event appears only as the
  stop itself.

## 2. Bearing type and turbine differences

Documented: Siemens = "2 MW Siemens wind turbine drivetrain", wind farm on the Baltic Sea coast in northern Poland;
"a gearbox bearing failure occurred and was recorded" at the stated time. CARE Farm A = onshore, Portugal, 5 turbines
in the training population, HSS gearbox-bearing temperature.

**Undocumented:** turbine model, gearbox design / stages / ratio, bearing type (both datasets), position of the failed
bearing, failure mode, how it was detected, whether anything was repaired or replaced, and the condition afterwards.

Observed difference: operating generator speed p05–p95 is 784–1,126 (Siemens) vs 1,107–1,681 rpm (Farm A).

## 3. Operating conditions and feature distributions

Siemens power is rescaled by p99.5 (2,380 → 0.976, the Farm A p99.5); the documented 2,000 kW maps to 0.82.

| Quantity | CARE Farm A (338,419 fit rows) | Siemens (4,320 rows) | KS |
|---|---|---|---|
| Wind, median / p95 [m/s] | 5.3 / 13.0 | 6.6 / 10.3 | 0.23 |
| Normalised power, median / p95 | 0.109 / 0.966 | 0.182 / 0.679 | 0.29 |
| 24 h mean power, median | 0.154 | 0.210 | 0.21 |
| Target, all rows, median / p99 [°C] | 53 / 68 | 61.3 / 69.9 | 0.45 |
| Target, operating rows, median / IQR [°C] | 58 / 9.0 | 62.0 / 6.0 | 0.39 |
| Operating share | 0.71 | 0.90 | |

- Siemens rows with any model feature outside the Farm A training min–max: **1.3 %**; outside the p01–p99 band:
  7.9 % (pre-failure rows: 4.3 %). The Siemens inputs lie inside the training domain.
- 7.7 % of Siemens operating rows exceed the Farm A p99 target (68 °C); none exceed the Farm A maximum (72 °C).
- The shift *inside* the Siemens file is larger than the shift to Farm A: KS pre-failure vs post-restart is 0.46
  (wind), 0.46 (power) and 0.68 (24 h mean power). Mean power was 963 before the failure and 389 afterwards (mean wind
  8.19 vs 5.75 m/s).

## 4. Sampling, gaps, operating share

- 4,319 intervals of exactly 10 min; 0 gaps, 0 duplicates, 0 missing values (same sampling as CARE).
- 8.54 days before the failure; 798 pre-failure rows remain after the 72 h calibration window.
- Operating share: **0.993 before** the failure (8 standstill rows in 3 runs, longest 4 rows) vs **0.869 after**
  (406 standstill rows in 29 runs, longest 97 rows starting 2012-11-28 01:50).
- The stop: last operating row 13:00, first zero-power row 13:10, sustained operation again at 18:50 —
  **5.83 h** after the documented failure. The gearbox temperature reads exactly 0 at three timestamps during the stop
  (16:40, 17:40, 18:20). After the restart the turbine operates until the end of the file.

## 5. Temperature–load relationship and zero-shot error

| OLS slope of target on 6 h-mean normalised power, operating rows | °C per unit rated power | Intercept |
|---|---|---|
| CARE Farm A, all turbines (per turbine: 13.9–19.2) | 15.7 | 51.2 |
| Siemens, steady rows | 15.4 | 58.6 |
| Farm A model's prediction on Siemens | 17.7 | 52.4 |
| Transfer residual on Siemens | 1.2 (R² 0.017) | 4.8 |

By load bin the Siemens steady median exceeds the Farm A median by 6.0–7.8 °C in every bin (e.g. 60.0 vs 54 °C at
0.1–0.2, 69.4 vs 63 °C at 0.8–1.2), and the transfer residual median stays between 4.75 and 6.75 °C. The domain shift
is a level offset, not a different load response.

| Transfer-model error (operating rows) | Raw MAE | MAE after first-72 h offset | MAE after post-restart offset |
|---|---|---|---|
| First 72 h (n = 428) | 5.54 | 0.93 | 0.97 |
| Whole pre-failure period (n = 1,222) | 5.37 | 0.79 | 0.78 |
| Post-restart reference (n = 2,429) | 5.15 | 1.30 | 1.25 |

The pre-failure period is the *best*-fitting part of the file, not an anomalous one.

## 6. Normal-behaviour calibration: pre-failure vs post-restart

| Transfer residual (observed − expected) | Offset (median) [°C] | Robust σ [°C] |
|---|---|---|
| First 72 h (published calibration) | 5.57 | 1.16 |
| Whole pre-failure period | 5.36 | 0.93 |
| Last 72 h / 24 h / 6 h before the failure | 5.30 / 5.59 / 5.49 | |
| Post-restart reference (operating / steady) | 5.19 / 5.19 | 1.32 / 1.21 |

- Pre-failure minus reference offset: +0.17 °C (operating), +0.09 °C (steady). First 72 h minus reference (steady):
  +0.20 °C. The first 72 h were not measurably "already degraded".
- Raw target, matched on 6 h-mean power (6 bins, 941 pre-failure rows): +0.32 °C, per-bin range −1.26 to +1.24 °C.
- Trend of the pre-failure residual: −0.05 °C/day (R² 0.012); lag-1 autocorrelation 0.83.
- Detectability: with σ = 1.16 °C a 24 h mean |z| ≥ 2 needs a sustained shift of 2.32 °C. The 24 h mean residual
  (relative to the reference offset) was +0.19 °C at the last row before the failure; its pre-failure range was −0.17 to
  +2.30 °C, the maximum occurring at 2012-11-01 05:50, the first evaluable row of the file (6 h of data in the window), not
  near the failure.
- Recalibrating offset/σ on the reference period (retrospective): pre-failure max 24 h mean |z| = 1.74, no crossing of
  2 or 3; CUSUM ≥ 50 is crossed once, on 2012-11-01 10:50, 194 h before the failure (max CUSUM 51.4). The same
  statistic on 11 placebo windows of equal length inside the reference period gives max CUSUM 114–212 and crosses
  CUSUM ≥ 50 in 100 % and |z| ≥ 2 in 91 % of windows. The pre-failure period is quieter than the reference period.
- The published post-failure max |z| of 7.12 is a *negative* excursion on 2012-11-29 (cold restart after the long
  standstill of 2012-11-28), i.e. colder than expected, not a fault signature.

## 7. Separately calibrated Siemens-only model (retrospective, non-causal)

**Framing.** The model is fitted only on rows later than failure + 48 h (2012-11-11 13:10 → 2012-11-30 23:50, 2,429
operating rows) and applied backwards to the pre-failure days. No pre-failure row and no row of the stop is used for
fitting or calibration. This could not have been done in real time, the reference period's health is an assumption
(no repair is documented), and it concerns a single event. **It must not be described as independent validation or as
a detection.** σ and the null distribution come from 5 contiguous out-of-fold blocks of the reference period.

| Variant | Out-of-fold MAE / robust σ [°C] | Pre-failure residual: median / last 24 h / last 6 h [°C] | Pre-failure max 24 h mean \|z\| | Placebo max \|z\| (min / median / max) |
|---|---|---|---|---|
| Ridge, transfer features | 1.36 / 1.34 | −0.35 / −0.30 / −0.02 | 1.86 (negative) | 1.04 / 3.29 / 4.62 |
| XGBoost, transfer features | 0.79 / 0.68 | +0.14 / +0.03 / +0.77 | 1.06 | 0.65 / 3.69 / 5.32 |
| Ridge, + generator speed | 0.97 / 0.94 | −0.02 / −0.01 / +0.17 | 0.77 | 1.23 / 3.54 / 4.63 |
| XGBoost, + generator speed | 0.75 / 0.65 | +0.12 / +0.07 / +0.58 | 1.20 | 0.72 / 3.81 / 5.77 |

- **24 h mean |z| ≥ 2 or ≥ 3 is never reached before the failure in any variant.**
- CUSUM ≥ 50 is crossed in all four variants and CUSUM ≥ 100 in two (first crossings 2012-11-07 07:30 → 2012-11-08
  05:20, i.e. 31.7–53.5 h before the failure). These crossings are **not a detection**:
  - they start on 2012-11-07, the day the turbine ran at full load (6 h-mean power up to 2,294 vs a training maximum
    of 1,323); 34 % of pre-failure operating rows lie outside the reference-period feature range, where the model
    extrapolates. Restricted to rows inside the training range, max CUSUM is 26–50 and max |z| 0.39–0.78;
  - the ridge crossing is *negative* (colder than expected), the tree-model crossings positive — the sign depends on
    the model, not on the turbine;
  - the placebo windows cross CUSUM ≥ 50 in 91–100 % and CUSUM ≥ 100 in 82–91 % of cases (median placebo max CUSUM
    458–514 vs 50–235 before the failure).
- The +0.6 to +0.8 °C median residual of the two tree models in the last 6 h is below one out-of-fold standard
  deviation (1.2–1.3 °C) and is absent in both ridge models (−0.02 / +0.17 °C).

**Answer:** no — a separately calibrated model does not make this failure visible; no lead time can be stated.

## Recommendation

- Do **not** add a Siemens-specific model to the product or report one as validation. With one event, no healthy
  history before it, and a reference period that lies after the failure, any such model can only be fitted non-causally
  and — as shown above — it still shows nothing.
- Keep the Siemens case in the documentation as an **inconclusive negative case study**: "not detected; the available
  temperature channel shows no precursor (pre-failure vs post-restart difference 0.1 σ under matched load)".
- Per-turbine commissioning calibration (offset + σ) remains the right general mechanism for a new turbine type: here it
  reduced the error from 5.4 to 0.8 °C. A full site-specific NBM is appropriate only where months of documented-healthy
  history exist *before* the period to be monitored; that requirement is not met by this file.
- If external validation is still wanted, use a dataset with documented sensor positions, an ambient channel and healthy
  history (the Greek farm inspected in `docs/DATASET_REPORT.md` has named bearing temperatures but is a
  normal-operation dataset, so it could test transfer error, not failure detection).

## Limitations

- One turbine, one event, 30 days: no statistical statement is possible; no significance levels are given.
- The reference period lies after the failure; its health is assumed. If the bearing was not repaired during the
  5.83 h stop, the "reference" would itself be degraded and a pre/post comparison could not show a difference — the
  data cannot distinguish "no thermal signature" from "unchanged condition before and after".
- No ambient temperature: weather changes during November are confounded with every temperature comparison.
- Sensor location, bearing position, failure mode and units are undocumented; statements about them are marked as
  inferred or undocumented.
- 10-minute residuals are strongly autocorrelated and the 11 placebo windows overlap, so they are an indication of
  the false-alarm level, not an independent sample.
- 34 % of pre-failure rows are outside the load range of the reference period (high-wind days 7–8 November); tree
  models cannot extrapolate there and linear models extrapolate with bias.
- Transfer-model predictions are taken from `siemens_scored.parquet` as written by `external_validation.py`; a
  retrained transfer model would change the figures in sections 5–6 slightly.
- The dataset documentation was read from the Mendeley Data record on 2026-11-29 and is quoted in the JSON
  (`sensor_compatibility.documented`); nothing beyond it is assumed.
