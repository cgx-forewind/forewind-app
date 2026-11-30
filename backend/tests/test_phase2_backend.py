"""Phase-2 backend checks: reliable-evidence gate for automatic dispatch, the assumptions register, the
configurable price source and the unmapped-technician scope. Real app and real trained artifacts."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", f"sqlite:///{Path(tempfile.mkdtemp()).as_posix()}/phase2.sqlite")
os.environ.setdefault("FOREWIND_AUTH_MODE", "demo")

from ml.common import ARTIFACTS  # noqa: E402

if not (ARTIFACTS / "model_manifest.json").exists():
    pytest.skip("models not trained — run scripts/forewind.py train-models", allow_module_level=True)

from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend.app.api import routes  # noqa: E402
from backend.app.config import settings  # noqa: E402
from backend.app.database import db  # noqa: E402
from backend.app.database.db import AuditLog, Call, EngineEvent, Plan, Task  # noqa: E402
from backend.app.intelligence import orchestrator as orch  # noqa: E402
from backend.app.main import app  # noqa: E402
from backend.app.services import assumptions, fleet  # noqa: E402
from backend.app.services.auth import User  # noqa: E402
from backend.app.services.replay import replay  # noqa: E402

SENIOR = {"x-demo-role": "senior"}


@pytest.fixture(scope="module")
def c():
    with TestClient(app) as client:
        yield client


def _start(c, sid: str) -> str:
    sc = next(s for s in c.get("/api/demo/scenarios", headers=SENIOR).json()["scenarios"] if s["id"] == sid)
    if not sc["available"]:
        pytest.skip(f"scenario '{sid}' not available: {sc.get('reason')}")
    r = c.post("/api/demo/start", json={"scenario_id": sid}, headers=SENIOR)
    assert r.status_code == 200, r.text
    return r.json()["focus_turbine_id"]


def test_assumptions_register_labels_everything_as_unverified(c):
    r = c.get("/api/assumptions", headers=SENIOR)
    assert r.status_code == 200
    body = r.json()
    items = {i["key"]: i for i in body["assumptions"]}
    assert all(i["verified"] is False and i["env"] for i in items.values())
    b = items["rated_power_kw_farm_B"]
    assert b["status"] == "placeholder" and "not a verified turbine specification" in b["note"]
    assert "NOT a predicted failure date" in items["service_by_deadline"]["note"]
    assert "not a failure probability" in body["risk_index_note"]
    assert set(body["not_available"]) == {"failure_probability", "remaining_useful_life", "failure_date"}
    assert {"electricity_price", "weather_forecast", "planned_job_cost", "reactive_failure_cost", "wind_limit"} <= set(items)


def test_unsupported_predictions_stay_null_and_evidence_is_exposed(c):
    tid = _start(c, "healthy")
    p = c.get(f"/api/turbines/{tid}/prediction", headers=SENIOR).json()
    assert p["failure_probability"] is None and p["remaining_useful_life_days"] is None and p["failure_horizon_days"] is None
    gate = p["automatic_dispatch"]
    assert gate["eligible"] is False and "risk level is not critical" in gate["reasons"]
    assert set(p["evidence"]["channel_reliability"]) == set(replay.fm().channels)


def test_price_source_csv_is_used_and_labelled(c, tmp_path, monkeypatch):
    f = tmp_path / "prices.csv"
    f.write_text("hour_of_day,eur_mwh\n" + "\n".join(f"{h},{100 + h}" for h in range(24)), encoding="utf-8")
    tid = _start(c, "healthy")
    object.__setattr__(settings, "price_source", f"csv:{f}")  # Settings is a frozen dataclass (env-driven)
    try:
        fn, label = assumptions.price_fn()
        assert label == "csv:prices.csv" and fn(5 * 3_600_000) == 105.0 and fn(29 * 3_600_000) == 105.0
        with db.session() as s:
            windows = orch.compute_windows(s, tid)
        assert windows and all(w["priceSource"] == "csv:prices.csv" for w in windows)
        assert all(100.0 <= w["priceEurMWh"] <= 123.0 for w in windows)
    finally:
        object.__setattr__(settings, "price_source", "synthetic")
    assert assumptions.price_fn()[1] == "synthetic"


def test_critical_level_without_reliable_bearing_evidence_is_not_dispatched_automatically(c, monkeypatch):
    """A red level whose evidence is not eligible must NOT place calls or create an emergency task: it goes to the
    senior for approval. The engine output is real; only the eligibility verdict is forced to exercise the branch."""
    tid = _start(c, "healthy")
    real = fleet.prediction_contract

    def blocked(turbine):
        p = real(turbine)
        return {**p, "automatic_dispatch": {"eligible": False, "reasons": ["normal-behaviour model of the leading channel is not reliable"]}}

    monkeypatch.setattr(fleet, "prediction_contract", blocked)
    with db.WRITE_LOCK, db.session() as s:
        a = orch._raise(s, tid, "red", "test-row", 0.8)
        s.commit()
        aid = a.id
    with db.session() as s:
        assert s.query(Call).filter_by(scenario_run=replay.run_id).count() == 0, "no technician may be called"
        assert s.query(Task).filter_by(scenario_run=replay.run_id).count() == 0, "no task before senior approval"
        plan = s.query(Plan).filter_by(scenario_run=replay.run_id, alert_id=aid).one()
        assert plan.status == "awaiting_approval"
        assert s.query(EngineEvent).filter(EngineEvent.title == "Automatic emergency dispatch withheld").count() == 1
        assert s.query(AuditLog).filter_by(action="dispatch.withheld", target=aid).count() == 1


def test_dispatch_eligibility_rules(c):
    tid = _start(c, "healthy")
    row = replay.latest(tid).copy()
    fm = replay.fm()
    bearing = next(ch for ch in fm.channels if fm.channel_meta[ch]["bearing"])
    pc = {"channel": bearing, "label": "x", "bearing": True, "reliable": True, "measured": 60.0, "expected": 50.0}
    row["level"] = 2
    assert fleet.dispatch_eligibility(row, pc)["eligible"] is True
    assert fleet.dispatch_eligibility(row, {**pc, "reliable": False})["eligible"] is False
    assert fleet.dispatch_eligibility(row, {**pc, "bearing": False})["eligible"] is False
    assert fleet.dispatch_eligibility(row, {**pc, "measured": None})["eligible"] is False
    row["level"] = 1
    assert fleet.dispatch_eligibility(row, pc)["eligible"] is False


def test_unmapped_technician_sees_no_turbine_and_no_tasks(c):
    tid = _start(c, "healthy")
    with pytest.raises(HTTPException) as e:
        routes._tech_scope(User(email="t@x", role="technician", tech_id=None), tid)
    assert e.value.status_code == 403
    assert routes.task_list(User(email="t@x", role="technician", tech_id=None), 50, 0)["total"] == 0
