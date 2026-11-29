"""Alert-evidence logic (phase 2) — shared by the alert benchmark, the training pipeline and the serving engine.

Per monitored channel a causal statistic T_c of the standardised normal-behaviour residual is computed, divided by
its own healthy 99th percentile (per turbine) -> normalised evidence E_c (1.0 = as extreme as the healthiest 1 %).
Channels are aggregated into a turbine score; a second, stricter score uses ONLY reliable bearing channels and is
the only path to a red (critical) level. Everything is controlled by a small `design` dict so that individual
techniques can be benchmarked one at a time:

    scale    fixed | regime | adaptive | quantile   how the residual is standardised
               fixed     per-turbine robust sigma (phase-1 behaviour)
               regime    per-turbine bias + sigma per load bin (operating-condition-specific thresholds)
               adaptive  residual minus its trailing 30-day (clipped) mean, lagged one day (adaptive threshold)
               quantile  residual divided by the local 5-95 % prediction-interval width of a quantile model
    stat     mean24 | ewma | cusum                  24 h rolling mean, EWMA (half-life 12 h), forgetting CUSUM
    side     abs | pos                              two-sided, or only "hotter / higher than expected"
    agg      max | weighted | reliable_only | top2  multi-sensor aggregation and channel-reliability weighting
    gate     none | operating                       data-quality gate: evidence only while the turbine is producing
    persist_rows, hold_rows                         persistence window and alert cooldown (exit hold)

None of this produces a failure probability.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

LOAD_BINS = np.array([0.05, 0.4, 0.8])  # idle | low | mid | high (fraction of the turbine's observed rated power)
BASELINE_DESIGN = {"scale": "fixed", "stat": "mean24", "side": "abs", "agg": "max", "gate": "none", "persist_rows": 72, "hold_rows": 36,
                   "advisory_weight": 0.5, "exit_factor": 0.8, "red_persist_rows": 144}
MIN_EVIDENCE_ROWS = 36  # at least 6 h of valid residuals inside the 24 h window


def load_bin(power: np.ndarray, rated: float) -> np.ndarray:
    return np.digitize(np.nan_to_num(power / max(rated, 1e-9), nan=0.0), LOAD_BINS)


def scaled_residual(g: pd.DataFrame, ch: str, design: dict, st: dict, rated: float) -> np.ndarray:
    """Standardised residual of one channel on a regular-grid frame `g` (one turbine). NaN = no evidence."""
    z = g[f"z_{ch}"].to_numpy(dtype=np.float64)
    scale = design["scale"]
    if scale == "fixed":
        out = z.copy()
    else:
        r = g[f"resid_{ch}"].to_numpy(dtype=np.float64)
        sigma = max(float(st["sigma"]), 1e-6)
        if scale == "regime":
            tab = np.asarray(st.get("regime") or [[0.0, sigma]] * 4, dtype=np.float64)
            b = load_bin(g["power"].to_numpy(dtype=np.float64), rated)
            out = (r - tab[b, 0]) / np.maximum(tab[b, 1], 1e-6)
        elif scale == "adaptive":
            rs = pd.Series(np.where(np.isnan(z), np.nan, np.clip(r, -4.0 * sigma, 4.0 * sigma)))  # clipped -> robust mean
            base = rs.rolling(4320, min_periods=1008).mean().shift(144).to_numpy()
            out = (r - np.nan_to_num(base, nan=0.0)) / sigma
        elif scale == "quantile":
            w = g[f"piw_{ch}"].to_numpy(dtype=np.float64) / 3.29  # 5-95 % width -> sigma-equivalent
            out = r / np.maximum(w, 0.25 * sigma)
        else:
            raise ValueError(scale)
        out = np.where(np.isnan(z), np.nan, out)
    if design.get("gate") == "operating":
        op = pd.Series(g["operating"].to_numpy(dtype=np.float64)).fillna(0.0)
        ok = (op.rolling(6, min_periods=1).mean() >= 0.99).to_numpy()  # producing for the whole last hour
        out = np.where(ok, out, np.nan)
    return out


def _cusum(z: np.ndarray, k: float = 1.0, lam: float = 0.995) -> tuple[np.ndarray, np.ndarray]:
    cp = cn = 0.0
    op, on = np.empty(len(z)), np.empty(len(z))
    for i, v in enumerate(z):
        if v == v:  # not NaN
            cp = max(0.0, lam * cp + v - k)
            cn = max(0.0, lam * cn - v - k)
        op[i], on[i] = cp, cn
    return op, on


def statistic(zz: np.ndarray, design: dict) -> np.ndarray:
    """Causal channel statistic T_c >= 0. NaN where fewer than 6 h of valid residuals exist in the last 24 h."""
    s = pd.Series(zz)
    enough = (s.notna().rolling(144, min_periods=1).sum() >= MIN_EVIDENCE_ROWS).to_numpy()
    stat, side = design["stat"], design["side"]
    if stat == "cusum":
        cp, cn = _cusum(zz)
        t = cp if side == "pos" else np.maximum(cp, cn)
    else:
        m = (s.rolling(144, min_periods=MIN_EVIDENCE_ROWS).mean() if stat == "mean24" else s.ewm(halflife=72, ignore_na=True).mean()).to_numpy()
        t = np.clip(m, 0.0, None) if side == "pos" else np.abs(m)
    return np.where(enough, t, np.nan)


def aggregate(E: dict, design: dict, reliable: dict, bearing: dict) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Turbine score, red score (reliable bearing channels only) and index of the leading channel (-1 = none)."""
    chans = list(E)
    M = np.vstack([E[c] for c in chans])
    w = np.array([1.0 if reliable[c] else float(design.get("advisory_weight", 0.5)) for c in chans])
    agg = design["agg"]
    with np.errstate(all="ignore"):
        import warnings

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            if agg == "weighted":
                W = M * w[:, None]
            elif agg == "reliable_only":
                W = np.where(w[:, None] >= 1.0, M, np.nan)
            else:
                W = M
            if agg == "top2":
                srt = np.sort(np.nan_to_num(W, nan=0.0), axis=0)
                score = np.where(np.isnan(W).all(axis=0), np.nan, srt[-2:].mean(axis=0) if len(chans) > 1 else srt[-1])
            else:
                score = np.nanmax(W, axis=0)
            lead = np.where(np.isnan(W).all(axis=0), -1, np.nanargmax(np.nan_to_num(W, nan=-1.0), axis=0))
            rb = [i for i, c in enumerate(chans) if reliable[c] and bearing[c]]
            red = np.nanmax(M[rb], axis=0) if rb else np.full(M.shape[1], np.nan)
    return score, red, lead


