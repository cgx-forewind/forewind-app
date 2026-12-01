"""REST API. `/api/*` is the documented engine API; `/api/engine/*` keeps the existing frontend's contract
(backend/openapi.yaml of the original app) on top of the very same services."""
from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import StreamingResponse

from ..config import SAFETY_CHECKLIST, settings
from ..database import db
from ..database.db import Advisory, Alert, AuditLog, Call, EngineEvent, Plan, Report, Task, Technician
from ..intelligence import llm_agent
from ..intelligence import maintenance_optimizer as opt
from ..intelligence import orchestrator as orch
from ..schemas import models as m
from ..services import demo, finance, fleet, reports, snapshot, tasks
from ..services.auth import User, current_user, require
from ..services.replay import DATA_SOURCE, replay

api = APIRouter(prefix="/api")
legacy = APIRouter(prefix="/api/engine", tags=["frontend contract"])
U = Depends(current_user)


def _ready() -> None:
    if not replay.ready:
        raise HTTPException(503, {"error": "Engine unavailable: " + (replay.load_error or "no scenario running"), "data_mode": "unavailable"})


def _turbine(tid: str) -> str:
    _ready()
    if tid not in replay.turbines():
        raise HTTPException(404, {"error": f"Unknown turbine '{tid}'."})
    return tid


def _tech_scope(user: User, turbine: str) -> None:
    if user.role == "technician":
        if not user.tech_id:  # a technician identity that is not mapped to a roster entry owns no task
            raise HTTPException(403, {"error": "Technicians can only access the turbine of their own task."})
        with db.session() as s:
            if not s.query(Task).filter_by(scenario_run=replay.run_id, turbine_id=turbine, tech_id=user.tech_id).first():
                raise HTTPException(403, {"error": "Technicians can only access the turbine of their own task."})


def _page(items: list, limit: int, offset: int) -> dict:
    return {"total": len(items), "limit": limit, "offset": offset, "items": items[offset: offset + limit]}


# ------------------------------------------------------------------ system
@api.get("/health", tags=["system"])
def health():
    return {"status": "ok", "service": "forewind-engine"}


@api.get("/readiness", tags=["system"])
def readiness(response: Response):
    ok = replay.ready
    if not ok:
        response.status_code = 503
    return {"ready": ok, "models_loaded": bool(replay.models), "scenario_running": replay.frame is not None, "error": replay.load_error,
            "llm_configured": settings.llm_configured, "auth_mode": settings.auth_mode,
            "operations_mode": settings.operations_mode, "human_dispatch_authorization": settings.human_dispatch_authorization,
            "general_detector": {"available": bool(replay.general), "model_version": replay.general_version, "reason": replay.general_error, "role": "advisory only"},
            "storage": db.storage_info()}


@api.get("/assumptions", tags=["system"])
def assumptions_register(user: User = U):
    """Every assumed / simulated input behind kW, MWh, EUR and safety figures, with the env var that overrides it."""
    from ..services import assumptions

    return assumptions.register()


@api.get("/models/status", tags=["system"])
def models_status():
    man = replay.manifest or {}
    art = settings.artifacts_dir

    def st(name):
        p = art / name / "status.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"status": "unknown"}

    return {"loaded": bool(replay.models), "error": replay.load_error, "version": man.get("version"), "created_at": man.get("created_at"), "quick_mode": man.get("quick_mode"),
            "farms": list(replay.models), "artifact_integrity": "sha256 verified at load" if replay.models else None,
            "models": {"normal_behavior": {"status": "trained" if replay.models else "unavailable", "algorithm": "gradient-boosted trees, family selected per channel",
                                           "families": {f: {ch: m.kind for ch, m in fm.boosters.items()} for f, fm in replay.models.items()}},
                       "anomaly_detector": {"status": "trained" if replay.models else "unavailable", "chosen": {f: fm.detector.get("chosen") for f, fm in replay.models.items()},
                                            "thresholds": {f: fm.detector.get("thresholds") for f, fm in replay.models.items()}},
                       "general_anomaly_detector": {"status": "loaded" if replay.general else "unavailable", "reason": replay.general_error, "version": replay.general_version,
                                                    "role": "advisory only: informational / senior-review alerts, never dispatch",
                                                    "artifact_integrity": "sha256 verified at load" if replay.general else None,
                                                    "chosen": {f: fm.detector.get("chosen") for f, fm in replay.general.items()}},
                       "failure_classifier": st("failure_classifier"), "rul": st("rul")},
            "llm": {"configured": settings.llm_configured, "provider": "Databricks serving endpoint" if settings.llm_configured else None, "endpoint": settings.llm_endpoint or None}}


