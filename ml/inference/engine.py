"""RotorIQ inference engine — the single scoring code path used by BOTH the training/evaluation pipeline and the
backend. Loads only artifacts listed (with SHA-256) in ml/artifacts/model_manifest.json.

Pipeline per wind farm:
    Gold features --XGBoost normal-behaviour models--> expected value per monitored channel
        -> residual = measured - expected -> standardised residual z (per-turbine bias / robust sigma from
           out-of-fold training residuals; masked when the turbine is not in a normal operating status)
        -> detectors: residual-only (rolling |z|), CUSUM change detection, Isolation Forest (raw sensors),
           Isolation Forest on residual features ("combined")
        -> persistent score (12 h rolling median) -> risk index + green/yellow/red with hysteresis

The risk index is an anomaly-based index calibrated on validation events. It is NOT a failure probability.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

STEP = "10min"
PERSIST_ROWS = 72  # 12 h of 10-minute samples
DETECTORS = ("residual", "cusum", "iforest_raw", "combined")


class ArtifactError(RuntimeError):
    pass


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ----------------------------------------------------------------------------------------------------------------
# helpers on a regular grid (causal rolling statistics; gaps stay NaN)
# ----------------------------------------------------------------------------------------------------------------
def per_asset_grid(df: pd.DataFrame, fn) -> pd.DataFrame:
    """Apply fn(grid_frame) per asset on a regular 10-min grid and return only the originally present rows."""
    parts = []
    key = "series" if "series" in df.columns else "asset_id"
    for _, d in df.groupby(key, sort=True):
        d = d.sort_values("ts")
        idx = pd.date_range(d["ts"].iloc[0], d["ts"].iloc[-1], freq=STEP)
        g = d.set_index("ts").reindex(idx)
        present = g["asset_id"].notna().to_numpy()
        g = fn(g)
        g = g[present]
        g.index.name = "ts"
        parts.append(g.reset_index())
    out = pd.concat(parts, ignore_index=True)
    out["asset_id"] = out["asset_id"].astype("int32")
    return out


def cusum_two_sided(z: np.ndarray, k: float = 0.5) -> np.ndarray:
    """Two-sided tabular CUSUM of a standardised series. Vectorised: C_t = S_t - min_{j<=t} S_j. NaN = no evidence."""
    zp = np.nan_to_num(z - k, nan=0.0)
    zn = np.nan_to_num(-z - k, nan=0.0)
    sp, sn = np.cumsum(zp), np.cumsum(zn)
    cp = sp - np.minimum.accumulate(np.minimum(sp, 0.0))
    cn = sn - np.minimum.accumulate(np.minimum(sn, 0.0))
    return np.maximum(cp, cn)


def cusum_forgetting(z: np.ndarray, k: float = 1.0, lam: float = 0.995) -> np.ndarray:
    """Two-sided CUSUM with exponential forgetting (so year-long drift cannot accumulate): per channel
    C+ = max(0, lam*C+ + z - k), C- = max(0, lam*C- - z - k); returns the max over channels. NaN = no evidence (hold)."""
    n, m = z.shape
    cp, cn = np.zeros(m), np.zeros(m)
    out = np.zeros(n)
    zz = np.nan_to_num(z, nan=0.0)
    ok = ~np.isnan(z)
    for i in range(n):
        o = ok[i]
        cp = np.where(o, np.maximum(0.0, lam * cp + zz[i] - k), cp)
        cn = np.where(o, np.maximum(0.0, lam * cn - zz[i] - k), cn)
        out[i] = max(cp.max(), cn.max())
    return out


@dataclass
class FarmModels:
    farm: str
    channels: list
    channel_meta: dict
    features: list
    boosters: dict
    resid_stats: dict  # {"assets": {asset: {ch: {bias, sigma}}}, "pooled": {ch: {bias, sigma}}}
    curves: dict
    detector: dict = field(default_factory=dict)  # config incl. chosen detector + thresholds
    if_raw: object = None
    if_res: object = None
    version: str = "unversioned"
    use_status_mask: bool = True

    # ---------------------------------------------------------------- normal-behaviour model
    def predict_expected(self, df: pd.DataFrame) -> pd.DataFrame:
        import xgboost as xgb

        missing = [c for c in self.features if c not in df.columns]
        if missing:
            raise ValueError(f"feature schema mismatch — missing columns: {missing}")
        X = df[self.features].to_numpy(dtype=np.float32)
        dm = xgb.DMatrix(X, feature_names=self.features, missing=np.nan)
        return pd.DataFrame({f"pred_{ch}": self.boosters[ch].predict(dm) for ch in self.channels}, index=df.index)

    def _stats(self, asset: int, ch: str) -> tuple[float, float]:
        s = self.resid_stats.get("assets", {}).get(str(int(asset)), {}).get(ch) or self.resid_stats["pooled"][ch]
        return float(s["bias"]), max(float(s["sigma"]), 1e-6)

    def _q99(self, asset, ch: str) -> float:
        """Healthy 99th percentile of the 24 h mean |z| (out-of-fold), so slowly drifting channels do not dominate."""
        s = self.resid_stats.get("assets", {}).get(str(int(asset)), {}).get(ch) or self.resid_stats["pooled"][ch]
        return max(float(s.get("zm24_q99", 1.0)), 1e-6)

    def add_residuals(self, df: pd.DataFrame, pred: pd.DataFrame | None = None) -> pd.DataFrame:
        """Adds pred_/resid_/z_ columns. z is NaN where status is not normal or the measurement is missing."""
        out = df.copy()
        if pred is None:
            pred = self.predict_expected(out)
        normal = out["is_normal"].to_numpy(dtype=bool) if (self.use_status_mask and "is_normal" in out) else np.ones(len(out), bool)
        assets = out["asset_id"].to_numpy()
        for ch in self.channels:
            p = pred[f"pred_{ch}"].to_numpy(dtype=np.float64)
            r = out[ch].to_numpy(dtype=np.float64) - p
            bias = np.empty(len(out)); sig = np.empty(len(out))
            for a in np.unique(assets):
                b, s = self._stats(a, ch)
                m = assets == a
                bias[m], sig[m] = b, s
            out[f"pred_{ch}"] = (p + bias).astype("float32")  # expectation incl. the turbine's training-period offset
            out[f"resid_{ch}"] = (r - bias).astype("float32")
            out[f"z_{ch}"] = np.where(normal, (r - bias) / sig, np.nan).astype("float32")
        return out

    # ---------------------------------------------------------------- detectors
    def res_feature_names(self) -> list[str]:
        return [f"{p}{ch}" for ch in self.channels for p in ("z_", "zm6_", "zm24_")]

    def raw_feature_names(self) -> list[str]:
        return ["wind", "power", "rotor_rpm", "gen_rpm", "ambient", *self.channels]

    def add_detector_features(self, df: pd.DataFrame) -> pd.DataFrame:
        chans = self.channels

        def fn(g: pd.DataFrame) -> pd.DataFrame:
            new = {}
            zabs = []
            cus = []
            for ch in chans:
                z = g[f"z_{ch}"]
                new[f"zm6_{ch}"] = z.rolling(36, min_periods=6).mean()
                zm24 = z.rolling(144, min_periods=36).mean()
                new[f"zm24_{ch}"] = zm24
                zabs.append(zm24.abs().to_numpy() / self._q99(g["asset_id"].dropna().iloc[0], ch))
                cus.append(z.to_numpy(dtype=np.float64))
            with np.errstate(all="ignore"):
                new["s_residual"] = np.nanmax(np.vstack(zabs), axis=0) if zabs else np.nan
            new["s_cusum"] = cusum_forgetting(np.vstack(cus).T)
            return g.assign(**new)

        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            out = per_asset_grid(df, fn)
        any_z = out[[f"z_{c}" for c in chans]].notna().any(axis=1)
        out.loc[~any_z, "s_cusum"] = np.nan  # no evidence on rows without a valid residual
        return out

    def _if_norm(self, model, X: np.ndarray, key: str) -> np.ndarray:
        q = self.detector["normalisation"][key]
        a = -model.score_samples(X)
        return np.clip((a - q["q50"]) / max(q["q999"] - q["q50"], 1e-9), 0.0, 5.0)  # 0 = healthy median, 1 = healthy 99.9th percentile

    def add_scores(self, df: pd.DataFrame) -> pd.DataFrame:
        """Adds s_iforest_raw, s_combined (if models are present) and the chosen detector `score`."""
        out = df
        any_z = out[[f"z_{c}" for c in self.channels]].notna().any(axis=1).to_numpy()
        if self.if_res is not None:
            X = out[self.res_feature_names()].to_numpy(dtype=np.float64)
            s = self._if_norm(self.if_res, np.nan_to_num(X, nan=0.0), "combined")
            out["s_combined"] = np.where(any_z, s, np.nan)
        if self.if_raw is not None:
            sc = self.detector["raw_scaler"]
            R = out[self.raw_feature_names()].to_numpy(dtype=np.float64)
            R = (R - np.asarray(sc["mean"])) / np.asarray(sc["scale"])
            ok = ~np.isnan(R).any(axis=1) & (out["is_normal"].to_numpy(dtype=bool) if (self.use_status_mask and "is_normal" in out) else True)
            s = np.full(len(out), np.nan)
            if ok.any():
                s[ok] = self._if_norm(self.if_raw, R[ok], "iforest_raw")
            out["s_iforest_raw"] = s
        chosen = self.detector.get("chosen")
        if chosen:
            out["score"] = out[f"s_{chosen}"].astype("float64")
        return out

    def add_risk(self, df: pd.DataFrame) -> pd.DataFrame:
        """Adds persistent score, risk_index (0..1), level (green/yellow/red with hysteresis) and criticality."""
        th = self.detector["thresholds"]
        ty, tr, tp, base = th["yellow"], th["red"], th["pointwise"], th.get("healthy_median", 0.0)
        hold = int(th.get("exit_hold_rows", 36))
        exit_f = float(th.get("exit_factor", 0.8))

        def fn(g: pd.DataFrame) -> pd.DataFrame:
            s = g["score"]
            p = s.rolling(PERSIST_ROWS, min_periods=PERSIST_ROWS // 2).median()
            pv = p.to_numpy(dtype=np.float64)
            sv = s.to_numpy(dtype=np.float64)
            n = len(g)
            level = np.zeros(n, dtype=np.int8)
            crit = np.zeros(n, dtype=np.int32)
            cur, below, c = 0, 0, 0
            for i in range(n):
                x = pv[i]
                if not np.isnan(sv[i]):  # CARE criticality counter on rows with evidence
                    c = c + 1 if sv[i] >= tp else max(c - 1, 0)
                crit[i] = c
                if np.isnan(x):
                    level[i] = cur  # no evidence: hold the current level
                    continue
                target = 2 if x >= tr else 1 if x >= ty else 0
                if target > cur:
                    cur, below = target, 0
                elif target < cur:
                    exit_thr = (tr if cur == 2 else ty) * exit_f
                    if x < exit_thr:
                        below += 1
                        if below >= hold:
                            cur, below = target, 0
                    else:
                        below = 0
                else:
                    below = 0
                level[i] = cur
            ri = np.interp(pv, [base, ty, tr, tr + (tr - ty)], [0.0, 0.35, 0.75, 1.0])
            return g.assign(persistent=p, risk_index=np.where(np.isnan(pv), np.nan, ri), level=level, criticality=crit)

        return per_asset_grid(df, fn)

    def score_frame(self, gold: pd.DataFrame) -> pd.DataFrame:
        """Full inference: gold features -> expectations, residuals, detector scores, risk index and alert level."""
        out = self.add_residuals(gold)
        out = self.add_detector_features(out)
        out = self.add_scores(out)
        if self.detector.get("thresholds"):
            out = self.add_risk(out)
        return out

    # ---------------------------------------------------------------- explainability
    def shap_expected(self, row: pd.Series, ch: str, top: int = 6) -> list[dict]:
        """SHAP (TreeExplainer) attribution of the EXPECTED value of channel `ch` to the operating-condition features.
        These explain what the healthy-behaviour model expects — they are not causal failure mechanisms."""
        import xgboost as xgb

        X = row[self.features].to_numpy(dtype=np.float32).reshape(1, -1)
        dm = xgb.DMatrix(X, feature_names=self.features, missing=np.nan)
        contrib = self.boosters[ch].predict(dm, pred_contribs=True)[0]  # exact TreeSHAP values, last = base value
        order = np.argsort(-np.abs(contrib[:-1]))[:top]
        return [{"feature": self.features[i], "value": None if np.isnan(X[0, i]) else float(X[0, i]), "shap": float(contrib[i])} for i in order] + [
            {"feature": "(base value)", "value": None, "shap": float(contrib[-1])}]

    def channel_deviations(self, row: pd.Series) -> list[dict]:
        rows = []
        for ch in self.channels:
            z = row.get(f"zm24_{ch}")
            zi = row.get(f"z_{ch}")
            rows.append({
                "channel": ch, "label": self.channel_meta[ch]["label"], "unit": self.channel_meta[ch]["unit"],
                "component": self.channel_meta[ch]["component"], "bearing": bool(self.channel_meta[ch]["bearing"]),
                "measured": _f(row.get(ch)), "expected": _f(row.get(f"pred_{ch}")), "residual": _f(row.get(f"resid_{ch}")),
                "z": _f(zi), "z_mean_24h": _f(z), "sigma": self._stats(row["asset_id"], ch)[1],
            })
        tot = sum(abs(r["z_mean_24h"]) for r in rows if r["z_mean_24h"] is not None) or 1.0
        for r in rows:
            r["share"] = (abs(r["z_mean_24h"]) / tot) if r["z_mean_24h"] is not None else 0.0
        return sorted(rows, key=lambda r: -r["share"])


def _f(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return None if np.isnan(v) else v


# ----------------------------------------------------------------------------------------------------------------
def load_manifest(artifacts: Path) -> dict:
    p = artifacts / "model_manifest.json"
    if not p.exists():
        raise ArtifactError(f"model manifest not found at {p} — run the training pipeline (scripts/train).")
    return json.loads(p.read_text(encoding="utf-8"))


def load_farm(artifacts: Path, farm: str, manifest: dict | None = None, verify: bool = True, with_detector: bool = True) -> FarmModels:
    """Load one farm's models. With verify=True every file must match the SHA-256 recorded by the training pipeline."""
    import xgboost as xgb

    artifacts = Path(artifacts)

    def checked(rel: str) -> Path:
        p = artifacts / rel
        if not p.exists():
            raise ArtifactError(f"artifact missing: {rel}")
        if verify:
            want = (manifest or {}).get("files", {}).get(rel)
            if want is None:
                raise ArtifactError(f"artifact not listed in model_manifest.json (untrusted): {rel}")
            if sha256(p) != want["sha256"]:
                raise ArtifactError(f"artifact hash mismatch (refusing to load): {rel}")
        return p

    if verify and manifest is None:
        manifest = load_manifest(artifacts)
    cfg = json.loads(checked(f"normal_behavior/farm_{farm}/config.json").read_text(encoding="utf-8"))
    boosters = {}
    for ch in cfg["channels"]:
        b = xgb.Booster()
        b.load_model(str(checked(f"normal_behavior/farm_{farm}/{ch}.json")))
        boosters[ch] = b
    stats = json.loads(checked(f"normal_behavior/farm_{farm}/residual_stats.json").read_text(encoding="utf-8"))
    curves = json.loads(checked(f"preprocessing/curves_farm_{farm}.json").read_text(encoding="utf-8"))
    fm = FarmModels(farm=farm, channels=cfg["channels"], channel_meta=cfg["channel_meta"], features=cfg["features"], boosters=boosters,
                    resid_stats=stats, curves=curves, version=(manifest or {}).get("version", "unversioned"),
                    use_status_mask=bool(cfg.get("status_mask", True)))
    det_cfg = artifacts / f"anomaly_detector/farm_{farm}/config.json"
    if with_detector and det_cfg.exists():
        import joblib

        fm.detector = json.loads(checked(f"anomaly_detector/farm_{farm}/config.json").read_text(encoding="utf-8"))
        # joblib files are only ever loaded after the SHA-256 check above (trusted training pipeline output).
        fm.if_res = joblib.load(checked(f"anomaly_detector/farm_{farm}/iforest_residual.joblib"))
        fm.if_raw = joblib.load(checked(f"anomaly_detector/farm_{farm}/iforest_raw.joblib"))
    return fm


def load_all(artifacts: Path, verify: bool = True) -> dict[str, FarmModels]:
    manifest = load_manifest(Path(artifacts))
    return {farm: load_farm(Path(artifacts), farm, manifest, verify) for farm in manifest.get("farms", [])}
