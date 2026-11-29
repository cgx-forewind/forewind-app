"""Train the normal-behaviour models (XGBoost regressors) — expected healthy value of every monitored channel
(bearing temperatures first) given the operating conditions.

    python ml/training/train_normal_behavior.py --farms A B [--quick]

Data used for fitting: Gold rows that are (a) in an official CARE training part, (b) NOT inside any prediction
window of the same turbine, (c) in a normal operating status. Protocol:
  1. time-ordered split of the fit rows per turbine: first 85 % -> train, last 15 % -> NBM validation
     (hyper-parameter choice, early stopping, comparison with baselines);
  2. leave-one-turbine-out CV -> generalisation to unseen turbines;
  3. grouped 5-fold (turbine x calendar month) out-of-fold predictions -> out-of-sample residuals used for the
     per-turbine residual statistics and for training the downstream anomaly detector;
  4. final model on all fit rows (number of trees fixed by step 1);
  5. held-out test: normal-status rows of the prediction windows of TEST-partition *normal* events.
Outputs: ml/artifacts/normal_behavior/farm_<X>/ and data/processed/gold/care_farm_<X>_scored.parquet.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import xgboost as xgb
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LinearRegression
from sklearn.model_selection import GroupKFold
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ml.common import ARTIFACTS, FARMS, GOLD, NBM_FEATURES, SEED  # noqa: E402
from ml.inference.engine import FarmModels  # noqa: E402
from ml.training.lib import dump, event_partitions, regression_metrics  # noqa: E402

BASE_PARAMS = dict(n_estimators=300, max_depth=5, learning_rate=0.05, subsample=0.8, colsample_bytree=0.8,
                   random_state=SEED, tree_method="hist", n_jobs=8, objective="reg:squarederror")


def _fit(X, y, params, eval_set=None, early=None):
    p = dict(params)
    if early:
        p["early_stopping_rounds"] = early
    m = xgb.XGBRegressor(**p)
    m.fit(X, y, eval_set=eval_set, verbose=False)
    return m


def _sample(idx: np.ndarray, cap: int, rng) -> np.ndarray:
    return idx if len(idx) <= cap else np.sort(rng.choice(idx, cap, replace=False))


def train_farm(farm: str, quick: bool = False) -> dict:
    t0 = time.time()
    cfg = FARMS[farm]
    chans = list(cfg["channels"])
    gold = pd.read_parquet(GOLD / f"care_farm_{farm}_features.parquet").sort_values(["series", "ts"]).reset_index(drop=True)
    parts = event_partitions(farm)
    rng = np.random.RandomState(SEED)
    cap = 60_000 if quick else 150_000
    max_trees = 150 if quick else 400
    X_all = gold[NBM_FEATURES].to_numpy(dtype=np.float32)
    fit_base = (gold["fit_eligible"] & gold["is_normal"]).to_numpy()
    # time-ordered 85/15 split per turbine
    is_val = np.zeros(len(gold), bool)
    for _, d in gold[fit_base].groupby("series"):
        cut = d["ts"].quantile(0.85)
        is_val[d.index[d["ts"] > cut]] = True
    month_group = (gold["series"].astype(str) + "_" + gold["ts"].dt.strftime("%Y-%m")).to_numpy()
    assets = sorted(gold["asset_id"].unique().tolist())
    # held-out healthy test rows: prediction windows of TEST-partition normal events
    test_mask = np.zeros(len(gold), bool)
    for e in parts[(parts.partition == "test") & (parts.label == "normal")].itertuples():
        test_mask |= ((gold["series"] == e.series) & gold["ts"].between(e.pred_start, e.pred_end) & gold["is_normal"]).to_numpy()

    out_dir = ARTIFACTS / "normal_behavior" / f"farm_{farm}"
    out_dir.mkdir(parents=True, exist_ok=True)
    metrics = {"farm": farm, "quick_mode": quick, "features": NBM_FEATURES, "channels": {}, "fit_rows": int(fit_base.sum()),
               "partitioning": "fit rows = official CARE train parts minus every prediction window; 85/15 time split per turbine; "
                               "LOTO CV; grouped 5-fold OOF by turbine-month; test = prediction windows of test-partition normal events"}
    boosters, stats = {}, {"assets": {str(a): {} for a in assets}, "pooled": {}}
    oof_cols, pred_cols = {}, {}
    rated = {a: cfg_curve["rated_power_p99.5"] for a, cfg_curve in __import__("json").loads((ARTIFACTS / "preprocessing" / f"curves_farm_{farm}.json").read_text()).items()}
    for ch in chans:
        y_all = gold[ch].to_numpy(dtype=np.float32)
        ok = fit_base & ~np.isnan(y_all)
        tr_idx, va_idx = np.nonzero(ok & ~is_val)[0], np.nonzero(ok & is_val)[0]
        tr_s = _sample(tr_idx, cap, rng)
        # --- 1. hyper-parameter choice on the time-ordered validation split
        best = None
        for depth in ((5,) if quick else (5, 7)):
            params = {**BASE_PARAMS, "max_depth": depth, "n_estimators": max_trees}
            m = _fit(X_all[tr_s], y_all[tr_s], params, eval_set=[(X_all[va_idx], y_all[va_idx])], early=40)
            mae = float(np.abs(m.predict(X_all[va_idx]) - y_all[va_idx]).mean())
            if best is None or mae < best[0]:
                best = (mae, depth, int(m.best_iteration) + 1, m)
        _, depth, n_trees, m_val = best
        params = {**BASE_PARAMS, "max_depth": depth, "n_estimators": n_trees}
        val_pred = m_val.predict(X_all[va_idx])
        res = {"hyperparameters": params, "n_train": int(len(tr_idx)), "n_train_used": int(len(tr_s)), "n_validation": int(len(va_idx)),
               "validation": {"xgboost": regression_metrics(y_all[va_idx], val_pred)}}
        # baselines on the same split
        lin = make_pipeline(SimpleImputer(strategy="median"), StandardScaler(), LinearRegression())
        lin.fit(X_all[tr_s], y_all[tr_s])
        res["validation"]["linear_regression"] = regression_metrics(y_all[va_idx], lin.predict(X_all[va_idx]))
        roll = gold.groupby("series")[ch].transform(lambda s: s.shift(1).rolling(1008, min_periods=144).mean()).to_numpy()
        res["validation"]["rolling_7d_mean_baseline"] = regression_metrics(y_all[va_idx], roll[va_idx])
        # residual stability across operating conditions (validation rows)
        v = gold.iloc[va_idx]
        err = val_pred - y_all[va_idx]
        load = (v["power"] / v["asset_id"].map(lambda a: rated[str(a)])).clip(-0.1, 1.2).to_numpy()
        stab = {}
        for name, lo, hi in (("idle_<5%", -1, 0.05), ("low_5-40%", 0.05, 0.4), ("mid_40-80%", 0.4, 0.8), ("high_>80%", 0.8, 9)):
            mk = (load >= lo) & (load < hi)
            stab[name] = {"n": int(mk.sum()), "mae": float(np.abs(err[mk]).mean()) if mk.any() else None, "bias": float(err[mk].mean()) if mk.any() else None}
        amb = v["ambient"].to_numpy()
        q1, q2 = np.nanquantile(amb, [1 / 3, 2 / 3])
        for name, mk in (("ambient_cold", amb < q1), ("ambient_mild", (amb >= q1) & (amb < q2)), ("ambient_warm", amb >= q2)):
            stab[name] = {"n": int(mk.sum()), "mae": float(np.abs(err[mk]).mean()) if mk.any() else None, "bias": float(err[mk].mean()) if mk.any() else None}
        res["residual_stability_validation"] = stab
        # --- 2. leave-one-turbine-out
        all_idx = np.nonzero(ok)[0]
        a_of = gold["asset_id"].to_numpy()
        loto = {}
        for a in assets:
            te = all_idx[a_of[all_idx] == a]
            trn = _sample(all_idx[a_of[all_idx] != a], cap, rng)
            if len(te) == 0 or len(trn) == 0:
                continue
            mm = _fit(X_all[trn], y_all[trn], params)
            pr = mm.predict(X_all[te])
            r = regression_metrics(y_all[te], pr)
            r["mae_after_offset_correction"] = float(np.abs((pr - y_all[te]) - np.median(pr - y_all[te])).mean())
            loto[str(a)] = r
        res["leave_one_turbine_out"] = loto
        res["leave_one_turbine_out_mean_mae"] = float(np.mean([r["mae"] for r in loto.values()])) if loto else None
        # --- 3. out-of-fold predictions (turbine x month groups)
        oof = np.full(len(gold), np.nan, dtype=np.float32)
        n_groups = len(np.unique(month_group[all_idx]))
        for trn, te in GroupKFold(n_splits=min(5, n_groups)).split(all_idx, groups=month_group[all_idx]):
            trn_i = _sample(all_idx[trn], cap, rng)
            mm = _fit(X_all[trn_i], y_all[trn_i], params)
            oof[all_idx[te]] = mm.predict(X_all[all_idx[te]])
        res["out_of_fold"] = regression_metrics(y_all[all_idx], oof[all_idx])
        # --- 4. final model on all fit rows
        fin_idx = all_idx if not quick else _sample(all_idx, cap, rng)
        final = _fit(X_all[fin_idx], y_all[fin_idx], params)
        booster = final.get_booster()
        booster.feature_names = NBM_FEATURES
        booster.save_model(str(out_dir / f"{ch}.json"))
        boosters[ch] = booster
        pred = final.predict(X_all)
        # out-of-sample predictions everywhere: OOF on fit rows, final model elsewhere (prediction windows were never fitted)
        pred_oos = np.where(np.isnan(oof), pred, oof)
        r_oof = (y_all - oof)[all_idx]
        a_idx = a_of[all_idx]
        for a in assets:
            ra = r_oof[a_idx == a]
            ra = ra[~np.isnan(ra)]
            if len(ra) >= 500:
                med = float(np.median(ra))
                stats["assets"][str(a)][ch] = {"bias": med, "sigma": float(1.4826 * np.median(np.abs(ra - med))), "n": int(len(ra))}
        rr = r_oof[~np.isnan(r_oof)]
        med = float(np.median(rr))
        stats["pooled"][ch] = {"bias": med, "sigma": float(1.4826 * np.median(np.abs(rr - med))), "n": int(len(rr))}
        # --- 5. held-out test rows
        tm = test_mask & ~np.isnan(y_all)
        res["test_heldout_normal_events"] = regression_metrics(y_all[tm], pred[tm])
        res["n_test"] = int(tm.sum())
        gain = final.get_booster().get_score(importance_type="gain")
        res["feature_importance_gain_top"] = sorted(gain.items(), key=lambda kv: -kv[1])[:8]
        metrics["channels"][ch] = res
        pred_cols[ch] = pred_oos
        v_ = res["validation"]
        print(f"  [{farm}] {ch:22s} depth={depth} trees={n_trees:>3}  val MAE xgb={v_['xgboost']['mae']:.3f} lin={v_['linear_regression']['mae']:.3f} "
              f"roll={v_['rolling_7d_mean_baseline']['mae']:.3f} | LOTO={res['leave_one_turbine_out_mean_mae']:.3f} | test={res['test_heldout_normal_events']['mae']}", flush=True)

    dump(stats, out_dir / "residual_stats.json")
    dump({"farm": farm, "channels": chans, "channel_meta": cfg["channels"], "features": NBM_FEATURES, "algorithm": "xgboost.XGBRegressor (native JSON)",
          "seed": SEED, "quick_mode": quick, "site": cfg["site"], "status_mask": cfg["status_mask"]}, out_dir / "config.json")
    metrics["training_seconds"] = round(time.time() - t0, 1)
    dump(metrics, out_dir / "metrics.json")
    # --- scored Gold (out-of-sample expectations) for the downstream detector
    fm = FarmModels(farm=farm, channels=chans, channel_meta=cfg["channels"], features=NBM_FEATURES, boosters=boosters, resid_stats=stats, curves={}, use_status_mask=cfg["status_mask"])
    pred_df = pd.DataFrame({f"pred_{ch}": pred_cols[ch] for ch in chans}, index=gold.index)
    scored = fm.add_residuals(gold, pred_df)
    scored = fm.add_detector_features(scored)
    # healthy scale of the persistent residual per turbine/channel (out-of-fold rows only), then recompute the score
    hm = scored["fit_eligible"] & scored["is_normal"]
    for ch in chans:
        col = scored.loc[hm, f"zm24_{ch}"].abs()
        stats["pooled"][ch]["zm24_q99"] = float(col.quantile(0.99))
        for a, v in col.groupby(scored.loc[hm, "asset_id"]):
            if str(a) in stats["assets"] and ch in stats["assets"][str(a)] and v.notna().sum() >= 500:
                stats["assets"][str(a)][ch]["zm24_q99"] = float(v.quantile(0.99))
    dump(stats, out_dir / "residual_stats.json")
    scored = fm.add_detector_features(scored.drop(columns=[c for c in scored.columns if c.startswith(("zm6_", "zm24_", "s_"))]))
    keep = ["farm", "series", "asset_id", "ts", "status_type_id", "is_normal", "operating", "in_prediction", "in_train", "fit_eligible", "wind", "gust", "power",
            "rotor_rpm", "gen_rpm", "ambient", *chans, *[c for c in scored.columns if c.startswith(("pred_", "resid_", "z_", "zm6_", "zm24_", "s_"))]]
    scored[keep].to_parquet(GOLD / f"care_farm_{farm}_scored.parquet", index=False)
    print(f"  [{farm}] normal-behaviour models done in {metrics['training_seconds']} s", flush=True)
    return metrics


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--farms", nargs="*", default=["A", "B"], choices=list(FARMS))
    ap.add_argument("--quick", action="store_true", help="bounded quick mode: 60k-row samples, <=150 trees (NOT full validation)")
    a = ap.parse_args()
    for farm in a.farms:
        train_farm(farm, a.quick)
    return 0


if __name__ == "__main__":
    sys.exit(main())
