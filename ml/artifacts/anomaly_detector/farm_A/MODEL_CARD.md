# Model card — anomaly detection + risk index, CARE Wind Farm A

- **Serving detector**: `evidence` - design {"scale": "fixed", "stat": "mean24", "side": "abs", "agg": "weighted", "gate": "none", "persist_rows": 72, "hold_rows": 36, "advisory_weight": 0.5, "exit_factor": 0.8, "red_persist_rows": 144}; thresholds calibrated to {'yellow': 4.0, 'red': 0.25} alert onsets per turbine-year on the healthy timeline.
- **Compared**: Isolation Forest on residual features, Isolation Forest on raw sensors, residual-only rule, CUSUM, evidence detector.
- **Calibration events**: [0, 3, 10, 13, 17, 24, 25, 26, 42, 45, 51, 72]  ·  **Test events (untouched)**: [14, 22, 38, 40, 68, 69, 71, 73, 84, 92]
- **Thresholds**: point-wise 0.526, yellow 1.299, red 2.427 (persistent score).

| detector | CARE val | CARE test | coverage | accuracy | reliability | earliness |
|---|---|---|---|---|---|---|
| residual | 0.631 | 0.603 | 0.634 | 0.726 | 0.556 | 0.374 |
| cusum | 0.596 | 0.587 | 0.607 | 0.630 | 0.556 | 0.514 |
| iforest_raw | 0.631 | 0.604 | 0.697 | 0.633 | 0.556 | 0.501 |
| combined | 0.660 | 0.569 | 0.561 | 0.684 | 0.556 | 0.361 |
| evidence | 0.619 | 0.483 | 0.709 | 0.483 | 0.556 | 0.556 |

| alert logic | events (anom/normal) | detection rate | precision | false alarms / turbine-year | median lead (h) | red on anomaly / normal |
|---|---|---|---|---|---|---|
| validation | 7/5 | 0.14285714285714285 | 1.0 | 0.0 | 35.0 | 0/0 |
| test | 5/5 | 0.2 | 0.3333333333333333 | 9.216201998947922 | 425.1666666666667 | 1/0 |

Healthy timeline (out-of-fold, 6.4 turbine-years): 3.89 alert onsets and 0.16 critical onsets per turbine-year.

**Important**: the risk index is an anomaly-based index, **not** a failure probability. Event counts are small; all rates carry wide uncertainty.
**Unsupported**: non-normal operating status (no evidence is produced), sensors outside the documented channel list.