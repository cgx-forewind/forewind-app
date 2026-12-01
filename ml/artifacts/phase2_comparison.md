# Baseline vs improved — rotoriq-20261128-3054db734d -> current artifacts (see model_manifest.json)

## Farm A — normal-behaviour models (°C; vibration in mG)

| channel | model (improved) | val MAE base | val MAE new | val RMSE base | val RMSE new | OOF R² base | OOF R² new | test MAE base | test MAE new | test RMSE base | test RMSE new |
|---|---|---|---|---|---|---|---|---|---|---|---|
| gen_bearing_de | xgb_quantile_median | 2.98 | 2.83 | 4.08 | 4.05 | 0.89 | 0.88 | 2.95 | 3.05 | 4.01 | 4.29 |
| gen_bearing_nde | xgb_quantile_median | 3.16 | 2.67 | 4.12 | 3.93 | 0.88 | 0.87 | 3.63 | 3.20 | 4.70 | 4.84 |
| gearbox_bearing_hss | regime_xgb | 1.18 | 1.12 | 1.50 | 1.44 | 0.97 | 0.97 | 1.51 | 1.39 | 1.90 | 1.80 |
| gearbox_oil | xgb_baseline | 1.06 | 1.07 | 1.38 | 1.39 | 0.95 | 0.95 | 1.20 | 1.19 | 1.65 | 1.64 |
| hydraulic_oil | xgb_quantile_median | 3.13 | 3.06 | 4.00 | 4.41 | 0.70 | 0.64 | 2.47 | 1.80 | 3.26 | 2.63 |
| gen_stator | lightgbm | 2.56 | 2.37 | 3.64 | 3.49 | 0.98 | 0.98 | 2.72 | 2.83 | 3.78 | 4.17 |
| transformer | regime_xgb | 7.49 | 6.98 | 9.06 | 8.82 | 0.65 | 0.68 | 7.42 | 6.76 | 8.68 | 8.09 |

## Farm A — alert logic

| metric | baseline validation | improved validation | baseline test (exposed) | improved test (exposed) |
|---|---|---|---|---|
| n_anomaly_events | 7 | 7 | 5 | 5 |
| anomaly_detected | 4 | 1 | 3 | 1 |
| n_bearing_events | 2 | 2 | 1 | 1 |
| bearing_detected | 2 | 1 | 1 | 1 |
| event_detection_rate | 0.57 | 0.14 | 0.60 | 0.20 |
| n_normal_events_counted | 5 | 5 | 5 | 5 |
| n_normal_events_contested | 0 | 0 | 0 | 0 |
| normal_windows_with_alert | 2 | 0 | 4 | 2 |
| false_alarm_onsets_in_normal_windows | 3 | 0 | 8 | 2 |
| false_alarms_per_turbine_year | 10.64 | 0.00 | 36.86 | 9.22 |
| false_critical_alerts_normal_windows | 0 | 0 | 1 | 0 |
| red_on_anomaly_events | 1 | 0 | 1 | 1 |
| red_on_bearing_events | 1 | 0 | 1 | 1 |
| median_lead_time_hours | 122.25 | 35.00 | 216.00 | 425.17 |
| event_precision | 0.67 | 1.00 | 0.43 | 0.33 |
| CARE score (combined -> evidence) | 0.654 | 0.619 | 0.576 | 0.483 |

Healthy timeline (out-of-fold residuals, no labelled event): baseline 31.06 alerts and 2.64 critical per turbine-year over 6.4 turbine-years; improved 3.89 and 0.16 over 6.4.

| event | partition | label | description | baseline | improved | improved lead (h) | improved leading channel |
|---|---|---|---|---|---|---|---|
| 0 | validation | anomaly | Generator bearing failure | red | yellow | 35 | gen_bearing_de |
| 3 | validation | normal |  | - | - | n/a |  |
| 10 | validation | anomaly | Gearbox failure | - | - | n/a |  |
| 13 | validation | normal |  | yellow | - | n/a |  |
| 17 | validation | normal |  | - | - | n/a |  |
| 24 | validation | normal |  | yellow | - | n/a |  |
| 25 | validation | normal |  | - | - | n/a |  |
| 26 | validation | anomaly | Hydraulic group | yellow | - | n/a |  |
| 42 | validation | anomaly | Hydraulic group | - | - | n/a |  |
| 45 | validation | anomaly | Hydraulic group | yellow | - | n/a |  |
| 51 | validation | anomaly | Gearbox bearings damaged | yellow | - | n/a |  |
| 72 | validation | anomaly | Gearbox failure | - | - | n/a |  |
| 14 | test | normal |  | - | - | n/a |  |
| 22 | test | anomaly | Hydraulic group | - | - | n/a |  |
| 38 | test | normal |  | yellow | - | n/a |  |
| 40 | test | anomaly | Generator bearing failure | red | red | 425 | gearbox_oil |
| 68 | test | anomaly | Transformer failure | - | - | n/a |  |
| 69 | test | normal |  | red | - | n/a |  |
| 71 | test | normal |  | yellow | yellow | n/a | gearbox_oil |
| 73 | test | anomaly | Hydraulic group | yellow | - | n/a |  |
| 84 | test | anomaly | Hydraulic group | yellow | - | n/a |  |
| 92 | test | normal |  | yellow | yellow | n/a | gen_stator |

