"""Phase 3: advisory general detector, human authorization of emergency dispatch, demo reset, conversation memory,
deployment packaging. Real app, real trained artifacts, real replay data; the LLM endpoint is the in-process MOCK
transport of test_llm_agent (nothing here proves anything about a live endpoint)."""
from __future__ import annotations

import gzip
import json
import shutil

import pandas as pd
import pytest

from backend.tests.test_llm_agent import FakeEndpoint, ask, http_error, mock_settings, say, tc  # also sets the test environment

from fastapi.testclient import TestClient  # noqa: E402

from backend.app.config import Settings, settings  # noqa: E402
from backend.app.database import db  # noqa: E402
from backend.app.intelligence import llm_agent  # noqa: E402
from backend.app.intelligence import orchestrator as orch  # noqa: E402
from backend.app.main import app  # noqa: E402
from backend.app.services import demo, fleet, snapshot  # noqa: E402
from backend.app.services.auth import User  # noqa: E402
from backend.app.services.replay import replay  # noqa: E402
from ml.inference import engine as ml_engine  # noqa: E402

SENIOR, EXEC = {"x-demo-role": "senior"}, {"x-demo-role": "executive"}
PRIMARY_VERSION = "rotoriq-20261129-6ee117aa70"
GENERAL_VERSION = "rotoriq-20261128-3054db734d"


def tech(tid: str) -> dict:
    return {"x-demo-role": "technician", "x-demo-tech": tid}


@pytest.fixture(scope="module")
def c():
    with TestClient(app) as client:
        yield client


@pytest.fixture(autouse=True)
def _clean():
    llm_agent._history.clear()
    yield
    llm_agent._history.clear()


def use(monkeypatch, **kw):
    """Run the engine with different settings (the modules hold a reference to the settings object)."""
    s = Settings(**kw)
    for mod in (orch, fleet, snapshot, demo):
        monkeypatch.setattr(mod, "settings", s)
    return s


def start(c, sid):
    r = c.post("/api/demo/start", json={"scenario_id": sid}, headers=SENIOR)
    assert r.status_code == 200, r.text
    return r.json()


def advance_to(c, source_ts: str):
    cur = pd.Timestamp(c.get("/api/demo/scenarios", headers=SENIOR).json()["current"]["source_cursor"])
    h = (pd.Timestamp(source_ts) - cur) / pd.Timedelta(hours=1)
    assert h > 0
    return c.post("/api/demo/advance", json={"hours": float(h)}, headers=SENIOR).json()


def snap(c, h=SENIOR):
    return c.get("/api/engine/snapshot", headers=h).json()


def rows(c, path):
    j = c.get(path, headers=SENIOR).json()
    return j["items"] if isinstance(j, dict) else j


# ------------------------------------------------------------------ preserved system
def test_phase2_models_are_still_the_primary_pathway(c):
    st = c.get("/api/models/status").json()
    assert st["loaded"] and st["version"] == PRIMARY_VERSION and st["artifact_integrity"] == "sha256 verified at load"
    assert st["models"]["anomaly_detector"]["chosen"] == {"A": "evidence", "B": "evidence"}
    g = st["models"]["general_anomaly_detector"]
    assert g["status"] == "loaded" and g["version"] == GENERAL_VERSION and g["artifact_integrity"] == "sha256 verified at load"
    assert "never dispatch" in g["role"]
    r = c.get("/api/readiness").json()
    assert r["operations_mode"] == "simulated" and r["human_dispatch_authorization"] is False and r["general_detector"]["available"] is True
    assert "sqlite" == r["storage"]["backend"] and "://" not in json.dumps(r["storage"])