def persistent(score: np.ndarray, rows: int) -> np.ndarray:
    return pd.Series(score).rolling(rows, min_periods=rows // 2).median().to_numpy()


def hysteresis(p: np.ndarray, enter: float, exit_thr: float, hold: int) -> np.ndarray:
    """Alert state with hysteresis: raised when p >= enter; cleared after `hold` consecutive rows with p < exit_thr.
    Rows without evidence (NaN) keep the current state and neither count towards nor interrupt the hold."""
    n = len(p)
    valid = ~np.isnan(p)
    pv = p[valid]
    if len(pv) == 0:
        return np.zeros(n, dtype=bool)
    a, low = pv >= enter, pv < exit_thr
    c = np.cumsum(low)
    run = c - np.maximum.accumulate(np.where(~low, c, 0))
    ev = np.where(a, 1, np.where(run >= hold, 0, -1))
    idx = np.where(ev >= 0, np.arange(len(ev)), -1)
    last = np.maximum.accumulate(idx)
    sv = np.where(last >= 0, ev[np.clip(last, 0, None)], 0).astype(bool)
    pos = np.maximum.accumulate(np.where(valid, np.arange(n), -1))  # forward-fill over NaN rows
    full = np.zeros(n, dtype=bool)
    comp = np.cumsum(valid) - 1
    has = pos >= 0
    full[has] = sv[comp[pos[has]]]
    return full


def onsets(state: np.ndarray, count_mask: np.ndarray | None = None) -> int:
    on = np.zeros(len(state), dtype=bool)
    on[1:] = state[1:] & ~state[:-1]
    if len(state):
        on[0] = state[0]
    return int((on & count_mask).sum() if count_mask is not None else on.sum())


def risk_index(p: np.ndarray, pr: np.ndarray, level: np.ndarray, th: dict) -> np.ndarray:
    """Display index in [0, 1]: healthy median -> 0, yellow threshold -> 0.35, red state -> >= 0.75. NOT a probability."""
    ty, tr, base = th["yellow"], th["red"], th.get("healthy_median", 0.0)
    ri = np.interp(p, [min(base, ty * 0.999), ty, 3.0 * ty], [0.0, 0.35, 0.74])
    red = np.interp(np.nan_to_num(pr, nan=tr), [tr, 2.0 * tr], [0.75, 1.0])
    ri = np.where(level >= 2, np.maximum(ri, red), ri)
    return np.where(np.isnan(p), np.nan, ri)
