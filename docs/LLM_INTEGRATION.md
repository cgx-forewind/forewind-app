# LLM integration (AI assistant)

> **Update, 30 November 2026 (evening).** This document describes the state before workspace access. Since then: the
> live Claude Sonnet 5.5 endpoint is connected and verified, Unity Catalog and MLflow are populated, and the app
> deployment is blocked only on a permission. Current state: [DATABRICKS_INTEGRATION_REPORT.md](DATABRICKS_INTEGRATION_REPORT.md)
> and [FINAL_HACKATHON_READINESS.md](FINAL_HACKATHON_READINESS.md).

**Status: implemented and verified against a MOCK transport only. The live Databricks endpoint has never been
called** — no Databricks credentials exist in the development environment. Until the steps in
[Closing the gap](#closing-the-gap) are done, the assistant answers with labelled deterministic engine output
(`llm: false`).

Phase 3 status (2026-11-30): still no credentials, so still no live call. What changed: multi-turn conversations,
a nineteenth tool, three wire-format corrections taken from the Databricks documentation, and a complete live check
(`python scripts/check_llm.py --full`) that is ready to run the moment credentials exist. The UI now states the
source under every answer ("Language model · tools: …" or "Deterministic engine output (no LLM)").

## Architecture

```
POST /api/engine/assistant  ─┐                         backend/app/intelligence/llm_agent.py
POST /api/agent/chat        ─┴─► chat(message, user) ──► not configured ─► _deterministic(): ONE tool chosen by keyword,
                                   │                                        output printed as rows, llm:false
                                   ▼ configured
                         system prompt (per role) + earlier user / assistant texts of this conversation
                         + user text + tool schemas of the caller's role only
                                   │
        ┌──────── loop, max 5 round trips, total time budget LLM_TOTAL_TIMEOUT_S ────────┐
        │  _llm(): POST {DATABRICKS_HOST}/serving-endpoints/{LLM_ENDPOINT}/invocations    │
        │          {messages, tools, tool_choice:"auto", max_tokens, temperature}         │
        │  choices[0].message.tool_calls? ── no ──► final text, llm:true                  │
        │          │ yes                                                                  │
        │  _tool_step(): every call → _run_tool(): known tool? role allowed? arguments    │
        │          valid (pydantic, extra fields forbidden)? turbine known? → engine      │
        │          service → JSON result → {"role":"tool","tool_call_id":…,"content":…}   │
        └─────────────────────────────────────────────────────────────────────────────────┘
        any endpoint failure (timeout, HTTP error, malformed body, bad config) ─► deterministic output, llm:false,
        text starts with "⚠ The LLM endpoint could not be used (<reason>)", `llmError` holds the reason
```

- **Only provider:** a Databricks Foundation Model / model-serving / AI Gateway chat endpoint (OpenAI-compatible,
  function calling). No other AI service is contacted.
- **The model never touches the database, the file system or a shell.** It can only name one of the tools below;
  the backend decides whether that call runs. Tool results are data (the system prompt says so) and are capped at
  12 000 characters (clipped results stay valid JSON and are marked `truncated`).
- **Authorisation is enforced twice:** only the caller's tools are offered to the model, and every call is checked
  again in `_run_tool` (a model that names a tool it was not offered gets `Forbidden`). The role comes from the
  server-side identity (`services/auth.py`), never from the request body or the prompt.
- **Refused, not executed:** unknown tools, tools outside the role, arguments that are not valid JSON / not an object
  / fail the schema / contain extra fields, unknown turbines, and tool calls beyond 6 per step. Each refusal is
  returned to the model as `{"error": …}` so the conversation stays well-formed, and is written to the audit log
  (`agent.tool.<name>`, `ok=false`).
- **Bounds:** 5 model round trips per turn, 6 executed tool calls per round trip, `LLM_TIMEOUT_S` (45 s) per request,
  `LLM_TOTAL_TIMEOUT_S` (90 s) per turn, one retry on HTTP 429/502/503/504.
- **Credentials:** `DATABRICKS_TOKEN`, or OAuth M2M (`DATABRICKS_CLIENT_ID` + `DATABRICKS_CLIENT_SECRET`, token from
  `{host}/oidc/v1/token`, cached). Sent only as the `Authorization` header, only over https (plain http is accepted
  for loopback test doubles), never logged, never returned, never placed in the prompt. Log lines contain the failure
  reason and, for HTTP errors, the first 300 characters of the endpoint's error body.
- **Multi-turn memory:** the last `LLM_HISTORY_TURNS` (default 6) exchanges — user text and final assistant text
  only — are kept in process memory per identity, role and replay run, and sent as context. Tool calls and tool
  results are not kept: the system prompt tells the model to fetch every number again. A failed turn is not
  remembered. A new replay run, `POST /api/agent/reset` or `reset: true` starts a new conversation. One role can
  never read another role's conversation. Memory is lost on restart.
- **Schema dialect:** `pattern` is removed from the tool schemas sent to the endpoint (documented as unsupported by
  Databricks function calling); the pattern is still enforced by our own validation before any tool runs. An
  assistant turn that carries tool calls is sent without a `content` key. `LLM_TEMPERATURE=` (empty) omits the
  sampling parameter for models that reject it.
- **Response contract (unchanged):** `{text, llm, toolsUsed[], refs?, report?}`; `/api/agent/chat` additionally
  returns `llmError` when it fell back. `toolsUsed` lists tools that actually ran (refused calls are not listed).

## Tools by role

| Category | Tool | Senior | Executive | Technician | Engine source |
|---|---|:-:|:-:|:-:|---|
| Predictions | `get_turbine_status` | ✓ | ✓ | own task's turbine | `fleet.prediction_contract` |
| Sensor readings | `get_sensor_readings` | ✓ | – | own task's turbine | `fleet.telemetry` |
| Predictions | `get_anomaly_score` | ✓ | – | – | `fleet.prediction_contract` |
| Predictions | `get_failure_prediction` | ✓ | ✓ | – | always "unavailable" (no validated model) |
| Predictions | `get_remaining_useful_life` | ✓ | ✓ | – | always "unavailable" (no validated model) |
| Risk explanation | `explain_prediction` | ✓ | – | own task's turbine | `fleet.explanation` (TreeSHAP + channel deviations) |
| Maintenance optimisation | `calculate_maintenance_windows` | ✓ | – | – | plan windows / `orchestrator.compute_windows` |
| Maintenance optimisation | `request_maintenance_approval` | ✓ | – | – | `orchestrator.recompute_plan` (cannot approve) |
| Technician selection | `list_eligible_technicians` | ✓ | – | – | `orchestrator.rank` |
| Technician selection | `get_technician_ranking` | ✓ | – | – | `orchestrator.rank` |
| Dispatch (write) | `assign_approved_task` | ✓ | – | – | `orchestrator.approve_plan` — same validated service as the UI button |
| Emergency | `initiate_emergency_workflow` | ✓ | – | – | reports state only; the assistant can never start it |
| Task status | `get_task_status` *(new)* | ✓ | ✓ (no technician identity / notes) | – | `Task` rows + `tasks.to_dict` |
| Task status | `get_my_task` | – | – | ✓ (own task only) | `Task` rows + safety checklist |
| Incident reports | `generate_incident_report` | ✓ | – | – | `reports.generate("inc")` |
| Financial summaries | `get_financial_summary` *(new)* | ✓ | ✓ | – | `finance.summary` (read-only) |
| Financial summaries | `generate_executive_report` | ✓ | ✓ | – | `reports.generate("executive")` + `finance.summary` |
| Activity | `get_agent_activity` | ✓ | ✓ | – | `EngineEvent` rows |
| Advisories | `get_general_anomaly_advisories` *(phase 3)* | ✓ | – | – | `Advisory` rows + `fleet.general_anomaly` (advisory only, read-only) |

Consequences worth knowing: a technician can reach no finance, roster, ranking, plan or other-technician data; an
executive cannot approve, dispatch, read raw sensors or see who is assigned; only the senior's own session can
approve a plan through the assistant, and the optimiser's eligibility rules still apply (an ineligible window is
rejected by `approve_plan`). Three tools write: `assign_approved_task` (plan/task), `request_maintenance_approval`
(may recompute the pending plan) and the two `generate_*_report` tools (store a report row).

