"""Train and calibrate the multivariate anomaly detection stage.

    python ml/training/train_anomaly_detector.py --farms A B [--quick]

Detectors compared (all scores are causal):
  residual     rolling 24 h mean |z| of the normal-behaviour residuals, max over channels          (residual-only)
  cusum        two-sided CUSUM (k = 0.5 sigma) of the residuals, max over channels                  (change detection)
  iforest_raw  Isolation Forest on standardised raw sensors                                         (Isolation Forest)
  combined     Isolation Forest on residual features (z, 6 h mean, 24 h mean per channel)           (residual + IF)

Isolation Forests are trained on healthy rows only (fit-eligible, normal status); the `combined` forest consumes
OUT-OF-FOLD residuals so it never sees in-sample residuals. Thresholds are calibrated on VALIDATION events only;
TEST events are scored once, after everything is frozen.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ml.common import ARTIFACTS, FARMS, GOLD, SEED  # noqa: E402
from ml.inference.engine import DETECTORS, PERSIST_ROWS, load_farm, per_asset_grid  # noqa: E402
from ml.training.lib import care_score, dump, event_partitions, fbeta, windows_for  # noqa: E402

IF_PARAMS = dict(n_estimators=200, contamination="auto", random_state=SEED, n_jobs=8)


def _calibrate_pointwise(scored: pd.DataFrame, val_events: pd.DataFrame, col: str) -> tuple[float, dict]:
    """Choose the point-wise threshold maximising the CARE score on VALIDATION events."""
    w = windows_for(scored, val_events, col)
    vals = np.concatenate([x["score"][~np.isnan(x["score"])] for x in w.values()]) if w else np.array([])
    if len(vals) == 0:
        return float("inf"), {"care": 0.0}
    grid = np.unique(np.quantile(vals, np.r_[np.linspace(0.50, 0.99, 50), 0.995, 0.999]))
    best = None
    for tau in grid:
        r = care_score(w, float(tau))
        key = (round(r["care"], 6), r["accuracy"])
        if best is None or key > best[0]:
            best = (key, float(tau), r)
    return best[1], best[2]


def _persistent(scored: pd.DataFrame, col: str) -> pd.Series:
    def fn(g):
        return g.assign(_p=g[col].rolling(PERSIST_ROWS, min_periods=PERSIST_ROWS // 2).median())
    out = per_asset_grid(scored[["series", "asset_id", "ts", col]], fn)
    return scored[["series", "ts"]].merge(out[["series", "ts", "_p"]], on=["series", "ts"], how="left")["_p"]


def _event_peaks(scored: pd.DataFrame, events: pd.DataFrame, pcol: str) -> pd.DataFrame:
    rows = []
    by = {a: d for a, d in scored.groupby("series")}
    for e in events.itertuples():
        d = by[e.series]
        w = d[(d.ts >= e.pred_start) & (d.ts <= e.pred_end)]
        rows.append({"event_id": int(e.event_id), "label": e.label, "peak": float(np.nanmax(w[pcol].to_numpy())) if w[pcol].notna().any() else np.nan})
    return pd.DataFrame(rows)


def _calibrate_levels(scored: pd.DataFrame, val_events: pd.DataFrame, pcol: str) -> dict:
    """Yellow / red thresholds on the persistent score, from VALIDATION events only.

    yellow: threshold with the best event-level F0.5 (ties -> higher threshold = fewer false alarms)
    red   : max(1.5 x yellow, 1.1 x highest persistent score of any validation NORMAL event)
            -> by construction no validation normal event reaches red.
    """
    pk = _event_peaks(scored, val_events, pcol).dropna()
    an, no = pk[pk.label == "anomaly"]["peak"].to_numpy(), pk[pk.label == "normal"]["peak"].to_numpy()
    cands = np.unique(np.r_[an, no]) if len(pk) else np.array([1.0])
    best = None
    for t in cands:
        tp, fn, fp = int((an >= t).sum()), int((an < t).sum()), int((no >= t).sum())
        key = (round(fbeta(tp, fp, fn), 6), -fp, t)
        if best is None or key > best[0]:
            best = (key, float(t), {"tp": tp, "fp": fp, "fn": fn, "f05": fbeta(tp, fp, fn)})
    healthy = scored.loc[scored["fit_eligible"] & scored["is_normal"], pcol]
    hmed = float(np.nanmedian(healthy))
    yellow = max(best[1] * 0.98, hmed + 1e-3)  # sit just below the weakest detected validation anomaly peak
    red = max(1.5 * yellow, 1.1 * float(no.max()) if len(no) else 0.0)
    return {"yellow": float(yellow), "red": float(red), "healthy_median": min(hmed, yellow - 1e-3),
            "validation_event_counts_at_yellow": best[2], "validation_peaks": pk.to_dict(orient="records"),
            "exit_factor": 0.8, "exit_hold_rows": 36}


def operational_eval(scored: pd.DataFrame, events: pd.DataFrame) -> dict:
    """Event-level operational metrics of the yellow/red alert logic (with hysteresis) inside prediction windows."""
    by = {a: d.sort_values("ts") for a, d in scored.groupby("series")}
    per, tp = {}, 0
    fp = fn = 0
    false_alarms, normal_hours = 0, 0.0
    leads = []
    for e in events.itertuples():
        d = by[e.series]
        w = d[(d.ts >= e.pred_start) & (d.ts <= e.pred_end)]
        lvl = w["level"].to_numpy()
        # the level state is carried from before the window; count alerts that are active or start inside it
        raised = np.nonzero(lvl >= 1)[0]
        if e.label == "anomaly":  # an alert that only appears after the labelled event has ended is a miss, not a detection
            raised = raised[(w["ts"].to_numpy()[raised] <= np.datetime64(e.event_end))]
        detected = len(raised) > 0
        first = w["ts"].iloc[raised[0]] if detected else None
        red_i = np.nonzero(lvl >= 2)[0]
        if e.label == "anomaly":
            red_i = red_i[(w["ts"].to_numpy()[red_i] <= np.datetime64(e.event_end))]
        rec = {"label": e.label, "asset_id": int(e.asset_id), "description": e.description, "detected": bool(detected), "reached_red": bool(len(red_i) > 0),
               "first_alert": None if first is None else str(first), "first_red": str(w["ts"].iloc[red_i[0]]) if len(red_i) else None,
               "max_risk_index": float(np.nanmax(w["risk_index"])) if w["risk_index"].notna().any() else None}
        if e.label == "anomaly":
            tp += detected; fn += (not detected)
            if detected:
                lead = (e.event_end - first).total_seconds() / 3600
                rec["lead_time_hours_before_event_end"] = float(lead)
                rec["alert_before_labelled_event_start"] = bool(first < e.event_start)
                leads.append(lead)
        else:
            fp += detected
            trans = int(((lvl[1:] >= 1) & (lvl[:-1] == 0)).sum()) + int(lvl[0] >= 1) if len(lvl) else 0
            false_alarms += trans
            normal_hours += len(w) / 6.0
            rec["alert_onsets"] = trans
        per[int(e.event_id)] = rec
    prec = tp / (tp + fp) if (tp + fp) else None
    rec_ = tp / (tp + fn) if (tp + fn) else None
    return {"n_anomaly_events": int(tp + fn), "n_normal_events": int((events.label == "normal").sum()),
            "event_detection_rate": rec_, "event_precision": prec, "event_recall": rec_, "event_f05": fbeta(tp, fp, fn),
            "false_alarm_onsets_in_normal_windows": int(false_alarms), "normal_window_turbine_hours": float(normal_hours),
            "false_alarms_per_turbine_year": float(false_alarms / normal_hours * 8760) if normal_hours else None,
            "median_lead_time_hours": float(np.median(leads)) if leads else None, "mean_lead_time_hours": float(np.mean(leads)) if leads else None,
            "red_on_anomaly_events": int(sum(1 for r in per.values() if r["label"] == "anomaly" and r["reached_red"])),
            "red_on_normal_events": int(sum(1 for r in per.values() if r["label"] == "normal" and r["reached_red"])),
            "per_event": per}


def train_farm(farm: str, quick: bool = False) -> dict:
    t0 = time.time()
    scored = pd.read_parquet(GOLD / f"care_farm_{farm}_scored.parquet").sort_values(["series", "ts"]).reset_index(drop=True)
    parts = event_partitions(farm)
    val_ev, test_ev = parts[parts.partition == "validation"], parts[parts.partition == "test"]
    fm = load_farm(ARTIFACTS, farm, verify=False, with_detector=False)
    out_dir = ARTIFACTS / "anomaly_detector" / f"farm_{farm}"
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = np.random.RandomState(SEED)
    healthy = (scored["fit_eligible"] & scored["is_normal"]).to_numpy()
    cap = 50_000 if quick else 200_000

    # --- combined: Isolation Forest on out-of-fold residual features
    res_cols = fm.res_feature_names()
    any_z = scored[[f"z_{c}" for c in fm.channels]].notna().any(axis=1).to_numpy()
    idx = np.nonzero(healthy & any_z)[0]
    idx_s = idx if len(idx) <= cap else rng.choice(idx, cap, replace=False)
    Xr = np.nan_to_num(scored.loc[idx_s, res_cols].to_numpy(dtype=np.float64), nan=0.0)
    if_res = IsolationForest(**IF_PARAMS).fit(Xr)
    a = -if_res.score_samples(Xr)
    norm = {"combined": {"q50": float(np.quantile(a, 0.5)), "q999": float(np.quantile(a, 0.999))}}
    # --- iforest_raw: Isolation Forest on standardised raw sensors
    raw_cols = fm.raw_feature_names()
    R = scored[raw_cols].to_numpy(dtype=np.float64)
    ok = np.nonzero(healthy & ~np.isnan(R).any(axis=1))[0]
    ok_s = ok if len(ok) <= cap else rng.choice(ok, cap, replace=False)
    mean, scale = R[ok_s].mean(axis=0), R[ok_s].std(axis=0) + 1e-9
    if_raw = IsolationForest(**IF_PARAMS).fit((R[ok_s] - mean) / scale)
    a = -if_raw.score_samples((R[ok_s] - mean) / scale)
    norm["iforest_raw"] = {"q50": float(np.quantile(a, 0.5)), "q999": float(np.quantile(a, 0.999))}
    joblib.dump(if_res, out_dir / "iforest_residual.joblib")
    joblib.dump(if_raw, out_dir / "iforest_raw.joblib")

    fm.if_res, fm.if_raw = if_res, if_raw
    fm.detector = {"normalisation": norm, "raw_scaler": {"mean": mean.tolist(), "scale": scale.tolist(), "columns": raw_cols}}
    scored = fm.add_scores(scored)

    # --- compare detectors: calibrate on validation, report validation + test
    comparison = {}
    for det in DETECTORS:
        col = f"s_{det}"
        tau, val_r = _calibrate_pointwise(scored, val_ev, col)
        test_r = care_score(windows_for(scored, test_ev, col), tau)
        comparison[det] = {"pointwise_threshold": tau, "validation": {k: v for k, v in val_r.items() if k != "per_event"},
                           "test": {k: v for k, v in test_r.items() if k != "per_event"}, "test_per_event": test_r["per_event"], "validation_per_event": val_r.get("per_event", {})}
        print(f"  [{farm}] {det:12s} tau={tau:8.3f}  CARE val={val_r['care']:.3f} test={test_r['care']:.3f} "
              f"(test cov={test_r['coverage']:.2f} acc={test_r['accuracy']:.2f} rel={test_r['reliability']:.2f} early={test_r['earliness']:.2f})", flush=True)
    # model selection on VALIDATION only
    chosen = max(DETECTORS, key=lambda d: (round(comparison[d]["validation"]["care"], 4), d == "combined"))
    scored["score"] = scored[f"s_{chosen}"]
    scored["_p"] = _persistent(scored, "score").to_numpy()
    levels = _calibrate_levels(scored, val_ev, "_p")
    thresholds = {"pointwise": comparison[chosen]["pointwise_threshold"], **{k: levels[k] for k in ("yellow", "red", "healthy_median", "exit_factor", "exit_hold_rows")}}
    config = {
        "farm": farm, "chosen": chosen, "selection_rule": "highest CARE score on validation events (ties -> combined)",
        "normalisation": norm, "raw_scaler": fm.detector["raw_scaler"], "thresholds": thresholds, "isolation_forest_params": {**IF_PARAMS},
        "residual_features": res_cols, "raw_features": raw_cols, "persist_rows": PERSIST_ROWS, "quick_mode": quick, "seed": SEED,
        "risk_index_note": "piecewise-linear map of the 12 h persistent detector score: healthy median -> 0, yellow -> 0.35, red -> 0.75. Not a probability.",
    }
    dump(config, out_dir / "config.json")
    fm.detector = config
    scored = fm.add_risk(scored.drop(columns=["_p"]))
    ops_val = operational_eval(scored, val_ev)
    ops_test = operational_eval(scored, test_ev)
    metrics = {"farm": farm, "quick_mode": quick, "n_healthy_rows_iforest": int(len(idx_s)), "chosen_detector": chosen, "thresholds": thresholds,
               "level_calibration": levels, "detector_comparison": comparison,
               "operational_alerts": {"validation": ops_val, "test": ops_test},
               "n_validation_events": int(len(val_ev)), "n_test_events": int(len(test_ev)),
               "validation_event_ids": sorted(int(x) for x in val_ev.event_id), "test_event_ids": sorted(int(x) for x in test_ev.event_id),
               "training_seconds": round(time.time() - t0, 1)}
    dump(metrics, out_dir / "metrics.json")
    scored.to_parquet(GOLD / f"care_farm_{farm}_scored.parquet", index=False)
    t = ops_test
    print(f"  [{farm}] chosen={chosen} yellow={thresholds['yellow']:.3f} red={thresholds['red']:.3f} | TEST alerts: detection {t['event_detection_rate']} "
          f"precision {t['event_precision']} FA/turbine-year {t['false_alarms_per_turbine_year']} median lead {t['median_lead_time_hours']} h "
          f"red(anom/normal)={t['red_on_anomaly_events']}/{t['red_on_normal_events']}", flush=True)
    return metrics


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--farms", nargs="*", default=["A", "B"], choices=list(FARMS))
    ap.add_argument("--quick", action="store_true")
    a = ap.parse_args()
    for farm in a.farms:
        train_farm(farm, a.quick)
    return 0


if __name__ == "__main__":
    sys.exit(main())
