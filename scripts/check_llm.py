#!/usr/bin/env python
"""Live check of the RotorIQ LLM connection (Databricks serving endpoint, OpenAI-compatible chat API with tools).

    python scripts/check_llm.py

Reads the same configuration as the backend (environment variables, then the git-ignored .env):
    DATABRICKS_HOST, LLM_ENDPOINT and DATABRICKS_TOKEN  (or DATABRICKS_CLIENT_ID + DATABRICKS_CLIENT_SECRET, OAuth M2M)

It uses the backend's own client code (backend/app/intelligence/llm_agent.py) and performs REAL requests:
    1. a plain chat completion;
    2. a tool call: the model must call `get_turbine_status` with schema-valid arguments;
    3. the tool result is sent back (`role: tool` + `tool_call_id`) and the model must answer in text.
The tool result in step 3 is a labelled connectivity probe, not engine data — this script checks the wire protocol,
it does not load the models. Nothing is simulated: without configuration it reports what is missing and fails.

Exit code: 0 = PASS, 1 = FAIL (a request failed), 2 = NOT CONFIGURED. Secrets are never printed.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app.config import settings  # noqa: E402  (also loads .env)


def missing() -> list[str]:
    out = [name for name, value in (("DATABRICKS_HOST", settings.databricks_host), ("LLM_ENDPOINT", settings.llm_endpoint)) if not value]
    if not settings.databricks_token and not (settings.databricks_client_id and settings.databricks_client_secret):
        if settings.databricks_client_id or settings.databricks_client_secret:  # half an OAuth pair
            out += [n for n, v in (("DATABRICKS_CLIENT_ID", settings.databricks_client_id), ("DATABRICKS_CLIENT_SECRET", settings.databricks_client_secret)) if not v]
        else:
            out.append("DATABRICKS_TOKEN")
    return out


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
        print(f"host: {agent._base_url()}  endpoint: {settings.llm_endpoint}  auth: {auth}")
    except agent.LLMError as e:
        print(f"FAIL - {e.reason}")
        return 1
    failed = False

    def step(title: str, fn) -> object:
        nonlocal failed
        t0 = time.monotonic()
        try:
            detail = fn()
            print(f"  PASS  {title} ({time.monotonic() - t0:.1f}s) - {detail}")
            return detail
        except agent.LLMError as e:
            print(f"  FAIL  {title} - endpoint error: {e.reason}")
        except AssertionError as e:
            print(f"  FAIL  {title} - {e}")
        failed = True
        return None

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
            {"role": "assistant", "content": None, "tool_calls": [{"id": c["id"], "type": "function", "function": {"name": "get_turbine_status", "arguments": raw if isinstance(raw, str) else json.dumps(raw)}}]},
            {"role": "tool", "tool_call_id": c["id"], "content": json.dumps(probe)}]
        m = agent._llm(msgs, state["tools"])
        text = agent._text(m.get("content"))
        assert text, "no text answer after the tool result was sent back"
        return f"model answered {text[:80]!r}"

    step("plain chat completion", plain)
    step("tool call requested by the model", tool_call)
    step("tool result accepted, final answer returned", tool_result)
    print("FAIL - see above. The assistant will fall back to labelled deterministic output." if failed else "PASS - live endpoint reachable, chat completions and tool calling work.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
