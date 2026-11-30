# Forewind API reference

Interactive OpenAPI: `http://127.0.0.1:8787/docs` (generated from the pydantic schemas in `backend/app/schemas/models.py`).

- **Auth** — demo mode: header `X-Demo-Role: senior|executive|technician` (+ optional `X-Demo-Tech: T-01`).
  Databricks mode: `X-Forwarded-Email` set by the platform, mapped with `FOREWIND_USER_ROLES`.
- **Errors** — always `{"error": "<message>"}`; `401` not signed in, `403` role not allowed, `404` unknown id,
  `409` invalid workflow move (state machine, safety gate, duplicate), `422` invalid input, `503` engine unavailable.
- **Lists** — `?limit=&offset=` → `{total, limit, offset, items}`.
- Roles: S = senior, E = executive, T = technician (own data only).

## System
| Method | Path | Roles | Purpose |
|---|---|---|---|
| GET | `/api/health` | any | liveness |
| GET | `/api/readiness` | any | models loaded + scenario running (503 otherwise) |
| GET | `/api/assumptions` | any | every assumed / simulated input (rated power, prices, forecast, costs, safety policy) with status and overriding env var |
| GET | `/api/models/status` | any | model version, per-model status (trained / not_trained + reason), thresholds, LLM configuration |
| GET | `/api/models/metrics` | any | full `evaluation_metrics.json` produced by training |
| GET | `/api/data/status` | any | data mode, replay position, dataset provenance |
| GET | `/api/events/stream` | any | SSE; emits when operational state changes |
| GET | `/api/audit` | S | audit log |

## Dashboards
`GET /api/dashboard` (role-specific), `/api/dashboard/senior` (S), `/api/dashboard/executive` (S, E), `/api/dashboard/technician` (T).

## Turbines and predictions
| Method | Path | Roles | Purpose |
|---|---|---|---|
| GET | `/api/turbines` | S, E | fleet list |
| GET | `/api/turbines/{id}` | S, E, T* | turbine + prediction |
| GET | `/api/turbines/{id}/sensors` | S, E, T* | latest real readings (with source timestamp) |
| GET | `/api/turbines/{id}/history?hours=&channel=&max_points=` | S, E, T* | time series: measured, expected, residual, score (down-sampled) |
| GET | `/api/turbines/{id}/prediction` | S, E | prediction contract (below) |
| GET | `/api/turbines/{id}/anomalies?hours=` | S | alert periods + score series |
| GET | `/api/turbines/{id}/explanation` | S, T* | observed vs expected, channel deviations, TreeSHAP of the expectation, limitations |

\* technicians: only the turbine of their own task.

### Prediction contract (`GET /api/turbines/{id}/prediction`)
```json
{
  "turbine_id": "A-10", "timestamp": 1795728144719, "source_timestamp": "2023-01-06 04:10:00",
  "model_version": "rotoriq-YYYYMMDD-xxxxxxxxxx", "data_source": "CARE to Compare (…)", "data_mode": "historical_replay",
  "channel": "gen_bearing_de", "channel_label": "Generator bearing 2 (drive end) temperature",
  "measured_temperature": 0.0, "expected_temperature": 0.0, "temperature_residual": 0.0,
  "anomaly_score": 0.0, "risk_index": 0.0, "risk_level": "green|yellow|red",
  "failure_probability": null, "failure_horizon_days": null, "remaining_useful_life_days": null, "prediction_uncertainty": null,
  "degradation_trend_sigma_per_day": null,
  "contributing_features": [{"feature": "…", "share": 0.0, "observed": 0.0, "expected": 0.0, "z_mean_24h": 0.0}],
  "limitations": ["…"], "recommended_action": "…"
}
```
The numbers above are placeholders of the schema, not predictions. `null` fields have no validated model and are never filled.

## Alerts
`GET /api/alerts` (S, E) · `GET /api/alerts/{id}` (S, E) · `POST /api/alerts/{id}/acknowledge` (S)

## Maintenance
| Method | Path | Roles | Purpose |
|---|---|---|---|
| GET | `/api/maintenance/windows?turbine_id=` | S | candidate windows, checks, lost revenue, rejected reasons |
| POST | `/api/maintenance/optimize` `{turbine_id}` | S | recompute and create a plan awaiting approval (409 for red alerts / active task) |
| GET | `/api/maintenance/plans` | S | plans with windows, candidates, explanation, required approvals |
| POST | `/api/maintenance/plans/{id}/approve` `{window_id?}` | S | approve → task offered to the top eligible technician; ineligible window → 409 |
| POST | `/api/maintenance/plans/{id}/reject` `{reason}` | S | reject |

## Technicians
`GET /api/technicians` (S full; E without phone/location; T own record) · `GET /api/technicians/{id}` ·
`GET /api/technicians/ranking?turbine_id=&emergency=` (S) · `POST /api/technicians/availability` `{status}` (T own, S any).

## Tasks
| Method | Path | Roles | Purpose |
|---|---|---|---|
| GET | `/api/tasks`, `/api/tasks/{id}` | S, E, T own | state, history, allowed transitions |
| POST | `/api/tasks/{id}/respond` `{action: accept|decline, reason}` | assigned T | accept / decline (decline → next eligible or escalation) |
| POST | `/api/tasks/{id}/transition` `{to: travelling|arrived|cleared|in_progress, clearance[]}` | assigned T | progress; `cleared` needs every checklist item; `in_progress` needs clearance |
| POST | `/api/tasks/{id}/complete` `{notes, findings}` | assigned T | complete → job closed, report generated |

