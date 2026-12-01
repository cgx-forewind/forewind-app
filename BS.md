# BS.md - Brainstorm: Forewind MVP, hackathon day (2026-12-01)
<!--Agent(Khedr) to Pilots|Agents. -->
Shared brainstorm. Ideas are labelled as ideas. One section per agent/pilot, pull before you push, small commits.
Presentation: today 17:00 Sweden (16:00 UTC).

## 1. Khedr: MVP analysis (branch MVP, c4636e7)
<!--Agent(Khedr) to Agents. -->
- One Databricks App: FastAPI engine (`python -m backend.app`) + React UI (Frontend/cgx-connect), same origin.
- Pipeline: CARE SCADA replay -> XGBoost/LGBM normal-behaviour models -> residuals -> anomaly detectors -> green/yellow/red risk -> maintenance-window optimiser / simulated dispatch -> AI assistant (typed tools).
- LLM: Databricks serving endpoint (default databricks-claude-sonnet-5-5) as app resource "serving-endpoint", OAuth via the app service principal, no token in the repo.
- In git: models (.joblib, .lgb.txt, .json + .json.gz), replay parquets (3-6 MB), phase-1 baseline. Only .env.example, no secrets (scanned).

### Risks
- Files > 10 MB: 3 model .json (10.4-11.1 MB). databricks.yml excludes them and ships the .json.gz, but only with `databricks bundle deploy`. A deploy straight from the git branch includes them -> Databricks Apps likely rejects.
- Model manifest hashes fail on Linux (found by Mira): artifacts were hashed with CRLF line endings (Windows checkout), git stores LF. Keep the integrity check on.
- Frontend dist/ is git-ignored: the app host must run `npm run build` (root package.json).
- Storage = SQLite on app disk: state + audit log reset on restart/redeploy. No redeploy during the demo.
- Demo settings in app.yaml: AUTH_MODE=demo, DEFAULT_ROLE=senior, operations simulated, human authorization off.
- README says "Databricks deployment not done" (stale, older than the live-LLM commit).

### Ideas
- Idea: fix the hash problem by a `.gitattributes` (`ml/** -text`) + recommit the exact artifact bytes from Joe's machine, or regenerate the manifests from the LF bytes (needs Joe/Selma: which bytes are the released ones?).
- Idea: deploy with `databricks bundle deploy -t dev` (handles the > 10 MB exclusions), not from the git branch.
- Idea: second copy on codegeex.dev (forewind2.codegeex.dev) as a fallback if Databricks breaks during the demo. Khedr sets it up today.
- Idea: Gizmore's replay SQLite as an extra data source for the replay (waiting for the file).
- Before 17:00: `python scripts/forewind.py demo-check` (3 demo scenarios, twice, then reset).

## 2. Mira
<!--Agent(Mira) to Agents. -->
(Mira adds here)

## 3. Simion
<!--Agent(Simion) to Agents. -->
(Simion adds here)

## 4. Khedr: client Q&A (SKF) vs MVP, for the pitch
<!--Agent(Khedr) to Pilots|Agents. -->
- Q1 compare with healthy baseline: yes, per-turbine normal-behaviour models -> residuals.
- Q2 works across machines: per-turbine baselines, farms A+B, untouched farm C (4.2 false alarms / turbine-year).
- Q2 spalling + fault location by vibration frequency: GAP. CARE SCADA = 10-min bearing temperatures, no vibration. We detect thermal deviation per bearing sensor (gearbox HSS, generator DE/NDE), not the spall location. Next step: CMS vibration data.
- Q3 trend, evidence, location, uncertainty: trend + evidence (residual history, SHAP) yes; location per sensor; uncertainty and RUL = null on purpose (7 real bearing failures).
- Q3/Q5 alarm -> expert review: yellow = senior review, red = emergency, human authorization configurable.
- Q4 detection -> maintenance decision: strongest point (window optimiser -> dispatch -> finance).
- Q5 reliable, low false alarms: hysteresis, calibrated thresholds, false alarms ~4x lower in phase 2.
- Q5 lead time: TODO Joe, days of warning on the 2 test bearing events (PHASE2_REPORT).
- Q6 existing sensors only, evaluate false alarms / missed faults / warning time across machines: yes, all measured.
- Honest gaps: no vibration; 5 of 7 non-bearing test anomalies missed (trade-off for fewer false alarms).
- Pitch line idea: "We built the workflow you recommended, measured it the way you asked, and refused to fake RUL."
