# Model card — normal-behaviour models, CARE Wind Farm B

- **Algorithm**: one gradient-boosted tree model per monitored channel; family chosen per channel on healthy data (ml/training/benchmark_nbm.py (model_selection.json)). Seed 42.
- **Families in use**: rotor_bearing_1: xgb_baseline, rotor_bearing_2: xgb_baseline, gen_bearing_1: xgb_quantile_median, gen_bearing_2: xgb_baseline, gearbox_bearing: xgb_baseline, gearbox_oil: xgb_baseline, transformer_cell: xgb_baseline, drivetrain_vibration: xgb_quantile_median
- **Training data**: CARE to Compare Wind Farm B — official training parts minus every prediction window, normal status only (443,258 rows).
- **Mode**: full
- **Intended use**: expected healthy value of each channel given operating conditions; residual = measured − expected feeds the anomaly stage.
- **Not for**: turbines of another type/site without re-estimating the residual offset; failure probability; RUL.

| channel | n train | n val | n test | val MAE | val RMSE | val R² | linear MAE | rolling-7d MAE | LOTO MAE | test MAE |
|---|---|---|---|---|---|---|---|---|---|---|
| rotor_bearing_1 | 376,766 | 66,492 | 8,191 | 2.107 | 3.042 | 0.760 | 2.188 | 3.869 | 2.693 | 1.105 |
| rotor_bearing_2 | 375,899 | 66,492 | 8,191 | 1.878 | 2.431 | 0.868 | 2.069 | 4.892 | 2.081 | 2.084 |
| gen_bearing_1 | 376,766 | 66,492 | 8,191 | 5.240 | 11.149 | 0.198 | 6.619 | 7.329 | 5.424 | 5.142 |
| gen_bearing_2 | 376,766 | 66,492 | 8,191 | 3.820 | 4.917 | 0.609 | 4.516 | 5.853 | 4.182 | 3.585 |
| gearbox_bearing | 376,766 | 66,492 | 8,191 | 0.880 | 1.206 | 0.961 | 1.747 | 4.539 | 0.918 | 0.690 |
| gearbox_oil | 376,766 | 66,492 | 8,191 | 1.070 | 1.370 | 0.943 | 1.962 | 4.320 | 1.098 | 0.867 |
| transformer_cell | 376,766 | 66,492 | 8,191 | 8.023 | 11.302 | 0.566 | 8.469 | 10.921 | 9.301 | 5.903 |
| drivetrain_vibration | 376,766 | 66,492 | 8,191 | 0.054 | 0.175 | 0.447 | 0.075 | 0.113 | 0.067 | 0.044 |

**Limitations**: SCADA 10-minute averages only; turbines anonymised; expectations are only valid in normal operating status; the rolling-mean baseline uses the target's own past and therefore cannot be used for fault detection (it follows a fault).

**Readiness**: validated on held-out operating periods and held-out turbines of the same farm.