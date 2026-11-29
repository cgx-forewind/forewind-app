"""Build the historical replay pack used by the backend demo (real dataset values only).

    python ml/inference/build_replay.py

For every selected CARE event the pack stores the Gold FEATURE rows (real sensor readings + causal features, no
model outputs) of all turbines of that farm from 10 days before the prediction window to 8 days after it.
The backend runs the trained models on these rows itself. Scenario events are chosen from the evaluation results:
events the frozen models genuinely detected (TEST partition preferred) — never hand-edited scores.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ml.common import ARTIFACTS, FARMS, SERVED_FARMS, GOLD, NBM_FEATURES, turbine_id  # noqa: E402
from ml.training.lib import dump, event_partitions  # noqa: E402

CONTEXT_BEFORE = pd.Timedelta(days=10)
CONTEXT_AFTER = pd.Timedelta(days=8)


def _candidates() -> pd.DataFrame:
    rows = []
    for farm in SERVED_FARMS:
        mp = ARTIFACTS / "anomaly_detector" / f"farm_{farm}" / "metrics.json"
        if not mp.exists():
            continue
        m = json.loads(mp.read_text(encoding="utf-8"))
        parts = event_partitions(farm, save=False).set_index("event_id")
        for part in ("validation", "test"):
            for eid, r in m["operational_alerts"][part]["per_event"].items():
                e = parts.loc[int(eid)]
                rows.append({"farm": farm, "event_id": int(eid), "partition": part, "label": r["label"], "asset_id": int(e.asset_id),
                             "description": e.description if isinstance(e.description, str) else None, "bearing": bool(e.bearing), "detected": r["detected"], "reached_red": r["reached_red"],
                             "max_risk_index": r["max_risk_index"], "lead_h": r.get("lead_time_hours_before_event_end"),
                             "early": r.get("alert_before_labelled_event_start"),
                             "pred_start": e.pred_start, "pred_end": e.pred_end, "event_start": e.event_start, "event_end": e.event_end})
    return pd.DataFrame(rows)


def _pick(c: pd.DataFrame, mask, sort_cols, ascending) -> dict | None:
    d = c[mask]
    if d.empty:
        return None
    d = d.assign(_test=(d.partition == "test").astype(int))
    if "early" in sort_cols:  # an alert raised inside the labelled event beats one that was already active before it
        d = d.assign(_useful=(d["lead_h"].fillna(0) >= 24).astype(int))  # at least a day of warning before the labelled event end
        d = d.sort_values(["early", "_useful", "_test", *[c for c in sort_cols if c != "early"]], ascending=[True, False, False, *[a for c, a in zip(sort_cols, ascending) if c != "early"]]).drop(columns=["_useful"])
    else:
        d = d.sort_values(["_test", *sort_cols], ascending=[False, *ascending])
    row = d.iloc[0].drop(labels=["_test"]).to_dict()
    return {k: (None if isinstance(v, float) and v != v else v) for k, v in row.items()}  # NaN -> None


def main() -> int:
    c = _candidates()
    if c.empty:
        print("  replay pack skipped — no evaluation results")
        return 1
    an, no = c.label == "anomaly", c.label == "normal"
    picks = {
        "healthy": _pick(c, no & ~c.detected, ["max_risk_index"], [True]),
        "yellow": _pick(c, an & c.detected & ~c.reached_red, ["bearing", "early", "lead_h"], [False, True, False]) or _pick(c, an & c.detected, ["bearing", "early", "lead_h"], [False, True, False]),
        "red": _pick(c, an & c.reached_red, ["bearing", "max_risk_index"], [False, False]),
    }
    out_dir = ARTIFACTS / "replay"
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.parquet"):
        old.unlink()
    scenarios, cache = [], {}
    for kind, p in picks.items():
        if p is None:
            scenarios.append({"id": kind, "available": False, "reason": f"no {kind} event is supported by the evaluated model outputs"})
            continue
        farm = p["farm"]
        if farm not in cache:
            cache[farm] = pd.read_parquet(GOLD / f"care_farm_{farm}_features.parquet")
        g = cache[farm]
        t0, t1 = p["pred_start"] - CONTEXT_BEFORE, p["pred_end"] + CONTEXT_AFTER
        # Focus turbine: its own dataset rows. Other turbines of the farm ("fleet context"): rows of the same clock when
        # they cover the window; otherwise that turbine's own NORMAL-operation dataset, time-aligned to the focus window.
        # CARE time stamps are anonymised per dataset, so cross-turbine simultaneity is approximate / not real — labelled.
        ev_all = event_partitions(farm, save=False)
        parts, context = [], {}
        need = (t1 - t0) / pd.Timedelta(minutes=10)
        for asset, ga in g.groupby("asset_id"):
            same = ga[(ga.ts >= t0) & (ga.ts <= t1)]
            if int(asset) == int(p["asset_id"]) or len(same) >= 0.5 * need:
                parts.append(same.assign(ts_source=same["ts"].astype(str)))
                context[turbine_id(farm, asset)] = "focus" if int(asset) == int(p["asset_id"]) else "same_clock"
                continue
            normals = ev_all[(ev_all.asset_id == asset) & (ev_all.label == "normal")]
            if normals.empty:
                continue
            e = normals.assign(_len=normals.pred_end - normals.pred_start, _t=(normals.partition == "test")).sort_values(["_t", "_len"], ascending=False).iloc[0]
            shift = p["pred_start"] - e.pred_start
            o = ga[(ga.ts >= e.pred_start - CONTEXT_BEFORE) & (ga.ts <= e.pred_end + CONTEXT_AFTER)]
            o = o.assign(ts_source=o["ts"].astype(str), ts=o["ts"] + shift)
            parts.append(o[(o.ts >= t0) & (o.ts <= t1)])
            context[turbine_id(farm, asset)] = f"aligned_normal_event_{int(e.event_id)}"
        w = pd.concat(parts, ignore_index=True).sort_values(["asset_id", "ts"]).drop_duplicates(["asset_id", "ts"])
        cols = ["farm", "asset_id", "ts", "ts_source", "status_type_id", "is_normal", "operating", "wind", "gust", "power", "rotor_rpm", "gen_rpm", "ambient",
                *FARMS[farm]["channels"], *[f for f in NBM_FEATURES if f not in ("wind", "power", "rotor_rpm", "gen_rpm", "ambient")]]
        name = f"farm_{farm}_event_{p['event_id']}.parquet"
        w[cols].to_parquet(out_dir / name, index=False)
        scenarios.append({
            "id": kind, "available": True, "file": name, "farm": farm, "site": FARMS[farm]["site"], "event_id": int(p["event_id"]),
            "focus_asset_id": int(p["asset_id"]), "focus_turbine_id": turbine_id(farm, p["asset_id"]),
            "care_label": p["label"], "care_description": p["description"], "bearing_event": bool(p["bearing"]), "partition": p["partition"],
            "source_window": [str(p["pred_start"]), str(p["pred_end"])], "labelled_event": [str(p["event_start"]), str(p["event_end"])],
            "pack_range": [str(w.ts.min()), str(w.ts.max())], "rows": int(len(w)), "turbines": sorted(turbine_id(farm, a) for a in w.asset_id.unique()),
            "offline_evaluation": {"detected": bool(p["detected"]), "reached_red": bool(p["reached_red"]), "max_risk_index": p["max_risk_index"],
                                   "lead_time_hours_before_event_end": p["lead_h"], "alert_before_labelled_event_start": p["early"]},
            "fleet_context": context,
            "fleet_context_note": "focus = the event's own dataset; same_clock = other turbine rows carrying the same (anonymised) clock; aligned_normal_event_<id> = that turbine's own normal-operation dataset shifted to the focus window. Cross-turbine simultaneity is approximate.",
            "partition_note": ("held-out TEST event: never used for fitting or calibration" if p["partition"] == "test" else "VALIDATION event: not used for fitting, but its score WAS used to calibrate thresholds — not independent evidence of detection"),
            "data_note": "Sensor values are real CARE to Compare records (CC BY-SA 4.0). Forecast prices, technicians and maintenance outcomes in the demo are synthetic.",
        })
        print(f"  replay {kind:8s}: farm {farm} event {p['event_id']} ({p['description'] or 'normal operation'}) [{p['partition']}] rows={len(w):,}", flush=True)
    dump({"scenarios": scenarios, "selection_rule": "healthy = normal event without alert; yellow = detected anomaly not reaching red; red = anomaly reaching red; "
                                                    "TEST-partition events preferred, bearing events preferred; chosen from frozen-model evaluation results",
          "candidates": json.loads(c.to_json(orient="records", date_format="iso"))}, out_dir / "catalog.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
