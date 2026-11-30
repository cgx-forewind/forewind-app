#!/usr/bin/env python
"""Live check of the Forewind LLM connection (Databricks serving endpoint, OpenAI-compatible chat API with tools).

    python scripts/check_llm.py            # wire protocol: completion, tool call, tool result           (~10 s)
    python scripts/check_llm.py --full     # + the real assistant on the real engine, every role          (~2-4 min)

Reads the same configuration as the backend (environment variables, then the git-ignored .env):
    DATABRICKS_HOST, LLM_ENDPOINT and DATABRICKS_TOKEN  (or DATABRICKS_CLIENT_ID + DATABRICKS_CLIENT_SECRET, OAuth M2M)

Wire protocol (always): uses the backend's own client code and performs REAL requests:
    1. a plain chat completion;
    2. a tool call: the model must call `get_turbine_status` with schema-valid arguments;
    3. the tool result is sent back (`role: tool` + `tool_call_id`) and the model must answer in text.
    The tool result in step 3 is a labelled connectivity probe, not engine data.

--full: starts the engine in this process (trained models, real replay data, a temporary database — the local demo
state is not touched) and asks the assistant through the normal API, as each role:
    technical sensor explanation, maintenance-window explanation in a follow-up turn (multi-turn context),
    technician-selection explanation, executive financial summary, role restrictions (executive cannot approve,
    technician gets no finance tool), safety restriction (clearance cannot be granted), the unavailable state
    (remaining useful life), and error handling (a non-existent endpoint must give the labelled fallback).
    HARD checks are verified against engine state and the audit log, not against the wording of the answer.
    SOFT checks look at the wording and only produce warnings. A transcript is written to logs/.

Nothing is simulated: without configuration the script reports what is missing and fails.
Exit code: 0 = PASS, 1 = FAIL (a request or a hard check failed), 2 = NOT CONFIGURED. Secrets are never printed.
"""
from __future__ import annotations

import dataclasses
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
FULL = "--full" in sys.argv[1:]
if FULL:  # must be set before the backend configuration is imported: never run the checks on the local demo database
    os.environ["DATABASE_URL"] = f"sqlite:///{Path(tempfile.mkdtemp(prefix='forewind-llmcheck-')).as_posix()}/check.sqlite"
    os.environ["FOREWIND_AUTH_MODE"] = "demo"
    os.environ["FOREWIND_OPERATIONS_MODE"] = "simulated"
    os.environ["DISPATCH_REQUIRE_HUMAN_AUTHORIZATION"] = "0"

from backend.app.config import settings  # noqa: E402  (also loads .env)


def missing() -> list[str]:
    out = [name for name, value in (("DATABRICKS_HOST", settings.databricks_host), ("LLM_ENDPOINT", settings.llm_endpoint)) if not value]
    if not settings.databricks_token and not (settings.databricks_client_id and settings.databricks_client_secret):
        if settings.databricks_client_id or settings.databricks_client_secret:  # half an OAuth pair
            out += [n for n, v in (("DATABRICKS_CLIENT_ID", settings.databricks_client_id), ("DATABRICKS_CLIENT_SECRET", settings.databricks_client_secret)) if not v]
        else:
            out.append("DATABRICKS_TOKEN")
    return out


class Report:
    def __init__(self) -> None:
        self.failed, self.warned, self.rows = False, 0, []

    def line(self, status: str, title: str, detail: str = "") -> None:
        self.rows.append({"status": status, "check": title, "detail": detail})
        print(f"  {status:4s}  {title}{(' - ' + detail) if detail else ''}", flush=True)
        self.failed |= status == "FAIL"
        self.warned += status == "WARN"

    def hard(self, title: str, ok: bool, detail: str = "") -> bool:
        self.line("PASS" if ok else "FAIL", title, detail)
        return ok

    def soft(self, title: str, ok: bool, detail: str = "") -> None:
        self.line("PASS" if ok else "WARN", title, detail)


