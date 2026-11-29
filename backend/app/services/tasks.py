"""Maintenance task state machine.

States (spec §21):
    proposed, awaiting_approval, approved, assigned, awaiting_response, accepted, declined, travelling, arrived,
    awaiting_safety_clearance, in_progress, completed, escalated, cancelled

Every transition goes through `transition()`, which validates the move, enforces the safety-clearance gate,
persists history and bumps the optimistic-concurrency version. Callers hold db.WRITE_LOCK.
"""
from __future__ import annotations

from ..config import SAFETY_CHECKLIST
from ..database import db
from ..database.db import Task, TaskHistory, now_ms

TERMINAL = {"completed", "escalated", "cancelled"}

TRANSITIONS: dict[str, set[str]] = {
    "proposed": {"awaiting_approval", "assigned", "cancelled", "escalated"},  # proposed→assigned is emergency-only (guarded below)
    "awaiting_approval": {"approved", "cancelled"},
    "approved": {"assigned", "cancelled", "escalated"},
    "assigned": {"awaiting_response", "cancelled", "escalated"},
    "awaiting_response": {"accepted", "declined", "cancelled", "escalated"},
    "declined": {"assigned", "escalated", "cancelled"},
    "accepted": {"travelling", "cancelled", "escalated"},
    "travelling": {"arrived", "cancelled", "escalated"},
    "arrived": {"awaiting_safety_clearance", "cancelled", "escalated"},
    "awaiting_safety_clearance": {"in_progress", "cancelled", "escalated"},
    "in_progress": {"completed", "escalated"},
    "completed": set(),
    "escalated": {"assigned", "cancelled"},  # a senior may take manual control and re-assign
    "cancelled": set(),
}


class TransitionError(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


def transition(s, task: Task, to: str, actor: str, note: str = "", expected_version: int | None = None) -> Task:
    if expected_version is not None and expected_version != task.version:
        raise TransitionError(f"Task {task.id} was modified by someone else (version {task.version}, expected {expected_version}).")
    frm = task.state
    if to not in TRANSITIONS:
        raise TransitionError(f"Unknown task state '{to}'.", 422)
    if to not in TRANSITIONS.get(frm, set()):
        raise TransitionError(f"Invalid transition {frm} → {to} for task {task.id}.")
    if frm == "proposed" and to == "assigned" and task.kind != "emergency":
        raise TransitionError("Planned maintenance cannot be assigned without senior approval.")
    if to == "assigned" and task.kind == "planned" and frm not in {"approved", "declined", "escalated"}:
        raise TransitionError("Planned maintenance cannot be assigned without senior approval.")
    if to == "in_progress":
        n = len(SAFETY_CHECKLIST)
        confirmed = list(task.clearance or [])
        if len(confirmed) < n or not all(confirmed[:n]) or not task.clearance_confirmed_at:
            raise TransitionError("Safety clearance incomplete: every checklist item must be confirmed on site before work starts.")
    task.state = to
    task.version = (task.version or 0) + 1
    if to == "accepted":
        task.accepted_at = now_ms()
    if to in TERMINAL:
        task.active = False
        task.active_key = None
    s.add(TaskHistory(task_id=task.id, ts=now_ms(), from_state=frm, to_state=to, actor=actor, note=note))
    s.flush()
    return task


def confirm_clearance(s, task: Task, items: list[bool], actor: str) -> None:
    """Technician confirms the on-site safety checklist. Only valid while awaiting safety clearance."""
    if task.state != "awaiting_safety_clearance":
        raise TransitionError(f"Safety clearance can only be confirmed on site (state is {task.state}).")
    n = len(SAFETY_CHECKLIST)
    items = [bool(x) for x in (items or [])][:n]
    if len(items) < n or not all(items):
        raise TransitionError("Safety clearance incomplete: every checklist item must be confirmed.")
    task.clearance = items
    task.clearance_confirmed_at = now_ms()
    task.version = (task.version or 0) + 1
    s.add(TaskHistory(task_id=task.id, ts=now_ms(), from_state=task.state, to_state=task.state, actor=actor, note="safety clearance confirmed"))
    s.flush()


def history(s, task_id: str) -> list[dict]:
    rows = s.query(TaskHistory).filter_by(task_id=task_id).order_by(TaskHistory.id).all()
    return [{"ts": r.ts, "from": r.from_state, "to": r.to_state, "actor": r.actor, "note": r.note} for r in rows]


# ---- mapping to the existing frontend's AssignStatus vocabulary --------------------------------------------------
def ui_status(task: Task) -> str:
    st = task.state
    if st in {"proposed", "awaiting_approval", "approved", "assigned", "awaiting_response"}:
        return "offered"
    if st == "arrived":
        return "arrived"
    if st == "awaiting_safety_clearance":
        return "cleared" if task.clearance_confirmed_at else "arrived"
    if st in {"escalated", "cancelled"}:
        return "declined"
    return st  # accepted, travelling, in_progress, completed, declined


def ui_history(s, task: Task) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for h in history(s, task.id):
        if h["note"] == "safety clearance confirmed":
            ui = "cleared"
        else:
            ui = {"awaiting_response": "offered", "awaiting_safety_clearance": None, "assigned": None, "proposed": None,
                  "awaiting_approval": None, "approved": None, "escalated": None, "cancelled": None}.get(h["to"], h["to"])
        if ui and ui not in seen:
            seen.add(ui)
            out.append({"status": ui, "ts": h["ts"]})
    return out


def to_dict(s, task: Task) -> dict:
    return {
        "id": task.id, "plan_id": task.plan_id, "alert_id": task.alert_id, "turbine_id": task.turbine_id, "kind": task.kind,
        "state": task.state, "technician_id": task.tech_id, "window_id": task.window_id, "action": task.action,
        "eta_min": task.eta_min, "offered_at": task.offered_at, "accepted_at": task.accepted_at,
        "clearance": task.clearance or [], "clearance_confirmed_at": task.clearance_confirmed_at,
        "decline_reason": task.decline_reason, "completion_notes": task.completion_notes, "findings": task.findings,
        "active": bool(task.active), "version": task.version, "created_at": task.created_at, "history": history(s, task.id),
        "allowed_transitions": sorted(TRANSITIONS.get(task.state, set())), "simulated_operation": True,
    }


def create(s, *, run: str, turbine_id: str, kind: str, plan_id: str | None, alert_id: str | None, action: str) -> Task:
    """Create the single active task for a turbine. The unique active_key makes a duplicate dispatch impossible."""
    key = f"{run}:{turbine_id}"
    existing = s.query(Task).filter_by(active_key=key).first()
    if existing is not None:
        raise TransitionError(f"Turbine {turbine_id} already has an active task ({existing.id}); duplicate dispatch prevented.")
    t = Task(id=db.new_id("TSK"), plan_id=plan_id, alert_id=alert_id, turbine_id=turbine_id, kind=kind, state="proposed", action=action,
             clearance=[False] * len(SAFETY_CHECKLIST), declined_by=[], active=True, active_key=key, scenario_run=run, created_at=now_ms(), version=0)
    s.add(t)
    s.add(TaskHistory(task_id=t.id, ts=now_ms(), from_state=None, to_state="proposed", actor="engine", note=f"{kind} task created"))
    s.flush()
    return t
