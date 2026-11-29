"""Deterministic maintenance-window optimiser (no LLM involved in any calculation or safety decision).

For each candidate window:
    lost_revenue = Σ expected_power_kW × interval_hours × price_EUR_per_kWh        (time-varying price)
expected power comes from the turbine-specific power curve learned from the real training data (binned median),
applied to the forecast wind for each interval.

Eligibility = every hard constraint holds. A window that is eligible is only "constraints met · site clearance
pending" — clearance can never be granted by this module, the LLM or an approval; only by the on-site checklist.

All limits come from config.Settings and are SIMULATED demonstration policy, not SKF-approved limits.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

import numpy as np

from ..config import Settings

HOUR_MS = 3_600_000


@dataclass
class ForecastPoint:
    ts: int  # epoch ms, wall-clock (replay time-shifted)
    wind_ms: float | None
    gust_ms: float | None
    source: str  # "hindcast" (real dataset observation ahead of the replay cursor) | "synthetic" | "unavailable"


class PowerCurve:
    """Binned median power curve fitted on healthy training rows of the real dataset (saved by the training pipeline)."""

    def __init__(self, wind_bins: list[float], power_kw: list[float], rated_kw: float):
        self.w = np.asarray(wind_bins, dtype=float)
        self.p = np.asarray(power_kw, dtype=float)
        self.rated_kw = float(rated_kw)

    def power(self, wind_ms: float) -> float:
        if wind_ms is None or np.isnan(wind_ms):
            return float("nan")
        return float(np.clip(np.interp(wind_ms, self.w, self.p), 0, self.rated_kw))


def synthetic_price_eur_mwh(ts_ms: int) -> float:
    """SYNTHETIC day-ahead-like price curve (EUR/MWh): morning and evening peaks, cheaper nights/weekends. Deterministic."""
    d = datetime.fromtimestamp(ts_ms / 1000)
    h = d.hour + d.minute / 60
    base = 62 + 16 * np.exp(-((h - 8.5) ** 2) / 6) + 24 * np.exp(-((h - 19) ** 2) / 5) - 14 * np.exp(-((h - 3.5) ** 2) / 8)
    if d.weekday() >= 5:
        base -= 9
    base += 6 * np.sin(d.timetuple().tm_yday * 0.9)
    return float(round(max(base, 5), 1))


def _condition(mean_w: float, max_w: float, max_g: float | None, s: Settings, source: str) -> str:
    if max_g is not None and max_g > s.gust_limit_ms:
        c = "Storm-force gusts"
    elif max_w > s.wind_limit_ms:
        c = "Strong wind"
    elif mean_w < 4:
        c = "Near calm"
    elif mean_w < 8:
        c = "Light to moderate wind"
    else:
        c = "Fresh wind"
    tag = {"hindcast": "hindcast from dataset", "synthetic": "SYNTHETIC forecast", "unavailable": "no forecast"}[source]
    return f"{c} · {tag}"


def optimise(*, turbine_id: str, now_ms: int, forecast: list[ForecastPoint], curve: PowerCurve, s: Settings,
             qualified_available_by_day, price_fn=synthetic_price_eur_mwh, price_source: str = "synthetic",
             alert_raised_ms: int | None = None, validated_deadline_ms: int | None = None) -> list[dict]:
    """Return frontend `MaintWindow` dicts (plus extra audit fields), eligible ones ranked by lost revenue.

    qualified_available_by_day(day_offset) -> number of eligible technicians on that day.
    validated_deadline_ms: only passed when a VALIDATED failure horizon exists (it does not in the current model set);
    otherwise the configurable service-by policy (alert time + yellow_service_by_d) is used and labelled as policy.
    """
    fc = sorted(forecast, key=lambda p: p.ts)
    f_ts = np.array([p.ts for p in fc], dtype=float)
    policy_deadline = int((alert_raised_ms or now_ms) + s.yellow_service_by_d * 24 * HOUR_MS)
    deadline = validated_deadline_ms or policy_deadline
    deadline_kind = "validated failure horizon" if validated_deadline_ms else "service-by policy (simulated, not a failure prediction)"
    day0 = datetime.fromtimestamp(now_ms / 1000).replace(hour=0, minute=0, second=0, microsecond=0)
    dur = s.maint_duration_h
    starts = sorted({s.daylight_start_h, max(s.daylight_start_h, s.daylight_end_h - dur)})
    out = []
    idx = 0
    for d in range(0, s.planning_horizon_d + 1):
        for h in starts:
            start_dt = day0 + timedelta(days=d, hours=h)
            start = int(start_dt.timestamp() * 1000)
            end = start + dur * HOUR_MS
            if end <= now_ms:
                continue
            idx += 1
            # hourly integration over the window
            hours = [start + k * HOUR_MS for k in range(dur)]
            winds, gusts, sources = [], [], set()
            for t in hours:
                m = (f_ts >= t) & (f_ts < t + HOUR_MS)
                pts = [fc[i] for i in np.nonzero(m)[0] if fc[i].wind_ms is not None]
                if pts:
                    winds.append(float(np.mean([p.wind_ms for p in pts])))
                    g = [p.gust_ms for p in pts if p.gust_ms is not None]
                    gusts.append(float(np.max(g)) if g else None)
                    sources.update(p.source for p in pts)
                else:
                    winds.append(float("nan"))
                    gusts.append(None)
            have_fc = not any(np.isnan(w) for w in winds)
            source = "unavailable" if not have_fc else ("synthetic" if "synthetic" in sources else "hindcast")
            kw = [curve.power(w) for w in winds]
            prices = [price_fn(t) for t in hours]
            if have_fc:
                mwh = sum(kw) / 1000.0  # 1-hour intervals
                lost = sum(k * 1.0 * (p / 1000.0) for k, p in zip(kw, prices))  # kW × h × EUR/kWh
                mean_w, max_w = float(np.mean(winds)), float(np.max(winds))
                g_valid = [g for g in gusts if g is not None]
                max_g = max(g_valid) if g_valid else None
            else:
                mwh, lost, mean_w, max_w, max_g = 0.0, 0.0, float("nan"), float("nan"), None
            techs = int(qualified_available_by_day(d))
            lead_h = (start - now_ms) / HOUR_MS
            margin_h = (deadline - end) / HOUR_MS
            in_daylight = h >= s.daylight_start_h and h + dur <= s.daylight_end_h
            checks = [
                {"id": "forecast", "label": "Weather forecast available", "ok": have_fc,
                 "detail": {"hindcast": "Dataset observations ahead of the replay cursor (hindcast)", "synthetic": "SYNTHETIC demonstration forecast",
                            "unavailable": "No forecast data for this window — cannot be cleared"}[source]},
                {"id": "wind", "label": f"Wind ≤ {s.wind_limit_ms:g} m/s (simulated limit)", "ok": have_fc and max_w <= s.wind_limit_ms,
                 "detail": f"Max hourly mean {max_w:.1f} m/s" if have_fc else "Unknown"},
                {"id": "weather", "label": f"No storm gusts > {s.gust_limit_ms:g} m/s (simulated limit)", "ok": have_fc and (max_g is None or max_g <= s.gust_limit_ms),
                 "detail": (f"Max gust {max_g:.1f} m/s" if max_g is not None else "Gust channel not used (dataset max-wind channel is unreliable) — mean wind limit applies") if have_fc else "Unknown"},
                {"id": "daylight", "label": f"Daylight working hours {s.daylight_start_h:02d}:00–{s.daylight_end_h:02d}:00", "ok": in_daylight,
                 "detail": f"{h:02d}:00–{h + dur:02d}:00 site time"},
                {"id": "margin", "label": f"Completed ≥ {s.safety_margin_h:g} h before the service-by deadline", "ok": margin_h >= s.safety_margin_h,
                 "detail": f"{margin_h:.0f} h before deadline · {deadline_kind}"},
                {"id": "tech", "label": "Qualified technician available", "ok": techs > 0, "detail": f"{techs} eligible technician{'s' if techs != 1 else ''} that day (synthetic roster)"},
                {"id": "lead", "label": f"Mobilisation lead time ≥ {s.min_lead_h:g} h", "ok": lead_h >= s.min_lead_h, "detail": f"{lead_h:.0f} h from now"},
            ]
            eligible = all(c["ok"] for c in checks)
            failed = [c for c in checks if not c["ok"]]
            out.append({
                "id": f"MW-{turbine_id}-{idx}", "turbineId": turbine_id, "start": start, "end": end, "durationH": dur,
                "windMs": round(mean_w, 1) if have_fc else None, "condition": _condition(mean_w, max_w, max_g, s, source) if have_fc else "No forecast available",
                "expectedMWh": round(mwh, 2), "priceEurMWh": round(float(np.mean(prices)), 1), "lostRevenue": round(lost, 2),
                "failureDeadline": validated_deadline_ms,  # null unless a validated failure horizon exists
                "policyDeadline": deadline, "deadlineKind": deadline_kind,
                "safetyMarginH": int(round(margin_h)), "techAvailable": techs, "checks": checks, "eligible": eligible,
                "cheapestEligible": False, "rank": None, "clearance": "pending",
                "statusLabel": "Constraints met · site clearance pending" if eligible else f"Not eligible — {failed[0]['label'].lower()} not met",
                "rejectionReasons": [f"{c['label']}: {c['detail']}" for c in failed],
                "forecastSource": source, "priceSource": price_source,
                "hourly": [{"ts": t, "windMs": None if np.isnan(w) else round(w, 2), "powerKw": None if np.isnan(k) else round(k, 1), "priceEurMWh": p}
                           for t, w, k, p in zip(hours, winds, kw, prices)],
            })
    ranked = sorted((w for w in out if w["eligible"]), key=lambda w: (w["lostRevenue"], w["start"]))
    for i, w in enumerate(ranked):
        w["rank"] = i + 1
        w["cheapestEligible"] = i == 0
    return out


def explain(windows: list[dict]) -> str:
    el = [w for w in windows if w["eligible"]]
    if not windows:
        return "No candidate windows were generated."
    if not el:
        reasons = sorted({r.split(":")[0] for w in windows for r in w["rejectionReasons"]})
        return f"{len(windows)} windows evaluated; none satisfies every constraint ({'; '.join(reasons)}). No window can be recommended — senior decision required."
    best = min(el, key=lambda w: (w["rank"] or 99))
    cheapest = min(windows, key=lambda w: w["lostRevenue"] if w["forecastSource"] != "unavailable" else float("inf"))
    extra = "" if cheapest["id"] == best["id"] or cheapest["eligible"] else (
        f" The cheapest window overall (€{cheapest['lostRevenue']:.0f}) was rejected: {cheapest['rejectionReasons'][0]}.")
    return (f"{len(windows)} windows evaluated, {len(el)} eligible. Recommended: lowest expected lost revenue among eligible windows "
            f"(€{best['lostRevenue']:.0f}, {best['expectedMWh']:.1f} MWh forgone at ~€{best['priceEurMWh']:.0f}/MWh).{extra} "
            f"Prices are {best['priceSource']}; wind is {best['forecastSource']}. Site clearance is always pending until confirmed on site.")
