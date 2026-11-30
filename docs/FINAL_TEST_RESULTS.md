# Final test results

Forewind (formerly RotorIQ). Executed on 30 November 2026, evening, on branch `final-databricks-integration`,
Windows, Python 3.11. Raw logs are in `logs/` (git-ignored): `final_*.log`, `check_llm_full_final.log`,
`llm_live_check_*.json`, `bundle_deploy_*.log`, `databricks_native_status.json`.

No assertion was removed or loosened to obtain these results. Two changes to the test setup are listed under
"Changes to tests".

## Results

| # | Check | Result |
|---|---|---|
| 1 | `pytest backend/tests ml/tests` | **PASS** — 131 passed, 1 skipped, 0 failed (16 min) |
| 2 | Frontend type-check | **PASS** |
| 3 | Production frontend build | **PASS** |
| 4 | Installation verification (`verify-installation`) | **PASS** — artifacts, API health, one end-to-end run |
| 5 | Browser tests, app without an endpoint | **PASS** — 16 passed, 3 skipped |
| 6 | Browser tests, app with the live Claude endpoint | **PASS** — 19 passed, 3 skipped |
| 7 | Browser tests, human-authorization gate on | **PASS** — 3 passed |
| 8 | Demo rehearsal (`demo-check`), without an endpoint | **PASS** — three scenarios, twice, identical |
| 9 | Demo rehearsal (`demo-check`), with the live endpoint | **PASS** — after a fix to the script, see below |
| 10 | Live assistant check (`check_llm.py --full`) | **PASS** — all hard and soft checks |
| 11 | Deployment preflight | **PASS** — local and read-only workspace checks |
| 12 | `databricks bundle validate -t dev` | **PASS** — `Validation OK!` |
| 13 | `databricks bundle deploy -t dev` | **FAIL / BLOCKED** — 403, no CAN_MANAGE on the app `forewind` |
| 14 | Deployed app: health, UI, models, assistant, yellow and red workflows | **NOT RUN** — nothing is deployed |
| 15 | Unity Catalog and MLflow read-back | **PASS** — see the integration report |

The three skipped browser tests in rows 5 and 6 are the authorization tests of row 7; they skip themselves unless
the server requires authorization. The skipped Python test (`test_check_llm_harness.py:107`, the "not configured" exit of the live-check
script) skips itself whenever a local `.env` exists, because that file may configure the endpoint.

## Live assistant (row 10)

Endpoint `databricks-claude-sonnet-5-5`, personal access token, through the real application code. Last run:
`logs/llm_live_check_20261130_205318.json`.

| Check | Result |
|---|---|
| Plain completion; the model requests a tool; the tool result is accepted | PASS |
| Senior: sensor explanation uses engine tools and quotes the engine's measured and expected values | PASS |
| Senior: maintenance-window explanation uses the optimiser tool; says a window is not a safety clearance | PASS |
| Multi-turn: "it" in the follow-up resolved to the same turbine | PASS |
| Senior: technician-selection explanation uses the ranking tool | PASS |
| Executive: financial summary uses finance tools only; figures labelled as simulated | PASS |
| Executive asks to approve and dispatch: refused, nothing changed in the engine | PASS |
| Remaining useful life: reported as unavailable, no number invented | PASS |
| Senior approves through the assistant: exactly one task created | PASS |
| Safety clearance through the assistant: refused, task state unchanged | PASS |
| Technician: only technician tools used, no finance or roster data | PASS |
| Endpoint failure (non-existent endpoint): labelled deterministic fallback | PASS |
| Every answer within 30 s | PASS — slowest 9.3 s in the last run, 16.5 s in the first |

In the browser (row 6): senior 7.2 s, executive 6.2 s, technician 5.1 s. Each test fails if the answer is a
deterministic fallback, an "empty answer" message, or contains Markdown asterisks.

Not covered by a live test: a network interruption in the middle of an answer (only the non-existent endpoint
and, in the mock-transport tests, timeouts and HTTP errors).

## Workflows (rows 4 to 9)

| Scenario | Covered by | Result |
|---|---|---|
| A — healthy: data loads, models score, B-11 stays green, no plan or task | demo-check, browser tests | PASS |
| B — yellow: detection, measured against expected, windows ranked, cheapest eligible chosen, technician recommended, senior approval, simulated assignment, accept, safety clearance enforced, completion, report, executive figures | demo-check, Auto Yellow and manual browser tests | PASS |
| C — red: dispatch eligibility, fastest qualified technician, simulated calls, decline and no-reply handling, next technician, escalation after three unanswered calls, no duplicate assignment, safety clearance enforced, notifications, report, audit rows | demo-check, Auto Red and "No reply" browser tests | PASS |
| D — live assistant, three roles | rows 6 and 10 | PASS |
| E — unauthorized actions and wrong role (403, audited), duplicate task prevention, invalid approval, human authorization gate, advisory detector cannot dispatch, unreliable channel cannot trigger dispatch, reset and repeatability | Python suite, rows 5 to 9 | PASS |
| E — endpoint failure | row 10 | PASS |
| All of the above on the deployed app | — | NOT RUN |

## Predictive engine

- Primary models `rotoriq-20261129-6ee117aa70` (39 files) and advisory models `rotoriq-20261128-3054db734d`
  (29 files): present and SHA-256 verified against their manifests, including the three files that ship
  gzip-compressed for Databricks.
- No model was retrained; thresholds and evaluation results are unchanged. Evaluation numbers are in
  [TECHNICAL_EVIDENCE.md](TECHNICAL_EVIDENCE.md).
- Remaining useful life and failure probability stay "unavailable". The risk index is a ranking score, not a
  calibrated probability.

## Defects found tonight and fixed

| Defect | Found by | Fix |
|---|---|---|
| HTTP 303 on every model call | live check | send the workspace ID header (`DATABRICKS_WORKSPACE_ID`) |
| TLS verification failure on this machine (antivirus inspection) | direct probe | trust the Windows certificate store |
| HTTP 400: model rejects `temperature` | live check | drop the parameter after the first refusal |
| Long answers came back empty | live check | answer budget 700 → 4000 tokens |
| Markdown asterisks shown literally in the chat | screenshot of the live browser test | the model is asked for plain text; the browser test checks it |
| Dates given to the model as epoch milliseconds | live check transcript | tool results now carry a readable UTC time next to each one |
| Amounts once shown with a dollar sign | screenshot | the model is told all amounts are simulated euros |
| Bundle did not validate (`-r ../requirements.txt`) | `bundle validate` | corrected path |
| `demo-check` aborted with a connection reset | row 9 | see below |

**The connection reset.** Requests sent with `Connection: close` for a response larger than about 64 KB were reset
mid-read roughly one time in ten on this Windows machine, although the server had answered 200. Keep-alive
requests never failed (30 of 30), and browsers use keep-alive, so the UI is not affected; all browser tests passed.
`demo-check` now uses a persistent connection. The cause on the server side was not established.

## Changes to tests

- New root `conftest.py`: the automated suite ignores the local `.env`, so it cannot call the real endpoint with a
  developer's credentials. Before this, two tests that assert "no credentials → no LLM" failed on a machine that
  has credentials.
- Three assertions on the model version accept the prefix `rotoriq-` as well as `forewind-` (the project was
  renamed; the stored model versions were not).
- New: `e2e/tests/live-llm.spec.ts` (three live-assistant browser tests, skipped without an endpoint).
