# Phase 3 report — final hackathon readiness

> **Update, 30 November 2026 (evening).** This document describes the state before workspace access. Since then: the
> live Claude Sonnet 5.5 endpoint is connected and verified, Unity Catalog and MLflow are populated, and the app
> deployment is blocked only on a permission. Current state: [DATABRICKS_INTEGRATION_REPORT.md](DATABRICKS_INTEGRATION_REPORT.md)
> and [FINAL_HACKATHON_READINESS.md](FINAL_HACKATHON_READINESS.md).

Branch `phase3-hackathon-readiness`, 2026-11-30. Primary models unchanged: `rotoriq-20261129-6ee117aa70`.
No retraining was run.

## Readiness at a glance

| Area | State |
|---|---|
| Local application and demo | **Ready.** Three scenarios run end to end, reproducibly; all automated checks pass |
| Phase 2 models, APIs, workflows, frontend design | **Preserved.** All 110 phase-2 Python tests and all 14 phase-2 browser tests pass unchanged, except two test fixtures adapted to the new conversation memory and the nineteenth tool |
| Dual detector (advisory general pathway) | **Implemented** with the stored phase-1 artifacts, no retraining |
| Dispatch safeguards | **Implemented**: configurable human authorization, operations mode, wider audit trail |
| Databricks deployment | **Not deployed.** Prepared and checked locally; blocked on workspace credentials |
| Live AI agent | **Not verified.** No request has reached a real endpoint; blocked on credentials. The complete live check is ready to run |

## 1. What was preserved

- `ml/artifacts/` is untouched; the manifest and every SHA-256 still verify at load.
- The frontend keeps its design. Additions: one card on *Predictive maintenance* (general advisories), one banner on
  *Engine activity* (shown only while an authorization is pending), and a source line under assistant answers.
- No existing endpoint changed shape; new fields and endpoints are additive ([API_REFERENCE.md](API_REFERENCE.md)).
- One regression was introduced and removed during the work: the recorded approver of an automatic emergency plan
  briefly changed from `emergency-protocol`; the phase-2 test caught it.

## 2. Databricks deployment

Not deployed: this machine has no workspace URL, token or profile. Details, the exact credentials, permissions and
resources, and the commands are in [DATABRICKS_DEPLOYMENT.md](DATABRICKS_DEPLOYMENT.md).

- `python scripts/forewind.py databricks-preflight` checks everything that needs no workspace, including **model
  artifact synchronisation** and **frontend build synchronisation**, and runs the read-only workspace checks once
  the CLI is logged in. Local result: passed.
- Reviewing the configuration against the current Databricks documentation found five defects that would have
  failed the first deployment; all are fixed (listed in the deployment document).
- Storage: the default is SQLite on the app's disk — no paid resource, not persistent. Lakebase is opt-in and was
  not provisioned. No paid resource was created.

## 3. AI agent

- Multi-turn conversations: earlier user and assistant texts are sent as context, per identity, role and replay
  run. Tool results are never replayed, so every number is fetched again.
- `python scripts/check_llm.py --full` covers each item requested: real tool calling, role-aware responses,
  technical sensor explanations, maintenance-window explanations, technician-selection explanations, executive
  financial summaries, multi-turn conversations, error handling and unavailable states, authorization and safety
  restrictions. Hard checks are verified against engine state and the audit log.
- **It has not been run against a real endpoint** (exit 2, not configured). The script was run end to end against a
  loopback test double to make sure it works on first use; that is not evidence of integration.

## 4. Dual-detector architecture

Implemented, because the phase-1 artifacts could be reused as they are: same feature schema, same channels, loaded
through the same SHA-256 gate, about 3 s of extra inference per scenario.

- Primary: the phase-2 bearing detector. It alone sets the risk level, creates plans and can lead to dispatch.
- Advisory: the phase-1 general detector with its own phase-1 models. Its two levels become *informational* and
  *senior review* advisories. The code path writes advisory, notice and audit rows only.
