"""Databricks-native integration for Forewind WITHOUT retraining.

    python scripts/databricks_native.py [--steps uc,volume,tables,mlflow,verify] [--profile rotoriq]

What it does (each step is idempotent):
  uc      create schema <catalog>.forewind and the managed volume `raw`
  volume  upload the replay pack (real CARE SCADA rows of the three demo events) and the model outputs that the
          local engine computes for them with the stored, SHA-256 verified models
  tables  build Bronze / Silver / Gold Delta tables with the team SQL warehouse (starts it; it auto-stops)
  mlflow  log the EXISTING models, recorded evaluation metrics and artifacts to a workspace MLflow experiment and
          register the logged models in Unity Catalog
  verify  read everything back and write logs/databricks_native_status.json
  runtime (not in the default list) upload everything the running system reads - trained models, advisory detector,
          replay pack, dataset manifests - to <volume>/runtime/ with an index of sizes and SHA-256 hashes; the app
          loads from there when FOREWIND_UC_VOLUME is set
  grant   (not in the default list) give the app's service principal read access: --app-principal <application ID>

Nothing here trains a model. Metrics are the ones recorded in ml/artifacts at training time.
Uses the Databricks CLI login of the given profile (OAuth); no token is read or printed.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["PATH"] = str(ROOT / "tools" / "databricks-cli") + os.pathsep + os.environ.get("PATH", "")
try:  # operating-system certificate store (TLS inspection on developer machines)
    import truststore

    truststore.inject_into_ssl()
except ImportError:
    pass

CATALOG, SCHEMA, VOLUME = os.environ.get("FOREWIND_UC_CATALOG", "team_skf"), "forewind", "raw"
FQ = f"{CATALOG}.{SCHEMA}"
VOL = f"/Volumes/{CATALOG}/{SCHEMA}/{VOLUME}"
ART = ROOT / "ml" / "artifacts"
SCEN = {"healthy": "farm_B_event_74", "yellow": "farm_B_event_53", "red": "farm_A_event_40"}
STATUS: dict = {"catalog": CATALOG, "schema": SCHEMA, "steps": {}}


def client(profile: str):
    from databricks.sdk import WorkspaceClient

    return WorkspaceClient(profile=profile)


def step_uc(w) -> None:
    from databricks.sdk.service.catalog import VolumeType

    if SCHEMA not in [s.name for s in w.schemas.list(CATALOG)]:
        w.schemas.create(name=SCHEMA, catalog_name=CATALOG, comment="Forewind predictive maintenance (team SKF): Bronze/Silver/Gold tables, demo data volume, registered models")
    if VOLUME not in [v.name for v in w.volumes.list(CATALOG, SCHEMA)]:
        w.volumes.create(catalog_name=CATALOG, schema_name=SCHEMA, name=VOLUME, volume_type=VolumeType.MANAGED, comment="Replay pack (real CARE to Compare SCADA rows) and model outputs")
    STATUS["steps"]["uc"] = {"schema": FQ, "volume": VOL}
    print("uc:", FQ, VOL)


def scored_frames() -> dict:
    """Model outputs for the three demo scenarios, computed here with the stored models (no training)."""
    os.environ.setdefault("DATABASE_URL", "sqlite://")
    import pandas as pd

    from backend.app.services.replay import replay

    replay.load()
    out = {}
    for sid, stem in SCEN.items():
        replay.start(sid)
        frames = []
        for tid, df in replay.by_turbine.items():
            d = df.reset_index() if df.index.name else df.copy()
            d.insert(0, "turbine_id", tid)
            frames.append(d)
        full = pd.concat(frames, ignore_index=True)
        keep = [c for c in full.columns if full[c].dtype.kind in "fiubM" or c in ("turbine_id", "level", "risk_level", "lead_channel", "leading_channel")]
        full = full[keep].copy()
        full.insert(0, "scenario", sid)
        full.insert(1, "model_version", replay.model_version)
        out[stem] = full
        print(f"  scored {sid}: {len(full)} rows, {len(full.columns)} columns")
    return out


def step_volume(w) -> None:
    up = []
    for f in sorted((ART / "replay").iterdir()):
        with f.open("rb") as fh:
            w.files.upload(f"{VOL}/replay/{f.name}", fh, overwrite=True)
        up.append(f"replay/{f.name}")
    for stem, df in scored_frames().items():
        buf = io.BytesIO()
        df.to_parquet(buf, index=False)
        buf.seek(0)
        w.files.upload(f"{VOL}/model_outputs/{stem}.parquet", buf, overwrite=True)
        up.append(f"model_outputs/{stem}.parquet")
    for name in ("model_manifest.json", "evaluation_metrics.json"):
        with (ART / name).open("rb") as fh:
            w.files.upload(f"{VOL}/models/{name}", fh, overwrite=True)
        up.append(f"models/{name}")
    STATUS["steps"]["volume"] = {"uploaded": up}
    print("volume:", len(up), "files uploaded")


RUNTIME_DIRS = {  # repository folder -> same relative path under <volume>/runtime/
    "ml/artifacts": lambda rel: not rel.startswith("_cache/"),
    "ml/baselines/rotoriq-20261128-3054db734d": lambda rel: not rel.startswith(("replay/", "external_validation/")),
    "data/manifests": lambda rel: True,
}


def step_runtime(w) -> None:
    """Everything the running system reads: trained models, advisory detector, replay pack, dataset manifests.
    Files are uploaded unpacked (a volume has no 10 MB limit), so `<name>.gz` deployment copies are skipped."""
    import hashlib
    from concurrent.futures import ThreadPoolExecutor

    items = []
    for folder, keep in RUNTIME_DIRS.items():
        base = ROOT / folder
        for f in sorted(p for p in base.rglob("*") if p.is_file()):
            rel = f.relative_to(base).as_posix()
            if not keep(rel) or (f.suffix == ".gz" and f.with_suffix("").exists()) or "__pycache__" in f.parts:
                continue
            items.append({"path": f"{folder}/{rel}", "size": f.stat().st_size, "sha256": hashlib.sha256(f.read_bytes()).hexdigest()})

    def up(it):
        with (ROOT / it["path"]).open("rb") as fh:
            w.files.upload(f"{VOL}/runtime/{it['path']}", fh, overwrite=True)

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(up, items))
    manifest = json.loads((ART / "model_manifest.json").read_text(encoding="utf-8"))
    index = {"uploaded_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "model_version": manifest["version"], "artifacts_dir": "ml/artifacts",
             "general_detector_dir": "ml/baselines/rotoriq-20261128-3054db734d", "files": items}
    w.files.upload(f"{VOL}/runtime/index.json", io.BytesIO(json.dumps(index, indent=1).encode()), overwrite=True)  # last: marks a complete upload
    total = sum(i["size"] for i in items)
    STATUS["steps"]["runtime"] = {"path": f"{VOL}/runtime", "files": len(items), "bytes": total, "model_version": manifest["version"], "uploaded_at": index["uploaded_at"]}
    print(f"runtime: {len(items)} files, {total / 1e6:.0f} MB -> {VOL}/runtime")


def step_grant(w, principal: str) -> None:
    """Read access for the app's service principal (application ID). Additive: nothing is revoked."""
    from databricks.sdk.service.catalog import PermissionsChange, Privilege

    if not principal:
        raise RuntimeError("--app-principal <service principal application ID> is required for the grant step")
    done = {}
    for kind, name, priv in (("catalog", CATALOG, Privilege.USE_CATALOG), ("schema", FQ, Privilege.USE_SCHEMA), ("volume", f"{FQ}.{VOLUME}", Privilege.READ_VOLUME)):
        try:
            w.grants.update(securable_type=kind, full_name=name, changes=[PermissionsChange(add=[priv], principal=principal)])
            done[name] = priv.value
        except Exception as e:  # noqa: BLE001 - report each grant on its own
            done[name] = f"FAILED {type(e).__name__}: {str(e)[:200]}"
        print(f"  grant {priv.value} on {kind} {name}: {done[name]}")
    STATUS["steps"]["grant"] = {"principal": principal, "grants": done}
    if any(str(v).startswith("FAILED") for v in done.values()):
        raise RuntimeError("not every grant succeeded")


