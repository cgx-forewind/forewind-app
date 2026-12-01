# Model card — normal-behaviour models, CARE Wind Farm A

- **Algorithm**: one gradient-boosted tree model per monitored channel; family chosen per channel on healthy data (ml/training/benchmark_nbm.py (model_selection.json)). Seed 42.
- **Families in use**: gen_bearing_de: xgb_quantile_median, gen_bearing_nde: xgb_quantile_median, gearbox_bearing_hss: regime_xgb, gearbox_oil: xgb_baseline, hydraulic_oil: xgb_quantile_median, gen_stator: lightgbm, transformer: regime_xgb
- **Training data**: CARE to Compare Wind Farm A — official training parts minus every prediction window, normal status only (338,419 rows).
- **Mode**: full
- **Intended use**: expected healthy value of each channel given operating conditions; residual = measured − expected feeds the anomaly stage.
- **Not for**: turbines of another type/site without re-estimating the residual offset; failure probability; RUL.

| channel | n train | n val | n test | val MAE | val RMSE | val R² | linear MAE | rolling-7d MAE | LOTO MAE | test MAE |
|---|---|---|---|---|---|---|---|---|---|---|
| gen_bearing_de | 287,565 | 50,749 | 11,261 | 2.831 | 4.045 | 0.896 | 3.499 | 9.903 | 3.332 | 3.045 |
| gen_bearing_nde | 287,565 | 50,762 | 11,261 | 2.669 | 3.932 | 0.928 | 3.709 | 11.532 | 3.497 | 3.200 |
| gearbox_bearing_hss | 287,654 | 50,765 | 11,261 | 1.119 | 1.436 | 0.976 | 1.846 | 7.374 | 1.672 | 1.386 |
| gearbox_oil | 287,654 | 50,765 | 11,261 | 1.067 | 1.388 | 0.941 | 2.177 | 4.513 | 1.382 | 1.189 |
| hydraulic_oil | 287,654 | 50,765 | 11,261 | 3.059 | 4.415 | 0.438 | 4.167 | 3.413 | 4.519 | 1.798 |
| gen_stator | 287,565 | 50,765 | 11,261 | 2.370 | 3.490 | 0.982 | 3.927 | 20.301 | 3.541 | 2.829 |
| transformer | 287,654 | 50,765 | 11,261 | 6.976 | 8.823 | 0.622 | 9.051 | 8.634 | 10.243 | 6.760 |

**Limitations**: SCADA 10-minute averages only; turbines anonymised; expectations are only valid in normal operating status; the rolling-mean baseline uses the target's own past and therefore cannot be used for fault detection (it follows a fault).

**Readiness**: validated on held-out operating periods and held-out turbines of the same farm.