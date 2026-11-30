"""Phase 2 — out-of-sample 5-95 % prediction-interval width per channel (XGBoost quantile regression).

    python ml/training/quantile_bands.py --farms A B

Used by ml/training/benchmark_alerts.py to test "quantile-based prediction intervals" as a residual scaling:
fit rows get grouped 3-fold out-of-fold widths (turbine x calendar-month groups); every other row (prediction
windows) gets the width of a model fitted on all fit rows. Light models on purpose (depth 5, 150 trees, 100k rows).
Output: data/processed/gold/care_farm_<X>_piw.parquet and a coverage report in the alert-design artifacts.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import xgboost as xgb
from sklearn.model_selection import GroupKFold

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ml.common import ARTIFACTS, FARMS, GOLD, NBM_FEATURES, SEED  # noqa: E402
from ml.training.lib import dump  # noqa: E402

CAP = 100_000


def _fit(X, y):
    m = xgb.XGBRegressor(n_estimators=150, max_depth=5, learning_rate=0.08, subsample=0.8, colsample_bytree=0.8, random_state=SEED, tree_method="hist",
                         n_jobs=int(__import__("os").environ.get("FOREWIND_N_JOBS", 4)), objective="reg:quantileerror", quantile_alpha=np.array([0.05, 0.95]))
    return m.fit(X, y, verbose=False)


def run(farm: str) -> dict:
    gold = pd.read_parquet(GOLD / f"care_farm_{farm}_features.parquet").sort_values(["series", "ts"]).reset_index(drop=True)
    X = gold[NBM_FEATURES].to_numpy(dtype=np.float32)
    fit_base = (gold["fit_eligible"] & gold["is_normal"]).to_numpy()
    groups = (gold["series"].astype(str) + "_" + gold["ts"].dt.strftime("%Y-%m")).to_numpy()
    out = gold[["series", "ts"]].copy()
    rep = {}
    for ci, ch in enumerate(FARMS[farm]["channels"]):
        rng = np.random.RandomState(SEED + ci)
        y = gold[ch].to_numpy(dtype=np.float32)
        idx = np.nonzero(fit_base & ~np.isnan(y))[0]
        w = np.full(len(gold), np.nan, dtype=np.float32)
        cover = []
        for trn, te in GroupKFold(n_splits=3).split(idx, groups=groups[idx]):
            ti = idx[trn]
            ti = ti if len(ti) <= CAP else rng.choice(ti, CAP, replace=False)
            q = _fit(X[ti], y[ti]).predict(X[idx[te]])
            w[idx[te]] = q[:, 1] - q[:, 0]
            cover.append(float(((y[idx[te]] >= q[:, 0]) & (y[idx[te]] <= q[:, 1])).mean()))
        fi = idx if len(idx) <= CAP else rng.choice(idx, CAP, replace=False)
        rest = np.isnan(w)
        q = _fit(X[fi], y[fi]).predict(X[rest])
        w[rest] = q[:, 1] - q[:, 0]
        out[f"piw_{ch}"] = np.clip(w, 0.0, None)
        rep[ch] = {"out_of_fold_coverage_of_nominal_90pct_band": float(np.mean(cover)), "median_width": float(np.nanmedian(w[idx])), "p90_width": float(np.nanquantile(w[idx], 0.9))}
        print(f"  [{farm}] {ch:22s} OOF coverage {rep[ch]['out_of_fold_coverage_of_nominal_90pct_band']:.3f} median width {rep[ch]['median_width']:.2f}", flush=True)
    out.to_parquet(GOLD / f"care_farm_{farm}_piw.parquet", index=False)
    dump(rep, ARTIFACTS / "anomaly_detector" / f"quantile_bands_farm_{farm}.json")
    return rep


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--farms", nargs="*", default=["A", "B"])
    for f in ap.parse_args().farms:
        run(f)
