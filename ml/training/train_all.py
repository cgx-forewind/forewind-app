"""One command to rebuild every artifact from the downloaded datasets.

    python ml/training/train_all.py              # full mode: CARE farms A + B
    python ml/training/train_all.py --quick      # bounded quick mode: farm A, 60k-row samples (NOT full validation)
    python ml/training/train_all.py --skip-prepare   # reuse existing Silver/Gold

Steps: Silver -> Gold -> normal-behaviour models -> anomaly detector (+ calibration, test evaluation)
       -> failure-classifier gate -> RUL gate -> Siemens external case study -> replay pack
       -> evaluation_metrics.json, model cards, model_manifest.json (SHA-256 of every artifact) -> MLflow run.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ml.common import ARTIFACTS, FARMS, MANIFESTS, ROOT, SEED, SILVER  # noqa: E402
from ml.inference.engine import sha256  # noqa: E402
from ml.training.lib import dump  # noqa: E402


def _j(p: Path):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def model_cards(farms: list[str], quick: bool) -> None:
    for farm in farms:
        nb, ad = _j(ARTIFACTS / f"normal_behavior/farm_{farm}/metrics.json"), _j(ARTIFACTS / f"anomaly_detector/farm_{farm}/metrics.json")
        if nb:
            lines = [f"# Model card — normal-behaviour models, {FARMS[farm]['site']}", "",
                     f"- **Algorithm**: XGBoost regressors (one per monitored channel), native JSON format. Seed {SEED}.",
                     f"- **Training data**: CARE to Compare {FARMS[farm]['dir']} — official training parts minus every prediction window, normal status only ({nb['fit_rows']:,} rows).",
                     f"- **Mode**: {'QUICK (subsampled, not full validation)' if quick else 'full'}",
                     "- **Intended use**: expected healthy value of each channel given operating conditions; residual = measured − expected feeds the anomaly stage.",
                     "- **Not for**: turbines of another type/site without re-estimating the residual offset; failure probability; RUL.", "",
                     "| channel | n train | n val | n test | val MAE | val RMSE | val R² | linear MAE | rolling-7d MAE | LOTO MAE | test MAE |", "|---|---|---|---|---|---|---|---|---|---|---|"]
            for ch, r in nb["channels"].items():
                v, t = r["validation"], r["test_heldout_normal_events"]
                f = lambda x: "n/a" if x is None else f"{x:.3f}"  # noqa: E731
                lines.append(f"| {ch} | {r['n_train']:,} | {r['n_validation']:,} | {r['n_test']:,} | {f(v['xgboost']['mae'])} | {f(v['xgboost']['rmse'])} | {f(v['xgboost']['r2'])} | "
                             f"{f(v['linear_regression']['mae'])} | {f(v['rolling_7d_mean_baseline']['mae'])} | {f(r['leave_one_turbine_out_mean_mae'])} | {f(t['mae'])} |")
            lines += ["", "**Limitations**: SCADA 10-minute averages only; turbines anonymised; expectations are only valid in normal operating status; "
                      "the rolling-mean baseline uses the target's own past and therefore cannot be used for fault detection (it follows a fault).",
                      "", "**Readiness**: validated on held-out operating periods and held-out turbines of the same farm."]
            (ARTIFACTS / f"normal_behavior/farm_{farm}/MODEL_CARD.md").write_text("\n".join(lines), encoding="utf-8")
        if ad:
            t, v = ad["operational_alerts"]["test"], ad["operational_alerts"]["validation"]
            lines = [f"# Model card — anomaly detection + risk index, {FARMS[farm]['site']}", "",
                     f"- **Chosen detector**: `{ad['chosen_detector']}` (selected on validation events by CARE score).",
                     "- **Components**: Isolation Forest on residual features, Isolation Forest on raw sensors, residual-only rule, CUSUM; 12 h persistence + hysteresis.",
                     f"- **Calibration events**: {ad['validation_event_ids']}  ·  **Test events (untouched)**: {ad['test_event_ids']}",
                     f"- **Thresholds**: point-wise {ad['thresholds']['pointwise']:.3f}, yellow {ad['thresholds']['yellow']:.3f}, red {ad['thresholds']['red']:.3f} (persistent score).", "",
                     "| detector | CARE val | CARE test | coverage | accuracy | reliability | earliness |", "|---|---|---|---|---|---|---|"]
            for d, r in ad["detector_comparison"].items():
                lines.append(f"| {d} | {r['validation']['care']:.3f} | {r['test']['care']:.3f} | {r['test']['coverage']:.3f} | {r['test']['accuracy']:.3f} | {r['test']['reliability']:.3f} | {r['test']['earliness']:.3f} |")
            lines += ["", "| alert logic | events (anom/normal) | detection rate | precision | false alarms / turbine-year | median lead (h) | red on anomaly / normal |", "|---|---|---|---|---|---|---|"]
            for name, r in (("validation", v), ("test", t)):
                lines.append(f"| {name} | {r['n_anomaly_events']}/{r['n_normal_events']} | {r['event_detection_rate']} | {r['event_precision']} | {r['false_alarms_per_turbine_year']} | {r['median_lead_time_hours']} | {r['red_on_anomaly_events']}/{r['red_on_normal_events']} |")
            lines += ["", "**Important**: the risk index is an anomaly-based index, **not** a failure probability. Event counts are small; all rates carry wide uncertainty.",
                      "**Unsupported**: non-normal operating status (no evidence is produced), sensors outside the documented channel list."]
            (ARTIFACTS / f"anomaly_detector/farm_{farm}/MODEL_CARD.md").write_text("\n".join(lines), encoding="utf-8")
    for name in ("failure_classifier", "rul"):
        s = _j(ARTIFACTS / name / "status.json")
        if s:
            (ARTIFACTS / name / "MODEL_CARD.md").write_text(
                f"# Model card — {name}\n\n- **Status**: {s['status']} ({s['readiness']})\n- **Reason**: {s['reason']}\n- **Requirement to enable**: "
                f"`{json.dumps(s['requirement'])}`\n- **API behaviour**: the corresponding fields are returned as `null` with an explicit limitation note.\n", encoding="utf-8")


def write_manifest(farms: list[str], quick: bool, durations: dict) -> dict:
    files = {}
    for p in sorted(ARTIFACTS.rglob("*")):
        if p.is_file() and p.name != "model_manifest.json" and "_cache" not in p.parts:
            files[p.relative_to(ARTIFACTS).as_posix()] = {"sha256": sha256(p), "bytes": p.stat().st_size}
    digest = __import__("hashlib").sha256(json.dumps({k: v["sha256"] for k, v in files.items()}, sort_keys=True).encode()).hexdigest()[:10]
    now = datetime.now(timezone.utc)
    data = {}
    for k in ("care", "siemens", "greek"):
        m = _j(MANIFESTS / f"{k}.json")
        if m:
            data[k] = {"doi": m.get("doi"), "version": m.get("version"), "license": m.get("license"), "downloaded_at": m.get("downloaded_at"),
                       "checksums": [{f["name"]: f["checksum"]} for f in m.get("files", [])]}
    manifest = {
        "version": f"rotoriq-{now:%Y%m%d}-{digest}", "created_at": now.isoformat(timespec="seconds"), "farms": farms, "quick_mode": quick, "seed": SEED,
        "training_data": data, "durations_seconds": durations,
        "environment": {"python": platform.python_version(), **{m: __import__(m).__version__ for m in ("xgboost", "sklearn", "pandas", "numpy")}},
        "models": {
            "normal_behavior": {"status": "trained", "farms": farms}, "anomaly_detector": {"status": "trained", "farms": farms},
            "failure_classifier": {"status": (_j(ARTIFACTS / "failure_classifier/status.json") or {}).get("status", "not_trained")},
            "rul": {"status": (_j(ARTIFACTS / "rul/status.json") or {}).get("status", "not_trained")},
        },
        "files": files,
    }
    dump(manifest, ARTIFACTS / "model_manifest.json")
    return manifest


def evaluation_summary(farms: list[str], manifest: dict) -> dict:
    out = {"model_version": manifest["version"], "quick_mode": manifest["quick_mode"], "generated_at": manifest["created_at"], "farms": {}}
    for farm in farms:
        nb, ad = _j(ARTIFACTS / f"normal_behavior/farm_{farm}/metrics.json"), _j(ARTIFACTS / f"anomaly_detector/farm_{farm}/metrics.json")
        out["farms"][farm] = {"normal_behavior": nb, "anomaly_detector": ad}
    out["failure_classifier"] = _j(ARTIFACTS / "failure_classifier/status.json")
    out["rul"] = _j(ARTIFACTS / "rul/status.json")
    out["external_validation_siemens"] = _j(ARTIFACTS / "external_validation/siemens.json")
    dump(out, ARTIFACTS / "evaluation_metrics.json")
    return out


def log_mlflow(farms: list[str], manifest: dict, quick: bool) -> str:
    """Track the run in MLflow (local sqlite store by default; Databricks when MLFLOW_TRACKING_URI=databricks)."""
    try:
        import mlflow
        import mlflow.xgboost
        import numpy as np
        import pandas as pd
        import xgboost as xgb
        from mlflow.models import infer_signature

        mlflow.set_tracking_uri(os.environ.get("MLFLOW_TRACKING_URI", f"sqlite:///{(ROOT / 'mlflow.db').as_posix()}"))
        mlflow.set_experiment(os.environ.get("MLFLOW_EXPERIMENT_NAME", "rotoriq-predictive-maintenance"))
        with mlflow.start_run(run_name=manifest["version"]) as run:
            mlflow.set_tags({"model_version": manifest["version"], "quick_mode": str(quick), "dataset": "CARE to Compare (10.5281/zenodo.10958774)"})
            mlflow.log_params({"seed": SEED, "farms": ",".join(farms), "quick_mode": quick, "care_version": manifest["training_data"].get("care", {}).get("version")})
            for farm in farms:
                nb = _j(ARTIFACTS / f"normal_behavior/farm_{farm}/metrics.json")
                ad = _j(ARTIFACTS / f"anomaly_detector/farm_{farm}/metrics.json")
                mlflow.log_metric(f"{farm}_nbm_training_seconds", nb["training_seconds"])
                for ch, r in nb["channels"].items():
                    for k in ("mae", "rmse", "r2"):
                        if r["validation"]["xgboost"][k] is not None:
                            mlflow.log_metric(f"{farm}_{ch}_val_{k}", r["validation"]["xgboost"][k])
                        if r["test_heldout_normal_events"][k] is not None:
                            mlflow.log_metric(f"{farm}_{ch}_test_{k}", r["test_heldout_normal_events"][k])
                    mlflow.log_params({f"{farm}_{ch}_max_depth": r["hyperparameters"]["max_depth"], f"{farm}_{ch}_n_estimators": r["hyperparameters"]["n_estimators"]})
                mlflow.log_param(f"{farm}_chosen_detector", ad["chosen_detector"])
                for det, r in ad["detector_comparison"].items():
                    mlflow.log_metric(f"{farm}_{det}_care_val", r["validation"]["care"])
                    mlflow.log_metric(f"{farm}_{det}_care_test", r["test"]["care"])
                for k in ("event_detection_rate", "event_precision", "false_alarms_per_turbine_year", "median_lead_time_hours"):
                    v = ad["operational_alerts"]["test"][k]
                    if v is not None:
                        mlflow.log_metric(f"{farm}_test_{k}", v)
                # registered-style model with signature for the first bearing channel of each farm
                cfg = _j(ARTIFACTS / f"normal_behavior/farm_{farm}/config.json")
                ch = next(c for c in cfg["channels"] if cfg["channel_meta"][c]["bearing"])
                booster = xgb.Booster()
                booster.load_model(str(ARTIFACTS / f"normal_behavior/farm_{farm}/{ch}.json"))
                X = pd.DataFrame(np.zeros((2, len(cfg["features"])), dtype=np.float32), columns=cfg["features"])
                sig = infer_signature(X, booster.predict(xgb.DMatrix(X)))
                mlflow.xgboost.log_model(booster, name=f"nbm_farm_{farm}_{ch}", signature=sig, input_example=X.iloc[:1], model_format="json")
            mlflow.log_artifacts(str(ARTIFACTS), artifact_path="rotoriq_artifacts")
            return f"logged: run_id={run.info.run_id} tracking_uri={mlflow.get_tracking_uri()}"
    except Exception as e:  # noqa: BLE001 — tracking must never block training; the failure is recorded
        return f"mlflow logging failed: {type(e).__name__}: {e}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--farms", nargs="*", choices=list(FARMS))
    ap.add_argument("--skip-prepare", action="store_true")
    ap.add_argument("--no-mlflow", action="store_true")
    ap.add_argument("--skip-nbm", action="store_true", help="reuse the trained normal-behaviour models and scored Gold; redo detector calibration onwards")
    a = ap.parse_args()
    farms = a.farms or (["A"] if a.quick else ["A", "B"])
    dur, t = {}, time.time()

    def step(name, fn):
        nonlocal t
        print(f"== {name}", flush=True)
        t = time.time()
        fn()
        dur[name] = round(time.time() - t, 1)

    from ml.datasets import preprocess
    from ml.features import build_features
    from ml.inference import build_replay
    from ml.training import external_validation, train_anomaly_detector, train_failure_classifier, train_normal_behavior, train_rul

    if not a.skip_prepare or not all((SILVER / f"care_farm_{f}.parquet").exists() for f in farms):
        step("silver", lambda: ([preprocess.care_farm(f) for f in farms], preprocess.siemens()))
        step("gold", lambda: [build_features.build(f) for f in farms])
    if not a.skip_nbm:
        step("normal_behavior", lambda: [train_normal_behavior.train_farm(f, a.quick) for f in farms])
    step("anomaly_detector", lambda: [train_anomaly_detector.train_farm(f, a.quick) for f in farms])
    step("failure_classifier_gate", train_failure_classifier.main)
    step("rul_gate", train_rul.main)
    if "A" in farms:
        step("external_validation", external_validation.main)
    step("replay_pack", build_replay.main)
    model_cards(farms, a.quick)
    manifest = write_manifest(farms, a.quick, dur)
    evaluation_summary(farms, manifest)
    manifest = write_manifest(farms, a.quick, dur)  # include evaluation_metrics.json + cards in the hash list
    if not a.no_mlflow:
        status = log_mlflow(farms, manifest, a.quick)
        print("== mlflow:", status, flush=True)
        dump({"status": status}, ARTIFACTS / "_cache" / "mlflow_status.json")
    print(f"== done: model version {manifest['version']}  ({sum(dur.values()):.0f} s)", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