# ------------------------------------------------------------------ dual detector
def test_general_detector_only_produces_advisories(c):
    start(c, "healthy")
    c.post("/api/demo/advance", json={"hours": 500}, headers=SENIOR)
    adv = c.get("/api/advisories", headers=SENIOR).json()
    assert adv["available"] and adv["pathway"] == "general_anomaly_advisory" and adv["total"] >= 1, "the phase-1 detector alerts on background turbines in this window"
    for a in adv["items"]:
        assert a["can_trigger_dispatch"] is False and a["bearing_specific"] is False and a["tier"] in ("informational", "senior_review")
        assert a["detail"]["model_version"] == GENERAL_VERSION and "bearing-specific detector" in a["detail"]["relation_to_bearing_pathway"]
    alerted = {a["turbine_id"] for a in rows(c, "/api/alerts")}
    only_general = {a["turbine_id"] for a in adv["items"]} - alerted
    assert only_general, "expected a turbine flagged by the general detector alone"
    # nothing operational exists for a turbine that only the general detector flagged
    assert not [t for t in rows(c, "/api/tasks") if t["turbine_id"] in only_general]
    assert not [p for p in rows(c, "/api/maintenance/plans") if p["turbine_id"] in only_general]
    assert not [x for x in rows(c, "/api/agent/calls") if x["turbine_id"] in only_general]
    s = snap(c)
    assert s["scenario"]["kind"] == "none" or s["scenario"]["turbineId"] not in only_general
    assert {a["id"] for a in s["advisories"]} == {a["id"] for a in adv["items"]}
    assert snap(c, EXEC)["advisories"] == [] and snap(c, tech("T-01"))["advisories"] == []
    t = next(iter(only_general))
    p = c.get(f"/api/turbines/{t}/prediction", headers=SENIOR).json()
    assert p["pathway"] == "bearing_risk_primary" and p["risk_level"] == "green"
    g = p["general_anomaly"]
    assert g["available"] and g["advisory_only"] is True and g["can_trigger_dispatch"] is False and g["tier"] in ("none", "informational", "senior_review")
    assert g["model_version"] == GENERAL_VERSION and p["model_version"] == PRIMARY_VERSION


def test_general_senior_review_level_never_starts_the_emergency_workflow(c):
    start(c, "red")
    advance_to(c, "2023-01-19 12:00:00")  # general detector is at its upper level; the bearing detector is not yet critical
    adv = [a for a in c.get("/api/advisories", headers=SENIOR).json()["items"] if a["turbine_id"] == "A-10"]
    assert {a["tier"] for a in adv} == {"informational", "senior_review"}
    assert c.get("/api/turbines/A-10/prediction", headers=SENIOR).json()["risk_level"] == "yellow"
    assert rows(c, "/api/agent/calls") == [] and not [t for t in rows(c, "/api/tasks") if t["kind"] == "emergency"]
    assert any("General anomaly" in n["title"] and "Advisory only" in n["body"] for n in snap(c)["notices"])
    audit = c.get("/api/audit?limit=500", headers=SENIOR).json()
    assert any(a["action"] == "advisory.raise" and a["detail"]["can_trigger_dispatch"] is False for a in audit)


def test_advisory_acknowledge_is_senior_only_and_audited(c):
    start(c, "healthy")
    c.post("/api/demo/advance", json={"hours": 500}, headers=SENIOR)
    a = c.get("/api/advisories", headers=SENIOR).json()["items"][0]
    assert c.post(f"/api/advisories/{a['id']}/acknowledge", headers=EXEC).status_code == 403
    assert c.get("/api/advisories", headers=EXEC).status_code == 403 and c.get("/api/advisories", headers=tech("T-01")).status_code == 403
    r = c.post(f"/api/advisories/{a['id']}/acknowledge", headers=SENIOR).json()
    assert r["status"] == "acknowledged" and r["acknowledged_by"] == "demo-senior@forewind.local"
    assert any(x["action"] == "advisory.acknowledge" for x in c.get("/api/audit", headers=SENIOR).json())


def test_general_detector_failure_leaves_the_primary_pathway_working(c, monkeypatch, tmp_path):
    monkeypatch.setattr(replay, "general", {})
    monkeypatch.setattr(replay, "general_error", "ArtifactError: simulated missing artifacts")
    st = start(c, "yellow")
    assert st["general_detector"]["available"] is False and "ArtifactError" in st["general_detector"]["reason"]
    r = c.post("/api/demo/advance", json={"until": "yellow"}, headers=SENIOR).json()
    assert r["reached"] is True
    assert c.get("/api/advisories", headers=SENIOR).json()["available"] is False
    assert c.get("/api/turbines/B-06/prediction", headers=SENIOR).json()["general_anomaly"]["available"] is False
    assert snap(c)["scenario"]["kind"] == "yellow"


def test_general_detector_refuses_tampered_artifacts(tmp_path):
    src = settings.general_detector_dir
    dst = tmp_path / "general"
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("replay", "external_validation", "*.md"))
    f = dst / "anomaly_detector" / "farm_B" / "config.json"
    f.write_text(f.read_text(encoding="utf-8").replace('"cusum"', '"combined"', 1), encoding="utf-8")
    with pytest.raises(ml_engine.ArtifactError, match="hash mismatch"):
        ml_engine.load_all(dst, verify=True)


