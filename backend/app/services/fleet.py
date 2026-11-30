"""Turbine state assembled from real replayed sensor rows + trained-model output.

Nothing here invents a number: values that the current model set cannot support (failure probability, failure
horizon, RUL, uncertainty band) are returned as null with an explicit limitation.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from ..config import settings
from .replay import DATA_SOURCE, LEVELS, _f, replay

LIMITATIONS = [
    "Risk index is an anomaly-based index calibrated on validation events — it is not a failure probability.",
    "Failure probability / failure horizon: unavailable (too few independent documented bearing failures to train and calibrate a classifier).",
    "Remaining useful life: unavailable (no validated run-to-failure model); only an experimental degradation trend is shown.",
    "Evidence is only produced while the turbine is in a normal operating status; other statuses hold the last level.",
    "Historical replay of anonymised SCADA data; technicians, prices and maintenance outcomes are simulated.",
]
ACTIONS = {
    "green": ["Continue condition monitoring", "No maintenance action required"],
    "yellow": ["Plan an inspection of the {component} within the service-by policy window",
               "Review the maintenance windows proposed by the optimiser and approve one",
               "Keep monitoring — the emergency workflow starts automatically if the red threshold is reached"],
    "red": ["Emergency assessment workflow initiated — fastest eligible on-call technician is being contacted",
            "Senior to decide on curtailment / derating of the turbine",
            "No work starts before permit-to-work and on-site safety clearance are confirmed"],
}


def layout(turbines: list[str]) -> dict[str, tuple[float, float]]:
    """Schematic (synthetic) site layout — the CARE turbines are anonymised and have no published coordinates."""
    n = max(len(turbines), 1)
    return {t: (round(14 + i * (72 / max(n - 1, 1)), 1), round(48 + 20 * math.sin(i * 1.7 + 0.6), 1)) for i, t in enumerate(sorted(turbines))}


def rated_kw(turbine: str) -> float:
    """ASSUMED rated power. CARE publishes power normalised by the (undisclosed) rated power, so kW/MWh figures need
    an assumption: Farm A = 2,000 kW (EDP open-data turbines are 2 MW class), Farm B = configurable placeholder."""
    return float(settings.rated_kw.get(turbine.split("-")[0], 2000.0))


def power_scale_kw(turbine: str) -> float:
    """Factor converting the dataset's normalised power (1.0 ≈ rated) into kW under the rated-power assumption."""
    return rated_kw(turbine)


def primary_channel(row: pd.Series) -> dict:
    """Channel shown as 'the' temperature in the UI: the most deviating channel while alerting, otherwise the first
    bearing channel of the farm (always a sensor whose meaning is documented in the official metadata)."""
    fm = replay.fm()
    devs = fm.channel_deviations(row)
    level = int(row.get("level", 0))
    if level >= 1 and fm.detector.get("chosen") == "evidence":
        # evidence detector: a RED level is driven by the strongest reliable bearing channel; a yellow by the leading channel
        if level >= 2:
            rb = [d for d in devs if d["reliable"] and d["bearing"] and d["evidence"] is not None]
            if rb:
                return max(rb, key=lambda d: d["evidence"])
        lead = row.get("lead_channel")
        hit = next((d for d in devs if d["channel"] == lead), None)
        if hit is not None:
            return hit
    if level >= 1 and devs and devs[0]["z_mean_24h"] is not None:
        return devs[0]
    first = next(c for c in fm.channels if fm.channel_meta[c]["bearing"])
    return next(d for d in devs if d["channel"] == first)


def dispatch_eligibility(row: pd.Series, pc: dict | None = None) -> dict:
    """May the engine start the AUTOMATIC emergency sequence for this row? Only when the critical level rests on a
    bearing channel whose normal-behaviour model is reliable and whose current reading is available. Anything else
    is routed to a human (senior approval), whatever the level says."""
    fm = replay.fm()
    pc = pc or primary_channel(row)
    reasons = []
    if int(row.get("level", 0)) < 2:
        reasons.append("risk level is not critical")
    if not pc.get("bearing"):
        reasons.append(f"leading channel '{pc['label']}' is not a bearing channel")
    if not pc.get("reliable", True):
        r = (fm.detector.get("reliability") or {}).get(pc["channel"], {})
        reasons.append(f"normal-behaviour model of '{pc['label']}' is not reliable (healthy-data R² {r.get('oof_r2', float('nan')):.2f} < {settings.reliable_min_r2:g})")
    if pc.get("measured") is None or pc.get("expected") is None:
        reasons.append("current reading of the leading channel is missing")
    if not settings.auto_dispatch_enabled:
        reasons.append("automatic dispatch is disabled by configuration (AUTO_DISPATCH_ENABLED=0)")
    return {"eligible": not reasons, "reasons": reasons, "leading_channel": pc["channel"], "leading_channel_label": pc["label"],
            "leading_channel_reliable": bool(pc.get("reliable", True)), "leading_channel_is_bearing": bool(pc.get("bearing")),
            "rule": "automatic emergency dispatch requires a critical level driven by a reliable bearing channel with a current reading",
            # phase 3: even when the evidence rule is met, a human authorization may be required before anyone is contacted
            "human_authorization_required": settings.human_dispatch_authorization, "operations_mode": settings.operations_mode,
            "calls_and_assignments": "simulated"}