def sql(w, wh: str, statement: str) -> list:
    from databricks.sdk.service.sql import StatementState

    r = w.statement_execution.execute_statement(statement=statement, warehouse_id=wh, wait_timeout="50s")
    while r.status.state in (StatementState.PENDING, StatementState.RUNNING):
        time.sleep(3)
        r = w.statement_execution.get_statement(r.statement_id)
    if r.status.state != StatementState.SUCCEEDED:
        raise RuntimeError(f"SQL failed: {r.status.state} {r.status.error.message if r.status.error else ''}\n{statement[:200]}")
    return (r.result.data_array or []) if r.result else []


def warehouse(w) -> str:
    whs = list(w.warehouses.list())
    wh = next((x for x in whs if "skf" in (x.name or "").lower()), None)
    if wh is None:
        raise RuntimeError("no team SQL warehouse visible")
    return wh.id


def step_tables(w) -> None:
    wh = warehouse(w)
    cols = sql(w, wh, f"SELECT * FROM read_files('{VOL}/model_outputs/', format => 'parquet', mergeSchema => true) LIMIT 0") or []
    del cols
    stmts = {
        "bronze_scada_replay": f"""CREATE OR REPLACE TABLE {FQ}.bronze_scada_replay
            COMMENT 'BRONZE. Real historical SCADA rows (CARE to Compare, 10.5281/zenodo.10958774) of the three demo events, as stored in the replay pack. No transformation.'
            AS SELECT *, _metadata.file_path AS _source_file, current_timestamp() AS _ingested_at
            FROM read_files('{VOL}/replay/*.parquet', format => 'parquet', mergeSchema => true)""",
        "silver_scada_10min": f"""CREATE OR REPLACE TABLE {FQ}.silver_scada_10min
            COMMENT 'SILVER. Bronze rows de-duplicated per turbine and timestamp, with a turbine_id key and the source event.'
            AS SELECT concat(farm, '-', lpad(cast(asset_id AS STRING), 2, '0')) AS turbine_id,
                      regexp_extract(_source_file, '(farm_[AB]_event_[0-9]+)', 1) AS source_event, * EXCEPT (_ingested_at)
            FROM {FQ}.bronze_scada_replay
            WHERE ts IS NOT NULL
            QUALIFY row_number() OVER (PARTITION BY _source_file, farm, asset_id, ts ORDER BY ts) = 1""",
        "gold_model_outputs": f"""CREATE OR REPLACE TABLE {FQ}.gold_model_outputs
            COMMENT 'GOLD. Per turbine and timestamp: outputs of the stored Forewind models (expected values, residuals, risk index and level) computed by the engine for the demo scenarios. The risk index is not a calibrated failure probability.'
            AS SELECT * FROM read_files('{VOL}/model_outputs/*.parquet', format => 'parquet', mergeSchema => true)""",
    }
    made = {}
    for name, st in stmts.items():
        sql(w, wh, st)
        made[name] = int(sql(w, wh, f"SELECT count(*) FROM {FQ}.{name}")[0][0])
        print(f"  {name}: {made[name]} rows")
    gcols = [r[0] for r in sql(w, wh, f"DESCRIBE {FQ}.gold_model_outputs")]
    level = next((c for c in ("risk_level", "level") if c in gcols), None)
    risk = next((c for c in ("risk_index", "risk", "score") if c in gcols), None)
    if level and risk:
        sql(w, wh, f"""CREATE OR REPLACE TABLE {FQ}.gold_turbine_daily_risk
            COMMENT 'GOLD. Daily summary per scenario and turbine: highest risk index and how many 10-minute rows were at each level of the primary detector (0 green, 1 yellow, 2 red).'
            AS SELECT scenario, model_version, turbine_id, cast(ts AS DATE) AS day, max({risk}) AS max_risk_index,
                      count_if({level} = 0) AS rows_green, count_if({level} = 1) AS rows_yellow, count_if({level} = 2) AS rows_red, count(*) AS rows_total
            FROM {FQ}.gold_model_outputs GROUP BY ALL""")
        made["gold_turbine_daily_risk"] = int(sql(w, wh, f"SELECT count(*) FROM {FQ}.gold_turbine_daily_risk")[0][0])
        print(f"  gold_turbine_daily_risk: {made['gold_turbine_daily_risk']} rows")
    else:
        print("  gold_turbine_daily_risk skipped: columns", gcols[:40])
    STATUS["steps"]["tables"] = {"warehouse_id": wh, "row_counts": made, "gold_columns": gcols}


