# Team CGX — Predictive Maintenance (Forewind frontend)

> **Now connected to the real Forewind engine.** The Python/FastAPI engine in `../../backend` (trained models, historical
> replay, optimiser, dispatch, workflows) implements this app's contract at `/api/engine/*`. Start everything from the
> repository root with `python scripts/forewind.py start-all` (see the root `README.md`). The Node placeholder in
> `backend/*.mjs` and `server.mjs` below is kept for reference only and is no longer needed.
> `VITE_DATA_MODE=mock` remains an isolated UI fixture (simulated data, clearly labelled).

The same app as the demo, but **no data is built in**. Every screen reads from your backend; the AI model, the
optimiser and the database are clearly marked placeholders. The original simulated demo is still available behind a flag.

```
Browser ──► React app ──► server.mjs ──/api/engine/*──► YOUR BACKEND (backend/) ──► Database + AI model
            (this repo)   (static + proxy)               openapi.yaml contract        schema.sql / model.mjs
```

## Run it

```bash
npm install
npm run backend            # terminal 1 – stub API on :8787, returns an EMPTY snapshot (UI shows empty states)
npm run backend:sample     # …or serve a tiny 2-turbine example (backend/sample/snapshot.sample.json)
VITE_API_BASE_URL=http://localhost:8787 npm run dev     # terminal 2 – the UI
npm run dev:mock           # original simulated demo, no backend needed
```

Production / Databricks Apps: `npm run build && BACKEND_URL=https://your-api npm run start` (see `app.yaml`, `.env.example`).

## What you connect

| Slot | File | What to do |
|---|---|---|
| **Data contract** | `backend/openapi.yaml`, `src/contracts.ts`, `src/types.ts` | The UI polls `GET /snapshot` every `VITE_POLL_MS` (5 s) and re-reads it after each command. Build this one endpoint first. |
| **Database** | `backend/db.mjs`, `backend/db/schema.sql` | Replace each function with real queries. Schema covers turbines, sensor readings, predictions, windows, technicians, assignments, audit events, calls, jobs, finance. Works on Postgres/Lakebase or Unity Catalog Delta. |
| **AI model** | `backend/model.mjs` | `predictRisk` (risk + RUL + explanation), `optimiseWindows`, `rankTechnicians`, `chat`. Run them in your scoring jobs and write results to `predictions` / `maintenance_windows`; the UI picks them up on the next poll. |
| **Auth** | `backend/server.mjs → identify()` | Databricks Apps forwards `X-Forwarded-Email` / `-Access-Token`. Map the user to a role and (for technicians) a `technicians.user_email` row. The **role comes from the backend**, never the client; the demo role-switcher is hidden in live mode. |
| **Config** | `.env.example`, `src/config.ts` | `VITE_DATA_MODE` (`live`\|`mock`), `VITE_API_BASE_URL`, `VITE_POLL_MS`, `BACKEND_URL`. |

Swap seam in the frontend: `src/services/api.ts` picks `api.live.ts` (HTTP) or `api.mock.ts` (simulator). Screens never import mock data in live mode.

## Rules the backend must enforce (the UI only reflects them)

- Windows are **"constraints met · clearance pending"** — never auto-safe. `clearance` becomes `confirmed` only through a human action.
- `POST /assignments/:id/advance` with `in_progress` must be **rejected (409)** unless every safety-checklist item is confirmed.
- Red alerts bypass cost optimisation: dispatch immediately, escalate when no one accepts.
- Technician requests must be scoped server-side: only their own assignment, call and tasks.
- Every decision should append an `engine_events` row — that is the audit trail the Engine Activity screen shows.

## Known placeholders left in the UI
- `REQUIRED_CERTS` / `REQUIRED_EQUIPMENT` in `src/engine/fleet.ts` (Task screen badges) — move to your technician/job-type data.
- `/finance` is optional; finance comes inside the snapshot (`finance`, with `assumptions` and optional `yearly`).
- `src/engine/*` and `api.mock.ts` are only used in mock mode; delete them once you no longer want the demo.
