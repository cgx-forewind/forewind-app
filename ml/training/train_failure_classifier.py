"""Failure-probability classifier — data-sufficiency gate.

A calibrated P(bearing failure within H days) needs many INDEPENDENT documented bearing failures, enough to put
separate failures into train, calibration and test. This script counts what the real datasets provide and only
trains when the minimum is met. With the datasets available to Forewind the gate fails, so NO classifier is
trained and the engine returns `failure_probability = null` together with the anomaly-based risk index.

    python ml/training/train_failure_classifier.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ml.common import ARTIFACTS, FARMS, SERVED_FARMS, SILVER  # noqa: E402
from ml.training.lib import dump, event_partitions  # noqa: E402

MIN_INDEPENDENT_FAILURES = 30  # >= 10 each for train / probability calibration / test
MIN_PER_PARTITION = 10
HORIZON_DAYS = 7


def build_horizon_labels(ts: pd.Series, failure_ts: pd.Timestamp | None, observed_until: pd.Timestamp, horizon_days: int = HORIZON_DAYS) -> pd.Series:
    """Target construction used once the gate passes (kept here so the method is reviewable):
        1  -> a documented failure occurs within `horizon_days` after the row
        0  -> no failure within the horizon AND the horizon is fully observed
        NaN-> censored: the horizon extends beyond the observed period, or the row is after the failure /
              inside the repair (rows are dropped, never labelled 0)."""
    y = pd.Series(np.nan, index=ts.index, dtype="float64")
    h = pd.Timedelta(days=horizon_days)
    if failure_ts is not None:
        y[(ts <= failure_ts) & (ts > failure_ts - h)] = 1.0
        y[ts <= failure_ts - h] = 0.0
    else:
        y[ts + h <= observed_until] = 0.0
    return y


def main() -> int:
    rows = []
    for farm in SERVED_FARMS:
        if not (SILVER / f"care_farm_{farm}_events.parquet").exists():
            continue
        ev = event_partitions(farm, save=False)
        b = ev[(ev.label == "anomaly") & ev.bearing]
        for g, d in b.groupby("group"):
            rows.append({"farm": farm, "group": int(g), "asset_id": int(d.asset_id.iloc[0]), "event_ids": [int(x) for x in d.event_id],
                         "descriptions": sorted(set(d.description)), "partition": d.partition.iloc[0]})
    siemens = (SILVER / "siemens.parquet").exists()
    n = len(rows) + (1 if siemens else 0)
    per_part = pd.Series([r["partition"] for r in rows]).value_counts().to_dict() if rows else {}
    status = {
        "model": "failure_classifier", "algorithm_planned": "xgboost.XGBClassifier + isotonic calibration on a separate calibration split",
        "status": "not_trained", "readiness": "unavailable",
        "independent_documented_bearing_failures": n, "care_bearing_failure_groups": rows,
        "siemens_gearbox_bearing_failure": 1 if siemens else 0, "per_partition_care": per_part,
        "requirement": {"min_independent_failures": MIN_INDEPENDENT_FAILURES, "min_per_partition": MIN_PER_PARTITION, "horizon_days": HORIZON_DAYS,
                        "also_required": ["failure timestamps confirmed by maintenance records (CARE event_end marks the end of the labelled anomaly, not a verified failure time)",
                                          "comparable sensor definitions across the failures", "censoring information (maintenance interventions, observation end)"]},
        "reason": (f"Only {n} independent documented bearing-failure episodes exist across the available real datasets "
                   f"(minimum {MIN_INDEPENDENT_FAILURES}). A classifier trained on this would be uncalibratable and misleading, "
                   "so none is trained. failure_probability and failure_horizon_days are returned as null."),
        "fallback": "anomaly-based risk index with green / yellow / red levels calibrated on validation events (see anomaly_detector).",
    }
    if n >= MIN_INDEPENDENT_FAILURES and all(per_part.get(p, 0) >= MIN_PER_PARTITION for p in ("validation", "test")):
        status["status"] = "gate_passed_training_not_implemented_for_this_data_volume"
    dump(status, ARTIFACTS / "failure_classifier" / "status.json")
    print(f"  failure classifier: {status['status']} — {n} independent bearing failures available (need {MIN_INDEPENDENT_FAILURES})", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
