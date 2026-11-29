"""Phase 2 — false-alarm reduction benchmark for the alert logic.

    python ml/training/benchmark_alerts.py [--farms A B]

Idea: every technique is compared AT THE SAME FALSE-ALARM BUDGET. For each design the yellow threshold is calibrated
on the HEALTHY TIMELINE only (fit-eligible, normal-status rows scored with out-of-fold residuals: no event labels,
no validation or test window) so that it raises at most `budget` alert onsets per turbine-year there. Designs are
then ranked by what they still detect on VALIDATION events. Test-partition events are never read by this script.

Steps
  1. individual techniques: change one dimension of the phase-1 logic at a time (budget 2 / turbine-year);
  2. greedy forward combination of the techniques that help (same budget, validation events of all farms pooled);
  3. operating point: smallest budget in {1, 2, 4, 8} that keeps every validation bearing detection achievable at 8;
  4. red (critical) threshold: reliable bearing channels only, 24 h persistence, healthy budget 0.25 / turbine-year;
  5. leave-one-turbine-out check of the threshold calibration on validation events.
Ranking key (fixed before running): (validation bearing events detected, validation anomaly events detected,
  fewer false-alarm onsets in uncontested validation normal windows, longer median lead time).
Output: ml/artifacts/anomaly_detector/alert_design.json
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ml.common import ARTIFACTS, FARMS, GOLD  # noqa: E402
from ml.inference import evidence as evd  # noqa: E402
from ml.training.lib import dump, event_partitions  # noqa: E402

BUDGETS = (1.0, 2.0, 4.0, 8.0)
SELECT_BUDGET = 2.0
RED_BUDGET = 0.25
RELIABLE_MIN_R2 = 0.70
ALTERNATIVES = {
    "scale": ["regime", "adaptive", "quantile"],
    "stat": ["ewma", "cusum"],
    "side": ["pos"],
    "agg": ["weighted", "reliable_only", "top2"],
    "gate": ["operating"],
    "persist_rows": [144, 288],
    "hold_rows": [432, 1008],
}
TECHNIQUE_NAMES = {
    ("scale", "regime"): "operating-condition-specific thresholds (per load bin)", ("scale", "adaptive"): "adaptive residual threshold (trailing 30-day baseline)",
    ("scale", "quantile"): "quantile prediction-interval scaling", ("stat", "ewma"): "EWMA smoothing (half-life 12 h)", ("stat", "cusum"): "CUSUM change detection (forgetting)",
    ("side", "pos"): "one-sided evidence (hotter than expected only)", ("agg", "weighted"): "channel reliability weighting", ("agg", "reliable_only"): "reliable channels only",
    ("agg", "top2"): "multi-sensor aggregation (mean of top-2 channels)", ("gate", "operating"): "data-quality gate (producing turbine only)",
    ("persist_rows", 144): "persistence 24 h", ("persist_rows", 288): "persistence 48 h", ("hold_rows", 432): "alert cooldown 3 days", ("hold_rows", 1008): "alert cooldown 7 days",
}


def channel_reliability(nb_metrics: dict) -> dict:
    """A channel is 'reliable' when the normal-behaviour model explains it well on healthy data (no event data used)."""
    out = {}
    for ch, r in nb_metrics["channels"].items():
        oof, val = r["out_of_fold"]["r2"], r["validation"][next(iter(r["validation"]))]["r2"]
        out[ch] = {"oof_r2": oof, "forward_validation_r2": val, "reliable": bool(min(oof or 0, val or 0) >= RELIABLE_MIN_R2)}
    return out


def regime_stats(scored: pd.DataFrame, chans: list, rated: dict, base_stats: dict) -> dict:
    """Per turbine / channel: [bias, sigma] of the healthy out-of-fold residual in each load bin."""
    h = scored[scored["fit_eligible"] & scored["is_normal"]]
    out = {}
    for a, d in h.groupby("asset_id"):
        b = evd.load_bin(d["power"].to_numpy(dtype=np.float64), rated[str(a)])
        out[str(a)] = {}
        for ch in chans:
            r = d[f"resid_{ch}"].to_numpy(dtype=np.float64)
            st = base_stats["assets"].get(str(a), {}).get(ch) or base_stats["pooled"][ch]
            tab = []
            for k in range(4):
                x = r[(b == k) & ~np.isnan(r)]
                if len(x) >= 300:
                    med = float(np.median(x))
                    tab.append([med, max(float(1.4826 * np.median(np.abs(x - med))), 0.25 * float(st["sigma"]))])
                else:
                    tab.append([0.0, float(st["sigma"])])
            out[str(a)][ch] = tab
    return out


class FarmData:
    def __init__(self, farm: str, scored: pd.DataFrame, nb_dir: Path, events: pd.DataFrame):
        self.farm, self.cfg = farm, FARMS[farm]
        self.chans = list(self.cfg["channels"])
        self.stats = json.loads((nb_dir / "residual_stats.json").read_text())
        curves = json.loads((ARTIFACTS / "preprocessing" / f"curves_farm_{farm}.json").read_text())
        self.rated = {a: float(c["rated_power_p99.5"]) for a, c in curves.items()}
        self.reliability = channel_reliability(json.loads((nb_dir / "metrics.json").read_text()))
        self.reliable = {c: self.reliability[c]["reliable"] for c in self.chans}
        self.bearing = {c: bool(self.cfg["channels"][c]["bearing"]) for c in self.chans}
        self.regime = regime_stats(scored, self.chans, self.rated, self.stats)
        self.events = events
        self.series = {}
        for sid, d in scored.groupby("series", sort=True):
            d = d.sort_values("ts")
            idx = pd.date_range(d["ts"].iloc[0], d["ts"].iloc[-1], freq="10min")
            g = d.set_index("ts").reindex(idx)
            for c in ("fit_eligible", "is_normal", "operating"):
                g[c] = g[c].fillna(False).astype(bool)
            g.attrs["asset"] = str(int(d["asset_id"].iloc[0]))
            self.series[sid] = g
        # normal events whose window overlaps an anomaly window of the same turbine are not counted as false alarms
        ev = events
        self.contested = set()
        for e in ev[ev.label == "normal"].itertuples():
            o = ev[(ev.label == "anomaly") & (ev.series == e.series) & (ev.pred_start <= e.pred_end) & (e.pred_start <= ev.pred_end)]
            if len(o):
                self.contested.add(int(e.event_id))

    def st(self, asset: str, ch: str) -> dict:
        s = dict(self.stats["assets"].get(asset, {}).get(ch) or self.stats["pooled"][ch])
        s["regime"] = self.regime.get(asset, {}).get(ch)
        return s


def compute_scores(fd: FarmData, design: dict, norm: dict | None = None) -> dict:
    """Per series: persistent yellow score p, persistent red score pr, healthy mask. Also returns the normalisers."""
    T, healthy = {}, {}
    for sid, g in fd.series.items():
        a = g.attrs["asset"]
        healthy[sid] = (g["fit_eligible"] & g["is_normal"]).to_numpy()
        T[sid] = {ch: evd.statistic(evd.scaled_residual(g, ch, design, fd.st(a, ch), fd.rated[a]), design) for ch in fd.chans}
    if norm is None:
        norm = {"pooled": {}, "series": {sid: {} for sid in fd.series}}
        for ch in fd.chans:
            allv = np.concatenate([T[sid][ch][healthy[sid]] for sid in fd.series])
            allv = allv[~np.isnan(allv)]
            norm["pooled"][ch] = max(float(np.quantile(allv, 0.99)) if len(allv) else 1.0, 1e-6)
            for sid in fd.series:
                v = T[sid][ch][healthy[sid]]
                v = v[~np.isnan(v)]
                norm["series"][sid][ch] = max(float(np.quantile(v, 0.99)), 1e-6) if len(v) >= 500 else norm["pooled"][ch]
    out = {}
    for sid in fd.series:
        E = {ch: T[sid][ch] / norm["series"].get(sid, {}).get(ch, norm["pooled"][ch]) for ch in fd.chans}
        score, red, lead = evd.aggregate(E, design, fd.reliable, fd.bearing)
        out[sid] = {"p": evd.persistent(score, int(design["persist_rows"])), "pr": evd.persistent(red, int(design.get("red_persist_rows", 144))),
                    "healthy": healthy[sid], "lead": lead, "score": score}
    return {"series": out, "norm": norm}


def scores_from_columns(fd: FarmData, design: dict) -> dict:
    """Same structure as compute_scores, but from the s_evidence columns written by the serving engine."""
    idx = {c: i for i, c in enumerate(fd.chans)}
    out = {}
    for sid, g in fd.series.items():
        score = g["s_evidence"].to_numpy(dtype=np.float64)
        out[sid] = {"p": evd.persistent(score, int(design["persist_rows"])), "score": score,
                    "pr": evd.persistent(g["s_evidence_red"].to_numpy(dtype=np.float64), int(design.get("red_persist_rows", 144))),
                    "healthy": (g["fit_eligible"] & g["is_normal"]).to_numpy(), "lead": g["lead_channel"].map(idx).fillna(-1).to_numpy(dtype=int)}
    return {"series": out}


def healthy_rate(sc: dict, key: str, thr: float, design: dict, exclude: str | None = None) -> tuple[int, float]:
    n, years = 0, 0.0
    for sid, s in sc["series"].items():
        if sid == exclude:
            continue
        ph = np.where(s["healthy"], s[key], np.nan)
        st = evd.hysteresis(ph, thr, design["exit_factor"] * thr, int(design["hold_rows"]))
        n += evd.onsets(st, s["healthy"])
        years += float((~np.isnan(ph)).sum()) / 6.0 / 8760.0
    return n, years


def calibrate(sc: dict, key: str, budget: float, design: dict, exclude: str | None = None) -> dict:
    """Lowest threshold whose healthy-timeline alert-onset rate stays <= budget for it and every higher threshold."""
    vals = np.concatenate([s[key][s["healthy"]] for sid, s in sc["series"].items() if sid != exclude])
    vals = vals[~np.isnan(vals)]
    if len(vals) == 0:
        return {"threshold": float("inf"), "onsets": 0, "turbine_years": 0.0, "rate": None}
    grid = np.unique(np.quantile(vals, np.r_[np.linspace(0.80, 0.99, 39), np.linspace(0.991, 0.9999, 30), 1.0]))[::-1]
    best = None
    for thr in grid:
        thr = float(thr) * (1.0 + 1e-9)
        n, yrs = healthy_rate(sc, key, thr, design, exclude)
        if yrs > 0 and n / yrs <= budget:
            best = {"threshold": thr, "onsets": n, "turbine_years": yrs, "rate": n / yrs}
        else:
            break
    if best is None:  # even the maximum is over budget: sit just above the healthy maximum
        thr = float(vals.max()) * 1.001
        n, yrs = healthy_rate(sc, key, thr, design, exclude)
        best = {"threshold": thr, "onsets": n, "turbine_years": yrs, "rate": n / yrs if yrs else None}
    return best


def levels_from_column(fd: FarmData) -> dict:
    """Alert level per regular-grid row taken from an already scored frame (e.g. the phase-1 baseline)."""
    return {sid: g["level"].ffill().fillna(0).to_numpy(dtype=int) for sid, g in fd.series.items()}


def healthy_onsets_from_levels(fd: FarmData, levels: dict) -> dict:
    """Alert onsets on the healthy timeline (fit-eligible, normal status) for precomputed levels."""
    out = {"yellow_or_red_onsets": 0, "red_onsets": 0, "turbine_years": 0.0}
    for sid, g in fd.series.items():
        h = (g["fit_eligible"] & g["is_normal"]).to_numpy()
        lv = levels[sid]
        out["yellow_or_red_onsets"] += evd.onsets(lv >= 1, h)
        out["red_onsets"] += evd.onsets(lv >= 2, h)
        out["turbine_years"] += float(h.sum()) / 6.0 / 8760.0
    y = out["turbine_years"]
    out["alerts_per_turbine_year"] = out["yellow_or_red_onsets"] / y if y else None
    out["critical_alerts_per_turbine_year"] = out["red_onsets"] / y if y else None
    return out


def evaluate_events(fd: FarmData, sc: dict | None, design: dict | None, ty, tr, events: pd.DataFrame, levels: dict | None = None, healthy_median: float = 0.0) -> dict:
    """ty / tr: float or {series: float} (leave-one-turbine-out thresholds). With `levels`, precomputed alert levels
    are evaluated instead (used to re-score the phase-1 baseline with exactly the same event accounting)."""
    per, leads = {}, []
    tp = fn = fp = fa = red_fp = 0
    normal_hours = 0.0
    for e in events.itertuples():
        g = fd.series[e.series]
        if levels is not None:
            lvl, y, s = levels[e.series], float("nan"), {"lead": np.full(len(g), -1), "p": np.full(len(g), np.nan), "pr": np.full(len(g), np.nan)}
            if "risk_index" in g:
                s["ri"] = g["risk_index"].to_numpy(dtype=np.float64)
        else:
            s = sc["series"][e.series]
            y = ty[e.series] if isinstance(ty, dict) else ty
            r = tr[e.series] if isinstance(tr, dict) else tr
            ys = evd.hysteresis(s["p"], y, design["exit_factor"] * y, int(design["hold_rows"]))
            rs = evd.hysteresis(s["pr"], r, design["exit_factor"] * r, int(design["hold_rows"])) if np.isfinite(r) else np.zeros(len(ys), bool)
            lvl = np.where(rs, 2, np.where(ys, 1, 0))
            s = {**s, "ri": evd.risk_index(s["p"], s["pr"], lvl, {"yellow": y, "red": r, "healthy_median": healthy_median})}
        ts = g.index.to_numpy()
        w = (ts >= np.datetime64(e.pred_start)) & (ts <= np.datetime64(e.pred_end))
        wl, wt = lvl[w], ts[w]
        raised, red_i = np.nonzero(wl >= 1)[0], np.nonzero(wl >= 2)[0]
        if e.label == "anomaly":  # alerts that only start after the labelled event has ended are misses
            raised, red_i = raised[wt[raised] <= np.datetime64(e.event_end)], red_i[wt[red_i] <= np.datetime64(e.event_end)]
        det = len(raised) > 0
        lead_ch = fd.chans[int(s["lead"][w][raised[0]])] if det and s["lead"][w][raised[0]] >= 0 else None
        rec = {"label": e.label, "asset_id": int(e.asset_id), "description": e.description, "bearing_event": bool(e.bearing), "detected": bool(det), "reached_red": bool(len(red_i)),
               "first_alert": str(wt[raised[0]]) if det else None, "first_red": str(wt[red_i[0]]) if len(red_i) else None, "leading_channel_at_first_alert": lead_ch,
               "max_score_over_yellow": float(np.nanmax(s["p"][w]) / y) if np.isfinite(y) and (~np.isnan(s["p"][w])).any() else None,
               "max_risk_index": float(np.nanmax(s["ri"][w])) if "ri" in s and (~np.isnan(s["ri"][w])).any() else None}
        if e.label == "anomaly":
            tp += det; fn += (not det)
            if det:
                lead = float((np.datetime64(e.event_end) - wt[raised[0]]) / np.timedelta64(1, "h"))
                rec["lead_time_hours_before_event_end"] = lead
                rec["alert_before_labelled_event_start"] = bool(wt[raised[0]] < np.datetime64(e.event_start))
                leads.append(lead)
        else:
            rec["contested_overlaps_anomaly_window"] = int(e.event_id) in fd.contested
            on = np.zeros(len(wl), bool)
            if len(wl):
                on[0] = wl[0] >= 1
                on[1:] = (wl[1:] >= 1) & (wl[:-1] == 0)
            rec["alert_onsets"] = int(on.sum())
            if not rec["contested_overlaps_anomaly_window"]:
                fp += det; fa += int(on.sum()); red_fp += bool(len(red_i))
                normal_hours += float(w.sum()) / 6.0
        per[int(e.event_id)] = rec
    an = [r for r in per.values() if r["label"] == "anomaly"]
    b = [r for r in an if r["bearing_event"]]
    return {"n_anomaly_events": len(an), "n_bearing_events": len(b), "n_normal_events": sum(1 for r in per.values() if r["label"] == "normal"),
            "event_recall": tp / (tp + fn) if (tp + fn) else None, "red_on_normal_events": int(red_fp), "n_normal_events_counted": sum(1 for r in per.values() if r["label"] == "normal" and not r["contested_overlaps_anomaly_window"]),
            "n_normal_events_contested": sum(1 for r in per.values() if r["label"] == "normal" and r["contested_overlaps_anomaly_window"]),
            "anomaly_detected": int(tp), "bearing_detected": sum(1 for r in b if r["detected"]), "event_detection_rate": tp / (tp + fn) if (tp + fn) else None,
            "bearing_detection_rate": (sum(1 for r in b if r["detected"]) / len(b)) if b else None,
            "event_precision": tp / (tp + fp) if (tp + fp) else None, "normal_windows_with_alert": int(fp), "false_alarm_onsets_in_normal_windows": int(fa),
            "normal_window_turbine_hours": normal_hours, "false_alarms_per_turbine_year": fa / normal_hours * 8760 if normal_hours else None,
            "false_critical_alerts_normal_windows": int(red_fp), "red_on_anomaly_events": sum(1 for r in an if r["reached_red"]),
            "red_on_bearing_events": sum(1 for r in b if r["reached_red"]),
            "median_lead_time_hours": float(np.median(leads)) if leads else None, "mean_lead_time_hours": float(np.mean(leads)) if leads else None, "per_event": per}


def pooled(results: dict) -> dict:
    """Pool event counts over farms."""
    k = ("n_anomaly_events", "n_bearing_events", "n_normal_events_counted", "anomaly_detected", "bearing_detected", "normal_windows_with_alert",
         "false_alarm_onsets_in_normal_windows", "normal_window_turbine_hours", "false_critical_alerts_normal_windows", "red_on_anomaly_events", "red_on_bearing_events")
    out = {x: sum(r[x] for r in results.values()) for x in k}
    leads = [e["lead_time_hours_before_event_end"] for r in results.values() for e in r["per_event"].values() if e.get("lead_time_hours_before_event_end") is not None]
    out["median_lead_time_hours"] = float(np.median(leads)) if leads else None
    out["false_alarms_per_turbine_year"] = out["false_alarm_onsets_in_normal_windows"] / out["normal_window_turbine_hours"] * 8760 if out["normal_window_turbine_hours"] else None
    return out


def rank_key(p: dict) -> tuple:
    return (p["bearing_detected"], p["anomaly_detected"], -p["false_alarm_onsets_in_normal_windows"], p["median_lead_time_hours"] or 0.0)


def run_design(farms: dict, design: dict, budget: float, part: str = "validation", detail: bool = False) -> dict:
    res, cal = {}, {}
    for f, fd in farms.items():
        sc = compute_scores(fd, design)
        y = calibrate(sc, "p", budget, design)
        r = calibrate(sc, "pr", RED_BUDGET, design)
        ev = fd.events[fd.events.partition == part]
        res[f] = evaluate_events(fd, sc, design, y["threshold"], r["threshold"], ev)
        cal[f] = {"yellow": y, "red": r}
        if not detail:
            res[f] = {**res[f], "per_event": res[f]["per_event"]}
    return {"design": dict(design), "budget": budget, "pooled": pooled(res), "by_farm": res, "calibration": cal}


def slim(r: dict) -> dict:
    return {"design": r["design"], "budget": r["budget"], "pooled": r["pooled"],
            "by_farm": {f: {k: v for k, v in x.items() if k != "per_event"} for f, x in r["by_farm"].items()},
            "healthy_calibration": {f: {k: {kk: vv for kk, vv in c.items()} for k, c in x.items()} for f, x in r["calibration"].items()}}


def load_farm_data(farm: str, scored_path: Path | None = None, nb_dir: Path | None = None) -> FarmData:
    scored = pd.read_parquet(scored_path or GOLD / f"care_farm_{farm}_scored.parquet")
    piw = GOLD / f"care_farm_{farm}_piw.parquet"
    if piw.exists() and not any(c.startswith("piw_") for c in scored.columns):
        scored = scored.merge(pd.read_parquet(piw), on=["series", "ts"], how="left")
    return FarmData(farm, scored, nb_dir or ARTIFACTS / "normal_behavior" / f"farm_{farm}", event_partitions(farm, save=False))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--farms", nargs="*", default=["A", "B"])
    ap.add_argument("--out", default=str(ARTIFACTS / "anomaly_detector" / "alert_design.json"))
    a = ap.parse_args()
    t0 = time.time()
    farms = {f: load_farm_data(f) for f in a.farms}
    has_piw = all("piw_" + fd.chans[0] in next(iter(fd.series.values())).columns for fd in farms.values())
    alts = {k: [v for v in vs if not (k == "scale" and v == "quantile" and not has_piw)] for k, vs in ALTERNATIVES.items()}

    def show(tag, r):
        p = r["pooled"]
        print(f"  {tag:58s} bearing {p['bearing_detected']}/{p['n_bearing_events']} anomalies {p['anomaly_detected']}/{p['n_anomaly_events']} "
              f"normal windows alerted {p['normal_windows_with_alert']}/{p['n_normal_events_counted']} onsets {p['false_alarm_onsets_in_normal_windows']} "
              f"median lead {p['median_lead_time_hours'] and round(p['median_lead_time_hours'])} h", flush=True)

    base = run_design(farms, evd.BASELINE_DESIGN, SELECT_BUDGET)
    show("phase-1 logic at matched budget", base)
    singles = {}
    for dim, vals in alts.items():
        for v in vals:
            r = run_design(farms, {**evd.BASELINE_DESIGN, dim: v}, SELECT_BUDGET)
            singles[f"{dim}={v}"] = r
            show(TECHNIQUE_NAMES[(dim, v)], r)
    # greedy forward combination
    cur, cur_r, path = dict(evd.BASELINE_DESIGN), base, []
    for _ in range(len(alts)):
        best = None
        for dim, vals in alts.items():
            for v in vals:
                if cur[dim] == v:
                    continue
                r = singles[f"{dim}={v}"] if cur == evd.BASELINE_DESIGN else run_design(farms, {**cur, dim: v}, SELECT_BUDGET)
                if rank_key(r["pooled"]) > rank_key(cur_r["pooled"]) and (best is None or rank_key(r["pooled"]) > rank_key(best[2]["pooled"])):
                    best = (dim, v, r)
        if best is None:
            break
        cur[best[0]] = best[1]
        cur_r = best[2]
        path.append({"added": TECHNIQUE_NAMES[(best[0], best[1])], "change": {best[0]: best[1]}, **slim(best[2])})
        show("+ " + TECHNIQUE_NAMES[(best[0], best[1])], best[2])
    # operating point
    by_budget = {b: run_design(farms, cur, b) for b in BUDGETS}
    max_b = by_budget[max(BUDGETS)]["pooled"]["bearing_detected"]
    budget = min(b for b in BUDGETS if by_budget[b]["pooled"]["bearing_detected"] >= max_b)
    for b in BUDGETS:
        show(f"selected design at budget {b:g}/turbine-year" + ("  <== chosen" if b == budget else ""), by_budget[b])
    base_by_budget = {b: run_design(farms, evd.BASELINE_DESIGN, b) for b in BUDGETS}
    # leave-one-turbine-out threshold calibration (validation events)
    loto = {}
    for f, fd in farms.items():
        sc = compute_scores(fd, cur)
        ty = {sid: calibrate(sc, "p", budget, cur, exclude=sid)["threshold"] for sid in fd.series}
        tr = {sid: calibrate(sc, "pr", RED_BUDGET, cur, exclude=sid)["threshold"] for sid in fd.series}
        loto[f] = evaluate_events(fd, sc, cur, ty, tr, fd.events[fd.events.partition == "validation"])
    final = by_budget[budget]
    out = {
        "protocol": __doc__.split("Output:")[0].strip(), "selection_budget_per_turbine_year": SELECT_BUDGET, "red_budget_per_turbine_year": RED_BUDGET,
        "reliable_min_r2": RELIABLE_MIN_R2, "channel_reliability": {f: fd.reliability for f, fd in farms.items()},
        "contested_normal_events": {f: sorted(fd.contested) for f, fd in farms.items()},
        "baseline_design": evd.BASELINE_DESIGN, "phase1_logic_at_matched_budget": slim(base),
        "individual_techniques": {TECHNIQUE_NAMES[(k.split("=")[0], int(k.split("=")[1]) if k.split("=")[1].isdigit() else k.split("=")[1])]: slim(r) for k, r in singles.items()},
        "greedy_path": path, "selected_design": cur, "selected_budget_per_turbine_year": budget,
        "operating_points_selected_design": {str(b): slim(r) for b, r in by_budget.items()},
        "operating_points_phase1_logic": {str(b): slim(r) for b, r in base_by_budget.items()},
        "validation_result_selected": {"pooled": final["pooled"], "by_farm": final["by_farm"], "healthy_calibration": final["calibration"]},
        "leave_one_turbine_out_validation": {"pooled": pooled(loto), "by_farm": loto},
        "quantile_scaling_evaluated": has_piw, "seconds": round(time.time() - t0, 1),
    }
    dump(out, Path(a.out))
    show("leave-one-turbine-out thresholds (validation)", {"pooled": pooled(loto)})
    print(f"  selected design: {cur}  budget {budget:g}/turbine-year  ({out['seconds']} s)", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
