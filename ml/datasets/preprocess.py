"""Bronze -> Silver for the CARE wind farms, the Siemens case and (optionally) the Greek farm.

    python ml/datasets/preprocess.py                # farms A and B + siemens
    python ml/datasets/preprocess.py --farms A      # quick mode subset

Bronze  = the untouched files under data/raw (never modified).
Silver  = one cleaned row per (asset, timestamp):
          timestamp parsing, sort, exact-duplicate removal, canonical sensor names + units (official metadata),
          invalid-reading masking (-> NaN, never imputed), status flags, operating flag, gap tracking,
          sensor availability, and membership of every row in train / prediction partitions.
          CARE time stamps are anonymised per dataset, so datasets of the same turbine are first aligned by
          sensor-content matching into one canonical timeline per turbine ("series").
No interpolation is performed anywhere: gaps, maintenance and failures stay missing.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ml.common import FARMS, INPUTS, NORMAL_STATUS, RAW, SILVER, STEP_MIN  # noqa: E402

TEMP_RANGE = (-40.0, 200.0)  # °C — physically implausible readings outside are masked
LIMITS = {"wind": (0, 60), "power": (-500, 20000), "rotor_rpm": (-1, 60), "gen_rpm": (-50, 4000), "ambient": (-40, 60)}


def care_farm(farm: str) -> dict:
    cfg = FARMS[farm]
    base = next(p for p in (RAW / "care" / "extracted").rglob(cfg["dir"]) if p.is_dir())
    ev = pd.read_csv(base / "event_info.csv", sep=";")
    ev = ev.rename(columns={"asset": "asset_id"})
    for c in ("event_start", "event_end"):
        ev[c] = pd.to_datetime(ev[c])
    need = {v for v in cfg["inputs"].values()} | {c for ch in cfg["channels"].values() for c in ch["cols"]} | {cfg["gust"]}
    meta_cols = ["time_stamp", "asset_id", "id", "train_test", "status_type_id"]
    frames, windows, report = [], [], {"datasets": {}}
    for _, e in ev.iterrows():
        f = base / "datasets" / f"{int(e.event_id)}.csv"
        head = pd.read_csv(f, sep=";", nrows=0).columns
        missing = sorted(need - set(head))
        if missing:
            raise RuntimeError(f"{f.name}: expected columns missing: {missing}")
        df = pd.read_csv(f, sep=";", usecols=meta_cols + sorted(need))
        df["ts"] = pd.to_datetime(df["time_stamp"])
        df = df.sort_values("ts")
        n_raw = len(df)
        df = df.drop_duplicates(subset=["ts"], keep="first")
        is_pred = df["train_test"].astype(str).str.lower().eq("prediction")
        pred, train = df[is_pred], df[~is_pred]
        windows.append({
            "farm": farm, "event_id": int(e.event_id), "asset_id": int(e.asset_id), "label": e.event_label,
            "description": None if pd.isna(e.event_description) else str(e.event_description),
            "event_start": e.event_start, "event_end": e.event_end,
            "train_start": train["ts"].min(), "train_end": train["ts"].max(),
            "pred_start": pred["ts"].min(), "pred_end": pred["ts"].max(),
            "n_train": int(len(train)), "n_pred": int(len(pred)),
        })
        report["datasets"][int(e.event_id)] = {"rows": n_raw, "duplicate_timestamps_removed": n_raw - len(df),
                                               "train_values": sorted(df["train_test"].astype(str).unique().tolist()),
                                               "status_counts": {int(k): int(v) for k, v in df["status_type_id"].value_counts().items()}}
        df["event_id"] = int(e.event_id)
        frames.append(df.drop(columns=["time_stamp", "id"]))
        print(f"  [{farm}] event {int(e.event_id):>3} asset {int(e.asset_id):>2} {e.event_label:8s} rows={len(df):,} pred={len(pred):,}", flush=True)
    allrows = pd.concat(frames, ignore_index=True)
    # --- CARE anonymises time stamps PER DATASET: two datasets of the same turbine can contain the same physical
    # rows under different clocks. Align them by content (hash of the raw sensor tuple) so that every turbine gets
    # one consistent "canonical" timeline. Without this step, prediction-window data of one dataset would leak into
    # the training part of another one.
    hcols = sorted(need) + ["status_type_id"]
    allrows["h"] = pd.util.hash_pandas_object(allrows[hcols], index=False).to_numpy()
    offsets, series_of, align_log = {}, {}, []
    for asset, sub in allrows.groupby("asset_id"):
        eids = sorted(sub["event_id"].unique())
        uniq = {e: sub[sub.event_id == e].drop_duplicates("h", keep=False)[["h", "ts"]] for e in eids}
        edges = {e: [] for e in eids}
        for i, ei in enumerate(eids):
            for ej in eids[i + 1:]:
                m = uniq[ei].merge(uniq[ej], on="h", suffixes=("_i", "_j"))
                if len(m) < 500:
                    continue
                d = (m["ts_j"] - m["ts_i"])
                mode = d.mode().iloc[0]
                share = float((d == mode).mean())
                align_log.append({"asset_id": int(asset), "event_i": int(ei), "event_j": int(ej), "matched_rows": int(len(m)),
                                  "offset_minutes": float(mode.total_seconds() / 60), "agreement": share})
                if share >= 0.98:
                    edges[ei].append((ej, mode))
                    edges[ej].append((ei, -mode))
        comp = 0
        for root in eids:
            if root in offsets:
                continue
            offsets[root], series_of[root] = pd.Timedelta(0), f"{int(asset)}_{comp}"
            stack = [root]
            while stack:
                cur = stack.pop()
                for nxt, d in edges[cur]:
                    if nxt not in offsets:
                        offsets[nxt] = offsets[cur] + d  # ts_local(nxt) = ts_canonical + offsets[nxt]
                        series_of[nxt] = series_of[root]
                        stack.append(nxt)
            comp += 1
    allrows["ts_local"] = allrows["ts"]
    allrows["ts"] = allrows["ts"] - allrows["event_id"].map(offsets)
    allrows["series"] = allrows["event_id"].map(series_of)
    for w_ in windows:
        off = offsets[w_["event_id"]]
        w_["series"] = series_of[w_["event_id"]]
        w_["offset_minutes"] = float(off.total_seconds() / 60)
        for k in ("event_start", "event_end", "train_start", "train_end", "pred_start", "pred_end"):
            w_[k + "_local"] = w_[k]
            w_[k] = w_[k] - off
    key = ["series", "ts"]
    probe = cfg["inputs"]["power"]
    grp = allrows.groupby(key)[probe]
    spread = grp.max() - grp.min()
    report["alignment"] = align_log
    report["series"] = sorted(set(series_of.values()))
    report["overlap_rows"] = int((allrows.duplicated(key, keep=False)).sum())
    report["overlap_inconsistent_rows_after_alignment"] = int((spread.abs() > 1e-6).sum())
    tl = allrows.sort_values(key + ["event_id"]).drop_duplicates(key, keep="first").drop(columns=["event_id", "train_test", "h", "ts_local"]).reset_index(drop=True)

    out = pd.DataFrame({"farm": farm, "series": tl["series"], "asset_id": tl["asset_id"].astype("int32"), "ts": tl["ts"], "status_type_id": tl["status_type_id"].astype("int8")})
    invalid = pd.Series(0, index=tl.index)
    for name in INPUTS:
        v = tl[cfg["inputs"][name]].astype("float64")
        lo, hi = LIMITS[name]
        bad = (v < lo) | (v > hi)
        invalid += bad.astype(int)
        out[name] = v.mask(bad).astype("float32")
    g = tl[cfg["gust"]].astype("float64")
    out["gust"] = g.mask((g < 0) | (g > 90)).astype("float32")
    for name, ch in cfg["channels"].items():
        v = tl[ch["cols"]].astype("float64")
        if ch["unit"] == "°C":
            bad = (v < TEMP_RANGE[0]) | (v > TEMP_RANGE[1])
            invalid += bad.sum(axis=1)
            v = v.mask(bad)
        out[name] = v.mean(axis=1, skipna=True).astype("float32")  # NaN only if every contributing sensor is missing
    out["n_invalid"] = invalid.astype("int16")
    out["is_normal"] = out["status_type_id"].isin(NORMAL_STATUS)
    out["operating"] = (out["power"] > 0) & (out["rotor_rpm"] > 0.5)
    out = out.sort_values(["series", "ts"]).reset_index(drop=True)
    gap = out.groupby("series")["ts"].diff().dt.total_seconds().div(60)
    out["gap_before_min"] = gap.fillna(STEP_MIN).astype("float32")
    # --- partition membership (official CARE train / prediction parts)
    w = pd.DataFrame(windows)
    out["in_prediction"] = False
    out["in_train"] = False
    for r in w.itertuples():
        m = out["series"].eq(r.series)
        out.loc[m & out["ts"].between(r.pred_start, r.pred_end), "in_prediction"] = True
        out.loc[m & out["ts"].between(r.train_start, r.train_end), "in_train"] = True
    # A row is usable for model fitting only if it is never part of ANY prediction window of its asset.
    out["fit_eligible"] = out["in_train"] & ~out["in_prediction"]
    SILVER.mkdir(parents=True, exist_ok=True)
    out.to_parquet(SILVER / f"care_farm_{farm}.parquet", index=False)
    w.to_parquet(SILVER / f"care_farm_{farm}_events.parquet", index=False)
    chans = list(cfg["channels"])
    report.update({
        "rows": int(len(out)), "assets": sorted(int(a) for a in out["asset_id"].unique()),
        "time_range": [str(out["ts"].min()), str(out["ts"].max())],
        "rows_per_asset": {int(k): int(v) for k, v in out.groupby("asset_id").size().items()},
        "status_counts": {int(k): int(v) for k, v in out["status_type_id"].value_counts().sort_index().items()},
        "normal_fraction": float(out["is_normal"].mean()), "operating_fraction": float(out["operating"].mean()),
        "fit_eligible_rows": int(out["fit_eligible"].sum()), "prediction_rows": int(out["in_prediction"].sum()),
        "gaps_over_10min": int((out["gap_before_min"] > STEP_MIN + 0.5).sum()), "largest_gap_hours": float(out["gap_before_min"].max() / 60),
        "invalid_readings_masked": int(out["n_invalid"].sum()),
        "availability": {c: float(out[c].notna().mean()) for c in INPUTS + ["gust"] + chans},
        "events": json.loads(w.to_json(orient="records", date_format="iso")),
    })
    (SILVER / f"care_farm_{farm}_report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    print(f"  [{farm}] silver rows={len(out):,} fit_eligible={report['fit_eligible_rows']:,} prediction={report['prediction_rows']:,} "
          f"series={report['series']} overlap_inconsistent_after_alignment={report['overlap_inconsistent_rows_after_alignment']}", flush=True)
    return report


def siemens() -> dict:
    f = next((RAW / "siemens" / "extracted").glob("*.csv"))
    df = pd.read_csv(f, sep=";")
    out = pd.DataFrame({
        "ts": pd.to_datetime(df["UNIX-TS"], format="%d/%m/%Y %H:%M"),
        "wind": df["Wind speed"], "power": df["Active Power"], "rotor_rpm": df["Rotor speed"], "gen_rpm": df["Generator speed"],
        "gearbox_bearing": df["Gearbox temperature"],  # dataset description: "gearbox bearing temperature"
        "gen_temp_1": df["Generator temperature 1"], "gen_temp_2": df["Generator temperature 2"],
    }).sort_values("ts").drop_duplicates("ts").reset_index(drop=True)
    out["operating"] = (out["power"] > 0) & (out["gen_rpm"] > 50)
    out["failure_ts"] = pd.Timestamp("2012-11-09 13:00")  # documented in the dataset description
    SILVER.mkdir(parents=True, exist_ok=True)
    out.to_parquet(SILVER / "siemens.parquet", index=False)
    rep = {"rows": int(len(out)), "time_range": [str(out.ts.min()), str(out.ts.max())], "operating_fraction": float(out.operating.mean()),
           "missing": int(out.isna().sum().sum())}
    (SILVER / "siemens_report.json").write_text(json.dumps(rep, indent=1), encoding="utf-8")
    print(f"  [siemens] silver rows={len(out):,}", flush=True)
    return rep


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--farms", nargs="*", default=["A", "B"], choices=list(FARMS))
    ap.add_argument("--skip-siemens", action="store_true")
    a = ap.parse_args()
    for farm in a.farms:
        care_farm(farm)
    if not a.skip_siemens and (RAW / "siemens" / "extracted").exists():
        siemens()
    return 0


if __name__ == "__main__":
    sys.exit(main())
