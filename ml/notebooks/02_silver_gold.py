# Databricks notebook source
# MAGIC %md
# MAGIC # Forewind 02 — Silver + Gold
# MAGIC Runs the exact local pipeline (`ml/datasets/preprocess.py`, `ml/features/build_features.py`: per-dataset clock
# MAGIC alignment, cleaning, causal features) against the Volume and publishes the results as Delta tables.
# MAGIC Farms A+B fit in driver memory (~1 M rows); for larger fleets port the rolling features to Spark windows.
# MAGIC NOT executed by the authors (no workspace was available).

# COMMAND ----------
dbutils.widgets.text("catalog", "main"); dbutils.widgets.text("schema", "forewind"); dbutils.widgets.text("volume", "raw")  # noqa: F821,E702
catalog, schema, volume = (dbutils.widgets.get(k) for k in ("catalog", "schema", "volume"))  # noqa: F821
VOL = f"/Volumes/{catalog}/{schema}/{volume}"

# COMMAND ----------
import os
import sys

os.environ["FOREWIND_DATA_DIR"] = VOL  # ml/common.py: raw/, processed/, validation/, manifests/ under this directory
os.environ["FOREWIND_ARTIFACTS_DIR"] = f"{VOL}/artifacts"
repo = os.path.dirname(os.path.dirname(os.getcwd())) if os.getcwd().endswith("notebooks") else os.getcwd()
sys.path.insert(0, repo)
import pandas as pd  # noqa: E402

from ml import common as C  # noqa: E402
from ml.datasets import preprocess  # noqa: E402
from ml.features import build_features  # noqa: E402

# download.py stores raw files under <DATA>/raw/<dataset>; notebook 01 wrote them to the Volume root
preprocess.RAW = C.RAW = __import__("pathlib").Path(VOL)
for farm in ("A", "B"):
    preprocess.care_farm(farm)
    build_features.build(farm)
preprocess.siemens()

# COMMAND ----------
for farm in ("A", "B"):
    f = farm.lower()
    for src, table in ((C.SILVER / f"care_farm_{farm}.parquet", f"silver_care_farm_{f}"), (C.SILVER / f"care_farm_{farm}_events.parquet", f"silver_care_farm_{f}_events"),
                       (C.GOLD / f"care_farm_{farm}_features.parquet", f"gold_care_farm_{f}_features")):
        spark.createDataFrame(pd.read_parquet(src)).write.mode("overwrite").option("overwriteSchema", True).saveAsTable(f"{catalog}.{schema}.{table}")  # noqa: F821
