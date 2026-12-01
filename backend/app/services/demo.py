"""Demo / historical-replay control. Sensor replays are real dataset values scored by the trained models; the
"simulate" helpers only play the HUMAN side (technician answers, travel, completion) and are labelled simulated.
Demo control is available to the demo role switcher only (FOREWIND_AUTH_MODE=demo) or to the senior role.
"""
from __future__ import annotations

from ..database import db
from ..config import settings
from ..database.db import Advisory, Alert, Call, EngineEvent, Job, Notice, Plan, Report, Task, TaskHistory, Technician
from ..intelligence import orchestrator as orch
from ..intelligence.technician_dispatch import SEED_TECHNICIANS
from ..services.tasks import TransitionError
from .auth import User
from .replay import replay

VARIANTS = {
    "technician_decline": {"base": "yellow", "title": "Technician declines → next eligible technician",
                           "script": ["until:yellow", "approve", "tech_decline", "tech_accept"]},
    "escalation": {"base": "red", "title": "Emergency: nobody answers → escalation to senior", "script": ["until:red", "call_timeout", "call_timeout", "call_timeout"]},
    "completed": {"base": "yellow", "title": "Planned maintenance completed end-to-end",
                  "script": ["until:yellow", "approve", "tech_accept", "tech_travel", "tech_arrive", "tech_clear", "tech_start", "tech_complete"]},
}
BASE_SCRIPTS = {"healthy": ["hours:48"], "yellow": ["until:yellow"], "red": ["until:red"]}
SENIOR = User(email="demo-senior@forewind.local", role="senior", demo=True)


def seed_technicians() -> None:
    with db.session() as s:
        if s.query(Technician).count() == 0:
            for t in SEED_TECHNICIANS:
                s.add(Technician(**t, site_access=["ALL"], synthetic=True, user_email=f"{t['id'].lower()}@forewind.local"))


def scenarios() -> list[dict]:
    base = {s["id"]: s for s in replay.scenarios()}
    out = []
    titles = {"healthy": "Healthy operation (CARE normal event)", "yellow": "Anomaly → yellow alert → planned maintenance", "red": "Critical anomaly → red alert → emergency workflow"}
    for sid in ("healthy", "yellow", "red"):
        s = base.get(sid, {"id": sid, "available": False, "reason": "not in the replay catalog (train the models first)"})
        out.append({**s, "title": titles[sid], "kind": "sensor_replay", "script": BASE_SCRIPTS[sid]})
    for vid, v in VARIANTS.items():
        b = base.get(v["base"], {})
        out.append({"id": vid, "title": v["title"], "kind": "workflow_variant", "base": v["base"], "available": bool(b.get("available")),
                    "reason": None if b.get("available") else f"requires the '{v['base']}' sensor replay, which is not supported by the model outputs", "script": v["script"],
                    "note": "same real sensor replay as the base scenario; human responses are simulated"})
    return out


def _clear() -> None:
    """Remove the workflow state of the previous run and put the synthetic roster back to its seed state, so every
    replay starts from the same operational situation. The audit log is never cleared."""
    with db.session() as s:
        for m in (TaskHistory, Task, Plan, Alert, Advisory, Call, Job, Notice, EngineEvent, Report):
            s.query(m).delete()
        seed = {t["id"]: t for t in SEED_TECHNICIANS}
        for row in s.query(Technician).all():
            if row.synthetic and row.id in seed:
                for k, v in seed[row.id].items():
                    setattr(row, k, v)


def start(scenario_id: str) -> dict:
    sid = VARIANTS.get(scenario_id, {}).get("base", scenario_id)
    with db.WRITE_LOCK:
        st = replay.start(sid)  # raises for unknown / unavailable scenarios
        _clear()
        with db.session() as s:
            orch.event(s, 1, "Replay started — monitoring", "done",
                       f"Historical replay of CARE event {st['event_id']} ({st['care_description'] or 'normal operation'}), turbine {st['focus_turbine_id']}. "
                       f"Models {st['model_version']} scored the scenario in {st['inference_seconds']} s."
                       + (f" The replay starts at a configured point inside the event window (which begins {st['source_window_start']}); earlier alert episodes of this event are not replayed."
                          if st.get("configured_start") else ""), [("Source start", st["source_start"]), ("Partition", st["partition"])], actor="system")
        # alerts that are already active at the first cursor position
        init = [{"turbine_id": t, "ts": replay.cursor, "from": "green", "to": {1: "yellow", 2: "red"}[int(r["level"])], "risk_index": float(r["risk_index"]) if r["risk_index"] == r["risk_index"] else None}
                for t in replay.turbines() if (r := replay.latest(t)) is not None and int(r["level"]) >= 1]
        orch.process_transitions(init)
        orch.process_advisories([{"turbine_id": t, "ts": replay.cursor, "from": "green", "to": {1: "yellow", 2: "red"}[int(r["level"])]}
                                 for t in replay.turbines() if (r := replay.general_latest(t)) is not None and int(r["level"]) >= 1])
        with db.session() as s:
            db.audit(s, "demo-control", "system", "demo.start", st["run_id"], scenario=sid, requested=scenario_id, event_id=st["event_id"],
                     model_version=st["model_version"], general_detector=st["general_detector"]["model_version"])
    return {**replay.status(), "requested": scenario_id, "script": VARIANTS.get(scenario_id, {}).get("script") or BASE_SCRIPTS.get(sid)}


