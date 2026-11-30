# Databricks notebook source
# MAGIC %md
# MAGIC # Forewind 01 — dataset acquisition + Bronze
# MAGIC Downloads the public datasets into a Unity Catalog **Volume** (resumable, checksum-verified — the same
# MAGIC `ml/datasets/download.py` used locally) and registers the untouched CARE CSV files as Bronze Delta tables.
# MAGIC Prepared for the Databricks-only track; NOT executed by the authors (no workspace was available).

# COMMAND ----------
dbutils.widgets.text("catalog", "main"); dbutils.widgets.text("schema", "forewind"); dbutils.widgets.text("volume", "raw")  # noqa: F821,E702
catalog, schema, volume = (dbutils.widgets.get(k) for k in ("catalog", "schema", "volume"))  # noqa: F821
spark.sql(f"CREATE SCHEMA IF NOT EXISTS {catalog}.{schema}")  # noqa: F821
spark.sql(f"CREATE VOLUME IF NOT EXISTS {catalog}.{schema}.{volume}")  # noqa: F821
VOL = f"/Volumes/{catalog}/{schema}/{volume}"

# COMMAND ----------
import os
import pathlib
import sys

repo = os.path.dirname(os.path.dirname(os.getcwd())) if os.getcwd().endswith("notebooks") else os.getcwd()
sys.path.insert(0, repo)
from ml.datasets import download  # noqa: E402

download.RAW = pathlib.Path(VOL)  # raw files live in the Volume
download.MANIFESTS = pathlib.Path(VOL) / "manifests"
for key in ("care", "siemens", "greek"):
    print(download.acquire(key)["files"])

# COMMAND ----------
# Bronze: raw CSV -> Delta without transformation (all source columns + lineage columns)
from pyspark.sql import functions as F  # noqa: E402

for farm in ("A", "B", "C"):
    src = f"{VOL}/care/extracted/CARE_To_Compare/Wind Farm {farm}"
    (spark.read.option("header", True).option("sep", ";").option("inferSchema", True).csv(f"{src}/datasets/*.csv")  # noqa: F821
        .withColumn("_source_file", F.col("_metadata.file_path")).withColumn("_ingested_at", F.current_timestamp())
        .write.mode("overwrite").option("overwriteSchema", True).saveAsTable(f"{catalog}.{schema}.bronze_care_farm_{farm.lower()}"))
    for name in ("event_info", "feature_description"):
        (spark.read.option("header", True).option("sep", ";").csv(f"{src}/{name}.csv")  # noqa: F821
            .write.mode("overwrite").saveAsTable(f"{catalog}.{schema}.bronze_care_farm_{farm.lower()}_{name}"))
(spark.read.option("header", True).option("sep", ";").csv(f"{VOL}/siemens/extracted/*.csv")  # noqa: F821
    .write.mode("overwrite").saveAsTable(f"{catalog}.{schema}.bronze_siemens_scada"))
