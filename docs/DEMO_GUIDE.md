# Demo guide

```
python scripts/rotoriq.py start-all        # builds the frontend, serves UI + API on http://127.0.0.1:8787
```
Open http://127.0.0.1:8787. The app starts in the **healthy** replay. Use the role switcher (top right — demo only,
not authentication) and the **Demo mode** panel (bottom left). No dataset download or retraining is needed: the
trained models and the replay pack are in `ml/artifacts/`.

## What is real and what is simulated

| Real | Simulated (always labelled) |
|---|---|
| Sensor values: CARE to Compare records replayed in order | Technician roster, locations, travel-time estimates |
| Expected values, residuals, anomaly scores, risk index, alert levels: trained models, scored at scenario start | Emergency calls and technician answers |
| The moment an alert fires: the model output crossing the calibrated threshold | Electricity prices, cost assumptions, past-months ledger |
| Wind used for windows: dataset rows ahead of the replay cursor (hindcast), where they exist | Wind beyond the end of the dataset (labelled synthetic forecast), rated power (assumed) |
| | Maintenance outcome ("completed" does not change the replayed sensor data) |

Display time is the source time shifted so the replay cursor is "now"; the source timestamp is shown in the Demo
panel and on the turbine page. Other turbines in the fleet replay their own data (same anonymised clock where
available, otherwise their own normal-operation dataset aligned to the window) — cross-turbine simultaneity is approximate.

## Scenarios (`GET /api/demo/scenarios`)

All three sensor replays are **held-out test events**: never used for fitting or threshold calibration.

| Id | CARE event | What the frozen model does |
|---|---|---|
| `healthy` | Farm B event 21, turbine B-00, normal operation | stays green (max risk index 0.07) |
| `yellow` | Farm B event 53, turbine B-06, **"Rotor Bearing 2 - Damage"** | yellow alert 742 h before the end of the labelled event; never reaches red |
| `red` | Farm A event 40, turbine A-10, **"Generator bearing failure"** | yellow, then red; first alert 715 h before the end of the labelled event |
| `technician_decline` | yellow replay + simulated decline | task re-offered to the next eligible technician |
| `escalation` | red replay + three unanswered simulated calls | automated dispatch stops, escalation to the senior |
| `completed` | yellow replay + simulated acceptance → completion | job closed, report generated, executive figures updated |

## Walkthrough A — yellow alert (≈ 3 min)

1. Demo panel → **Start healthy-operation replay**. Senior dashboard: 9 turbines; the focus turbine B-00 stays green
   (background turbines show whatever the model outputs for their own data).
2. **Advance until model raises yellow** (starts the `yellow` replay and fast-forwards through real data until the
   detector's persistent score crosses the calibrated threshold — nothing is forced; if the model never reached the
   level the panel would say so).
3. Senior → *Turbines → B-06*: measured vs expected rotor-bearing temperature, residual, detector score, risk index.
   RUL and failure probability show **Unavailable**.
4. Senior → *Maintenance Optimisation*: ranked windows, constraint checks, lost revenue, service-by *policy* deadline.
   Try approving an ineligible window through the API → 409.
5. **Approve selected window** (or Demo step 5). *Engine Activity* shows steps 1–11.
6. Switch role to **Technician**: accept → travelling → arrived → tick the four safety items → confirm clearance →
   start → complete (or Demo steps 6 and 9, which play the technician).
7. Switch to **Executive**: dashboard and *Financial* show the job as realised (simulated cost assumptions).
   *Reports → Generate* returns a report built from the recorded workflow.

`Auto: yellow` in the Demo panel chains the same steps automatically; **Stop auto-run** ends the chain after the
step in flight, and a failed step ends it too. The Auto runs, the manual steps and the API scripts are covered by
`e2e/tests/auto.spec.ts` and `backend/tests/test_workflows_auto.py`. In the Auto runs and in Demo steps 6/8/9 the
technician's answers — including the confirmation of the on-site safety checklist — are played by the simulated
technician through the same validated API; the engine itself never grants clearance.

## Walkthrough B — red alert and emergency dispatch (≈ 2 min)

1. Demo panel → **Advance until model raises red** (`red` replay, turbine A-10).
2. Senior → *Engine Activity*: live incident, optimisation bypassed, ranked on-call technicians, simulated call.
3. Technician view: incoming simulated call → answer / decline. Or Demo step 8: *Accept*, *Decline→2nd*, *No reply*
   (three timeouts → escalation; no further calls are placed).
4. Even after acceptance, "Start maintenance" stays locked until the on-site checklist is confirmed.

## API-only run (acceptance test)

```
curl -X POST -H "x-demo-role: senior" http://127.0.0.1:8787/api/demo/script/completed
curl -X POST -H "x-demo-role: senior" http://127.0.0.1:8787/api/demo/script/escalation
curl -X POST -H "x-demo-role: senior" http://127.0.0.1:8787/api/demo/reset
python scripts/rotoriq.py verify-installation
```

## Things to say honestly during the demo

- The detector raises false alarms on normal test windows (precision 0.43–0.50 on a handful of events) — see
  `docs/MODEL_EVALUATION.md`. Background turbines may therefore show yellow as well; the UI workflow follows the
  focus turbine, other alerts are listed under `GET /api/alerts`.
- The Siemens external failure was **not** detected by the transferred model.
- The AI assistant shows "LLM not configured" and prints deterministic tool output until a Databricks endpoint is set.
- Wind limits, daylight hours, deadlines and costs are simulated policy values, not SKF-approved limits.
