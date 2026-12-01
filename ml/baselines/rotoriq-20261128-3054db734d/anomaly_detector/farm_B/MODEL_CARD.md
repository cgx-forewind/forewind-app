# Model card — anomaly detection + risk index, CARE Wind Farm B

- **Chosen detector**: `cusum` (selected on validation events by CARE score).
- **Components**: Isolation Forest on residual features, Isolation Forest on raw sensors, residual-only rule, CUSUM; 12 h persistence + hysteresis.
- **Calibration events**: [19, 27, 34, 52, 77, 82, 83, 86, 87]  ·  **Test events (untouched)**: [2, 7, 21, 23, 53, 74]
- **Thresholds**: point-wise 278.632, yellow 516.096, red 1353.437 (persistent score).

| detector | CARE val | CARE test | coverage | accuracy | reliability | earliness |
|---|---|---|---|---|---|---|
| residual | 0.625 | 0.567 | 0.332 | 0.938 | 0.500 | 0.128 |
| cusum | 0.703 | 0.572 | 0.462 | 0.755 | 0.556 | 0.331 |
| iforest_raw | 0.593 | 0.413 | 0.293 | 0.715 | 0.227 | 0.115 |
| combined | 0.684 | 0.655 | 0.480 | 0.842 | 0.714 | 0.400 |

| alert logic | events (anom/normal) | detection rate | precision | false alarms / turbine-year | median lead (h) | red on anomaly / normal |
|---|---|---|---|---|---|---|
| validation | 4/5 | 0.75 | 0.6 | 6.244505168112154 | 801.0 | 0/0 |
| test | 2/4 | 1.0 | 0.5 | 24.537815126050422 | 755.1666666666667 | 0/0 |

**Important**: the risk index is an anomaly-based index, **not** a failure probability. Event counts are small; all rates carry wide uncertainty.
**Unsupported**: non-normal operating status (no evidence is produced), sensors outside the documented channel list.