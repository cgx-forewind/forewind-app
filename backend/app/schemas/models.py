"""Pydantic request / response schemas (OpenAPI is generated from these)."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class ErrorResponse(BaseModel):
    error: str


class PredictionResponse(BaseModel):
    """Spec §28 contract. Unsupported outputs stay null (never fabricated)."""
    model_config = {"extra": "allow", "protected_namespaces": ()}
    turbine_id: str
    timestamp: int | None
    model_version: str | None
    data_source: str
    data_mode: Literal["historical_replay", "live", "real_historical", "synthetic", "unavailable"]
    measured_temperature: float | None
    expected_temperature: float | None
    temperature_residual: float | None
    anomaly_score: float | None
    risk_index: float | None
    risk_level: Literal["green", "yellow", "red"] | None
    failure_probability: float | None
    failure_horizon_days: float | None
    remaining_useful_life_days: float | None
    prediction_uncertainty: float | None
    contributing_features: list[dict[str, Any]]
    limitations: list[str]
    recommended_action: str | None


class OptimizeRequest(BaseModel):
    turbine_id: str = Field(pattern=r"^[A-Z]-\d{2}$")


class ApproveRequest(BaseModel):
    window_id: str | None = Field(default=None, max_length=40)


class RejectRequest(BaseModel):
    reason: str = Field(default="", max_length=500)


class RespondRequest(BaseModel):
    action: Literal["accept", "decline"]
    reason: str = Field(default="", max_length=300)


class TransitionRequest(BaseModel):
    to: Literal["travelling", "arrived", "cleared", "in_progress"]
    clearance: list[bool] | None = Field(default=None, max_length=20)


class CompleteRequest(BaseModel):
    notes: str = Field(min_length=3, max_length=2000)
    findings: str = Field(min_length=3, max_length=2000)


class CallRespondRequest(BaseModel):
    action: Literal["accept", "decline", "timeout"]


class AvailabilityRequest(BaseModel):
    status: Literal["available", "busy", "off_shift"]
    technician_id: str | None = Field(default=None, max_length=10)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    turbine_id: str | None = Field(default=None, max_length=10)
    reset: bool = Field(default=False, description="forget this user's earlier turns before answering")


class DispatchDecision(BaseModel):
    decision: Literal["authorize", "decline"]
    reason: str = Field(default="", max_length=300)


class ReportRequest(BaseModel):
    kind: Literal["ops", "maint", "inc", "perf", "executive", "maintenance_summary"] = "ops"
    turbine_id: str | None = Field(default=None, pattern=r"^[A-Z]-\d{2}$")


class DemoStart(BaseModel):
    scenario_id: str = Field(max_length=40)


class DemoAdvance(BaseModel):
    hours: float | None = Field(default=None, gt=0, le=24 * 60)
    until: Literal["yellow", "red"] | None = None
    simulate: str | None = Field(default=None, max_length=30, description="simulated human action, e.g. tech_accept, call_decline")
    run_script: bool = False


# ---- legacy frontend contract (/api/engine/*)
class LegacyApprove(BaseModel):
    windowId: str | None = None


class LegacyReject(BaseModel):
    reason: str | None = ""


class LegacyAdvance(BaseModel):
    status: str
    clearance: list[bool] | None = None


class LegacyComplete(BaseModel):
    notes: str = ""
    findings: str = ""


class LegacyCall(BaseModel):
    action: Literal["accept", "decline", "timeout"]


class LegacyAssistant(BaseModel):
    role: str | None = None  # ignored: the role always comes from the authenticated identity
    message: str = Field(min_length=1, max_length=2000)
    turbineId: str | None = None
