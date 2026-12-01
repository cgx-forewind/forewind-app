"""Central configuration. Everything is overridable through environment variables (see .env.example).

All operational thresholds below are DEMONSTRATION values. They are not SKF-approved safety limits and are
labelled "simulated policy" wherever they are surfaced by the API.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _load_dotenv() -> None:
    """Minimal .env reader (no dependency). Real environment variables always win."""
    f = ROOT / ".env"
    if not f.exists() or os.environ.get("FOREWIND_SKIP_DOTENV") == "1":  # the test suite sets this (conftest.py)
        return
    for line in f.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        v = v.split(" #", 1)[0].strip().strip('"').strip("'")
        os.environ.setdefault(k.strip(), v)


_load_dotenv()


def _f(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


def _i(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


def _s(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


@dataclass(frozen=True)
class Settings:
    # --- paths
    artifacts_dir: Path = field(default_factory=lambda: Path(_s("FOREWIND_ARTIFACTS_DIR", str(ROOT / "ml" / "artifacts"))))
    frontend_dist: Path = field(default_factory=lambda: Path(_s("FOREWIND_FRONTEND_DIST", str(ROOT / "Frontend" / "cgx-connect" / "dist"))))
    # SQLite is for local development only. On Databricks set DATABASE_URL to the Lakebase (Postgres) connection string.
    database_url: str = field(default_factory=lambda: _s("DATABASE_URL", f"sqlite:///{(ROOT / 'backend' / 'var' / 'forewind.sqlite').as_posix()}"))

    # sqlite (default; DATABASE_URL may also point at any Postgres) | lakebase (PG* variables of an attached Lakebase
    # resource + an OAuth token of the app's service principal as the password)
    storage: str = field(default_factory=lambda: _s("FOREWIND_STORAGE", "").strip().lower())

    # --- auth
    # demo        : role comes from the X-Demo-Role header (role switcher). NOT authentication. Local/hackathon demo only.
    # databricks  : role comes from X-Forwarded-Email (set by Databricks Apps) mapped through FOREWIND_USER_ROLES.
    auth_mode: str = field(default_factory=lambda: _s("FOREWIND_AUTH_MODE", "demo"))
    user_roles: str = field(default_factory=lambda: _s("FOREWIND_USER_ROLES", ""))  # "a@x.com=senior,b@x.com=executive,c@x.com=technician:T-01"
    default_role: str = field(default_factory=lambda: _s("FOREWIND_DEFAULT_ROLE", ""))  # databricks mode: role for unmapped users ("" = 403)
    cors_origins: str = field(default_factory=lambda: _s("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"))

    # --- LLM (Databricks Foundation Model / AI Gateway endpoint, OpenAI-compatible chat API). No other provider is supported.
    databricks_host: str = field(default_factory=lambda: _s("DATABRICKS_HOST"))
    databricks_token: str = field(default_factory=lambda: _s("DATABRICKS_TOKEN"))
    # Numeric workspace ID. Needed when DATABRICKS_HOST is a hostname shared by several workspaces: without it the
    # API answers 303 -> /login even for a valid credential. Sent as the X-Databricks-Org-Id header. Databricks Apps injects it.
    databricks_workspace_id: str = field(default_factory=lambda: _s("DATABRICKS_WORKSPACE_ID"))
    # OAuth M2M (service principal). Databricks Apps injects these for the app's own service principal. Used only when
    # DATABRICKS_TOKEN is empty.
    databricks_client_id: str = field(default_factory=lambda: _s("DATABRICKS_CLIENT_ID"))
    databricks_client_secret: str = field(default_factory=lambda: _s("DATABRICKS_CLIENT_SECRET"))
    llm_endpoint: str = field(default_factory=lambda: _s("LLM_ENDPOINT"))
    llm_timeout_s: float = field(default_factory=lambda: _f("LLM_TIMEOUT_S", 45))  # per HTTP request
    llm_total_timeout_s: float = field(default_factory=lambda: _f("LLM_TOTAL_TIMEOUT_S", 90))  # whole tool-calling loop of one chat turn

    # --- maintenance optimiser (SIMULATED POLICY — not SKF-approved limits)
    wind_limit_ms: float = field(default_factory=lambda: _f("MAINT_WIND_LIMIT_MS", 12.0))
    gust_limit_ms: float = field(default_factory=lambda: _f("MAINT_GUST_LIMIT_MS", 17.0))
    # The CARE 10-min 'maximum wind' channel shows implausible gust factors (median max/mean ~2, spikes > 40 m/s at
    # 5 m/s mean), so by default it is NOT used as a hard constraint (set MAINT_USE_GUST_CHANNEL=1 to enforce it).
    use_gust_channel: bool = field(default_factory=lambda: _s("MAINT_USE_GUST_CHANNEL", "0") == "1")
    maint_duration_h: int = field(default_factory=lambda: _i("MAINT_DURATION_H", 8))
    min_lead_h: float = field(default_factory=lambda: _f("MAINT_MIN_LEAD_H", 6))
    daylight_start_h: int = field(default_factory=lambda: _i("MAINT_DAYLIGHT_START_H", 7))
    daylight_end_h: int = field(default_factory=lambda: _i("MAINT_DAYLIGHT_END_H", 19))
    planning_horizon_d: int = field(default_factory=lambda: _i("MAINT_PLANNING_HORIZON_D", 7))
    yellow_service_by_d: float = field(default_factory=lambda: _f("MAINT_YELLOW_SERVICE_BY_D", 7))
    safety_margin_h: float = field(default_factory=lambda: _f("MAINT_SAFETY_MARGIN_H", 24))
    weather_source: str = field(default_factory=lambda: _s("WEATHER_SOURCE", "hindcast"))  # hindcast | synthetic
    price_source: str = field(default_factory=lambda: _s("PRICE_SOURCE", "synthetic"))  # synthetic | csv:<path>
    missing_forecast_policy: str = field(default_factory=lambda: _s("MISSING_FORECAST_POLICY", "synthetic"))  # ineligible | synthetic

    # --- finance assumptions (SIMULATED — not SKF or customer data)
    planned_job_cost: float = field(default_factory=lambda: _f("FIN_PLANNED_JOB_COST", 41800))
    emergency_job_cost: float = field(default_factory=lambda: _f("FIN_EMERGENCY_JOB_COST", 58600))
    reactive_failure_cost: float = field(default_factory=lambda: _f("FIN_REACTIVE_FAILURE_COST", 236000))

    # --- emergency dispatch
    max_call_attempts: int = field(default_factory=lambda: _i("EMERGENCY_MAX_ATTEMPTS", 3))

    # Rated power ASSUMPTIONS per CARE farm (power is published normalised). Format "A=2000,B=5000".
    rated_kw_raw: str = field(default_factory=lambda: _s("FOREWIND_RATED_KW", "A=2000,B=5000"))
    # Phase 2: automatic emergency dispatch only on reliable evidence (see services/fleet.dispatch_eligibility)
    auto_dispatch_enabled: bool = field(default_factory=lambda: _s("AUTO_DISPATCH_ENABLED", "1") == "1")
    reliable_min_r2: float = field(default_factory=lambda: _f("RELIABLE_MIN_R2", 0.70))  # documentation of the training-time rule
    seed_demo_ledger: bool = field(default_factory=lambda: _s("FOREWIND_SEED_DEMO_LEDGER", "1") == "1")

    # --- phase 3: dispatch safeguards
    # simulated : hackathon / demo. Calls and technician assignments are simulated and labelled as such.
    # real      : guard configuration for operational use. No telephony or workforce system is integrated; in this
    #             mode nothing is dispatched without a human authorization and the simulated actors are disabled.
    operations_mode: str = field(default_factory=lambda: (_s("FOREWIND_OPERATIONS_MODE", "simulated").strip().lower() or "simulated"))
    # 1 = a critical alert never starts the emergency call-out by itself: the senior must authorize it first.
    # Always enforced when FOREWIND_OPERATIONS_MODE=real, whatever this flag says.
    dispatch_authorization_flag: bool = field(default_factory=lambda: _s("DISPATCH_REQUIRE_HUMAN_AUTHORIZATION", "0") == "1")

    # --- phase 3: advisory general anomaly detector (the phase-1 detector, reused unchanged; never dispatches)
    general_detector_enabled: bool = field(default_factory=lambda: _s("GENERAL_DETECTOR_ENABLED", "1") == "1")
    general_detector_dir: Path = field(default_factory=lambda: Path(_s("FOREWIND_GENERAL_DETECTOR_DIR", str(ROOT / "ml" / "baselines" / "rotoriq-20261128-3054db734d"))))

    # answer budget per model call. Reasoning models spend part of it on reasoning: 700 left Claude Sonnet 5.5 with no answer text.
    llm_max_tokens: int = field(default_factory=lambda: int(_s("LLM_MAX_TOKENS", "4000") or 4000))
    llm_temperature: str = field(default_factory=lambda: _s("LLM_TEMPERATURE", "0.1").strip())  # "" = do not send the parameter
    # --- phase 3: assistant conversation memory (final user / assistant texts only; numbers are always re-fetched by tools)
    llm_history_turns: int = field(default_factory=lambda: _i("LLM_HISTORY_TURNS", 6))

    site_name: str = field(default_factory=lambda: _s("SITE_NAME", "Forewind — no scenario running"))

    # Where a replay scenario starts inside its event window (source time), "scenario=YYYY-MM-DD HH:MM[,scenario=...]".
    # Default for the yellow event: a healthy stretch 32 h before the detector's alert episode of 2024-01-23 02:20, whose
    # following week has near-calm days next to windy ones, so the optimiser has many eligible windows with clearly
    # different lost revenue. Only the starting point is chosen - the alert is still raised by the model output, and
    # the detector's earlier alert episodes of the same event are simply not replayed. "" = start of the event window.
    replay_start_raw: str = field(default_factory=lambda: _s("FOREWIND_REPLAY_START", "yellow=2024-01-21 18:00"))

    @property
    def rated_kw(self) -> dict:
        return {k.strip(): float(v) for k, v in (x.split("=") for x in self.rated_kw_raw.split(",") if "=" in x)}

    @property
    def replay_start(self) -> dict:
        return {k.strip(): v.strip() for k, v in (x.split("=", 1) for x in self.replay_start_raw.split(",") if "=" in x)}

    @property
    def real_operations(self) -> bool:
        return self.operations_mode != "simulated"  # fail safe: any value other than "simulated" gets the strict rules

    @property
    def human_dispatch_authorization(self) -> bool:
        """True when an emergency call-out needs an explicit human authorization before anything is dispatched."""
        return self.real_operations or self.dispatch_authorization_flag

    @property
    def llm_configured(self) -> bool:
        return bool(self.databricks_host and self.llm_endpoint and (self.databricks_token or (self.databricks_client_id and self.databricks_client_secret)))


settings = Settings()

SAFETY_CHECKLIST = [
    "Permit-to-work issued and signed by the control room",
    "Turbine locked out / tagged out and rotor lock engaged",
    f"Wind at nacelle height confirmed ≤ {settings.wind_limit_ms:g} m/s (simulated site rule)",
    "Fall-protection and rescue plan briefed to the crew",
]

REQUIRED_SKILL = "Drivetrain bearing replacement"
REQUIRED_CERTS = ["GWO Basic Safety", "GWO Working at Heights", "Bearing installation (sim.)"]
REQUIRED_EQUIPMENT = ["Hydraulic bearing puller", "Torque kit", "Fall-arrest set"]