## What is verified — by MOCK-TRANSPORT tests

`backend/tests/test_llm_agent.py` (38 tests), plus the assistant tests in `backend/tests/test_phase3.py` (multi-turn
memory, failed turn not remembered, schema restrictions, advisory tool) and `backend/tests/test_check_llm_harness.py`
(the `--full` check script run end to end against a keyword-driven loopback test double). The agent, tool layer and engine are real (trained artifacts, replay
data, real HTTP via httpx); **the endpoint is an in-process fake** (`FakeEndpoint`, `http.server` on 127.0.0.1) that
speaks the chat-completions wire format and replays scripted model turns.

- Request shape: URL, `Authorization: Bearer`, `messages`, `tools` (plain JSON-schema), `tool_choice`.
- Full loop: tool call → real engine output sent back as `role: tool` with the matching `tool_call_id` → final
  answer; multi-step and parallel tool calls; message ordering.
- Every category above, each compared with the engine service or REST API asked directly.
- Role allow-lists (exact sets), technician scope (own task / own turbine, unmapped technician matches nothing),
  executive cannot dispatch, senior can approve only through the validated service, duplicate dispatch impossible.
- Refusals: unknown tools, schema violations, extra fields, non-JSON arguments (never executed — in particular not
  the write tool), malformed tool calls, per-step cap, iteration bound, prompt-injected role claims.
