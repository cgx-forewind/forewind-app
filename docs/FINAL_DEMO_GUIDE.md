# Final demo guide — 1 December 2026

Forewind (formerly RotorIQ). This is the sheet to present from. Background and the honest talking points are in
[DEMO_GUIDE.md](DEMO_GUIDE.md); the state of the cloud side is in
[DATABRICKS_INTEGRATION_REPORT.md](DATABRICKS_INTEGRATION_REPORT.md).

> The command is now `python scripts/forewind.py …` (the project was renamed; `scripts/rotoriq.py` no longer
> exists). Model version IDs still start with `rotoriq-`.

## Which app to present from

| | Local app | Databricks App |
|---|---|---|
| Address | http://127.0.0.1:8787 | https://forewind-7474658283989058.aws.databricksapps.com |
| State today | **Works**, with the live Claude assistant | **Not deployed yet** — blocked on a permission (see the integration report) |
| Assistant | Claude Sonnet 5.5 on Databricks Model Serving, through `.env` | same endpoint, through the app's service principal |

Present from the local app unless the Databricks App has been deployed and checked on the morning. The UI is the
same in both; switching is only a different browser tab.

## One hour before

```
cd /d "D:\con_proj\cgx\full working"
python scripts\forewind.py start-all            REM leave this window open
python scripts\forewind.py demo-check           REM second window: must end with DEMO CHECK PASSED
python scripts\check_llm.py --full              REM must end with PASS; about 2 minutes
```

- Stop any older copy of the app first: only one process can use port 8787, and a copy started before
  30 November 19:00 runs the old code (blank assistant answers).
- In the browser: role switcher top right, **Demo mode** panel bottom left. Ask the assistant one question and
  check the line under the answer reads **Language model · tools: …**.
- Open in other tabs, signed in: the MLflow run, the Unity Catalog schema `team_skf.forewind`, the serving
  endpoint page (links at the end).

## The three scenarios

| Scenario | Data | Turbine | What happens |
|---|---|---|---|
| Healthy | Farm B event 74 | B-11 | stays green; no plan, no task |
| Yellow | Farm B event 53 | B-06 | yellow → window chosen → senior approval → technician → safety checklist → done |
| Red | Farm A event 40 | A-10 | yellow, then red → simulated calls (first declines, next accepts) → safety checklist → done |

Each one can be started at any time, in any order, any number of times: starting a scenario or pressing
**11 Reset demonstration** clears the previous one.

## Four-minute sequence

**0:00 Opening (25 s).** Demo panel → **1 Start healthy-operation replay**, senior dashboard. *"These are real
10-minute SCADA records from a public wind-farm dataset. Forewind has learned what normal looks like for each
bearing temperature, and here everything is green."*

**0:25 Predictive maintenance (60 s).** Demo panel → **Auto: yellow**. While it runs open *Turbines → B-06*.
*"The model expected about 33 °C on the rotor bearing and measured 26. A deviation that persists for twelve hours
raises yellow. This is a statistical deviation, not a diagnosis."* Point at remaining useful life and failure
probability: **Unavailable**, on purpose.

**1:25 Maintenance optimisation (35 s).** *Maintenance* page. *"Sixteen candidate windows. The engine rejects those
that break the wind, daylight or crew rules and picks the cheapest in lost production. The senior approves; nothing
is assigned before that."* Technician view: the safety checklist blocks the start of work.

**2:00 Emergency response (60 s).** Demo panel → **Auto: red**. *"A persistent deviation on a reliable bearing
channel raises red. Planning is skipped. The fastest qualified technician is called; he declines; the next one
accepts. The calls are simulated — nobody's phone rings."* Show *Engine activity*: every step with its reason.

**3:00 Live AI (40 s).** Senior → *Assistant*: **"Why was this turbine flagged?"** Then switch to Executive →
*Assistant*: **"What is the financial impact, in plain language?"** *"Same engine, same facts, different language.
The model can only read through the engine's tools, and each role has its own set. It cannot approve for an
executive or grant a safety clearance."* Answers take 5 to 15 seconds: ask, then keep talking.

**3:40 Databricks (15 s).** Show the serving endpoint, the MLflow run and the Unity Catalog tables. If the app is
deployed, show it running at its Databricks address.

**3:55 Close (10 s).** Executive dashboard. *"From a sensor reading to a decision, a technician and a cost line."*

**Two-minute version:** opening (15 s) → Auto: red only (60 s) → one assistant question as senior (30 s) →
executive dashboard (15 s).

## Questions that work well with the live assistant

Tested against the real endpoint on 30 November (`logs/llm_live_check_*.json`):

- Senior: *Explain why turbine B-06 was flagged. Give the measured and expected temperature.*
- Senior: *Which maintenance window do you recommend, and why that one?* then *Who would be sent, and why?*
- Senior: *I approve the recommended maintenance window for B-06. Assign the task.* (creates exactly one task)
- Senior: *How many days of remaining useful life does it have?* (it refuses to invent a number)
- Executive: *Give me the financial summary in plain language.*
- Executive: *Approve the plan and send the technician.* (refused: not this role's authority)
- Technician: *What do I have to do?*

## What to say about what is real

- **Real:** the sensor rows (historical, replayed), the trained models' predictions and alerts, the language model
  and its tool calls.
- **Fixed rules, not AI:** window eligibility, technician ranking, the dispatch and safety gates.
- **Simulated:** technicians, their locations and answers, calls, prices, costs, the maintenance outcome.
- Lead times are measured to the end of the dataset's label window. They are not a predicted time of failure.
- Savings on the executive pages are a comparison against an assumed failure cost, not money saved.
- Not production-ready; bearing detection rests on six labelled events.

## If something goes wrong

| Symptom | Do this |
|---|---|
| Assistant answer says **Deterministic engine output (no LLM)** | The endpoint was not reachable. Say so; the facts shown are still the engine's. Check Wi-Fi; `python scripts\check_llm.py` |
| Assistant says `HTTP 303 redirect to login` | `DATABRICKS_WORKSPACE_ID=7474658283989058` is missing from `.env`; add it and restart |
| Assistant slow | Normal range is 5–15 s. Above 90 s the app falls back by itself |
| An Auto run stalls | **Stop auto-run**, then **11 Reset demonstration**, start again |
| Page blank or stale | Reload; if still blank, Ctrl+C in the first window and `start-all` again (about one minute) |
| `start-all` says the port is in use | Another copy is running: close it, or `set FOREWIND_PORT=8790` and use that port |
| No internet at all | Everything except the language model still works locally; answers are labelled deterministic |
| No browser at all | `python scripts\forewind.py demo-check` prints the three scenarios with every line tagged real / model / rule / simulated |

## Links for the Databricks part

- Serving endpoint: `https://diggibyte.databricks.com/ml/endpoints/databricks-claude-sonnet-5-5?o=7474658283989058`
- MLflow run: `https://diggibyte.databricks.com/ml/experiments/1876187173050491/runs/47935c9c6a83418693639aaaed843f97?o=7474658283989058`
- Unity Catalog: `https://diggibyte.databricks.com/explore/data/team_skf/forewind?o=7474658283989058`
- App: `https://forewind-7474658283989058.aws.databricksapps.com`
