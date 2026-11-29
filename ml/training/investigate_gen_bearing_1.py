"""Phase 2 — why is the Farm B "generator bearing temperature 1" model poor (R² about 0.26)?

    python ml/training/investigate_gen_bearing_1.py

Healthy fit rows only (no event window is read). Looks at sensor behaviour, missing values, operating regimes,
feature quality and residual distribution, and tests three remedies on the forward-in-time validation split:
  (a) robust objective, (b) excluding hot-excursion rows from training, (c) a cross-sensor input (bearing 2).
Output: ml/artifacts/normal_behavior/farm_B/gen_bearing_1_investigation.json
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import xgboost as xgb

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ml.common import ARTIFACTS, GOLD, NBM_FEATURES, SEED  # noqa: E402
from ml.training.lib import dump, regression_metrics  # noqa: E402

CH, SIB = "gen_bearing_1", "gen_bearing_2"
HOT = 80.0  # °C: far above the bulk of the distribution (p75 is about 59 °C)


def episodes(mask: np.ndarray) -> list[int]:
    """Lengths (rows) of consecutive True runs."""
    d = np.diff(np.r_[0, mask.astype(int), 0])
    return (np.nonzero(d == -1)[0] - np.nonzero(d == 1)[0]).tolist()


def fit(X, y, **kw):
    p = dict(n_estimators=300, max_depth=7, learning_rate=0.05, subsample=0.8, colsample_bytree=0.8, random_state=SEED, tree_method="hist", n_jobs=2)
    p.update(kw)
    return xgb.XGBRegressor(**p).fit(X, y, verbose=False)


def main() -> int:
    g = pd.read_parquet(GOLD / "care_farm_B_features.parquet").sort_values(["series", "ts"]).reset_index(drop=True)
    h = g[g.fit_eligible & g.is_normal & g[CH].notna()].copy()
    is_val = np.zeros(len(h), bool)
    for _, d in h.groupby("series"):
        is_val[h.index.get_indexer(d.index[d["ts"] > d["ts"].quantile(0.85)])] = True
    out = {"channel": CH, "rows": int(len(h)), "hot_threshold_c": HOT}
    # --- sensor behaviour
    y = h[CH].to_numpy(float)
    out["distribution"] = {**{f"p{int(q * 100):02d}": float(np.quantile(y, q)) for q in (0.01, 0.25, 0.5, 0.75, 0.95, 0.99)}, "max": float(y.max()),
                           "share_above_hot": float((y > HOT).mean()), "share_above_100": float((y > 100).mean()),
                           "sibling_share_above_hot": float((h[SIB] > HOT).mean()), "sibling_max": float(h[SIB].max())}
    out["missing"] = {"target_missing_share_all_normal_fit_rows": float(g.loc[g.fit_eligible & g.is_normal, CH].isna().mean()),
                      "feature_missing_share_max": float(h[NBM_FEATURES].isna().mean().max())}
    per = {}
    for a, d in h.groupby("asset_id"):
        hot = (d[CH] > HOT).to_numpy()
        ep = episodes(hot)
        month = d.groupby(d["ts"].dt.strftime("%Y-%m"))[CH].median()
        per[str(a)] = {"share_above_hot": float(hot.mean()), "hot_episodes": len(ep), "median_episode_hours": float(np.median(ep) / 6) if ep else None,
                       "longest_episode_hours": float(max(ep) / 6) if ep else None, "max": float(d[CH].max()),
                       "monthly_median_min": float(month.min()), "monthly_median_max": float(month.max()),
                       "corr_with_sibling": float(d[CH].corr(d[SIB])), "corr_with_power_6h": float(d[CH].corr(d["power_mean_6h"])),
                       "corr_with_ambient": float(d[CH].corr(d["ambient"])),
                       "sibling_delta_during_hot_c": float((d.loc[hot, SIB].mean() - d.loc[~hot, SIB].mean())) if hot.any() else None}
    out["per_turbine"] = per
    hot_all = (h[CH] > HOT).to_numpy()
    out["hot_rows_operating_conditions"] = {"mean_power_fraction_hot": float(h.loc[hot_all, "power"].mean()), "mean_power_fraction_other": float(h.loc[~hot_all, "power"].mean()),
                                            "mean_ambient_hot": float(h.loc[hot_all, "ambient"].mean()), "mean_ambient_other": float(h.loc[~hot_all, "ambient"].mean()),
                                            "sibling_mean_hot": float(h.loc[hot_all, SIB].mean()), "sibling_mean_other": float(h.loc[~hot_all, SIB].mean())}
    # --- models on the forward validation split
    rng = np.random.RandomState(SEED)
    tr = np.nonzero(~is_val)[0]
    tr = np.sort(rng.choice(tr, min(len(tr), 150_000), replace=False))
    va = np.nonzero(is_val)[0]
    X, Xs = h[NBM_FEATURES].to_numpy(np.float32), h[NBM_FEATURES + [SIB]].to_numpy(np.float32)
    yv, hot_v = y[va], y[va] > HOT

    def report(pred):
        e = np.abs(pred - yv)
        m = regression_metrics(yv, pred)
        return {"mae": m["mae"], "rmse": m["rmse"], "r2": m["r2"], "median_ae": float(np.median(e)), "p95_ae": float(np.quantile(e, 0.95)),
                "mae_excluding_hot_rows": float(e[~hot_v].mean()), "r2_excluding_hot_rows": regression_metrics(yv[~hot_v], pred[~hot_v])["r2"]}

    base = fit(X[tr], y[tr])
    res = {"baseline_squared_error": report(base.predict(X[va]))}
    res["robust_absolute_error_objective"] = report(fit(X[tr], y[tr], objective="reg:absoluteerror").predict(X[va]))
    cool = tr[y[tr] <= HOT]
    res["trained_without_hot_rows"] = report(fit(X[cool], y[cool]).predict(X[va]))
    res["cross_sensor_input_bearing_2"] = report(fit(Xs[tr], y[tr]).predict(Xs[va]))
    res["sibling_bearing_2_same_features_for_reference"] = {k: v for k, v in regression_metrics(h[SIB].to_numpy(float)[va], fit(X[tr], h[SIB].to_numpy(float)[tr]).predict(X[va])).items() if k in ("mae", "rmse", "r2")}
    out["validation_models"] = res
    out["validation_hot_share"] = float(hot_v.mean())
    e = yv - base.predict(X[va])
    out["baseline_residuals"] = {"skew": float(pd.Series(e).skew()), "excess_kurtosis": float(pd.Series(e).kurt()),
                                 "share_of_squared_error_from_hot_rows": float((e[hot_v] ** 2).sum() / (e ** 2).sum()),
                                 "share_of_absolute_error_from_hot_rows": float(np.abs(e[hot_v]).sum() / np.abs(e).sum())}
    gain = base.get_booster().get_score(importance_type="gain")
    tot = sum(gain.values())
    out["feature_importance_gain_share_top"] = [[NBM_FEATURES[int(k[1:])] if k.startswith("f") and k[1:].isdigit() else k, round(v / tot, 4)] for k, v in sorted(gain.items(), key=lambda kv: -kv[1])[:8]]
    dump(out, ARTIFACTS / "normal_behavior" / "farm_B" / "gen_bearing_1_investigation.json")
    d = out["distribution"]
    print(f"gen_bearing_1: share >{HOT:.0f} C = {d['share_above_hot']:.3%} (sibling {d['sibling_share_above_hot']:.3%}), max {d['max']:.1f} C")
    for k, v in res.items():
        print(f"  {k:48s} MAE {v['mae']:.2f} R2 {v['r2']:.2f}" + (f" | excl. hot rows MAE {v['mae_excluding_hot_rows']:.2f} R2 {v['r2_excluding_hot_rows']:.2f}" if "mae_excluding_hot_rows" in v else ""))
    print("  squared error from hot rows:", round(out["baseline_residuals"]["share_of_squared_error_from_hot_rows"], 3), "| validation hot share", round(out["validation_hot_share"], 4))
    return 0


if __name__ == "__main__":
    sys.exit(main())