# ------------------------------------------------------------------ dispatch safeguards
def to_red(c):
    start(c, "red")
    r = c.post("/api/demo/advance", json={"until": "red"}, headers=SENIOR).json()
    assert r["reached"] is True
    return snap(c)


def test_default_demo_keeps_the_automatic_simulated_call_and_audits_it(c):
    s = to_red(c)
    assert s["call"]["status"] == "ringing" and s["call"]["simulated"] is True and s["dispatchAuthorization"] is None
    assert s["operations"] == {"mode": "simulated", "humanDispatchAuthorization": False, "callsSimulated": True, "assignmentsSimulated": True, "label": "Simulated operations (hackathon demo)"}
    p = c.get("/api/turbines/A-10/prediction", headers=SENIOR).json()["automatic_dispatch"]
    assert p["eligible"] is True and p["leading_channel_reliable"] and p["leading_channel_is_bearing"] and p["calls_and_assignments"] == "simulated"
    audit = c.get("/api/audit?limit=500", headers=SENIOR).json()
    st = next(a for a in audit if a["action"] == "dispatch.emergency_start")
    assert st["actor"] == "engine" and st["detail"]["simulated_calls"] is True and "automatic" in st["detail"]["basis"]
    assert any(a["action"] == "alert.raise" and a["detail"]["level"] == "red" and a["detail"]["pathway"] == "bearing_risk_primary" for a in audit)


def test_human_authorization_gate_blocks_dispatch_until_the_senior_decides(c, monkeypatch):
    use(monkeypatch, dispatch_authorization_flag=True)
    s = to_red(c)
    assert s["call"] is None and s["assignment"] is None and s["scenario"]["kind"] == "red"
    assert rows(c, "/api/agent/calls") == [] and not [t for t in rows(c, "/api/tasks") if t["kind"] == "emergency"]
    auth = s["dispatchAuthorization"]
    assert auth["status"] == "pending" and auth["turbineId"] == "A-10" and auth["canDecide"] is True
    assert snap(c, EXEC)["dispatchAuthorization"]["canDecide"] is False
    assert any("authorization required" in n["title"] for n in s["notices"])
    assert any(e["title"] == "Emergency dispatch awaiting human authorization" for e in s["events"])
    # the replay moving on does not dispatch either
    c.post("/api/demo/advance", json={"hours": 12}, headers=SENIOR)
    assert rows(c, "/api/agent/calls") == []
    # only the senior may decide
    url = f"/api/alerts/{auth['alertId']}/dispatch-authorization"
    assert c.post(url, json={"decision": "authorize"}, headers=EXEC).status_code == 403
    assert c.post(url, json={"decision": "authorize"}, headers=tech("T-01")).status_code == 403
    assert c.post("/api/engine/dispatch/decide", json={"decision": "authorize"}, headers=EXEC).status_code == 403
    assert c.post(url, json={"decision": "maybe"}, headers=SENIOR).status_code == 422
    assert rows(c, "/api/agent/calls") == []
    r = c.post(url, json={"decision": "authorize", "reason": "confirmed with control room"}, headers=SENIOR)
    assert r.status_code == 200, r.text
    rec = r.json()["dispatch_authorization"]
    assert rec["status"] == "authorized" and rec["decided_by"] == "demo-senior@forewind.local" and rec["evidence_at_decision"]["leading_channel_reliable"] is True
    s = snap(c)
    assert s["call"]["status"] == "ringing" and s["dispatchAuthorization"]["status"] == "authorized"
    plan = next(p for p in rows(c, "/api/maintenance/plans") if p["kind"] == "emergency")
    assert plan["decided_by"] == "demo-senior@forewind.local"
    assert c.post(url, json={"decision": "authorize"}, headers=SENIOR).status_code == 409, "a decision cannot be taken twice"
    assert len(rows(c, "/api/agent/calls")) == 1
    audit = c.get("/api/audit?limit=500", headers=SENIOR).json()
    acts = [a["action"] for a in audit]
    assert {"dispatch.authorization_requested", "dispatch.authorize", "dispatch.emergency_start"} <= set(acts)
    assert any(a["action"] == "dispatch.authorize" and a["ok"] is False and a["role"] == "executive" for a in audit), "refused attempts are audited too"
    assert next(a for a in audit if a["action"] == "dispatch.emergency_start")["detail"]["basis"] == "demo-senior@forewind.local"
    # authorization is not safety clearance: after acceptance the work still cannot start
    t_id = s["call"] and snap(c, tech(rows(c, "/api/agent/calls")[0]["queue"][0]))["me"]["techId"]
    th = tech(t_id)
    assert c.post("/api/engine/calls/respond", json={"action": "accept"}, headers=th).status_code == 204
    task = next(t for t in rows(c, "/api/tasks") if t["kind"] == "emergency")
    for to in ("travelling", "arrived"):
        assert c.post(f"/api/tasks/{task['id']}/transition", json={"to": to}, headers=th).status_code == 200
    r = c.post(f"/api/tasks/{task['id']}/transition", json={"to": "in_progress"}, headers=th)
    assert r.status_code == 409 and "Safety clearance incomplete" in r.json()["error"]
    r = c.post(f"/api/tasks/{task['id']}/transition", json={"to": "cleared", "clearance": [True, True, True, False]}, headers=th)
    assert r.status_code == 409


