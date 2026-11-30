# Databricks notebook source
# MAGIC %md
# MAGIC # Forewind 03 — train, evaluate, track and register
# MAGIC Runs `ml/training/train_all.py` (same code as local) with MLflow tracking on Databricks, registers the logged
# MAGIC bearing normal-behaviour models in Unity Catalog and copies the verified artifact folder next to the app code.
# MAGIC NOT executed by the authors (no workspace was available).

# COMMAND ----------
dbutils.widgets.text("catalog", "main"); dbutils.widgets.text("schema", "forewind"); dbutils.widgets.text("volume", "raw")  # noqa: F821,E702
catalog, schema, volume = (dbutils.widgets.get(k) for k in ("catalog", "schema", "volume"))  # noqa: F821
VOL = f"/Volumes/{catalog}/{schema}/{volume}"

# COMMAND ----------
import json
import os
import pathlib
import shutil
import sys

os.environ["MLFLOW_TRACKING_URI"] = "databricks"
os.environ["MLFLOW_EXPERIMENT_NAME"] = "/Shared/forewind-predictive-maintenance"
os.environ["FOREWIND_DATA_DIR"] = VOL
os.environ["FOREWIND_ARTIFACTS_DIR"] = f"{VOL}/artifacts"
repo = os.path.dirname(os.path.dirname(os.getcwd())) if os.getcwd().endswith("notebooks") else os.getcwd()
sys.path.insert(0, repo)
import mlflow  # noqa: E402

mlflow.set_registry_uri("databricks-uc")
sys.argv = ["train_all.py", "--skip-prepare"]
from ml.training import train_all  # noqa: E402

train_all.main()

# COMMAND ----------
# Register the models logged by the run (one bearing normal-behaviour model per farm, with signature)
man = json.loads((pathlib.Path(os.environ["FOREWIND_ARTIFACTS_DIR"]) / "model_manifest.json").read_text())
run = mlflow.search_runs(experiment_names=[os.environ["MLFLOW_EXPERIMENT_NAME"]], order_by=["start_time DESC"], max_results=1).iloc[0]
client = mlflow.MlflowClient()
for lm in client.search_logged_models(experiment_ids=[run.experiment_id]):
    if lm.source_run_id == run.run_id:
        mv = mlflow.register_model(lm.model_uri, f"{catalog}.{schema}.{lm.name}")
        print("registered", mv.name, mv.version, "for", man["version"])

# COMMAND ----------
# Ship the verified artifact folder with the app source (the app loads ONLY files listed in model_manifest.json)
shutil.copytree(os.environ["FOREWIND_ARTIFACTS_DIR"], os.path.join(repo, "ml", "artifacts"), dirs_exist_ok=True)