@api.get("/models/metrics", tags=["system"])
def models_metrics():
    if replay.metrics is None:
        raise HTTPException(503, {"error": "No evaluation metrics: models have not been trained (run scripts/train)."})
    return replay.metrics


@api.get("/data/status", tags=["system"])
def data_status():
    man_dir = settings.artifacts_dir.parents[1] / "data" / "manifests"
    ds = {}
    for k in ("care", "siemens", "greek"):
        p = man_dir / f"{k}.json"
        if p.exists():
            j = json.loads(p.read_text(encoding="utf-8"))
            ds[k] = {x: j.get(x) for x in ("name", "doi", "version", "license", "downloaded_at", "number_of_files")}
    return {"data_mode": "historical_replay" if replay.ready else "unavailable", "data_source": DATA_SOURCE, "replay": replay.status(), "datasets": ds,
            "training_data": (replay.manifest or {}).get("training_data"), "replay_scenarios": [{k: s.get(k) for k in ("id", "available", "farm", "event_id", "care_description", "partition", "rows")} for s in replay.scenarios()]}


@api.get("/events/stream", tags=["system"], summary="Server-sent events: emits whenever operational state changes")
async def stream(user: User = U):
    async def gen():
        last = None
        while True:
            with db.session() as s:
                sig = (replay.run_id, str(replay.cursor), s.query(EngineEvent).count(), s.query(Task).with_entities(Task.version).all().__repr__())
            if sig != last:
                last = sig
                yield f"data: {json.dumps({'run': sig[0], 'cursor': sig[1], 'events': sig[2]})}\n\n"
            await asyncio.sleep(1.0)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"cache-control": "no-store"})


# ------------------------------------------------------------------ dashboards
def _fleet_counts() -> dict:
    preds = [fleet.prediction_contract(t) for t in replay.turbines()]
    return {"turbines": len(preds), "green": sum(p["risk_level"] == "green" for p in preds), "yellow": sum(p["risk_level"] == "yellow" for p in preds),
            "red": sum(p["risk_level"] == "red" for p in preds), "no_data": sum(p["risk_level"] is None for p in preds)}


@api.get("/dashboard", tags=["dashboard"])
def dashboard(user: User = U):
    _ready()
    return {"role": user.role, **{"senior": dashboard_senior, "executive": dashboard_executive, "technician": dashboard_technician}[user.role](user)}


@api.get("/dashboard/senior", tags=["dashboard"])
def dashboard_senior(user: User = U):
    require(user, "senior")
    _ready()
    with db.session() as s:
        return {"data_mode": "historical_replay", "replay": replay.status(), "fleet": _fleet_counts(),
                "open_alerts": s.query(Alert).filter(Alert.scenario_run == replay.run_id, Alert.status != "resolved").count(),
                "plans_awaiting_approval": s.query(Plan).filter_by(scenario_run=replay.run_id, status="awaiting_approval").count(),
                "active_tasks": s.query(Task).filter_by(scenario_run=replay.run_id, active=True).count(),
                "watchlist": sorted(({"turbine_id": t, "risk_index": p["risk_index"], "risk_level": p["risk_level"]} for t in replay.turbines() if (p := fleet.prediction_contract(t))["risk_index"] is not None),
                                    key=lambda x: -x["risk_index"])[:5]}


