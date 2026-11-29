"""Inspect the ACTUAL downloaded files (no assumed column names) and record the findings.

    python ml/datasets/inspect_data.py            # all datasets present in data/raw
    python ml/datasets/inspect_data.py care

Writes the `inspection` section of data/manifests/<dataset>.json and prints a summary.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "data" / "raw"
MANIFESTS = ROOT / "data" / "manifests"


def _sep(path: Path) -> str:
    head = path.open("r", encoding="utf-8", errors="replace").readline()
    return ";" if head.count(";") > head.count(",") else ","


def _count_rows(path: Path) -> int:
    n = 0
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(16 << 20), b""):
            n += chunk.count(b"\n")
    return max(n - 1, 0)


def inspect_care() -> dict:
    base = RAW / "care" / "extracted"
    farms = sorted({p.parent for p in base.rglob("event_info.csv")})
    out = {"layout": "one folder per wind farm: datasets/<event_id>.csv, event_info.csv, feature_description.csv", "farms": {}}
    for farm in farms:
        ev = pd.read_csv(farm / "event_info.csv", sep=_sep(farm / "event_info.csv"))
        fd = pd.read_csv(farm / "feature_description.csv", sep=_sep(farm / "feature_description.csv"))
        files = sorted((farm / "datasets").glob("*.csv"), key=lambda p: int(p.stem) if p.stem.isdigit() else 0)
        first = pd.read_csv(files[0], sep=_sep(files[0]), nrows=2000)
        rows = {f.stem: _count_rows(f) for f in files}
        tcol = next((c for c in first.columns if "time" in c.lower()), None)
        dt = pd.to_datetime(first[tcol]).diff().dropna().mode().iloc[0] if tcol else None
        label_col = next((c for c in ev.columns if "label" in c.lower()), None)
        info = {
            "path": str(farm.relative_to(ROOT)).replace("\\", "/"),
            "n_datasets": len(files), "total_rows": int(sum(rows.values())), "rows_per_dataset": rows,
            "n_columns": int(first.shape[1]), "first_columns": list(first.columns[:12]),
            "meta_columns": [c for c in first.columns if not any(ch.isdigit() for ch in c)],
            "sampling_interval": str(dt), "timestamp_column": tcol,
            "event_info_columns": list(ev.columns),
            "event_labels": ev[label_col].value_counts().to_dict() if label_col else {},
            "assets": sorted(int(a) for a in ev[next(c for c in ev.columns if "asset" in c.lower())].unique()),
            "events": ev.to_dict(orient="records"),
            "feature_description_columns": list(fd.columns),
            "n_described_sensors": int(len(fd)),
            "feature_description": fd.to_dict(orient="records"),
            "train_test_values": first[next((c for c in first.columns if "train" in c.lower()), first.columns[0])].unique().tolist()[:5],
            "status_values_in_sample": sorted(first[next((c for c in first.columns if "status" in c.lower()), first.columns[0])].unique().tolist())[:10],
        }
        out["farms"][farm.name] = info
        print(f"[care] {farm.name}: {info['n_datasets']} datasets, {info['total_rows']:,} rows, {info['n_columns']} columns, "
              f"labels={info['event_labels']}, assets={info['assets']}, dt={info['sampling_interval']}")
    return out


def inspect_siemens() -> dict:
    f = next((RAW / "siemens" / "extracted").glob("*.csv"))
    df = pd.read_csv(f, sep=_sep(f))
    tcol = df.columns[0]
    ts = pd.to_datetime(df[tcol], format="%d/%m/%Y %H:%M")
    info = {"file": f.name, "rows": int(len(df)), "columns": list(df.columns), "timestamp_column": tcol,
            "time_range": [str(ts.min()), str(ts.max())], "sampling_interval": str(ts.diff().mode().iloc[0]),
            "missing_values": int(df.isna().sum().sum()), "duplicated_timestamps": int(ts.duplicated().sum()),
            "describe": json.loads(df.describe().round(3).to_json()),
            "documented_failure": {"component": "gearbox bearing", "timestamp": "2012-11-09 13:00", "sample_index": 1232,
                                   "source": "dataset description (Mendeley Data 10.17632/3sys4562ny.2)"},
            "note": "Column named 'UNIX-TS' actually holds dd/mm/yyyy HH:MM strings. No ambient temperature, no status column, single turbine."}
    print(f"[siemens] {info['rows']} rows, {len(df.columns)} columns, {info['time_range']}, dt={info['sampling_interval']}")
    return info


def inspect_greek() -> dict:
    f = next((RAW / "greek").glob("*.xlsx"))
    cache = ROOT / "data" / "processed" / "bronze_cache" / "greek_sheets.json"
    xl = pd.ExcelFile(f, engine="openpyxl")
    sheets = {}
    for name in xl.sheet_names:
        head = xl.parse(name, nrows=5)
        sheets[name] = {"columns": [str(c) for c in head.columns], "head": json.loads(head.head(3).to_json(orient="records", date_format="iso"))}
    info = {"file": f.name, "sheets": sheets, "n_sheets": len(sheets)}
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(info, indent=1), encoding="utf-8")
    print(f"[greek] {len(sheets)} sheets: {list(sheets)[:12]}")
    for k, v in list(sheets.items())[:2]:
        print("   ", k, v["columns"][:30])
    return info


INSPECTORS = {"care": inspect_care, "siemens": inspect_siemens, "greek": inspect_greek}


def main() -> int:
    keys = sys.argv[1:] or list(INSPECTORS)
    for k in keys:
        raw = RAW / k
        if not raw.exists():
            print(f"[{k}] not downloaded — skipping")
            continue
        try:
            insp = INSPECTORS[k]()
        except Exception as e:  # noqa: BLE001
            print(f"[{k}] inspection failed: {type(e).__name__}: {e}")
            continue
        mpath = MANIFESTS / f"{k}.json"
        man = json.loads(mpath.read_text(encoding="utf-8")) if mpath.exists() else {"dataset": k}
        man["inspection"] = insp
        mpath.write_text(json.dumps(man, indent=1, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
