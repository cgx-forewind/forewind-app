"""GET /api/engine/snapshot — the contract the existing frontend polls (src/contracts.ts), role-scoped on the server.

technician : own assignment / call / notices only; no finance, no plan economics, no other technicians' phone or location
executive  : fleet, finance and business notices; no technician phone numbers or locations
senior     : everything
"""
from __future__ import annotations

from ..config import SAFETY_CHECKLIST, settings
from ..database import db
from ..database.db import Advisory, Alert, Call, EngineEvent, Job, Notice, Plan, Task, Technician, now_ms
from ..intelligence import orchestrator as orch
from . import finance, fleet, tasks
from .auth import User
from .replay import DATA_SOURCE, replay

EMPTY_FIN = {"realized": {k: 0 for k in ("spend", "avoided", "savings", "lostRevenue", "plannedSpend", "reactiveSpend", "prevented", "predicted", "plannedJobs", "reactiveJobs", "programCost", "roi")},
             "projected": {k: 0 for k in ("pendingSavings", "exposure", "upcomingCost", "upcomingLost", "openJobs")}, "monthly": [],
             "assumptions": {"reactiveFailureCost": 0, "plannedJobCost": 0, "emergencyJobCost": 0}}


def focus(s) -> tuple[Alert | None, Plan | None, Task | None, Call | None]:
    """The incident the single-plan UI shows: most severe, most recent alert of this run and its plan/task/call."""
    alerts = s.query(Alert).filter_by(scenario_run=replay.run_id).all()
    if not alerts:
        return None, None, None, None
    # the existing UI presents ONE incident: the replay's focus turbine first, then unresolved, most severe, most recent.
    # Alerts on other turbines stay available through GET /api/alerts and /api/maintenance/plans.
    ft = (replay.scenario or {}).get("focus_turbine_id")
    a = sorted(alerts, key=lambda x: (x.turbine_id == ft, x.status != "resolved", x.level == "red", x.raised_at))[-1]
    task = s.query(Task).filter_by(scenario_run=replay.run_id, turbine_id=a.turbine_id).order_by(Task.created_at.desc()).first()
    plan = s.query(Plan).filter_by(scenario_run=replay.run_id, turbine_id=a.turbine_id).filter(Plan.status != "superseded").order_by(Plan.created_at.desc()).first()
    call = s.query(Call).filter_by(scenario_run=replay.run_id, turbine_id=a.turbine_id).order_by(Call.started_at.desc()).first()
    return a, plan, task, call


def _scenario(a, plan, task, call) -> dict:
    if a is None:
        return {"kind": "none", "turbineId": None, "phase": "idle"}
    kind = "red" if (call is not None or a.level == "red") else "yellow"
    phase = "alert"
    if task is not None:
        st = task.state
        phase = {"completed": "completed", "escalated": "escalated", "in_progress": "underway", "awaiting_safety_clearance": "underway" if task.clearance_confirmed_at else "assigned",
                 "awaiting_response": "calling" if kind == "red" else "assigned", "declined": "calling" if kind == "red" else "assigned", "cancelled": "alert"}.get(st, "assigned")
    elif plan is not None:
        phase = {"awaiting_approval": "proposed", "approved": "approved", "rejected": "alert"}.get(plan.status, "alert")
    if call is not None and call.status == "escalated":
        phase = "escalated"
    return {"kind": kind, "turbineId": a.turbine_id, "phase": phase}


def assignment_dict(s, t: Task) -> dict:
    return {"id": t.id, "turbineId": t.turbine_id, "techId": t.tech_id, "kind": t.kind, "status": tasks.ui_status(t), "windowId": t.window_id,
            "offeredAt": t.offered_at or t.created_at, "acceptedAt": t.accepted_at, "etaMin": round(t.eta_min or 0), "action": t.action,
            "declineReason": t.decline_reason, "completionNotes": t.completion_notes, "findings": t.findings, "history": tasks.ui_history(s, t),
            "state": t.state, "version": t.version, "clearance": t.clearance or [], "simulated": True}


def build(user: User) -> dict:
    with replay.lock:  # a scenario switch swaps the replay state under this lock; never build from a half-switched state
        return _build(user)