GENERAL_TIER = {0: "none", 1: "informational", 2: "senior_review"}


def general_anomaly(turbine: str) -> dict:
    """Advisory pathway: output of the phase-1 GENERAL anomaly detector for this turbine at the replay cursor. It looks at
    every monitored channel, is not bearing-specific, and can never start a plan, an assignment or a call."""
    base = {"pathway": "general_anomaly_advisory", "advisory_only": True, "can_trigger_dispatch": False, "bearing_specific": False}
    row, fm = replay.general_latest(turbine), replay.general_fm()
    if row is None or fm is None:
        return {**base, "available": False, "reason": replay.general_error or "the general detector has no rows for this turbine at the current replay time"}
    devs = fm.channel_deviations(row)
    lead = devs[0] if devs and devs[0]["z_mean_24h"] is not None else None
    th = fm.detector.get("thresholds") or {}
    return {**base, "available": True, "tier": GENERAL_TIER[int(row["level"])], "detector": fm.detector.get("chosen"), "model_version": replay.general_version,
            "score": _f(row.get("score")), "score_persistent_12h": _f(row.get("persistent")),
            "thresholds": {"informational": th.get("yellow"), "senior_review": th.get("red")},
            "leading_channel": lead and lead["channel"], "leading_channel_label": lead and lead["label"], "leading_component": lead and lead["component"],
            "leading_channel_is_bearing": bool(lead and lead["bearing"]), "leading_z_mean_24h": lead and lead["z_mean_24h"],
            "source_timestamp": str(row["ts"]),
            "note": "General anomaly indication from the phase-1 detector. Not a bearing diagnosis and not a failure probability; "
                    "its false-alarm rate on healthy data was several times that of the bearing detector."}


def degradation_trend(turbine: str, channel: str) -> float | None:
    d = replay.rows(turbine, hours=72)
    y = d[f"zm24_{channel}"].to_numpy(dtype=float)
    ok = ~np.isnan(y)
    if ok.sum() < 72:
        return None
    x = (d["ts"].to_numpy()[ok] - d["ts"].to_numpy()[ok][0]) / np.timedelta64(1, "D")
    return float(np.polyfit(x.astype(float), y[ok], 1)[0])


def data_age_min(turbine: str) -> float | None:
    row = replay.latest(turbine)
    return None if row is None else float((replay.cursor - row["ts"]).total_seconds() / 60)


