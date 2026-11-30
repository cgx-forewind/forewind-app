"""Phase 2 — benchmark of normal-behaviour model families, per channel, on HEALTHY data only.

    python ml/training/benchmark_nbm.py --farms A B

No event window (validation or test) is touched here: every number is computed on fit-eligible, normal-status rows
(official CARE training parts minus every prediction window). Protocol per channel:
  * time-ordered split per turbine: first 85 % -> train (150k-row sample), last 15 % -> validation (forward in time);
  * candidates: baseline XGBoost (phase-1 hyper-parameters), tuned XGBoost configurations, XGBoost quantile
    regression (5 % / 50 % / 95 %; the median is the point candidate, the band is evaluated for coverage),
    LightGBM, CatBoost, operating-regime-specific XGBoost models (idle / partial load / high load);
  * the best challenger on validation MAE is confirmed with grouped 3-fold CV (turbine x calendar-month groups)
    against the baseline;
  * selection rule (fixed before running): replace the baseline only if the challenger improves validation MAE by
    >= 3 % AND grouped-CV MAE by >= 2 %. Otherwise the baseline family is kept.
Output: ml/artifacts/normal_behavior/farm_<X>/model_selection.json (+ residual diagnostics per channel).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import xgboost as xgb
from sklearn.model_selection import GroupKFold

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ml.common import ARTIFACTS, FARMS, GOLD, NBM_FEATURES, ROOT, SEED  # noqa: E402
from ml.training.lib import dump, regression_metrics  # noqa: E402

N_JOBS = int(__import__('os').environ.get('FOREWIND_N_JOBS', 6))
CAP = 150_000
MIN_VAL_GAIN, MIN_CV_GAIN = 0.03, 0.02
XGB_BASE = dict(learning_rate=0.05, subsample=0.8, colsample_bytree=0.8, random_state=SEED, tree_method="hist", n_jobs=N_JOBS, objective="reg:squarederror")
XGB_TUNED = {
    "xgb_tuned_reg": dict(max_depth=6, learning_rate=0.05, min_child_weight=20, subsample=0.7, colsample_bytree=0.7, reg_lambda=5.0),
    "xgb_tuned_deep": dict(max_depth=9, learning_rate=0.05, min_child_weight=50, subsample=0.7, colsample_bytree=0.6, reg_lambda=10.0, gamma=0.1),
    "xgb_tuned_huber": dict(max_depth=7, learning_rate=0.05, min_child_weight=20, subsample=0.8, colsample_bytree=0.8, objective="reg:pseudohubererror", huber_slope=5.0),
}
REGIMES = (("idle", -9.0, 0.05), ("partial", 0.05, 0.6), ("high", 0.6, 9.0))


def metrics(y, p) -> dict:
    m = regression_metrics(y, p)
    e = np.abs(np.asarray(p, float) - np.asarray(y, float))
    m.update(median_ae=float(np.median(e)), p95_ae=float(np.quantile(e, 0.95)))
    return m


class Fitted:
    """Uniform wrapper: .predict(X), .spec (how to refit with a fixed number of trees)."""

    def __init__(self, kind, model, spec):
        self.kind, self.model, self.spec = kind, model, spec

    def predict(self, X, load=None):
        if self.kind == "regime":
            out = np.full(len(X), np.nan, dtype=np.float64)
            for name, lo, hi in REGIMES:
                mk = (load >= lo) & (load < hi)
                if mk.any():
                    out[mk] = self.model[name].predict(X[mk])
            return out
        if self.kind == "xgb_quantile":
            return self.model.predict(X)[:, 1]
        return self.model.predict(X)


def fit_xgb(Xtr, ytr, Xva, yva, params, max_trees=1000, n_trees=None):
    p = {**XGB_BASE, **params}
    if p.get("objective") == "reg:pseudohubererror":
        p["base_score"] = float(np.median(ytr))  # the pseudo-Huber loss does not converge from the default 0.5
    if n_trees is None:
        m = xgb.XGBRegressor(**p, n_estimators=max_trees, early_stopping_rounds=50)
        m.fit(Xtr, ytr, eval_set=[(Xva, yva)], verbose=False)
        n_trees = int(m.best_iteration) + 1
    else:
        m = xgb.XGBRegressor(**p, n_estimators=n_trees)
        m.fit(Xtr, ytr, verbose=False)
    return Fitted("xgboost", m, {"kind": "xgboost", "params": {k: v for k, v in p.items() if k != "n_jobs"}, "n_estimators": n_trees})


def fit_xgb_quantile(Xtr, ytr, Xva, yva, n_trees=None):
    p = {**XGB_BASE, "max_depth": 6, "objective": "reg:quantileerror", "quantile_alpha": np.array([0.05, 0.5, 0.95])}
    if n_trees is None:
        m = xgb.XGBRegressor(**p, n_estimators=600, early_stopping_rounds=50)
        m.fit(Xtr, ytr, eval_set=[(Xva, yva)], verbose=False)
        n_trees = int(m.best_iteration) + 1
    else:
        m = xgb.XGBRegressor(**p, n_estimators=n_trees)
        m.fit(Xtr, ytr, verbose=False)
    return Fitted("xgb_quantile", m, {"kind": "xgb_quantile", "quantiles": [0.05, 0.5, 0.95], "max_depth": 6, "n_estimators": n_trees})


def fit_lgbm(Xtr, ytr, Xva, yva, n_trees=None):
    import lightgbm as lgb

    p = dict(objective="regression", learning_rate=0.05, num_leaves=63, min_child_samples=100, subsample=0.8, subsample_freq=1, colsample_bytree=0.8,
             reg_lambda=5.0, random_state=SEED, n_jobs=N_JOBS, verbose=-1)
    if n_trees is None:
        m = lgb.LGBMRegressor(**p, n_estimators=1500)
        m.fit(Xtr, ytr, eval_set=[(Xva, yva)], callbacks=[lgb.early_stopping(50, verbose=False)])
        n_trees = int(m.best_iteration_)
    else:
        m = lgb.LGBMRegressor(**p, n_estimators=n_trees)
        m.fit(Xtr, ytr)
    return Fitted("lightgbm", m, {"kind": "lightgbm", "params": {k: v for k, v in p.items() if k != "n_jobs"}, "n_estimators": n_trees})


def fit_cat(Xtr, ytr, Xva, yva, n_trees=None):
    from catboost import CatBoostRegressor

    p = dict(depth=7, learning_rate=0.12, loss_function="RMSE", random_seed=SEED, thread_count=N_JOBS, verbose=False, allow_writing_files=False)
    if n_trees is None:
        m = CatBoostRegressor(**p, iterations=600, early_stopping_rounds=40)
        m.fit(Xtr, ytr, eval_set=(Xva, yva))
        n_trees = int(m.get_best_iteration() or 0) + 1
    else:
        m = CatBoostRegressor(**p, iterations=n_trees)
        m.fit(Xtr, ytr)
    return Fitted("catboost", m, {"kind": "catboost", "params": {k: v for k, v in p.items() if k not in ("thread_count", "verbose", "allow_writing_files")}, "n_estimators": n_trees})


def fit_regime(Xtr, ytr, ltr, Xva, yva, lva, base_depth, n_trees=None):
    models, trees = {}, {}
    for name, lo, hi in REGIMES:
        a = (ltr >= lo) & (ltr < hi)
        if n_trees is None:  # search mode: needs enough rows per regime in both splits
            b = (lva >= lo) & (lva < hi)
            if a.sum() < 2000 or b.sum() < 200:
                return None
            f = fit_xgb(Xtr[a], ytr[a], Xva[b], yva[b], {"max_depth": base_depth}, max_trees=800)
        else:
            f = fit_xgb(Xtr[a], ytr[a], None, None, {"max_depth": base_depth}, n_trees=n_trees[name])
        models[name], trees[name] = f.model, f.spec["n_estimators"]
    return Fitted("regime", models, {"kind": "regime", "regimes": [list(r) for r in REGIMES], "max_depth": base_depth, "n_estimators": trees})


def refit(spec, Xtr, ytr, ltr):
    k = spec["kind"]
    if k == "xgboost":
        return fit_xgb(Xtr, ytr, None, None, {kk: v for kk, v in spec["params"].items() if kk in ("max_depth", "learning_rate", "min_child_weight", "subsample", "colsample_bytree", "reg_lambda", "gamma", "objective", "huber_slope")}, n_trees=spec["n_estimators"])
    if k == "xgb_quantile":
        return fit_xgb_quantile(Xtr, ytr, None, None, n_trees=spec["n_estimators"])
    if k == "lightgbm":
        return fit_lgbm(Xtr, ytr, None, None, n_trees=spec["n_estimators"])
    if k == "catboost":
        return fit_cat(Xtr, ytr, None, None, n_trees=spec["n_estimators"])
    return fit_regime(Xtr, ytr, ltr, None, None, None, spec["max_depth"], n_trees=spec["n_estimators"])


def benchmark_farm(farm: str, baseline_dir: Path, checkpoint: Path | None = None) -> dict:
    t0 = time.time()
    cfg = FARMS[farm]
    gold = pd.read_parquet(GOLD / f"care_farm_{farm}_features.parquet").sort_values(["series", "ts"]).reset_index(drop=True)
    curves = json.loads((ARTIFACTS / "preprocessing" / f"curves_farm_{farm}.json").read_text())
    rated = gold["asset_id"].map(lambda a: curves[str(a)]["rated_power_p99.5"]).to_numpy(dtype=np.float64)
    load_all = np.nan_to_num((gold["power"].to_numpy(dtype=np.float64) / rated), nan=0.0)
    base_metrics = json.loads((baseline_dir / f"normal_behavior/farm_{farm}/metrics.json").read_text())
    X_all = gold[NBM_FEATURES].to_numpy(dtype=np.float32)
    fit_base = (gold["fit_eligible"] & gold["is_normal"]).to_numpy()
    is_val = np.zeros(len(gold), bool)
    for _, d in gold[fit_base].groupby("series"):
        is_val[d.index[d["ts"] > d["ts"].quantile(0.85)]] = True
    month_group = (gold["series"].astype(str) + "_" + gold["ts"].dt.strftime("%Y-%m")).to_numpy()
    out = {"farm": farm, "protocol": __doc__.split("Protocol per channel:")[1].split("Output:")[0].strip(), "selection_rule": {"min_validation_mae_gain": MIN_VAL_GAIN, "min_grouped_cv_mae_gain": MIN_CV_GAIN},
           "channels": {}}
    if checkpoint and checkpoint.exists():  # resume: channels finished by an interrupted run are kept
        out["channels"] = json.loads(checkpoint.read_text(encoding="utf-8"))["channels"]
    for ci, ch in enumerate(cfg["channels"]):
        if ch in out["channels"]:
            continue
        rng = np.random.RandomState(SEED + ci)  # per-channel stream, so a resumed run samples identically
        tc = time.time()
        y_all = gold[ch].to_numpy(dtype=np.float32)
        ok = fit_base & ~np.isnan(y_all)
        tr_idx, va_idx = np.nonzero(ok & ~is_val)[0], np.nonzero(ok & is_val)[0]
        tr = tr_idx if len(tr_idx) <= CAP else np.sort(rng.choice(tr_idx, CAP, replace=False))
        Xtr, ytr, ltr, Xva, yva, lva = X_all[tr], y_all[tr], load_all[tr], X_all[va_idx], y_all[va_idx], load_all[va_idx]
        base_depth = int(base_metrics["channels"][ch]["hyperparameters"]["max_depth"])
        base_trees = int(base_metrics["channels"][ch]["hyperparameters"]["n_estimators"])
        cands: dict[str, Fitted] = {}
        cands["xgb_baseline"] = fit_xgb(Xtr, ytr, None, None, {"max_depth": base_depth}, n_trees=base_trees)
        for name, p in XGB_TUNED.items():
            cands[name] = fit_xgb(Xtr, ytr, Xva, yva, p)
        cands["xgb_quantile_median"] = fit_xgb_quantile(Xtr, ytr, Xva, yva)
        cands["lightgbm"] = fit_lgbm(Xtr, ytr, Xva, yva)
        cands["catboost"] = fit_cat(Xtr, ytr, Xva, yva)
        rg = fit_regime(Xtr, ytr, ltr, Xva, yva, lva, base_depth)
        if rg is not None:
            cands["regime_xgb"] = rg
        res = {"n_train": int(len(tr_idx)), "n_train_used": int(len(tr)), "n_validation": int(len(va_idx)), "candidates": {}}
        preds = {}
        for name, f in cands.items():
            preds[name] = f.predict(Xva, lva)
            res["candidates"][name] = {"validation": metrics(yva, preds[name]), "spec": f.spec}
        # quantile band quality on validation (forward in time)
        q = cands["xgb_quantile_median"].model.predict(Xva)
        res["quantile_band_5_95_validation"] = {"nominal_coverage": 0.90, "empirical_coverage": float(((yva >= q[:, 0]) & (yva <= q[:, 2])).mean()),
                                                "mean_width": float((q[:, 2] - q[:, 0]).mean()), "below_5pct": float((yva < q[:, 0]).mean()), "above_95pct": float((yva > q[:, 2]).mean())}
        # residual diagnostics of the baseline
        e = yva - preds["xgb_baseline"]
        v = gold.iloc[va_idx]
        diag = {"mae": float(np.abs(e).mean()), "median_ae": float(np.median(np.abs(e))), "p95_ae": float(np.quantile(np.abs(e), 0.95)), "p99_ae": float(np.quantile(np.abs(e), 0.99)),
                "bias": float(e.mean()), "skew": float(pd.Series(e).skew()), "excess_kurtosis": float(pd.Series(e).kurt()),
                "share_abs_residual_gt_10": float((np.abs(e) > 10).mean()), "target_std": float(np.std(yva)),
                "by_regime_mae": {n: (float(np.abs(e[(lva >= lo) & (lva < hi)]).mean()) if ((lva >= lo) & (lva < hi)).any() else None) for n, lo, hi in REGIMES},
                "by_turbine_mae": {str(a): float(np.abs(e[(v["asset_id"] == a).to_numpy()]).mean()) for a in sorted(v["asset_id"].unique())},
                "target_missing_share_fit_rows": float(np.isnan(y_all[fit_base]).mean()),
                "feature_missing_share_max": float(np.isnan(X_all[tr]).mean(axis=0).max())}
        res["baseline_residual_diagnostics_validation"] = diag
        # challenger = best non-baseline by validation MAE, confirmed by grouped CV
        ranked = sorted((n for n in cands if n != "xgb_baseline"), key=lambda n: res["candidates"][n]["validation"]["mae"])
        challenger = ranked[0]
        b_mae, c_mae = res["candidates"]["xgb_baseline"]["validation"]["mae"], res["candidates"][challenger]["validation"]["mae"]
        val_gain = (b_mae - c_mae) / b_mae
        decision = {"challenger": challenger, "validation_mae_baseline": b_mae, "validation_mae_challenger": c_mae, "validation_gain": float(val_gain)}
        selected = "xgb_baseline"
        if val_gain >= MIN_VAL_GAIN:
            all_idx = np.nonzero(ok)[0]
            cv = {"xgb_baseline": [], challenger: []}
            for trn, te in GroupKFold(n_splits=3).split(all_idx, groups=month_group[all_idx]):
                ti = all_idx[trn]
                ti = ti if len(ti) <= CAP else np.sort(rng.choice(ti, CAP, replace=False))
                tei = all_idx[te]
                for name in cv:
                    f = refit(cands[name].spec, X_all[ti], y_all[ti], load_all[ti])
                    cv[name].append(float(np.abs(f.predict(X_all[tei], load_all[tei]) - y_all[tei]).mean()))
            cb, cc = float(np.mean(cv["xgb_baseline"])), float(np.mean(cv[challenger]))
            decision.update(grouped_cv_mae_baseline=cb, grouped_cv_mae_challenger=cc, grouped_cv_gain=float((cb - cc) / cb), grouped_cv_folds=cv)
            if (cb - cc) / cb >= MIN_CV_GAIN:
                selected = challenger
        decision["selected"] = selected
        decision["reason"] = ("challenger meets both improvement thresholds" if selected != "xgb_baseline" else
                              ("validation gain below 3 % - baseline kept" if val_gain < MIN_VAL_GAIN else "grouped-CV gain below 2 % - baseline kept"))
        res["decision"] = decision
        res["selected_spec"] = cands[selected].spec
        res["seconds"] = round(time.time() - tc, 1)
        out["channels"][ch] = res
        if checkpoint:
            dump(out, checkpoint)
        line = " ".join(f"{n.replace('xgb_', '')}={r['validation']['mae']:.3f}" for n, r in res["candidates"].items())
        print(f"  [{farm}] {ch:22s} {line} -> {selected} (val gain {val_gain:+.1%}{', cv gain %+.1f%%' % (100 * decision['grouped_cv_gain']) if 'grouped_cv_gain' in decision else ''})", flush=True)
    out["seconds"] = round(time.time() - t0, 1)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--farms", nargs="*", default=["A", "B"])
    ap.add_argument("--baseline", default=str(ROOT / "ml" / "baselines" / "rotoriq-20261128-3054db734d"))
    ap.add_argument("--out", default=None, help="output directory root (default: ARTIFACTS)")
    a = ap.parse_args()
    warnings.filterwarnings("ignore")
    for farm in a.farms:
        target = Path(a.out or ARTIFACTS) / "normal_behavior" / f"farm_{farm}" / "model_selection.json"
        r = benchmark_farm(farm, Path(a.baseline), checkpoint=target.with_suffix(".partial.json"))
        dump(r, target)
        target.with_suffix(".partial.json").unlink(missing_ok=True)
        print(f"  [{farm}] benchmark done in {r['seconds']} s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
