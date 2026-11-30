/**
 * Backend contract. These DTOs are what GET /snapshot (and friends) must return.
 * Mirrors backend/openapi.yaml and backend/db/schema.sql — change all three together.
 */
import type { Assignment, CallState, Candidate, EngineEvent, Job, MaintWindow, Notice, Prediction, Technician, TurbineView, TelemetryPoint } from "@/types";
import type { FinanceSummary } from "@/engine/finance";

export type Phase = "idle" | "degrading" | "alert" | "proposed" | "approved" | "assigned" | "underway" | "completed" | "escalated" | "calling";

export interface Snapshot {
  site: { name: string };
  serverTime: number; // epoch ms
  dataAgeMin: number; // freshness of newest sensor reading
  me: { role: "senior" | "executive" | "technician"; techId?: string; name?: string; demoAuth?: boolean };
  fleet: TurbineView[]; // x,y = 0-100 normalised map coordinates
  predictions: Record<string, Prediction>;
  technicians: Technician[];
  events: EngineEvent[];
  windows: MaintWindow[];
  selectedWindowId: string | null;
  approval: "none" | "pending" | "approved" | "rejected";
  candidates: Candidate[];
  selectionNote: string;
  assignment: Assignment | null; // scoped by the backend to the signed-in technician
  call: CallState | null;
  notices: Notice[];
  jobs: Job[];
  finance: FinanceSummary;
  scenario: { kind: "none" | "yellow" | "red"; turbineId: string | null; phase: Phase };
  upcomingTasks: { id: string; turbineId: string; action: string; at: number; priority: string }[];
  safetyChecklist: string[];
  activity: { id: string; ts: number; text: string }[];
  /** Where the sensor data comes from and which parts are simulated (shown in the UI). */
  dataMode?: DataMode;
  modelStatus?: { loaded: boolean; version: string | null; error: string | null };
  /** Advisory-only output of the general anomaly detector (senior only). Never leads to dispatch. */
  advisories?: Advisory[];
  /** Human authorization of an emergency call-out (present only when the configuration requires it). */
  dispatchAuthorization?: DispatchAuthorization | null;
  operations?: { mode: string; humanDispatchAuthorization: boolean; callsSimulated: boolean; assignmentsSimulated: boolean; label: string };
}

export interface Advisory {
  id: string;
  turbine_id: string;
  tier: "informational" | "senior_review";
  status: "open" | "acknowledged";
  raised_at: number;
  source_timestamp: string;
  detail: { detector?: string; model_version?: string; leading_channel_label?: string | null; leading_component?: string | null; leading_channel_is_bearing?: boolean;
    primary_bearing_detector_level?: string | null; relation_to_bearing_pathway?: string };
  note: string;
}

export interface DispatchAuthorization {
  alertId: string;
  turbineId: string;
  status: "pending" | "authorized" | "declined";
  decidedBy?: string | null;
  canDecide: boolean;
}

export interface DataMode {
  mode: "historical_replay" | "live" | "real_historical" | "synthetic" | "unavailable";
  label: string;
  detail?: string;
  source?: string;
  scenarioId?: string;
  eventId?: number;
  sourceCursor?: string;
  sourceStart?: string;
  sourceEnd?: string;
  progress?: number;
  atEnd?: boolean;
  careLabel?: string;
  careDescription?: string | null;
  partition?: string;
  focusTurbineId?: string;
  simulated?: string[];
}

export interface DemoScenario {
  id: string;
  title: string;
  kind: "sensor_replay" | "workflow_variant";
  available: boolean;
  reason?: string | null;
  care_description?: string | null;
  event_id?: number;
  focus_turbine_id?: string;
  partition?: string;
}

export interface GeneratedReport {
  id: string;
  title: string;
  created_at: number;
  body: string;
}

export interface ReportsPayload {
  history: { id: string; turbineId: string; date: number; type: "Planned" | "Reactive" | "Inspection"; action: string; durationH: number; tech: string; cost: number; outcome: string }[];
  incidents: { id: string; turbineId: string; date: number; severity: string; summary: string; resolved: boolean }[];
  predVsObs: { turbineId: string; predicted: number | null; observed: string; errorDays: number | null; result: string }[];
  performance: { label: string; value: string }[];
  trend: { day: string; residual: number | null; vibration: number | null }[];
  notes?: Record<string, string>;
}

export type { TelemetryPoint };
export const EMPTY_FINANCE: FinanceSummary = {
  realized: { spend: 0, avoided: 0, savings: 0, lostRevenue: 0, plannedSpend: 0, reactiveSpend: 0, prevented: 0, predicted: 0, plannedJobs: 0, reactiveJobs: 0, programCost: 0, roi: 0 },
  projected: { pendingSavings: 0, exposure: 0, upcomingCost: 0, upcomingLost: 0, openJobs: 0 },
  monthly: [],
  assumptions: { reactiveFailureCost: 0, plannedJobCost: 0, emergencyJobCost: 0 },
};