def prediction_contract(turbine: str) -> dict:
    """Spec §28 prediction response — populated from actual inference; unsupported outputs stay null."""
    row = replay.latest(turbine)
    base = {"turbine_id": turbine, "timestamp": None, "source_timestamp": None, "model_version": replay.model_version, "data_source": DATA_SOURCE,
            "data_mode": "historical_replay", "measured_temperature": None, "expected_temperature": None, "temperature_residual": None,
            "anomaly_score": None, "risk_index": None, "risk_level": None, "failure_probability": None, "failure_horizon_days": None,
            "remaining_useful_life_days": None, "prediction_uncertainty": None, "contributing_features": [], "limitations": LIMITATIONS,
            "recommended_action": None}
    if row is None:
        return {**base, "data_mode": "unavailable", "limitations": ["No sensor rows for this turbine at the current replay time."]}
    fm = replay.fm()
    pc = primary_channel(row)
    level = LEVELS[int(row["level"])]
    th = fm.detector["thresholds"]
    trend = degradation_trend(turbine, pc["channel"])
    return {**base,
            "timestamp": replay.to_wall(row["ts"]), "source_timestamp": str(row.get("ts_source") or row["ts"]),
            "channel": pc["channel"], "channel_label": pc["label"], "channel_unit": pc["unit"], "component": pc["component"],
            "measured_temperature": pc["measured"], "expected_temperature": pc["expected"], "temperature_residual": pc["residual"],
            "residual_sigma": pc["sigma"], "residual_z_24h": pc["z_mean_24h"],
            "anomaly_score": _f(row.get("score")), "anomaly_score_persistent_12h": _f(row.get("persistent")),
            "bearing_evidence_persistent_24h": _f(row.get("persistent_red")), "detector": fm.detector["chosen"],
            "thresholds": {"pointwise": th["pointwise"], "yellow": th["yellow"], "red": th["red"]},
            "risk_index": _f(row.get("risk_index")), "risk_level": level,
            "evidence": {"leading_channel": pc["channel"], "leading_channel_reliable": bool(pc.get("reliable", True)), "normalised_evidence": pc.get("evidence"),
                         "channel_reliability": {c: fm.reliable(c) for c in fm.channels}},
            "automatic_dispatch": dispatch_eligibility(row, pc),
            "pathway": "bearing_risk_primary", "general_anomaly": general_anomaly(turbine),
            "operating_status": {"status_type_id": int(row["status_type_id"]), "normal": bool(row["is_normal"])},
            "data_freshness_minutes": data_age_min(turbine),
            "degradation_trend_sigma_per_day": trend, "degradation_trend_label": "experimental — not a time-to-failure estimate",
            "contributing_features": [{"feature": d["label"], "channel": d["channel"], "component": d["component"], "share": round(d["share"], 4),
                                       "observed": d["measured"], "expected": d["expected"], "residual": d["residual"], "z_mean_24h": d["z_mean_24h"], "unit": d["unit"]}
                                      for d in fm.channel_deviations(row)],
            "recommended_action": ACTIONS[level][0].format(component=pc["component"])}


def explanation(turbine: str) -> dict:
    """Structured explanation (spec §16): observed vs expected, channel deviations, SHAP of the expectation, limits."""
    row = replay.latest(turbine)
    if row is None:
        return {"turbine_id": turbine, "available": False, "reason": "no data at the current replay time"}
    fm = replay.fm()
    p = prediction_contract(turbine)
    shap_rows = fm.shap_expected(row, p["channel"])
    return {
        "turbine_id": turbine, "available": True, "model_version": replay.model_version, "prediction_timestamp": p["timestamp"],
        "source_timestamp": p["source_timestamp"], "data_freshness_minutes": p["data_freshness_minutes"], "risk_level": p["risk_level"], "risk_index": p["risk_index"],
        "primary_contributing_features": p["contributing_features"][:5],
        "observed": {"channel": p["channel_label"], "value": p["measured_temperature"], "unit": p["channel_unit"]},
        "expected": {"value": p["expected_temperature"], "unit": p["channel_unit"], "model": f"normal-behaviour model ({getattr(fm.boosters[p['channel']], 'kind', 'xgboost')}, gradient-boosted trees)",
                     "shap_attribution": shap_rows, "shap_note": "TreeSHAP attribution of the EXPECTED value to operating conditions (wind, power, speed, ambient and their history). "
                                                                  "It explains the healthy-behaviour expectation; it is not a causal failure mechanism."},
        "residual": {"value": p["temperature_residual"], "sigma": p["residual_sigma"], "z_mean_24h": p["residual_z_24h"]},
        "anomaly": {"detector": p["detector"], "score": p["anomaly_score"], "persistent_12h": p["anomaly_score_persistent_12h"], "thresholds": p["thresholds"]},
        "trend": {"degradation_trend_sigma_per_day": p["degradation_trend_sigma_per_day"], "label": p["degradation_trend_label"]},
        "historical_comparison": _historical(turbine, p["channel"]),
        "limitations": LIMITATIONS, "suggested_next_action": p["recommended_action"],
    }


def _historical(turbine: str, ch: str) -> dict:
    now, wk = replay.rows(turbine, hours=24), replay.rows(turbine, hours=24 * 8)
    wk = wk[wk["ts"] <= replay.cursor - pd.Timedelta(days=7)]
    m = lambda d, c: _f(d[c].mean()) if len(d) else None  # noqa: E731
    return {"last_24h_mean_residual": m(now, f"resid_{ch}"), "same_24h_one_week_earlier_mean_residual": m(wk, f"resid_{ch}"),
            "last_24h_mean_measured": m(now, ch), "one_week_earlier_mean_measured": m(wk, ch)}