- Verified by tests: a turbine flagged only by the general detector gets no plan, task or call; its upper level on
  A-10 (about nine hours before the bearing detector's red) starts no emergency workflow; tampered advisory
  artifacts are refused; a failure of the advisory pathway leaves the primary pathway working.
- In the demo: at least one advisory on a background turbine in the healthy replay, and both tiers on A-10 in the red replay.
- Limitation: the phase-1 model binaries are git-ignored like the primary ones; on a clone without them the
  advisory pathway reports "unavailable" and everything else works.

## 5. Dispatch safeguards

The gates, in order: critical level → reliable bearing channel with a current reading (phase 2, unchanged) → **human
authorization** when configured → bounded simulated call sequence → technician acceptance → on-site safety checklist.

- `DISPATCH_REQUIRE_HUMAN_AUTHORIZATION=1`: a critical alert calls nobody until the senior authorizes or declines.
  Declining routes the case to a plan awaiting approval. Other roles get 403, and refused attempts are audited.
- `FOREWIND_OPERATIONS_MODE=real`: the authorization is always required and the simulated actors of the demo panel
  are refused. This is a guard configuration, not an operational capability: no telephony or workforce system is
  integrated, and calls stay in-app.
- Default for the hackathon: `simulated`, automatic simulated call-out, as in phase 2.
- An authorization never grants safety clearance: work cannot start before every checklist item is confirmed.
- Audit additions: alert raised, advisory raised and acknowledged, authorization requested / given / declined,
  emergency start with its basis, demo start, every simulated human action. Reset never clears the audit log.

## 6. Final demonstration

[DEMO_GUIDE.md](DEMO_GUIDE.md) has the four-minute walkthrough. `python scripts/forewind.py demo-check` runs Farm A
event 40, Farm B event 53 and the healthy scenario twice and compares them, tagging each line as real measurement,
model output, engine rule, simulation or assistant.

- Fixed: reset now restores the technician roster (a phase-2 leftover).
- Reliability of the yellow scenario was the one real risk: at the time of the first run only 1 of 16 maintenance
  windows was eligible. The windows depend on the wall clock. A sweep of 112 start times across a week (clock
  mocked, 1.5 h steps) found at least one eligible window every time (1 to 5), and the approval never failed.
- Two facts to present honestly, both visible in the demo output: at the alert rows the leading bearing channel
  reads **colder** than expected in both events, and on event 40 the red level rests on the gearbox bearing
  channel rather than the generator bearing named by the label. The detector reports a persistent statistical
  deviation, not a diagnosis.

## 7. Technical evidence

[TECHNICAL_EVIDENCE.md](TECHNICAL_EVIDENCE.md), generated from the stored artifacts by
`python scripts/forewind.py evidence`. It opens with what can and cannot be claimed.

## 8. Final verification

| Check | Result |
|---|---|
| `pytest backend/tests ml/tests` | **132 passed**, 0 failed |
| Frontend type-check, production build | passed |
| Playwright, default configuration | **16 passed** |
| Playwright, server with human authorization required | **3 passed** |
| Installation verification | all checks passed |
| Yellow and red workflows, Auto mode | covered by the Playwright Auto tests and `demo-check` |
| Demo reset and replay | `demo-check` passed twice over, identical results |
| Live LLM checks | **not run** — not configured |
| Databricks deployment checks | **not run** — not authorized, no credentials; local preflight passed |

## Exact commands

```bash
python scripts/forewind.py setup                  # once: virtual env, dependencies, .env
python scripts/forewind.py start-all              # UI + API on http://127.0.0.1:8787
python scripts/forewind.py demo-check             # second terminal, before presenting
python scripts/forewind.py run-tests              # pytest + type-check + build
python scripts/forewind.py e2e                    # Playwright against the running :8787
python scripts/forewind.py verify-installation
python scripts/forewind.py databricks-preflight   # read-only
python scripts/forewind.py check-llm --full       # once credentials exist
python scripts/forewind.py evidence               # rebuild the evidence summary
```

## What remains, and what it needs

1. **Workspace URL and a credential** → `databricks auth login`, preflight, `bundle deploy`, then the acceptance list
   in the deployment document.
2. **An approved chat endpoint with function calling** and Can Query on it → `check-llm --full`.
3. **Authorization for paid resources**: app compute, LLM tokens; Lakebase only if persistence is wanted.
4. Decide how the three roles are presented on Databricks: mapped accounts, or the demo role switcher.

## Known leftovers

- "No reply" with fewer than three eligible technicians still shows an error toast for the last attempt.
- Assistant conversation memory lives in process memory and is lost on restart.
- One local HTTP connection was dropped once during a scripted run on Windows; a retry succeeded and the server
  log shows no error. `demo-check` now repeats a failed read once.
- The phase-2 documents describe the system before these changes; this report and the documents linked above
  are current.
