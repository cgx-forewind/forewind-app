# Demo guide — final hackathon demonstration

```
python scripts/forewind.py start-all        # builds the frontend, serves UI + API on http://127.0.0.1:8787
python scripts/forewind.py demo-check       # second terminal: runs all three scenarios twice and compares them
```

Open http://127.0.0.1:8787. The app starts on the **healthy** replay. Use the role switcher (top right — demo only,
not authentication) and the **Demo mode** panel (bottom left). No dataset download or retraining is needed: the
trained models (`rotoriq-20261129-6ee117aa70`) and the replay pack are in `ml/artifacts/`.

## The three scenarios

All three are **held-out test events** of the CARE to Compare dataset, replayed row by row and scored by the trained
models. The numbers below are what `demo-check` printed on 2026-11-30; they are the same on every run.

| Scenario | CARE event | Turbine | What the model does |
|---|---|---|---|
| Healthy | Farm B event 74, normal operation | B-11 | stays green (risk index 0.00–0.15) |
| Yellow | Farm B event 53, "Rotor Bearing 2 - Damage" | B-06 | yellow at source time 2024-01-01 20:10, 860 h before the end of the labelled event; never red |
| Red | Farm A event 40, "Generator bearing failure" | A-10 | yellow at 2023-01-07 19:50 (425 h before the end of the label), red at 2023-01-19 20:10 (137 h before) |

## What is real, what is model output, what is simulated

| Real historical measurements | Model outputs | Simulated operations (always labelled) |
|---|---|---|
| Sensor values, operating status and wind: CARE records replayed in order | Expected values, residuals, evidence scores, risk index, alert levels; advisory level of the general detector | Technician roster, locations, travel-time estimates |
| The source timestamp shown next to every reading | The moment an alert fires: the score crossing the calibrated threshold — nothing is forced | Emergency calls, technician answers, the on-site checklist confirmation in Auto runs |
| Wind used for maintenance windows where dataset rows exist ahead of the cursor (hindcast) | | Electricity prices, cost figures, the past-months ledger, rated power (assumed), wind beyond the dataset (synthetic forecast) |
| | | The maintenance outcome: "completed" does not change the replayed sensor data |

Display time is the source time shifted so the replay cursor is "now". Deterministic engine rules (window
eligibility, technician ranking, the dispatch gate, the safety gate) are neither model nor simulation: they are
fixed logic over the inputs above.

## Walkthrough (4 minutes)

**0:00 — Healthy operation (30 s).** Demo panel → **1 Start healthy-operation replay**. Senior dashboard: nine Farm B
turbines, all green. Say: *these are real 10-minute SCADA records; the models were trained on other turbines' and
other periods' data.* Optional: *Predictive maintenance* → the **General anomaly advisories** card is the second,
advisory-only detector; it never creates a plan or a call.

**0:30 — Yellow: bearing anomaly → planned maintenance (90 s).** Demo panel → **Auto: yellow**. It plays:

1. *Advance until model raises yellow* — the replay runs through real data until the detector crosses its threshold
   on B-06 (labelled "Rotor Bearing 2 - Damage").
2. *Maintenance optimisation* — windows ranked by lost revenue inside the constraints; clearance stays "pending".
3. Senior approval (the Auto run plays the senior) → the task is offered to the top-ranked eligible technician.
4. Technician view → accept, travel, arrive, **safety checklist**, start, complete.
5. Executive view → *Financial intelligence*: the job as a realised cost against an assumed failure cost.

While it runs, open *Turbines → B-06* for measured versus expected temperature, and say the RUL and failure
probability fields read **Unavailable** on purpose.

**2:00 — Red: critical alert → emergency coordination (90 s).** Demo panel → **Auto: red** (Farm A, turbine A-10,
labelled "Generator bearing failure"). It plays: red level → optimisation bypassed → on-call technicians ranked by
response time → simulated call (first declines, second accepts) → travel → **safety checklist still required** →
completion → executive dashboard. *Engine activity* shows every step with its evidence.

**3:30 — AI assistant and close (30 s).** Senior → *Assistant*: "Why was this turbine flagged?"; Executive →
*Assistant*: "Give me the financial summary". Under each answer the app states its source: **Language model · tools: …**
or **Deterministic engine output (no LLM)**. Finish with Demo panel → **11 Reset demonstration**.

Manual alternative to the Auto runs: Demo panel steps 1–11 in order; **Stop auto-run** ends an Auto run after the
step in flight.

