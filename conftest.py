"""Test isolation: the automated tests must never use a developer's real Databricks credentials from .env.

backend.app.config reads .env with os.environ.setdefault, so a variable that is already present (even empty) wins.
Tests that need an endpoint configure their own in-process fake explicitly.
"""
import os

for _name in ("DATABRICKS_HOST", "DATABRICKS_TOKEN", "DATABRICKS_CLIENT_ID", "DATABRICKS_CLIENT_SECRET", "DATABRICKS_WORKSPACE_ID",
              "DATABRICKS_CONFIG_PROFILE", "LLM_ENDPOINT"):
    os.environ[_name] = ""

os.environ["FOREWIND_SKIP_DOTENV"] = "1"  # some tests reload the configuration after deleting variables