def advance(hours: float | None = None, until: str | None = None) -> dict:
    with db.WRITE_LOCK:
        res = replay.advance(hours=hours, until=until)
        orch.process_transitions(res["transitions"])
        orch.process_advisories(res.pop("general_transitions", []))
    res["transitions"] = [{**t, "ts": str(t["ts"])} for t in res["transitions"]]
    if until and res["reached"] is False:
        res["note"] = f"The model output never reached '{until}' for the focus turbine in the remaining replay data — nothing was forced."
    return res


def _tech_user(tech_id: str) -> User:
    return User(email=f"sim-{tech_id.lower()}@forewind.local", role="technician", tech_id=tech_id, demo=True)


def simulate(action: str) -> dict:
    """Play the human side of the workflow (simulated). Every step goes through the same validated services as the UI."""
    if settings.real_operations:
        raise TransitionError("Simulated human actions are disabled in real operations mode (FOREWIND_OPERATIONS_MODE=real): "
                              "approvals, call answers and safety confirmations must come from the signed-in people themselves.", 403)
    with db.session() as s:
        db.audit(s, "demo-control", "system", f"demo.simulate.{action[:30]}", replay.run_id, simulated=True)
    with db.session() as s:
        task = s.query(Task).filter_by(scenario_run=replay.run_id, active=True).order_by(Task.created_at.desc()).first()
        call = s.query(Call).filter_by(scenario_run=replay.run_id, status="ringing").first()
        tid, tech, cid = (task.id, task.tech_id, call.id if call else None) if task else (None, None, call.id if call else None)
        if call:
            tech = call.queue[call.candidate_idx]
    if action == "approve":
        from . import snapshot  # local import: snapshot → orchestrator, avoid an import cycle at module load
        with db.session() as s:
            _, fp, _, _ = snapshot.focus(s)  # the plan the UI shows (focus turbine), not merely the newest plan of the run
        return orch.approve_plan(fp.id if fp is not None and fp.kind == "planned" else None, None, SENIOR)
    if action in ("authorize_dispatch", "decline_dispatch"):
        return orch.decide_dispatch(None, action.split("_")[0], "Simulated senior decision (demo control)", SENIOR)
    if action.startswith("call_"):
        if not cid:
            raise TransitionError("No ringing call to answer.")
        return orch.respond_call(cid, action.split("_", 1)[1], _tech_user(tech))
    if not tid or not tech:
        raise TransitionError("No active task to act on.")
    u = _tech_user(tech)
    if action == "tech_accept":
        return orch.respond_task(tid, "accept", u)
    if action == "tech_decline":
        return orch.respond_task(tid, "decline", u, "Not available (simulated response)")
    if action in ("tech_travel", "tech_arrive", "tech_start"):
        return orch.advance_task(tid, {"tech_travel": "travelling", "tech_arrive": "arrived", "tech_start": "in_progress"}[action], None, u)
    if action == "tech_clear":
        return orch.advance_task(tid, "cleared", [True] * len(orch.CHECKLIST), u)
    if action == "tech_complete":
        return orch.complete_task(tid, "Inspection and corrective work carried out per procedure. (Simulated completion.)", "Simulated finding — no real inspection took place.", u)
    raise TransitionError(f"unknown demo action '{action}'", 422)


def run_script(steps: list[str]) -> list[dict]:
    log = []
    for step in steps:
        try:
            if step.startswith("until:"):
                r = advance(until=step.split(":")[1])
                log.append({"step": step, "ok": r["reached"] is not False, "detail": r.get("note") or f"cursor {r['source_cursor']}"})
                if r["reached"] is False:
                    break
            elif step.startswith("hours:"):
                r = advance(hours=float(step.split(":")[1]))
                log.append({"step": step, "ok": True, "detail": f"cursor {r['source_cursor']}"})
            else:
                simulate(step)
                log.append({"step": step, "ok": True})
        except Exception as e:  # noqa: BLE001
            log.append({"step": step, "ok": False, "detail": f"{type(e).__name__}: {e}"})
            break
    return log
