"""Silver -> Gold: causal features for the normal-behaviour and anomaly models.

    python ml/features/build_features.py [--farms A B]

Every lag / rolling statistic uses the CURRENT and PAST rows only (right-aligned windows on a regular 10-minute
grid; gaps stay NaN and shrink the window instead of being interpolated). The per-turbine power and rotor-speed
curves used for the deviation features are fitted on fit-eligible (training-only, normal-status) rows.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ml.common import ARTIFACTS, FARMS, GOLD, INPUTS, NBM_FEATURES, SILVER, STEP_MIN, WINDOWS  # noqa: E402

WIND_BINS = np.arange(0.0, 30.5, 0.5)


def fit_curve(wind: pd.Series, y: pd.Series) -> list[float]:
    """Binned median of y over wind speed (0.5 m/s bins), gaps filled by interpolation, flat extrapolation."""
    ok = wind.notna() & y.notna()
    b = np.clip(np.round(wind[ok] / 0.5).astype(int), 0, len(WIND_BINS) - 1)
    med = y[ok].groupby(b).median()
    cnt = y[ok].groupby(b).size()
    med = med[cnt >= 20]
    full = pd.Series(np.nan, index=range(len(WIND_BINS)))
    full.loc[med.index] = med.values
    return full.interpolate(limit_direction="both").round(3).tolist()


def curve_value(curve: list[float], wind: pd.Series) -> np.ndarray:
    return np.interp(wind.to_numpy(dtype=float), WIND_BINS, np.asarray(curve, dtype=float))


def add_features(g: pd.DataFrame, power_curve: list[float], rpm_curve: list[float]) -> pd.DataFrame:
    """g: one asset on a regular 10-min grid (index = ts). Returns g + causal feature columns."""
    f = {}
    f["power_lag1"] = g["power"].shift(1)
    f["power_lag6"] = g["power"].shift(6)
    f["rotor_rpm_lag1"] = g["rotor_rpm"].shift(1)
    f["ambient_lag6"] = g["ambient"].shift(6)
    mp = lambda n: max(2, n // 2)  # noqa: E731  at least half of the window must be observed
    for w in ("1h", "6h", "24h", "72h"):
        f[f"power_mean_{w}"] = g["power"].rolling(WINDOWS[w], min_periods=mp(WINDOWS[w])).mean()
    for w in ("1h", "6h"):
        f[f"wind_mean_{w}"] = g["wind"].rolling(WINDOWS[w], min_periods=mp(WINDOWS[w])).mean()
        f[f"power_std_{w}"] = g["power"].rolling(WINDOWS[w], min_periods=mp(WINDOWS[w])).std()
    for w in ("1h", "6h", "24h"):
        f[f"rotor_rpm_mean_{w}"] = g["rotor_rpm"].rolling(WINDOWS[w], min_periods=mp(WINDOWS[w])).mean()
    for w in ("6h", "24h", "72h"):
        f[f"ambient_mean_{w}"] = g["ambient"].rolling(WINDOWS[w], min_periods=mp(WINDOWS[w])).mean()
    f["power_min_6h"] = g["power"].rolling(36, min_periods=18).min()
    f["power_max_6h"] = g["power"].rolling(36, min_periods=18).max()
    f["power_dev"] = g["power"] - curve_value(power_curve, g["wind"])
    f["rotor_rpm_dev"] = g["rotor_rpm"] - curve_value(rpm_curve, g["wind"])
    op = g["operating"].astype("float64").where(g["power"].notna())
    f["operating_frac_24h"] = op.rolling(144, min_periods=72).mean()
    out = g.assign(**{k: v.astype("float32") for k, v in f.items()})
    return out


def build(farm: str) -> dict:
    s = pd.read_parquet(SILVER / f"care_farm_{farm}.parquet")
    chans = list(FARMS[farm]["channels"])
    curves, parts = {}, []
    for asset, d_asset in s.groupby("asset_id"):
        fit = d_asset[d_asset["fit_eligible"] & (d_asset["status_type_id"] == 0)]
        pc = fit_curve(fit["wind"], fit["power"])
        rc = fit_curve(fit["wind"], fit["rotor_rpm"])
        rated = float(np.nanpercentile(fit["power"], 99.5))
        # NOTE: "power" keeps the unit of the source column. CARE Wind Farm A publishes NORMALISED power (0..1).
        curves[int(asset)] = {"wind_bins": WIND_BINS.tolist(), "power": pc, "rotor_rpm": rc, "rated_power_p99.5": round(rated, 4), "fit_rows": int(len(fit))}
    for series, d in s.groupby("series"):
        asset = int(d["asset_id"].iloc[0])
        pc, rc, rated = curves[asset]["power"], curves[asset]["rotor_rpm"], curves[asset]["rated_power_p99.5"]
        d = d.set_index("ts").sort_index()
        grid = pd.date_range(d.index.min(), d.index.max(), freq=f"{STEP_MIN}min")
        g = d.reindex(grid)
        g["present"] = g["asset_id"].notna()
        g["operating"] = g["operating"].fillna(False).astype(bool)
        g = add_features(g, pc, rc)
        g = g[g["present"]].drop(columns=["present"])
        g.index.name = "ts"
        g = g.reset_index()
        g["asset_id"] = g["asset_id"].astype("int32")
        for c in ("is_normal", "in_prediction", "in_train", "fit_eligible"):
            g[c] = g[c].astype(bool)
        parts.append(g)
        print(f"  [{farm}] series {series}: {len(g):,} rows, p99.5 power={rated:.3f}", flush=True)
    gold = pd.concat(parts, ignore_index=True)
    GOLD.mkdir(parents=True, exist_ok=True)
    gold.to_parquet(GOLD / f"care_farm_{farm}_features.parquet", index=False)
    pre = ARTIFACTS / "preprocessing"
    pre.mkdir(parents=True, exist_ok=True)
    (pre / f"curves_farm_{farm}.json").write_text(json.dumps(curves), encoding="utf-8")
    schema = {"farm": farm, "nbm_features": NBM_FEATURES, "inputs": INPUTS, "channels": chans, "step_minutes": STEP_MIN,
              "windows_rows": WINDOWS, "feature_nan_fraction": {c: float(gold[c].isna().mean()) for c in NBM_FEATURES}}
    (pre / f"feature_schema_farm_{farm}.json").write_text(json.dumps(schema, indent=1), encoding="utf-8")
    print(f"  [{farm}] gold rows={len(gold):,} features={len(NBM_FEATURES)}", flush=True)
    return schema


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--farms", nargs="*", default=["A", "B"], choices=list(FARMS))
    a = ap.parse_args()
    for farm in a.farms:
        build(farm)
    return 0


if __name__ == "__main__":
    sys.exit(main())
