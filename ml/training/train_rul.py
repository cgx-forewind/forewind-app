"""Remaining-useful-life model — data-sufficiency gate.

RUL regression needs independent run-to-failure bearing lifecycles of real turbines with verified failure
timestamps (RUL = failure_time - observation_time), split by lifecycle. The available SCADA datasets do not
provide that (see the status file written below), so no RUL model is trained: the engine reports RUL as
unavailable and exposes an explicitly experimental *degradation trend* (slope of the standardised bearing
residual) instead. Laboratory datasets (XJTU-SY) are a different domain and are never converted into turbine days.

    python ml/training/train_rul.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ml.common import ARTIFACTS, FARMS, SERVED_FARMS, SILVER  # noqa: E402
from ml.training.lib import dump, event_partitions  # noqa: E402

MIN_LIFECYCLES = 20


def main() -> int:
    n = 0
    for farm in SERVED_FARMS:
        if (SILVER / f"care_farm_{farm}_events.parquet").exists():
            ev = event_partitions(farm, save=False)
            n += ev[(ev.label == "anomaly") & ev.bearing]["group"].nunique()
    status = {
        "model": "rul", "algorithm_planned": "xgboost.XGBRegressor (quantile objectives for the uncertainty band)",
        "status": "not_trained", "readiness": "unavailable",
        "run_to_failure_bearing_lifecycles_available": int(n), "requirement": {"min_independent_lifecycles": MIN_LIFECYCLES,
            "also_required": ["verified failure timestamps", "the full degradation period before the failure (CARE prediction windows cover days to weeks only)",
                              "lifecycle-level train/validation/test split"]},
        "reason": (f"{n} bearing episodes with short prediction windows and unverified failure timestamps cannot support a validated turbine RUL model "
                   f"(minimum {MIN_LIFECYCLES} independent lifecycles). remaining_useful_life_days is returned as null."),
        "experimental_output": {
            "name": "degradation_trend",
            "definition": "least-squares slope of the 24 h mean standardised residual of the most deviating bearing channel over the last 72 h, in sigma per day",
            "label": "experimental — a trend indicator, not a time-to-failure estimate; never used as a deadline or safety margin by the optimiser",
        },
        "laboratory_data_policy": "XJTU-SY accelerated-life durations are not mapped to wind-turbine days-to-failure.",
    }
    dump(status, ARTIFACTS / "rul" / "status.json")
    print(f"  RUL: {status['status']} — {n} bearing episodes available (need {MIN_LIFECYCLES} full lifecycles)", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
