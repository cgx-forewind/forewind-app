"""Historical replay data source + model inference.

Sensor values come from the replay pack (real CARE to Compare records, Gold features). The trained models are
loaded ONCE at startup; when a scenario starts the engine scores the scenario frame once (batch inference) and
caches it. Every feature, residual statistic and alert state is causal, so reading the cached frame up to the
replay cursor is identical to scoring row by row as data arrives.

data_mode = "historical_replay": source timestamps are real; for display the replay cursor is mapped to the
wall clock ("time-shifted"). The source timestamp is always returned next to the shifted one.
"""
from __future__ import annotations

import json
import logging
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pandas as pd

from ..config import ROOT, settings

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from ml.inference import engine as ml_engine  # noqa: E402

log = logging.getLogger("rotoriq.replay")
LEVELS = {0: "green", 1: "yellow", 2: "red"}
DATA_SOURCE = "CARE to Compare (Zenodo 10.5281/zenodo.10958774, CC BY-SA 4.0)"


def tid(farm: str, asset: int) -> str:
    return f"{farm}-{int(asset):02d}"


class Replay:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.models: dict = {}
        self.manifest: dict | None = None
        self.catalog: dict = {"scenarios": []}
        self.load_error: str | None = None
        self.metrics: dict | None = None
        self.scenario: dict | None = None
        self.frame: pd.DataFrame | None = None  # scored frame of the active scenario
        self.by_turbine: dict[str, pd.DataFrame] = {}
        self.cursor: pd.Timestamp | None = None
        self.start_ts: pd.Timestamp | None = None
        self.end_ts: pd.Timestamp | None = None
        self.run_id: str = "none"
        self.inference_seconds: float | None = None

    # ------------------------------------------------------------------ startup
    def load(self) -> None:
        art = settings.artifacts_dir
        try:
            self.manifest = ml_engine.load_manifest(art)
            self.models = ml_engine.load_all(art, verify=True)
            cat = art / "replay" / "catalog.json"
            self.catalog = json.loads(cat.read_text(encoding="utf-8")) if cat.exists() else {"scenarios": []}
            ev = art / "evaluation_metrics.json"
            self.metrics = json.loads(ev.read_text(encoding="utf-8")) if ev.exists() else None
            self.load_error = None
            log.info("models loaded: version=%s farms=%s", self.manifest.get("version"), list(self.models))
        except Exception as e:  # noqa: BLE001 — explicit unavailable state, never a silent fallback
            self.models, self.manifest, self.load_error = {}, None, f"{type(e).__name__}: {e}"
            log.error("model artifacts unavailable: %s", self.load_error)

    @property
    def ready(self) -> bool:
        return bool(self.models) and self.frame is not None

    @property
    def model_version(self) -> str | None:
        return (self.manifest or {}).get("version")

    def scenarios(self) -> list[dict]:
        return self.catalog.get("scenarios", [])

    # ------------------------------------------------------------------ scenario control
    def start(self, scenario_id: str) -> dict:
        sc = next((s for s in self.scenarios() if s["id"] == scenario_id), None)
        if sc is None:
            raise KeyError(f"unknown scenario '{scenario_id}'")
        if not sc.get("available"):
            raise ValueError(sc.get("reason", "scenario not available"))
        if sc["farm"] not in self.models:
            raise RuntimeError(f"models for farm {sc['farm']} are not loaded: {self.load_error}")
        # score OUTSIDE the lock (seconds), then swap the whole scenario state in one step under the lock, so a reader
        # holding the lock (the polled snapshot) never sees turbines of one farm with the frame of another
        gold = pd.read_parquet(settings.artifacts_dir / "replay" / sc["file"])
        t0 = time.time()
        scored = self.models[sc["farm"]].score_frame(gold)  # <- trained-model inference
        seconds = round(time.time() - t0, 3)
        scored = scored.sort_values(["asset_id", "ts"]).reset_index(drop=True)
        by_turbine = {tid(sc["farm"], a): d.reset_index(drop=True) for a, d in scored.groupby("asset_id")}
        with self.lock:
            self.inference_seconds = seconds
            self.frame = scored
            self.by_turbine = by_turbine
            self.scenario = sc
            self.start_ts = pd.Timestamp(sc["source_window"][0])
            self.end_ts = pd.Timestamp(sc["source_window"][1])
            self.cursor = self.start_ts
            self.run_id = f"{scenario_id}-{int(time.time())}"
            log.info("scenario %s started: %d rows scored in %.2fs", scenario_id, len(scored), self.inference_seconds)
            return self.status()

    def advance(self, hours: float | None = None, until: str | None = None, max_hours: float = 24 * 60) -> dict:
        """Move the cursor forward. `until` in {"yellow","red"} stops at the first row where the focus turbine
        reaches that level according to the model output; if it never does, the cursor stops at the end and the
        response says so (nothing is forced)."""
        with self.lock:
            if not self.ready:
                raise RuntimeError("no scenario is running")
            old = self.cursor
            target = min(old + pd.Timedelta(hours=hours if hours is not None else max_hours), self.end_ts)
            reached = None
            if until in ("yellow", "red"):
                want = 1 if until == "yellow" else 2
                d = self.by_turbine[self.scenario["focus_turbine_id"]]
                hit = d[(d["ts"] > old) & (d["ts"] <= target) & (d["level"] >= want)]
                if not hit.empty:
                    target = hit["ts"].iloc[0]
                    reached = True
                else:
                    reached = False
            self.cursor = target
            return {**self.status(), "advanced_from": str(old), "until": until, "reached": reached, "transitions": self.transitions(old, target)}

    def transitions(self, old: pd.Timestamp, new: pd.Timestamp) -> list[dict]:
        """Alert-level changes produced by the model between two cursor positions, in chronological order."""
        out = []
        for turbine, d in self.by_turbine.items():
            prev = d[d["ts"] <= old]
            last = int(prev["level"].iloc[-1]) if len(prev) else 0
            seg = d[(d["ts"] > old) & (d["ts"] <= new)]
            lv = seg["level"].to_numpy()
            for i in np.nonzero(np.diff(np.r_[last, lv]) != 0)[0]:
                out.append({"turbine_id": turbine, "ts": seg["ts"].iloc[i], "from": LEVELS[int(last if i == 0 else lv[i - 1])], "to": LEVELS[int(lv[i])],
                            "risk_index": _f(seg["risk_index"].iloc[i])})
        return sorted(out, key=lambda t: t["ts"])

    def status(self) -> dict:
        if not self.ready:
            return {"running": False, "data_mode": "unavailable", "reason": self.load_error or "no scenario started"}
        sc = self.scenario
        return {"running": True, "scenario_id": sc["id"], "run_id": self.run_id, "data_mode": "historical_replay", "data_source": DATA_SOURCE,
                "farm": sc["farm"], "site": sc["site"], "event_id": sc["event_id"], "focus_turbine_id": sc["focus_turbine_id"],
                "care_label": sc["care_label"], "care_description": sc["care_description"], "partition": sc["partition"],
                "source_cursor": str(self.cursor), "source_start": str(self.start_ts), "source_end": str(self.end_ts),
                "progress": float((self.cursor - self.start_ts) / max(self.end_ts - self.start_ts, pd.Timedelta(minutes=10))),
                "at_end": bool(self.cursor >= self.end_ts), "time_shift_note": "display time = source time shifted so that the replay cursor is 'now'",
                "model_version": self.model_version, "inference_seconds": self.inference_seconds}

    # ------------------------------------------------------------------ reads
    def shift_ms(self) -> int:
        return int(time.time() * 1000) - int(self.cursor.value // 1_000_000)

    def to_wall(self, ts: pd.Timestamp) -> int:
        return int(pd.Timestamp(ts).value // 1_000_000) + self.shift_ms()

    def turbines(self) -> list[str]:
        return sorted(self.by_turbine)

    def fm(self):
        return self.models[self.scenario["farm"]]

    def rows(self, turbine: str, hours: float | None = None, upto: pd.Timestamp | None = None) -> pd.DataFrame:
        d = self.by_turbine[turbine]
        upto = upto if upto is not None else self.cursor
        m = d["ts"] <= upto
        if hours is not None:
            m &= d["ts"] > upto - pd.Timedelta(hours=hours)
        return d[m]

    def latest(self, turbine: str) -> pd.Series | None:
        d = self.rows(turbine)
        return None if d.empty else d.iloc[-1]

    def future(self, turbine: str, hours: float) -> pd.DataFrame:
        """Dataset rows AFTER the cursor — used only as a clearly-labelled hindcast 'forecast' of wind for the optimiser."""
        d = self.by_turbine[turbine]
        return d[(d["ts"] > self.cursor) & (d["ts"] <= self.cursor + pd.Timedelta(hours=hours))]


def _f(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return None if np.isnan(v) else v


replay = Replay()
