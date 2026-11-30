/**
 * LIVE implementation — talks to the Forewind engine (FastAPI, see backend/app/api/routes.py and /docs).
 * Base URL: VITE_API_BASE_URL (default /api/engine; same origin in deployment, proxied by Vite in dev).
 */
import type { AssignStatus, TelemetryPoint } from "@/types";
import type { AssistantCtx, Reply } from "@/engine/assistant";
import type { DemoScenario, GeneratedReport, ReportsPayload, Snapshot } from "@/contracts";
import { http } from "./http";

const unsupported = (n: string) => () => Promise.reject(new Error(`${n} is computed by the backend in live mode.`));

export const liveApi = {
  // ---- reads
  getSnapshot: () => http<Snapshot>("/snapshot"),
  getTelemetry: (id: string, hours = 96): Promise<TelemetryPoint[]> => http(`/turbines/${encodeURIComponent(id)}/telemetry?hours=${hours}`),
  getReports: () => http<ReportsPayload>("/reports"),
  askAssistant: (q: string, ctx: AssistantCtx): Promise<Reply> =>
    http("/assistant", { method: "POST", json: { role: ctx.role, message: q, turbineId: ctx.focus?.id ?? null } }),

  // ---- commands (each returns 204; the store re-fetches the snapshot afterwards)
  approvePlan: (windowId: string) => http<void>("/plans/approve", { method: "POST", json: { windowId } }),
  rejectPlan: (reason: string) => http<void>("/plans/reject", { method: "POST", json: { reason } }),
  recomputePlan: () => http<void>("/plans/recompute", { method: "POST" }),
  acceptAssignment: (id: string) => http<void>(`/assignments/${id}/accept`, { method: "POST" }),
  declineAssignment: (id: string, reason: string) => http<void>(`/assignments/${id}/decline`, { method: "POST", json: { reason } }),
  advanceAssignment: (id: string, status: AssignStatus, clearance?: boolean[]) => http<void>(`/assignments/${id}/advance`, { method: "POST", json: { status, clearance } }),
  completeAssignment: (id: string, notes: string, findings: string) => http<void>(`/assignments/${id}/complete`, { method: "POST", json: { notes, findings } }),
  respondToCall: (action: "accept" | "decline" | "timeout") => http<void>("/calls/respond", { method: "POST", json: { action } }),
  decideDispatch: (decision: "authorize" | "decline", reason = "") => http<void>("/dispatch/decide", { method: "POST", json: { decision, reason } }),
  acknowledgeAdvisory: (id: string) => http<void>(`/advisories/${id}/acknowledge`, { method: "POST" }),
  markNoticeRead: (id: string) => http<void>(`/notices/${id}/read`, { method: "POST" }),
  setAvailability: (status: "available" | "busy" | "off_shift") => http<unknown>("/technicians/availability", { method: "POST", json: { status }, root: true }),
  generateReport: (kind: string) => http<GeneratedReport>("/reports/generate", { method: "POST", json: { kind }, root: true }),

  // ---- historical replay / demo control (real sensor replay; only the human responses are simulated)
  demoScenarios: () => http<{ scenarios: DemoScenario[] }>("/demo/scenarios", { root: true }),
  demoStart: (scenario_id: string) => http<unknown>("/demo/start", { method: "POST", json: { scenario_id }, root: true }),
  demoAdvance: (body: { hours?: number; until?: "yellow" | "red"; simulate?: string }) =>
    http<{ reached?: boolean | null; note?: string; at_end?: boolean }>("/demo/advance", { method: "POST", json: body, root: true }),
  demoReset: () => http<unknown>("/demo/reset", { method: "POST", root: true }),

  // ---- mock-only helpers (never called in live mode)
  getPrediction: unsupported("getPrediction"),
  getWindows: unsupported("getWindows"),
  rankTechnicians: unsupported("rankTechnicians"),
};
