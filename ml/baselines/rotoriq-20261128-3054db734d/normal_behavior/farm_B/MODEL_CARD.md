# Model card — normal-behaviour models, CARE Wind Farm B

- **Algorithm**: XGBoost regressors (one per monitored channel), native JSON format. Seed 42.
- **Training data**: CARE to Compare Wind Farm B — official training parts minus every prediction window, normal status only (443,258 rows).
- **Mode**: full
- **Intended use**: expected healthy value of each channel given operating conditions; residual = measured − expected feeds the anomaly stage.
- **Not for**: turbines of another type/site without re-estimating the residual offset; failure probability; RUL.

| channel | n train | n val | n test | val MAE | val RMSE | val R² | linear MAE | rolling-7d MAE | LOTO MAE | test MAE |
|---|---|---|---|---|---|---|---|---|---|---|
| rotor_bearing_1 | 376,766 | 66,492 | 8,191 | 2.115 | 3.050 | 0.759 | 2.188 | 3.869 | 2.689 | 1.109 |
| rotor_bearing_2 | 375,899 | 66,492 | 8,191 | 1.881 | 2.429 | 0.868 | 2.069 | 4.892 | 2.085 | 2.064 |
| gen_bearing_1 | 376,766 | 66,492 | 8,191 | 6.030 | 10.689 | 0.263 | 6.619 | 7.329 | 6.273 | 6.962 |
| gen_bearing_2 | 376,766 | 66,492 | 8,191 | 3.816 | 4.915 | 0.609 | 4.516 | 5.853 | 4.179 | 3.597 |
| gearbox_bearing | 376,766 | 66,492 | 8,191 | 0.878 | 1.199 | 0.962 | 1.747 | 4.539 | 0.918 | 0.698 |
| gearbox_oil | 376,766 | 66,492 | 8,191 | 1.071 | 1.370 | 0.943 | 1.962 | 4.320 | 1.098 | 0.857 |
| transformer_cell | 376,766 | 66,492 | 8,191 | 8.002 | 11.277 | 0.568 | 8.469 | 10.921 | 9.320 | 5.930 |
| drivetrain_vibration | 376,766 | 66,492 | 8,191 | 0.061 | 0.171 | 0.474 | 0.075 | 0.113 | 0.075 | 0.049 |

**Limitations**: SCADA 10-minute averages only; turbines anonymised; expectations are only valid in normal operating status; the rolling-mean baseline uses the target's own past and therefore cannot be used for fault detection (it follows a fault).

**Readiness**: validated on held-out operating periods and held-out turbines of the same farm.