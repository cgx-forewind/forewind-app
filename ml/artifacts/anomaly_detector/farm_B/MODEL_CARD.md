# Model card — anomaly detection + risk index, CARE Wind Farm B

- **Serving detector**: `evidence` - design {"scale": "fixed", "stat": "mean24", "side": "abs", "agg": "weighted", "gate": "none", "persist_rows": 72, "hold_rows": 36, "advisory_weight": 0.5, "exit_factor": 0.8, "red_persist_rows": 144}; thresholds calibrated to {'yellow': 4.0, 'red': 0.25} alert onsets per turbine-year on the healthy timeline.
- **Compared**: Isolation Forest on residual features, Isolation Forest on raw sensors, residual-only rule, CUSUM, evidence detector.
- **Calibration events**: [19, 27, 34, 52, 77, 82, 83, 86, 87]  ·  **Test events (untouched)**: [2, 7, 21, 23, 53, 74]
- **Thresholds**: point-wise 0.741, yellow 1.316, red 2.505 (persistent score).

| detector | CARE val | CARE test | coverage | accuracy | reliability | earliness |
|---|---|---|---|---|---|---|
| residual | 0.614 | 0.529 | 0.145 | 0.984 | 0.500 | 0.032 |
| cusum | 0.699 | 0.516 | 0.465 | 0.696 | 0.385 | 0.339 |
| iforest_raw | 0.593 | 0.413 | 0.293 | 0.715 | 0.227 | 0.115 |
| combined | 0.694 | 0.661 | 0.475 | 0.868 | 0.714 | 0.382 |
| evidence | 0.679 | 0.582 | 0.478 | 0.881 | 0.278 | 0.392 |

| alert logic | events (anom/normal) | detection rate | precision | false alarms / turbine-year | median lead (h) | red on anomaly / normal |
|---|---|---|---|---|---|---|
| validation | 4/5 | 0.75 | 0.75 | 2.364797984342662 | 913.3333333333334 | 1/0 |
| test | 2/4 | 0.5 | 0.5 | 6.1344537815126055 | 860.3333333333334 | 0/0 |

Healthy timeline (out-of-fold, 8.3 turbine-years): 3.96 alert onsets and 0.24 critical onsets per turbine-year.

**Important**: the risk index is an anomaly-based index, **not** a failure probability. Event counts are small; all rates carry wide uncertainty.
**Unsupported**: non-normal operating status (no evidence is produced), sensors outside the documented channel list.