@api.get("/dashboard/executive", tags=["dashboard"])
def dashboard_executive(user: User = U):
    require(user, "executive", "senior")
    _ready()
    with db.session() as s:
        return {"data_mode": "historical_replay", "fleet": _fleet_counts(), "finance": finance.summary(s),
                "critical_alerts": s.query(Alert).filter(Alert.scenario_run == replay.run_id, Alert.level == "red", Alert.status != "resolved").count()}


@api.get("/dashboard/technician", tags=["dashboard"])
def dashboard_technician(user: User = U):
    require(user, "technician")
    with db.session() as s:
        ts = s.query(Task).filter_by(scenario_run=replay.run_id, tech_id=user.tech_id).order_by(Task.created_at.desc()).all()
        return {"technician_id": user.tech_id, "tasks": [tasks.to_dict(s, t) for t in ts], "safety_checklist": SAFETY_CHECKLIST}


# ------------------------------------------------------------------ turbines
@api.get("/turbines", tags=["turbines"])
def turbines(user: User = U, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)):
    require(user, "senior", "executive")
    _ready()
    xy = fleet.layout(replay.turbines())
    return _page([fleet.ui_turbine(t, xy[t]) for t in replay.turbines()], limit, offset)


@api.get("/turbines/{tid}", tags=["turbines"])
def turbine(tid: str, user: User = U):
    _turbine(tid)
    _tech_scope(user, tid)
    return {**fleet.ui_turbine(tid, fleet.layout(replay.turbines())[tid]), "prediction": fleet.prediction_contract(tid)}


@api.get("/turbines/{tid}/sensors", tags=["turbines"])
def sensors(tid: str, user: User = U):
    _turbine(tid)
    _tech_scope(user, tid)
    row = replay.latest(tid)
    if row is None:
        return {"turbine_id": tid, "data_mode": "unavailable", "readings": None}
    fm = replay.fm()
    f = lambda v: None if v != v else float(v)  # noqa: E731
    return {"turbine_id": tid, "data_mode": "historical_replay", "data_source": DATA_SOURCE, "source_timestamp": str(row["ts"]), "timestamp": replay.to_wall(row["ts"]),
            "readings": {"wind_ms": f(row["wind"]), "power_fraction_of_rated": f(row["power"]), "power_kw_assumed_rating": fleet._kw(tid, row["power"]), "rotor_rpm": f(row["rotor_rpm"]),
                         "generator_rpm": f(row["gen_rpm"]), "ambient_c": f(row["ambient"]), **{c: f(row[c]) for c in fm.channels}},
            "channels": {c: {"label": fm.channel_meta[c]["label"], "unit": fm.channel_meta[c]["unit"]} for c in fm.channels}, "status_type_id": int(row["status_type_id"])}


@api.get("/turbines/{tid}/history", tags=["turbines"])
def history(tid: str, hours: int = Query(96, ge=1, le=24 * 60), channel: str | None = None, max_points: int = Query(600, ge=10, le=2000), user: User = U):
    _turbine(tid)
    _tech_scope(user, tid)
    return {"turbine_id": tid, "data_mode": "historical_replay", "hours": hours, "points": fleet.telemetry(tid, hours, channel, max_points)}


@api.get("/turbines/{tid}/prediction", tags=["turbines"], response_model=m.PredictionResponse)
def prediction(tid: str, user: User = U):
    require(user, "senior", "executive")
    return fleet.prediction_contract(_turbine(tid))


@api.get("/turbines/{tid}/anomalies", tags=["turbines"])
def anomalies(tid: str, hours: int = Query(24 * 14, ge=1, le=24 * 60), user: User = U):
    require(user, "senior")
    _turbine(tid)
    d = replay.rows(tid, hours=hours)
    th = replay.fm().detector["thresholds"]
    lv = d["level"].to_numpy()
    spans, start = [], None
    for i in range(len(d)):
        if lv[i] >= 1 and start is None:
            start = i
        if start is not None and (lv[i] == 0 or i == len(d) - 1):
            seg = d.iloc[start: i + 1]
            spans.append({"from_source": str(seg["ts"].iloc[0]), "to_source": str(seg["ts"].iloc[-1]), "max_level": {1: "yellow", 2: "red"}[int(seg["level"].max())],
                          "max_risk_index": float(seg["risk_index"].max())})
            start = None
    return {"turbine_id": tid, "detector": replay.fm().detector["chosen"], "thresholds": th, "note": "anomaly scores are not failure probabilities", "alert_periods": spans,
            "series": [{"sourceTs": p["sourceTs"], "ts": p["ts"], "anomaly": p["anomaly"], "risk": p["risk"], "level": p["level"]} for p in fleet.telemetry(tid, hours, None, 400)]}


