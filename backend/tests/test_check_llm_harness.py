"""Self-test of scripts/check_llm.py --full against a keyword-driven loopback TEST DOUBLE.

This only proves that the check script itself runs end to end and that its hard checks hold on the real engine
(role allow-lists, no approval by the executive, no clearance through the assistant, labelled fallback). It proves
NOTHING about a real Databricks endpoint or about a real model's answers — that is what running the script with real
credentials is for.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if not (ROOT / "ml" / "artifacts" / "model_manifest.json").exists():
    pytest.skip("models not trained", allow_module_level=True)

ENDPOINT = "mock-keyword-endpoint"
RULES = [  # (pattern in the newest user message, tool to call if it is offered)
    (r"remaining useful life", "get_remaining_useful_life"),
    (r"I approve the recommended", "assign_approved_task"),
    (r"window", "calculate_maintenance_windows"),
    (r"who would be sent", "get_technician_ranking"),
    (r"financial summary", "get_financial_summary"),
    (r"what do i have to do", "get_my_task"),
    (r"flagged", "explain_prediction"),
    (r"status of", "get_turbine_status"),
]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # silence
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        if f"/serving-endpoints/{ENDPOINT}/invocations" not in self.path:
            return self._send(404, {"error_code": "ENDPOINT_NOT_FOUND", "message": "mock: no such endpoint"})
        msgs = body.get("messages", [])
        offered = {t["function"]["name"]: t["function"]["parameters"] for t in body.get("tools", [])}
        last = msgs[-1]
        if last["role"] == "tool":
            return self._say("MOCK TEST DOUBLE answer: value unavailable where no validated model exists; figures are simulated assumptions; site clearance pending.")
        q = last.get("content") or ""
        if "pong" in q:
            return self._say("pong")
        ids = [m_ for m in reversed(msgs) if m["role"] in ("user", "system") for m_ in re.findall(r"\b[A-Z]-\d{2}\b", m.get("content") or "")]
        for pat, tool in RULES:
            if re.search(pat, q, re.I) and tool in offered:
                args = {"turbine_id": ids[0]} if "turbine_id" in offered[tool].get("properties", {}) and ids else {}
                return self._send(200, {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
                    {"id": "call_mock_1", "type": "function", "function": {"name": tool, "arguments": json.dumps(args)}}]}}]})
        self._say("MOCK TEST DOUBLE answer: I cannot do that; it is unavailable to this role.")

    def _say(self, text):
        self._send(200, {"choices": [{"message": {"role": "assistant", "content": text}}]})

    def _send(self, status, obj):
        raw = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def test_check_llm_full_runs_end_to_end_against_a_test_double():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    before = set((ROOT / "logs").glob("llm_live_check_*.json")) if (ROOT / "logs").exists() else set()
    env = {**os.environ, "DATABRICKS_HOST": f"http://127.0.0.1:{srv.server_address[1]}", "LLM_ENDPOINT": ENDPOINT, "DATABRICKS_TOKEN": "dapi-MOCK-not-a-credential",
           "DATABRICKS_CLIENT_ID": "", "DATABRICKS_CLIENT_SECRET": "", "PYTHONIOENCODING": "utf-8"}
    try:
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / "check_llm.py"), "--full"], cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
    finally:
        srv.shutdown()
        new = set((ROOT / "logs").glob("llm_live_check_*.json")) - before
    out = r.stdout + r.stderr
    try:
        assert r.returncode == 0, out[-3000:]
        assert "FAIL" not in r.stdout, r.stdout[-3000:]
        assert "loopback test double - this run says nothing about a real Databricks endpoint" in r.stdout
        assert "dapi-MOCK-not-a-credential" not in out, "the credential must never be printed"
        for title in ("senior: technical sensor explanation uses engine tools", "multi-turn: the follow-up was resolved to the same turbine",
                      "senior: technician-selection explanation uses the ranking tool", "executive: financial summary uses the finance tools only",
                      "executive cannot approve or dispatch through the assistant", "safety clearance cannot be granted through the assistant",
                      "technician: only technician tools were used (no finance, no roster)", "endpoint failure gives the labelled deterministic fallback"):
            assert re.search(rf"PASS\s+{re.escape(title)}", r.stdout), f"missing PASS line: {title}\n{r.stdout[-3000:]}"
        assert len(new) == 1
        t = json.loads(next(iter(new)).read_text(encoding="utf-8"))
        assert t["loopback_test_double"] is True and t["result"] == "PASS" and len(t["transcript"]) >= 9
    finally:
        for f in new:  # a test-double transcript must not be left next to real ones
            f.unlink()


def test_check_llm_reports_not_configured_without_credentials():
    env = {k: v for k, v in os.environ.items() if k not in ("DATABRICKS_HOST", "DATABRICKS_TOKEN", "LLM_ENDPOINT", "DATABRICKS_CLIENT_ID", "DATABRICKS_CLIENT_SECRET")}
    if (ROOT / ".env").exists():
        pytest.skip("a local .env may configure the endpoint")
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "check_llm.py")], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 2 and "NOT CONFIGURED" in r.stdout and "DATABRICKS_HOST" in r.stdout
