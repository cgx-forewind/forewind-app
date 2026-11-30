"""Forewind inference engine — the single scoring code path used by BOTH the training/evaluation pipeline and the
backend. Loads only artifacts listed (with SHA-256) in ml/artifacts/model_manifest.json.

Pipeline per wind farm:
    Gold features --XGBoost normal-behaviour models--> expected value per monitored channel
        -> residual = measured - expected -> standardised residual z (per-turbine bias / robust sigma from
           out-of-fold training residuals; masked when the turbine is not in a normal operating status)
        -> detectors: residual-only (rolling |z|), CUSUM change detection, Isolation Forest (raw sensors),
           Isolation Forest on residual features ("combined")
        -> persistent score (12 h rolling median) -> risk index + green/yellow/red with hysteresis
    Phase 2 adds the "evidence" detector (ml/inference/evidence.py): per-channel normalised evidence, thresholds
    calibrated to a false-alarm budget on healthy data, and a red level reachable only through reliable bearing
    channels. Each channel's normal-behaviour model may be XGBoost, an XGBoost quantile model, LightGBM, CatBoost
    or a set of operating-regime XGBoost models (selected per channel by ml/training/benchmark_nbm.py).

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
DETECTORS = ("residual", "cusum", "iforest_raw", "combined", "evidence")
LEGACY_DETECTORS = DETECTORS[:4]
REGIMES = (("idle", -9.0, 0.05), ("partial", 0.05, 0.6), ("high", 0.6, 9.0))  # fraction of observed rated power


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


class ChannelModel:
    """One channel's normal-behaviour model behind a uniform predict / TreeSHAP interface."""

    def __init__(self, kind: str, model, features: list):
        self.kind, self.model, self.features = kind, model, features

    def _dm(self, X):
        import xgboost as xgb

        return xgb.DMatrix(X, feature_names=self.features, missing=np.nan)

    def _one(self, model, X, contrib=False):
        if self.kind in ("xgboost", "xgb_quantile", "regime"):
            out = model.predict(self._dm(X), pred_contribs=contrib)
            return out[:, 1] if (self.kind == "xgb_quantile" and not contrib and out.ndim > 1) else out  # column 1 = median
        if self.kind == "lightgbm":
            return model.predict(X, pred_contrib=contrib)
        if self.kind == "catboost":
            if contrib:
                from catboost import Pool

                return model.get_feature_importance(Pool(X), type="ShapValues")
            return model.predict(X)
        raise ArtifactError(f"unknown model kind: {self.kind}")

    def predict(self, X: np.ndarray, load: np.ndarray | None = None, contrib: bool = False) -> np.ndarray:
        if self.kind != "regime":
            return np.asarray(self._one(self.model, X, contrib), dtype=np.float64)
        out = np.full((len(X), X.shape[1] + 1) if contrib else len(X), np.nan, dtype=np.float64)
        load = np.zeros(len(X)) if load is None else np.nan_to_num(load, nan=0.0)
        for name, lo, hi in REGIMES:
            m = (load >= lo) & (load < hi)
            if m.any():
                out[m] = self._one(self.model[name], X[m], contrib)
        return out

    def save(self, directory: Path, ch: str) -> list:
        """Write the model in its library's native, non-executable format. Returns the file names."""
        def booster(m):
            b = m.get_booster() if hasattr(m, "get_booster") else m
            b.feature_names = self.features
            return b

        if self.kind in ("xgboost", "xgb_quantile"):
            booster(self.model).save_model(str(directory / f"{ch}.json"))
            return [f"{ch}.json"]
        if self.kind == "regime":
            for name, m in self.model.items():
                booster(m).save_model(str(directory / f"{ch}__{name}.json"))
            return [f"{ch}__{name}.json" for name in self.model]
        if self.kind == "lightgbm":
            (self.model.booster_ if hasattr(self.model, "booster_") else self.model).save_model(str(directory / f"{ch}.lgb.txt"))
            return [f"{ch}.lgb.txt"]
        self.model.save_model(str(directory / f"{ch}.cbm"), format="cbm")
        return [f"{ch}.cbm"]

    @classmethod
    def load(cls, kind: str, ch: str, features: list, checked) -> "ChannelModel":
        """`checked(name)` returns the path only after the SHA-256 check against the model manifest."""
        import xgboost as xgb

        def booster(name):
            b = xgb.Booster()
            b.load_model(str(checked(name)))
            return b

        if kind in ("xgboost", "xgb_quantile"):
            return cls(kind, booster(f"{ch}.json"), features)
        if kind == "regime":
            return cls(kind, {name: booster(f"{ch}__{name}.json") for name, _, _ in REGIMES}, features)
        if kind == "lightgbm":
            import lightgbm as lgb

            return cls(kind, lgb.Booster(model_file=str(checked(f"{ch}.lgb.txt"))), features)
        if kind == "catboost":
            from catboost import CatBoostRegressor

            m = CatBoostRegressor()
            m.load_model(str(checked(f"{ch}.cbm")), format="cbm")
            return cls(kind, m, features)
        raise ArtifactError(f"unknown model kind in config: {kind}")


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
    def rated(self, asset) -> float:
        c = self.curves.get(str(int(asset))) or {}
        return float(c.get("rated_power_p99.5") or 1.0)

    def _load(self, df: pd.DataFrame) -> np.ndarray:
        """Load as a fraction of the turbine's observed rated power (only used by regime models / regime scaling)."""
        rated = df["asset_id"].map(self.rated).to_numpy(dtype=np.float64)
        return np.nan_to_num(df["power"].to_numpy(dtype=np.float64) / np.maximum(rated, 1e-9), nan=0.0)

    def predict_expected(self, df: pd.DataFrame) -> pd.DataFrame:
        missing = [c for c in self.features if c not in df.columns]
        if missing:
            raise ValueError(f"feature schema mismatch — missing columns: {missing}")
        X = df[self.features].to_numpy(dtype=np.float32)
        load = self._load(df) if any(m.kind == "regime" for m in self.boosters.values()) else None
        return pd.DataFrame({f"pred_{ch}": self.boosters[ch].predict(X, load) for ch in self.channels}, index=df.index)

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
            g = g.assign(**new)
            return self._evidence(g) if self.detector.get("design") else g

        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            out = per_asset_grid(df, fn)
        any_z = out[[f"z_{c}" for c in chans]].notna().any(axis=1)
        out.loc[~any_z, "s_cusum"] = np.nan  # no evidence on rows without a valid residual
        return out

    # ---------------------------------------------------------------- phase-2 evidence detector
    def reliable(self, ch: str) -> bool:
        r = (self.detector.get("reliability") or {}).get(ch)
        return True if r is None else bool(r.get("reliable"))

    def evidence_statistics(self, g: pd.DataFrame, design: dict) -> dict:
        """Per-channel causal statistic T_c on a regular-grid frame of ONE turbine (see ml/inference/evidence.py)."""
        from ml.inference import evidence as evd

        asset = g["asset_id"].dropna().iloc[0]
        out = {}
        for ch in self.channels:
            st = self.resid_stats.get("assets", {}).get(str(int(asset)), {}).get(ch) or self.resid_stats["pooled"][ch]
            out[ch] = evd.statistic(evd.scaled_residual(g, ch, design, st, self.rated(asset)), design)
        return out

    def _evidence(self, g: pd.DataFrame) -> pd.DataFrame:
        from ml.inference import evidence as evd

        design, norm = self.detector["design"], self.detector.get("evidence_norm")
        T = self.evidence_statistics(g, design)
        if norm is None:  # training time, before the normalisers exist: expose the raw statistics only
            return g.assign(**{f"t_{ch}": T[ch] for ch in self.channels})
        asset = str(int(g["asset_id"].dropna().iloc[0]))
        E = {ch: T[ch] / max(float(norm.get("assets", {}).get(asset, {}).get(ch) or norm["pooled"][ch]), 1e-6) for ch in self.channels}
        score, red, lead = evd.aggregate(E, design, {c: self.reliable(c) for c in self.channels}, {c: bool(self.channel_meta[c]["bearing"]) for c in self.channels})
        names = np.array(self.channels + [""], dtype=object)
        return g.assign(**{f"ev_{ch}": E[ch].astype("float32") for ch in self.channels}, s_evidence=score, s_evidence_red=red, lead_channel=names[lead])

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
        if self.detector.get("chosen") == "evidence":
            return self._add_risk_evidence(df)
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

    def _add_risk_evidence(self, df: pd.DataFrame) -> pd.DataFrame:
        """Yellow: persistent turbine evidence over a threshold calibrated to a healthy false-alarm budget.
        Red: persistent evidence of RELIABLE BEARING channels only over its own (stricter) threshold."""
        from ml.inference import evidence as evd

        th, design = self.detector["thresholds"], self.detector["design"]
        ty, tr, tp = float(th["yellow"]), float(th["red"]), float(th["pointwise"])
        ef, hold = float(design["exit_factor"]), int(design["hold_rows"])

        def fn(g: pd.DataFrame) -> pd.DataFrame:
            sv = g["score"].to_numpy(dtype=np.float64)
            p = evd.persistent(sv, int(design["persist_rows"]))
            pr = evd.persistent(g["s_evidence_red"].to_numpy(dtype=np.float64), int(design.get("red_persist_rows", 144)))
            yellow = evd.hysteresis(p, ty, ef * ty, hold)
            red = evd.hysteresis(pr, tr, ef * tr, hold) if np.isfinite(tr) else np.zeros(len(g), bool)
            level = np.where(red, 2, np.where(yellow, 1, 0)).astype(np.int8)
            step = np.where(np.isnan(sv), 0, np.where(sv >= tp, 1, -1))
            crit = np.zeros(len(g), dtype=np.int32)
            c = 0
            for i in range(len(g)):  # CARE criticality counter (floor 0)
                c = max(c + step[i], 0)
                crit[i] = c
            return g.assign(persistent=p, persistent_red=pr, risk_index=evd.risk_index(p, pr, level, th), level=level, criticality=crit)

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
        X = row[self.features].to_numpy(dtype=np.float32).reshape(1, -1)
        pw = row.get("power")
        load = np.array([(0.0 if pw is None or pw != pw else float(pw)) / max(self.rated(row["asset_id"]), 1e-9)])
        contrib = np.asarray(self.boosters[ch].predict(X, load, contrib=True))
        contrib = contrib.reshape(-1, len(self.features) + 1)  # exact TreeSHAP values, last = base value
        contrib = contrib[1] if (self.boosters[ch].kind == "xgb_quantile" and len(contrib) > 1) else contrib[0]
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
                "evidence": _f(row.get(f"ev_{ch}")), "reliable": self.reliable(ch),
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
def inflate(gz: Path) -> Path:
    """Decompress `<name>.gz` into a per-process-user temporary directory and return the path of the plain file."""
    import gzip
    import shutil
    import tempfile

    out_dir = Path(tempfile.gettempdir()) / "forewind_artifacts" / hashlib.sha256(str(gz.resolve()).encode()).hexdigest()[:16]
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / gz.name[:-3]
    if not out.exists() or out.stat().st_mtime < gz.stat().st_mtime:
        tmp = out.with_suffix(out.suffix + ".part")
        with gzip.open(gz, "rb") as src, tmp.open("wb") as dst:
            shutil.copyfileobj(src, dst, 1 << 20)
        tmp.replace(out)
    return out