@api.get("/turbines/{tid}/explanation", tags=["turbines"])
def explanation(tid: str, user: User = U):
    _turbine(tid)
    _tech_scope(user, tid)
    return fleet.explanation(tid)


# ------------------------------------------------------------------ alerts
@api.get("/alerts", tags=["alerts"])
def alerts(user: User = U, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)):
    require(user, "senior", "executive")
    with db.session() as s:
        return _page([orch.alert_dict(a) for a in s.query(Alert).filter_by(scenario_run=replay.run_id).order_by(Alert.raised_at.desc()).all()], limit, offset)


@api.get("/alerts/{aid}", tags=["alerts"])
def alert(aid: str, user: User = U):
    require(user, "senior", "executive")
    with db.session() as s:
        a = s.get(Alert, aid)
        if a is None:
            raise HTTPException(404, {"error": "Alert not found."})
        return orch.alert_dict(a)


@api.post("/alerts/{aid}/acknowledge", tags=["alerts"])
def alert_ack(aid: str, user: User = U):
    return orch.acknowledge_alert(aid, user)


@api.post("/alerts/{aid}/dispatch-authorization", tags=["alerts"], summary="Senior authorizes or declines the emergency call-out of a critical alert")
def alert_dispatch_authorization(aid: str, body: m.DispatchDecision, user: User = U):
    return orch.decide_dispatch(aid, body.decision, body.reason, user)


# ------------------------------------------------------------------ advisories (general anomaly detector — never dispatches)
@api.get("/advisories", tags=["advisories"])
def advisories(user: User = U, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)):
    require(user, "senior")
    with db.session() as s:
        rows = s.query(Advisory).filter_by(scenario_run=replay.run_id).order_by(Advisory.raised_at.desc()).all()
        return {**_page([orch.advisory_dict(a) for a in rows], limit, offset), "pathway": orch.GENERAL_PATHWAY, "available": bool(replay.general_by_turbine),
                "reason": None if replay.general_by_turbine else replay.general_error, "note": orch.ADVISORY_NOTE}


@api.post("/advisories/{aid}/acknowledge", tags=["advisories"])
def advisory_ack(aid: str, user: User = U):
    return orch.acknowledge_advisory(aid, user)


@api.get("/turbines/{tid}/general-anomaly", tags=["advisories"])
def general_anomaly(tid: str, user: User = U):
    require(user, "senior")
    return {"turbine_id": _turbine(tid), **fleet.general_anomaly(tid)}


# ------------------------------------------------------------------ maintenance
def _plan_dict(p: Plan) -> dict:
    return {"id": p.id, "alert_id": p.alert_id, "turbine_id": p.turbine_id, "kind": p.kind, "status": p.status, "selected_window_id": p.selected_window_id, "windows": p.windows,
            "candidates": p.candidates, "selection_note": p.selection_note, "created_at": p.created_at, "decided_at": p.decided_at, "decided_by": p.decided_by,
            "reject_reason": p.reject_reason, "explanation": opt.explain(p.windows or []) if p.kind == "planned" else "Emergency: optimisation bypassed.",
            "required_approvals": ["senior maintenance manager"] if p.kind == "planned" else ["emergency protocol", "on-site safety clearance"]}