def test_declined_authorization_calls_nobody_and_goes_to_senior_review(c, monkeypatch):
    use(monkeypatch, dispatch_authorization_flag=True)
    to_red(c)
    assert c.post("/api/engine/dispatch/decide", json={"decision": "decline", "reason": "sensor being checked"}, headers=SENIOR).status_code == 204
    s = snap(c)
    assert s["call"] is None and rows(c, "/api/agent/calls") == [] and s["dispatchAuthorization"]["status"] == "declined"
    assert s["approval"] == "pending", "the case continues as a plan awaiting the senior's approval"
    assert c.post("/api/engine/dispatch/decide", json={"decision": "authorize"}, headers=SENIOR).status_code == 404


def test_real_operations_mode_always_requires_authorization_and_disables_simulated_actors(c, monkeypatch):
    s = use(monkeypatch, operations_mode="real", dispatch_authorization_flag=False)
    assert s.real_operations and s.human_dispatch_authorization
    assert Settings(operations_mode="production").human_dispatch_authorization, "any value other than 'simulated' is treated as real"
    sn = to_red(c)
    assert sn["call"] is None and sn["dispatchAuthorization"]["status"] == "pending" and sn["operations"]["mode"] == "real"
    for action in ("authorize_dispatch", "approve", "call_accept", "tech_clear"):
        r = c.post("/api/demo/advance", json={"simulate": action}, headers=SENIOR)
        assert r.status_code == 403 and "real operations mode" in r.json()["error"], action
    assert rows(c, "/api/agent/calls") == []


def test_demo_control_can_play_the_senior_authorization_in_simulated_mode(c, monkeypatch):
    use(monkeypatch, dispatch_authorization_flag=True)
    to_red(c)
    assert c.post("/api/demo/advance", json={"simulate": "authorize_dispatch"}, headers=SENIOR).status_code == 200
    assert snap(c)["call"]["status"] == "ringing"
    assert any(a["action"] == "demo.simulate.authorize_dispatch" and a["detail"]["simulated"] is True for a in c.get("/api/audit?limit=500", headers=SENIOR).json())


# ------------------------------------------------------------------ demo reset
def test_reset_restores_the_roster_and_keeps_the_audit_log(c):
    start(c, "yellow")
    assert c.post("/api/technicians/availability", json={"status": "off_shift", "technician_id": "T-01"}, headers=SENIOR).status_code == 200
    assert next(t for t in c.get("/api/technicians", headers=SENIOR).json() if t["id"] == "T-01")["status"] == "off_shift"
    n_audit = len(c.get("/api/audit?limit=500", headers=SENIOR).json())
    r = c.post("/api/demo/reset", headers=SENIOR).json()
    assert r["scenario_id"] == "healthy"
    assert next(t for t in c.get("/api/technicians", headers=SENIOR).json() if t["id"] == "T-01")["status"] == "available"
    s = snap(c)
    assert s["scenario"] == {"kind": "none", "turbineId": None, "phase": "idle"} and s["advisories"] == [] and s["assignment"] is None and s["call"] is None
    assert len(c.get("/api/audit?limit=500", headers=SENIOR).json()) >= min(n_audit, 500), "reset never clears the audit log"
    assert any(a["action"] == "demo.start" for a in c.get("/api/audit?limit=20", headers=SENIOR).json())


