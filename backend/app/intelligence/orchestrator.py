"""Workflow orchestration: alert → optimisation → approval → dispatch → execution → report.

Deterministic. The LLM never calls into this module except through the validated, role-checked tools in llm_agent.
Yellow: nothing is dispatched without senior approval. Red: emergency assessment workflow with bounded, audited,
duplicate-free simulated calls and explicit escalation. Neither path can grant safety clearance.
"""
from __future__ import annotations

import logging

import pandas as pd

from ..config import SAFETY_CHECKLIST, settings
from ..database import db
from ..database.db import Advisory, Alert, Call, EngineEvent, Job, Notice, Plan, Task, Technician, new_id, now_ms
from ..services import fleet, tasks
from ..services.replay import replay
from ..services.tasks import TransitionError
from . import maintenance_optimizer as opt
from . import technician_dispatch as disp

log = logging.getLogger("forewind.orchestrator")
HOUR = 3_600_000


class Forbidden(Exception):
    status = 403


# ------------------------------------------------------------------ small helpers
def event(s, step: int, title: str, status: str, explanation: str, details: list | None = None, turbine: str | None = None, actor: str = "engine") -> None:
    seq = (s.query(EngineEvent).count() or 0) + 1
    s.add(EngineEvent(id=new_id("EV"), seq=seq, ts=now_ms(), step=step, title=title, status=status, explanation=explanation,
                      details=[{"label": k, "value": str(v)} for k, v in (details or [])], turbine_id=turbine, actor=actor, scenario_run=replay.run_id))
    s.flush()


def notify(s, roles: list[str], severity: str, title: str, body: str, link: str | None = None, tech_id: str | None = None) -> None:
    s.add(Notice(id=new_id("N"), ts=now_ms(), roles=roles, tech_id=tech_id, severity=severity, title=title, body=body, link=link, read_by=[], scenario_run=replay.run_id))


def techs(s) -> list[disp.Tech]:
    busy = {t.tech_id: t.turbine_id for t in s.query(Task).filter(Task.active.is_(True), Task.scenario_run == replay.run_id).all()
            if t.tech_id and t.state in {"awaiting_response", "accepted", "travelling", "arrived", "awaiting_safety_clearance", "in_progress"}}
    out = []
    for r in s.query(Technician).order_by(Technician.id).all():
        out.append(disp.Tech(id=r.id, name=r.name, base=r.base, x=r.x, y=r.y, status=r.status, on_call=bool(r.on_call), transport=r.transport,
                             speed_kmh=r.speed_kmh, skills=r.skills or [], certs=r.certs or [], equipment=r.equipment or [], site_access=r.site_access or [],
                             rating=r.rating, phone=r.phone, unavailable_days=r.unavailable_days or [], workload_h=r.workload_h, current_assignment=busy.get(r.id)))
    return out


def tech_name(s, tech_id: str) -> str:
    r = s.get(Technician, tech_id)
    return r.name if r else tech_id


def _xy(turbine: str) -> tuple[float, float]:
    return fleet.layout(replay.turbines())[turbine]


def rank(s, turbine: str, emergency: bool, day_offset: int | None = None, exclude=()) -> list[dict]:
    x, y = _xy(turbine)
    return disp.rank(techs(s), turbine_id=turbine, tx=x, ty=y, site="ALL", emergency=emergency, day_offset=day_offset, exclude_ids=exclude)


def forecast(turbine: str) -> list[opt.ForecastPoint]:
    """Wind for the planning horizon. `hindcast` = real dataset rows after the replay cursor (labelled). Where the
    dataset ends, MISSING_FORECAST_POLICY decides: `ineligible` (no data → window cannot be cleared) or `synthetic`
    (a clearly labelled synthetic persistence forecast for demonstration)."""
    horizon_h = (settings.planning_horizon_d + 1) * 24
    pts: list[opt.ForecastPoint] = []
    last_wind = None
    if settings.weather_source == "hindcast":
        fut = replay.future(turbine, horizon_h)
        for r in fut.itertuples(index=False):
            w = None if pd.isna(r.wind) else float(r.wind)
            g = None if (pd.isna(r.gust) or not settings.use_gust_channel) else float(r.gust)
            pts.append(opt.ForecastPoint(ts=replay.to_wall(r.ts), wind_ms=w, gust_ms=g, source="hindcast"))
            last_wind = w if w is not None else last_wind
    if settings.missing_forecast_policy == "synthetic" or settings.weather_source == "synthetic":
        hist = replay.rows(turbine, hours=24 * 7)
        base = float(hist["wind"].mean()) if len(hist) and hist["wind"].notna().any() else 7.0
        start = (pts[-1].ts + 600_000) if pts else now_ms()
        end = now_ms() + horizon_h * HOUR
        t = start
        import math
        while t <= end:
            hod = (t / HOUR) % 24
            w = max(0.5, base + 2.2 * math.sin((hod - 15) / 24 * 2 * math.pi) + 1.5 * math.sin(t / HOUR / 37.0))
            pts.append(opt.ForecastPoint(ts=int(t), wind_ms=round(w, 2), gust_ms=round(w * 1.45, 2) if settings.use_gust_channel else None, source="synthetic"))
            t += HOUR
    return pts


def power_curve(turbine: str) -> opt.PowerCurve:
    c = replay.fm().curves[str(int(turbine.split("-")[1]))]
    scale = fleet.power_scale_kw(turbine)
    return opt.PowerCurve(c["wind_bins"], [p * scale for p in c["power"]], fleet.rated_kw(turbine))


# ------------------------------------------------------------------ alert handling
def process_transitions(transitions: list[dict]) -> None:
    """Called after every replay advance with the model's level changes (chronological)."""
    for t in transitions:
        if t["to"] in ("yellow", "red") and {"green": 0, "yellow": 1, "red": 2}[t["to"]] > {"green": 0, "yellow": 1, "red": 2}[t["from"]]:
            with db.WRITE_LOCK, db.session() as s:
                _raise(s, t["turbine_id"], t["to"], t["ts"], t.get("risk_index"))


