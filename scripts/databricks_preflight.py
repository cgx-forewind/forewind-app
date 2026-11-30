#!/usr/bin/env python
"""Databricks deployment preflight for Forewind. Read-only: it never deploys, creates or changes anything.

    python scripts/databricks_preflight.py            # local checks + workspace checks when the CLI is logged in
    python scripts/databricks_preflight.py --local    # local checks only
    python scripts/databricks_preflight.py -p PROFILE # use a named CLI profile

Local checks (no credentials needed)
    bundle / app configuration parse and cross-references, the exact file set the bundle would upload, the 10 MB
    per-file limit of Databricks Apps, model-artifact synchronisation (every file of both model manifests is in the
    upload set and matches its SHA-256), frontend-build synchronisation (dist/ was built from the current sources).
Workspace checks (need `databricks auth login`)
    identity, `bundle validate`, the LLM serving endpoint, the Unity Catalog catalog, whether an app named
    `forewind` already exists.

Exit code: 0 = no FAIL, 1 = at least one FAIL, 2 = local checks passed but the workspace checks could not run.
"""
from __future__ import annotations

import fnmatch
import gzip
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
FE = ROOT / "Frontend" / "cgx-connect"
LIMIT = 10 * 1024 * 1024  # Databricks Apps: "App files can't exceed 10 MB"
results: list[tuple[str, str, str]] = []


def rec(status: str, name: str, detail: str = "") -> None:
    results.append((status, name, detail))
    print(f"  [{status:4s}] {name}{(' - ' + detail) if detail else ''}".replace('—', '-'), flush=True)


def sha256(p: Path, gz: bool = False) -> str:
    h = hashlib.sha256()
    with (gzip.open(p, "rb") if gz else p.open("rb")) as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _match(rel: str, pattern: str) -> bool:
    """.gitignore-style match, sufficient for the patterns used in databricks.yml."""
    pattern = pattern.strip("/")
    if pattern.endswith("/**"):
        base = pattern[:-3]
        if base.startswith("**/"):
            return f"/{base[3:]}/" in f"/{rel}"
        return fnmatch.fnmatch(rel, base + "/*") or any(fnmatch.fnmatch("/".join(rel.split("/")[:i]), base) for i in range(1, rel.count("/") + 1))
    return fnmatch.fnmatch(rel, pattern)


def upload_set(bundle: dict) -> list[str]:
    """Files the bundle sync would upload: (not git-ignored) ∪ sync.include, minus sync.exclude."""
    out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.splitlines()
    files = {f for f in out if (ROOT / f).is_file()}
    sync = bundle.get("sync") or {}
    for pat in sync.get("include") or []:
        base = pat.split("*")[0].rstrip("/")
        root = ROOT / base
        cand = [root] if root.is_file() else (p for p in root.rglob("*") if p.is_file()) if root.is_dir() else []
        files |= {p.relative_to(ROOT).as_posix() for p in cand if _match(p.relative_to(ROOT).as_posix(), pat)}
    ex = sync.get("exclude") or []
    return sorted(f for f in files if not any(_match(f, p) for p in ex) and not f.startswith(".git/"))


