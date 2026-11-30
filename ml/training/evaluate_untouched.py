"""Phase 2 — final evaluation on the UNTOUCHED farm (CARE Wind Farm C).

    python ml/training/evaluate_untouched.py            # runs ONCE; refuses to overwrite an existing result
    python ml/training/evaluate_untouched.py --force    # re-run (the result file then records the run count)

Wind Farm C was never modelled, inspected for thresholds or evaluated in phase 1, and no phase-2 design decision
used it: its channel list was fixed from the official sensor descriptions, and the alert design (techniques,
false-alarm budgets, reliability rule) was frozen on farms A and B before this script was run. The procedure applied
here is exactly the A/B procedure:
  Silver -> Gold -> normal-behaviour models (phase-1 XGBoost search; fit rows = training parts minus all prediction
  windows) -> evidence detector with the frozen design -> thresholds calibrated on Farm C's own HEALTHY timeline to
  the frozen budgets (no event labels) -> evaluation on all 58 Farm C events.
What this measures: whether the PROCEDURE (not the A/B model weights) keeps its false-alarm behaviour on a different
turbine type, and what it detects there. Farm C has no documented bearing failure, so it cannot confirm bearing
detection; that limitation is reported with the result.

Everything Farm-C-specific is written to ml/artifacts_farmC_eval (git-ignored); only the result summary is stored in
ml/artifacts/untouched_evaluation/farm_C.json.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EVAL_DIR = ROOT / "ml" / "artifacts_farmC_eval"
MAIN = Path(os.environ.get("FOREWIND_ARTIFACTS_DIR", ROOT / "ml" / "artifacts"))
RESULT = MAIN / "untouched_evaluation" / "farm_C.json"


def run(*args, env):
    print("$", " ".join(args), flush=True)
    subprocess.run([sys.executable, *args], cwd=ROOT, env=env, check=True)


def git_head() -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
    except Exception:  # noqa: BLE001
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    design = MAIN / "anomaly_detector" / "alert_design.json"
    if not design.exists():
        sys.exit("alert_design.json missing - freeze the alert design on farms A/B first (ml/training/benchmark_alerts.py)")
    previous = json.loads(RESULT.read_text(encoding="utf-8")) if RESULT.exists() else None
    if previous and not a.force:
        sys.exit(f"{RESULT} already exists (run {previous.get('run_count', 1)}). The untouched evaluation is meant to be run once; use --force to re-run.")
    env = {**os.environ, "FOREWIND_ARTIFACTS_DIR": str(EVAL_DIR), "FOREWIND_ALERT_DESIGN": str(design)}
    data = Path(os.environ.get("FOREWIND_DATA_DIR", ROOT / "data")) / "processed"
    if not (data / "silver" / "care_farm_C.parquet").exists():
        run("ml/datasets/preprocess.py", "--farms", "C", "--skip-siemens", env=env)
    if not (data / "gold" / "care_farm_C_features.parquet").exists():
        run("ml/features/build_features.py", "--farms", "C", env=env)
    if not (EVAL_DIR / "normal_behavior" / "farm_C" / "metrics.json").exists():
        run("ml/training/train_normal_behavior.py", "--farms", "C", "--no-loto", env=env)
    run("ml/training/train_anomaly_detector.py", "--farms", "C", env=env)

    nb = json.loads((EVAL_DIR / "normal_behavior" / "farm_C" / "metrics.json").read_text(encoding="utf-8"))
    ad = json.loads((EVAL_DIR / "anomaly_detector" / "farm_C" / "metrics.json").read_text(encoding="utf-8"))
    d = json.loads(design.read_text(encoding="utf-8"))
    allev = ad["operational_alerts"]["all_events"]
    out = {
        "farm": "C", "site": "CARE Wind Farm C", "role": "untouched final evaluation of the frozen phase-2 procedure",
        "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "run_count": (previous or {}).get("run_count", 0) + 1,
        "git_commit_at_run": git_head(), "frozen_design": d["selected_design"],
        "frozen_budgets_per_turbine_year": {"yellow": d["selected_budget_per_turbine_year"], "red": d["red_budget_per_turbine_year"]},
        "normal_behavior": {ch: {"validation": r["validation"]["model"], "out_of_fold": r["out_of_fold"], "test_heldout_normal_events": r["test_heldout_normal_events"],
                                 "model": r["selected_candidate"]} for ch, r in nb["channels"].items()},
        "channel_reliability": ad["channel_reliability"], "thresholds": ad["thresholds"], "healthy_timeline": ad["healthy_timeline"],
        "engine_parity_level_mismatch_rows": ad["engine_parity_level_mismatch_rows"], "contested_normal_events": ad["contested_normal_events"],
        "all_events": allev, "by_partition": {k: {kk: vv for kk, vv in v.items() if kk != "per_event"} for k, v in ad["operational_alerts"].items() if k != "all_events"},
        "care_score_evidence_detector": {k: ad["detector_comparison"]["evidence"][k] for k in ("validation", "test")},
        "limitations": [
            "Farm C contains no documented bearing failure: bearing-degradation detection cannot be confirmed here.",
            "Most Farm C anomalies are electrical, pitch or communication faults that a drivetrain-temperature monitor is not expected to see.",
            "Thresholds are calibrated on Farm C's own healthy timeline (as the procedure prescribes); what is untouched is the design, not the calibration data.",
            "The normal-behaviour models of Farm C use the phase-1 XGBoost search (no per-channel family benchmark) and no leave-one-turbine-out CV.",
        ],
    }
    RESULT.parent.mkdir(parents=True, exist_ok=True)
    RESULT.write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(f"untouched evaluation written to {RESULT}\n  healthy timeline: {ad['healthy_timeline']['yellow']['rate']:.2f} alerts / {ad['healthy_timeline']['red']['rate']:.2f} critical per turbine-year\n"
          f"  events: {allev['anomaly_detected']}/{allev['n_anomaly_events']} anomalies alerted, normal windows alerted {allev['normal_windows_with_alert']}/{allev['n_normal_events_counted']}, "
          f"false alarms/turbine-year {allev['false_alarms_per_turbine_year']}, false critical {allev['false_critical_alerts_normal_windows']}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