def _raise(s, turbine: str, level: str, source_ts, risk_index) -> Alert | None:
    if s.query(Alert).filter_by(scenario_run=replay.run_id, turbine_id=turbine, level=level).first():
        return None  # one alert per level per turbine per run (hysteresis already applied by the model stage)
    p = fleet.prediction_contract(turbine)
    a = Alert(id=new_id("AL"), turbine_id=turbine, level=level, status="open", raised_at=now_ms(), source_ts=str(source_ts), scenario_run=replay.run_id,
              risk_index=risk_index, detail={"channel": p.get("channel_label"), "component": p.get("component"), "measured": p.get("measured_temperature"),
                                             "expected": p.get("expected_temperature"), "residual": p.get("temperature_residual"), "z24": p.get("residual_z_24h"),
                                             "detector": p.get("detector"), "persistent": p.get("anomaly_score_persistent_12h"), "thresholds": p.get("thresholds"),
                                             "model_version": p.get("model_version")})
    s.add(a)
    s.flush()
    db.audit(s, "engine", "engine", "alert.raise", a.id, turbine=turbine, level=level, source_ts=str(source_ts), risk_index=risk_index,
             channel=p.get("channel"), model_version=p.get("model_version"), pathway=PRIMARY_PATHWAY)
    st = "failed" if level == "red" else "warning"
    resid = p.get("temperature_residual")
    event(s, 1, f"Sensor anomaly detected{' — critical' if level == 'red' else ''}", st,
          f"{p.get('channel_label')}: measured {_n(p.get('measured_temperature'))} vs expected {_n(p.get('expected_temperature'))} {p.get('channel_unit', '')} "
          f"(residual {_n(resid, sign=True)}, 24 h mean {_n(p.get('residual_z_24h'), sign=True)}σ). Source row {source_ts} (historical replay).",
          [("Residual", f"{_n(resid, sign=True)} {p.get('channel_unit', '')}"), ("Detector", p.get("detector")), ("Model", p.get("model_version"))], turbine)
    event(s, 2, f"Abnormal behaviour localised: {p.get('component')}", st,
          "Persistent deviation from the normal-behaviour model. Channel ranking is by standardised deviation; this is a statistical indication, not a confirmed failure mechanism.",
          [(c["feature"][:38], f"{c['share'] * 100:.0f} %") for c in p.get("contributing_features", [])[:3]], turbine)
    th = p.get("thresholds") or {}
    event(s, 3, f"Risk evaluated — {level.upper()}", st,
          (f"24 h persistent evidence of a reliable bearing channel {_n(p.get('bearing_evidence_persistent_24h'), 2)} crossed the calibrated red threshold ({_n(th.get('red'), 2)}). "
           if level == "red" and p.get("detector") == "evidence" else
           f"12 h persistent anomaly score {_n(p.get('anomaly_score_persistent_12h'), 2)} crossed the calibrated {level} threshold ({_n(th.get(level), 2)}). ")
          + f"Risk index {_n(risk_index, 2)} (anomaly-based index, not a failure probability).",
          [("Risk index", _n(risk_index, 2)), ("Yellow ≥", _n(th.get("yellow"), 2)), ("Red ≥", _n(th.get("red"), 2))], turbine)
    event(s, 4, "Remaining useful life: unavailable", "done",
          "No validated RUL model exists for this fleet (insufficient run-to-failure data). The engine does not fabricate a failure date; "
          "planning uses the configurable service-by policy instead.", [("RUL", "unavailable"), ("Failure probability", "unavailable")], turbine)
    gate = p.get("automatic_dispatch") or {"eligible": True, "reasons": []}
    if level == "yellow":
        notify(s, ["senior"], "warning", f"Yellow alert — {turbine}", f"Persistent abnormal behaviour ({p.get('component')}). Maintenance windows are being analysed.", "#/senior/predictive")
        _plan_yellow(s, a)
    elif not gate["eligible"]:
        # Critical level, but the evidence is not reliable enough for an autonomous call-out: a human decides.
        why = "; ".join(gate["reasons"])
        a.detail = {**(a.detail or {}), "automatic_dispatch_blocked": gate["reasons"]}
        event(s, 4, "Automatic emergency dispatch withheld", "warning",
              f"The critical level does not rest on reliable bearing evidence ({why}). No technician is called automatically; the case is routed to the senior for approval.",
              [("Automatic dispatch", "withheld"), ("Decision", "senior approval")], turbine)
        notify(s, ["senior"], "critical", f"Critical alert needs review — {turbine}", f"Automatic dispatch withheld: {why}. Maintenance windows are being analysed.", "#/senior/predictive")
        db.audit(s, "engine", "engine", "dispatch.withheld", a.id, turbine=turbine, reasons=gate["reasons"])
        _plan_yellow(s, a)
    elif settings.human_dispatch_authorization:
        _request_dispatch_authorization(s, a)
    else:
        _start_emergency(s, a, authorized_by=AUTO_BASIS)
    return a


def _n(v, d: int = 1, sign: bool = False) -> str:
    if v is None:
        return "n/a"
    return f"{v:+.{d}f}" if sign else f"{v:.{d}f}"


# ------------------------------------------------------------------ yellow workflow
def compute_windows(s, turbine: str, alert_raised_ms: int | None = None) -> list[dict]:
    tl = techs(s)

    def qualified(day: int) -> int:
        return sum(1 for t in tl if not disp.missing_qualifications(t) and disp.available_on_day(t, day))

    from ..services.assumptions import price_fn

    fn, label = price_fn()  # synthetic curve, or the CSV configured with PRICE_SOURCE=csv:<path>
    return opt.optimise(turbine_id=turbine, now_ms=now_ms(), forecast=forecast(turbine), curve=power_curve(turbine), s=settings,
                        qualified_available_by_day=qualified, price_fn=fn, price_source=label, alert_raised_ms=alert_raised_ms)


