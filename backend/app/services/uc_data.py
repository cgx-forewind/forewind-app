"""Runtime data from a Unity Catalog volume.

When FOREWIND_UC_VOLUME is set (e.g. /Volumes/team_skf/forewind/raw), the engine fetches everything it needs to run
- the trained models, the advisory detector, the replay pack and the dataset manifests - from `<volume>/runtime/`
before the models are loaded, and uses that copy instead of the files shipped with the app.

`runtime/index.json` (written by `python scripts/databricks_native.py --steps runtime`) lists every file with its
size and SHA-256; each downloaded file is checked against it, and the model files are checked a second time against
`model_manifest.json` when they are loaded. Any failure (no permission, missing file, hash mismatch, time budget
exceeded) leaves the engine on the shipped files and is reported by /api/readiness - it never stops the app.

Databricks Apps does not mount /Volumes, so files are read through the Files API with the app's own service
principal, which needs USE CATALOG, USE SCHEMA and READ VOLUME.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ..config import ROOT, settings

log = logging.getLogger("forewind.uc_data")
STATUS: dict = {"source": "bundled", "reason": "FOREWIND_UC_VOLUME is not set", "volume": None}


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _client():
    try:  # developer machines with TLS inspection: trust the operating-system certificate store
        import truststore

        truststore.inject_into_ssl()
    except ImportError:
        pass
    from databricks.sdk import WorkspaceClient

    return WorkspaceClient()


class _Files:
    """Files API over plain HTTPS. The SDK's own download helper resolves storage endpoints through an API that is
    refused on hostnames shared by several workspaces, so the documented REST route is called directly, with the
    SDK's credentials and - where known - the workspace ID header (see DATABRICKS_WORKSPACE_ID)."""

    def __init__(self) -> None:
        import ssl

        import httpx

        self.w = _client()
        host = self.w.config.host.rstrip("/")
        self.http = httpx.Client(base_url=host, verify=ssl.create_default_context() if os.name == "nt" else True, timeout=httpx.Timeout(60, read=120), follow_redirects=False)
        self.org = str(os.environ.get("DATABRICKS_WORKSPACE_ID") or getattr(self.w.config, "workspace_id", "") or "").strip()

    def stream(self, path: str):
        headers = dict(self.w.config.authenticate())
        if self.org.isdigit():
            headers["X-Databricks-Org-Id"] = self.org
        return self.http.stream("GET", "/api/2.0/fs/files" + path, headers=headers)

    def read(self, path: str) -> bytes:
        with self.stream(path) as r:
            if r.status_code != 200:
                raise PermissionError(f"HTTP {r.status_code} reading {path}: {r.read()[:200].decode('utf-8', 'replace')}")
            return r.read()

    def save(self, path: str, out: Path) -> None:
        with self.stream(path) as r:
            if r.status_code != 200:
                raise PermissionError(f"HTTP {r.status_code} reading {path}: {r.read()[:200].decode('utf-8', 'replace')}")
            with out.open("wb") as dst:
                for chunk in r.iter_bytes(1 << 20):
                    dst.write(chunk)


def sync() -> dict:
    """Fetch the runtime data set from the volume and point the engine at it. Returns the status dict."""
    vol = os.environ.get("FOREWIND_UC_VOLUME", "").strip().rstrip("/")
    if not vol:
        return STATUS
    budget = float(os.environ.get("FOREWIND_UC_SYNC_TIMEOUT_S", "300"))
    t0 = time.time()
    STATUS.update(volume=vol)
    try:
        files = _Files()
        index = json.loads(files.read(f"{vol}/runtime/index.json"))
        dest = Path(tempfile.gettempdir()) / "forewind_uc" / hashlib.sha256(vol.encode()).hexdigest()[:12]

        def fetch(item: dict) -> int:
            if time.time() - t0 > budget:
                raise TimeoutError(f"time budget of {budget:g} s exceeded")
            out = dest / item["path"]
            if out.exists() and out.stat().st_size == item["size"] and _sha(out) == item["sha256"]:
                return 0
            out.parent.mkdir(parents=True, exist_ok=True)
            tmp = out.with_name(out.name + ".part")
            files.save(f"{vol}/runtime/{item['path']}", tmp)
            if _sha(tmp) != item["sha256"]:
                tmp.unlink(missing_ok=True)
                raise ValueError(f"hash mismatch for {item['path']}")
            tmp.replace(out)
            return item["size"]

        with ThreadPoolExecutor(max_workers=8) as pool:
            fetched = sum(pool.map(fetch, index["files"]))
        art, general = dest / index["artifacts_dir"], dest / index["general_detector_dir"]
        if not (art / "model_manifest.json").exists():
            raise FileNotFoundError("the volume copy has no model manifest")
        # Settings is frozen; these two paths are the only thing that changes, and nothing has read them yet
        object.__setattr__(settings, "artifacts_dir", art)
        object.__setattr__(settings, "general_detector_dir", general)
        STATUS.update(source="unity_catalog_volume", reason=None, files=len(index["files"]), bytes=sum(f["size"] for f in index["files"]),
                      downloaded_bytes=fetched, seconds=round(time.time() - t0, 1), uploaded_at=index.get("uploaded_at"), model_version=index.get("model_version"))
        log.info("runtime data loaded from %s: %d files, %.0f MB in %.1f s", vol, len(index["files"]), STATUS["bytes"] / 1e6, STATUS["seconds"])
    except Exception as e:  # noqa: BLE001 - explicit fallback to the shipped files, reported by /api/readiness
        STATUS.update(source="bundled", reason=f"volume not used: {type(e).__name__}: {str(e)[:300]}", seconds=round(time.time() - t0, 1))
        log.error("runtime data NOT loaded from %s (%s) - using the files shipped with the app (%s)", vol, STATUS["reason"], ROOT)
    return STATUS
