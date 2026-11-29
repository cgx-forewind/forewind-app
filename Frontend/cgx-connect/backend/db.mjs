// DATABASE PLACEHOLDER — replace the bodies with real queries (see db/schema.sql).
// Connect with your driver of choice, e.g.
//   Postgres / Lakebase:  import pg from "pg";  const pool = new pg.Pool({ connectionString: process.env.DATABASE_URL });
//   Databricks SQL:       import { DBSQLClient } from "@databricks/sql";  (DATABRICKS_SERVER_HOSTNAME, DATABRICKS_HTTP_PATH, DATABRICKS_TOKEN)
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";

const sample = process.env.BACKEND_SAMPLE === "1";
const notImpl = (what) => Object.assign(new Error(`${what}: not implemented — wire it in backend/db.mjs`), { status: 501 });
const EMPTY = {
  site: { name: process.env.SITE_NAME ?? "Your site" }, serverTime: 0, dataAgeMin: 0, me: { role: "senior" },
  fleet: [], predictions: {}, technicians: [], events: [], windows: [], selectedWindowId: null, approval: "none", candidates: [], selectionNote: "",
  assignment: null, call: null, notices: [], jobs: [],
  finance: { realized: { spend: 0, avoided: 0, savings: 0, lostRevenue: 0, plannedSpend: 0, reactiveSpend: 0, prevented: 0, predicted: 0, plannedJobs: 0, reactiveJobs: 0, programCost: 0, roi: 0 },
    projected: { pendingSavings: 0, exposure: 0, upcomingCost: 0, upcomingLost: 0, openJobs: 0 }, monthly: [], assumptions: { reactiveFailureCost: 0, plannedJobCost: 0, emergencyJobCost: 0 } },
  scenario: { kind: "none", turbineId: null, phase: "idle" }, upcomingTasks: [], safetyChecklist: [], activity: [],
};

/** TODO(db): assemble the Snapshot from tables. Scope by `user`: role from your IdP/group, techId via technicians.user_email. */
export async function loadSnapshot(user) {
  if (!sample) return { ...EMPTY, serverTime: Date.now() };
  const s = JSON.parse(await readFile(fileURLToPath(new URL("./sample/snapshot.sample.json", import.meta.url)), "utf8"));
  const role = process.env.SAMPLE_ROLE ?? "senior"; // senior | executive | technician
  return { ...s, serverTime: Date.now(), me: role === "technician" ? { role, techId: "T-01", name: "Sample Tech" } : { role } };
}
/** TODO(db): SELECT from sensor_readings JOIN predictions (expected_temp_c, residual_c) for the last `hours`. Return TelemetryPoint[] (src/types.ts). */
export async function loadTelemetry(turbineId, hours) {
  if (!sample) return [];
  const now = Date.now(), n = Math.min(hours, 96);
  return Array.from({ length: n }, (_, i) => {
    const ts = now - (n - 1 - i) * 3600e3, temp = 62 + Math.sin(i / 7) * 2 + (turbineId === "WT-02" ? i * 0.12 : 0), expected = 62 + Math.sin(i / 7) * 2;
    return { i, ts, label: new Date(ts).toISOString().slice(5, 13).replace("T", " "), temp, expected, residual: temp - expected, vibration: 2.1 + (turbineId === "WT-02" ? i * 0.02 : 0), rpm: 14, power: 1800, ambient: 9, wind: 8, anomaly: 0.1, risk: 0.1, riskLo: 0.05, riskHi: 0.2 };
  });
}
/** TODO(db): maintenance_history, incidents, prediction-vs-observed, KPIs, 14-day trend. */
export async function loadReports() {
  return { history: [], incidents: [], predVsObs: [], performance: [], trend: [] };
}
// ---- commands: validate the state transition, write, append an engine_events row. Throw {status:409} on illegal moves.
export async function approvePlan(windowId, user) { if (!sample) throw notImpl("approvePlan"); }
export async function rejectPlan(reason, user) { if (!sample) throw notImpl("rejectPlan"); }
export async function acceptAssignment(id, user) { if (!sample) throw notImpl("acceptAssignment"); }
export async function declineAssignment(id, reason, user) { if (!sample) throw notImpl("declineAssignment"); }
/** MUST refuse status "in_progress" unless clearance_confirmations covers every safety_checklist_items row. */
export async function advanceAssignment(id, status, clearance, user) { if (!sample) throw notImpl("advanceAssignment"); }
export async function completeAssignment(id, { notes, findings }, user) { if (!sample) throw notImpl("completeAssignment"); }
export async function respondToCall(action, user) { if (!sample) throw notImpl("respondToCall"); }
export async function markNoticeRead(id, user) { if (!sample) throw notImpl("markNoticeRead"); }