# ---------------------------------------------------------------------------------------------------------------
# existing-frontend shapes (src/types.ts)
# ---------------------------------------------------------------------------------------------------------------
def ui_prediction(turbine: str) -> dict | None:
    p = prediction_contract(turbine)
    if p["risk_level"] is None:
        return None
    level, comp = p["risk_level"], p.get("component", "component")
    lines = []
    if p["measured_temperature"] is not None and p["expected_temperature"] is not None:
        z = p["residual_z_24h"]
        lines.append(f"{p['channel_label']}: measured {p['measured_temperature']:.1f} {p['channel_unit']} vs expected {p['expected_temperature']:.1f} {p['channel_unit']} "
                     f"(residual {p['temperature_residual']:+.1f}{'' if z is None else f', 24 h mean {z:+.1f}σ'}).")
    if p["anomaly_score_persistent_12h"] is not None:
        lines.append(f"Detector '{p['detector']}' 12 h persistent score {p['anomaly_score_persistent_12h']:.2f} "
                     f"(yellow ≥ {p['thresholds']['yellow']:.2f}, red ≥ {p['thresholds']['red']:.2f}) → risk index {p['risk_index']:.2f}, level {level.upper()}.")
    if p.get("bearing_evidence_persistent_24h") is not None and p["detector"] == "evidence":
        lines.append(f"Critical (red) level needs the 24 h evidence of a reliable bearing channel ≥ {p['thresholds']['red']:.2f}; it is {p['bearing_evidence_persistent_24h']:.2f}. "
                     f"Automatic dispatch: {'eligible' if p['automatic_dispatch']['eligible'] else 'not eligible'}.")
    if p["degradation_trend_sigma_per_day"] is not None:
        lines.append(f"Experimental degradation trend: {p['degradation_trend_sigma_per_day']:+.2f} σ/day over the last 72 h (not a time-to-failure estimate).")
    lines.append("Failure probability and remaining useful life are unavailable: no validated model exists for them (see model status).")
    return {
        "turbineId": turbine, "risk": level, "riskScore": p["risk_index"] or 0.0, "anomaly": anomaly01(p["anomaly_score"]),
        "rulDays": None, "rulLo": None, "rulHi": None, "failureDate": None, "confidence": None, "failureProbability": None,
        "contributions": [{"sensor": c["feature"], "share": c["share"],
                           # a channel can have a 24 h deviation while its CURRENT reading is missing in the source row (sensor gap)
                           "note": "no evidence" if c["z_mean_24h"] is None
                           else f"current reading unavailable ({c['z_mean_24h']:+.1f}σ, 24 h)" if c["observed"] is None or c["expected"] is None
                           else f"{c['observed']:.1f} vs {c['expected']:.1f} {c['unit']} expected ({c['z_mean_24h']:+.1f}σ, 24 h)"}
                          for c in p["contributing_features"][:6]],
        "dataAgeMin": round(p["data_freshness_minutes"] or 0), "recommended": [a.format(component=comp) for a in ACTIONS[level]], "explanation": lines,
        "simulated": False, "dataMode": "historical_replay", "modelVersion": p["model_version"], "sourceTimestamp": p["source_timestamp"],
        "limitations": LIMITATIONS, "degradationTrend": p["degradation_trend_sigma_per_day"],
        "primaryChannel": {"key": p["channel"], "label": p["channel_label"], "unit": p["channel_unit"], "component": comp, "sigma": p["residual_sigma"]},
        "detector": {"name": p["detector"], "score": p["anomaly_score"], "persistent": p["anomaly_score_persistent_12h"], **p["thresholds"]},
        "measured": p["measured_temperature"], "expected": p["expected_temperature"], "residual": p["temperature_residual"],
    }


def anomaly01(score: float | None) -> float:
    """Detector score rescaled for the 0..1 UI chart: 0.5 = the calibrated point-wise threshold."""
    if score is None:
        return 0.0
    tp = replay.fm().detector["thresholds"]["pointwise"]
    return float(np.clip(score / (2 * tp), 0, 1)) if tp > 0 else 0.0


