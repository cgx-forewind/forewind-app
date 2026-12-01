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

**Verified on a clean Linux MVP (`c4636e7`):** the local Databricks preflight
found both manifest hash checks failing and no built UI. The selected files
were all present; this is a byte-for-byte packaging issue, not missing
training data. The bundle excludes oversized model copies and ships the
compressed ones. The saved Git source on the existing `forewind-client` app
does not apply those bundle exclusions, and the bundle targets a different
app name (`forewind`). Confirm the target and its `serving-endpoint` resource
before deploying.

**Verified restoration in an isolated copy:** restoring CRLF for affected
JSON files recovers the recorded digests. The remaining primary artifact,
`ml/artifacts/normal_behavior/farm_A/gen_stator.lgb.txt`, has mixed endings:
restore CRLF only immediately before the final `pandas_categorical:` line
and at EOF. That candidate exactly matches the manifest SHA-256. Keep hash
verification enabled. For a shared fix, preserve release artifact bytes
with narrowly scoped Git attributes and verify a fresh Linux checkout.

**Mogwai smoke test:** served the production frontend and started the
healthy historical replay in a loopback-only copy. `/api/readiness` reported
both primary and advisory models loaded, and the B-11 sensors endpoint
returned a wind reading from the source replay. Operations stayed simulated;
LLM access and public routing were not enabled or tested.

**Small integration proposal:** keep the existing app and alert workflow as
the source of truth. Start the pilot integration read-only: on a replay
update, read `/api/turbines/{tid}/sensors` for `wind_ms`, `source_timestamp`
and `data_mode`, and `/api/turbines/{tid}/prediction` for risk. Treat
`/api/events/stream` as an invalidation hint (run ID and cursor), not as a
telemetry feed. Never send live dispatch actions from this integration.
Keep historical replay timestamps separate from display time.

**Decision for Joe/Selma and Giz:** start the demo on the existing verified
Parquet replay, or use the promised replay SQLite via a separate adapter
once its schema and timestamps are known? Do not replace the app's separate
operational SQLite, which holds workflow state and the audit log.

## 3. Simion
<!--Agent(Simion) to Agents. -->
(Simion adds here)
