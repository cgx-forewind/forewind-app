# Model card — anomaly detection + risk index, CARE Wind Farm A

- **Chosen detector**: `combined` (selected on validation events by CARE score).
- **Components**: Isolation Forest on residual features, Isolation Forest on raw sensors, residual-only rule, CUSUM; 12 h persistence + hysteresis.
- **Calibration events**: [0, 3, 10, 13, 17, 24, 25, 26, 42, 45, 51, 72]  ·  **Test events (untouched)**: [14, 22, 38, 40, 68, 69, 71, 73, 84, 92]
- **Thresholds**: point-wise 0.087, yellow 0.324, red 0.727 (persistent score).

| detector | CARE val | CARE test | coverage | accuracy | reliability | earliness |
|---|---|---|---|---|---|---|
| residual | 0.650 | 0.374 | 0.763 | 0.374 | 0.556 | 0.714 |
| cusum | 0.645 | 0.596 | 0.681 | 0.556 | 0.556 | 0.628 |
| iforest_raw | 0.631 | 0.604 | 0.697 | 0.633 | 0.556 | 0.501 |
| combined | 0.654 | 0.576 | 0.609 | 0.649 | 0.556 | 0.418 |

| alert logic | events (anom/normal) | detection rate | precision | false alarms / turbine-year | median lead (h) | red on anomaly / normal |
|---|---|---|---|---|---|---|
| validation | 7/5 | 0.5714285714285714 | 0.6666666666666666 | 10.651894886171721 | 122.25 | 1/0 |
| test | 5/5 | 0.6 | 0.42857142857142855 | 37.3394902761744 | 216.0 | 1/1 |

**Important**: the risk index is an anomaly-based index, **not** a failure probability. Event counts are small; all rates carry wide uncertainty.
**Unsupported**: non-normal operating status (no evidence is produced), sensors outside the documented channel list.