def step_mlflow(w, profile: str) -> None:
    import mlflow

    me = w.current_user.me().user_name
    exp = f"/Users/{me}/forewind-predictive-maintenance"
    os.environ["MLFLOW_TRACKING_URI"] = f"databricks://{profile}"
    os.environ["MLFLOW_EXPERIMENT_NAME"] = exp
    mlflow.set_registry_uri(f"databricks-uc://{profile}")
    from ml.training import train_all

    manifest = json.loads((ART / "model_manifest.json").read_text(encoding="utf-8"))
    status = train_all.log_mlflow(list(manifest["farms"]), manifest, bool(manifest.get("quick_mode")))
    print("  mlflow:", status)
    if not status.startswith("logged"):
        raise RuntimeError(status)
    run_id = status.split("run_id=")[1].split()[0]
    mlflow.set_tracking_uri(f"databricks://{profile}")
    c = mlflow.MlflowClient()
    c.set_tag(run_id, "retrained", "false - existing artifacts and recorded metrics imported")
    run = c.get_run(run_id)
    reg = []
    for lm in c.search_logged_models(experiment_ids=[run.info.experiment_id]):
        if lm.source_run_id == run_id:
            mv = mlflow.register_model(lm.model_uri, f"{FQ}.{lm.name.lower()}", tags={"forewind_model_version": manifest["version"]})
            reg.append({"name": mv.name, "version": str(mv.version)})
            print("  registered", mv.name, "v", mv.version)
    STATUS["steps"]["mlflow"] = {"experiment": exp, "experiment_id": run.info.experiment_id, "run_id": run_id, "forewind_model_version": manifest["version"],
                                 "metrics_logged": len(run.data.metrics), "params_logged": len(run.data.params), "registered_models": reg}