Presenting it yourself: switch **Click-through** on in the Demo panel before pressing an Auto button. The run sends
the same steps in the same order, but each one waits for **Next step**, and the view is never switched for you — pick
the role and page yourself (the panel only suggests where a step is best seen). With the panel closed, a **Next: …**
button stays next to "Demo mode". Anything you do by hand in the app (approve the plan, answer the call, finish the
task) is recognised straight away: the run moves on to the following step without a click on **Next step**. The
setting is remembered in the browser.

Yellow start point: the yellow replay always starts at source time 2024-01-21 18:00 (`FOREWIND_REPLAY_START`), a
healthy stretch 32 h before the model's alert episode of 2024-01-23 02:20. The week after that alert has near-calm
days next to windy ones, so *Optimization* shows about ten eligible windows from roughly EUR 20 to EUR 2,000 of lost
revenue, plus windows rejected for wind, lead time and the service-by deadline. Exact figures move a little with the
time of day the demo is run, because windows are placed on the real calendar. The model's earlier alert episodes of
this event (the first on 2024-01-01) are not replayed; set the variable to empty to start at the event window again.

## Reset and reliability

- **Reset demonstration** (or `POST /api/demo/reset`) restarts the healthy replay, clears alerts, advisories, plans,
  tasks, calls, notices and reports, restores the technician roster and starts a new assistant conversation. The
  audit log is kept.
- Starting any scenario does the same clean-up first, so scenarios can be run in any order, any number of times.
- `demo-check` verifies before a presentation: three scenarios end to end, twice, identical model-side facts and
  identical simulated outcome, work refused before safety clearance, audit rows present, clean reset.
- The model side is deterministic: the scenario frame is scored once at start by the frozen models.
- **What varies with the time of day:** the maintenance windows. They are laid out on today's calendar, the
  replayed wind is shifted onto it, and prices are a synthetic daily curve. The number of eligible windows and
  the lost-revenue figure therefore change with the clock (see the reliability note in
  [PHASE3_REPORT.md](PHASE3_REPORT.md)). Run `demo-check` shortly before presenting.

## Optional: show the human-authorization gate

Start the server with `DISPATCH_REQUIRE_HUMAN_AUTHORIZATION=1`. In the red scenario nobody is called when the red
level is reached: *Engine activity* shows **Emergency dispatch awaits your authorization** with *Authorize* and
*Decline*. Auto: red plays the senior's authorization (labelled simulated). With `FOREWIND_OPERATIONS_MODE=real` the
gate is always on and the simulated actors of the Demo panel are refused.

## API-only run

```
curl -X POST -H "x-demo-role: senior" http://127.0.0.1:8787/api/demo/script/completed
curl -X POST -H "x-demo-role: senior" http://127.0.0.1:8787/api/demo/script/escalation
curl -X POST -H "x-demo-role: senior" http://127.0.0.1:8787/api/demo/reset
python scripts/forewind.py verify-installation
```

## Things to say honestly

- **The alerts are statistical deviations, not diagnoses.** At the alert rows of both demo events the leading
  bearing channel reads *colder* than the model expects (B-06 rotor bearing 26.1 °C against 32.9 °C expected; A-10
  gearbox high-speed-shaft bearing 16.0 °C against 23.2 °C). The detector scores the size of a persistent deviation
  in either direction. The dataset labels the events as bearing damage; the model does not identify a mechanism.
- On event 40 the first yellow is led by the gearbox oil channel; the red level rests on the gearbox bearing
  channel, not on the generator bearing the label names.
- **Lead times are measured to the end of the dataset's label window**, not to a failure. They are not a
  remaining-life estimate.
- Detection rests on six documented bearing events (five alert). The two demo events were visible during phase 1.
  No untouched data confirms bearing detection — see [TECHNICAL_EVIDENCE.md](TECHNICAL_EVIDENCE.md).
- About four alerts per turbine-year on healthy data: background turbines can show yellow during a replay. The UI
  follows the focus turbine; the others are under `GET /api/alerts`.
- The general detector is advisory because it raised several times more false alarms. It caught some non-bearing
  faults the bearing detector misses.
- Calls, technicians, prices and costs are simulated. Wind limits, daylight hours and deadlines are demonstration
  policy, not SKF-approved limits.
- Without Databricks credentials the assistant prints deterministic engine output and says so. With them it uses
  Claude Sonnet 5.5 on Databricks Model Serving (verified on 30 November, see [FINAL_TEST_RESULTS.md](FINAL_TEST_RESULTS.md)).
- The Siemens external failure was **not** detected by the transferred model.