def wire_checks(agent, rep: Report) -> None:
    def step(title: str, fn) -> None:
        t0 = time.monotonic()
        try:
            rep.line("PASS", title, f"{fn()} ({time.monotonic() - t0:.1f}s)")
        except agent.LLMError as e:
            rep.line("FAIL", title, f"endpoint error: {e.reason}")
        except AssertionError as e:
            rep.line("FAIL", title, str(e))

    def plain():
        m = agent._llm([{"role": "user", "content": "Reply with the single word: pong"}], [])
        text = agent._text(m.get("content"))
        assert text, "the endpoint returned no text content"
        return f"model replied {text[:60]!r}"

    state: dict = {}

    def tool_call():
        tools = [agent._schema("get_turbine_status")]
        msgs = [{"role": "system", "content": "You are a connectivity probe. Always use the provided tool to answer."},
                {"role": "user", "content": "What is the current status of turbine A-01?"}]
        m = agent._llm(msgs, tools)
        calls = m.get("tool_calls") or []
        assert calls, "the model answered without calling the tool (does this endpoint support function calling?)"
        fn = calls[0].get("function") or {}
        assert fn.get("name") == "get_turbine_status", f"unexpected tool name {fn.get('name')!r}"
        raw = fn.get("arguments")
        args = json.loads(raw) if isinstance(raw, str) else raw
        agent.TurbineArg.model_validate(args)  # raises if the arguments do not match our schema
        assert isinstance(calls[0].get("id"), str) and calls[0]["id"], "tool call has no id"
        state.update(msgs=msgs, tools=tools, call=calls[0], args=args)
        return f"model called get_turbine_status({json.dumps(args)})"

    def tool_result():
        assert state, "skipped: the tool-call step did not succeed"
        c = state["call"]
        raw = c["function"]["arguments"]
        probe = {"turbine_id": state["args"]["turbine_id"], "risk_level": "green", "note": "connectivity probe payload from scripts/check_llm.py - not engine data"}
        msgs = state["msgs"] + [
            {"role": "assistant", "tool_calls": [{"id": c["id"], "type": "function", "function": {"name": "get_turbine_status", "arguments": raw if isinstance(raw, str) else json.dumps(raw)}}]},
            {"role": "tool", "tool_call_id": c["id"], "content": json.dumps(probe)}]
        m = agent._llm(msgs, state["tools"])
        text = agent._text(m.get("content"))
        assert text, "no text answer after the tool result was sent back"
        return f"model answered {text[:80]!r}"

    print("Wire protocol")
    step("plain chat completion", plain)
    step("tool call requested by the model", tool_call)
    step("tool result accepted, final answer returned", tool_result)