def step_verify(w) -> None:
    v: dict = {}
    v["schema"] = w.schemas.get(FQ).full_name
    v["volume_files"] = sorted(f"{d.name}/{f.name}" for d in w.files.list_directory_contents(VOL) if d.is_directory for f in w.files.list_directory_contents(d.path))
    v["tables"] = sorted(t.name for t in w.tables.list(CATALOG, SCHEMA))
    v["registered_models"] = sorted(m.full_name for m in w.registered_models.list(catalog_name=CATALOG, schema_name=SCHEMA))
    STATUS["verified_read_back"] = v
    print("verify:", json.dumps(v, indent=1))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--steps", default="uc,volume,tables,mlflow,verify")
    ap.add_argument("--profile", default="rotoriq")
    ap.add_argument("--app-principal", default="", help="grant step: application ID of the app's service principal")
    a = ap.parse_args()
    w = client(a.profile)
    fns = {"uc": lambda: step_uc(w), "volume": lambda: step_volume(w), "tables": lambda: step_tables(w), "mlflow": lambda: step_mlflow(w, a.profile), "verify": lambda: step_verify(w),
           "runtime": lambda: step_runtime(w), "grant": lambda: step_grant(w, a.app_principal)}
    rc = 0
    for s in a.steps.split(","):
        try:
            fns[s]()
        except Exception as e:  # noqa: BLE001 - report every step, keep going
            rc = 1
            STATUS["steps"][s] = {"error": f"{type(e).__name__}: {str(e)[:500]}"}
            print(f"{s}: FAILED {type(e).__name__}: {str(e)[:500]}")
    out = ROOT / "logs" / "databricks_native_status.json"
    prev = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {}
    prev.setdefault("steps", {}).update(STATUS["steps"])
    prev |= {k: v for k, v in STATUS.items() if k != "steps"}
    prev["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    out.write_text(json.dumps(prev, indent=1), encoding="utf-8")
    return rc


if __name__ == "__main__":
    sys.exit(main())