@api.get("/maintenance/windows", tags=["maintenance"])
def windows(turbine_id: str, user: User = U):
    require(user, "senior")
    _turbine(turbine_id)
    with db.session() as s:
        ws = orch.compute_windows(s, turbine_id)
    return {"turbine_id": turbine_id, "windows": ws, "explanation": opt.explain(ws), "policy": "simulated demonstration thresholds — not SKF-approved limits",
            "recommended": next((w for w in ws if w["cheapestEligible"]), None), "rejected": [{"id": w["id"], "reasons": w["rejectionReasons"]} for w in ws if not w["eligible"]]}


@api.post("/maintenance/optimize", tags=["maintenance"])
def optimize(body: m.OptimizeRequest, user: User = U):
    require(user, "senior")
    _turbine(body.turbine_id)
    return orch.recompute_plan(body.turbine_id, user)


@api.get("/maintenance/plans", tags=["maintenance"])
def plans(user: User = U, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)):
    require(user, "senior")
    with db.session() as s:
        return _page([_plan_dict(p) for p in s.query(Plan).filter_by(scenario_run=replay.run_id).order_by(Plan.created_at.desc()).all()], limit, offset)


@api.post("/maintenance/plans/{pid}/approve", tags=["maintenance"])
def plan_approve(pid: str, body: m.ApproveRequest, user: User = U):
    return orch.approve_plan(pid, body.window_id, user)


@api.post("/maintenance/plans/{pid}/reject", tags=["maintenance"])
def plan_reject(pid: str, body: m.RejectRequest, user: User = U):
    return orch.reject_plan(pid, body.reason, user)


# ------------------------------------------------------------------ technicians
@api.get("/technicians/ranking", tags=["technicians"])
def tech_ranking(turbine_id: str, emergency: bool = False, user: User = U):
    require(user, "senior")
    _turbine(turbine_id)
    with db.session() as s:
        c = orch.rank(s, turbine_id, emergency=emergency)
    q = [x for x in c if x["qualified"]]
    from ..intelligence import technician_dispatch as disp
    return {"turbine_id": turbine_id, "emergency": emergency, "selected": q[0] if q else None, "ranked": q, "rejected": [{"tech": x["tech"]["id"], "name": x["tech"]["name"], "reason": x["excluded"]} for x in c if not x["qualified"]],
            "explanation": disp.explain(c, emergency), "travel_time_note": disp.TRAVEL_NOTE, "synthetic_roster": True}


@api.get("/technicians", tags=["technicians"])
def technicians(user: User = U):
    with db.session() as s:
        ts = orch.techs(s)
    if user.role == "technician":
        return [t.ui() for t in ts if t.id == user.tech_id]
    return [t.ui(private=user.role == "senior") for t in ts]


@api.get("/technicians/{tech_id}", tags=["technicians"])
def technician(tech_id: str, user: User = U):
    if user.role == "technician" and tech_id != user.tech_id:
        raise HTTPException(403, {"error": "Technicians can only read their own record."})
    with db.session() as s:
        t = next((x for x in orch.techs(s) if x.id == tech_id), None)
    if t is None:
        raise HTTPException(404, {"error": "Technician not found."})
    return t.ui(private=user.role in ("senior", "technician"))


@api.post("/technicians/availability", tags=["technicians"])
def availability(body: m.AvailabilityRequest, user: User = U):
    tech_id = user.tech_id if user.role == "technician" else body.technician_id
    if user.role == "executive" or not tech_id:
        raise HTTPException(403, {"error": "Only a technician (own record) or the senior can change availability."})
    with db.WRITE_LOCK, db.session() as s:
        t = s.get(Technician, tech_id)
        if t is None:
            raise HTTPException(404, {"error": "Technician not found."})
        t.status = body.status
        db.audit(s, user.email, user.role, "technician.availability", tech_id, status=body.status)
    return {"technician_id": tech_id, "status": body.status}


# ------------------------------------------------------------------ tasks
@api.get("/tasks", tags=["tasks"])
def task_list(user: User = U, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)):
    with db.session() as s:
        q = s.query(Task).filter_by(scenario_run=replay.run_id)
        if user.role == "technician":
            if not user.tech_id:  # unmapped technician identity: no tasks (never the unassigned ones)
                return _page([], limit, offset)
            q = q.filter_by(tech_id=user.tech_id)
        return _page([tasks.to_dict(s, t) for t in q.order_by(Task.created_at.desc()).all()], limit, offset)