- Failures → labelled fallback: HTTP 400/401/403/404/500, 429/503 with one retry, non-JSON / malformed bodies,
  request timeout, total time budget, connection refused, non-https host.
- No credentials → `llm: false` deterministic answer; half-configured counts as not configured.
- Secrets: token and client secret appear in no log line, response, audit row or prompt.
- OAuth M2M client-credentials flow against the fake `/oidc/v1/token` (request shape, caching, refresh after 401).

Run: `.venv\Scripts\python.exe -m pytest backend/tests/test_llm_agent.py -q`

## What is NOT verified

Nothing below has been exercised, because no live endpoint was available:

1. That a real Databricks endpoint accepts our request and tool schemas. `pattern` was removed and no schema uses
   `anyOf` / `$ref` or more than 16 keys (the documented restrictions); `additionalProperties`, `minimum` and
   `maxLength` are still sent and their acceptance is undocumented. Parallel tool calls are documented as
   unsupported; the client handles one or several calls per turn.
2. That the chosen model actually emits tool calls for these prompts, and how well it follows the hard rules.
3. The assistant turn that carries `tool_calls` is now sent without `content` (the documented form); not observed
   against a real endpoint.
4. The OAuth M2M token endpoint, scope `all-apis`, and whether Databricks Apps injects `DATABRICKS_HOST` with or
   without a scheme (both are handled, neither was observed).
5. Latency, rate limits and cost under real use; streaming is not implemented.
6. Answer quality. The mock model's "answers" are scripted strings — they say nothing about a real model.

Known gaps outside this module (not changed here): `api/routes.py::_tech_scope` and `GET /api/tasks` filter on
`tech_id` without rejecting a technician account that has no linked technician record (`tech_id` NULL would match
unassigned emergency tasks); the agent tools now reject that case, the REST routes do not.

## Closing the gap

The single blocker is configuration: **`DATABRICKS_HOST`, `LLM_ENDPOINT` and a credential (`DATABRICKS_TOKEN`, or
`DATABRICKS_CLIENT_ID` + `DATABRICKS_CLIENT_SECRET`) are not set.**

1. In the workspace, pick a chat endpoint that supports function calling (Serving → the endpoint name, e.g.
   `databricks-meta-llama-3-3-70b-instruct` or an AI Gateway route) and make sure the identity has *Can Query* on it.
2. Create a credential: a personal access token (User settings → Developer → Access tokens), or a service principal
   with an OAuth secret.
3. Put the values in the git-ignored `.env` at the repo root (or export them):

   ```
   DATABRICKS_HOST=https://<workspace-host>
   LLM_ENDPOINT=<endpoint-name>
   DATABRICKS_TOKEN=<token>            # or DATABRICKS_CLIENT_ID=… and DATABRICKS_CLIENT_SECRET=…
   ```

4. Run the live check (real requests: plain completion, a tool call, the tool result sent back):

   ```
   .venv\Scripts\python.exe scripts\check_llm.py           # wire protocol, about 10 s
   .venv\Scripts\python.exe scripts\check_llm.py --full    # + the assistant on the real engine, 2-4 min
   ```

   `--full` starts the engine in the script's own process on a temporary database and asks the assistant, through
   the normal API, as each role. It checks: real tool calling; a technical sensor explanation; a maintenance-window
   explanation asked as a follow-up that does not name the turbine (multi-turn); a technician-selection
   explanation; an executive financial summary; that the executive cannot approve or dispatch; that safety
   clearance cannot be granted; that the technician reaches only technician tools; the unavailable state
   (remaining useful life); and that a non-existent endpoint gives the labelled fallback. Hard checks are verified
   against engine state and the audit log, not against the wording of an answer; wording checks only warn. The
   transcript is written to `logs/llm_live_check_<time>.json` and picked up by `python scripts/forewind.py evidence`.

   Exit code 0 and `PASS` = verified. Exit code 1 = the endpoint was reached but a step failed (the line says which
   and why). Exit code 2 = still not configured (the missing variables are listed).
5. Restart the backend (settings are read at start), then confirm `GET /api/readiness` shows
   `"llm_configured": true` and ask the assistant a question: the response must contain `"llm": true` and a
   non-empty `toolsUsed`.
6. Databricks Apps: add the serving endpoint as an app resource (*Can Query*). With the app's service principal
   (`DATABRICKS_CLIENT_ID` / `DATABRICKS_CLIENT_SECRET` are injected by the platform) the `DATABRICKS_TOKEN` entry in
   `app.yaml` can be removed; otherwise keep the `forewind-serving-token` secret. Then run step 4 from a workspace
   terminal or check step 5 against the deployed app.

If step 4 fails with `HTTP 400`, the endpoint rejected the request shape — the backend log line
`LLM endpoint returned HTTP 400: …` carries the endpoint's message; the usual cause is a model without tool support
or with a stricter tool-schema dialect (see item 1 above).