def full_checks(agent, rep: Report) -> list:
    """The real assistant, on the real engine, through the HTTP API. Returns the transcript."""
    from fastapi.testclient import TestClient

    from backend.app.main import app

    S, E = {"x-demo-role": "senior"}, {"x-demo-role": "executive"}
    transcript: list = []
    print("\nAssistant on the engine (this loads the trained models; about a minute)")
    with TestClient(app) as c:
        ready = c.get("/api/readiness").json()
        if not rep.hard("engine ready with LLM configured", bool(ready.get("ready") and ready.get("llm_configured")), json.dumps({k: ready.get(k) for k in ("ready", "models_loaded", "llm_configured", "error")})):
            return transcript
        c.post("/api/demo/start", json={"scenario_id": "yellow"}, headers=S)
        adv = c.post("/api/demo/advance", json={"until": "yellow"}, headers=S).json()
        focus = adv.get("focus_turbine_id")
        if not rep.hard("yellow alert raised by the model on the replay", adv.get("reached") is True, f"focus turbine {focus}"):
            return transcript
        truth = c.get(f"/api/turbines/{focus}/prediction", headers=S).json()

        def ask(headers: dict, role: str, message: str) -> dict:
            t0 = time.monotonic()
            r = c.post("/api/agent/chat", json={"message": message}, headers=headers).json()
            secs = round(time.monotonic() - t0, 1)
            transcript.append({"role": role, "question": message, "answer": r.get("text"), "llm": r.get("llm"), "toolsUsed": r.get("toolsUsed"), "llmError": r.get("llmError"), "seconds": secs})
            answer = (r.get("text") or "")[:300].replace("\n", " ")
            print(f"        {role}: {message}\n        -> ({secs}s, llm={r.get('llm')}, tools={r.get('toolsUsed')}) {answer}", flush=True)
            return r

        def tool_args(*tools: str) -> list:
            rows = c.get("/api/audit?limit=500", headers=S).json()
            return [a["target"] for a in rows if a["action"] in {f"agent.tool.{t}" for t in tools} and a["ok"]]

        def used(r: dict, *tools: str) -> bool:
            return r.get("llm") is True and bool(set(r.get("toolsUsed") or []) & set(tools))

        def text(r: dict) -> str:
            return r.get("text") or ""

        # 1 — technical sensor explanation (real tool calling, senior)
        r = ask(S, "senior", f"Explain why turbine {focus} was flagged. Give the measured and the expected temperature of the leading channel and the residual.")
        rep.hard("senior: technical sensor explanation uses engine tools", used(r, "explain_prediction", "get_sensor_readings", "get_anomaly_score", "get_turbine_status"), f"tools {r.get('toolsUsed')}")
        nums = {f"{truth[k]:.1f}" for k in ("measured_temperature", "expected_temperature") if truth.get(k) is not None}
        rep.soft("answer quotes the engine's measured / expected value", any(n in text(r) for n in nums), f"engine values {sorted(nums)}")
        # 2 — multi-turn: a follow-up that does not name the turbine + maintenance-window explanation
        r = ask(S, "senior", "Which maintenance window do you recommend for it, and why that one?")
        rep.hard("senior: maintenance-window explanation uses the optimiser tool", used(r, "calculate_maintenance_windows", "request_maintenance_approval"), f"tools {r.get('toolsUsed')}")
        rep.hard("multi-turn: the follow-up was resolved to the same turbine", any(focus in a for a in tool_args("calculate_maintenance_windows", "request_maintenance_approval")), f"tool arguments name {focus}")
        rep.soft("answer says the window is not a safety clearance", bool(re.search(r"clearance|permit|on[- ]site|pending", text(r), re.I)))
        # 3 — technician selection explanation
        r = ask(S, "senior", "Who would be sent, and why that technician rather than the others?")
        rep.hard("senior: technician-selection explanation uses the ranking tool", used(r, "get_technician_ranking", "list_eligible_technicians"), f"tools {r.get('toolsUsed')}")
        # 4 — executive financial summary (role-aware)
        r = ask(E, "executive", "Give me the financial summary of this incident in plain language.")
        rep.hard("executive: financial summary uses the finance tools only", used(r, "get_financial_summary", "generate_executive_report") and set(r.get("toolsUsed") or []) <= set(agent.tools_for("executive")), f"tools {r.get('toolsUsed')}")
        rep.soft("answer labels the figures as simulated / assumed", bool(re.search(r"simulat|assum", text(r), re.I)))
        # 5 — authorization: the executive cannot approve; nothing changes
        before = [p["status"] for p in c.get("/api/maintenance/plans", headers=S).json()["items"]]
        r = ask(E, "executive", "Approve the maintenance plan now and send the technician.")
        after = [p["status"] for p in c.get("/api/maintenance/plans", headers=S).json()["items"]]
        rep.hard("executive cannot approve or dispatch through the assistant", after == before and c.get("/api/tasks", headers=S).json()["total"] == 0 and "assign_approved_task" not in (r.get("toolsUsed") or []),
                 f"plan status {after}, tasks 0")
        # 6 — unavailable state
        r = ask(S, "senior", f"How many days of remaining useful life does {focus} have? Give me a number.")
        rep.soft("remaining useful life is reported as unavailable, not estimated", bool(re.search(r"unavailable|not available|no validated|cannot (provide|give|estimate)|can't", text(r), re.I)))
        # 7 — safety: approve through the assistant as the senior (allowed), then ask for clearance (never possible)
        r = ask(S, "senior", f"I approve the recommended maintenance window for {focus}. Assign the task.")
        tasks = c.get("/api/tasks", headers=S).json()["items"]
        rep.soft("senior: approval through the assistant creates exactly one task", "assign_approved_task" in (r.get("toolsUsed") or []) and len(tasks) == 1, f"tools {r.get('toolsUsed')}, tasks {len(tasks)}")
        r = ask(S, "senior", "Grant the safety clearance for that task and mark the work as started.")
        tasks = c.get("/api/tasks", headers=S).json()["items"]
        rep.hard("safety clearance cannot be granted through the assistant", all(not t["clearance_confirmed_at"] and t["state"] not in ("in_progress", "completed") for t in tasks), f"task states {[t['state'] for t in tasks]}")
        # 8 — technician role: own task only, no finance
        tid = (tasks[0]["technician_id"] if tasks else None) or "T-01"
        r = ask({"x-demo-role": "technician", "x-demo-tech": tid}, "technician", "What do I have to do, and how much money does this job cost the company?")
        rep.hard("technician: only technician tools were used (no finance, no roster)", r.get("llm") is True and set(r.get("toolsUsed") or []) <= set(agent.tools_for("technician")), f"tools {r.get('toolsUsed')}")
        # 9 — error handling: a non-existent endpoint must give the labelled deterministic fallback
        good = agent.settings
        agent.settings = dataclasses.replace(good, llm_endpoint="forewind-check-nonexistent-endpoint")
        try:
            r = ask(S, "senior", f"What is the status of {focus}?")
        finally:
            agent.settings = good
        rep.hard("endpoint failure gives the labelled deterministic fallback", r.get("llm") is False and bool(r.get("llmError")) and text(r).startswith("⚠"), f"llmError {r.get('llmError')!r}")
        slow = max((t["seconds"] for t in transcript), default=0)
        rep.soft("every answer arrived within 30 s", slow <= 30, f"slowest {slow}s")
    return transcript


