"""External case study: Siemens 2 MW turbine with a documented gearbox-bearing failure (2012-11-09 13:00).

    python ml/training/external_validation.py

This dataset is NEVER used for training. A reduced normal-behaviour model is trained on CARE Wind Farm A only
(target: gearbox high-speed-shaft bearing temperature; inputs restricted to what the Siemens file also provides:
wind speed and active power, plus their causal rolling statistics — no ambient temperature exists in the Siemens
file). The model is then transferred zero-shot. Because it is a different turbine type and site, the first
72 h of the Siemens series are used ONLY to estimate the residual offset and scatter (commissioning calibration);
detection is evaluated on the remaining pre-failure period. Results are reported whatever they are.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import xgboost as xgb

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ml.common import ARTIFACTS, GOLD, SEED, SILVER  # noqa: E402
from ml.inference.engine import cusum_two_sided  # noqa: E402
from ml.training.lib import dump, regression_metrics  # noqa: E402

FEATS = ["wind", "power", "power_lag1", "power_lag6", "power_mean_1h", "power_mean_6h", "power_mean_24h", "wind_mean_1h", "wind_mean_6h", "power_std_1h", "power_std_6h"]
CAL_ROWS = 432  # 72 h


def siemens_features(s: pd.DataFrame, scale: float) -> pd.DataFrame:
    g = s.set_index("ts").asfreq("10min")
    p = g["power"] * scale
    f = pd.DataFrame({"wind": g["wind"], "power": p, "power_lag1": p.shift(1), "power_lag6": p.shift(6)}, index=g.index)
    for w, n in (("1h", 6), ("6h", 36), ("24h", 144)):
        f[f"power_mean_{w}"] = p.rolling(n, min_periods=max(2, n // 2)).mean()
    for w, n in (("1h", 6), ("6h", 36)):
        f[f"wind_mean_{w}"] = g["wind"].rolling(n, min_periods=max(2, n // 2)).mean()
        f[f"power_std_{w}"] = p.rolling(n, min_periods=max(2, n // 2)).std()
    f["y"] = g["gearbox_bearing"]
    f["operating"] = g["operating"].fillna(False).astype(bool)
    return f.reset_index(names="ts")


def main() -> int:
    if not (SILVER / "siemens.parquet").exists() or not (GOLD / "care_farm_A_features.parquet").exists():
        print("  external validation skipped (inputs missing)")
        return 0
    gold = pd.read_parquet(GOLD / "care_farm_A_features.parquet")
    fit = gold[gold.fit_eligible & gold.is_normal & gold.gearbox_bearing_hss.notna()]
    fit = fit.sample(min(len(fit), 300_000), random_state=SEED)
    m = xgb.XGBRegressor(n_estimators=300, max_depth=5, learning_rate=0.05, subsample=0.8, colsample_bytree=0.8, random_state=SEED, tree_method="hist", n_jobs=8)
    m.fit(fit[FEATS].to_numpy(np.float32), fit["gearbox_bearing_hss"].to_numpy(np.float32))
    rated_a = float(np.nanpercentile(fit["power"], 99.5))
    s = pd.read_parquet(SILVER / "siemens.parquet")
    failure = pd.Timestamp(s["failure_ts"].iloc[0])
    rated_s = float(np.nanpercentile(s["power"], 99.5))
    f = siemens_features(s, rated_a / rated_s)  # power rescaled to the Farm A rating (documented assumption)
    f["pred"] = m.predict(f[FEATS].to_numpy(np.float32))
    f["resid_raw"] = f["y"] - f["pred"]
    cal = f.iloc[:CAL_ROWS]
    cal = cal[cal.operating]
    bias = float(cal["resid_raw"].median())
    sigma = float(1.4826 * (cal["resid_raw"] - bias).abs().median())
    f["z"] = ((f["resid_raw"] - bias) / max(sigma, 1e-6)).where(f["operating"])
    f["zm24"] = f["z"].rolling(144, min_periods=36).mean()
    f["cusum"] = cusum_two_sided(f["z"].to_numpy(float))
    pre = f[(f.ts < failure) & (f.index >= CAL_ROWS)]
    post = f[f.ts > failure + pd.Timedelta(days=2)]

    def first_cross(col, thr):
        hit = pre[pre[col].abs() >= thr] if col == "zm24" else pre[pre[col] >= thr]
        return None if hit.empty else hit["ts"].iloc[0]

    out = {
        "dataset": "Siemens 2 MW SCADA (Mendeley Data 10.17632/3sys4562ny.2) — external, never used in training",
        "documented_failure": str(failure), "component": "gearbox bearing",
        "transfer_model": {"trained_on": "CARE Wind Farm A, gearbox HSS bearing temperature", "features": FEATS, "n_train": int(len(fit)),
                           "power_rescale_factor": rated_a / rated_s, "rated_kw_farm_a_p99.5": rated_a, "rated_kw_siemens_p99.5": rated_s},
        "zero_shot_error_first_72h_operating": regression_metrics(cal["y"], cal["pred"]),
        "calibration": {"rows": int(len(cal)), "offset_c": bias, "robust_sigma_c": sigma, "note": "offset/scatter estimated on the first 72 h only"},
        "evaluation_period_pre_failure": [str(pre.ts.min()), str(pre.ts.max())], "n_pre_failure_rows": int(len(pre)),
        "max_abs_24h_mean_z_pre_failure": float(pre["zm24"].abs().max()) if pre["zm24"].notna().any() else None,
        "max_cusum_pre_failure": float(pre["cusum"].max()),
        "detections": {},
        "post_repair_period": {"rows": int(len(post)), "max_abs_24h_mean_z": float(post["zm24"].abs().max()) if len(post) and post["zm24"].notna().any() else None},
        "limitations": [
            "single turbine, single failure: this is a case study, not a statistical validation",
            "only ~5.5 days of pre-failure data remain after the 72 h calibration window, and the calibration window itself may already contain degradation",
            "different turbine type/site than the training farm; no ambient temperature channel",
        ],
    }
    for name, col, thr in (("24h_mean_abs_z>=2", "zm24", 2.0), ("24h_mean_abs_z>=3", "zm24", 3.0), ("cusum>=50", "cusum", 50.0), ("cusum>=100", "cusum", 100.0)):
        t = first_cross(col, thr)
        out["detections"][name] = {"detected_before_failure": t is not None, "first_crossing": None if t is None else str(t),
                                   "lead_time_hours": None if t is None else float((failure - t).total_seconds() / 3600)}
    dump(out, ARTIFACTS / "external_validation" / "siemens.json")
    f[["ts", "wind", "power", "y", "pred", "resid_raw", "z", "zm24", "cusum", "operating"]].to_parquet(GOLD / "siemens_scored.parquet", index=False)
    print(f"  siemens: zero-shot MAE(first 72h)={out['zero_shot_error_first_72h_operating']['mae']:.2f} °C, offset={bias:.2f}, sigma={sigma:.2f}, "
          f"max|zm24| pre-failure={out['max_abs_24h_mean_z_pre_failure']}, detections={ {k: v['lead_time_hours'] for k, v in out['detections'].items()} }", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
