# Model card — normal-behaviour models, CARE Wind Farm A

- **Algorithm**: XGBoost regressors (one per monitored channel), native JSON format. Seed 42.
- **Training data**: CARE to Compare Wind Farm A — official training parts minus every prediction window, normal status only (338,419 rows).
- **Mode**: full
- **Intended use**: expected healthy value of each channel given operating conditions; residual = measured − expected feeds the anomaly stage.
- **Not for**: turbines of another type/site without re-estimating the residual offset; failure probability; RUL.

| channel | n train | n val | n test | val MAE | val RMSE | val R² | linear MAE | rolling-7d MAE | LOTO MAE | test MAE |
|---|---|---|---|---|---|---|---|---|---|---|
| gen_bearing_de | 287,565 | 50,749 | 11,261 | 2.978 | 4.080 | 0.894 | 3.499 | 9.903 | 3.378 | 2.949 |
| gen_bearing_nde | 287,565 | 50,762 | 11,261 | 3.159 | 4.121 | 0.921 | 3.709 | 11.532 | 3.839 | 3.635 |
| gearbox_bearing_hss | 287,654 | 50,765 | 11,261 | 1.179 | 1.502 | 0.974 | 1.846 | 7.374 | 1.675 | 1.509 |
| gearbox_oil | 287,654 | 50,765 | 11,261 | 1.059 | 1.384 | 0.942 | 2.177 | 4.513 | 1.385 | 1.197 |
| hydraulic_oil | 287,654 | 50,765 | 11,261 | 3.133 | 4.002 | 0.538 | 4.167 | 3.413 | 4.795 | 2.472 |
| gen_stator | 287,565 | 50,765 | 11,261 | 2.557 | 3.641 | 0.981 | 3.927 | 20.301 | 3.537 | 2.721 |
| transformer | 287,654 | 50,765 | 11,261 | 7.487 | 9.058 | 0.601 | 9.051 | 8.634 | 10.710 | 7.423 |

**Limitations**: SCADA 10-minute averages only; turbines anonymised; expectations are only valid in normal operating status; the rolling-mean baseline uses the target's own past and therefore cannot be used for fault detection (it follows a fault).

**Readiness**: validated on held-out operating periods and held-out turbines of the same farm.