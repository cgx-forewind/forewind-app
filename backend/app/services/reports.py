"""Report generation from recorded facts only (DB rows, model evaluation files, current engine state). No LLM."""
from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd

from ..config import settings
from ..database.db import Alert, EngineEvent, Job, Report, Task, Technician, new_id, now_ms
from . import finance, fleet, tasks
from .replay import DATA_SOURCE, replay

KINDS = {"ops": "Two-week operational report", "maint": "Maintenance history report", "inc": "Incident report", "perf": "Model & maintenance performance report",
         "executive": "Executive summary", "maintenance_summary": "Maintenance summary"}
_SYN_HISTORY = [  # SYNTHETIC past work orders, only shown when the demo ledger is enabled
    ("WO-S01", "Planned", "Generator bearing inspection and regrease", 6, 9800, 21),
    ("WO-S02", "Inspection", "Gearbox borescope inspection", 4, 4200, 48),
    ("WO-S03", "Reactive", "Hydraulic pump replacement after trip", 14, 52000, 95),
    ("WO-S04", "Planned", "Gearbox oil change and filter", 5, 7600, 130),
]


def _header(title: str) -> list[str]:
    st = replay.status()
    return [f"# {title}", f"Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M UTC} · model {replay.model_version}",
            f"Data mode: HISTORICAL REPLAY — {DATA_SOURCE}; scenario '{st.get('scenario_id')}' (CARE event {st.get('event_id')}, source time {st.get('source_cursor')}).",
            "Simulated elements: technicians, calls, electricity prices, cost assumptions, maintenance outcomes. Failure probability and RUL: unavailable.", ""]


def performance_kpis() -> list[dict]:
    m = replay.metrics or {}
    farm = (replay.scenario or {}).get("farm")
    ad = ((m.get("farms") or {}).get(farm) or {}).get("anomaly_detector") or {}
    nb = ((m.get("farms") or {}).get(farm) or {}).get("normal_behavior") or {}
    t = (ad.get("operational_alerts") or {}).get("test") or {}
    det = ad.get("chosen_detector")
    care = ((ad.get("detector_comparison") or {}).get(det) or {}).get("test", {}).get("care")
    f = lambda v, d=2, suf="": "n/a" if v is None else f"{v:.{d}f}{suf}"  # noqa: E731
    bearing = [r["test_heldout_normal_events"]["mae"] for c, r in (nb.get("channels") or {}).items() if "bearing" in c and r["test_heldout_normal_events"]["mae"] is not None]
    return [{"label": "Test event detection rate", "value": f(t.get("event_detection_rate"))}, {"label": "Test alert precision", "value": f(t.get("event_precision"))},
            {"label": "False alarms / turbine-year", "value": f(t.get("false_alarms_per_turbine_year"), 1)},
            {"label": "Median lead time (test)", "value": f(t.get("median_lead_time_hours"), 0, " h")},
            {"label": "CARE score (test)", "value": f(care)}, {"label": "Bearing NBM MAE (test)", "value": f(sum(bearing) / len(bearing) if bearing else None, 2, " °C")}]


def pred_vs_obs() -> list[dict]:
    """Held-out TEST events of the active farm: what the frozen model did vs what the dataset documents."""
    m = replay.metrics or {}
    farm = (replay.scenario or {}).get("farm")
    per = ((((m.get("farms") or {}).get(farm) or {}).get("anomaly_detector") or {}).get("operational_alerts") or {}).get("test", {}).get("per_event", {})
    out = []
    for eid, r in per.items():
        first = r.get("first_alert")
        pred = None if not first else replay.to_wall(pd.Timestamp(first)) if replay.ready else None
        if r["label"] == "anomaly":
            res = "Missed" if not r["detected"] else ("Detected early" if (r.get("lead_time_hours_before_event_end") or 0) > 0 else "Late warning")
            obs = f"{r.get('description') or 'anomaly'} (CARE event {eid})"
        else:
            res = "False positive" if r["detected"] else "Correctly quiet"
            obs = f"Normal operation (CARE event {eid})"
        lead = r.get("lead_time_hours_before_event_end")
        out.append({"turbineId": f"{farm}-{int(r['asset_id']):02d} · ev {eid}", "predicted": pred, "firstAlertSource": first, "observed": obs,
                    "errorDays": None if lead is None else round(lead / 24, 1), "result": res})
    return out


