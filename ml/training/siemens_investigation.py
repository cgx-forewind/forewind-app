"""Why was the Siemens gearbox-bearing failure (2012-11-09 13:00) not detected? Root-cause investigation.

    python ml/training/siemens_investigation.py

Reads (never writes) the raw Siemens file, the CARE Farm A gold features and the scored output of
`external_validation.py` (`data/processed/gold/siemens_scored.parquet`, i.e. the predictions of the transferred
Farm A model) and writes `ml/artifacts/external_validation/siemens_investigation.json`.

IMPORTANT framing of section `separately_calibrated_model`: a model fitted / calibrated on the Siemens rows AFTER
the documented failure and applied backwards to the days BEFORE it is a retrospective, non-causal analysis of a
single event. It is NOT an independent validation and could not have been run in real time. The failure period
itself (pre-failure days, the stop, and the 48 h after it) is never used for fitting or calibration. The dataset
description does not state that a repair took place, so "post-restart reference period" is an assumption, not a
documented healthy period.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import xgboost as xgb
from scipy import stats
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ml.common import ARTIFACTS, GOLD, RAW, SEED, SILVER  # noqa: E402

FAILURE = pd.Timestamp("2012-11-09 13:00")
FEATS = ["wind", "power", "power_lag1", "power_lag6", "power_mean_1h", "power_mean_6h", "power_mean_24h", "wind_mean_1h", "wind_mean_6h", "power_std_1h", "power_std_6h"]
RPM_FEATS = ["gen_rpm", "gen_rpm_mean_1h", "gen_rpm_mean_6h"]
CAL_ROWS = 432  # 72 h, as in external_validation.py
REF_DELAY = pd.Timedelta(days=2)  # reference period starts 48 h after the documented failure (same as `post` in external_validation.py)
KW_BINS = [0, 100, 200, 300, 400, 600, 800, 1000, 1300, 1700, 2600]
QS = [0.01, 0.05, 0.25, 0.5, 0.75, 0.95, 0.99]
N_JOBS = 2


# ----------------------------------------------------------------------------------------------------- helpers
def r(x, n=4):
    if x is None:
        return None
    x = float(x)
    return None if not np.isfinite(x) else round(x, n)


def rsigma(x) -> float:
    x = np.asarray(x, float)
    x = x[np.isfinite(x)]
    return float(1.4826 * np.median(np.abs(x - np.median(x)))) if len(x) else float("nan")


def quantiles(x) -> dict:
    x = np.asarray(x, float)
    x = x[np.isfinite(x)]
    out = {"n": int(len(x)), "mean": r(x.mean()), "min": r(x.min()), "max": r(x.max())}
    out.update({f"p{int(q * 100):02d}": r(np.quantile(x, q)) for q in QS})
    return out


def err(y, p) -> dict:
    y, p = np.asarray(y, float), np.asarray(p, float)
    m = np.isfinite(y) & np.isfinite(p)
    e = p[m] - y[m]
    if not len(e):
        return {"n": 0}
    return {"n": int(len(e)), "mae": r(np.abs(e).mean()), "rmse": r(np.sqrt((e ** 2).mean())), "bias_pred_minus_obs": r(e.mean())}


def cusum_two_sided(z: np.ndarray, k: float = 0.5) -> np.ndarray:
    """Same definition as ml.inference.engine.cusum_two_sided (copied to keep this script import-light)."""
    zp = np.nan_to_num(z - k, nan=0.0)
    zn = np.nan_to_num(-z - k, nan=0.0)
    sp, sn = np.cumsum(zp), np.cumsum(zn)
    cp = sp - np.minimum.accumulate(np.minimum(sp, 0.0))
    cn = sn - np.minimum.accumulate(np.minimum(sn, 0.0))
    return np.maximum(cp, cn)


def ols(x, y) -> dict:
    x, y = np.asarray(x, float), np.asarray(y, float)
    m = np.isfinite(x) & np.isfinite(y)
    if m.sum() < 10:
        return {"n": int(m.sum())}
    res = stats.linregress(x[m], y[m])
    return {"n": int(m.sum()), "slope": r(res.slope), "intercept": r(res.intercept), "r2": r(res.rvalue ** 2)}


def detections(ts: pd.Series, z: np.ndarray) -> dict:
    """Thresholds of external_validation.py applied to a z series (NaN = no evidence), evaluated on all its rows."""
    zs = pd.Series(z)
    zm24 = zs.rolling(144, min_periods=36).mean().to_numpy()
    cs = cusum_two_sided(np.asarray(z, float))
    out = {"n_evidence_rows": int(np.isfinite(z).sum()), "mean_z": r(np.nanmean(z)), "median_z": r(np.nanmedian(z)),
           "max_abs_24h_mean_z": r(np.nanmax(np.abs(zm24))) if np.isfinite(zm24).any() else None,
           "min_24h_mean_z": r(np.nanmin(zm24)) if np.isfinite(zm24).any() else None,
           "max_24h_mean_z": r(np.nanmax(zm24)) if np.isfinite(zm24).any() else None,
           "max_cusum": r(cs.max()), "thresholds": {}}
    tsv = pd.to_datetime(ts).to_numpy()
    for name, arr, thr in (("24h_mean_abs_z>=2", np.abs(zm24), 2.0), ("24h_mean_abs_z>=3", np.abs(zm24), 3.0), ("cusum>=50", cs, 50.0), ("cusum>=100", cs, 100.0)):
        hit = np.where(np.nan_to_num(arr, nan=-1.0) >= thr)[0]
        t = None if not len(hit) else pd.Timestamp(tsv[hit[0]])
        out["thresholds"][name] = {"crossed": t is not None, "first_crossing": None if t is None else str(t),
                                   "lead_time_hours_before_documented_failure": None if t is None else r((FAILURE - t).total_seconds() / 3600, 2),
                                   "sign_of_24h_mean_z_at_crossing": None if t is None or not np.isfinite(zm24[hit[0]]) else ("positive (hotter than expected)" if zm24[hit[0]] > 0 else "negative (colder than expected)")}
    return out


def placebo(ts: pd.Series, z: np.ndarray, win: int, step: int = 144) -> dict:
    """Null reference: the same statistics on every `win`-row window of out-of-fold z inside the reference period."""
    rows = []
    for a in range(0, len(z) - win + 1, step):
        d = detections(ts.iloc[a:a + win], z[a:a + win])
        rows.append({"start": str(ts.iloc[a]), "max_abs_24h_mean_z": d["max_abs_24h_mean_z"], "max_cusum": d["max_cusum"],
                     **{k: v["crossed"] for k, v in d["thresholds"].items()}})
    df = pd.DataFrame(rows)
    out = {"n_windows": int(len(df)), "window_rows": int(win), "note": "windows overlap (start every 24 h) and are therefore not independent"}
    if len(df):
        for c in ("max_abs_24h_mean_z", "max_cusum"):
            out[c] = {"min": r(df[c].min()), "median": r(df[c].median()), "max": r(df[c].max())}
        out["share_of_windows_crossing"] = {k: r(df[k].mean()) for k in ("24h_mean_abs_z>=2", "24h_mean_abs_z>=3", "cusum>=50", "cusum>=100")}
    return out


def matched(pre: pd.DataFrame, ref: pd.DataFrame, col: str, by: str = "pbin", min_n: int = 10) -> dict:
    """Pre-failure minus reference-period median of `col` inside identical 6 h-mean-power bins (steady operating rows)."""
    rows = []
    for b in sorted(set(pre[by].dropna()) & set(ref[by].dropna())):
        a, c = pre.loc[pre[by] == b, col].dropna(), ref.loc[ref[by] == b, col].dropna()
        if len(a) >= min_n and len(c) >= min_n:
            s = rsigma(c)
            rows.append({"bin_kw_6h_mean": str(b), "n_pre": int(len(a)), "n_ref": int(len(c)), "median_pre": r(a.median()), "median_ref": r(c.median()),
                         "diff_pre_minus_ref": r(a.median() - c.median()), "ref_robust_sigma": r(s),
                         "diff_in_ref_sigmas": r((a.median() - c.median()) / s) if s > 0 else None})
    if not rows:
        return {"bins": [], "n_bins": 0}
    w = np.array([x["n_pre"] for x in rows], float)
    d = np.array([x["diff_pre_minus_ref"] for x in rows], float)
    ds = np.array([np.nan if x["diff_in_ref_sigmas"] is None else x["diff_in_ref_sigmas"] for x in rows], float)
    ok = np.isfinite(ds)
    return {"n_bins": len(rows), "n_pre_rows_covered": int(w.sum()), "weighted_mean_diff_pre_minus_ref": r((w * d).sum() / w.sum()),
            "min_bin_diff": r(d.min()), "max_bin_diff": r(d.max()),
            "weighted_mean_diff_in_ref_sigmas": r((w[ok] * ds[ok]).sum() / w[ok].sum()) if ok.any() else None, "bins": rows}


# ----------------------------------------------------------------------------------------------------- loading
def load_siemens() -> tuple[pd.DataFrame, dict]:
    f = next((RAW / "siemens" / "extracted").glob("*.csv"))
    raw = pd.read_csv(f, sep=";")
    ts = pd.to_datetime(raw["UNIX-TS"], format="%d/%m/%Y %H:%M")
    dt = ts.diff().dropna()
    info = {"file": f.name, "rows": int(len(raw)), "columns": list(raw.columns), "dtypes": {c: str(t) for c, t in raw.dtypes.items()},
            "time_range": [str(ts.min()), str(ts.max())], "is_sorted": bool(ts.is_monotonic_increasing),
            "duplicated_timestamps": int(ts.duplicated().sum()), "missing_values": int(raw.isna().sum().sum()),
            "interval_counts_minutes": {str(int(k.total_seconds() // 60)): int(v) for k, v in dt.value_counts().items()},
            "expected_rows_at_10min": int((ts.max() - ts.min()) / pd.Timedelta(minutes=10)) + 1,
            "gaps_gt_10min": int((dt > pd.Timedelta(minutes=10)).sum())}
    s = pd.DataFrame({
        "ts": ts, "wind": raw["Wind speed"], "power_kw": raw["Active Power"], "reactive": raw["Reactive power"], "rotor_rpm": raw["Rotor speed"],
        "gen_rpm": raw["Generator speed"], "voltage": raw["Voltage"], "current": raw["Current"], "gen_temp_1": raw["Generator temperature 1"],
        "gen_temp_2": raw["Generator temperature 2"], "y": raw["Gearbox temperature"], "p_delivered": raw["Active power delivered"],
        "q_delivered": raw["Reactive power delivered"],
    }).sort_values("ts").drop_duplicates("ts").set_index("ts").asfreq("10min")
    s["operating"] = ((s["power_kw"] > 0) & (s["gen_rpm"] > 50)).fillna(False)  # same rule as preprocess.siemens()
    return s.reset_index(), info


def add_features(s: pd.DataFrame, scale: float) -> pd.DataFrame:
    """Identical feature construction to external_validation.siemens_features (+ generator-speed features)."""
    f = s.copy()
    p = f["power_kw"] * scale
    f["power"] = p
    f["power_lag1"], f["power_lag6"] = p.shift(1), p.shift(6)
    for w, n in (("1h", 6), ("6h", 36), ("24h", 144)):
        f[f"power_mean_{w}"] = p.rolling(n, min_periods=max(2, n // 2)).mean()
    for w, n in (("1h", 6), ("6h", 36)):
        f[f"wind_mean_{w}"] = f["wind"].rolling(n, min_periods=max(2, n // 2)).mean()
        f[f"power_std_{w}"] = p.rolling(n, min_periods=max(2, n // 2)).std()
        f[f"gen_rpm_mean_{w}"] = f["gen_rpm"].rolling(n, min_periods=max(2, n // 2)).mean()
    f["power_kw_mean_6h"] = f["power_kw"].rolling(36, min_periods=36).mean()
    f["steady"] = f["operating"].astype(float).rolling(36, min_periods=36).min().eq(1.0)  # operating for the whole last 6 h
    f["pbin"] = pd.cut(f["power_kw_mean_6h"], KW_BINS, right=False).astype(str).where(f["power_kw_mean_6h"].notna())
    return f


# ----------------------------------------------------------------------------------------------------- main
def main() -> int:
    need = [SILVER / "siemens.parquet", GOLD / "care_farm_A_features.parquet", GOLD / "siemens_scored.parquet"]
    if not all(p.exists() for p in need) or not (RAW / "siemens" / "extracted").exists():
        print("  siemens investigation skipped (inputs missing; run preprocess.py and external_validation.py first)")
        return 0
    out: dict = {
        "purpose": "root-cause investigation of the missed Siemens gearbox-bearing failure; retrospective analysis, NOT a validation",
        "documented_failure": str(FAILURE),
        "seed": SEED,
    }

    # ---------------------------------------------------------------- data
    s, rawinfo = load_siemens()
    gold = pd.read_parquet(GOLD / "care_farm_A_features.parquet")
    care = gold[gold.fit_eligible & gold.is_normal & gold.gearbox_bearing_hss.notna()]  # exactly the transfer model's training population
    rated_a = float(np.nanpercentile(care["power"], 99.5))
    rated_s = float(np.nanpercentile(s["power_kw"], 99.5))
    scale = rated_a / rated_s
    f = add_features(s, scale)
    scored = pd.read_parquet(GOLD / "siemens_scored.parquet")[["ts", "y", "pred"]].rename(columns={"y": "y_scored"})
    f = f.merge(scored, on="ts", how="left")
    f["resid"] = f["y"] - f["pred"]  # observed minus expected (transferred Farm A model), °C
    silver = pd.read_parquet(SILVER / "siemens.parquet")

    is_pre = f.ts < FAILURE
    restart_rows = f[(f.ts >= FAILURE) & f.operating & f.operating.shift(-1, fill_value=False) & (f.ts > FAILURE + pd.Timedelta(minutes=10))]
    restart = restart_rows["ts"].iloc[0]
    is_ref = f.ts > FAILURE + REF_DELAY
    op = f["operating"]
    pre, ref = f[is_pre], f[is_ref]
    out["periods"] = {
        "pre_failure": [str(pre.ts.min()), str(pre.ts.max()), int(len(pre))],
        "stop_after_failure": {"first_non_operating_row": str(f[(f.ts >= FAILURE) & ~op]["ts"].iloc[0]), "first_sustained_operating_row_after": str(restart),
                               "hours_from_documented_failure_to_restart": r((restart - FAILURE).total_seconds() / 3600, 2)},
        "post_restart_reference": [str(ref.ts.min()), str(ref.ts.max()), int(len(ref))],
        "excluded_transition": "documented failure .. +48 h (never used for fitting or calibration)",
        "reference_period_status": "ASSUMED healthy; the dataset description does not mention a repair, a replacement or the condition after the failure",
    }

    # ---------------------------------------------------------------- 1. sensor compatibility
    ratio = (f["rotor_rpm"] / f["gen_rpm"]).where(op)
    e_ratio = (f["power_kw"] / f["p_delivered"]).where(op & (f["p_delivered"] >= 20))
    documented = {
        "source": "Mendeley Data 10.17632/3sys4562ny.2, dataset description (read 2026-11-29)",
        "turbine": "2 MW Siemens wind turbine drivetrain, wind farm on the Baltic Sea coast, northern Poland",
        "parameters": "12 ten-minute averages: wind speed, rotor speed, generator speed, active power, generated power, reactive power (+ delivered), generator voltage, generator current, gearbox bearing temperature, two generator temperatures",
        "failure": "a gearbox bearing failure occurred and was recorded on 2012-11-09 13:00 (sample 1232)",
        "units": "undocumented (not stated in description or file header)",
        "turbine_model_type": "undocumented beyond '2 MW Siemens'",
        "gearbox_type_stages_ratio": "undocumented",
        "bearing_type_and_position_of_failed_bearing": "undocumented",
        "location_of_the_gearbox_temperature_sensor": "undocumented ('gearbox bearing temperature'; file header says only 'Gearbox temperature'; shaft/stage/oil-vs-bearing not stated)",
        "failure_mode_detection_repair_downtime": "undocumented",
        "condition_after_the_failure": "undocumented (no statement of repair or replacement)",
        "healthy_baseline_period": "undocumented (description only says the file contains normal operation and data preceding the fault)",
        "vibration_oil_ambient_nacelle_channels": "none in the file, none documented",
    }
    sample_1232_ts = str(s["ts"].iloc[1231]) if len(s) > 1231 else None
    out["sensor_compatibility"] = {
        "raw_file": rawinfo,
        "documented": documented,
        "care_target": "CARE Farm A sensor_11_avg = 'gearbox bearing on high-speed shaft' temperature, °C, 1 °C resolution (official feature_description.csv)",
        "siemens_target": "column 'Gearbox temperature' (description: gearbox bearing temperature); which bearing / shaft is undocumented, so equivalence with the CARE HSS-bearing channel cannot be established",
        "siemens_target_resolution_note": {"distinct_values": int(s["y"].nunique()), "care_target_distinct_values": int(care["gearbox_bearing_hss"].nunique())},
        "silver_matches_raw": bool(np.allclose(silver["gearbox_bearing"].to_numpy(), s["y"].to_numpy()) and np.allclose(silver["power"].to_numpy(), s["power_kw"].to_numpy())),
        "scored_target_matches_raw": bool(np.allclose(f["y_scored"].to_numpy(), f["y"].to_numpy(), equal_nan=True)),
        "sample_index_note": {"documented_sample": 1232, "timestamp_of_row_1232_one_based": sample_1232_ts,
                              "zero_based_row_of_2012-11-09_13:00": int(np.where(s["ts"] == FAILURE)[0][0])},
        "inferred_from_data_not_documented": {
            "rotor_speed_over_generator_speed_median_operating": r(ratio.median(), 5),
            "rotor_speed_over_generator_speed_p01_p99": [r(ratio.quantile(0.01), 5), r(ratio.quantile(0.99), 5)],
            "rotor_speed_note": "'Rotor speed' is numerically ~ generator speed (ratio ~1), i.e. it is not a low-speed-shaft rpm; CARE Farm A rotor rpm tops out at "
                                + str(r(care["rotor_rpm"].max(), 1)) + " rpm with generator rpm up to " + str(r(care["gen_rpm"].max(), 1)),
            "active_power_over_active_power_delivered_median": r(e_ratio.median(), 3),
            "delivered_note": "ratio ~6 is consistent with 'delivered' being energy per 10 min (kWh) if Active Power is kW; an inference, not documented",
            "max_active_power": r(s["power_kw"].max(), 1), "p99.5_active_power": r(rated_s, 1),
            "share_rows_above_2000": r((s["power_kw"] > 2000).mean()),
            "power_note": "documented rating is 2 MW but the Active Power column reaches the maximum above; external_validation.py normalises by the p99.5 value",
            "siemens_generator_speed_max": r(s["gen_rpm"].max(), 1), "care_generator_rpm_max": r(care["gen_rpm"].max(), 1),
        },
        "channels_missing_vs_care_model": "no ambient temperature, no nacelle temperature, no gearbox oil temperature, no vibration, no status/alarm column",
    }

    # other signals: do any raw channels separate the pre-failure days from the reference period under matched load?
    f["gen_temp_diff_1_minus_2"] = f["gen_temp_1"] - f["gen_temp_2"]
    f["gearbox_minus_gen_temp_2"] = f["y"] - f["gen_temp_2"]
    f["rotor_over_gen_speed"] = f["rotor_rpm"] / f["gen_rpm"].where(f["gen_rpm"] > 50)
    f["current_per_kw"] = f["current"] / f["power_kw"].where(f["power_kw"] > 50)
    f["reactive_per_kw"] = f["reactive"] / f["power_kw"].where(f["power_kw"] > 50)
    f["power_per_wind3"] = f["power_kw"] / (f["wind"].where(f["wind"] > 3) ** 3)
    pre_st, ref_st = f[is_pre & f.steady], f[is_ref & f.steady]
    last24 = f[(f.ts >= FAILURE - pd.Timedelta(hours=24)) & is_pre & f.steady]
    last72 = f[(f.ts >= FAILURE - pd.Timedelta(hours=72)) & is_pre & f.steady]
    chans = {"y": "Gearbox temperature (modelled target)", "gen_temp_1": "Generator temperature 1", "gen_temp_2": "Generator temperature 2",
             "gen_temp_diff_1_minus_2": "Generator temperature 1 - 2", "gearbox_minus_gen_temp_2": "Gearbox temperature - Generator temperature 2",
             "gen_rpm": "Generator speed", "rotor_over_gen_speed": "Rotor speed / Generator speed", "wind": "Wind speed (at equal power)",
             "power_per_wind3": "Active power / wind^3 (power-curve proxy)", "voltage": "Voltage", "current_per_kw": "Current / Active power",
             "reactive_per_kw": "Reactive power / Active power"}
    other = {}
    for c, label in chans.items():
        m_all, m72, m24 = matched(pre_st, ref_st, c), matched(last72, ref_st, c), matched(last24, ref_st, c)
        other[c] = {"label": label,
                    "all_pre_failure_vs_reference": {k: v for k, v in m_all.items() if k != "bins"},
                    "last_72h_vs_reference": {k: v for k, v in m72.items() if k != "bins"},
                    "last_24h_vs_reference": {k: v for k, v in m24.items() if k != "bins"}}
    out["other_signals_matched_on_6h_mean_power"] = {
        "method": "steady rows only (operating during the whole previous 6 h); pre-failure median minus reference-period median inside identical 6 h-mean-power bins "
                  f"(kW edges {KW_BINS}); bins need >= 10 rows on both sides; 'sigmas' = reference-period robust sigma inside the bin",
        "caveat": "no ambient temperature exists, so a seasonal ambient change between early and late November is confounded with any temperature difference",
        "n_steady_rows": {"pre_failure": int(len(pre_st)), "reference": int(len(ref_st)), "last_72h": int(len(last72)), "last_24h": int(len(last24))},
        "channels": other,
        "target_bins_all_pre_failure": matched(pre_st, ref_st, "y")["bins"],
    }
    # final hours before the documented failure, raw values
    lastrows = f[(f.ts >= FAILURE - pd.Timedelta(hours=3)) & (f.ts <= FAILURE + pd.Timedelta(hours=1))]
    out["final_hours_raw"] = [{"ts": str(x.ts), "power_kw": r(x.power_kw, 1), "gen_rpm": r(x.gen_rpm, 1), "gearbox_temp": r(x.y, 2), "gen_temp_1": r(x.gen_temp_1, 2),
                               "gen_temp_2": r(x.gen_temp_2, 2), "resid_transfer": r(x.resid, 2)} for x in lastrows.itertuples()][::3]
    hist_max = f.loc[is_pre, "y"].max()
    out["target_extremes"] = {
        "pre_failure_max": r(hist_max, 2), "pre_failure_max_ts": str(f.loc[f.loc[is_pre, "y"].idxmax(), "ts"]),
        "reference_max": r(ref["y"].max(), 2), "care_training_max": r(care["gearbox_bearing_hss"].max(), 1), "care_training_p99": r(care["gearbox_bearing_hss"].quantile(0.99), 1),
        "last_6h_before_failure_mean": r(f[(f.ts >= FAILURE - pd.Timedelta(hours=6)) & is_pre]["y"].mean(), 2),
        "last_6h_before_failure_max": r(f[(f.ts >= FAILURE - pd.Timedelta(hours=6)) & is_pre]["y"].max(), 2),
        "max_10min_rise_pre_failure": r(f.loc[is_pre, "y"].diff().max(), 2), "max_10min_rise_reference_operating": r(ref["y"].diff().where(ref.operating & ref.operating.shift(1, fill_value=False)).max(), 2),
    }

    # ---------------------------------------------------------------- 2. documented turbine / bearing differences
    out["turbine_and_bearing_differences"] = {
        "care_farm_a": "onshore wind farm in Portugal (EDP open data), 5 turbines in the training population; turbine model not stated in this repository's dataset report; target = gearbox HSS bearing temperature; power normalised by rated power by the dataset authors",
        "siemens": documented["turbine"],
        "bearing_type": "undocumented in both datasets",
        "failed_bearing_position": "undocumented (Siemens)",
        "gearbox_design": "undocumented in both datasets",
        "generator_speed_range_operating": {"siemens_p05_p95": [r(f.loc[op, "gen_rpm"].quantile(0.05), 1), r(f.loc[op, "gen_rpm"].quantile(0.95), 1)],
                                            "care_p05_p95": [r(care.loc[care.operating, "gen_rpm"].quantile(0.05), 1), r(care.loc[care.operating, "gen_rpm"].quantile(0.95), 1)]},
        "ambient": {"care_training_p01_p50_p99_degC": [r(care["ambient"].quantile(q), 1) for q in (0.01, 0.5, 0.99)], "siemens": "no channel; November on the Baltic coast (value undocumented)"},
    }

    # ---------------------------------------------------------------- 3. operating conditions / distribution shift
    dist = {"normalisation": {"care_rated_p99.5": r(rated_a), "siemens_rated_p99.5_kw": r(rated_s, 2), "scale": scale,
                              "siemens_power_at_documented_2000kw_after_scaling": r(2000 * scale)},
            "care_population": {"rows": int(len(care)), "definition": "fit_eligible & is_normal & target not NaN (the transfer model's training population before sampling)",
                                "operating_share": r(care.operating.mean())},
            "siemens_population": {"rows": int(len(f)), "operating_share": r(op.mean())}, "features": {}, "target": {}}
    for c in FEATS:
        a, b = care[c].to_numpy(float), f[c].to_numpy(float)
        a, b = a[np.isfinite(a)], b[np.isfinite(b)]
        lo, hi, p1, p99 = a.min(), a.max(), np.quantile(a, 0.01), np.quantile(a, 0.99)
        bp, bq = f.loc[is_pre, c].dropna().to_numpy(float), f.loc[is_ref, c].dropna().to_numpy(float)
        dist["features"][c] = {"care": quantiles(a), "siemens": quantiles(b), "ks_statistic": r(stats.ks_2samp(a, b).statistic),
                               "ks_siemens_pre_failure_vs_care": r(stats.ks_2samp(a, bp).statistic), "ks_siemens_reference_vs_care": r(stats.ks_2samp(a, bq).statistic),
                               "ks_siemens_pre_failure_vs_siemens_reference": r(stats.ks_2samp(bp, bq).statistic),
                               "siemens_share_outside_care_min_max": r(((b < lo) | (b > hi)).mean()), "siemens_share_outside_care_p01_p99": r(((b < p1) | (b > p99)).mean())}
    fin = f[FEATS].notna().all(axis=1)
    lo, hi = care[FEATS].min(), care[FEATS].max()
    p1, p99 = care[FEATS].quantile(0.01), care[FEATS].quantile(0.99)
    dist["siemens_rows_with_any_feature_outside_care_min_max"] = r(((f[FEATS] < lo) | (f[FEATS] > hi)).any(axis=1)[fin].mean())
    dist["siemens_rows_with_any_feature_outside_care_p01_p99"] = r(((f[FEATS] < p1) | (f[FEATS] > p99)).any(axis=1)[fin].mean())
    dist["siemens_pre_failure_rows_with_any_feature_outside_care_p01_p99"] = r(((f[FEATS] < p1) | (f[FEATS] > p99)).any(axis=1)[fin & is_pre].mean())
    ya, yb = care["gearbox_bearing_hss"].to_numpy(float), f["y"].to_numpy(float)
    yao, ybo = care.loc[care.operating, "gearbox_bearing_hss"].to_numpy(float), f.loc[op, "y"].to_numpy(float)
    dist["target"] = {"care_all": quantiles(ya), "siemens_all": quantiles(yb), "ks_all": r(stats.ks_2samp(ya, yb).statistic),
                      "care_operating": quantiles(yao), "siemens_operating": quantiles(ybo), "ks_operating": r(stats.ks_2samp(yao, ybo).statistic),
                      "siemens_operating_share_above_care_p99": r((ybo > np.quantile(ya, 0.99)).mean()), "siemens_operating_share_above_care_max": r((ybo > ya.max()).mean()),
                      "siemens_operating_iqr": r(np.quantile(ybo, 0.75) - np.quantile(ybo, 0.25)), "care_operating_iqr": r(np.quantile(yao, 0.75) - np.quantile(yao, 0.25))}
    dist["operating_rows_only"] = {
        c: {"care": quantiles(care.loc[care.operating, c]), "siemens": quantiles(f.loc[op, c]),
            "ks_statistic": r(stats.ks_2samp(care.loc[care.operating, c].dropna().to_numpy(float), f.loc[op, c].dropna().to_numpy(float)).statistic)} for c in ("wind", "power")}
    out["distribution_shift"] = dist

    # ---------------------------------------------------------------- 4. sampling / regularity / operating share
    runs = (op != op.shift()).cumsum()
    stand = f[~op].groupby(runs[~op]).agg(start=("ts", "min"), n=("ts", "size"))
    after2d = f.ts > FAILURE + REF_DELAY
    out["sampling_and_availability"] = {
        "interval_counts_minutes": rawinfo["interval_counts_minutes"], "gaps_gt_10min": rawinfo["gaps_gt_10min"], "duplicated_timestamps": rawinfo["duplicated_timestamps"],
        "missing_values": rawinfo["missing_values"], "rows": rawinfo["rows"], "expected_rows_at_10min": rawinfo["expected_rows_at_10min"],
        "care_sampling": "10 min (same)",
        "days_of_data_before_failure": r((FAILURE - f.ts.min()).total_seconds() / 86400, 2),
        "pre_failure_rows_after_72h_calibration": int((is_pre & (f.index >= CAL_ROWS)).sum()),
        "operating_share": {"pre_failure": r(op[is_pre].mean()), "after_failure_all": r(op[~is_pre].mean()), "reference_period": r(op[after2d].mean())},
        "standstill_rows": {"pre_failure": int((~op & is_pre).sum()), "after_failure_all": int((~op & ~is_pre).sum())},
        "standstill_runs": {"pre_failure": int((stand.start < FAILURE).sum()), "after_failure": int((stand.start >= FAILURE).sum()),
                            "longest_run_rows_pre": int(stand.loc[stand.start < FAILURE, "n"].max()), "longest_run_rows_after": int(stand.loc[stand.start >= FAILURE, "n"].max()),
                            "longest_run_after_start": str(stand.loc[stand.start >= FAILURE].sort_values("n").iloc[-1]["start"])},
        "mean_power_kw": {"pre_failure": r(f.loc[is_pre, "power_kw"].mean(), 1), "reference_period": r(ref["power_kw"].mean(), 1)},
        "mean_wind": {"pre_failure": r(f.loc[is_pre, "wind"].mean(), 2), "reference_period": r(ref["wind"].mean(), 2)},
        "sensor_zero_or_negative_readings": {"gearbox_temp_eq_0": int((s["y"] == 0).sum()), "gen_temp_1_lt_0": int((s["gen_temp_1"] < 0).sum()), "voltage_eq_0": int((s["voltage"] == 0).sum()),
                                             "timestamps_gearbox_temp_eq_0": [str(t) for t in s.loc[s["y"] == 0, "ts"]][:10]},
    }

    # ---------------------------------------------------------------- 5. temperature - load relationship & zero-shot error
    cop = care[care.operating]
    slopes = {"definition": "OLS of target temperature [°C] on normalised power (fraction of the p99.5 'rated' value), operating rows",
              "care_vs_power_mean_6h": ols(cop["power_mean_6h"], cop["gearbox_bearing_hss"]), "care_vs_power_instant": ols(cop["power"], cop["gearbox_bearing_hss"]),
              "care_per_turbine_vs_power_mean_6h": {str(k): ols(d["power_mean_6h"], d["gearbox_bearing_hss"]) for k, d in cop.groupby("series")},
              "siemens_all_vs_power_mean_6h": ols(f.loc[op, "power_mean_6h"], f.loc[op, "y"]), "siemens_all_vs_power_instant": ols(f.loc[op, "power"], f.loc[op, "y"]),
              "siemens_pre_failure_vs_power_mean_6h": ols(f.loc[op & is_pre, "power_mean_6h"], f.loc[op & is_pre, "y"]),
              "siemens_reference_vs_power_mean_6h": ols(f.loc[op & is_ref, "power_mean_6h"], f.loc[op & is_ref, "y"]),
              "siemens_steady_all_vs_power_mean_6h": ols(f.loc[f.steady, "power_mean_6h"], f.loc[f.steady, "y"]),
              "common_load_range_0.1_to_0.5_steady_or_operating": {
                  "siemens_pre_failure_steady": ols(f.loc[is_pre & f.steady & f.power_mean_6h.between(0.1, 0.5), "power_mean_6h"], f.loc[is_pre & f.steady & f.power_mean_6h.between(0.1, 0.5), "y"]),
                  "siemens_reference_steady": ols(f.loc[is_ref & f.steady & f.power_mean_6h.between(0.1, 0.5), "power_mean_6h"], f.loc[is_ref & f.steady & f.power_mean_6h.between(0.1, 0.5), "y"]),
                  "care_operating": ols(cop.loc[cop.power_mean_6h.between(0.1, 0.5), "power_mean_6h"], cop.loc[cop.power_mean_6h.between(0.1, 0.5), "gearbox_bearing_hss"])},
              "transfer_prediction_on_siemens_vs_power_mean_6h": ols(f.loc[op, "power_mean_6h"], f.loc[op, "pred"]),
              "transfer_residual_on_siemens_vs_power_mean_6h": ols(f.loc[op, "power_mean_6h"], f.loc[op, "resid"])}
    edges = [-0.05, 0.05, 0.1, 0.2, 0.3, 0.4, 0.6, 0.8, 1.2]
    cb = cop.groupby(pd.cut(cop["power_mean_6h"], edges), observed=True)["gearbox_bearing_hss"].agg(["median", "size"])
    fs = f[f.steady]
    sb = fs.groupby(pd.cut(fs["power_mean_6h"], edges), observed=True).agg(median=("y", "median"), size=("y", "size"), pred=("pred", "median"), resid=("resid", "median"))
    slopes["median_temperature_by_6h_mean_power_bin"] = [
        {"bin": str(b), "care_median": r(cb.loc[b, "median"], 2) if b in cb.index else None, "care_n": int(cb.loc[b, "size"]) if b in cb.index else 0,
         "siemens_steady_median": r(sb.loc[b, "median"], 2) if b in sb.index else None, "siemens_steady_n": int(sb.loc[b, "size"]) if b in sb.index else 0,
         "siemens_transfer_pred_median": r(sb.loc[b, "pred"], 2) if b in sb.index else None, "siemens_transfer_resid_median": r(sb.loc[b, "resid"], 2) if b in sb.index else None}
        for b in sorted(set(cb.index) | set(sb.index))]
    out["temperature_load_relationship"] = slopes

    cal72 = f.iloc[:CAL_ROWS]
    cal72 = cal72[cal72.operating]
    off72, sig72 = float(cal72["resid"].median()), rsigma(cal72["resid"])
    refop = ref[ref.operating]
    off_ref, sig_ref = float(refop["resid"].median()), rsigma(refop["resid"])
    refst = ref[ref.steady]
    off_refst, sig_refst = float(refst["resid"].median()), rsigma(refst["resid"])
    preop = pre[pre.operating]
    zs = {"first_72h_operating": cal72, "pre_failure_operating": preop, "pre_failure_after_72h_operating": f[is_pre & (f.index >= CAL_ROWS) & op],
          "reference_operating": refop, "reference_steady": refst}
    out["zero_shot_error_of_transferred_farm_a_model"] = {
        "raw": {k: err(d["y"], d["pred"]) for k, d in zs.items()},
        "after_first_72h_offset": {k: err(d["y"], d["pred"] + off72) for k, d in zs.items()},
        "after_reference_period_offset": {k: err(d["y"], d["pred"] + off_ref) for k, d in zs.items()},
        "offset_first_72h": r(off72), "robust_sigma_first_72h": r(sig72),
        "reproduces_external_validation_json": "compare offset/sigma with calibration.offset_c / robust_sigma_c in siemens.json",
        "share_of_target_variance_explained_after_offset_pre_failure_operating": r(1 - ((preop["y"] - preop["pred"] - off72) ** 2).sum() / ((preop["y"] - preop["y"].mean()) ** 2).sum()),
    }

    # ---------------------------------------------------------------- 6. calibration windows; pre-failure vs reference behaviour
    cal = {"offset_and_sigma_of_transfer_residual": {
        "first_72h_operating": {"offset": r(off72), "robust_sigma": r(sig72), "n": int(len(cal72))},
        "whole_pre_failure_operating": {"offset": r(preop["resid"].median()), "robust_sigma": r(rsigma(preop["resid"])), "n": int(len(preop))},
        "reference_operating": {"offset": r(off_ref), "robust_sigma": r(sig_ref), "std": r(refop["resid"].std()), "n": int(len(refop))},
        "reference_steady": {"offset": r(off_refst), "robust_sigma": r(sig_refst), "n": int(len(refst))},
        "last_72h_before_failure_operating": {"offset": r(f[(f.ts >= FAILURE - pd.Timedelta(hours=72)) & is_pre & op]["resid"].median())},
        "last_24h_before_failure_operating": {"offset": r(f[(f.ts >= FAILURE - pd.Timedelta(hours=24)) & is_pre & op]["resid"].median())},
        "last_6h_before_failure_operating": {"offset": r(f[(f.ts >= FAILURE - pd.Timedelta(hours=6)) & is_pre & op]["resid"].median())},
    }}
    cal["offset_difference_pre_failure_minus_reference_operating"] = r(preop["resid"].median() - off_ref)
    cal["offset_difference_pre_failure_minus_reference_steady"] = r(pre[pre.steady]["resid"].median() - off_refst)
    cal["offset_difference_first_72h_minus_reference_steady"] = r(cal72[cal72.steady]["resid"].median() - off_refst)
    daily = f[op].set_index("ts").resample("1D").agg(y=("y", "median"), resid=("resid", "median"), power_kw=("power_kw", "mean"), n=("y", "size"))
    cal["daily_operating_median"] = [{"day": str(i.date()), "gearbox_temp": r(x.y, 2), "transfer_residual": r(x.resid, 2), "mean_power_kw": r(x.power_kw, 1), "n": int(x.n)} for i, x in daily.iterrows()]
    cal["raw_target"] = {"pre_failure_operating": quantiles(preop["y"]), "reference_operating": quantiles(refop["y"]),
                         "matched_on_6h_mean_power_pre_minus_reference": {k: v for k, v in matched(pre_st, ref_st, "y").items() if k != "bins"}}
    cal["transfer_residual_matched_on_6h_mean_power_pre_minus_reference"] = {k: v for k, v in matched(pre_st, ref_st, "resid").items() if k != "bins"}
    pt = preop.assign(day=(preop.ts - FAILURE).dt.total_seconds() / 86400)
    tr = stats.linregress(pt["day"], pt["resid"])
    cal["pre_failure_residual_trend"] = {"slope_degC_per_day": r(tr.slope), "r2": r(tr.rvalue ** 2), "note": "OLS on operating rows; p-values omitted (10-min residuals are strongly autocorrelated)",
                                         "lag1_autocorrelation_of_residual": r(preop["resid"].autocorr(1))}
    # the published procedure, re-run with the reference-period calibration (retrospective)
    z72 = ((f["resid"] - off72) / sig72).where(op)
    zref = ((f["resid"] - off_ref) / sig_ref).where(op)
    ev = is_pre & (f.index >= CAL_ROWS)
    cal["detection_statistics_pre_failure"] = {
        "published_first_72h_calibration_rows_after_72h": detections(f.loc[ev, "ts"], pd.Series(z72).rolling(1).mean()[ev].to_numpy()),
        "reference_period_calibration_all_pre_failure_rows": detections(f.loc[is_pre, "ts"], zref[is_pre].to_numpy()),
        "note": "24 h means and CUSUM are restarted at the first row of the evaluated period here (external_validation.py lets them run from row 0), so values can differ slightly from siemens.json",
    }
    rm24 = (f["resid"] - off_ref).where(op).rolling(144, min_periods=36).mean()
    cal["detectability"] = {
        "sustained_24h_shift_needed_for_abs_z_2_first_72h_sigma_degC": r(2 * sig72), "sustained_24h_shift_needed_for_abs_z_3_first_72h_sigma_degC": r(3 * sig72),
        "observed_24h_mean_transfer_residual_minus_reference_offset_pre_failure_degC": {"min": r(rm24[is_pre].min()), "max": r(rm24[is_pre].max()), "max_ts": str(f.loc[rm24[is_pre].idxmax(), "ts"]), "last_value_before_failure": r(rm24[is_pre].dropna().iloc[-1])},
        "observed_24h_mean_transfer_residual_minus_reference_offset_reference_period_degC": {"min": r(rm24[is_ref].min()), "max": r(rm24[is_ref].max())},
    }
    refz = zref[is_ref].to_numpy()
    cal["reference_period_placebo_with_reference_calibration"] = placebo(f.loc[is_ref, "ts"].reset_index(drop=True), refz, int(is_pre.sum()))
    cal["post_period_extremes_under_first_72h_calibration"] = {
        "comment": "where the published post-failure max |24 h mean z| comes from",
        "rows": [{"day": str(i.date()), "min_24h_mean_z": r(v["mn"], 2), "operating_share": r(v["op"], 2)} for i, v in
                 pd.DataFrame({"zm": z72.rolling(144, min_periods=36).mean().to_numpy(), "op": op.to_numpy()}, index=f.ts)[is_ref.to_numpy()].resample("1D").agg(mn=("zm", "min"), op=("op", "mean")).sort_values("mn").head(4).iterrows()]}
    out["calibration_and_pre_vs_reference"] = cal

    # ---------------------------------------------------------------- 7. separately calibrated Siemens-only model (retrospective)
    sep = {"framing": "RETROSPECTIVE, NON-CAUSAL, SINGLE EVENT. Fitted/calibrated on rows recorded AFTER the documented failure and applied backwards. "
                      "Not an independent validation, not a detection result, could not have been produced in real time.",
           "training_rows_rule": "rows > documented failure + 48 h, operating, complete features; no pre-failure row and no row of the stop/restart is used",
           "reference_period_health": "assumed, not documented"}
    variants = {"same_features_as_transfer_model": FEATS, "plus_generator_speed": FEATS + RPM_FEATS}
    tr_mask_base = is_ref & op

    def make(kind):
        if kind == "xgboost":
            return xgb.XGBRegressor(n_estimators=200, max_depth=3, learning_rate=0.05, subsample=0.8, colsample_bytree=0.8, min_child_weight=5,
                                    random_state=SEED, tree_method="hist", n_jobs=N_JOBS)
        return make_pipeline(StandardScaler(), Ridge(alpha=1.0))

    for vname, cols in variants.items():
        ok = f[cols].notna().all(axis=1) & f["y"].notna()
        trn = f[tr_mask_base & ok]
        tmin, tmax = trn[cols].min(), trn[cols].max()
        in_sup = ((f[cols] >= tmin) & (f[cols] <= tmax)).all(axis=1)
        sep[vname] = {"features": cols, "n_train": int(len(trn)),
                      "pre_failure_operating_rows": int((is_pre & op & ok).sum()),
                      "pre_failure_operating_rows_inside_training_feature_range": int((is_pre & op & ok & in_sup).sum()),
                      "share_pre_failure_operating_rows_outside_training_feature_range": r(1 - (is_pre & op & ok & in_sup).sum() / max((is_pre & op & ok).sum(), 1)),
                      "training_max_power_kw": r(trn["power_kw"].max(), 1), "pre_failure_max_power_kw": r(f.loc[is_pre, "power_kw"].max(), 1),
                      "training_max_6h_mean_power_kw": r(trn["power_kw_mean_6h"].max(), 1), "pre_failure_max_6h_mean_power_kw": r(f.loc[is_pre, "power_kw_mean_6h"].max(), 1)}
        # contiguous 5-fold blocks over the reference period (time-ordered) -> out-of-fold residuals = honest healthy scatter
        ref_idx = np.where(is_ref.to_numpy())[0]
        folds = np.array_split(ref_idx, 5)
        for kind in ("ridge", "xgboost"):
            oof = pd.Series(np.nan, index=f.index)
            for fold in folds:
                fm = np.zeros(len(f), bool)
                fm[fold] = True
                t2 = f[tr_mask_base & ok & ~fm]
                te = f[fm & ok & op.to_numpy()]
                if len(te):
                    oof.loc[te.index] = te["y"].to_numpy() - make(kind).fit(t2[cols].to_numpy(np.float32), t2["y"].to_numpy(np.float32)).predict(te[cols].to_numpy(np.float32))
            m = make(kind).fit(trn[cols].to_numpy(np.float32), trn["y"].to_numpy(np.float32))
            pred = pd.Series(np.nan, index=f.index)
            pred[ok] = m.predict(f.loc[ok, cols].to_numpy(np.float32))
            resid = (f["y"] - pred).where(op)
            bias, sigma = float(oof.median()), rsigma(oof)
            z = (resid - bias) / sigma
            zoof = ((oof - bias) / sigma)
            pre_res = resid[is_pre]
            res = {
                "in_sample_error_reference": err(trn["y"], pred[trn.index]),
                "out_of_fold_error_reference": {"n": int(oof.notna().sum()), "mae": r(oof.abs().mean()), "rmse": r(np.sqrt((oof ** 2).mean())), "median_residual": r(bias), "robust_sigma": r(sigma), "std": r(oof.std())},
                "pre_failure_residual_obs_minus_expected": {
                    "n": int(pre_res.notna().sum()), "mean": r(pre_res.mean()), "median": r(pre_res.median()), "mae": r(pre_res.abs().mean()),
                    "median_inside_training_feature_range": r(pre_res[in_sup[is_pre]].median()), "n_inside_training_feature_range": int(pre_res[in_sup[is_pre]].notna().sum()),
                    "median_last_72h": r(resid[is_pre & (f.ts >= FAILURE - pd.Timedelta(hours=72))].median()),
                    "median_last_24h": r(resid[is_pre & (f.ts >= FAILURE - pd.Timedelta(hours=24))].median()),
                    "median_last_6h": r(resid[is_pre & (f.ts >= FAILURE - pd.Timedelta(hours=6))].median()),
                    "median_first_72h": r(resid[f.index < CAL_ROWS].median()),
                    "daily_median": {str(i.date()): r(v, 2) for i, v in pd.Series(pre_res.to_numpy(), index=f.loc[is_pre, "ts"]).resample("1D").median().items()}},
                "pre_failure_detection_statistics_all_rows": detections(f.loc[is_pre, "ts"], z[is_pre].to_numpy()),
                "pre_failure_detection_statistics_rows_inside_training_feature_range_only": detections(f.loc[is_pre, "ts"], z.where(in_sup)[is_pre].to_numpy()),
                "reference_period_placebo_out_of_fold": placebo(f.loc[is_ref, "ts"].reset_index(drop=True), zoof[is_ref].to_numpy(), int(is_pre.sum())),
                "reference_period_out_of_fold_whole": {k: v for k, v in detections(f.loc[is_ref, "ts"], zoof[is_ref].to_numpy()).items() if k != "thresholds"},
            }
            sep[vname][kind] = res
    out["separately_calibrated_model"] = sep

    # ---------------------------------------------------------------- limitations
    out["limitations"] = [
        "one turbine, one documented failure, 30 days of data: nothing here is a statistical validation",
        "the reference period lies AFTER the failure; its health status is assumed (no repair is documented) and the analysis is non-causal",
        "no ambient temperature: seasonal ambient change between early and late November is confounded with any pre/post temperature difference",
        "sensor location, bearing position/type, gearbox design and units are undocumented",
        "10-minute residuals are strongly autocorrelated; placebo windows overlap; no significance level is claimed",
        "tree models cannot extrapolate: pre-failure rows above the reference-period power range are reported separately",
        "transfer-model predictions are read from data/processed/gold/siemens_scored.parquet as written by external_validation.py",
    ]

    path = ARTIFACTS / "external_validation" / "siemens_investigation.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
    best = out["separately_calibrated_model"]["same_features_as_transfer_model"]["ridge"]
    print(f"  siemens investigation: transfer offset 72h={off72:.2f} ref={off_ref:.2f} °C; "
          f"Siemens-only ridge pre-failure median residual={best['pre_failure_residual_obs_minus_expected']['median']} °C, "
          f"max|zm24|={best['pre_failure_detection_statistics_all_rows']['max_abs_24h_mean_z']} -> {path}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