@api.get("/tasks/{task_id}", tags=["tasks"])
def task_get(task_id: str, user: User = U):
    with db.session() as s:
        return tasks.to_dict(s, orch._task(s, task_id, user, need_owner=False))


@api.post("/tasks/{task_id}/respond", tags=["tasks"])
def task_respond(task_id: str, body: m.RespondRequest, user: User = U):
    return orch.respond_task(task_id, body.action, user, body.reason)


@api.post("/tasks/{task_id}/transition", tags=["tasks"])
def task_transition(task_id: str, body: m.TransitionRequest, user: User = U):
    return orch.advance_task(task_id, body.to, body.clearance, user)


@api.post("/tasks/{task_id}/complete", tags=["tasks"])
def task_complete(task_id: str, body: m.CompleteRequest, user: User = U):
    return orch.complete_task(task_id, body.notes, body.findings, user)


# ------------------------------------------------------------------ agent
@api.post("/agent/chat", tags=["agent"])
def agent_chat(body: m.ChatRequest, user: User = U):
    if body.reset:
        llm_agent.forget(user)
    return llm_agent.chat(body.message, user, body.turbine_id)


@api.post("/agent/reset", tags=["agent"], summary="Forget this user's assistant conversation")
def agent_reset(user: User = U):
    return {"forgotten_turns": llm_agent.forget(user)}


