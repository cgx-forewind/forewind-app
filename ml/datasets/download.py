"""Reproducible dataset acquisition for Forewind (stdlib only).

    python ml/datasets/download.py                 # CARE + Siemens + Greek
    python ml/datasets/download.py --only siemens  # a single dataset
    python ml/datasets/download.py --list

- resolves the real file list from the Zenodo / Mendeley Data metadata APIs (no hard-coded file URLs)
- checks free disk space, resumes interrupted downloads (HTTP Range), verifies md5 / sha256
- skips files that already exist and pass validation
- extracts archives safely (no path traversal, no absolute paths)
- writes provenance to data/manifests/<dataset>.json
Raw files land in data/raw/<dataset>/ (git-ignored) and are never modified afterwards (Bronze).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "data" / "raw"
MANIFESTS = ROOT / "data" / "manifests"
UA = {"User-Agent": "forewind-dataset-fetcher/1.0"}

DATASETS = {
    "care": {
        "name": "CARE to Compare — Wind Turbine SCADA Data For Early Fault Detection",
        "kind": "zenodo",
        "record": "10958774",  # concept record; the API resolves it to the latest version
        "source": "https://doi.org/10.5281/zenodo.10958774",
        "paper": "https://www.mdpi.com/2306-5729/9/12/138",
        "priority": "primary",
        "extract": True,
    },
    "siemens": {
        "name": "SCADA dataset of a 2 MW Siemens wind turbine drivetrain (gearbox bearing failure, Poland)",
        "kind": "mendeley",
        "record": "3sys4562ny",
        "version": 2,
        "source": "https://data.mendeley.com/datasets/3sys4562ny/2",
        "priority": "secondary",
        "extract": True,
    },
    "greek": {
        "name": "Six-Month Monitoring Dataset from a 10-Turbine Onshore Wind Farm in Greece",
        "kind": "zenodo",
        "record": "14546480",
        "source": "https://zenodo.org/records/14546480",
        "priority": "additional",
        "extract": False,
    },
}

# Optional datasets that are deliberately NOT fetched automatically (documented in docs/DATASET_REPORT.md).
SKIPPED = {
    "xjtu-sy": {
        "name": "XJTU-SY rolling element bearing run-to-failure dataset",
        "source": "https://github.com/WangBiaoXJTU/xjtu-sy-bearing-datasets",
        "reason": "Optional (P2). Laboratory accelerated-life vibration data hosted on third-party file lockers "
                  "(no stable API / checksums). It is a different domain from 10-minute turbine SCADA and may not be "
                  "converted into turbine days-to-failure, so it is not needed for the P0 workflow.",
    },
    "nrel-gearbox": {
        "name": "NREL Wind Turbine Gearbox Condition Monitoring Vibration Analysis Benchmarking Datasets",
        "source": "https://data.openei.org/submissions/738",
        "reason": "Optional (P2). High-frequency test-stand vibration snapshots (healthy vs damaged gearbox); "
                  "no time-to-failure information and no overlap with the SCADA feature space used by the engine.",
    },
}


def _get_json(url: str, headers: dict | None = None):
    req = urllib.request.Request(url, headers={**UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def resolve(key: str) -> dict:
    """Return {version, license, doi, title, files:[{name,size,algo,checksum,url}]} from the official metadata API."""
    d = DATASETS[key]
    if d["kind"] == "zenodo":
        rec = _get_json(f"https://zenodo.org/api/records/{d['record']}")
        md = rec.get("metadata", {})
        files = []
        for f in rec.get("files", []):
            algo, _, digest = f.get("checksum", "").partition(":")
            files.append({"name": f["key"], "size": f["size"], "algo": algo or None, "checksum": digest or None, "url": f["links"]["self"]})
        return {"title": md.get("title"), "version": md.get("version") or f"zenodo record {rec.get('id')}", "record_id": rec.get("id"),
                "doi": rec.get("doi"), "license": (md.get("license") or {}).get("id"), "publication_date": md.get("publication_date"), "files": files}
    if d["kind"] == "mendeley":
        base = f"https://data.mendeley.com/public-api/datasets/{d['record']}"
        rec = _get_json(base, {"Accept": "application/vnd.mendeley-public-dataset.1+json"})
        fl = _get_json(f"{base}/files?folder_id=root&version={d['version']}")
        files = [{"name": f["filename"], "size": f["size"], "algo": "sha256", "checksum": f["content_details"]["sha256_hash"],
                  "url": f["content_details"]["download_url"]} for f in fl]
        lic = rec.get("data_licence") or {}
        return {"title": rec.get("name"), "version": str(d["version"]), "record_id": d["record"], "doi": (rec.get("doi") or {}).get("id"),
                "license": lic.get("short_name") or lic.get("full_name"), "publication_date": rec.get("publish_date"),
                "description": rec.get("description"), "files": files}
    raise ValueError(d["kind"])


def checksum(path: Path, algo: str) -> str:
    h = hashlib.new(algo)
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(8 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch(url: str, dest: Path, size: int, retries: int = 30) -> None:
    """Resumable download to dest (.part file + HTTP Range), with progress output."""
    part = dest.with_suffix(dest.suffix + ".part")
    for attempt in range(1, retries + 1):
        have = part.stat().st_size if part.exists() else 0
        if size and have >= size:
            break
        req = urllib.request.Request(url, headers={**UA, **({"Range": f"bytes={have}-"} if have else {})})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                if have and r.status != 206:  # server ignored Range → restart
                    have = 0
                    part.unlink(missing_ok=True)
                t0, last = time.time(), time.time()
                got = 0
                with part.open("ab" if have else "wb") as out:
                    while True:
                        chunk = r.read(4 << 20)
                        if not chunk:
                            break
                        out.write(chunk)
                        got += len(chunk)
                        if time.time() - last > 15:
                            last = time.time()
                            done = have + got
                            pct = f"{100 * done / size:5.1f}%" if size else ""
                            print(f"    {dest.name}: {done / 1e6:9.1f} MB {pct}  {got / 1e6 / max(time.time() - t0, 1e-6):5.1f} MB/s", flush=True)
            if not size or part.stat().st_size >= size:
                break
        except Exception as e:  # network errors of any kind (URLError, IncompleteRead, SSL, timeouts) -> resume
            print(f"    interrupted ({e}); retry {attempt}/{retries} in 10 s", flush=True)
            time.sleep(10)
    else:
        raise RuntimeError(f"download failed after {retries} attempts: {url}")
    part.replace(dest)


def safe_extract(zip_path: Path, target: Path) -> int:
    """Extract a zip, refusing absolute paths and '..' traversal. Returns number of files written."""
    target = target.resolve()
    n = 0
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            out = (target / info.filename).resolve()
            if target != out and target not in out.parents:
                raise RuntimeError(f"unsafe path in archive: {info.filename}")
            if info.is_dir():
                out.mkdir(parents=True, exist_ok=True)
                continue
            if out.exists() and out.stat().st_size == info.file_size:
                n += 1
                continue
            out.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, out.open("wb") as dst:
                shutil.copyfileobj(src, dst, 4 << 20)
            n += 1
    return n


def acquire(key: str) -> dict:
    d = DATASETS[key]
    print(f"[{key}] {d['name']}", flush=True)
    meta = resolve(key)
    dest_dir = RAW / key
    dest_dir.mkdir(parents=True, exist_ok=True)
    need = sum(f["size"] for f in meta["files"]) * (4 if d["extract"] else 1.1)
    free = shutil.disk_usage(dest_dir).free
    if free < need:
        raise RuntimeError(f"not enough disk space: need ~{need / 1e9:.1f} GB, free {free / 1e9:.1f} GB")
    print(f"  version={meta['version']} license={meta['license']} doi={meta['doi']} files={len(meta['files'])} free={free / 1e9:.0f} GB", flush=True)
    out_files = []
    for f in meta["files"]:
        dest = dest_dir / Path(f["name"]).name
        marker = dest.with_suffix(dest.suffix + ".verified")
        ok = dest.exists() and dest.stat().st_size == f["size"] and marker.exists() and marker.read_text() == (f["checksum"] or "size-only")
        if ok:
            print(f"  {dest.name}: already present and verified — skipping", flush=True)
        else:
            if not (dest.exists() and dest.stat().st_size == f["size"]):
                print(f"  {dest.name}: downloading {f['size'] / 1e6:.1f} MB", flush=True)
                fetch(f["url"], dest, f["size"])
            if f["checksum"]:
                print(f"  {dest.name}: verifying {f['algo']}", flush=True)
                got = checksum(dest, f["algo"])
                if got != f["checksum"]:
                    dest.rename(dest.with_suffix(dest.suffix + ".corrupt"))
                    raise RuntimeError(f"checksum mismatch for {dest.name}: expected {f['checksum']}, got {got}")
            marker.write_text(f["checksum"] or "size-only")
        extracted = None
        if d["extract"] and dest.suffix == ".zip":
            ex_dir = dest_dir / "extracted"
            done = ex_dir / ".extracted"
            if done.exists() and done.read_text() == (f["checksum"] or ""):
                extracted = int((ex_dir / ".count").read_text())
            else:
                print(f"  {dest.name}: extracting", flush=True)
                extracted = safe_extract(dest, ex_dir)
                (ex_dir / ".count").write_text(str(extracted))
                done.write_text(f["checksum"] or "")
            print(f"  extracted files: {extracted}", flush=True)
        out_files.append({"name": dest.name, "bytes": f["size"], "checksum_algo": f["algo"], "checksum": f["checksum"],
                          "checksum_verified": bool(f["checksum"]), "url": f["url"], "extracted_files": extracted})
    manifest = {
        "dataset": key, "name": d["name"], "official_title": meta.get("title"), "official_source": d["source"], "paper": d.get("paper"),
        "doi": meta.get("doi"), "version": meta.get("version"), "record_id": meta.get("record_id"), "license": meta.get("license"),
        "publication_date": meta.get("publication_date"), "downloaded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "number_of_files": len(out_files), "files": out_files, "raw_path": str(dest_dir.relative_to(ROOT)).replace("\\", "/"),
        # dimensions / features / labels / limitations are appended by ml/datasets/inspect_data.py from the actual files
    }
    MANIFESTS.mkdir(parents=True, exist_ok=True)
    path = MANIFESTS / f"{key}.json"
    if path.exists():  # keep the inspection section if it was already produced
        old = json.loads(path.read_text(encoding="utf-8"))
        if "inspection" in old:
            manifest["inspection"] = old["inspection"]
    path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"  manifest -> {path.relative_to(ROOT)}", flush=True)
    return manifest


def main() -> int:
    for st in (sys.stdout, sys.stderr):
        try:
            st.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", nargs="*", choices=list(DATASETS), help="datasets to fetch (default: all)")
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args()
    if a.list:
        for k, d in DATASETS.items():
            print(f"{k:8s} {d['priority']:10s} {d['source']}")
        for k, d in SKIPPED.items():
            print(f"{k:8s} skipped    {d['source']}")
        return 0
    MANIFESTS.mkdir(parents=True, exist_ok=True)
    (MANIFESTS / "skipped.json").write_text(json.dumps(SKIPPED, indent=2), encoding="utf-8")
    failed = {}
    for key in a.only or list(DATASETS):
        try:
            acquire(key)
        except Exception as e:  # document and continue with the remaining verified datasets
            failed[key] = f"{type(e).__name__}: {e}"
            print(f"  FAILED: {failed[key]}", flush=True)
    (MANIFESTS / "download_failures.json").write_text(json.dumps(failed, indent=2), encoding="utf-8")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