def payload(s) -> dict:
    """Legacy frontend contract GET /reports."""
    hist = []
    for t in s.query(Task).filter_by(scenario_run=replay.run_id, state="completed").all():
        job = s.query(Job).filter_by(task_id=t.id).first()
        tech = s.get(Technician, t.tech_id)
        h = tasks.history(s, t.id)
        start = next((x["ts"] for x in h if x["to"] == "in_progress"), t.created_at)
        hist.append({"id": t.id, "turbineId": t.turbine_id, "date": h[-1]["ts"], "type": "Planned" if t.kind == "planned" else "Reactive", "action": t.action,
                     "durationH": round(max(h[-1]["ts"] - start, 0) / 3.6e6, 1), "tech": tech.name if tech else t.tech_id, "cost": job.planned_cost if job else 0,
                     "outcome": "Completed in this session (simulated outcome)"})
    if settings.seed_demo_ledger and replay.ready:
        tb = replay.turbines()
        for i, (wid, typ, action, dur, cost, days) in enumerate(_SYN_HISTORY):
            hist.append({"id": wid, "turbineId": tb[i % len(tb)], "date": now_ms() - days * 86_400_000, "type": typ, "action": action, "durationH": dur,
                         "tech": "—", "cost": cost, "outcome": "SYNTHETIC demo ledger entry"})
    incidents = [{"id": a.id, "turbineId": a.turbine_id, "date": a.raised_at, "severity": "Red" if a.level == "red" else "Yellow",
                  "summary": f"{(a.detail or {}).get('component', 'component')}: risk index {a.risk_index:.2f} (source row {a.source_ts})" if a.risk_index is not None else "alert",
                  "resolved": a.status == "resolved"} for a in s.query(Alert).filter_by(scenario_run=replay.run_id).order_by(Alert.raised_at.desc()).all()]
    return {"history": hist, "incidents": incidents, "predVsObs": pred_vs_obs() if replay.ready else [], "performance": performance_kpis(),
            "trend": fleet.fleet_trend_14d() if replay.ready else [],
            "notes": {"predVsObs": "Held-out TEST events of the active farm, frozen model. 'predicted' = first alert (time-shifted).",
                      "trend": "Fleet mean bearing-temperature residual (°C) and drive-train vibration (dataset unit) over the last 14 replay days."}}


def generate(s, kind: str, actor: str, turbine: str | None = None, task: Task | None = None) -> dict:
    if kind not in KINDS:
        raise ValueError(f"unknown report kind '{kind}' (allowed: {', '.join(KINDS)})")
    lines = _header(KINDS[kind] + (f" — {turbine}" if turbine else ""))
    fin = finance.summary(s)
    data: dict = {"kind": kind}
    if replay.ready:
        rows = [(t, fleet.prediction_contract(t)) for t in replay.turbines()]
        lines += ["## Fleet status", *[f"- {t}: {p['risk_level'] or 'no data'}, risk index {p['risk_index'] if p['risk_index'] is None else round(p['risk_index'], 2)}, "
                                       f"{p.get('channel_label', '')} residual {p['temperature_residual'] if p['temperature_residual'] is None else round(p['temperature_residual'], 1)}" for t, p in rows], ""]
        data["fleet"] = [{"turbine_id": t, "risk_level": p["risk_level"], "risk_index": p["risk_index"]} for t, p in rows]
    alerts = s.query(Alert).filter_by(scenario_run=replay.run_id).order_by(Alert.raised_at).all()
    if turbine:
        alerts = [a for a in alerts if a.turbine_id == turbine]
    lines += ["## Alerts", *([f"- {a.id} {a.turbine_id} {a.level.upper()} ({a.status}) — {(a.detail or {}).get('channel')}: residual {(a.detail or {}).get('residual')}, source row {a.source_ts}" for a in alerts] or ["- none"]), ""]
    if kind in ("maintenance_summary", "maint", "inc", "ops"):
        tq = s.query(Task).filter_by(scenario_run=replay.run_id)
        for t in ([task] if task else tq.all()):
            tech = s.get(Technician, t.tech_id) if t.tech_id else None
            lines += [f"## Task {t.id} — {t.turbine_id} ({t.kind}, {t.state})", f"- Action: {t.action}", f"- Technician: {tech.name if tech else 'n/a'} (synthetic roster)",
                      *[f"- {datetime.fromtimestamp(h['ts'] / 1000):%H:%M:%S} {h['from'] or '∅'} → {h['to']} by {h['actor']}{' — ' + h['note'] if h['note'] else ''}" for h in tasks.history(s, t.id)],
                      f"- Safety clearance confirmed: {'yes' if t.clearance_confirmed_at else 'no'}", f"- Notes: {t.completion_notes or 'n/a'}", f"- Findings: {t.findings or 'n/a'}", ""]
    if kind in ("executive", "ops", "perf", "maintenance_summary"):
        r, p = fin["realized"], fin["projected"]
        lines += ["## Financials (simulated cost assumptions)", f"- Source: {fin['source']}", f"- Maintenance spend: €{r['spend']:,.0f} · avoided cost (hypothetical): €{r['avoided']:,.0f}",
                  f"- Open jobs: {p['openJobs']} · projected pending effect: €{p['pendingSavings']:,.0f} (not realised)", ""]
    if kind in ("perf", "ops"):
        lines += ["## Model performance (held-out test events)", *[f"- {k['label']}: {k['value']}" for k in performance_kpis()], ""]
    ev = s.query(EngineEvent).filter_by(scenario_run=replay.run_id).order_by(EngineEvent.seq).all()
    if turbine:
        ev = [e for e in ev if e.turbine_id in (turbine, None)]
    lines += ["## Engine decision log", *([f"- step {e.step} [{e.actor}] {e.title}" for e in ev] or ["- none"])]
    rep = Report(id=new_id("REP"), kind=kind, title=KINDS[kind], created_at=now_ms(), created_by=actor, turbine_id=turbine, body="\n".join(lines), data=data, scenario_run=replay.run_id)
    s.add(rep)
    s.flush()
    return to_dict(rep)


def to_dict(r: Report, body: bool = True) -> dict:
    d = {"id": r.id, "kind": r.kind, "title": r.title, "created_at": r.created_at, "created_by": r.created_by, "turbine_id": r.turbine_id}
    if body:
        d.update({"body": r.body, "data": r.data})
    return d