## Farm B — normal-behaviour models (°C; vibration in mG)

| channel | model (improved) | val MAE base | val MAE new | val RMSE base | val RMSE new | OOF R² base | OOF R² new | test MAE base | test MAE new | test RMSE base | test RMSE new |
|---|---|---|---|---|---|---|---|---|---|---|---|
| rotor_bearing_1 | xgb_baseline | 2.11 | 2.11 | 3.05 | 3.04 | 0.71 | 0.71 | 1.11 | 1.10 | 1.42 | 1.42 |
| rotor_bearing_2 | xgb_baseline | 1.88 | 1.88 | 2.43 | 2.43 | 0.86 | 0.86 | 2.06 | 2.08 | 2.72 | 2.72 |
| gen_bearing_1 | xgb_quantile_median | 6.03 | 5.24 | 10.69 | 11.15 | 0.25 | 0.20 | 6.96 | 5.14 | 11.49 | 11.30 |
| gen_bearing_2 | xgb_baseline | 3.82 | 3.82 | 4.92 | 4.92 | 0.56 | 0.56 | 3.60 | 3.59 | 4.69 | 4.66 |
| gearbox_bearing | xgb_baseline | 0.88 | 0.88 | 1.20 | 1.21 | 0.95 | 0.95 | 0.70 | 0.69 | 0.97 | 0.96 |
| gearbox_oil | xgb_baseline | 1.07 | 1.07 | 1.37 | 1.37 | 0.93 | 0.93 | 0.86 | 0.87 | 1.10 | 1.11 |
| transformer_cell | xgb_baseline | 8.00 | 8.02 | 11.28 | 11.30 | 0.53 | 0.53 | 5.93 | 5.90 | 8.00 | 8.03 |
| drivetrain_vibration | xgb_quantile_median | 0.06 | 0.05 | 0.17 | 0.18 | 0.52 | 0.49 | 0.05 | 0.04 | 0.07 | 0.07 |

## Farm B — alert logic

| metric | baseline validation | improved validation | baseline test (exposed) | improved test (exposed) |
|---|---|---|---|---|
| n_anomaly_events | 4 | 4 | 2 | 2 |
| anomaly_detected | 3 | 3 | 2 | 1 |
| n_bearing_events | 2 | 2 | 1 | 1 |
| bearing_detected | 2 | 2 | 1 | 1 |
| event_detection_rate | 0.75 | 0.75 | 1.00 | 0.50 |
| n_normal_events_counted | 4 | 4 | 4 | 4 |
| n_normal_events_contested | 1 | 1 | 0 | 0 |
| normal_windows_with_alert | 1 | 1 | 2 | 1 |
| false_alarm_onsets_in_normal_windows | 2 | 1 | 4 | 1 |
| false_alarms_per_turbine_year | 4.73 | 2.36 | 24.54 | 6.13 |
| false_critical_alerts_normal_windows | 0 | 0 | 0 | 0 |
| red_on_anomaly_events | 0 | 1 | 0 | 0 |
| red_on_bearing_events | 0 | 1 | 0 | 0 |
| median_lead_time_hours | 801.00 | 913.33 | 755.17 | 860.33 |
| event_precision | 0.75 | 0.75 | 0.50 | 0.50 |
| CARE score (cusum -> evidence) | 0.703 | 0.679 | 0.572 | 0.582 |

Healthy timeline (out-of-fold residuals, no labelled event): baseline 10.08 alerts and 2.02 critical per turbine-year over 8.4 turbine-years; improved 3.96 and 0.24 over 8.3.

| event | partition | label | description | baseline | improved | improved lead (h) | improved leading channel |
|---|---|---|---|---|---|---|---|
| 19 | validation | anomaly | high temperature in transformer cell | yellow | yellow | 218 | gearbox_bearing |
| 27 | validation | anomaly | Turbine is stopped due to a main bearing damage | yellow | yellow | 913 | rotor_bearing_1 |
| 34 | validation | anomaly | high temperature in transformer cell | - | - | n/a |  |
| 52 | validation | normal |  | - | - | n/a |  |
| 77 | validation | anomaly | Turbine is in standstill since 01.08 due to roto | yellow | red | 1468 | rotor_bearing_1 |
| 82 | validation | normal |  | - | - | n/a |  |
| 83 | validation | normal |  | yellow | yellow | n/a | rotor_bearing_2 |
| 86 | validation | normal |  | - | - | n/a |  |
| 87 | validation | normal (contested) |  | yellow | yellow | n/a | rotor_bearing_1 |
| 2 | test | normal |  | yellow | - | n/a |  |
| 7 | test | anomaly | high temperature in transformer cell | yellow | - | n/a |  |
| 21 | test | normal |  | - | yellow | n/a | gearbox_bearing |
| 23 | test | normal |  | yellow | - | n/a |  |
| 53 | test | anomaly | Rotor Bearing 2 - Damage | yellow | yellow | 860 | rotor_bearing_1 |
| 74 | test | normal |  | - | - | n/a |  |
