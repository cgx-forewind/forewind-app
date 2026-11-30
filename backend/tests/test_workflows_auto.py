"""End-to-end checks of the AUTONOMOUS workflow paths (what the Demo panel's "Auto" buttons and the replay drive):
automatic anomaly processing, the senior-approval gate, emergency orchestration, technician selection, simulated
calls (accepted / declined / unanswered, 3-attempt bound, escalation), duplicate prevention, the safety-clearance
gate and role-dashboard synchronisation.

Real app, real trained artifacts, real replay data (no mocked predictions). Human responses are the simulated ones
(`/api/demo/advance {"simulate": ...}`), exactly what the frontend's Auto mode sends. No telephony exists anywhere.
"""
from __future__ import annotations

import os
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", f"sqlite:///{Path(tempfile.mkdtemp()).as_posix()}/auto.sqlite")
os.environ.setdefault("FOREWIND_AUTH_MODE", "demo")

from ml.common import ARTIFACTS  # noqa: E402

if not (ARTIFACTS / "model_manifest.json").exists():
    pytest.skip("models not trained — run scripts/forewind.py train-models", allow_module_level=True)

from fastapi.testclient import TestClient  # noqa: E402

from backend.app.config import SAFETY_CHECKLIST, settings  # noqa: E402
from backend.app.intelligence import orchestrator as orch  # noqa: E402
from backend.app.intelligence import technician_dispatch as disp  # noqa: E402
from backend.app.main import app  # noqa: E402
from backend.app.services import demo  # noqa: E402
from backend.app.services.auth import User  # noqa: E402
from backend.app.services.tasks import TransitionError  # noqa: E402

SENIOR, EXEC = {"x-demo-role": "senior"}, {"x-demo-role": "executive"}
ALL_OK = [True] * len(SAFETY_CHECKLIST)


def tech(tid: str) -> dict:
    return {"x-demo-role": "technician", "x-demo-tech": tid}


@pytest.fixture(scope="module")
def c():
    with TestClient(app) as client:
        yield client


# ------------------------------------------------------------------ helpers
def start(c, sid: str) -> dict:
    sc = next(s for s in c.get("/api/demo/scenarios", headers=SENIOR).json()["scenarios"] if s["id"] == sid)
    if not sc["available"]:
        pytest.skip(f"scenario '{sid}' not available: {sc.get('reason')}")
    r = c.post("/api/demo/start", json={"scenario_id": sid}, headers=SENIOR)
    assert r.status_code == 200, r.text
    return r.json()


def until(c, level: str) -> dict:
    st = start(c, level)
    r = c.post("/api/demo/advance", json={"until": level}, headers=SENIOR)
    assert r.status_code == 200, r.text
    assert r.json()["reached"] is True, "the catalog says the model reaches this level; nothing is ever forced"
    return {**r.json(), "focus": st["focus_turbine_id"]}


def sim(c, action: str, headers: dict = SENIOR):
    """Exactly the request the Demo panel sends for a simulated human step."""
    return c.post("/api/demo/advance", json={"simulate": action}, headers=headers)