def source_stamp() -> str:
    """Hash of everything the frontend build depends on (same function as scripts/forewind.py build-frontend)."""
    h = hashlib.sha256()
    files = [p for p in (FE / "src").rglob("*") if p.is_file()] + [FE / n for n in ("index.html", "package.json", "package-lock.json", "vite.config.ts", "tailwind.config.ts", "postcss.config.js", "tsconfig.json")]
    for p in sorted(files):
        if p.exists():
            h.update(p.relative_to(FE).as_posix().encode())
            h.update(p.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()


def local_checks() -> dict:
    print("Local checks")
    try:
        bundle = yaml.safe_load((ROOT / "databricks.yml").read_text(encoding="utf-8"))
        app = yaml.safe_load((ROOT / "app.yaml").read_text(encoding="utf-8"))
        rec("PASS", "databricks.yml and app.yaml parse")
    except Exception as e:  # noqa: BLE001
        rec("FAIL", "configuration parses", f"{type(e).__name__}: {e}")
        return {}
    apps = (bundle.get("resources") or {}).get("apps") or {}
    app_res = next(iter(apps.values()), {})
    keys = {r.get("name") for r in app_res.get("resources") or []}
    refs = {e["valueFrom"] for e in app.get("env") or [] if "valueFrom" in e}
    rec("PASS" if refs <= keys else "FAIL", "every app.yaml valueFrom names an app resource of the bundle", f"references {sorted(refs)}; declared {sorted(k for k in keys if k)}")
    cmd = app.get("command") or []
    rec("PASS" if cmd[:3] == ["python", "-m", "backend.app"] and (ROOT / "backend/app/__main__.py").exists() else "FAIL", "app command starts the engine on DATABRICKS_APP_PORT", " ".join(cmd))
    for job in ((bundle.get("resources") or {}).get("jobs") or {}).values():
        for t in job.get("tasks") or []:
            nb = (t.get("notebook_task") or {}).get("notebook_path")
            if nb:
                rec("PASS" if (ROOT / nb).exists() else "FAIL", f"notebook exists: {nb}")
    files = upload_set(bundle)
    total = sum((ROOT / f).stat().st_size for f in files)
    big = [(f, (ROOT / f).stat().st_size) for f in files if (ROOT / f).stat().st_size > LIMIT]
    rec("INFO", "bundle upload set", f"{len(files)} files, {total / 1e6:.0f} MB")
    rec("PASS" if not big else "FAIL", "no file over the 10 MB Databricks Apps limit",
        "; ".join(f"{f} ({s / 1e6:.1f} MB)" for f, s in big) or "largest: " + max(((ROOT / f).stat().st_size / 1e6, f) for f in files).__repr__())
    rec("PASS" if "package.json" not in files else "WARN", "no package.json at the app root (Apps would run npm install + build)")
    rec("PASS" if "requirements.txt" in files else "FAIL", "requirements.txt is uploaded")
    fs = set(files)
    for label, base in (("primary models", "ml/artifacts"), ("general (advisory) detector", "ml/baselines/rotoriq-20261128-3054db734d")):
        man_p = ROOT / base / "model_manifest.json"
        if not man_p.exists():
            rec("FAIL" if label == "primary models" else "WARN", f"{label}: manifest present", str(man_p))
            continue
        man = json.loads(man_p.read_text(encoding="utf-8"))
        need = [r for r in man.get("files", {}) if r.split("/")[0] in ("normal_behavior", "anomaly_detector", "preprocessing") and not r.endswith((".md", "metrics.json"))]
        missing, bad, packed = [], [], 0
        for rel in need:
            plain, gz = f"{base}/{rel}", f"{base}/{rel}.gz"
            if plain in fs:
                if sha256(ROOT / plain) != man["files"][rel]["sha256"]:
                    bad.append(rel)
            elif gz in fs:
                packed += 1
                if sha256(ROOT / gz, gz=True) != man["files"][rel]["sha256"]:
                    bad.append(rel + ".gz")
            else:
                missing.append(rel)
        ok = not missing and not bad
        rec("PASS" if ok else "FAIL", f"{label}: {len(need)} model files in the upload set and SHA-256 verified ({man.get('version')})",
            (f"{packed} shipped gzip-compressed" if ok else f"missing {missing[:4]} mismatching {bad[:4]}" + (" — run: python scripts/forewind.py pack-artifacts" if missing else "")))
    cat = ROOT / "ml/artifacts/replay/catalog.json"
    if cat.exists():
        need = {f"ml/artifacts/replay/{s['file']}" for s in json.loads(cat.read_text(encoding="utf-8"))["scenarios"] if s.get("file")}
        rec("PASS" if need <= fs else "FAIL", "replay pack (demo scenarios) is in the upload set", ", ".join(sorted(x.rsplit("/", 1)[1] for x in need)))
    dist = FE / "dist"
    idx = dist / "index.html"
    if not idx.exists():
        rec("FAIL", "frontend build present", "run: python scripts/forewind.py build-frontend")
    else:
        in_set = [f for f in files if f.startswith("Frontend/cgx-connect/dist/")]
        assets = [a for a in __import__("re").findall(r'(?:src|href)="/?(assets/[^"]+)"', idx.read_text(encoding="utf-8"))]
        miss = [a for a in assets if f"Frontend/cgx-connect/dist/{a}" not in fs]
        rec("PASS" if in_set and not miss else "FAIL", "frontend build is in the upload set and index.html assets resolve", f"{len(in_set)} files" + (f", missing {miss}" if miss else ""))
        stamp = dist / "build-info.json"
        if stamp.exists():
            info = json.loads(stamp.read_text(encoding="utf-8"))
            same = info.get("source_sha256") == source_stamp()
            rec("PASS" if same else "FAIL", "frontend build matches the current sources", f"built {info.get('built_at')}" + ("" if same else " — sources changed since; run: python scripts/forewind.py build-frontend"))
        else:
            rec("WARN", "frontend build matches the current sources", "no build-info.json; run: python scripts/forewind.py build-frontend")
    return bundle


def cli_exe() -> str | None:
    """The Databricks CLI on PATH, else the copy in the git-ignored tools/ folder."""
    local = ROOT / "tools" / "databricks-cli" / ("databricks.exe" if os.name == "nt" else "databricks")
    return shutil.which("databricks") or (str(local) if local.exists() else None)


def cli(args: list[str], profile: str | None, timeout: int = 120) -> tuple[int, str]:
    exe = cli_exe()
    cmd = [exe, *args, *(["-p", profile] if profile else [])]
    try:
        r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout + r.stderr).strip()
    except subprocess.TimeoutExpired:
        return 124, "timed out"


