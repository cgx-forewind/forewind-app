"""API + workflow tests against the real app, real trained artifacts and the real replay data (no mocked predictions)."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ["DATABASE_URL"] = f"sqlite:///{Path(tempfile.mkdtemp()).as_posix()}/api.sqlite"
os.environ["FOREWIND_AUTH_MODE"] = "demo"
for k in ("DATABRICKS_HOST", "DATABRICKS_TOKEN", "LLM_ENDPOINT"):
    os.environ.pop(k, None)  # tests must prove behaviour WITHOUT LLM credentials

from ml.common import ARTIFACTS  # noqa: E402  (honours FOREWIND_ARTIFACTS_DIR)

if not (ARTIFACTS / "model_manifest.json").exists():
    pytest.skip("models not trained — run scripts/forewind.py train-models", allow_module_level=True)

from fastapi.testclient import TestClient  # noqa: E402

from backend.app.config import SAFETY_CHECKLIST  # noqa: E402
from backend.app.main import app  # noqa: E402

SENIOR, EXEC, TECH = {"x-demo-role": "senior"}, {"x-demo-role": "executive"}, {"x-demo-role": "technician"}


@pytest.fixture(scope="module")
def c():
    with TestClient(app) as client:
        yield client


def tech(tid: str) -> dict:
    return {"x-demo-role": "technician", "x-demo-tech": tid}


def start(c, sid: str):
    sc = next(s for s in c.get("/api/demo/scenarios", headers=SENIOR).json()["scenarios"] if s["id"] == sid)
    if not sc["available"]:
        pytest.skip(f"scenario '{sid}' not available: {sc.get('reason')}")
    r = c.post("/api/demo/start", json={"scenario_id": sid}, headers=SENIOR)
    assert r.status_code == 200, r.text
    return r.json()


def to_yellow(c):
    start(c, "yellow")
    r = c.post("/api/demo/advance", json={"until": "yellow"}, headers=SENIOR).json()
    assert r["reached"] is True, "catalog says this event is detected; the live engine must agree"
    return c.get("/api/engine/snapshot", headers=SENIOR).json()


# ------------------------------------------------------------------ system / schemas
def test_health_readiness_models(c):
    assert c.get("/api/health").json()["status"] == "ok"
    r = c.get("/api/readiness").json()
    assert r["ready"] and r["models_loaded"] and r["llm_configured"] is False
    m = c.get("/api/models/status").json()
    assert m["loaded"] and m["models"]["failure_classifier"]["status"] == "not_trained" and m["models"]["rul"]["status"] == "not_trained"
    assert c.get("/api/models/metrics").json()["farms"]
    assert c.get("/api/data/status").json()["data_mode"] == "historical_replay"
    assert c.get("/openapi.json").status_code == 200


def test_snapshot_contract_for_every_role(c):
    start(c, "healthy")
    keys = {"site", "serverTime", "dataAgeMin", "me", "fleet", "predictions", "technicians", "events", "windows", "selectedWindowId", "approval", "candidates", "selectionNote",
            "assignment", "call", "notices", "jobs", "finance", "scenario", "upcomingTasks", "safetyChecklist", "activity", "dataMode"}
    for h, role in ((SENIOR, "senior"), (EXEC, "executive"), (TECH, "technician")):
        s = c.get("/api/engine/snapshot", headers=h).json()
        assert keys <= set(s) and s["me"]["role"] == role and s["dataMode"]["mode"] == "historical_replay"
    s = c.get("/api/engine/snapshot", headers=SENIOR).json()
    assert s["fleet"] and s["scenario"]["kind"] == "none"
    t = s["fleet"][0]
    assert {"id", "status", "risk", "riskScore", "sensors", "residual"} <= set(t)
    tel = c.get(f"/api/engine/turbines/{t['id']}/telemetry?hours=48", headers=SENIOR).json()
    assert tel and {"ts", "sourceTs", "temp", "expected", "residual", "anomaly", "risk"} <= set(tel[-1]) and len(tel) <= 600


def test_prediction_contract_never_fabricates_unsupported_outputs(c):
    start(c, "healthy")
    c.post("/api/demo/advance", json={"hours": 48}, headers=SENIOR)
    preds = [c.get(f"/api/turbines/{t['id']}/prediction", headers=SENIOR).json() for t in c.get("/api/turbines", headers=SENIOR).json()["items"]]
    assert all(q["risk_index"] is None or 0 <= q["risk_index"] <= 1 for q in preds)  # null = no evidence (e.g. non-normal operating status)
    p = next(q for q in preds if q["risk_index"] is not None and q["measured_temperature"] is not None)
    tid = p["turbine_id"]
    assert p["data_mode"] == "historical_replay" and p["model_version"].startswith(("forewind-", "rotoriq-"))
    assert p["failure_probability"] is None and p["failure_horizon_days"] is None and p["remaining_useful_life_days"] is None and p["prediction_uncertainty"] is None
    assert p["risk_level"] in ("green", "yellow", "red") and 0 <= p["risk_index"] <= 1
    assert p["measured_temperature"] is not None and p["expected_temperature"] is not None
    assert abs(p["temperature_residual"] - (p["measured_temperature"] - p["expected_temperature"])) < 1e-3
    assert any("not a failure probability" in x for x in p["limitations"])
    e = c.get(f"/api/turbines/{tid}/explanation", headers=SENIOR).json()
    assert e["expected"]["shap_attribution"] and "not a causal" in e["expected"]["shap_note"]
    assert c.get("/api/turbines/Z-99/prediction", headers=SENIOR).status_code == 404
    assert c.get(f"/api/turbines/{tid}/history?hours=0", headers=SENIOR).status_code == 422
    assert "error" in c.get(f"/api/turbines/{tid}/history?hours=0", headers=SENIOR).json()


# ------------------------------------------------------------------ authorisation
def test_role_restrictions_are_enforced_server_side(c):
    start(c, "healthy")
    assert c.get("/api/maintenance/plans", headers=TECH).status_code == 403
    assert c.get("/api/dashboard/executive", headers=TECH).status_code == 403
    assert c.get("/api/alerts", headers=TECH).status_code == 403
    assert c.get("/api/reports", headers=TECH).status_code == 403
    assert c.get("/api/audit", headers=EXEC).status_code == 403
    assert c.post("/api/reports/generate", json={"kind": "inc"}, headers=EXEC).status_code == 403
    t = c.get("/api/engine/snapshot", headers=tech("T-02")).json()
    assert t["finance"]["realized"]["spend"] == 0 and t["jobs"] == [] and [x["id"] for x in t["technicians"]] == ["T-02"]
    assert c.get("/api/technicians/T-01", headers=tech("T-02")).status_code == 403
    ex = c.get("/api/technicians", headers=EXEC).json()
    assert all(x["phone"] == "restricted" for x in ex), "technician contact/location data must not reach the executive role"
    assert c.get("/api/engine/snapshot", headers={"x-demo-role": "root"}).status_code == 400


# ------------------------------------------------------------------ yellow workflow
def test_yellow_alert_requires_approval_and_enforces_every_gate(c):
    s = to_yellow(c)
    assert s["scenario"]["kind"] == "yellow" and s["scenario"]["phase"] == "proposed" and s["approval"] == "pending"
    assert s["assignment"] is None, "nothing may be dispatched before senior approval"
    assert c.get("/api/tasks", headers=SENIOR).json()["total"] == 0
    assert {e["step"] for e in s["events"]} >= {1, 2, 3, 4, 5, 6, 7, 9}
    assert all(w["clearance"] == "pending" and w["failureDeadline"] is None for w in s["windows"])
    alert = c.get("/api/alerts", headers=SENIOR).json()["items"][0]
    assert alert["level"] == "yellow" and alert["source_timestamp"]
    plan = c.get("/api/maintenance/plans", headers=SENIOR).json()["items"][0]
    # executives and technicians cannot approve
    assert c.post("/api/engine/plans/approve", json={"windowId": s["selectedWindowId"]}, headers=EXEC).status_code == 403
    assert c.post(f"/api/maintenance/plans/{plan['id']}/approve", json={}, headers=TECH).status_code == 403
    # an ineligible window can never be approved
    bad = next((w for w in s["windows"] if not w["eligible"]), None)
    if bad:
        r = c.post(f"/api/maintenance/plans/{plan['id']}/approve", json={"window_id": bad["id"]}, headers=SENIOR)
        assert r.status_code == 409 and "not eligible" in r.json()["error"]
    if not s["selectedWindowId"]:
        pytest.skip("no eligible window in this replay position")
    r = c.post(f"/api/maintenance/plans/{plan['id']}/approve", json={"window_id": s["selectedWindowId"]}, headers=SENIOR)
    assert r.status_code == 200, r.text
    task_id, tid = r.json()["task_id"], r.json()["technician_id"]
    assert c.post(f"/api/maintenance/plans/{plan['id']}/approve", json={}, headers=SENIOR).status_code == 409, "double approval / duplicate dispatch must be rejected"
    assert c.get("/api/tasks", headers=SENIOR).json()["total"] == 1
    other = "T-05" if tid != "T-05" else "T-01"
    assert c.post(f"/api/tasks/{task_id}/respond", json={"action": "accept"}, headers=tech(other)).status_code == 403
    assert c.post(f"/api/tasks/{task_id}/respond", json={"action": "accept"}, headers=SENIOR).status_code == 403
    assert c.get(f"/api/tasks/{task_id}", headers=tech(other)).status_code == 403
    me = tech(tid)
    assert c.get("/api/engine/snapshot", headers=me).json()["assignment"]["status"] == "offered"
    assert c.post(f"/api/tasks/{task_id}/transition", json={"to": "travelling"}, headers=me).status_code == 409  # not accepted yet
    assert c.post(f"/api/tasks/{task_id}/respond", json={"action": "accept"}, headers=me).status_code == 200
    assert c.post(f"/api/tasks/{task_id}/respond", json={"action": "accept"}, headers=me).status_code == 409
    assert c.post(f"/api/tasks/{task_id}/transition", json={"to": "in_progress"}, headers=me).status_code == 409  # cannot skip travel/arrival/clearance
    assert c.post(f"/api/tasks/{task_id}/transition", json={"to": "travelling"}, headers=me).status_code == 200
    assert c.post(f"/api/tasks/{task_id}/transition", json={"to": "arrived"}, headers=me).status_code == 200
    r = c.post(f"/api/tasks/{task_id}/transition", json={"to": "in_progress"}, headers=me)
    assert r.status_code == 409 and "Safety clearance" in r.json()["error"]
    partial = [True] * (len(SAFETY_CHECKLIST) - 1) + [False]
    assert c.post(f"/api/tasks/{task_id}/transition", json={"to": "cleared", "clearance": partial}, headers=me).status_code == 409
    assert c.post(f"/api/tasks/{task_id}/complete", json={"notes": "done", "findings": "ok!"}, headers=me).status_code == 409
    assert c.post(f"/api/tasks/{task_id}/transition", json={"to": "cleared", "clearance": [True] * len(SAFETY_CHECKLIST)}, headers=me).status_code == 200
    assert c.get("/api/engine/snapshot", headers=me).json()["assignment"]["status"] == "cleared"
    assert c.post(f"/api/tasks/{task_id}/transition", json={"to": "in_progress"}, headers=me).status_code == 200
    assert c.post(f"/api/tasks/{task_id}/complete", json={"notes": "x", "findings": ""}, headers=me).status_code == 422
    assert c.post(f"/api/tasks/{task_id}/complete", json={"notes": "Work carried out.", "findings": "Test finding."}, headers=me).status_code == 200
    s = c.get("/api/engine/snapshot", headers=SENIOR).json()
    assert s["scenario"]["phase"] == "completed" and s["assignment"]["status"] == "completed" and s["jobs"][0]["status"] == "completed"
    assert any(e["step"] == 13 for e in s["events"])
    reps = c.get("/api/reports", headers=SENIOR).json()
    body = c.get(f"/api/reports/{reps[0]['id']}", headers=SENIOR).json()["body"]
    assert "HISTORICAL REPLAY" in body and task_id in body
    assert c.get("/api/engine/snapshot", headers=EXEC).json()["finance"]["realized"]["plannedJobs"] >= 1
    hist = [h["to"] for h in c.get(f"/api/tasks/{task_id}", headers=SENIOR).json()["history"]]
    assert hist[:6] == ["proposed", "awaiting_approval", "approved", "assigned", "awaiting_response", "accepted"] and hist[-1] == "completed"
    assert any(a["action"] == "plan.approve" and a["ok"] is False for a in c.get("/api/audit", headers=SENIOR).json()) or not bad


def test_technician_decline_reoffers_to_next_eligible(c):
    s = to_yellow(c)
    if not s["selectedWindowId"]:
        pytest.skip("no eligible window")
    r = c.post("/api/engine/plans/approve", json={"windowId": s["selectedWindowId"]}, headers=SENIOR)
    assert r.status_code == 204
    a = c.get("/api/engine/snapshot", headers=SENIOR).json()["assignment"]
    first = a["techId"]
    assert c.post(f"/api/engine/assignments/{a['id']}/decline", json={"reason": "unwell"}, headers=tech(first)).status_code == 204
    a2 = c.get("/api/engine/snapshot", headers=SENIOR).json()["assignment"]
    assert a2["techId"] != first and a2["status"] == "offered" and a2["id"] == a["id"]
    assert c.get("/api/engine/snapshot", headers=tech(first)).json()["assignment"] is None, "the declined technician no longer sees the task"
    assert c.post(f"/api/engine/assignments/{a['id']}/accept", headers=tech(first)).status_code == 403


def test_plan_rejection_and_recompute(c):
    to_yellow(c)
    assert c.post("/api/engine/plans/reject", json={"reason": "crane unavailable"}, headers=SENIOR).status_code == 204
    s = c.get("/api/engine/snapshot", headers=SENIOR).json()
    assert s["approval"] == "rejected" and s["assignment"] is None
    assert c.post("/api/engine/plans/recompute", headers=SENIOR).status_code == 204
    assert c.get("/api/engine/snapshot", headers=SENIOR).json()["approval"] == "pending"


# ------------------------------------------------------------------ red workflow
def to_red(c):
    start(c, "red")
    r = c.post("/api/demo/advance", json={"until": "red"}, headers=SENIOR).json()
    assert r["reached"] is True
    return c.get("/api/engine/snapshot", headers=SENIOR).json()


def test_red_alert_emergency_dispatch_escalates_and_stops(c):
    s = to_red(c)
    assert s["scenario"]["kind"] == "red" and s["call"]["status"] == "ringing" and s["windows"] == []
    assert any(e["title"].startswith("Emergency priority overrides") for e in s["events"])
    assert any(n["severity"] == "critical" for n in c.get("/api/engine/snapshot", headers=EXEC).json()["notices"])
    call = c.get("/api/agent/calls", headers=SENIOR).json()[0]
    queue = call["queue"]
    assert 1 <= len(queue) <= 3 and len(set(queue)) == len(queue), "bounded attempts, nobody is called twice"
    assert c.post(f"/api/agent/calls/{call['id']}/respond", json={"action": "accept"}, headers=tech("T-06")).status_code == 403  # not the callee
    for i, tid in enumerate(queue):
        r = c.post(f"/api/agent/calls/{call['id']}/respond", json={"action": "decline" if i == 0 else "timeout"}, headers=tech(tid))
        assert r.status_code == 200, r.text
    s = c.get("/api/engine/snapshot", headers=SENIOR).json()
    assert s["call"]["status"] == "escalated" and s["scenario"]["phase"] == "escalated"
    assert [a["outcome"] for a in s["call"]["attempts"]] == ["declined"] + ["no_answer"] * (len(queue) - 1)
    assert any("ESCALATION" in n["title"] for n in s["notices"])
    assert c.post(f"/api/agent/calls/{call['id']}/respond", json={"action": "accept"}, headers=tech(queue[-1])).status_code == 409, "dispatch stopped after escalation"
    assert c.get("/api/tasks", headers=SENIOR).json()["items"][0]["state"] == "escalated"


def test_red_alert_accept_still_requires_safety_clearance(c):
    s = to_red(c)
    callee = c.get("/api/agent/calls", headers=SENIOR).json()[0]["queue"][0]
    assert c.post("/api/engine/calls/respond", json={"action": "accept"}, headers=tech(callee)).status_code == 204
    a = c.get("/api/engine/snapshot", headers=tech(callee)).json()["assignment"]
    assert a["kind"] == "emergency" and a["status"] == "accepted"
    assert c.post(f"/api/engine/assignments/{a['id']}/advance", json={"status": "in_progress"}, headers=tech(callee)).status_code == 409
    c.post(f"/api/engine/assignments/{a['id']}/advance", json={"status": "travelling"}, headers=tech(callee))
    c.post(f"/api/engine/assignments/{a['id']}/advance", json={"status": "arrived"}, headers=tech(callee))
    r = c.post(f"/api/engine/assignments/{a['id']}/advance", json={"status": "in_progress", "clearance": [True] * 9}, headers=tech(callee))
    assert r.status_code == 409, "emergency dispatch never bypasses the on-site clearance step"


# ------------------------------------------------------------------ agent
def test_agent_without_llm_credentials_does_not_fake_answers(c):
    to_yellow(c)
    r = c.post("/api/agent/chat", json={"message": "Why is the turbine flagged?"}, headers=SENIOR).json()
    assert r["llm"] is False and "LLM not configured" in r["text"] and r["toolsUsed"] == ["explain_prediction"]
    assert r["report"]["rows"], "deterministic tool output is returned as structured rows"
    r = c.post("/api/engine/assistant", json={"role": "senior", "message": "show financial impact"}, headers=TECH).json()
    assert r["llm"] is False and r["toolsUsed"] == ["get_my_task"], "client-supplied role is ignored; technicians never get finance tools"
    assert c.post("/api/agent/chat", json={"message": ""}, headers=SENIOR).status_code == 422


def test_agent_tools_cannot_override_authorisation_or_safety(c):
    from backend.app.intelligence import llm_agent
    from backend.app.services.auth import User

    s = to_yellow(c)
    techu, senior = User("t@x", "technician", "T-01"), User("s@x", "senior")
    assert "may not use" in llm_agent.call_tool("assign_approved_task", {}, techu)["error"]
    assert "may not use" in llm_agent.call_tool("generate_executive_report", {}, techu)["error"]
    assert "invalid arguments" in llm_agent.call_tool("get_turbine_status", {"turbine_id": "A-01; DROP TABLE tasks"}, senior)["error"]
    bad = next((w for w in s["windows"] if not w["eligible"]), None)
    if bad:  # even the senior's own tool call cannot push an ineligible window through
        assert "not eligible" in llm_agent.call_tool("assign_approved_task", {"window_id": bad["id"]}, senior)["error"]
    focus = s["scenario"]["turbineId"]
    assert llm_agent.call_tool("initiate_emergency_workflow", {"turbine_id": focus}, senior)["started"] is False
    f = llm_agent.call_tool("get_failure_prediction", {"turbine_id": focus}, senior)
    assert f["failure_probability"] is None and "unavailable" in f["status"]
    assert llm_agent.call_tool("get_remaining_useful_life", {"turbine_id": focus}, senior)["remaining_useful_life_days"] is None
    assert c.get("/api/tasks", headers=SENIOR).json()["total"] == 0


# ------------------------------------------------------------------ degraded modes
def test_missing_models_give_explicit_unavailable_state(tmp_path, monkeypatch):
    from backend.app import config
    from backend.app.services.replay import Replay

    monkeypatch.setattr(config, "settings", config.Settings(artifacts_dir=tmp_path))
    from backend.app.services import replay as replay_mod
    monkeypatch.setattr(replay_mod, "settings", config.settings)
    r = Replay()
    r.load()
    assert not r.ready and r.models == {} and "manifest not found" in r.load_error
    assert r.status()["data_mode"] == "unavailable"


def test_demo_reset_and_unknown_scenario(c):
    assert c.post("/api/demo/start", json={"scenario_id": "nope"}, headers=SENIOR).status_code == 404
    assert c.post("/api/demo/reset", headers=SENIOR).status_code == 200
    s = c.get("/api/engine/snapshot", headers=SENIOR).json()
    assert s["scenario"]["kind"] == "none" and s["events"][0]["title"].startswith("Replay started")