@api.get("/agent/activity", tags=["agent"])
def agent_activity(user: User = U, limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    require(user, "senior", "executive")
    with db.session() as s:
        ev = s.query(EngineEvent).filter_by(scenario_run=replay.run_id).order_by(EngineEvent.seq.desc()).all()
        return _page([{"id": e.id, "ts": e.ts, "step": e.step, "title": e.title, "status": e.status, "explanation": e.explanation, "details": e.details, "turbine_id": e.turbine_id, "actor": e.actor} for e in ev], limit, offset)


@api.get("/agent/incidents", tags=["agent"])
def agent_incidents(user: User = U):
    require(user, "senior", "executive")
    with db.session() as s:
        out = []
        for a in s.query(Alert).filter_by(scenario_run=replay.run_id, level="red").all():
            c = s.query(Call).filter_by(alert_id=a.id).first()
            t = s.query(Task).filter_by(alert_id=a.id).first()
            out.append({"alert": orch.alert_dict(a), "call": orch.call_dict(c) if c else None, "task_state": t.state if t else None})
        return out


@api.get("/agent/calls", tags=["agent"])
def agent_calls(user: User = U):
    with db.session() as s:
        cs = s.query(Call).filter_by(scenario_run=replay.run_id).order_by(Call.started_at.desc()).all()
        if user.role == "technician":
            cs = [c for c in cs if user.tech_id in (c.queue or [])[: c.candidate_idx + 1]]
        return [orch.call_dict(c) for c in cs]


@api.post("/agent/calls/{call_id}/respond", tags=["agent"])
def agent_call_respond(call_id: str, body: m.CallRespondRequest, user: User = U):
    return orch.respond_call(call_id, body.action, user)


@api.get("/audit", tags=["system"])
def audit_log(user: User = U, limit: int = Query(100, ge=1, le=500)):
    require(user, "senior")
    with db.session() as s:
        return [{"ts": a.ts, "actor": a.actor, "role": a.role, "action": a.action, "target": a.target, "ok": a.ok, "detail": a.detail} for a in s.query(AuditLog).order_by(AuditLog.id.desc()).limit(limit).all()]


# ------------------------------------------------------------------ reports
@api.get("/reports", tags=["reports"])
def report_list(user: User = U):
    require(user, "senior", "executive")
    with db.session() as s:
        rs = s.query(Report).filter_by(scenario_run=replay.run_id).order_by(Report.created_at.desc()).all()
        return [reports.to_dict(r, body=False) for r in rs if user.role == "senior" or r.kind == "executive"]


@api.post("/reports/generate", tags=["reports"])
def report_generate(body: m.ReportRequest, user: User = U):
    require(user, "senior", "executive")
    if user.role == "executive" and body.kind != "executive":
        raise HTTPException(403, {"error": "Executives can generate the executive summary only."})
    _ready()
    with db.session() as s:
        return reports.generate(s, body.kind, user.email, body.turbine_id)


@api.get("/reports/{rid}", tags=["reports"])
def report_get(rid: str, user: User = U):
    require(user, "senior", "executive")
    with db.session() as s:
        r = s.get(Report, rid)
        if r is None or (user.role == "executive" and r.kind != "executive"):
            raise HTTPException(404, {"error": "Report not found."})
        return reports.to_dict(r)


# ------------------------------------------------------------------ demo / replay control
def _demo_guard(user: User) -> None:
    if not (user.demo or user.role == "senior"):
        raise HTTPException(403, {"error": "Replay control requires demo mode or the senior role."})


@api.get("/demo/scenarios", tags=["demo"])
def demo_scenarios(user: User = U):
    return {"scenarios": demo.scenarios(), "current": replay.status(), "simulated_parts": ["technician responses", "calls", "prices", "costs", "maintenance outcome"]}


@api.post("/demo/start", tags=["demo"])
def demo_start(body: m.DemoStart, user: User = U):
    _demo_guard(user)
    from ..services import ticker as _tk
    _tk.set_speed(0)  # a new scenario always starts paused
    try:
        return demo.start(body.scenario_id)
    except KeyError as e:
        raise HTTPException(404, {"error": str(e).strip("'\"")}) from e
    except (ValueError, RuntimeError) as e:
        raise HTTPException(409, {"error": str(e)}) from e


@api.post("/demo/advance", tags=["demo"])
def demo_advance(body: m.DemoAdvance, user: User = U):
    _demo_guard(user)
    _ready()
    if body.run_script:
        sc = next((x for x in demo.scenarios() if x["id"] in (replay.scenario["id"],)), None)
        return {"log": demo.run_script(sc["script"] if sc else []), **replay.status()}
    if body.simulate:
        if body.simulate == "script":
            raise HTTPException(422, {"error": "use run_script"})
        return {"result": demo.simulate(body.simulate), **replay.status()}
    return demo.advance(body.hours if (body.hours or not body.until) else None, body.until) if (body.hours or body.until) else demo.advance(hours=6)


@api.post("/demo/script/{scenario_id}", tags=["demo"], summary="Start a scenario and run its whole scripted workflow (acceptance test helper)")
def demo_script(scenario_id: str, user: User = U):
    _demo_guard(user)
    sc = next((x for x in demo.scenarios() if x["id"] == scenario_id), None)
    if sc is None:
        raise HTTPException(404, {"error": "unknown scenario"})
    if not sc["available"]:
        raise HTTPException(409, {"error": sc.get("reason") or "scenario unavailable"})
    st = demo.start(scenario_id)
    return {"started": st, "log": demo.run_script(sc["script"]), "status": replay.status()}


@api.post("/demo/reset", tags=["demo"])
def demo_reset(user: User = U):
    _demo_guard(user)
    first = next((s["id"] for s in replay.scenarios() if s.get("available") and s["id"] == "healthy"), None) or next((s["id"] for s in replay.scenarios() if s.get("available")), None)
    if first is None:
        raise HTTPException(503, {"error": "No replay scenario available."})
    return demo.start(first)


# ------------------------------------------------------------------ existing frontend contract
@legacy.get("/snapshot")
def legacy_snapshot(user: User = U):
    return snapshot.build(user)


@legacy.get("/turbines/{tid}/telemetry")
def legacy_telemetry(tid: str, hours: int = Query(96, ge=1, le=24 * 60), user: User = U):
    _turbine(tid)
    _tech_scope(user, tid)
    return fleet.telemetry(tid, hours)


@legacy.get("/reports")
def legacy_reports(user: User = U):
    require(user, "senior", "executive")
    with db.session() as s:
        return reports.payload(s)


@legacy.post("/assistant")
def legacy_assistant(body: m.LegacyAssistant, user: User = U):
    r = llm_agent.chat(body.message, user, body.turbineId)
    return {"text": r["text"], "refs": r.get("refs"), "report": r.get("report"), "llm": r.get("llm"), "toolsUsed": r.get("toolsUsed")}


def _focus_plan_id() -> str | None:
    """The plan the single-incident UI is showing (snapshot focus). The UI's approve/reject must act on THAT plan, not on
    whichever plan is newest: background turbines raise their own alerts/plans while the replay advances."""
    with db.session() as s:
        _, plan, _, _ = snapshot.focus(s)
        return plan.id if plan is not None and plan.kind == "planned" else None


@legacy.post("/plans/approve", status_code=204)
def legacy_approve(body: m.LegacyApprove, user: User = U):
    orch.approve_plan(_focus_plan_id(), body.windowId, user)


@legacy.post("/plans/reject", status_code=204)
def legacy_reject(body: m.LegacyReject, user: User = U):
    orch.reject_plan(_focus_plan_id(), body.reason or "", user)


@legacy.post("/plans/recompute", status_code=204)
def legacy_recompute(user: User = U):
    require(user, "senior")
    with db.session() as s:
        a, _, _, _ = snapshot.focus(s)
    if a is None:
        raise HTTPException(409, {"error": "No open alert to plan for."})
    orch.recompute_plan(a.turbine_id, user)


@legacy.post("/assignments/{aid}/accept", status_code=204)
def legacy_accept(aid: str, user: User = U):
    orch.respond_task(aid, "accept", user)


@legacy.post("/assignments/{aid}/decline", status_code=204)
def legacy_decline(aid: str, body: m.LegacyReject, user: User = U):
    orch.respond_task(aid, "decline", user, body.reason or "")


@legacy.post("/assignments/{aid}/advance", status_code=204)
def legacy_advance(aid: str, body: m.LegacyAdvance, user: User = U):
    if body.status not in ("travelling", "arrived", "cleared", "in_progress"):
        raise HTTPException(422, {"error": f"unsupported status '{body.status}'"})
    orch.advance_task(aid, body.status, body.clearance, user)


@legacy.post("/assignments/{aid}/complete", status_code=204)
def legacy_complete(aid: str, body: m.LegacyComplete, user: User = U):
    orch.complete_task(aid, body.notes, body.findings, user)


@legacy.post("/calls/respond", status_code=204)
def legacy_call(body: m.LegacyCall, user: User = U):
    orch.respond_call(None, body.action, user)


@legacy.post("/dispatch/decide", status_code=204)
def legacy_dispatch(body: m.DispatchDecision, user: User = U):
    orch.decide_dispatch(None, body.decision, body.reason, user)


@legacy.post("/advisories/{aid}/acknowledge", status_code=204)
def legacy_advisory_ack(aid: str, user: User = U):
    orch.acknowledge_advisory(aid, user)


@legacy.post("/notices/{nid}/read", status_code=204)
def legacy_notice(nid: str, user: User = U):
    snapshot.mark_notice_read(nid, user)


# ------------------------------------------------------------------ replay ticker (seamless x60 / x600 / x6000)
from ..services import ticker as _ticker  # noqa: E402


@api.get("/demo/ticker", tags=["demo"])
def ticker_status(user: User = U):
    return _ticker.status()


@api.post("/demo/ticker", tags=["demo"], summary="Auto-advance the replay: speed 0 (pause) | 60 | 600 | 6000, optional pause_on yellow|red")
def ticker_set(body: dict, user: User = U):
    _demo_guard(user)
    _ready()
    try:
        return _ticker.set_speed(int(body.get("speed", 0)), body.get("pause_on"))
    except (TypeError, ValueError) as e:
        raise HTTPException(422, {"error": str(e)}) from e