def snap(c, headers: dict = SENIOR) -> dict:
    r = c.get("/api/engine/snapshot", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def roster(c) -> list[str]:
    return [t["id"] for t in c.get("/api/technicians", headers=SENIOR).json()]


def alerts(c) -> list[dict]:
    return c.get("/api/alerts?limit=200", headers=SENIOR).json()["items"]


def plans(c) -> list[dict]:
    return c.get("/api/maintenance/plans?limit=200", headers=SENIOR).json()["items"]


def task_list(c) -> list[dict]:
    return c.get("/api/tasks?limit=200", headers=SENIOR).json()["items"]


def calls(c) -> list[dict]:
    return c.get("/api/agent/calls", headers=SENIOR).json()


def counts(c) -> dict:
    s = snap(c)
    return {"alerts": len(alerts(c)), "plans": len(plans(c)), "tasks": len(task_list(c)), "calls": len(calls(c)), "jobs": len(s["jobs"]), "events": len(s["events"]),
            "attempts": sum(len(x["attempts"]) for x in calls(c))}


def assert_roles_in_sync(c, where: str) -> dict:
    """Senior, executive and technician views must describe the SAME incident state; a technician only ever
    receives their own task / call. Returns the senior snapshot."""
    s, e = snap(c), snap(c, EXEC)
    assert s["scenario"] == e["scenario"], where
    a = s["assignment"]
    assert (e["assignment"] or {}).get("id") == (a or {}).get("id") and (e["assignment"] or {}).get("status") == (a or {}).get("status"), where
    assert (s["call"] or {}).get("status") == (e["call"] or {}).get("status") and (s["call"] or {}).get("attempts") == (e["call"] or {}).get("attempts"), where
    assert [j["status"] for j in s["jobs"]] == [j["status"] for j in e["jobs"]], where
    assert all(x["tech"]["phone"] == "restricted" for x in e["candidates"]), "executive never receives technician contact data"
    ringing = s["call"]["attempts"][-1]["techId"] if s["call"] and s["call"]["status"] == "ringing" else None
    owner = a["techId"] if a and a["status"] != "declined" else None  # escalated / cancelled → nobody owns it any more
    api_tasks = {t["id"]: t for t in task_list(c)}
    for tid in roster(c):
        t = snap(c, tech(tid))
        assert [x["id"] for x in t["technicians"]] == [tid], "a technician only receives their own roster record"
        assert t["jobs"] == [] and t["finance"]["realized"]["spend"] == 0 and t["approval"] == "none", "no finance / plan economics for technicians"
        mine_api = c.get("/api/tasks", headers=tech(tid)).json()["items"]
        assert all(x["technician_id"] == tid for x in mine_api), "GET /api/tasks is scoped to the technician"
        if tid == owner:
            assert t["assignment"]["id"] == a["id"] and t["assignment"]["status"] == a["status"] and t["assignment"]["state"] == a["state"], f"{where}: owner view differs"
            assert t["scenario"] == s["scenario"], where
            assert any(x["id"] == a["id"] and x["state"] == api_tasks[a["id"]]["state"] for x in mine_api), where
            dash = c.get("/api/dashboard/technician", headers=tech(tid)).json()
            assert dash["tasks"][0]["id"] == a["id"] and dash["tasks"][0]["state"] == a["state"], where
        else:
            assert t["assignment"] is None, f"{where}: {tid} must not see {owner}'s task"
            assert not [x for x in mine_api if x["active"]], where
            if a and tid != a["techId"]:
                assert c.get(f"/api/tasks/{a['id']}", headers=tech(tid)).status_code == 403, where
        if tid == ringing:
            assert t["call"]["status"] == "ringing" and t["scenario"]["kind"] == "red", f"{where}: callee must see the call"
        elif tid != owner:
            assert t["call"] is None and t["scenario"]["kind"] == "none", f"{where}: {tid} must not see someone else's call"
    dash = c.get("/api/dashboard/senior", headers=SENIOR).json()
    assert dash["active_tasks"] == sum(1 for t in api_tasks.values() if t["active"]), where
    return s


# ------------------------------------------------------------------ 1. automatic anomaly processing
def test_replay_advance_processes_model_alerts_automatically(c):
    st = start(c, "yellow")
    focus = st["focus_turbine_id"]
    assert alerts(c) == [] and plans(c) == [] and task_list(c) == [], "a fresh replay starts with no workflow state"
    r = c.post("/api/demo/advance", json={"until": "yellow"}, headers=SENIOR).json()
    assert r["reached"] is True
    ups = {(t["turbine_id"], t["to"]) for t in r["transitions"] if (t["from"], t["to"]) in {("green", "yellow"), ("green", "red"), ("yellow", "red")}}
    assert (focus, "yellow") in ups, "the stop condition is the model's own level change of the focus turbine"
    al = alerts(c)
    # one alert per upward model transition — created by the advance itself, no manual step in between
    assert {(a["turbine_id"], a["level"]) for a in al} == ups and len(al) == len(ups)
    fa = next(a for a in al if a["turbine_id"] == focus)
    assert fa["source_timestamp"] == r["source_cursor"] and fa["status"] == "open" and fa["detail"]["model_version"] == r["model_version"]
    ps = plans(c)
    assert {p["turbine_id"] for p in ps} == {t for t, lv in ups if lv == "yellow"} and all(p["status"] == "awaiting_approval" and p["kind"] == "planned" for p in ps)
    s = snap(c)
    assert s["scenario"] == {"kind": "yellow", "turbineId": focus, "phase": "proposed"} and s["approval"] == "pending" and s["windows"]
    focus_steps = {e["step"] for e in s["events"] if e["turbineId"] == focus}
    assert {1, 2, 3, 4, 5, 6, 7, 9} <= focus_steps and not focus_steps & {10, 11, 12, 13}, "analysis ran automatically, nothing was dispatched"
    assert any(n["title"] == "Approval required" for n in s["notices"])


def test_plain_time_advance_also_raises_alerts(c):
    """The +6 h / +1 day / +3 days buttons (no `until`) go through the same automatic processing."""
    start(c, "yellow")
    seen = set()
    for _ in range(40):
        r = c.post("/api/demo/advance", json={"hours": 24}, headers=SENIOR).json()
        seen |= {(t["turbine_id"], t["to"]) for t in r["transitions"] if t["to"] in ("yellow", "red") and t["from"] != "red"}
        assert {(a["turbine_id"], a["level"]) for a in alerts(c)} == seen
        if seen or r["at_end"]:
            break
    if not seen:
        pytest.skip("no model alert in this replay")
    assert len(plans(c)) == len({t for t, lv in seen if lv == "yellow"})


# ------------------------------------------------------------------ 2. approval gate
def test_yellow_alert_is_never_dispatched_before_senior_approval(c):
    until(c, "yellow")
    s = assert_roles_in_sync(c, "yellow / awaiting approval")
    assert s["assignment"] is None and task_list(c) == [] and calls(c) == [] and s["jobs"] == []
    plan = next(p for p in plans(c) if p["turbine_id"] == s["scenario"]["turbineId"])
    win = s["selectedWindowId"]
    if not win:
        pytest.skip("no eligible window at this replay position")
    # the simulated-human helpers cannot conjure a task either
    for action in ("tech_accept", "tech_travel", "tech_arrive", "tech_clear", "tech_start", "tech_complete", "call_accept"):
        r = sim(c, action)
        assert r.status_code == 409, f"{action}: {r.status_code} {r.text}"
    # technician and executive cannot approve — on either API surface, with or without a window
    for h in (EXEC, tech("T-01"), {"x-demo-role": "technician"}):
        assert c.post("/api/engine/plans/approve", json={"windowId": win}, headers=h).status_code == 403
        assert c.post(f"/api/maintenance/plans/{plan['id']}/approve", json={"window_id": win}, headers=h).status_code == 403
        assert c.post(f"/api/maintenance/plans/{plan['id']}/approve", json={}, headers=h).status_code == 403
        assert c.post("/api/engine/plans/reject", json={"reason": "x"}, headers=h).status_code == 403
    assert task_list(c) == [] and snap(c)["approval"] == "pending" and snap(c)["jobs"] == []
    assert next(p for p in plans(c) if p["id"] == plan["id"])["status"] == "awaiting_approval"
    # senior approval is what creates and offers the task
    assert c.post("/api/engine/plans/approve", json={"windowId": win}, headers=SENIOR).status_code == 204
    ts = task_list(c)
    assert len(ts) == 1 and ts[0]["state"] == "awaiting_response" and ts[0]["kind"] == "planned" and ts[0]["plan_id"] == plan["id"]
    hist = [h["to"] for h in ts[0]["history"]]
    assert hist == ["proposed", "awaiting_approval", "approved", "assigned", "awaiting_response"], "assignment strictly after approval"
    p = next(p for p in plans(c) if p["id"] == plan["id"])
    assert p["status"] == "approved" and p["decided_by"] == "demo-senior@forewind.local"
    assert_roles_in_sync(c, "yellow / approved")


def test_ui_approval_acts_on_the_displayed_plan_not_the_newest_one(c):
    """Regression: background turbines raise their own plans while the replay advances; the single-incident UI
    (legacy approve / reject without a plan id) must still act on the focus plan it is showing."""
    focus = until(c, "yellow")["focus"]
    for _ in range(12):
        if plans(c)[0]["turbine_id"] != focus:
            break
        if c.post("/api/demo/advance", json={"hours": 24}, headers=SENIOR).json()["at_end"]:
            break
    if plans(c)[0]["turbine_id"] == focus:
        pytest.skip("no background turbine raised a newer plan in this replay")
    s = snap(c)
    assert s["scenario"]["turbineId"] == focus and s["approval"] == "pending" and s["selectedWindowId"].startswith(f"MW-{focus}-")
    r = c.post("/api/engine/plans/approve", json={"windowId": s["selectedWindowId"]}, headers=SENIOR)
    assert r.status_code == 204, r.text
    ts = task_list(c)
    assert [t["turbine_id"] for t in ts] == [focus]
    others = [p for p in plans(c) if p["turbine_id"] != focus]
    assert others and all(p["status"] == "awaiting_approval" for p in others), "background plans are untouched and still need their own approval"
    # same for the simulated senior used by the scripted demo
    until(c, "yellow")
    for _ in range(12):
        if plans(c)[0]["turbine_id"] != focus or c.post("/api/demo/advance", json={"hours": 24}, headers=SENIOR).json()["at_end"]:
            break
    assert sim(c, "approve").status_code == 200
    assert [t["turbine_id"] for t in task_list(c)] == [focus]


# ------------------------------------------------------------------ 3. duplicate prevention
def test_reprocessing_and_repeated_calls_create_no_duplicates(c):
    r = until(c, "yellow")
    focus, trans = r["focus"], r["transitions"]
    base = counts(c)
    # the same model transitions delivered again (e.g. a retried advance) are ignored
    orch.process_transitions(trans)
    orch.process_transitions([{"turbine_id": focus, "ts": r["source_cursor"], "from": "green", "to": "yellow", "risk_index": 0.5}])
    assert counts(c) == base
    # "advance until yellow" pressed again while already yellow: the cursor moves, nothing is duplicated for the focus turbine
    c.post("/api/demo/advance", json={"until": "yellow"}, headers=SENIOR)
    assert sum(1 for a in alerts(c) if a["turbine_id"] == focus) == 1 and sum(1 for p in plans(c) if p["turbine_id"] == focus) == 1
    # the model later drops to green and returns to yellow (hysteresis): still one alert / one open plan per turbine
    for _ in range(60):
        if c.post("/api/demo/advance", json={"hours": 72}, headers=SENIOR).json()["at_end"]:
            break
    al = alerts(c)
    assert len({(a["turbine_id"], a["level"]) for a in al}) == len(al), "one alert per turbine and level per run"
    open_plans = [p["turbine_id"] for p in plans(c) if p["status"] == "awaiting_approval"]
    assert len(open_plans) == len(set(open_plans)), "one plan awaiting approval per turbine"

    # double click on "Approve": two simultaneous approvals → exactly one task
    until(c, "yellow")
    win = snap(c)["selectedWindowId"]
    if not win:
        pytest.skip("no eligible window")
    senior = User(email="demo-senior@forewind.local", role="senior", demo=True)

    def approve(_):
        try:
            return orch.approve_plan(None, win, senior)["task_id"]
        except TransitionError as e:
            return e

    with ThreadPoolExecutor(4) as ex:
        res = list(ex.map(approve, range(4)))
    assert sum(isinstance(x, str) for x in res) == 1 and sum(isinstance(x, TransitionError) for x in res) == 3, res
    assert len(task_list(c)) == 1 and len(snap(c)["jobs"]) == 1
    assert c.post("/api/engine/plans/approve", json={"windowId": win}, headers=SENIOR).status_code == 409
    assert sim(c, "approve").status_code in (404, 409)
    owner = task_list(c)[0]["technician_id"]
    tid = task_list(c)[0]["id"]
    # repeated accept / repeated simulated steps
    assert sim(c, "tech_accept").status_code == 200
    assert sim(c, "tech_accept").status_code == 409
    assert c.post(f"/api/engine/assignments/{tid}/accept", headers=tech(owner)).status_code == 409
    assert sim(c, "tech_travel").status_code == 200
    assert sim(c, "tech_travel").status_code == 409
    assert len(task_list(c)) == 1 and len(snap(c)["jobs"]) == 1 and len(plans(c)) == len({p["turbine_id"] for p in plans(c)})
    assert [h["to"] for h in task_list(c)[0]["history"]].count("accepted") == 1


def test_red_alert_reprocessing_never_places_a_second_call(c):
    r = until(c, "red")
    focus = r["focus"]
    base = counts(c)
    assert base["calls"] == 1 and base["attempts"] == 1
    orch.process_transitions(r["transitions"])
    orch.process_transitions([{"turbine_id": focus, "ts": r["source_cursor"], "from": "yellow", "to": "red", "risk_index": 0.9}])
    assert counts(c) == base
    c.post("/api/demo/advance", json={"until": "red"}, headers=SENIOR)  # pressed again while red
    c.post("/api/demo/advance", json={"hours": 6}, headers=SENIOR)
    assert len(calls(c)) == 1 and len(calls(c)[0]["attempts"]) == 1 and sum(1 for t in task_list(c) if t["turbine_id"] == focus and t["active"]) == 1
    assert sum(1 for a in alerts(c) if a["turbine_id"] == focus and a["level"] == "red") == 1
    # the model leaves red and the replay runs to its end: no new emergency for the same turbine
    for _ in range(60):
        if c.post("/api/demo/advance", json={"hours": 72}, headers=SENIOR).json()["at_end"]:
            break
    assert len(calls(c)) == 1 and len(calls(c)[0]["attempts"]) == 1
    for h in (SENIOR, EXEC, tech(calls(c)[0]["queue"][0])):
        assert c.get("/api/engine/snapshot", headers=h).status_code == 200, "dashboards keep loading at the end of the replay"


# ------------------------------------------------------------------ 4. red workflow + technician selection
def test_red_alert_starts_emergency_orchestration_automatically(c):
    focus = until(c, "red")["focus"]
    s = assert_roles_in_sync(c, "red / first call ringing")
    assert s["scenario"] == {"kind": "red", "turbineId": focus, "phase": "calling"} and s["windows"] == [] and s["approval"] == "none"
    red = [a for a in alerts(c) if a["turbine_id"] == focus and a["level"] == "red"]
    assert len(red) == 1 and red[0]["status"] == "open"
    fp = [p for p in plans(c) if p["turbine_id"] == focus]
    assert [p["status"] for p in fp if p["kind"] == "emergency"] == ["approved"] and next(p for p in fp if p["kind"] == "emergency")["decided_by"] == "emergency-protocol"
    assert all(p["status"] == "superseded" for p in fp if p["kind"] == "planned"), "the pending planned work on the same turbine is superseded, not left open"
    t = [x for x in task_list(c) if x["turbine_id"] == focus]
    assert len(t) == 1 and t[0]["kind"] == "emergency" and t[0]["state"] == "awaiting_response" and not any(t[0]["clearance"])
    titles = [e["title"] for e in s["events"] if e["turbineId"] == focus]
    assert any(x.startswith("Emergency priority overrides financial optimisation") for x in titles) and "Emergency protocol initiated" in titles
    call = calls(c)[0]
    assert call["simulated"] is True and call["status"] == "ringing" and s["call"]["simulated"] is True
    # the queue is the ranked eligible on-call list, bounded by the configured number of attempts
    ranked = [x["tech"]["id"] for x in s["candidates"] if x["qualified"]]
    assert call["queue"] == ranked[: settings.max_call_attempts] and 1 <= len(call["queue"]) <= 3 and len(set(call["queue"])) == len(call["queue"])
    etas = [x["etaMin"] for x in s["candidates"] if x["qualified"]]
    assert etas == sorted(etas), "emergency ranking = shortest estimated response time first"
    by_id = {x["tech"]["id"]: x for x in s["candidates"]}
    for tid in call["queue"]:
        tk = by_id[tid]["tech"]
        assert tk["onCall"] and tk["status"] == "available" and not disp.missing_qualifications(disp.Tech(**_as_tech(tk)))
    assert t[0]["technician_id"] == call["queue"][0] and call["attempts"] == [{"techId": call["queue"][0], "outcome": "ringing"}]
    assert any(n["severity"] == "critical" for n in snap(c, EXEC)["notices"]) and any("RED ALERT" in n["title"] for n in s["notices"])


def _as_tech(ui: dict) -> dict:
    return dict(id=ui["id"], name=ui["name"], base=ui["base"], x=ui["x"], y=ui["y"], status=ui["status"], on_call=ui["onCall"], transport=ui["transport"], speed_kmh=ui["speedKmh"],
                skills=ui["skills"], certs=ui["certs"], equipment=ui["equipment"], site_access=["ALL"], rating=ui["rating"], phone=ui["phone"], unavailable_days=ui["unavailableDays"],
                workload_h=ui["workloadH"])


def test_technician_ranking_is_deterministic_and_respects_availability_and_skills(c):
    focus = start(c, "red")["focus_turbine_id"]

    def ranking(emergency: bool) -> dict:
        r = c.get(f"/api/technicians/ranking?turbine_id={focus}&emergency={'true' if emergency else 'false'}", headers=SENIOR)
        assert r.status_code == 200, r.text
        return r.json()

    for emergency in (True, False):
        a, b = ranking(emergency), ranking(emergency)
        assert a == b, "same inputs → same ranking"
        scores = [x["score"] for x in a["ranked"]]
        assert scores == sorted(scores, reverse=True) and a["selected"] == a["ranked"][0] and a["synthetic_roster"] is True
        rejected = {x["tech"]: x["reason"] for x in a["rejected"]}
        assert "Missing" in rejected["T-04"], "a technician without the required skill / certificates is never eligible"
        assert "T-06" in rejected, "off-shift technician (also lacks equipment) is never eligible"
        assert not {x["tech"]["id"] for x in a["ranked"]} & set(rejected)
    base = [x["tech"]["id"] for x in ranking(True)["ranked"]]
    first = base[0]
    try:
        for status, reason in (("off_shift", "Off shift"), ("busy", "assigned elsewhere")):
            assert c.post("/api/technicians/availability", json={"status": status, "technician_id": first}, headers=SENIOR).status_code == 200
            r = ranking(True)
            assert [x["tech"]["id"] for x in r["ranked"]] == base[1:], "the remaining order is unchanged"
            assert reason in next(x["reason"] for x in r["rejected"] if x["tech"] == first)
        # an unavailable technician is not called when the model raises red
        assert c.post("/api/technicians/availability", json={"status": "off_shift", "technician_id": first}, headers=SENIOR).status_code == 200
        c.post("/api/demo/advance", json={"until": "red"}, headers=SENIOR)
        q = calls(c)[0]["queue"]
        assert first not in q and q == base[1:][: settings.max_call_attempts]
    finally:
        assert c.post("/api/technicians/availability", json={"status": "available", "technician_id": first}, headers=SENIOR).status_code == 200
    # pure function: day availability for planned work, exclusion list, input-order independence of the eligible order
    techs = [disp.Tech(**{**t, "site_access": ["ALL"]}) for t in disp.SEED_TECHNICIANS]
    kw = dict(turbine_id="A-01", tx=40.0, ty=40.0, site="ALL")
    r1 = disp.rank(techs, emergency=False, day_offset=2, **kw)
    assert r1 == disp.rank(techs, emergency=False, day_offset=2, **kw)
    assert "T-02" not in [x["tech"]["id"] for x in r1 if x["qualified"]] and "T-02" in [x["tech"]["id"] for x in disp.rank(techs, emergency=False, day_offset=1, **kw) if x["qualified"]]
    q = [x["tech"]["id"] for x in disp.rank(techs, emergency=True, **kw) if x["qualified"]]
    assert [x["tech"]["id"] for x in disp.rank(list(reversed(techs)), emergency=True, **kw) if x["qualified"]] == q
    assert [x["tech"]["id"] for x in disp.rank(techs, emergency=True, exclude_ids=(q[0],), **kw) if x["qualified"]] == q[1:]


# ------------------------------------------------------------------ 5. simulated calls
def test_simulated_call_accepted(c):
    focus = until(c, "red")["focus"]
    call = calls(c)[0]
    callee = call["queue"][0]
    # only the technician being called can answer
    assert c.post(f"/api/agent/calls/{call['id']}/respond", json={"action": "accept"}, headers=SENIOR).status_code == 403
    assert c.post(f"/api/agent/calls/{call['id']}/respond", json={"action": "timeout"}, headers=EXEC).status_code == 403
    assert c.post(f"/api/agent/calls/{call['id']}/respond", json={"action": "accept"}, headers=tech(call["queue"][-1] if len(call["queue"]) > 1 else "T-06")).status_code == 403
    assert sim(c, "call_accept").status_code == 200
    s = assert_roles_in_sync(c, "red / call accepted")
    assert s["call"]["status"] == "connected" and s["call"]["attempts"] == [{"techId": callee, "outcome": "answered"}]
    assert s["assignment"]["techId"] == callee and s["assignment"]["status"] == "accepted" and s["assignment"]["kind"] == "emergency"
    assert [(j["kind"], j["status"]) for j in s["jobs"]] == [("emergency", "open")]
    assert any("Do not start any work before the permit-to-work and safety clearance" in line["text"] for line in s["call"]["transcript"])
    # a second answer (double click / late response) changes nothing
    before = counts(c)
    assert sim(c, "call_accept").status_code == 409
    assert c.post("/api/engine/calls/respond", json={"action": "accept"}, headers=tech(callee)).status_code == 404  # no ringing call any more
    assert c.post(f"/api/agent/calls/{call['id']}/respond", json={"action": "decline"}, headers=tech(callee)).status_code == 409
    assert counts(c) == before and len(calls(c)) == 1 and task_list(c)[0]["turbine_id"] == focus


def test_simulated_call_declined_rings_the_next_candidate(c):
    until(c, "red")
    call = calls(c)[0]
    if len(call["queue"]) < 2:
        pytest.skip("only one eligible on-call technician")
    first, second = call["queue"][0], call["queue"][1]
    assert sim(c, "call_decline").status_code == 200
    s = assert_roles_in_sync(c, "red / first declined, second ringing")
    assert s["call"]["status"] == "ringing" and s["call"]["attempts"] == [{"techId": first, "outcome": "declined"}, {"techId": second, "outcome": "ringing"}]
    assert s["assignment"]["techId"] == second and s["jobs"] == [], "no job is opened until somebody accepts"
    assert snap(c, tech(first))["call"] is None and snap(c, tech(first))["assignment"] is None
    assert c.post(f"/api/agent/calls/{call['id']}/respond", json={"action": "accept"}, headers=tech(first)).status_code == 403, "the technician who declined cannot take the call back"
    assert sim(c, "call_accept").status_code == 200
    s = assert_roles_in_sync(c, "red / second accepted")
    assert [a["outcome"] for a in s["call"]["attempts"]] == ["declined", "answered"] and s["assignment"]["techId"] == second and len(s["jobs"]) == 1
    assert len(calls(c)) == 1 and len(task_list(c)) == 1


def test_unanswered_calls_stop_after_three_attempts_and_escalate(c):
    focus = until(c, "red")["focus"]
    call = calls(c)[0]
    n = len(call["queue"])
    assert n <= settings.max_call_attempts == 3
    for i in range(n):
        assert snap(c)["call"]["attempts"][-1] == {"techId": call["queue"][i], "outcome": "ringing"}
        assert_roles_in_sync(c, f"red / attempt {i + 1} ringing")
        assert sim(c, "call_timeout").status_code == 200
    s = assert_roles_in_sync(c, "red / escalated")
    assert s["call"]["status"] == "escalated" and s["scenario"] == {"kind": "red", "turbineId": focus, "phase": "escalated"}
    assert [a["outcome"] for a in s["call"]["attempts"]] == ["no_answer"] * n and [a["techId"] for a in s["call"]["attempts"]] == call["queue"], "each candidate was rung exactly once"
    assert "Automated dispatch stopped; escalated to senior" in s["call"]["transcript"][-1]["text"]
    t = task_list(c)[0]
    assert t["state"] == "escalated" and t["active"] is False and s["jobs"] == []
    assert any("ESCALATION" in x["title"] for x in s["notices"]) and any("Escalation" in x["title"] for x in snap(c, EXEC)["notices"])
    # nothing more is dialled, whatever is sent afterwards (the Demo panel's "No reply" pressed again, late answers, …)
    before = counts(c)
    for action in ("call_timeout", "call_accept", "call_decline"):
        assert sim(c, action).status_code == 409
    for tid in call["queue"]:
        assert c.post(f"/api/agent/calls/{call['id']}/respond", json={"action": "accept"}, headers=tech(tid)).status_code == 409
        assert c.post("/api/engine/calls/respond", json={"action": "accept"}, headers=tech(tid)).status_code == 404
        assert snap(c, tech(tid))["call"] is None
    c.post("/api/demo/advance", json={"hours": 6}, headers=SENIOR)
    after = counts(c)
    assert (after["calls"], after["attempts"], after["tasks"], after["jobs"]) == (before["calls"], before["attempts"], before["tasks"], before["jobs"]) == (1, n, 1, 0)


def test_mixed_decline_and_timeout_are_bounded_too(c):
    until(c, "red")
    q = calls(c)[0]["queue"]
    for i, _ in enumerate(q):
        assert sim(c, "call_decline" if i % 2 == 0 else "call_timeout").status_code == 200
    s = snap(c)
    assert s["call"]["status"] == "escalated" and len(s["call"]["attempts"]) == len(q) <= 3
    assert [a["outcome"] for a in s["call"]["attempts"]] == ["declined" if i % 2 == 0 else "no_answer" for i in range(len(q))]


# ------------------------------------------------------------------ 6. safety clearance
@pytest.mark.parametrize("kind", ["yellow", "red"])
def test_work_cannot_start_or_finish_without_the_safety_checklist(c, kind):
    until(c, kind)
    if kind == "yellow":
        if not snap(c)["selectedWindowId"]:
            pytest.skip("no eligible window")
        assert sim(c, "approve").status_code == 200
        assert sim(c, "tech_accept").status_code == 200
    else:
        assert sim(c, "call_accept").status_code == 200
    a = snap(c)["assignment"]
    tid, me = a["id"], tech(a["techId"])
    adv = lambda body, h=me: c.post(f"/api/engine/assignments/{tid}/advance", json=body, headers=h)  # noqa: E731
    tr = lambda body, h=me: c.post(f"/api/tasks/{tid}/transition", json=body, headers=h)  # noqa: E731
    done = lambda h=me: c.post(f"/api/tasks/{tid}/complete", json={"notes": "work done", "findings": "finding"}, headers=h)  # noqa: E731

    def nothing_started():
        t = c.get(f"/api/tasks/{tid}", headers=SENIOR).json()
        assert t["state"] not in ("in_progress", "completed") and t["clearance_confirmed_at"] is None and not any(t["clearance"])

    # before arrival: clearance cannot be confirmed remotely, work cannot start or be completed
    for step in ("accepted", "travelling"):
        assert adv({"status": "in_progress", "clearance": ALL_OK}).status_code == 409
        assert adv({"status": "cleared", "clearance": ALL_OK}).status_code == 409, f"clearance is an ON-SITE step (task {step})"
        assert tr({"to": "in_progress", "clearance": ALL_OK}).status_code == 409
        assert done().status_code == 409 and sim(c, "tech_start").status_code == 409 and sim(c, "tech_complete").status_code == 409
        assert sim(c, "tech_clear").status_code == 409
        nothing_started()
        if step == "accepted":
            assert adv({"status": "travelling"}).status_code == 204
    assert adv({"status": "arrived"}).status_code == 204
    assert_roles_in_sync(c, f"{kind} / arrived")
    # on site: start is locked until EVERY item is confirmed by the assigned technician
    assert adv({"status": "in_progress"}).status_code == 409 and "Safety clearance" in tr({"to": "in_progress"}).json()["error"]
    assert adv({"status": "in_progress", "clearance": ALL_OK}).status_code == 409, "a checklist smuggled into the start request is ignored"
    assert sim(c, "tech_start").status_code == 409 and sim(c, "tech_complete").status_code == 409 and done().status_code == 409
    for bad in ([], [True], ALL_OK[:-1], ALL_OK[:-1] + [False], [False] * len(ALL_OK)):
        assert adv({"status": "cleared", "clearance": bad}).status_code == 409, bad
    assert adv({"status": "cleared"}).status_code == 409
    # nobody else can confirm it on the technician's behalf
    other = next(x for x in roster(c) if x != a["techId"])
    for h in (SENIOR, EXEC, tech(other)):
        assert adv({"status": "cleared", "clearance": ALL_OK}, h).status_code == 403
        assert tr({"to": "in_progress"}, h).status_code == 403
        assert done(h).status_code == 403
    nothing_started()
    assert snap(c)["assignment"]["status"] == "arrived"
    # full checklist → cleared → start → complete
    assert adv({"status": "cleared", "clearance": ALL_OK}).status_code == 204
    s = assert_roles_in_sync(c, f"{kind} / cleared")
    assert s["assignment"]["status"] == "cleared" and s["assignment"]["clearance"] == ALL_OK
    assert done().status_code == 409, "cleared is not started"
    assert adv({"status": "in_progress"}).status_code == 204
    assert_roles_in_sync(c, f"{kind} / in progress")
    assert c.post(f"/api/tasks/{tid}/complete", json={"notes": "", "findings": ""}, headers=me).status_code == 422
    assert done().status_code == 200
    assert done().status_code == 409, "a task is completed once"
    s = assert_roles_in_sync(c, f"{kind} / completed")
    assert s["scenario"]["phase"] == "completed" and [j["status"] for j in s["jobs"]] == ["completed"]
    hist = c.get(f"/api/tasks/{tid}", headers=SENIOR).json()["history"]
    notes = [h["note"] for h in hist]
    order = [h["to"] for h in hist]
    assert notes.index("safety clearance confirmed") < order.index("in_progress") < order.index("completed")
    assert len(c.get("/api/reports", headers=SENIOR).json()) == 1


# ------------------------------------------------------------------ 7. the exact request sequences of the Auto buttons
def test_auto_yellow_sequence_keeps_every_role_in_sync(c):
    """Same backend calls as DemoPanel 'Auto: yellow' (start healthy → yellow replay +24 h → until yellow → approve →
    simulated technician), checking all role views after every step."""
    start(c, "healthy")
    assert_roles_in_sync(c, "healthy")
    start(c, "yellow")
    assert c.post("/api/demo/advance", json={"hours": 24}, headers=SENIOR).status_code == 200
    assert c.post("/api/demo/advance", json={"until": "yellow"}, headers=SENIOR).json()["reached"] is True
    s = assert_roles_in_sync(c, "auto yellow / proposed")
    if not s["selectedWindowId"]:
        pytest.skip("no eligible window")
    assert c.post("/api/engine/plans/approve", json={"windowId": s["selectedWindowId"]}, headers=SENIOR).status_code == 204
    expect = {"tech_accept": ("accepted", "assigned"), "tech_travel": ("travelling", "assigned"), "tech_arrive": ("arrived", "assigned"), "tech_clear": ("cleared", "underway"),
              "tech_start": ("in_progress", "underway"), "tech_complete": ("completed", "completed")}
    assert assert_roles_in_sync(c, "auto yellow / offered")["assignment"]["status"] == "offered"
    for action, (status, phase) in expect.items():
        # the panel sends these with whatever role is currently displayed (technician, then senior)
        assert sim(c, action, {"x-demo-role": "technician"} if action in ("tech_accept", "tech_travel") else SENIOR).status_code == 200, action
        s = assert_roles_in_sync(c, f"auto yellow / {action}")
        assert s["assignment"]["status"] == status and s["scenario"]["phase"] == phase, action
    assert len(task_list(c)) == 1 and len(s["jobs"]) == 1 and calls(c) == []
    e = snap(c, EXEC)
    assert e["finance"]["realized"]["plannedJobs"] >= 1 and e["jobs"][0]["status"] == "completed"


def test_auto_red_sequence_keeps_every_role_in_sync(c):
    """Same backend calls as DemoPanel 'Auto: red' (until red → decline → accept → simulated technician → complete)."""
    start(c, "healthy")
    focus = until(c, "red")["focus"]
    assert_roles_in_sync(c, "auto red / ringing")
    if len(calls(c)[0]["queue"]) < 2:
        pytest.skip("only one eligible on-call technician")
    for action in ("call_decline", "call_accept"):
        assert sim(c, action, {"x-demo-role": "technician"}).status_code == 200
        assert_roles_in_sync(c, f"auto red / {action}")
    for action, status in (("tech_travel", "travelling"), ("tech_arrive", "arrived"), ("tech_clear", "cleared"), ("tech_start", "in_progress"), ("tech_complete", "completed")):
        assert sim(c, action).status_code == 200, action
        assert assert_roles_in_sync(c, f"auto red / {action}")["assignment"]["status"] == status
    s = snap(c)
    assert s["scenario"] == {"kind": "red", "turbineId": focus, "phase": "completed"} and s["call"]["status"] == "ended"
    assert len(calls(c)) == 1 and len(task_list(c)) == 1 and [(j["kind"], j["status"]) for j in s["jobs"]] == [("emergency", "completed")]
    assert all(a["status"] == "resolved" for a in alerts(c) if a["turbine_id"] == focus)
    hist = task_list(c)[0]["history"]
    assert "safety clearance confirmed" in [h["note"] for h in hist], "the simulated technician still goes through the clearance step"


def test_scripted_scenarios_match_their_description(c):
    r = c.post("/api/demo/script/escalation", headers=SENIOR).json()
    if all(x["ok"] for x in r["log"]):
        s = snap(c)
        assert s["call"]["status"] == "escalated" and len(s["call"]["attempts"]) <= 3
    r = c.post("/api/demo/script/technician_decline", headers=SENIOR).json()
    if all(x["ok"] for x in r["log"]) and len(r["log"]) == len(demo.VARIANTS["technician_decline"]["script"]):
        t = task_list(c)
        assert len(t) == 1 and t[0]["state"] == "accepted" and [h["to"] for h in t[0]["history"]].count("declined") == 1
        assert_roles_in_sync(c, "script technician_decline")
    assert c.post("/api/demo/reset", headers=SENIOR).status_code == 200
    assert_roles_in_sync(c, "after reset")