def ui_turbine(turbine: str, xy: tuple[float, float], maint: str = "none", in_maintenance: bool = False) -> dict:
    row = replay.latest(turbine)
    fm = replay.fm()
    sc = replay.scenario
    first_bearing = next(c for c in fm.channels if fm.channel_meta[c]["bearing"])
    base = {"id": turbine, "site": sc["site"], "x": xy[0], "y": xy[1], "model": f"Anonymised turbine (CARE farm {sc['farm']})",
            "bearing": fm.channel_meta[first_bearing]["label"], "ratedKw": round(rated_kw(turbine)), "baseDegradation": 0, "lastInspection": None,
            "baseStatus": "operational"}
    if row is None:
        return {**base, "status": "offline", "maint": maint, "risk": "green", "riskScore": 0, "rulDays": None, "degradation": 0,
                "sensors": {"temp": None, "vibration": None, "rpm": None, "power": None, "ambient": None}, "residual": None, "dataAvailable": False}
    st = int(row["status_type_id"])
    age = data_age_min(turbine) or 0
    status = "maintenance" if (in_maintenance or st == 3) else "offline" if (st in (4, 5) or age > 180) else "operational"
    pc = primary_channel(row)
    vib = replay.scenario and __import__("ml.common", fromlist=["FARMS"]).FARMS[sc["farm"]]["vibration"]
    return {**base, "status": status, "maint": maint, "risk": LEVELS[int(row["level"])], "riskScore": _f(row["risk_index"]) or 0.0, "rulDays": None,
            "degradation": _f(row["risk_index"]) or 0.0,
            "sensors": {"temp": _r(pc["measured"]), "vibration": _r(row[vib]) if vib else None, "rpm": _r(row["rotor_rpm"]), "power": _kw(turbine, row["power"]), "ambient": _r(row["ambient"])},
            "residual": _r(pc["residual"]), "dataAvailable": True, "statusTypeId": st, "primaryChannelLabel": pc["label"], "vibrationUnit": "mG" if vib else None}


def telemetry(turbine: str, hours: int = 96, channel: str | None = None, max_points: int = 600) -> list[dict]:
    """Sensor history + model expectation for the charts (time-shifted; `sourceTs` carries the real timestamp)."""
    fm = replay.fm()
    d = replay.rows(turbine, hours=hours)
    if d.empty:
        return []
    ch = channel if channel in fm.channels else primary_channel(d.iloc[-1])["channel"]
    step = max(1, math.ceil(len(d) / max_points))
    d = d.iloc[::-1].iloc[::step].iloc[::-1]  # downsample, always keeping the newest row
    vib = __import__("ml.common", fromlist=["FARMS"]).FARMS[replay.scenario["farm"]]["vibration"]
    shift = replay.shift_ms()
    tp = fm.detector["thresholds"]["pointwise"]
    out = []
    for i, r in enumerate(d.itertuples(index=False)):
        ts = int(pd.Timestamp(r.ts).value // 1_000_000) + shift
        risk = _f(r.risk_index)
        sc = _f(r.score)
        out.append({"i": i, "ts": ts, "sourceTs": str(r.ts), "label": pd.Timestamp(r.ts).strftime("%d %b %H:%M"),
                    "temp": _r(getattr(r, ch)), "expected": _r(getattr(r, f"pred_{ch}")), "residual": _r(getattr(r, f"resid_{ch}")),
                    "vibration": _r(getattr(r, vib)) if vib else None, "rpm": _r(r.rotor_rpm), "power": _kw(turbine, r.power), "ambient": _r(r.ambient), "wind": _r(r.wind),
                    "anomaly": None if sc is None else float(np.clip(sc / (2 * tp), 0, 1)), "risk": risk, "riskLo": risk, "riskHi": risk,
                    "level": LEVELS[int(r.level)], "statusTypeId": int(r.status_type_id)})
    return out


def fleet_trend_14d() -> list[dict]:
    """Daily fleet means over the last 14 replay days: |residual z| of bearing channels and the vibration channel (if any)."""
    fm = replay.fm()
    vib = __import__("ml.common", fromlist=["FARMS"]).FARMS[replay.scenario["farm"]]["vibration"]
    bearing = [c for c in fm.channels if fm.channel_meta[c]["bearing"]]
    parts = []
    for t in replay.turbines():
        d = replay.rows(t, hours=24 * 14)
        if d.empty:
            continue
        parts.append(pd.DataFrame({"day": d["ts"].dt.floor("D"), "residual": d[[f"resid_{c}" for c in bearing]].mean(axis=1), "vibration": d[vib] if vib else np.nan}))
    if not parts:
        return []
    g = pd.concat(parts).groupby("day").mean()
    return [{"day": pd.Timestamp(k).strftime("%d %b"), "residual": _f(v["residual"]) and round(float(v["residual"]), 3), "vibration": _f(v["vibration"]) and round(float(v["vibration"]), 3)}
            for k, v in g.iterrows()]


def _kw(turbine: str, v) -> float | None:
    v = _f(v)
    return None if v is None else round(v * power_scale_kw(turbine), 1)


def _r(v, d: int = 2):
    v = _f(v)
    return None if v is None else round(v, d)