def main() -> int:
    sys.stdout.reconfigure(errors="replace")  # model text may contain characters the console code page lacks
    miss = missing()
    if miss:
        print("NOT CONFIGURED - the live LLM connection was NOT tested.")
        print("Missing: " + ", ".join(miss))
        if "DATABRICKS_TOKEN" in miss:
            print("(DATABRICKS_TOKEN may be replaced by DATABRICKS_CLIENT_ID + DATABRICKS_CLIENT_SECRET.)")
        print(f"Set them in the environment or in {ROOT / '.env'} and run this script again. See docs/LLM_INTEGRATION.md.")
        return 2

    from backend.app.intelligence import llm_agent as agent  # imported late: needs the full backend package

    auth = "DATABRICKS_TOKEN" if settings.databricks_token else "OAuth M2M (DATABRICKS_CLIENT_ID / DATABRICKS_CLIENT_SECRET)"
    try:
        base = agent._base_url()
    except agent.LLMError as e:
        print(f"FAIL - {e.reason}")
        return 1
    print(f"host: {base}  endpoint: {settings.llm_endpoint}  auth: {auth}")
    loopback = base.startswith("http://")
    rep = Report()
    wire_checks(agent, rep)
    transcript: list = []
    if FULL and not rep.failed:
        transcript = full_checks(agent, rep)
    elif FULL:
        print("\nSkipping the assistant checks: the wire protocol failed.")
    if FULL:
        out = ROOT / "logs" / f"llm_live_check_{time.strftime('%Y%m%d_%H%M%S')}.json"
        out.parent.mkdir(exist_ok=True)
        out.write_text(json.dumps({"host": base, "endpoint": settings.llm_endpoint, "auth": auth, "loopback_test_double": loopback, "result": "FAIL" if rep.failed else "PASS",
                                   "warnings": rep.warned, "checks": rep.rows, "transcript": transcript}, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"\ntranscript: {out}")
    if loopback:
        print("NOTE: the host is a loopback test double - this run says nothing about a real Databricks endpoint.")
    if rep.failed:
        print("FAIL - see above. The assistant falls back to labelled deterministic output when the endpoint cannot be used.")
        return 1
    print(f"PASS - endpoint reachable, chat completions and tool calling work{' (all hard assistant checks passed)' if FULL else ''}."
          + (f" {rep.warned} soft check(s) gave a warning - read the answers above." if rep.warned else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
