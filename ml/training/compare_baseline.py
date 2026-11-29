"""Phase 2 — baseline-versus-improved comparison.

    python ml/training/compare_baseline.py

Baseline = phase-1 artifacts preserved in ml/baselines/<version>/ and the phase-1 scored data preserved in
data/processed/gold/baseline/. Its alert levels are RE-COUNTED here with exactly the same event accounting as the
improved system (same contested-window rule, same onset counting, same healthy-timeline definition), so the two
columns are comparable. Nothing is re-fitted or re-calibrated in this script.
Outputs: ml/artifacts/phase2_comparison.json and ml/artifacts/phase2_comparison.md
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ml.common import ARTIFACTS, GOLD, ROOT, SERVED_FARMS  # noqa: E402
from ml.training import benchmark_alerts as ba  # noqa: E402
from ml.training.lib import dump, event_partitions  # noqa: E402

BASELINE = ROOT / "ml" / "baselines" / "rotoriq-20261128-3054db734d"
KEYS = ("n_anomaly_events", "anomaly_detected", "n_bearing_events", "bearing_detected", "event_detection_rate", "n_normal_events_counted", "n_normal_events_contested",
        "normal_windows_with_alert", "false_alarm_onsets_in_normal_windows", "false_alarms_per_turbine_year", "false_critical_alerts_normal_windows",
        "red_on_anomaly_events", "red_on_bearing_events", "median_lead_time_hours", "event_precision")


def _j(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def fmt(v, d=2):
    if v is None:
        return "n/a"
    if isinstance(v, float):
        return f"{v:.{d}f}"
    return str(v)


def main() -> int:
    out = {"baseline_version": BASELINE.name, "improved_version": "current artifacts (see model_manifest.json)", "farms": {}}
    md = [f"# Baseline vs improved — {out['baseline_version']} -> {out['improved_version']}", ""]
    for farm in SERVED_FARMS:
        parts = event_partitions(farm, save=False)
        nb0, nb1 = _j(BASELINE / f"normal_behavior/farm_{farm}/metrics.json"), _j(ARTIFACTS / f"normal_behavior/farm_{farm}/metrics.json")
        ad0, ad1 = _j(BASELINE / f"anomaly_detector/farm_{farm}/metrics.json"), _j(ARTIFACTS / f"anomaly_detector/farm_{farm}/metrics.json")
        chan = {}
        md += [f"## Farm {farm} — normal-behaviour models (°C; vibration in mG)", "",
               "| channel | model (improved) | val MAE base | val MAE new | val RMSE base | val RMSE new | OOF R² base | OOF R² new | test MAE base | test MAE new | test RMSE base | test RMSE new |", "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for ch, r1 in nb1["channels"].items():
            r0 = nb0["channels"][ch]
            v0, v1, t0, t1 = r0["validation"]["xgboost"], r1["validation"]["model"], r0["test_heldout_normal_events"], r1["test_heldout_normal_events"]
            chan[ch] = {"selected": r1["selected_candidate"], "validation": {"baseline": v0, "improved": v1}, "out_of_fold_r2": {"baseline": r0["out_of_fold"]["r2"], "improved": r1["out_of_fold"]["r2"]},
                        "test_heldout_normal_events": {"baseline": t0, "improved": t1}}
            md.append(f"| {ch} | {r1['selected_candidate']} | {fmt(v0['mae'])} | {fmt(v1['mae'])} | {fmt(v0['rmse'])} | {fmt(v1['rmse'])} | {fmt(r0['out_of_fold']['r2'])} | {fmt(r1['out_of_fold']['r2'])} | "
                      f"{fmt(t0['mae'])} | {fmt(t1['mae'])} | {fmt(t0['rmse'])} | {fmt(t1['rmse'])} |")
        # baseline alert levels, re-counted with the improved system's accounting
        fd0 = ba.FarmData(farm, pd.read_parquet(GOLD / "baseline" / f"care_farm_{farm}_scored.parquet"), BASELINE / f"normal_behavior/farm_{farm}", parts)
        lv0 = ba.levels_from_column(fd0)
        base = {name: ba.evaluate_events(fd0, None, None, None, None, parts[parts.partition == name], levels=lv0) for name in ("validation", "test")}
        base_h = ba.healthy_onsets_from_levels(fd0, lv0)
        new_h = {"alerts_per_turbine_year": ad1["healthy_timeline"]["yellow"]["rate"], "critical_alerts_per_turbine_year": ad1["healthy_timeline"]["red"]["rate"],
                 "turbine_years": ad1["healthy_timeline"]["yellow"]["turbine_years"]}
        det0 = ad0["chosen_detector"]
        care = {"baseline": {"detector": det0, **{k: ad0["detector_comparison"][det0][k]["care"] for k in ("validation", "test")}},
                "improved": {"detector": "evidence", **{k: ad1["detector_comparison"]["evidence"][k]["care"] for k in ("validation", "test")}},
                "improved_all_detectors": {d: {k: r[k]["care"] for k in ("validation", "test")} for d, r in ad1["detector_comparison"].items()}}
        alerts = {}
        md += ["", f"## Farm {farm} — alert logic", "", "| metric | baseline validation | improved validation | baseline test (exposed) | improved test (exposed) |", "|---|---|---|---|---|"]
        for k in KEYS:
            alerts[k] = {"validation": {"baseline": base["validation"][k], "improved": ad1["operational_alerts"]["validation"][k]},
                         "test": {"baseline": base["test"][k], "improved": ad1["operational_alerts"]["test"][k]}}
            md.append(f"| {k} | {fmt(base['validation'][k])} | {fmt(ad1['operational_alerts']['validation'][k])} | {fmt(base['test'][k])} | {fmt(ad1['operational_alerts']['test'][k])} |")
        md.append(f"| CARE score ({det0} -> evidence) | {fmt(care['baseline']['validation'], 3)} | {fmt(care['improved']['validation'], 3)} | {fmt(care['baseline']['test'], 3)} | {fmt(care['improved']['test'], 3)} |")
        md += ["", f"Healthy timeline (out-of-fold residuals, no labelled event): baseline {fmt(base_h['alerts_per_turbine_year'])} alerts and {fmt(base_h['critical_alerts_per_turbine_year'])} critical per turbine-year "
                   f"over {fmt(base_h['turbine_years'], 1)} turbine-years; improved {fmt(new_h['alerts_per_turbine_year'])} and {fmt(new_h['critical_alerts_per_turbine_year'])} over {fmt(new_h['turbine_years'], 1)}.", "",
               "| event | partition | label | description | baseline | improved | improved lead (h) | improved leading channel |", "|---|---|---|---|---|---|---|---|"]
        per = {}
        for name in ("validation", "test"):
            for eid, r1 in ad1["operational_alerts"][name]["per_event"].items():
                r0 = base[name]["per_event"][int(eid)]

                def lab(r):
                    return "red" if r["reached_red"] else "yellow" if r["detected"] else "-"
                per[eid] = {"partition": name, "label": r1["label"], "description": r1["description"], "baseline": lab(r0), "improved": lab(r1),
                            "improved_lead_h": r1.get("lead_time_hours_before_event_end"), "leading_channel": r1.get("leading_channel_at_first_alert"),
                            "contested": r1.get("contested_overlaps_anomaly_window", False)}
                md.append(f"| {eid} | {name} | {r1['label']}{' (contested)' if per[eid]['contested'] else ''} | {(r1['description'] if isinstance(r1['description'], str) else '')[:48]} | {lab(r0)} | {lab(r1)} | {fmt(r1.get('lead_time_hours_before_event_end'), 0)} | {r1.get('leading_channel_at_first_alert') or ''} |")
        md.append("")
        out["farms"][farm] = {"normal_behavior": chan, "alerts": alerts, "care": care, "healthy_timeline": {"baseline": base_h, "improved": new_h}, "per_event": per,
                              "leave_one_turbine_out_thresholds": {k: {kk: vv for kk, vv in v.items() if kk != "per_event"} for k, v in ad1["operational_alerts_leave_one_turbine_out_thresholds"].items()}}
    dump(out, ARTIFACTS / "phase2_comparison.json")
    (ARTIFACTS / "phase2_comparison.md").write_text("\n".join(md), encoding="utf-8")
    print("\n".join(md))
    return 0


if __name__ == "__main__":
    sys.exit(main())
