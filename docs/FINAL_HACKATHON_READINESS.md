# Final hackathon readiness

Forewind (formerly RotorIQ), evening of 30 November 2026, for the presentation on 1 December.
Branch `final-databricks-integration`. Primary models `rotoriq-20261129-6ee117aa70`, advisory models
`rotoriq-20261128-3054db734d`; neither was retrained.

## Status of every major component

| Component | Status | Note |
|---|---|---|
| HTTP 303 on the LLM connection | **PASS** | cause found and fixed: the workspace ID must be sent with every request |
| Live LLM: Claude Sonnet 5.5 on Databricks Model Serving | **PASS** | real tool calling through the application |
| Assistant, senior role | **PASS** | explanations, plan inspection, technician selection, approval through the assistant |
| Assistant, technician role | **PASS** | own task and safety steps only; no finance or fleet data |
| Assistant, executive role | **PASS** | plain-language financial summary; cannot approve or dispatch |
| Assistant safety limits | **PASS** | no invented remaining life, no safety clearance, no approval for another role |
| Assistant failure handling | **PASS** | labelled deterministic fallback when the endpoint fails |
| Predictive models: artifacts, checksums, inference | **PASS** | 39 + 29 model files verified; unchanged |
| Primary and advisory detectors kept separate | **PASS** | the advisory detector cannot create a plan, task or call |
| Healthy scenario (B-11, event 74) | **PASS** | local |
| Yellow scenario (B-06, event 53), Auto Yellow | **PASS** | local |
| Red scenario (A-10, event 40), Auto Red | **PASS** | local |
| Dispatch safeguards, human authorization, safety clearance | **PASS** | local |
| Reset and repeatability | **PASS** | three scenarios twice, identical |
| Automated tests | **PASS** | 131 Python, 19 browser with the live assistant, 3 authorization |
| Unity Catalog: schema, volume, Bronze / Silver / Gold | **PASS** | cloud verified; demo events only |
| MLflow tracking | **PASS** | cloud verified; existing metrics and artifacts imported |
| Unity Catalog model registry | **PASS**, partial | one model registered |
| Databricks bundle | **PASS** | validates; files uploaded |
| **Databricks App deployment** | **BLOCKED** | 403: the login lacks CAN_MANAGE on the app `forewind` |
| Models, assistant and workflows **on the deployed app** | **BLOCKED** | nothing is deployed, so nothing was tested there |
| Training job on Databricks compute | **NOT RUN** | defined only; a full cloud training was not authorized |
| Lakebase | **NOT PROVISIONED** | by decision; the app uses SQLite |
| Local backup demonstration | **PASS** | this is currently the primary way to present |

Details: [FINAL_TEST_RESULTS.md](FINAL_TEST_RESULTS.md),
[DATABRICKS_INTEGRATION_REPORT.md](DATABRICKS_INTEGRATION_REPORT.md), [FINAL_DEMO_GUIDE.md](FINAL_DEMO_GUIDE.md),
[TECHNICAL_EVIDENCE.md](TECHNICAL_EVIDENCE.md).

## Addresses

- Local application: `http://127.0.0.1:8787`
- Databricks App: `https://forewind-7474658283989058.aws.databricksapps.com` — **exists but serves no code yet**
- LLM endpoint: `databricks-claude-sonnet-5-5` on `https://diggibyte.databricks.com`
- Unity Catalog: `team_skf.forewind`
- MLflow run: experiment `1876187173050491`, run `47935c9c6a83418693639aaaed843f97`

## The one open blocker

The app `forewind` was created by christian@busch-peine.de. Our deploying login (yali@busch-peine.de) may view it
but not manage it. Christian or a workspace admin adds *Can manage* for that login (Compute → Apps → forewind →
Permissions). Then:

```
tools\databricks-cli\databricks.exe bundle deploy -t dev -p rotoriq
tools\databricks-cli\databricks.exe bundle run forewind_app -t dev -p rotoriq
```

After that, check before relying on it: the app logs, `/api/readiness`, the UI, one assistant question, Auto
Yellow, Auto Red. The first start on the Apps runtime has never been observed; allow time for it and do not plan
to do it minutes before presenting.

## Startup tomorrow

```
cd /d "D:\con_proj\cgx\full working"
python scripts\forewind.py start-all
python scripts\forewind.py demo-check
python scripts\check_llm.py --full
```

Close any copy of the app started before this evening first. Then follow
[FINAL_DEMO_GUIDE.md](FINAL_DEMO_GUIDE.md).

`.env` must contain `DATABRICKS_HOST`, `DATABRICKS_TOKEN`, `LLM_ENDPOINT` and
`DATABRICKS_WORKSPACE_ID=7474658283989058`. It is git-ignored and is not uploaded to Databricks.

## What is real and what is not

| | |
|---|---|
| Real historical data | CARE to Compare SCADA records, replayed |
| Trained model output | expected values, residuals, risk index, alert levels, advisory levels |
| Fixed rules | window eligibility and ranking, technician ranking, dispatch gate, safety gate, task states |
| Real LLM inference | Claude Sonnet 5.5 answers and tool calls (when the endpoint is reachable) |
| Simulated | technicians, locations, calls, answers, prices, costs, the maintenance outcome |

## Limitations to state openly

- Not production-ready. Bearing detection rests on six labelled events; no untouched data confirms it.
- Lead times (860 h; 425 h and 137 h) are measured to the end of the dataset's label window. They are not an
  independently verified failure prediction.
- At the alert rows of both demo events the leading bearing channel reads colder than expected. The detector
  reports a persistent statistical deviation, not a diagnosis.
- No remaining-useful-life estimate and no calibrated failure probability exist; the risk index is a score.
- Financial "savings" compare against an assumed failure cost. They are not achieved savings.
- The Databricks tables cover the three demo events, and their model outputs were computed locally.
- Only one model is registered in Unity Catalog; the app loads models from verified files, not from the registry.
- On Databricks the app would keep its state in SQLite on local disk: lost on restart.
- The deployed app would run with the demo role switcher: any signed-in workspace user can act as any role.
- Assistant answers take 5 to 17 seconds.
- A local connection reset was seen for `Connection: close` requests with large responses on this Windows
  machine; browsers were not affected. Its server-side cause was not established.

## Changes made to the workspace

Created in `team_skf.forewind`: one volume, four tables, one registered model. Created under the user's own
folder: one MLflow experiment and run, the bundle files, the job definition `forewind-training` (never run).
Started: the team SQL warehouse, briefly. No other team's resource was touched, and the `forewind` app is unchanged.

## Rollback

`git checkout phase3-hackathon-readiness` returns to the state before the rename and this integration work.
Nothing was pushed.