def workspace_checks(bundle: dict, profile: str | None) -> bool:
    print("\nWorkspace checks (read-only)")
    if not cli_exe():
        rec("SKIP", "Databricks CLI installed", "not on PATH — install: winget install Databricks.DatabricksCLI  (or the zip from github.com/databricks/cli/releases)")
        return False
    rc, out = cli(["-v"], None)
    rec("PASS" if rc == 0 else "FAIL", "Databricks CLI", out.splitlines()[0] if out else "")
    rc, out = cli(["current-user", "me", "-o", "json"], profile)
    if rc != 0:
        rec("SKIP", "authenticated to a workspace", "not logged in — run: databricks auth login --host https://<workspace-url>")
        return False
    me = json.loads(out)
    rec("PASS", "authenticated to a workspace", me.get("userName", "?"))
    rc, out = cli(["bundle", "validate", "-t", "dev"], profile, 300)
    rec("PASS" if rc == 0 else "FAIL", "databricks bundle validate -t dev", out.splitlines()[-1][:200] if out else "")
    var = bundle.get("variables") or {}
    ep = os.environ.get("LLM_ENDPOINT") or (var.get("llm_endpoint") or {}).get("default")
    rc, out = cli(["serving-endpoints", "get", ep, "-o", "json"], profile)
    if rc == 0:
        j = json.loads(out)
        rec("PASS", f"serving endpoint '{ep}' exists", f"state {((j.get('state') or {}).get('ready'))}, task {j.get('task')}")
    else:
        rec("FAIL", f"serving endpoint '{ep}' exists", out.splitlines()[-1][:200] if out else "")
    catalog = (var.get("catalog") or {}).get("default", "main")
    rc, out = cli(["catalogs", "get", catalog, "-o", "json"], profile)
    rec("PASS" if rc == 0 else "WARN", f"Unity Catalog catalog '{catalog}' is visible (training job only)", "" if rc == 0 else (out.splitlines()[-1][:200] if out else ""))
    rc, out = cli(["apps", "get", "forewind", "-o", "json"], profile)
    if rc == 0:
        j = json.loads(out)
        rec("INFO", "app 'forewind' already exists", f"{j.get('url')} · {((j.get('app_status') or {}).get('state'))}")
    else:
        rec("INFO", "app 'forewind' does not exist yet", "it is created by: databricks bundle deploy -t dev")
    return True


def main() -> int:
    sys.stdout.reconfigure(errors="replace")
    args = sys.argv[1:]
    profile = args[args.index("-p") + 1] if "-p" in args else None
    bundle = local_checks()
    ran = False if "--local" in args else workspace_checks(bundle, profile)
    fails = [r for r in results if r[0] == "FAIL"]
    print()
    if fails:
        print(f"BLOCKED — {len(fails)} check(s) failed: " + "; ".join(r[1] for r in fails))
        return 1
    if not ran:
        print("LOCAL CHECKS PASSED — workspace checks did not run. Nothing has been validated against Databricks.")
        return 0 if "--local" in args else 2
    print("PREFLIGHT PASSED — ready for: databricks bundle deploy -t dev")
    return 0


if __name__ == "__main__":
    sys.exit(main())
