#!/usr/bin/env python
"""Reproducibility check and scripted run of the three final demo scenarios, through the public API of a RUNNING
engine (python scripts/forewind.py start-all, then in a second terminal: python scripts/forewind.py demo-check).

    healthy : CARE Farm B event 74 (normal operation)
    yellow  : CARE Farm B event 53 "Rotor Bearing 2 - Damage"          -> planned maintenance, completed
    red     : CARE Farm A event 40 "Generator bearing failure"         -> emergency call-out, completed

Every scenario is run TWICE. The model-side facts (source row of each alert, risk index, leading channel, measured and
expected value, lead time to the end of the labelled event, advisory rows) must be identical in both runs; the
simulated operational outcome (who is assigned, which states are reached) is compared as well.

Each printed line is tagged:  [REAL] historical measurement   [MODEL] output of the trained models
                              [RULE] deterministic engine logic   [SIM] simulated operations   [AI] assistant

Options: --once (single pass, no comparison)   --quiet (summary only)
Exit code 0 = all steps passed and both runs agree; 1 otherwise. The demo is reset to the healthy replay at the end.
"""
from __future__ import annotations

import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

PORT = os.environ.get("FOREWIND_PORT", "8787")
BASE = f"http://127.0.0.1:{PORT}"
QUIET = "--quiet" in sys.argv
problems: list[str] = []


_conn: http.client.HTTPConnection | None = None


def call(path: str, method: str = "GET", body: dict | None = None, role: str = "senior", tech: str | None = None):
    """One request over a persistent (keep-alive) connection, like a browser. A `Connection: close` request for a
    response larger than the socket buffer was reset mid-read about one time in ten on Windows (the server had
    answered 200); keep-alive never was. A dropped read is repeated; a write is never repeated."""
    global _conn
    headers = {"content-type": "application/json", "x-demo-role": role, **({"x-demo-tech": tech} if tech else {})}
    data = None if body is None else json.dumps(body).encode()
    for attempt in range(4):
        try:
            if _conn is None:
                u = urllib.parse.urlsplit(BASE)
                _conn = http.client.HTTPConnection(u.hostname, u.port, timeout=180)
            _conn.request(method, path, body=data, headers=headers)
            r = _conn.getresponse()
            raw = r.read()
            break
        except (ConnectionError, http.client.HTTPException, TimeoutError):
            if _conn is not None:
                _conn.close()
            _conn = None
            if method != "GET" or attempt == 3:
                raise
            time.sleep(1.0)
    try:
        return r.status, (json.loads(raw) if raw else None)
    except ValueError:
        return r.status, {"error": raw.decode(errors="replace")[:200]}


def get(path: str, **kw):
    return call(path, **kw)[1]


def say(tag: str, text: str) -> None:
    if not QUIET:
        print(f"    [{tag:5s}] {text}", flush=True)


def need(cond: bool, what: str) -> bool:
    if not cond:
        problems.append(what)
        print(f"    [FAIL ] {what}", flush=True)
    return bool(cond)


def sim(action: str) -> tuple[int, dict]:
    return call("/api/demo/advance", "POST", {"simulate": action})