def load_manifest(artifacts: Path) -> dict:
    p = artifacts / "model_manifest.json"
    if not p.exists():
        raise ArtifactError(f"model manifest not found at {p} — run the training pipeline (scripts/train).")
    return json.loads(p.read_text(encoding="utf-8"))


def load_farm(artifacts: Path, farm: str, manifest: dict | None = None, verify: bool = True, with_detector: bool = True) -> FarmModels:
    """Load one farm's models. With verify=True every file must match the SHA-256 recorded by the training pipeline."""
    artifacts = Path(artifacts)

    def checked(rel: str) -> Path:
        p = artifacts / rel
        if not p.exists() and (artifacts / (rel + ".gz")).exists():
            # deployment packaging (Databricks Apps rejects files over 10 MB): the file ships gzip-compressed and is
            # inflated to a temporary directory; the SHA-256 check below still runs on the ORIGINAL bytes
            p = inflate(artifacts / (rel + ".gz"))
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
    kinds = {ch: (cfg.get("models") or {}).get(ch, {}).get("kind", "xgboost") for ch in cfg["channels"]}  # phase-1 configs: XGBoost
    boosters = {ch: ChannelModel.load(kinds[ch], ch, cfg["features"], lambda name: checked(f"normal_behavior/farm_{farm}/{name}")) for ch in cfg["channels"]}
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