def test_replay_is_reproducible(c):
    """Same scenario twice → the same model-side facts (alert source row, risk index, leading channel)."""
    def run():
        start(c, "red")
        r = c.post("/api/demo/advance", json={"until": "red"}, headers=SENIOR).json()
        al = sorted(((a["turbine_id"], a["level"], a["source_timestamp"], a["risk_index"], a["detail"]["channel"], a["detail"]["measured"]) for a in rows(c, "/api/alerts")))
        adv = sorted((a["turbine_id"], a["tier"], a["source_timestamp"]) for a in c.get("/api/advisories", headers=SENIOR).json()["items"])
        return r["source_cursor"], al, adv
    assert run() == run()


# ------------------------------------------------------------------ assistant: multi-turn (MOCK transport)
@pytest.fixture
def fake(monkeypatch):
    f = FakeEndpoint()
    monkeypatch.setattr(llm_agent, "settings", mock_settings(f.host))
    monkeypatch.setattr(llm_agent, "_RETRY_WAIT_S", 0.01)
    yield f
    f.close()


def roles(req):
    return [m["role"] for m in req["body"]["messages"]]


def test_mock_transport_multi_turn_conversation(c, fake):
    start(c, "yellow")
    u = User(email="demo-senior@forewind.local", role="senior", demo=True)
    fake.script = [ask(tc("get_turbine_status", {"turbine_id": "B-06"})), say("MOCK: B-06 is green"), say("MOCK: follow-up answer")]
    assert llm_agent.chat("What is the status of B-06?", u)["text"] == "MOCK: B-06 is green"
    assert llm_agent.chat("And what about its bearing?", u)["text"] == "MOCK: follow-up answer"
    first, second, third = fake.requests
    assert roles(first) == ["system", "user"] and roles(second) == ["system", "user", "assistant", "tool"]
    assert "content" not in second["body"]["messages"][2], "assistant turn with tool calls is sent without a content key"
    m = third["body"]["messages"]
    assert roles(third) == ["system", "user", "assistant", "user"], "earlier turns are replayed as text only — no tool results"
    assert m[1]["content"] == "What is the status of B-06?" and m[2]["content"] == "MOCK: B-06 is green" and m[3]["content"] == "And what about its bearing?"
    assert "re-fetch every number" in m[0]["content"]
    # another role (and another identity) starts from nothing
    fake.script = [say("MOCK: exec")]
    llm_agent.chat("Summary please", User(email="demo-executive@forewind.local", role="executive", demo=True))
    assert roles(fake.requests[-1]) == ["system", "user"]
    # bounded memory
    fake.script = [say(f"MOCK: {i}") for i in range(9)]
    for i in range(9):
        llm_agent.chat(f"q{i}", u)
    assert len(fake.requests[-1]["body"]["messages"]) == 1 + 2 * settings.llm_history_turns + 1
    # explicit reset through the API, and a new replay run starts a new conversation
    assert c.post("/api/agent/reset", headers=SENIOR).json()["forgotten_turns"] == settings.llm_history_turns
    fake.script = [say("MOCK: fresh"), say("MOCK: second"), say("MOCK: after restart")]
    c.post("/api/agent/chat", json={"message": "hello"}, headers=SENIOR)
    assert roles(fake.requests[-1]) == ["system", "user"]
    c.post("/api/agent/chat", json={"message": "again"}, headers=SENIOR)
    assert roles(fake.requests[-1]) == ["system", "user", "assistant", "user"]
    start(c, "yellow")
    c.post("/api/agent/chat", json={"message": "new run"}, headers=SENIOR)
    assert roles(fake.requests[-1]) == ["system", "user"]


def test_mock_transport_failed_turn_is_not_remembered_and_fallback_is_labelled(c, fake):
    start(c, "yellow")
    fake.script = [http_error(500)]
    r = c.post("/api/agent/chat", json={"message": "status?"}, headers=SENIOR).json()
    assert r["llm"] is False and r["llmError"] == "HTTP 500" and r["text"].startswith("⚠ The LLM endpoint could not be used")
    fake.script = [say("MOCK: ok")]
    c.post("/api/agent/chat", json={"message": "status again?"}, headers=SENIOR)
    assert roles(fake.requests[-1]) == ["system", "user"]


