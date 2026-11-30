"""Register of every ASSUMED or SIMULATED input behind the financial and safety figures, and the configurable
electricity-price source. Nothing here is a verified turbine specification, market price, weather forecast or SKF
limit; each entry names the environment variable that overrides it.
"""
from __future__ import annotations

import csv
from datetime import datetime, timezone
from pathlib import Path

from ..config import settings
from ..intelligence.maintenance_optimizer import synthetic_price_eur_mwh

_RATED_NOTES = {
    "A": "assumption: 2 MW class (CARE publishes Farm A power normalised by an undisclosed rated power)",
    "B": "PLACEHOLDER - not a verified turbine specification (the rated power of the Farm B turbines is not published)",
}


def price_fn():
    """(function ts_ms -> EUR/MWh, source label). PRICE_SOURCE=csv:<path> reads a file with either
    `timestamp,eur_mwh` (ISO 8601, matched by hour) or `hour_of_day,eur_mwh` (24 rows). Hours missing from a
    timestamp file fall back to that file's hour-of-day mean, never silently to the synthetic curve."""
    src = settings.price_source
    if not src.startswith("csv:"):
        return synthetic_price_eur_mwh, "synthetic"
    path = Path(src[4:])
    by_ts, by_hod = {}, {}
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            v = float(row["eur_mwh"])
            if row.get("timestamp"):
                t = datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00"))
                t = t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)
                by_ts[int(t.timestamp() // 3600)] = v
                by_hod.setdefault(t.hour, []).append(v)
            else:
                by_hod.setdefault(int(row["hour_of_day"]) % 24, []).append(v)
    hod = {h: sum(v) / len(v) for h, v in by_hod.items()}
    if not hod:
        raise ValueError(f"price file {path} contains no rows")
    overall = sum(hod.values()) / len(hod)

    def fn(ts_ms: int) -> float:
        k = int(ts_ms // 3_600_000)
        return by_ts[k] if k in by_ts else hod.get(k % 24, overall)

    return fn, f"csv:{path.name}"


def register() -> dict:
    """Everything a reader must know before trusting a kW, MWh, EUR or 'safe window' figure."""
    rated = settings.rated_kw
    items = [{"key": f"rated_power_kw_farm_{k}", "value": v, "unit": "kW", "status": "placeholder" if k == "B" else "assumed", "verified": False,
              "note": _RATED_NOTES.get(k, "assumption"), "env": "FOREWIND_RATED_KW", "affects": ["kW", "MWh", "lost revenue"]} for k, v in sorted(rated.items())]
    items += [
        {"key": "electricity_price", "value": settings.price_source, "unit": "EUR/MWh", "status": "synthetic" if settings.price_source == "synthetic" else "user-supplied file",
         "verified": False, "note": "deterministic synthetic day-ahead-like curve" if settings.price_source == "synthetic" else "prices read from the configured CSV file",
         "env": "PRICE_SOURCE (synthetic | csv:<path>)", "affects": ["lost revenue", "window ranking"]},
        {"key": "weather_forecast", "value": f"{settings.weather_source}; beyond the dataset: {settings.missing_forecast_policy}", "unit": "m/s", "status": "hindcast + synthetic", "verified": False,
         "note": "wind inside the planning horizon is the recorded dataset wind after the replay cursor (hindcast, not a forecast); where the dataset ends a labelled synthetic "
                 "persistence profile is used, or the window is ineligible", "env": "WEATHER_SOURCE, MISSING_FORECAST_POLICY (synthetic | ineligible)", "affects": ["window eligibility", "lost revenue"]},
        {"key": "planned_job_cost", "value": settings.planned_job_cost, "unit": "EUR", "status": "assumed", "verified": False, "note": "simulated unit cost", "env": "FIN_PLANNED_JOB_COST", "affects": ["spend", "savings"]},
        {"key": "emergency_job_cost", "value": settings.emergency_job_cost, "unit": "EUR", "status": "assumed", "verified": False, "note": "simulated unit cost", "env": "FIN_EMERGENCY_JOB_COST", "affects": ["spend", "savings"]},
        {"key": "reactive_failure_cost", "value": settings.reactive_failure_cost, "unit": "EUR", "status": "assumed", "verified": False,
         "note": "hypothetical cost of an unplanned failure; 'avoided cost' is this assumption, not a measured saving", "env": "FIN_REACTIVE_FAILURE_COST", "affects": ["avoided cost", "ROI", "exposure"]},
        {"key": "wind_limit", "value": settings.wind_limit_ms, "unit": "m/s", "status": "demo policy", "verified": False, "note": "simulated safety policy - not an SKF or OEM limit", "env": "MAINT_WIND_LIMIT_MS", "affects": ["window eligibility"]},
        {"key": "gust_limit", "value": settings.gust_limit_ms, "unit": "m/s", "status": "demo policy" + ("" if settings.use_gust_channel else " (informational: gust channel not enforced)"), "verified": False,
         "note": "simulated safety policy - not an SKF or OEM limit", "env": "MAINT_GUST_LIMIT_MS, MAINT_USE_GUST_CHANNEL", "affects": ["window eligibility"]},
        {"key": "service_by_deadline", "value": settings.yellow_service_by_d, "unit": "days after a yellow alert", "status": "demo policy", "verified": False,
         "note": "a planning policy deadline - NOT a predicted failure date (no validated RUL / failure-probability model exists)", "env": "MAINT_YELLOW_SERVICE_BY_D", "affects": ["window ranking"]},
        {"key": "maintenance_duration", "value": settings.maint_duration_h, "unit": "h", "status": "assumed", "verified": False, "note": "assumed job duration", "env": "MAINT_DURATION_H", "affects": ["lost revenue"]},
    ]
    return {"assumptions": items,
            "not_available": {"failure_probability": "no validated model - returned as null", "remaining_useful_life": "no validated model - returned as null",
                              "failure_date": "never predicted; the UI shows a service-by POLICY deadline instead"},
            "risk_index_note": "the risk index is an anomaly-based display index calibrated on healthy data; it is not a failure probability",
            "simulated_entities": ["technicians", "phone calls", "past-months financial ledger", "maintenance outcomes", "site layout"]}


def rated_power_label() -> str:
    parts = [f"Farm {k} {v:,.0f} kW ({'placeholder, not a verified specification' if k == 'B' else 'assumed'})" for k, v in sorted(settings.rated_kw.items())]
    return "Rated power is ASSUMED: " + "; ".join(parts) + ". Set FOREWIND_RATED_KW to change it."