def hours_between(a: str, b: str) -> float:
    return round((datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds() / 3600, 1)


def model_facts(focus: str, labelled_end: str | None) -> dict:
    alerts = sorted(get("/api/alerts?limit=200")["items"], key=lambda a: (a["source_timestamp"], a["turbine_id"], a["level"]))
    adv = sorted(get("/api/advisories?limit=200")["items"], key=lambda a: (a["source_timestamp"], a["turbine_id"], a["tier"]))
    return {"alerts": [{"turbine": a["turbine_id"], "level": a["level"], "source_ts": a["source_timestamp"], "risk_index": a["risk_index"], "channel": a["detail"].get("channel"),
                        "measured": a["detail"].get("measured"), "expected": a["detail"].get("expected"), "model": a["detail"].get("model_version"),
                        "lead_h_before_labelled_event_end": hours_between(a["source_timestamp"], labelled_end) if (labelled_end and a["turbine_id"] == focus) else None} for a in alerts],
            "advisories": [{"turbine": a["turbine_id"], "tier": a["tier"], "source_ts": a["source_timestamp"]} for a in adv]}


def explain(turbine: str) -> None:
    r = get("/api/agent/chat", method="POST", body={"message": f"Explain why turbine {turbine} was flagged."})
    src = "language model (Databricks endpoint)" if r.get("llm") else "deterministic engine output — LLM not configured, no language model wrote this"
    say("AI", f"explanation source: {src}; tools used: {r.get('toolsUsed')}")


def scenario_meta(sid: str) -> dict:
    return next(s for s in get("/api/demo/scenarios")["scenarios"] if s["id"] == sid)


def healthy() -> dict:
    print("  Healthy operation — CARE Farm B event 74")
    code, st = call("/api/demo/start", "POST", {"scenario_id": "healthy"})
    need(code == 200, f"start healthy: HTTP {code}")
    focus = st["focus_turbine_id"]
    call("/api/demo/advance", "POST", {"hours": 240})
    p = get(f"/api/turbines/{focus}/prediction")
    say("REAL", f"{focus}: {p['channel_label']} measured {p['measured_temperature']:.1f} {p['channel_unit']} at source time {p['source_timestamp']}")
    say("MODEL", f"expected {p['expected_temperature']:.1f} {p['channel_unit']}, risk index {p['risk_index']:.2f}, level {p['risk_level']} (model {p['model_version']})")
    need(p["risk_level"] == "green", "healthy focus turbine must stay green")
    f = model_facts(focus, None)
    need(not [a for a in f["alerts"] if a["turbine"] == focus], "no bearing alert on the healthy focus turbine")
    say("MODEL", f"bearing-detector alerts in this window: {len(f['alerts'])}; general-detector advisories (advisory only): {len(f['advisories'])}")
    snap = get("/api/engine/snapshot")
    need(snap["assignment"] is None and snap["call"] is None, "no dispatch in the healthy scenario")
    return {"model": {**f, "focus_risk_index": p["risk_index"], "focus_level": p["risk_level"]}, "operations": {"tasks": get("/api/tasks")["total"]}}


def yellow() -> dict:
    print("  Yellow — CARE Farm B event 53 'Rotor Bearing 2 - Damage'")
    meta = scenario_meta("yellow")
    code, st = call("/api/demo/start", "POST", {"scenario_id": "yellow"})
    need(code == 200, f"start yellow: HTTP {code}")
    focus = st["focus_turbine_id"]
    code, adv = call("/api/demo/advance", "POST", {"until": "yellow"})
    if not need(adv.get("reached") is True, "the model must raise yellow on event 53"):
        return {}
    p = get(f"/api/turbines/{focus}/prediction")
    f = model_facts(focus, meta["labelled_event"][1])
    a = next(x for x in f["alerts"] if x["turbine"] == focus and x["level"] == "yellow")
    say("REAL", f"{focus}: {p['channel_label']} measured {a['measured']:.1f} {p['channel_unit']} (source row {a['source_ts']})")
    say("MODEL", f"expected {a['expected']:.1f} -> residual {a['measured'] - a['expected']:+.1f}; persistent evidence {p['anomaly_score_persistent_12h']:.2f} >= yellow threshold {p['thresholds']['yellow']:.2f}")
    say("MODEL", f"risk index {a['risk_index']:.2f} -> YELLOW, {a['lead_h_before_labelled_event_end']:.0f} h before the end of the labelled event (not a failure-time prediction)")
    snap = get("/api/engine/snapshot")
    el = [w for w in snap["windows"] if w["eligible"]]
    best = next((w for w in snap["windows"] if w["cheapestEligible"]), None)
    if need(best is not None, "an eligible maintenance window must exist"):
        say("RULE", f"optimiser: {len(snap['windows'])} windows, {len(el)} eligible; recommended lost revenue EUR {best['lostRevenue']:.0f} (wind: {best['forecastSource']}, prices: {best['priceSource']} — simulated policy and prices)")
    need(snap["approval"] == "pending" and snap["assignment"] is None, "nothing is dispatched before the senior approves")
    explain(focus)
    ops = {}
    for step in ("approve", "tech_accept", "tech_travel", "tech_arrive"):
        code, r = sim(step)
        need(code == 200, f"yellow step {step}: HTTP {code} {r.get('error', '')}")
    snap = get("/api/engine/snapshot")
    if snap["assignment"]:
        ops["technician"] = snap["assignment"]["techId"]
        say("SIM", f"senior approval (played by demo control) -> task offered to {ops['technician']} -> accepted -> travelling -> arrived")
    code, r = sim("tech_start")
    need(code == 409, "work must NOT start before the on-site safety checklist is confirmed")
    say("RULE", "start of work refused before safety clearance (HTTP 409) — clearance is confirmed on site only")
    for step in ("tech_clear", "tech_start", "tech_complete"):
        code, r = sim(step)
        need(code == 200, f"yellow step {step}: HTTP {code} {r.get('error', '')}")
    snap = get("/api/engine/snapshot", role="executive")
    need(snap["scenario"]["phase"] == "completed", "yellow workflow must reach 'completed'")
    fin = snap["finance"]["realized"]
    say("SIM", f"checklist confirmed by the simulated technician -> work -> completed; executive view: planned jobs {fin['plannedJobs']}, spend EUR {fin['spend']:,.0f}, avoided EUR {fin['avoided']:,.0f} (simulated cost assumptions)")
    ops.update(phase=snap["scenario"]["phase"], planned_jobs=fin["plannedJobs"], windows=len(get("/api/engine/snapshot")["windows"]))
    return {"model": f, "operations": ops}


def red() -> dict:
    print("  Red — CARE Farm A event 40 'Generator bearing failure'")
    meta = scenario_meta("red")
    code, st = call("/api/demo/start", "POST", {"scenario_id": "red"})
    need(code == 200, f"start red: HTTP {code}")
    focus = st["focus_turbine_id"]
    code, adv = call("/api/demo/advance", "POST", {"until": "red"})
    if not need(adv.get("reached") is True, "the model must raise red on event 40"):
        return {}
    p = get(f"/api/turbines/{focus}/prediction")
    f = model_facts(focus, meta["labelled_event"][1])
    y = next(x for x in f["alerts"] if x["turbine"] == focus and x["level"] == "yellow")
    r_ = next(x for x in f["alerts"] if x["turbine"] == focus and x["level"] == "red")
    say("REAL", f"{focus}: {p['channel_label']} measured {r_['measured']:.1f} {p['channel_unit']} (source row {r_['source_ts']})")
    say("MODEL", f"first yellow at {y['source_ts']} ({y['lead_h_before_labelled_event_end']:.0f} h before the end of the labelled event)")
    say("MODEL", f"expected {r_['expected']:.1f}; 24 h bearing evidence {p['bearing_evidence_persistent_24h']:.2f} >= red threshold {p['thresholds']['red']:.2f} -> RED "
                 f"({r_['lead_h_before_labelled_event_end']:.0f} h before the end of the labelled event)")
    gate = p["automatic_dispatch"]
    say("RULE", f"dispatch gate: reliable bearing channel = {gate['leading_channel_reliable'] and gate['leading_channel_is_bearing']}, current reading present, human authorization required = {gate['human_authorization_required']}")
    g = [a for a in f["advisories"] if a["turbine"] == focus]
    say("MODEL", f"general detector (advisory only) on {focus}: {[a['tier'] + ' @ ' + a['source_ts'] for a in g]}")
    snap = get("/api/engine/snapshot")
    ops = {}
    if (snap.get("dispatchAuthorization") or {}).get("status") == "pending":
        need(snap["call"] is None, "no call before the human authorization")
        code, r = sim("authorize_dispatch")
        need(code == 200, f"authorize_dispatch: HTTP {code}")
        say("SIM", "emergency dispatch authorized by the senior (played by demo control)")
        ops["authorization"] = "human"
        snap = get("/api/engine/snapshot")
    if not need(snap["call"] is not None and snap["call"]["status"] == "ringing", "a simulated emergency call must be ringing"):
        return {"model": f, "operations": ops}
    explain(focus)
    for step in ("call_decline", "call_accept"):
        code, r = sim(step)
        need(code == 200, f"red step {step}: HTTP {code} {r.get('error', '')}")
    snap = get("/api/engine/snapshot")
    ops["attempts"] = [(a["techId"], a["outcome"]) for a in snap["call"]["attempts"]]
    say("SIM", f"simulated calls (no telephony): {ops['attempts']}")
    for step in ("tech_travel", "tech_arrive"):
        code, r = sim(step)
        need(code == 200, f"red step {step}: HTTP {code} {r.get('error', '')}")
    code, r = sim("tech_start")
    need(code == 409, "emergency work must NOT start before the on-site safety checklist is confirmed")
    say("RULE", "emergency does not bypass safety: start refused before clearance (HTTP 409)")
    for step in ("tech_clear", "tech_start", "tech_complete"):
        code, r = sim(step)
        need(code == 200, f"red step {step}: HTTP {code} {r.get('error', '')}")
    snap = get("/api/engine/snapshot", role="executive")
    need(snap["scenario"]["phase"] == "completed", "red workflow must reach 'completed'")
    fin = snap["finance"]["realized"]
    say("SIM", f"completed; executive view: spend EUR {fin['spend']:,.0f}, avoided EUR {fin['avoided']:,.0f}, net EUR {fin['savings']:,.0f} (simulated cost assumptions)")
    r = get("/api/agent/chat", method="POST", body={"message": "Give me the financial summary."}, role="executive")
    say("AI", f"executive summary source: {'language model' if r.get('llm') else 'deterministic engine output (LLM not configured)'}; tools {r.get('toolsUsed')}")
    audit = get("/api/audit?limit=500")
    need(any(a["action"] == "dispatch.emergency_start" for a in audit) and any(a["action"] == "alert.raise" for a in audit), "alert and dispatch must be in the audit log")
    ops.update(phase=snap["scenario"]["phase"])
    return {"model": f, "operations": ops}


def one_pass(n: int) -> dict:
    print(f"\nRun {n}")
    return {"healthy": healthy(), "yellow": yellow(), "red": red()}


def main() -> int:
    sys.stdout.reconfigure(errors="replace")
    try:
        ms = get("/api/models/status")
    except Exception as e:  # noqa: BLE001
        print(f"The engine is not reachable on {BASE} ({type(e).__name__}). Start it first: python scripts/forewind.py start-all")
        return 1
    rd = get("/api/readiness")
    print(f"engine {BASE} · primary models {ms['version']} · general detector {rd['general_detector']['model_version']} (advisory) · "
          f"operations {rd['operations_mode']} · human dispatch authorization {rd['human_dispatch_authorization']} · LLM configured {rd['llm_configured']}")
    a = one_pass(1)
    if "--once" not in sys.argv:
        b = one_pass(2)
        print("\nReproducibility")
        for sid in ("healthy", "yellow", "red"):
            same_m = a[sid].get("model") == b[sid].get("model")
            same_o = a[sid].get("operations") == b[sid].get("operations")
            need(same_m, f"{sid}: model-side facts differ between the two runs")
            need(same_o, f"{sid}: simulated operational outcome differs between the two runs")
            print(f"  {sid:8s} model-side facts identical: {same_m} · simulated outcome identical: {same_o}")
    code, _ = call("/api/demo/reset", "POST")
    need(code == 200, "final reset")
    snap = get("/api/engine/snapshot")
    need(snap["scenario"]["phase"] == "idle" and snap["dataMode"]["scenarioId"] == "healthy", "after reset the app is back on the healthy replay")
    print("\nreset: back on the healthy replay, no alerts, roster restored")
    if problems:
        print(f"\nDEMO CHECK FAILED — {len(problems)} problem(s):\n  - " + "\n  - ".join(problems))
        return 1
    print("\nDEMO CHECK PASSED — three scenarios ran end to end" + ("" if "--once" in sys.argv else ", twice, with identical results") + ".")
    return 0


if __name__ == "__main__":
    sys.exit(main())
