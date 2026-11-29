"""Deterministic services: optimiser, dispatch, task state machine (no model artifacts needed)."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", f"sqlite:///{Path(tempfile.mkdtemp()).as_posix()}/units.sqlite")

from backend.app.config import SAFETY_CHECKLIST, Settings  # noqa: E402
from backend.app.database import db  # noqa: E402
from backend.app.intelligence import maintenance_optimizer as opt  # noqa: E402
from backend.app.intelligence import technician_dispatch as disp  # noqa: E402
from backend.app.services import tasks  # noqa: E402

HOUR = 3_600_000
NOW = 1_800_000_000_000  # fixed epoch for determinism
S = Settings()
CURVE = opt.PowerCurve([0, 3, 12, 25], [0, 0, 2000, 2000], 2000)


def _fc(wind, hours=24 * 9, gust=None, source="hindcast"):
    return [opt.ForecastPoint(ts=NOW + h * HOUR, wind_ms=wind(h) if callable(wind) else wind, gust_ms=gust, source=source) for h in range(hours)]


def test_lost_revenue_formula_matches_spec():
    ws = opt.optimise(turbine_id="A-01", now_ms=NOW, forecast=_fc(7.5), curve=CURVE, s=S, qualified_available_by_day=lambda d: 2, price_fn=lambda t: 50.0)
    w = next(x for x in ws if x["eligible"])
    kw = CURVE.power(7.5)
    assert w["lostRevenue"] == pytest.approx(kw * 1.0 * (50.0 / 1000) * S.maint_duration_h, rel=1e-6)  # Σ kW × h × EUR/kWh
    assert w["expectedMWh"] == pytest.approx(kw * S.maint_duration_h / 1000, abs=0.01)
    assert w["clearance"] == "pending" and "clearance pending" in w["statusLabel"]
    ranked = sorted((x for x in ws if x["eligible"]), key=lambda x: x["rank"])
    assert [x["lostRevenue"] for x in ranked] == sorted(x["lostRevenue"] for x in ranked)


def test_time_varying_price_changes_ranking():
    cheap_late = lambda t: 20.0 if (t - NOW) / HOUR > 72 else 90.0  # noqa: E731
    ws = opt.optimise(turbine_id="A-01", now_ms=NOW, forecast=_fc(8.0), curve=CURVE, s=S, qualified_available_by_day=lambda d: 1, price_fn=cheap_late)
    best = next(x for x in ws if x["cheapestEligible"])
    assert (best["start"] - NOW) / HOUR > 72


def test_safety_constraints_make_windows_ineligible():
    ws = opt.optimise(turbine_id="A-01", now_ms=NOW, forecast=_fc(15.0), curve=CURVE, s=S, qualified_available_by_day=lambda d: 3)
    assert not any(w["eligible"] for w in ws) and all(any("Wind" in r for r in w["rejectionReasons"]) for w in ws)
    ws = opt.optimise(turbine_id="A-01", now_ms=NOW, forecast=_fc(6.0, gust=25.0), curve=CURVE, s=S, qualified_available_by_day=lambda d: 3)
    assert not any(w["eligible"] for w in ws)
    ws = opt.optimise(turbine_id="A-01", now_ms=NOW, forecast=_fc(6.0), curve=CURVE, s=S, qualified_available_by_day=lambda d: 0)
    assert not any(w["eligible"] for w in ws)
    assert "none satisfies" in opt.explain(ws)


def test_missing_forecast_is_never_cleared():
    ws = opt.optimise(turbine_id="A-01", now_ms=NOW, forecast=_fc(6.0, hours=30), curve=CURVE, s=S, qualified_available_by_day=lambda d: 3)
    late = [w for w in ws if w["start"] > NOW + 40 * HOUR]
    assert late and all(not w["eligible"] and w["forecastSource"] == "unavailable" for w in late)
    assert all(w["failureDeadline"] is None for w in ws), "no validated failure horizon → no failure deadline may be reported"


def _tech(**kw):
    base = dict(id="T-1", name="A", base="b", x=10, y=10, status="available", on_call=True, transport="Service van", speed_kmh=50, skills=[disp.REQUIRED_SKILL],
                certs=list(disp.REQUIRED_CERTS), equipment=list(disp.REQUIRED_EQUIPMENT), site_access=["ALL"], rating=4.5, phone="x", unavailable_days=[], workload_h=10)
    return disp.Tech(**{**base, **kw})


def test_dispatch_filters_then_ranks():
    techs = [_tech(id="near"), _tech(id="far", x=90, y=90), _tech(id="nocert", certs=[]), _tech(id="off", status="off_shift"), _tech(id="noaccess", site_access=[]),
             _tech(id="notoncall", on_call=False), _tech(id="busy", current_assignment="A-02")]
    c = disp.rank(techs, turbine_id="A-01", tx=12, ty=12, site="ALL", emergency=True)
    ok = [x["tech"]["id"] for x in c if x["qualified"]]
    assert ok == ["near", "far"]
    reasons = {x["tech"]["id"]: x["excluded"] for x in c if not x["qualified"]}
    assert "Missing" in reasons["nocert"] and "Off shift" in reasons["off"] and "site access" in reasons["noaccess"] and "rota" in reasons["notoncall"] and "assigned" in reasons["busy"]
    assert "estimate" in c[0]["reasons"][1].lower()
    assert disp.explain([x for x in c if not x["qualified"]], True).startswith("No eligible technician")
    assert disp.rank(techs, turbine_id="A-01", tx=12, ty=12, site="ALL", emergency=True, exclude_ids=["near"])[0]["tech"]["id"] == "far"


@pytest.fixture()
def session():
    db.init_db()
    with db.session() as s:
        yield s


def test_task_state_machine_rules(session):
    s = session
    t = tasks.create(s, run="r1", turbine_id="A-01", kind="planned", plan_id=None, alert_id=None, action="x")
    with pytest.raises(tasks.TransitionError, match="duplicate dispatch"):
        tasks.create(s, run="r1", turbine_id="A-01", kind="planned", plan_id=None, alert_id=None, action="x")
    with pytest.raises(tasks.TransitionError, match="without senior approval"):
        tasks.transition(s, t, "assigned", "engine")  # planned work can never skip approval
    for st in ("awaiting_approval", "approved", "assigned", "awaiting_response", "accepted"):
        tasks.transition(s, t, st, "test")
    with pytest.raises(tasks.TransitionError, match="Invalid transition"):
        tasks.transition(s, t, "in_progress", "test")
    tasks.transition(s, t, "travelling", "test")
    tasks.transition(s, t, "arrived", "test")
    tasks.transition(s, t, "awaiting_safety_clearance", "engine")
    with pytest.raises(tasks.TransitionError, match="Safety clearance incomplete"):
        tasks.transition(s, t, "in_progress", "test")
    with pytest.raises(tasks.TransitionError, match="incomplete"):
        tasks.confirm_clearance(s, t, [True] * (len(SAFETY_CHECKLIST) - 1) + [False], "tech")
    tasks.confirm_clearance(s, t, [True] * len(SAFETY_CHECKLIST), "tech")
    v = t.version
    with pytest.raises(tasks.TransitionError, match="modified by someone else"):
        tasks.transition(s, t, "in_progress", "test", expected_version=v - 1)  # stale writer loses the race
    tasks.transition(s, t, "in_progress", "test", expected_version=v)
    tasks.transition(s, t, "completed", "test")
    assert not t.active and t.active_key is None
    with pytest.raises(tasks.TransitionError):
        tasks.transition(s, t, "in_progress", "test")
    assert [h["to"] for h in tasks.history(s, t.id)][-1] == "completed"
    e = tasks.create(s, run="r1", turbine_id="A-01", kind="emergency", plan_id=None, alert_id=None, action="x")  # allowed again after completion
    tasks.transition(s, e, "assigned", "engine")  # emergency protocol may assign without the approval step…
    tasks.transition(s, e, "awaiting_response", "engine")
    tasks.transition(s, e, "accepted", "t")
    with pytest.raises(tasks.TransitionError):
        tasks.transition(s, e, "in_progress", "t")  # …but never skip travel / arrival / safety clearance