def _build(user: User) -> dict:
    base = {"site": {"name": settings.site_name}, "serverTime": now_ms(), "dataAgeMin": 0,
            "me": {"role": user.role, **({"techId": user.tech_id} if user.tech_id else {}), "demoAuth": user.demo},
            "fleet": [], "predictions": {}, "technicians": [], "events": [], "windows": [], "selectedWindowId": None, "approval": "none", "candidates": [],
            "selectionNote": "", "assignment": None, "call": None, "notices": [], "jobs": [], "finance": EMPTY_FIN,
            "scenario": {"kind": "none", "turbineId": None, "phase": "idle"}, "upcomingTasks": [], "safetyChecklist": SAFETY_CHECKLIST, "activity": [],
            "dataMode": {"mode": "unavailable", "label": "Unavailable", "detail": replay.load_error or "No scenario running"},
            "modelStatus": {"loaded": bool(replay.models), "version": replay.model_version, "error": replay.load_error},
            # phase 3 (additive keys; older clients ignore them)
            "advisories": [], "dispatchAuthorization": None,
            "operations": {"mode": settings.operations_mode, "humanDispatchAuthorization": settings.human_dispatch_authorization,
                           "callsSimulated": True, "assignmentsSimulated": True,
                           "label": "Simulated operations (hackathon demo)" if not settings.real_operations else "Real operations mode — human authorization enforced"}}
    if not replay.ready:
        return base
    st = replay.status()
    with db.session() as s:
        a, plan, task, call = focus(s)
        sc = _scenario(a, plan, task, call)
        act = {t.turbine_id: t for t in s.query(Task).filter_by(scenario_run=replay.run_id, active=True).all()}
        pend = {p.turbine_id for p in s.query(Plan).filter_by(scenario_run=replay.run_id, status="awaiting_approval").all()}
        xy = fleet.layout(replay.turbines())
        fl, preds = [], {}
        for t in replay.turbines():
            tk = act.get(t)
            maint = "none"
            if tk is not None:
                maint = ("in_progress" if tk.state == "in_progress" or (tk.state == "awaiting_safety_clearance" and tk.clearance_confirmed_at)
                         else "emergency" if tk.kind == "emergency" else "dispatching" if tk.state in {"awaiting_response", "accepted", "travelling", "arrived", "awaiting_safety_clearance"} else "scheduled")
            elif t in pend:
                maint = "awaiting_approval"
            fl.append(fleet.ui_turbine(t, xy[t], maint, in_maintenance=bool(tk and tk.state == "in_progress")))
            p = fleet.ui_prediction(t)
            if p:
                preds[t] = p
        me_name = None
        techs = []
        for r in orch.techs(s):
            own = user.role == "technician" and r.id == user.tech_id
            if own:
                me_name = r.name
            if user.role == "technician" and not own:
                continue  # technicians do not receive colleagues' records
            techs.append(r.ui(private=user.role == "senior" or own))
        events = [{"id": e.id, "ts": e.ts, "step": e.step, "title": e.title, "status": e.status, "explanation": e.explanation, "details": e.details or [],
                   "turbineId": e.turbine_id, "actor": e.actor} for e in s.query(EngineEvent).filter_by(scenario_run=replay.run_id).order_by(EngineEvent.seq).all()]
        notices = []
        for n in s.query(Notice).filter_by(scenario_run=replay.run_id).order_by(Notice.ts.desc()).limit(60).all():
            if user.role not in (n.roles or []):
                continue
            if user.role == "technician" and n.tech_id and n.tech_id != user.tech_id:
                continue
            notices.append({"id": n.id, "ts": n.ts, "roles": [user.role], "severity": n.severity, "title": n.title, "body": n.body, "read": user.role in (n.read_by or []), "link": n.link})
        jobs = [finance.job_dict(j) for j in s.query(Job).filter(Job.scenario_run == replay.run_id, Job.status != "cancelled").all()]
        assignment = assignment_dict(s, task) if task is not None and task.tech_id else None
        call_d = None
        if call is not None:
            call_d = {"id": call.id, "turbineId": call.turbine_id, "candidateIdx": call.candidate_idx, "attempts": call.attempts or [], "status": call.status,
                      "transcript": call.transcript or [], "startedAt": call.started_at, "simulated": True}
        out = {**base, "site": {"name": f"{replay.scenario['site']} (anonymised)"}, "dataAgeMin": round(max((fleet.data_age_min(t) or 0) for t in [st["focus_turbine_id"]]), 1), "fleet": fl, "predictions": preds, "technicians": techs,
               "events": events, "notices": notices, "jobs": jobs, "scenario": sc, "assignment": assignment, "call": call_d,
               "activity": [{"id": "replay", "ts": now_ms(), "text": f"Replay cursor at source time {st['source_cursor']} (CARE event {st['event_id']})"}],
               "dataMode": {"mode": "historical_replay", "label": "Historical replay", "source": DATA_SOURCE, "scenarioId": st["scenario_id"], "eventId": st["event_id"],
                            "sourceCursor": st["source_cursor"], "sourceStart": st["source_start"], "sourceEnd": st["source_end"], "progress": st["progress"], "atEnd": st["at_end"],
                            "careLabel": st["care_label"], "careDescription": st["care_description"], "partition": st["partition"], "focusTurbineId": st["focus_turbine_id"],
                            "detail": "Sensor values are real CARE records replayed and time-shifted to now. Technicians, calls, prices, costs and maintenance outcomes are simulated.",
                            "simulated": ["technicians", "calls", "electricity prices", "cost assumptions", "maintenance outcome", "rated power (assumed)"]},
               "replay": st}
        if user.role == "senior":
            out["advisories"] = [orch.advisory_dict(x) for x in s.query(Advisory).filter_by(scenario_run=replay.run_id).order_by(Advisory.raised_at.desc()).limit(30).all()]
        if user.role in ("senior", "executive") and a is not None and a.level == "red":
            auth = (a.detail or {}).get("dispatch_authorization")
            if auth:
                out["dispatchAuthorization"] = {"alertId": a.id, "turbineId": a.turbine_id, "status": auth.get("status"), "decidedBy": auth.get("decided_by") if user.role == "senior" else None,
                                                "decidedAt": auth.get("decided_at"), "requestedAt": auth.get("requested_at"), "canDecide": user.role == "senior" and auth.get("status") == "pending"}
        if me_name:
            out["me"]["name"] = me_name
        if plan is not None:
            out.update({"windows": plan.windows or [], "selectedWindowId": plan.selected_window_id, "candidates": plan.candidates or [], "selectionNote": plan.selection_note or "",
                        "approval": {"awaiting_approval": "pending", "approved": "approved", "rejected": "rejected"}.get(plan.status, "none") if plan.kind == "planned" else "none"})
        if user.role == "technician":
            # a task that was escalated / cancelled (nobody accepted, or it was superseded) is no longer this technician's
            # task, even though the row still names the last technician it was offered to
            mine = assignment if assignment and assignment["techId"] == user.tech_id and task.state not in {"escalated", "cancelled", "declined"} else None
            ringing_me = call_d and call_d["status"] == "ringing" and call is not None and call.queue[call.candidate_idx] == user.tech_id
            win = [w for w in out["windows"] if mine and w["id"] == mine["windowId"]]
            for w in win:
                w = dict(w)
            out.update({"assignment": mine, "call": call_d if (ringing_me or (mine and call_d)) else None, "jobs": [], "finance": EMPTY_FIN, "candidates": [], "selectionNote": "",
                        "windows": [{**w, "lostRevenue": 0, "priceEurMWh": 0, "expectedMWh": 0, "hourly": []} for w in win], "approval": "none",
                        "events": [e for e in events if mine and e["turbineId"] == mine["turbineId"] and e["step"] >= 10],
                        "scenario": sc if (mine or ringing_me) else {"kind": "none", "turbineId": None, "phase": "idle"}})
            if ringing_me or mine:
                # the call UI needs the candidate entry of the technician themself (no colleagues)
                out["candidates"] = [c for c in (plan.candidates if plan else []) if c["tech"]["id"] == user.tech_id]
            keep = {(mine or {}).get("turbineId"), call_d["turbineId"] if ringing_me else None}
            out["fleet"] = [t for t in fl if t["id"] in keep]
            out["predictions"] = {k: v for k, v in preds.items() if k in keep}
        else:
            out["finance"] = finance.summary(s)
            if user.role == "executive":
                out["candidates"] = [{**c, "tech": {**c["tech"], "phone": "restricted", "x": 50.0, "y": 50.0}} for c in out["candidates"]]
        return out


def mark_notice_read(notice_id: str, user: User) -> None:
    with db.session() as s:
        n = s.get(Notice, notice_id)
        if n is not None and user.role in (n.roles or []) and user.role not in (n.read_by or []):
            n.read_by = [*(n.read_by or []), user.role]