def _plan_yellow(s, a: Alert) -> Plan:
    turbine = a.turbine_id
    windows = compute_windows(s, turbine, a.raised_at)
    best = next((w for w in windows if w["cheapestEligible"]), None)
    day = int((best["start"] - now_ms()) // (24 * HOUR)) + 1 if best else None
    cands = rank(s, turbine, emergency=False, day_offset=day)
    note = disp.explain(cands, emergency=False)
    for old in s.query(Plan).filter_by(scenario_run=replay.run_id, turbine_id=turbine, status="awaiting_approval").all():
        old.status = "superseded"
    plan = Plan(id=new_id("PL"), alert_id=a.id, turbine_id=turbine, kind="planned", status="awaiting_approval", windows=windows,
                selected_window_id=best["id"] if best else None, candidates=cands, selection_note=note, created_at=now_ms(), scenario_run=replay.run_id)
    s.add(plan)
    s.flush()
    el = [w for w in windows if w["eligible"]]
    event(s, 5, "Maintenance windows analysed", "done", opt.explain(windows),
          [("Candidates", len(windows)), ("Eligible", len(el)), ("Wind source", ", ".join(sorted({w["forecastSource"] for w in windows}))), ("Price source", settings.price_source)], turbine)
    event(s, 6, "Financial and safety constraints evaluated", "done" if el else "warning",
          (f"Cheapest eligible window: expected lost revenue €{best['lostRevenue']:.0f} ({best['expectedMWh']:.1f} MWh). " if best else "No eligible window. ")
          + f"Limits are simulated demo policy (wind ≤ {settings.wind_limit_ms:g} m/s, gust ≤ {settings.gust_limit_ms:g} m/s, daylight, lead time, service-by deadline). "
            "Site clearance stays pending — no window is declared safe before on-site checks.",
          [("Lost revenue", f"€{best['lostRevenue']:.0f}" if best else "n/a"), ("Clearance", "Pending")], turbine)
    q = [c for c in cands if c["qualified"]]
    event(s, 7, "Qualified technicians ranked", "done" if q else "warning", note, [("Eligible", len(q)), ("Rejected", len(cands) - len(q))], turbine)
    if q:
        event(s, 8, f"Technician selected (provisional): {q[0]['tech']['name']}", "done", "Assignment is only sent after senior approval.",
              [("Est. arrival", f"{q[0]['etaMin']} min (estimate)"), ("Transport", q[0]["tech"]["transport"])], turbine)
    event(s, 9, "Approval requested from senior", "active", "Planned maintenance requires human approval before any dispatch.",
          [("Recommended window", pd.Timestamp(best["start"], unit="ms").strftime("%d %b %H:%M UTC") if best else "none eligible")], turbine)
    notify(s, ["senior"], "warning", "Approval required", f"Maintenance plan for {turbine}: " + (f"lost revenue €{best['lostRevenue']:.0f}." if best else "no eligible window — review."), "#/senior/optimization")
    db.audit(s, "engine", "engine", "plan.create", plan.id, turbine=turbine, eligible=len(el))
    return plan


def recompute_plan(turbine: str, user) -> dict:
    """POST /api/maintenance/optimize — senior asks for fresh windows for a turbine with an open alert."""
    with db.WRITE_LOCK, db.session() as s:
        a = s.query(Alert).filter_by(scenario_run=replay.run_id, turbine_id=turbine).filter(Alert.status != "resolved").order_by(Alert.raised_at.desc()).first()
        if a is None:
            windows = compute_windows(s, turbine)
            return {"turbine_id": turbine, "plan_id": None, "note": "No open alert: windows are informational only; no plan was created.", "windows": windows, "explanation": opt.explain(windows)}
        if a.level == "red":
            raise TransitionError("Red alert: financial optimisation is bypassed; the emergency workflow is active.")
        if s.query(Task).filter_by(active_key=f"{replay.run_id}:{turbine}").first():
            raise TransitionError("A task is already active for this turbine; windows cannot be recomputed.")
        plan = _plan_yellow(s, a)
        db.audit(s, user.email, user.role, "plan.recompute", plan.id)
        return {"turbine_id": turbine, "plan_id": plan.id, "windows": plan.windows, "explanation": opt.explain(plan.windows)}


def approve_plan(plan_id: str | None, window_id: str | None, user) -> dict:
    if user.role != "senior":
        raise Forbidden("Only the senior maintenance manager can approve a plan.")
    with db.WRITE_LOCK, db.session() as s:
        plan = _plan(s, plan_id)
        if plan.status != "awaiting_approval":
            raise TransitionError(f"Plan {plan.id} is {plan.status}; only a plan awaiting approval can be approved.")
        wid = window_id or plan.selected_window_id
        w = next((x for x in plan.windows if x["id"] == wid), None)
        if w is None:
            raise TransitionError("Unknown maintenance window.", 404)
        if not w["eligible"]:
            db.audit(s, user.email, user.role, "plan.approve", plan.id, ok=False, reason="ineligible window", window=wid)
            s.commit()
            raise TransitionError(f"Window is not eligible and cannot be approved: {'; '.join(w['rejectionReasons'])}")
        if w["start"] - now_ms() < 0:
            raise TransitionError("Window has already started; recompute the plan.")
        day = int((w["start"] - now_ms()) // (24 * HOUR)) + 1
        cands = rank(s, plan.turbine_id, emergency=False, day_offset=day)
        top = next((c for c in cands if c["qualified"]), None)
        if top is None:
            raise TransitionError("No eligible technician for that window. The engine will not dispatch an unqualified person.")
        task = tasks.create(s, run=replay.run_id, turbine_id=plan.turbine_id, kind="planned", plan_id=plan.id, alert_id=plan.alert_id, action=_action(plan.turbine_id))
        tasks.transition(s, task, "awaiting_approval", "engine")
        tasks.transition(s, task, "approved", user.email, "senior approval")
        plan.status, plan.decided_at, plan.decided_by, plan.selected_window_id, plan.candidates = "approved", now_ms(), user.email, wid, cands
        task.window_id = wid
        _offer(s, task, top)
        s.add(Job(id=new_id("JOB"), task_id=task.id, turbine_id=plan.turbine_id, kind="planned", status="open", planned_cost=settings.planned_job_cost,
                  lost_revenue=w["lostRevenue"], reactive_cost_avoided=settings.reactive_failure_cost, label=f"Planned intervention {plan.turbine_id}",
                  created_at=now_ms(), scenario_run=replay.run_id))
        event(s, 10, f"Assignment communicated to {top['tech']['name']}", "active",
              "Senior approved the plan. Assignment sent; awaiting technician response. Approval does not authorise work before on-site safety clearance.",
              [("Approved by", user.email), ("Window", w["id"])], plan.turbine_id, actor="senior")
        net = settings.reactive_failure_cost - settings.planned_job_cost - w["lostRevenue"]
        event(s, 11, "Stakeholders notified", "done", "Technician received the task; executive received a business summary; dashboards updated.",
              [("Projected net effect (simulated assumptions)", f"€{net:,.0f}")], plan.turbine_id)
        notify(s, ["technician"], "info", "New assignment", f"{plan.turbine_id}: planned intervention.", "#/tech/task", tech_id=top["tech"]["id"])
        notify(s, ["executive"], "info", f"Planned maintenance approved — {plan.turbine_id}",
               f"Planned cost €{settings.planned_job_cost:,.0f} + production impact €{w['lostRevenue']:,.0f} against an assumed unplanned-failure cost of "
               f"€{settings.reactive_failure_cost:,.0f} (simulated assumptions; projected, not realised).", "#/exec/dashboard")
        db.audit(s, user.email, user.role, "plan.approve", plan.id, window=wid, task=task.id, technician=top["tech"]["id"])
        return {"plan_id": plan.id, "task_id": task.id, "technician_id": top["tech"]["id"], "window_id": wid}


def reject_plan(plan_id: str | None, reason: str, user) -> dict:
    if user.role != "senior":
        raise Forbidden("Only the senior maintenance manager can reject a plan.")
    with db.WRITE_LOCK, db.session() as s:
        plan = _plan(s, plan_id)
        if plan.status != "awaiting_approval":
            raise TransitionError(f"Plan {plan.id} is {plan.status}.")
        plan.status, plan.decided_at, plan.decided_by, plan.reject_reason = "rejected", now_ms(), user.email, (reason or "")[:500]
        event(s, 9, "Plan rejected by senior", "failed", f"{reason or 'No reason given.'} Risk monitoring continues; windows can be recomputed on request.", [], plan.turbine_id, actor="senior")
        db.audit(s, user.email, user.role, "plan.reject", plan.id, reason=reason)
        return {"plan_id": plan.id, "status": "rejected"}


def _plan(s, plan_id: str | None) -> Plan:
    q = s.query(Plan).filter_by(scenario_run=replay.run_id)
    plan = q.filter_by(id=plan_id).first() if plan_id else q.filter_by(status="awaiting_approval").order_by(Plan.created_at.desc()).first()
    if plan is None:
        raise TransitionError("No such maintenance plan.", 404)
    return plan


def _action(turbine: str) -> str:
    p = fleet.prediction_contract(turbine)
    return f"Inspect {p.get('component', 'drivetrain')} ({p.get('channel_label', 'monitored channel')}); repair/replace per findings and approved procedure"


def _offer(s, task: Task, cand: dict) -> None:
    if task.state != "assigned":
        tasks.transition(s, task, "assigned", "engine", f"technician {cand['tech']['id']}")
    task.tech_id, task.eta_min, task.offered_at = cand["tech"]["id"], cand["etaMin"], now_ms()
    tasks.transition(s, task, "awaiting_response", "engine")


# ------------------------------------------------------------------ task actions (technician)
def _task(s, task_id: str, user, need_owner: bool = True) -> Task:
    t = s.get(Task, task_id)
    if t is None or t.scenario_run != replay.run_id:
        raise TransitionError("Task not found.", 404)
    if user.role == "technician" and t.tech_id != user.tech_id:
        raise Forbidden("Technicians can only access their own task.")
    if need_owner and user.role != "technician":
        raise Forbidden("Only the assigned technician can perform this action.")
    return t


def respond_task(task_id: str, action: str, user, reason: str = "") -> dict:
    with db.WRITE_LOCK, db.session() as s:
        t = _task(s, task_id, user)
        if t.state != "awaiting_response":
            raise TransitionError(f"Task is {t.state}; there is nothing to respond to.")
        name = tech_name(s, t.tech_id)
        if action == "accept":
            tasks.transition(s, t, "accepted", user.email)
            event(s, 10, f"{name} accepted the assignment", "done", "Technician confirmed. Progress monitoring started.", [("Est. arrival", f"{t.eta_min:.0f} min")], t.turbine_id, actor="technician")
            notify(s, ["senior", "executive"], "success", "Assignment accepted", f"{name} accepted {t.turbine_id}.", "#/senior/technicians")
        elif action == "decline":
            t.decline_reason = (reason or "")[:300]
            t.declined_by = [*(t.declined_by or []), t.tech_id]
            tasks.transition(s, t, "declined", user.email, reason)
            _reoffer(s, t, name, reason)
        else:
            raise TransitionError("action must be 'accept' or 'decline'", 422)
        db.audit(s, user.email, user.role, f"task.{action}", t.id, reason=reason)
        return tasks.to_dict(s, t)


def _reoffer(s, t: Task, name: str, reason: str) -> None:
    plan = s.get(Plan, t.plan_id) if t.plan_id else None
    w = next((x for x in (plan.windows if plan else []) if x["id"] == t.window_id), None)
    day = int((w["start"] - now_ms()) // (24 * HOUR)) + 1 if w else None
    cands = rank(s, t.turbine_id, emergency=t.kind == "emergency", day_offset=day, exclude=tuple(t.declined_by or []))
    nxt = next((c for c in cands if c["qualified"]), None)
    if nxt:
        _offer(s, t, nxt)
        event(s, 10, f"{name} declined — re-offered to {nxt['tech']['name']}", "warning", f"Reason: {reason or 'not given'}. Next eligible technician contacted.", [], t.turbine_id, actor="technician")
        notify(s, ["senior"], "warning", "Technician declined", f"{name} declined ({reason or 'no reason'}). Re-offered to {nxt['tech']['name']}.", "#/senior/technicians")
        notify(s, ["technician"], "info", "New assignment", f"{t.turbine_id}: {t.kind} intervention.", "#/tech/task", tech_id=nxt["tech"]["id"])
    else:
        tasks.transition(s, t, "escalated", "engine", "no eligible technician left")
        event(s, 10, f"{name} declined — no eligible technician left", "failed", "Escalated to the senior; automatic assignment stopped.", [], t.turbine_id)
        notify(s, ["senior"], "critical", "No technician available", f"{name} declined and no other eligible candidate remains for {t.turbine_id}.", "#/senior/technicians")


UI_TO_STATE = {"travelling": "travelling", "arrived": "arrived", "in_progress": "in_progress"}


def advance_task(task_id: str, target: str, clearance: list | None, user) -> dict:
    """Technician progress. `target` is a task state or the frontend vocabulary (travelling/arrived/cleared/in_progress)."""
    with db.WRITE_LOCK, db.session() as s:
        t = _task(s, task_id, user)
        if target == "cleared":
            tasks.confirm_clearance(s, t, clearance or [], user.email)
            event(s, 12, "Safety clearance confirmed on site", "done", "Permit-to-work, lock-out/tag-out and the remaining checklist items were confirmed by the technician. Work may begin only now.", [], t.turbine_id, actor="technician")
            notify(s, ["senior"], "info", "Safety clearance confirmed", t.turbine_id, "#/senior/engine")
        else:
            to = UI_TO_STATE.get(target, target)
            tasks.transition(s, t, to, user.email)
            if to == "arrived":
                tasks.transition(s, t, "awaiting_safety_clearance", "engine", "arrival → clearance required")
            label = {"travelling": "Technician travelling", "arrived": "Technician arrived on site — awaiting safety clearance", "in_progress": "Maintenance started"}.get(to)
            if label:
                event(s, 12, label, "done", "Progress monitored by the engine.", [], t.turbine_id, actor="technician")
                notify(s, ["senior"], "info", label, t.turbine_id, "#/senior/engine")
        db.audit(s, user.email, user.role, "task.advance", t.id, to=target)
        return tasks.to_dict(s, t)


def complete_task(task_id: str, notes: str, findings: str, user) -> dict:
    with db.WRITE_LOCK, db.session() as s:
        t = _task(s, task_id, user)
        if len((notes or "").strip()) < 3 or len((findings or "").strip()) < 3:
            raise TransitionError("Completion notes and findings are required.", 422)
        t.completion_notes, t.findings = notes[:2000], findings[:2000]
        tasks.transition(s, t, "completed", user.email)
        job = s.query(Job).filter_by(task_id=t.id).first()
        if job:
            job.status, job.completed_at = "completed", now_ms()
        for a in s.query(Alert).filter_by(scenario_run=replay.run_id, turbine_id=t.turbine_id).all():
            a.status = "resolved"
        for c in s.query(Call).filter_by(task_id=t.id).all():
            c.status = "ended"
        event(s, 12, "Maintenance completed", "done", "Completion notes and inspection findings submitted (simulated maintenance outcome).", [("Findings", findings[:70])], t.turbine_id, actor="technician")
        from ..services import reports
        rep = reports.generate(s, "maintenance_summary", "engine", t.turbine_id, task=t)
        event(s, 13, "Final maintenance report generated", "done", f"Report {rep['id']} compiled from the recorded workflow, sensor evidence and job costs.", [("Report", rep["id"])], t.turbine_id)
        notify(s, ["senior", "executive"], "success", f"Maintenance complete — {t.turbine_id}", "Job closed; financial figures updated (simulated cost assumptions).", "#/exec/financial")
        db.audit(s, user.email, user.role, "task.complete", t.id)
        return tasks.to_dict(s, t)


# ------------------------------------------------------------------ red workflow
PRIMARY_PATHWAY = "bearing_risk_primary"
AUTO_BASIS = "emergency-protocol"  # automatic start by the calibrated red rule (simulated operations only)


def _request_dispatch_authorization(s, a: Alert) -> None:
    """Critical level on reliable bearing evidence, but a human must authorize the call-out (always in real operations
    mode, optionally in the demo). Nothing is created here: no plan, no task, no call."""
    turbine = a.turbine_id
    a.detail = {**(a.detail or {}), "dispatch_authorization": {"status": "pending", "requested_at": now_ms(), "operations_mode": settings.operations_mode}}
    event(s, 9, "Emergency dispatch awaiting human authorization", "active",
          "The critical level rests on a reliable bearing channel with a current reading, so the evidence rule permits the emergency call-out. "
          "Configuration requires a human authorization before anyone is contacted. No technician has been called.",
          [("Automatic dispatch", "blocked — authorization required"), ("Operations mode", settings.operations_mode)], turbine)
    notify(s, ["senior"], "critical", f"RED ALERT — authorization required — {turbine}",
           "Critical risk level reached. Authorize or decline the emergency call-out; nothing is dispatched until you decide.", "#/senior/engine")
    notify(s, ["executive"], "critical", f"Critical turbine risk — {turbine}",
           f"Emergency response awaits the senior's authorization. Assumed exposure if an unplanned failure occurs: €{settings.reactive_failure_cost:,.0f} (simulated assumption).", "#/exec/dashboard")
    db.audit(s, "engine", "engine", "dispatch.authorization_requested", a.id, turbine=turbine, operations_mode=settings.operations_mode)


def pending_authorization(s, alert_id: str | None = None) -> Alert | None:
    q = s.query(Alert).filter_by(scenario_run=replay.run_id, level="red")
    if alert_id:
        q = q.filter_by(id=alert_id)
    for a in q.order_by(Alert.raised_at.desc()).all():
        if ((a.detail or {}).get("dispatch_authorization") or {}).get("status") == "pending":
            return a
    return None


def decide_dispatch(alert_id: str | None, decision: str, reason: str, user) -> dict:
    """The senior authorizes or declines the emergency call-out of a critical alert. Authorizing starts the same bounded
    call sequence as the automatic path; it never grants safety clearance (that is confirmed on site, per task)."""
    if decision not in {"authorize", "decline"}:
        raise TransitionError("decision must be 'authorize' or 'decline'", 422)
    with db.WRITE_LOCK, db.session() as s:
        a = s.get(Alert, alert_id) if alert_id else pending_authorization(s)
        if a is None or a.scenario_run != replay.run_id:
            raise TransitionError("No emergency dispatch is awaiting authorization.", 404)
        if user.role != "senior":
            db.audit(s, user.email, user.role, f"dispatch.{decision}", a.id, ok=False, reason="role not allowed")
            s.commit()
            raise Forbidden("Only the senior maintenance manager can authorize an emergency dispatch.")
        auth = (a.detail or {}).get("dispatch_authorization") or {}
        if a.level != "red" or auth.get("status") != "pending":
            raise TransitionError(f"Alert {a.id} has no pending dispatch authorization (status: {auth.get('status', 'none')}).")
        gate = fleet.prediction_contract(a.turbine_id).get("automatic_dispatch") or {}
        reasons = gate.get("reasons") or []
        evidence_now = {"risk_level_critical": "risk level is not critical" not in reasons,
                        "leading_channel": gate.get("leading_channel"), "leading_channel_reliable": gate.get("leading_channel_reliable"),
                        "leading_channel_is_bearing": gate.get("leading_channel_is_bearing"),
                        "current_reading_available": "current reading of the leading channel is missing" not in reasons}
        rec = {**auth, "status": "authorized" if decision == "authorize" else "declined", "decided_by": user.email, "decided_at": now_ms(),
               "reason": (reason or "")[:300], "evidence_at_decision": evidence_now}
        a.detail = {**(a.detail or {}), "dispatch_authorization": rec}
        db.audit(s, user.email, user.role, f"dispatch.{decision}", a.id, turbine=a.turbine_id, reason=(reason or "")[:300], evidence_at_decision=evidence_now,
                 operations_mode=settings.operations_mode)
        if decision == "authorize":
            event(s, 9, "Emergency dispatch authorized by senior", "done",
                  "Human authorization recorded. The bounded call sequence starts now. Authorization does not grant permit-to-work or safety clearance.",
                  [("Authorized by", user.email)], a.turbine_id, actor="senior")
            _start_emergency(s, a, authorized_by=user.email)
        else:
            event(s, 9, "Emergency dispatch declined by senior", "warning",
                  f"{reason or 'No reason given.'} No technician is called; the case continues as a senior-reviewed maintenance plan.",
                  [("Declined by", user.email)], a.turbine_id, actor="senior")
            _plan_yellow(s, a)
        return {"alert_id": a.id, "turbine_id": a.turbine_id, "dispatch_authorization": rec}


def _start_emergency(s, a: Alert, authorized_by: str = AUTO_BASIS) -> None:
    turbine = a.turbine_id
    # an emergency supersedes planned work on the same turbine that has not started yet
    for p in s.query(Plan).filter_by(scenario_run=replay.run_id, turbine_id=turbine, status="awaiting_approval").all():
        p.status = "superseded"
    old = s.query(Task).filter_by(active_key=f"{replay.run_id}:{turbine}").first()
    if old is not None:
        if old.state in {"in_progress", "awaiting_safety_clearance", "arrived", "travelling", "accepted"}:
            event(s, 9, "Critical risk — technician already engaged", "failed", "A technician is already assigned to this turbine; the senior is alerted instead of starting a second dispatch.", [], turbine)
            notify(s, ["senior"], "critical", f"RED ALERT — {turbine}", "Risk escalated to critical while a task is active. Review immediately.", "#/senior/engine")
            return
        tasks.transition(s, old, "cancelled", "engine", "superseded by emergency")
        for j in s.query(Job).filter_by(task_id=old.id, status="open").all():
            j.status = "cancelled"
    event(s, 6, "Emergency priority overrides financial optimisation", "warning",
          "Window optimisation bypassed: no revenue-based delay is permitted. Dispatch does not bypass permit-to-work or safety clearance.", [("Optimisation", "Bypassed")], turbine)
    cands = rank(s, turbine, emergency=True)
    q = [c for c in cands if c["qualified"]][: settings.max_call_attempts]
    note = disp.explain(cands, emergency=True)
    task = tasks.create(s, run=replay.run_id, turbine_id=turbine, kind="emergency", plan_id=None, alert_id=a.id, action="Emergency assessment: " + _action(turbine))
    plan = Plan(id=new_id("PL"), alert_id=a.id, turbine_id=turbine, kind="emergency", status="approved", windows=[], candidates=cands, selection_note=note,
                created_at=now_ms(), decided_by=authorized_by, decided_at=now_ms(), scenario_run=replay.run_id)
    s.add(plan)
    task.plan_id = plan.id
    human = authorized_by != AUTO_BASIS
    db.audit(s, authorized_by if human else "engine", "senior" if human else "engine", "dispatch.emergency_start", task.id, turbine=turbine, alert=a.id,
             basis=authorized_by if human else "automatic emergency protocol (simulated operations)", simulated_calls=True, operations_mode=settings.operations_mode, queue=[c["tech"]["id"] for c in q])
    event(s, 7, "Eligible technicians ranked by response time", "done" if q else "failed", note, [(c["tech"]["name"], f"{c['etaMin']} min (est.)") for c in q], turbine)
    notify(s, ["senior"], "critical", f"RED ALERT — {turbine}", "Critical risk level reached. Emergency assessment workflow started.", "#/senior/engine")
    notify(s, ["executive"], "critical", f"Critical turbine risk — {turbine}",
           f"Emergency assessment under way. Assumed exposure if an unplanned failure occurs: €{settings.reactive_failure_cost:,.0f} (simulated assumption).", "#/exec/dashboard")
    call = Call(id=new_id("CALL"), alert_id=a.id, task_id=task.id, turbine_id=turbine, status="ringing", candidate_idx=0, attempts=[], transcript=[],
                queue=[c["tech"]["id"] for c in q], started_at=now_ms(), simulated=True, scenario_run=replay.run_id)
    s.add(call)
    if not q:
        _escalate(s, call, task, "No eligible on-call technician.")
        return
    event(s, 8, f"First candidate: {q[0]['tech']['name']}", "done", "Simulated emergency call placed (no real telephony).", [], turbine)
    event(s, 9, "Emergency protocol initiated", "active", f"Calling eligible candidates in order, at most {len(q)} attempts; then explicit escalation to the senior.", [("Max attempts", len(q))], turbine)
    _ring(s, call, task, 0)


def _ring(s, call: Call, task: Task, idx: int) -> None:
    tech_id = call.queue[idx]
    cand = next(c for c in rank(s, call.turbine_id, emergency=True) if c["tech"]["id"] == tech_id)
    _offer(s, task, cand)
    call.candidate_idx = idx
    call.status = "ringing"
    call.attempts = [*call.attempts, {"techId": tech_id, "outcome": "ringing"}]
    call.transcript = [*call.transcript, {"who": "system", "text": f"Simulated emergency call to {cand['tech']['name']}…", "ts": now_ms()}]
    notify(s, ["technician"], "critical", "Emergency call", f"{call.turbine_id}: critical alert — please respond.", "#/tech/home", tech_id=tech_id)


def _escalate(s, call: Call, task: Task, why: str) -> None:
    call.status = "escalated"
    call.transcript = [*call.transcript, {"who": "system", "text": f"{why} Automated dispatch stopped; escalated to senior.", "ts": now_ms()}]
    if task.state not in tasks.TERMINAL:
        tasks.transition(s, task, "escalated", "engine", why)
    event(s, 9, "Escalated to senior — automated dispatch stopped", "failed", f"{why} The engine stops auto-dispatch; the senior must take manual control.", [("Attempts", len(call.attempts))], call.turbine_id)
    notify(s, ["senior"], "critical", "ESCALATION — manual dispatch required", f"No technician accepted the emergency for {call.turbine_id}.", "#/senior/technicians")
    notify(s, ["executive"], "critical", f"Escalation — {call.turbine_id}", "No technician has accepted yet; the senior is taking manual control.", "#/exec/dashboard")


def respond_call(call_id: str | None, action: str, user) -> dict:
    """Technician answers the simulated emergency call: accept | decline | timeout (no answer)."""
    if action not in {"accept", "decline", "timeout"}:
        raise TransitionError("action must be accept, decline or timeout", 422)
    with db.WRITE_LOCK, db.session() as s:
        q = s.query(Call).filter_by(scenario_run=replay.run_id)
        call = q.filter_by(id=call_id).first() if call_id else q.filter_by(status="ringing").order_by(Call.started_at.desc()).first()
        if call is None:
            raise TransitionError("No ringing call.", 404)
        if call.status != "ringing":
            raise TransitionError(f"Call is {call.status}; it can no longer be answered.")  # duplicate / late responses are rejected
        cur = call.queue[call.candidate_idx]
        if user.role != "technician" or user.tech_id != cur:
            raise Forbidden("Only the technician being called can answer this call.")
        task = s.get(Task, call.task_id)
        name = tech_name(s, cur)
        line = lambda who, text: {"who": who, "text": text, "ts": now_ms()}  # noqa: E731
        attempts = [dict(x) for x in call.attempts]
        if action == "accept":
            attempts[-1]["outcome"] = "answered"
            tasks.transition(s, task, "accepted", user.email, "accepted by simulated call")
            call.status, call.attempts = "connected", attempts
            call.transcript = [*call.transcript, line("engine", f"This is the Forewind engine. {call.turbine_id} shows a critical alert. Are you able to respond now?"),
                               line("technician", "Yes — I can respond."),
                               line("engine", f"Thank you, {name}. Estimated arrival {task.eta_min:.0f} min noted. Do not start any work before the permit-to-work and safety clearance are confirmed on site.")]
            s.add(Job(id=new_id("JOB"), task_id=task.id, turbine_id=call.turbine_id, kind="emergency", status="open", planned_cost=settings.emergency_job_cost,
                      lost_revenue=0.0, reactive_cost_avoided=round(settings.reactive_failure_cost * 0.8), label=f"Emergency response {call.turbine_id}",
                      created_at=now_ms(), scenario_run=replay.run_id))
            event(s, 10, f"Assignment accepted by {name} (simulated emergency call)", "done", "Safety clearance is still required before any work.",
                  [("Est. arrival", f"{task.eta_min:.0f} min"), ("Attempts", len(attempts))], call.turbine_id, actor="technician")
            event(s, 11, "Stakeholders notified", "done", "Senior received the live incident status; executive received a business-impact notification.", [], call.turbine_id)
            notify(s, ["senior"], "warning", "Emergency assignment accepted", f"{name} responding to {call.turbine_id}.", "#/senior/engine")
            notify(s, ["executive"], "info", f"Response under way — {call.turbine_id}", "Technician en route (simulated).", "#/exec/dashboard")
        else:
            attempts[-1]["outcome"] = "declined" if action == "decline" else "no_answer"
            call.attempts = attempts
            call.transcript = [*call.transcript, line("engine", f"Emergency alert on {call.turbine_id}. Can you respond?"),
                               line("technician" if action == "decline" else "system", "I can't respond right now." if action == "decline" else "No answer — call timed out.")]
            task.declined_by = [*(task.declined_by or []), cur]
            tasks.transition(s, task, "declined", user.email if action == "decline" else "engine", "declined" if action == "decline" else "no answer")
            event(s, 9, f"{name} {'declined' if action == 'decline' else 'did not respond'}", "warning", "Next eligible candidate will be contacted.", [("Attempt", len(attempts))], call.turbine_id, actor="technician")
            nxt = call.candidate_idx + 1
            if nxt >= len(call.queue) or nxt >= settings.max_call_attempts:
                _escalate(s, call, task, f"{len(attempts)} candidate(s) contacted without acceptance.")
            else:
                _ring(s, call, task, nxt)
        db.audit(s, user.email, user.role, f"call.{action}", call.id, technician=cur)
        return call_dict(call)


def call_dict(c: Call) -> dict:
    return {"id": c.id, "turbine_id": c.turbine_id, "task_id": c.task_id, "status": c.status, "candidate_idx": c.candidate_idx, "attempts": c.attempts,
            "transcript": c.transcript, "queue": c.queue, "started_at": c.started_at, "simulated": True}


def acknowledge_alert(alert_id: str, user) -> dict:
    if user.role != "senior":
        raise Forbidden("Only the senior maintenance manager can acknowledge alerts.")
    with db.WRITE_LOCK, db.session() as s:
        a = s.get(Alert, alert_id)
        if a is None:
            raise TransitionError("Alert not found.", 404)
        if a.status == "open":
            a.status, a.acknowledged_by = "acknowledged", user.email
        db.audit(s, user.email, user.role, "alert.acknowledge", a.id)
        return alert_dict(a)


def alert_dict(a: Alert) -> dict:
    return {"id": a.id, "turbine_id": a.turbine_id, "level": a.level, "status": a.status, "raised_at": a.raised_at, "source_timestamp": a.source_ts,
            "risk_index": a.risk_index, "detail": a.detail, "acknowledged_by": a.acknowledged_by, "data_mode": "historical_replay",
            "pathway": PRIMARY_PATHWAY, "detector": "phase-2 bearing-specific evidence detector", "bearing_specific": True}


# ------------------------------------------------------------------ advisory pathway (general anomaly detector)
GENERAL_PATHWAY = "general_anomaly_advisory"
TIERS = {"yellow": "informational", "red": "senior_review"}
ADVISORY_NOTE = ("Advisory from the general anomaly detector (phase-1 models). It watches every monitored channel, is less specific than the "
                 "bearing detector and raised several times more false alarms in evaluation. It never starts a plan, an assignment or a call.")
_RANK = {"green": 0, "yellow": 1, "red": 2}


def process_advisories(transitions: list[dict]) -> None:
    """Level changes of the general detector → advisory rows (+ a senior notice for the senior-review tier).
    Deliberately has no path into planning or dispatch: it only writes Advisory, Notice and AuditLog rows."""
    for t in transitions:
        if t["to"] in TIERS and _RANK[t["to"]] > _RANK[t["from"]]:
            try:
                with db.WRITE_LOCK, db.session() as s:
                    _advise(s, t["turbine_id"], TIERS[t["to"]], t["ts"])
            except Exception:  # noqa: BLE001 — an advisory must never break the replay or the primary workflow
                log.exception("advisory could not be recorded")


def _advise(s, turbine: str, tier: str, source_ts) -> Advisory | None:
    if s.query(Advisory).filter_by(scenario_run=replay.run_id, turbine_id=turbine, tier=tier).first():
        return None
    g = fleet.general_anomaly(turbine)
    primary = fleet.prediction_contract(turbine).get("risk_level")
    keep = ("detector", "model_version", "score_persistent_12h", "thresholds", "leading_channel", "leading_channel_label", "leading_component",
            "leading_channel_is_bearing", "leading_z_mean_24h")
    adv = Advisory(id=new_id("ADV"), turbine_id=turbine, tier=tier, status="open", raised_at=now_ms(), source_ts=str(source_ts), scenario_run=replay.run_id,
                   detail={**{k: g.get(k) for k in keep}, "primary_bearing_detector_level": primary,
                           "relation_to_bearing_pathway": ("the bearing-specific detector is also alerting on this turbine" if primary in ("yellow", "red")
                                                           else "the bearing-specific detector is NOT alerting on this turbine")})
    s.add(adv)
    s.flush()
    if tier == "senior_review":
        notify(s, ["senior"], "warning", f"General anomaly — senior review — {turbine}",
               f"The general (advisory) detector reached its upper level; most deviating channel: {g.get('leading_channel_label') or 'n/a'}. "
               f"Bearing detector: {primary or 'n/a'}. Advisory only — nothing is dispatched.", "#/senior/predictive")
    db.audit(s, "engine", "engine", "advisory.raise", adv.id, turbine=turbine, tier=tier, pathway=GENERAL_PATHWAY, source_ts=str(source_ts),
             primary_level=primary, can_trigger_dispatch=False)
    return adv


def advisory_dict(a: Advisory) -> dict:
    return {"id": a.id, "turbine_id": a.turbine_id, "tier": a.tier, "status": a.status, "raised_at": a.raised_at, "source_timestamp": a.source_ts,
            "detail": a.detail, "acknowledged_by": a.acknowledged_by, "data_mode": "historical_replay", "pathway": GENERAL_PATHWAY,
            "bearing_specific": False, "can_trigger_dispatch": False, "note": ADVISORY_NOTE}


def acknowledge_advisory(advisory_id: str, user) -> dict:
    if user.role != "senior":
        raise Forbidden("Only the senior maintenance manager can acknowledge advisories.")
    with db.WRITE_LOCK, db.session() as s:
        a = s.get(Advisory, advisory_id)
        if a is None:
            raise TransitionError("Advisory not found.", 404)
        if a.status == "open":
            a.status, a.acknowledged_by = "acknowledged", user.email
        db.audit(s, user.email, user.role, "advisory.acknowledge", a.id)
        return advisory_dict(a)


CHECKLIST = SAFETY_CHECKLIST