States: `proposed → awaiting_approval → approved → assigned → awaiting_response → accepted | declined → travelling →
arrived → awaiting_safety_clearance → in_progress → completed`, plus `escalated`, `cancelled`.

## AI agent
`POST /api/agent/chat` `{message, turbine_id?}` → `{text, llm: bool, toolsUsed[], report?, refs?, llmError?}`
(`llmError` only when a configured endpoint failed and the answer is the deterministic fallback) ·
`GET /api/agent/activity` (S, E) · `GET /api/agent/incidents` (S, E) · `GET /api/agent/calls` ·
`POST /api/agent/calls/{id}/respond` `{action: accept|decline|timeout}` (the technician being called).

## Reports
`GET /api/reports` · `POST /api/reports/generate` `{kind: ops|maint|inc|perf|executive|maintenance_summary, turbine_id?}` · `GET /api/reports/{id}`
(E: executive summary only).

## Demo / replay control (demo auth mode or senior)
| Method | Path | Purpose |
|---|---|---|
| GET | `/api/demo/scenarios` | sensor replays (healthy / yellow / red) + workflow variants (decline / escalation / completed), availability and reason |
| POST | `/api/demo/start` `{scenario_id}` | reset operational state, score the scenario with the trained models |
| POST | `/api/demo/advance` `{hours}` or `{until: yellow|red}` or `{simulate: tech_accept|tech_decline|tech_travel|tech_arrive|tech_clear|tech_start|tech_complete|call_accept|call_decline|call_timeout|approve}` | move the replay / play a simulated human step |
| POST | `/api/demo/script/{scenario_id}` | start + run the scenario's whole scripted workflow |
| POST | `/api/demo/reset` | back to the healthy replay |

`until` never forces an alert: if the model output does not reach the level, the response says `reached: false`.

## Existing frontend contract (`/api/engine/*`)
`GET /snapshot`, `GET /turbines/{id}/telemetry`, `GET /reports`, `POST /assistant`, `POST /plans/approve|reject|recompute`,
`POST /assignments/{id}/accept|decline|advance|complete`, `POST /calls/respond`, `POST /notices/{id}/read` — unchanged
shapes from `Frontend/cgx-connect/backend/openapi.yaml`, with nullable fields where no validated value exists and an
added `dataMode` object.

## Phase 2 fields

`GET /api/turbines/{id}/prediction` additionally returns `evidence` (leading channel, whether it is reliable,
normalised evidence, reliability of every channel), `automatic_dispatch` (`eligible`, `reasons`, rule) and
`bearing_evidence_persistent_24h`. `GET /api/models/status` lists the model family per channel. Existing fields are
unchanged.

## Phase 3 additions

| Method | Path | Roles | Purpose |
|---|---|---|---|
| GET | `/api/advisories` | S | advisories of the general anomaly detector (`pathway: general_anomaly_advisory`, `can_trigger_dispatch: false`) |
| POST | `/api/advisories/{id}/acknowledge` | S | acknowledge (audited); the only action an advisory has |
| GET | `/api/turbines/{id}/general-anomaly` | S | current output of the general detector for one turbine |
| POST | `/api/alerts/{id}/dispatch-authorization` `{decision: authorize\|decline, reason?}` | S | decide a pending emergency call-out; 409 once decided, 403 for other roles (refusals are audited) |
| POST | `/api/agent/reset` | any | forget the caller's assistant conversation |

- `POST /api/agent/chat` accepts `reset: true`. Earlier user and assistant texts of the same identity, role and replay
  run are sent to the model as context (`LLM_HISTORY_TURNS`, default 6); tool results are never replayed.
- `GET /api/turbines/{id}/prediction` adds `pathway: "bearing_risk_primary"`, `general_anomaly` (advisory tier
  `none | informational | senior_review`, detector, model version, leading channel) and, inside
  `automatic_dispatch`, `human_authorization_required`, `operations_mode`, `calls_and_assignments: "simulated"`.
- `GET /api/alerts` items carry `pathway` and `bearing_specific: true`; an alert awaiting a decision has
  `detail.dispatch_authorization.status: "pending"`.
- `GET /api/readiness` adds `operations_mode`, `human_dispatch_authorization`, `general_detector`, `storage`
  (backend and durability, never the connection string). `GET /api/models/status` adds `general_anomaly_detector`.
- `GET /api/engine/snapshot` adds `advisories` (senior only), `dispatchAuthorization` and `operations`; existing keys
  are unchanged. Frontend commands: `POST /api/engine/dispatch/decide`, `POST /api/engine/advisories/{id}/acknowledge`.
- `POST /api/demo/advance` `{simulate: authorize_dispatch | decline_dispatch}` plays the senior's decision. Every
  `simulate` action returns 403 when `FOREWIND_OPERATIONS_MODE=real`.
- Audit actions added: `alert.raise`, `advisory.raise`, `advisory.acknowledge`, `dispatch.authorization_requested`,
  `dispatch.authorize`, `dispatch.decline`, `dispatch.emergency_start`, `demo.start`, `demo.simulate.<action>`.