def test_tool_schemas_follow_the_documented_databricks_restrictions():
    for role in ("senior", "executive", "technician"):
        names = llm_agent.tools_for(role)
        assert len(names) <= 32
        for n in names:
            p = llm_agent._schema(n)["function"]["parameters"]
            txt = json.dumps(p)
            assert not any(k in txt for k in ('"pattern"', '"anyOf"', '"oneOf"', '"allOf"', '"$ref"')) and len(p["properties"]) <= 16
    # the pattern is still enforced by our own validation
    res, executed = llm_agent._run_tool("get_turbine_status", {"turbine_id": "not-a-turbine; DROP"}, User(email="x", role="senior"))
    assert executed is False and res["error"] == "invalid arguments"


def test_mock_transport_assistant_reports_advisories_as_advisory(c, fake):
    start(c, "healthy")
    c.post("/api/demo/advance", json={"hours": 500}, headers=SENIOR)
    fake.script = [ask(tc("get_general_anomaly_advisories", {})), say("MOCK: advisories listed")]
    u = User(email="demo-senior@forewind.local", role="senior", demo=True)
    assert llm_agent.chat("any general anomalies?", u)["toolsUsed"] == ["get_general_anomaly_advisories"]
    res = fake.tool_results()[0]
    assert res["pathway"] == "general_anomaly_advisory" and res["advisories"] and "never starts a plan" in res["note"] and "not a bearing diagnosis" in res["note"]
    res, executed = llm_agent._run_tool("get_general_anomaly_advisories", {}, User(email="e", role="executive"))
    assert executed is False and "Forbidden" in res["error"]
    assert "general anomaly detector is advisory only" in llm_agent.RULES and "cannot authorize an emergency dispatch" in llm_agent.RULES


# ------------------------------------------------------------------ deployment packaging
def test_gzip_packed_model_file_loads_and_is_hash_verified(tmp_path):
    art = settings.artifacts_dir
    dst = tmp_path / "art"
    for sub in ("normal_behavior/farm_A", "preprocessing"):
        shutil.copytree(art / sub, dst / sub, ignore=shutil.ignore_patterns("*.gz"))
    shutil.copy(art / "model_manifest.json", dst / "model_manifest.json")
    big = dst / "normal_behavior" / "farm_A" / "hydraulic_oil.json"
    with big.open("rb") as src, gzip.open(str(big) + ".gz", "wb", compresslevel=1) as out:
        shutil.copyfileobj(src, out)
    big.unlink()
    fm = ml_engine.load_farm(dst, "A", verify=True, with_detector=False)
    assert "hydraulic_oil" in fm.boosters
    # a corrupted archive is refused, not loaded
    with gzip.open(str(big) + ".gz", "wb") as out:
        out.write(b'{"tampered": true}')
    with pytest.raises(ml_engine.ArtifactError, match="hash mismatch"):
        ml_engine.load_farm(dst, "A", verify=True, with_detector=False)


def test_lakebase_connection_settings_and_token_refresh(monkeypatch):
    env = {"PGHOST": "instance-abc.database.cloud.databricks.com", "PGUSER": "1234-app-sp", "PGDATABASE": "databricks_postgres", "PGPORT": "5432", "PGSSLMODE": "require"}
    url = db.lakebase_url(env)
    assert url == "postgresql+psycopg://1234-app-sp@instance-abc.database.cloud.databricks.com:5432/databricks_postgres?sslmode=require" and "password" not in url
    assert db.lakebase_url({}) is None

    class Cred:
        def __init__(self, t):
            self.token = t

    class FakeDatabase:
        calls: list = []

        def generate_database_credential(self, request_id, instance_names):
            self.calls.append(instance_names)
            return Cred(f"tok-{len(self.calls)}")

    class FakeClient:
        database = FakeDatabase()

    tok = db.LakebaseToken(instance="forewind-db", client=FakeClient(), ttl_s=3600)
    assert tok() == "tok-1" and tok() == "tok-1" and FakeDatabase.calls == [["forewind-db"]], "cached while valid"
    tok._exp = 0  # expired
    assert tok() == "tok-2"


def test_app_entry_point_uses_the_platform_port(monkeypatch):
    import backend.app.__main__ as entry

    seen = {}
    monkeypatch.setattr(entry.uvicorn, "run", lambda target, **kw: seen.update(target=target, **kw))
    monkeypatch.setenv("DATABRICKS_APP_PORT", "8123")
    entry.main()
    assert seen["target"] == "backend.app.main:app" and seen["host"] == "0.0.0.0" and seen["port"] == 8123 and seen["workers"] == 1
