"""Shared training utilities: leakage-safe event partitions and evaluation metrics (incl. a CARE-score implementation)."""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from ml.common import SEED, SILVER, VALIDATION

BEARING_WORDS = ("bearing",)
CRITICALITY_THRESHOLD = 72  # CARE paper: an event counts as detected when the criticality counter reaches 72


def load_events(farm: str) -> pd.DataFrame:
    return pd.read_parquet(SILVER / f"care_farm_{farm}_events.parquet")


def is_bearing_event(desc) -> bool:
    return isinstance(desc, str) and any(w in desc.lower() for w in BEARING_WORDS)


def event_partitions(farm: str, save: bool = True) -> pd.DataFrame:
    """Assign every CARE event to `validation` (threshold calibration / model selection) or `test` (final, untouched).

    Leakage rules:
      * events of the same turbine whose prediction windows overlap describe the same physical episode and are kept
        in ONE group (e.g. Farm A events 51 and 72 on asset 21) — a group never straddles partitions;
      * the split is stratified by (anomaly-with-bearing, other anomaly, normal) and is deterministic (seed 42);
      * model fitting never sees any prediction-window row of either partition (see `fit_eligible` in Silver).
    """
    ev = load_events(farm).sort_values("event_id").reset_index(drop=True)
    parent = list(range(len(ev)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(ev)):
        for j in range(i + 1, len(ev)):
            a, b = ev.iloc[i], ev.iloc[j]
            if a.asset_id == b.asset_id and a.pred_start <= b.pred_end and b.pred_start <= a.pred_end:
                parent[find(i)] = find(j)
    ev["group"] = [find(i) for i in range(len(ev))]
    ev["bearing"] = ev["description"].map(is_bearing_event)
    g = ev.groupby("group").agg(anomaly=("label", lambda s: (s == "anomaly").any()), bearing=("bearing", "any"), first=("event_id", "min")).reset_index()
    g["stratum"] = np.where(g.bearing, "bearing_anomaly", np.where(g.anomaly, "other_anomaly", "normal"))
    rng = np.random.RandomState(SEED)
    part = {}
    for _, sub in g.sort_values("first").groupby("stratum"):
        order = rng.permutation(len(sub))
        for k, idx in enumerate(order):
            part[int(sub.iloc[idx]["group"])] = "validation" if k % 2 == 0 else "test"
    ev["partition"] = ev["group"].map(part)
    if save:
        VALIDATION.mkdir(parents=True, exist_ok=True)
        cols = ["farm", "event_id", "asset_id", "series", "label", "description", "bearing", "group", "partition", "pred_start", "pred_end", "event_start", "event_end", "offset_minutes"]
        (VALIDATION / f"partitions_farm_{farm}.json").write_text(ev[cols].to_json(orient="records", date_format="iso", indent=1), encoding="utf-8")
    return ev


def regression_metrics(y, p) -> dict:
    y, p = np.asarray(y, float), np.asarray(p, float)
    m = ~(np.isnan(y) | np.isnan(p))
    y, p = y[m], p[m]
    if len(y) == 0:
        return {"n": 0, "mae": None, "rmse": None, "r2": None, "bias": None}
    e = p - y
    ss = float(((y - y.mean()) ** 2).sum())
    return {"n": int(len(y)), "mae": float(np.abs(e).mean()), "rmse": float(np.sqrt((e ** 2).mean())),
            "r2": float(1 - (e ** 2).sum() / ss) if ss > 0 else None, "bias": float(e.mean())}


def fbeta(tp: float, fp: float, fn: float, beta: float = 0.5) -> float:
    b2 = beta * beta
    den = (1 + b2) * tp + b2 * fn + fp
    return float((1 + b2) * tp / den) if den > 0 else 0.0


def criticality(pred: np.ndarray, evidence: np.ndarray) -> np.ndarray:
    """CARE criticality counter: +1 for an anomalous point, -1 (floor 0) for a normal point, unchanged without evidence."""
    out = np.zeros(len(pred), dtype=np.int32)
    c = 0
    for i in range(len(pred)):
        if evidence[i]:
            c = c + 1 if pred[i] else max(c - 1, 0)
        out[i] = c
    return out


def care_score(windows: dict, tau: float) -> dict:
    """CARE score (Gück et al., Data 2024, 9(12):138) re-implemented from the paper's definition.

    windows: {event_id: {"label", "ts", "score", "event_start", "event_end"}} — prediction-window rows only;
             rows without evidence (non-normal status) have score NaN and are ignored, as in the benchmark.
      Coverage    F0.5 point-wise inside anomaly datasets (truth = inside [event_start, event_end])
      Accuracy    TN / (TN + FP) point-wise inside normal datasets
      Reliability event-wise F0.5; an event is "detected" when the criticality counter reaches 72
      Earliness   weighted score: weight 1 in the first half of the event, falling linearly to 0 at the event end
      CARE        = Accuracy if Accuracy < 0.5; 0 if no anomaly event detected; else (Cov + WS + Rel + 2·Acc) / 5
    This is our implementation, not the authors' reference code; see docs/MODEL_EVALUATION.md.
    """
    cov, ws, acc = [], [], []
    tp = fp = fn = 0
    per_event = {}
    for eid, w in windows.items():
        s = np.asarray(w["score"], float)
        ev = ~np.isnan(s)
        pred = np.where(ev, s >= tau, False)
        crit = criticality(pred, ev)
        detected = bool(crit.max() >= CRITICALITY_THRESHOLD) if len(crit) else False
        ts = pd.to_datetime(w["ts"])
        if w["label"] == "anomaly":
            truth = np.asarray((ts >= w["event_start"]) & (ts <= w["event_end"]))
            a = int((pred & truth & ev).sum()); b = int((pred & ~truth & ev).sum()); c = int((~pred & truth & ev).sum())
            f = fbeta(a, b, c)
            cov.append(f)
            # earliness weights over the event span
            span = max((w["event_end"] - w["event_start"]).total_seconds(), 1.0)
            pos = np.clip(np.asarray((ts - w["event_start"]).total_seconds()) / span, 0, 1)
            wt = np.where(pos <= 0.5, 1.0, 2.0 * (1.0 - pos)) * (truth & ev)
            ws_e = float((wt * pred).sum() / wt.sum()) if wt.sum() > 0 else 0.0
            ws.append(ws_e)
            tp += detected; fn += (not detected)
            first = int(np.argmax(crit >= CRITICALITY_THRESHOLD)) if detected else None
            per_event[int(eid)] = {"label": "anomaly", "coverage_f05": f, "weighted_score": ws_e, "detected": detected, "max_criticality": int(crit.max()) if len(crit) else 0,
                                   "first_detection": None if first is None else str(ts[first]),
                                   "lead_time_hours": None if first is None else float((w["event_end"] - ts[first]).total_seconds() / 3600)}
        else:
            n_ev = int(ev.sum())
            a_ = float(1 - (pred & ev).sum() / n_ev) if n_ev else 1.0
            acc.append(a_)
            fp += detected
            per_event[int(eid)] = {"label": "normal", "accuracy": a_, "detected": detected, "max_criticality": int(crit.max()) if len(crit) else 0}
    coverage = float(np.mean(cov)) if cov else 0.0
    earliness = float(np.mean(ws)) if ws else 0.0
    accuracy = float(np.mean(acc)) if acc else 1.0
    reliability = fbeta(tp, fp, fn)
    if accuracy < 0.5:
        care = accuracy
    elif tp == 0:
        care = 0.0
    else:
        care = (coverage + earliness + reliability + 2 * accuracy) / 5
    return {"care": float(care), "coverage": coverage, "accuracy": accuracy, "reliability": reliability, "earliness": earliness,
            "event_tp": int(tp), "event_fp": int(fp), "event_fn": int(fn), "n_anomaly_events": len(cov), "n_normal_events": len(acc), "tau": float(tau),
            "per_event": per_event}


def windows_for(scored: pd.DataFrame, events: pd.DataFrame, col: str) -> dict:
    """Slice the scored frame into per-event prediction windows for `care_score`."""
    out = {}
    by_asset = {a: d.sort_values("ts") for a, d in scored.groupby("series")}
    for e in events.itertuples():
        d = by_asset[e.series]
        w = d[(d["ts"] >= e.pred_start) & (d["ts"] <= e.pred_end)]
        out[int(e.event_id)] = {"label": e.label, "ts": w["ts"].to_numpy(), "score": w[col].to_numpy(dtype=float),
                                "event_start": e.event_start, "event_end": e.event_end, "asset_id": int(e.asset_id)}
    return out


def dump(obj, path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=1, default=_json), encoding="utf-8")


def _json(o):
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating,)):
        return None if np.isnan(o) else float(o)
    if isinstance(o, (np.bool_,)):
        return bool(o)
    if isinstance(o, (pd.Timestamp, np.datetime64)):
        return str(o)
    if isinstance(o, np.ndarray):
        return o.tolist()
    return str(o)
