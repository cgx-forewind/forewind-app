"""Process entry point used by Databricks Apps (`python -m backend.app`).

Databricks Apps requires the app to listen on 0.0.0.0 and on the port given in DATABRICKS_APP_PORT. Locally the
port is FOREWIND_PORT (default 8000 here; `scripts/forewind.py start-all` uses 8787).
"""
from __future__ import annotations

import os

import uvicorn


def main() -> None:
    port = int(os.environ.get("DATABRICKS_APP_PORT") or os.environ.get("FOREWIND_PORT") or 8000)
    # one worker: the replay state and the write lock live in this process
    uvicorn.run("backend.app.main:app", host="0.0.0.0", port=port, workers=1, timeout_graceful_shutdown=10)


if __name__ == "__main__":
    main()
