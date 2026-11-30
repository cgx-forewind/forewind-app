#!/usr/bin/env python
"""Forewind task runner (Windows / Linux / macOS). Run with any Python >= 3.10:

    python scripts/forewind.py setup                 create .venv, install Python + frontend dependencies
    python scripts/forewind.py download-data         CARE + Siemens + Greek (resumable, checksum-verified)
    python scripts/forewind.py prepare-data          inspect + Bronze -> Silver -> Gold
    python scripts/forewind.py train-models [--quick]   train, calibrate, evaluate, build the replay pack
    python scripts/forewind.py evaluate-models       print the evaluation summary produced by training
    python scripts/forewind.py evaluate-untouched    one-shot evaluation of the frozen procedure on Wind Farm C
    python scripts/forewind.py compare-baseline      baseline-versus-improved tables
    python scripts/forewind.py check-llm [--full]    live round trip to the Databricks LLM endpoint (--full: every role, on the engine)
    python scripts/forewind.py start-backend         FastAPI engine on :8787
    python scripts/forewind.py start-frontend        existing React app (Vite dev server on :5173, proxies /api)
    python scripts/forewind.py start-all             build the frontend and serve UI + API from :8787
    python scripts/forewind.py run-tests             model + backend tests (pytest), frontend type-check + build
    python scripts/forewind.py e2e                   Playwright browser tests against a running :8787
    python scripts/forewind.py verify-installation   artifacts, API health and an end-to-end replay scenario
    python scripts/forewind.py demo-check            run the three demo scenarios twice and compare them (needs :8787 running)
    python scripts/forewind.py evidence              rebuild docs/TECHNICAL_EVIDENCE.md from the stored artifacts
    python scripts/forewind.py pack-artifacts        gzip model files over the 10 MB Databricks Apps limit
    python scripts/forewind.py databricks-preflight  read-only deployment checks (local + workspace when logged in)
    python scripts/forewind.py all [--quick]         setup -> download -> prepare -> train -> tests -> verify
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FE = ROOT / "Frontend" / "cgx-connect"
WIN = os.name == "nt"
VPY = ROOT / ".venv" / ("Scripts/python.exe" if WIN else "bin/python")
NPM = shutil.which("npm.cmd" if WIN else "npm") or "npm"
PORT = os.environ.get("FOREWIND_PORT", "8787")


def run(cmd, cwd=ROOT, env=None, check=True):
    print("$", " ".join(str(c) for c in cmd), flush=True)
    return subprocess.run([str(c) for c in cmd], cwd=cwd, env={**os.environ, **(env or {})}, check=check).returncode


def py(*args, **kw):
    return run([VPY if VPY.exists() else sys.executable, *args], **kw)


def setup():
    if not VPY.exists():
        run([sys.executable, "-m", "venv", ROOT / ".venv"])
    # --use-feature=truststore lets pip use the operating-system certificate store (corporate TLS inspection)
    if py("-m", "pip", "install", "--use-feature=truststore", "-r", ROOT / "requirements.txt", check=False) != 0:
        py("-m", "pip", "install", "-r", ROOT / "requirements.txt")
    run([NPM, "install", "--no-audit", "--no-fund"], cwd=FE)
    (ROOT / "backend" / "var").mkdir(parents=True, exist_ok=True)
    if not (ROOT / ".env").exists():
        shutil.copy(ROOT / ".env.example", ROOT / ".env")
        print("created .env from .env.example")


def download_data():
    py("-I", "ml/datasets/download.py")


def prepare_data():
    py("ml/datasets/inspect_data.py")
    py("ml/datasets/preprocess.py")
    py("ml/features/build_features.py")


def train_models():
    py("ml/training/train_all.py", *sys.argv[2:])


def evaluate_models():
    p = ROOT / "ml" / "artifacts" / "evaluation_metrics.json"
    if not p.exists():
        sys.exit("no evaluation_metrics.json — run train-models first")
    m = json.loads(p.read_text(encoding="utf-8"))
    print(f"model version {m['model_version']}  quick_mode={m['quick_mode']}")
    for farm, r in m["farms"].items():
        print(f"\n== Farm {farm} — normal-behaviour models")
        for ch, c in r["normal_behavior"]["channels"].items():
            v, t = c["validation"].get("model") or c["validation"]["xgboost"], c["test_heldout_normal_events"]
            print(f"  {ch:22s} {c.get('selected_candidate', 'xgb_baseline'):20s} val MAE {v['mae']:.3f} RMSE {v['rmse']:.3f} R2 {v['r2']:.3f} | LOTO MAE {c['leave_one_turbine_out_mean_mae']:.3f} | test MAE {t['mae'] if t['mae'] is None else round(t['mae'], 3)} (n={t['n']})")
        ad = r["anomaly_detector"]
        print(f"== Farm {farm} — detectors (chosen: {ad['chosen_detector']})")
        for d, x in ad["detector_comparison"].items():
            print(f"  {d:12s} CARE val {x['validation']['care']:.3f} test {x['test']['care']:.3f}")
        t = ad["operational_alerts"]["test"]
        print(f"  TEST alerts: detection {t['event_detection_rate']} precision {t['event_precision']} FA/turbine-year {t['false_alarms_per_turbine_year']} median lead {t['median_lead_time_hours']} h")
        if ad.get("healthy_timeline"):
            h = ad["healthy_timeline"]
            print(f"  healthy timeline: {h['yellow']['rate']:.2f} alerts and {h['red']['rate']:.2f} critical per turbine-year ({h['yellow']['turbine_years']:.1f} turbine-years)")
    print("\nfailure classifier:", m["failure_classifier"]["status"], "| RUL:", m["rul"]["status"])


def evaluate_untouched():
    py("ml/training/evaluate_untouched.py", *sys.argv[2:])


def compare_baseline():
    py("ml/training/compare_baseline.py", env={"PYTHONIOENCODING": "utf-8"})


def check_llm():
    sys.exit(py("scripts/check_llm.py", *sys.argv[2:], check=False))  # --full = also the assistant on the real engine


def start_backend():
    py("-m", "uvicorn", "backend.app.main:app", "--host", "127.0.0.1", "--port", PORT)


def start_frontend():
    run([NPM, "run", "dev"], cwd=FE, env={"VITE_DATA_MODE": "live", "VITE_API_BASE_URL": "/api/engine", "VITE_POLL_MS": "2000", "VITE_BACKEND_PROXY": f"http://127.0.0.1:{PORT}"})


def build_frontend():
    run([NPM, "run", "build"], cwd=FE, env={"VITE_DATA_MODE": "live", "VITE_API_BASE_URL": "/api/engine", "VITE_POLL_MS": "2000", "VITE_ORG_NAME": "Team CGX"})
    # stamp the build with a hash of its sources so the deployment preflight can tell a stale dist/ from a current one
    sys.path.insert(0, str(ROOT / "scripts"))
    from databricks_preflight import source_stamp

    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    (FE / "dist" / "build-info.json").write_text(json.dumps({"source_sha256": source_stamp(), "built_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "git_commit": commit,
                                                              "data_mode": "live"}, indent=1), encoding="utf-8")


def pack_artifacts():
    """Databricks Apps rejects files over 10 MB. Write `<file>.gz` next to every larger model file (the original stays;
    databricks.yml excludes it from the upload). The engine inflates and SHA-256-verifies the file at load."""
    import gzip

    n = 0
    for base in (ROOT / "ml" / "artifacts", ROOT / "ml" / "baselines"):
        for p in base.rglob("*"):
            if p.is_file() and p.suffix != ".gz" and p.stat().st_size > 9_500_000 and "replay" not in p.parts and "_cache" not in p.parts:
                gz = p.with_name(p.name + ".gz")
                if not gz.exists() or gz.stat().st_mtime < p.stat().st_mtime:
                    with p.open("rb") as src, gzip.open(gz, "wb", compresslevel=6) as dst:
                        shutil.copyfileobj(src, dst, 1 << 20)
                print(f"  {p.relative_to(ROOT).as_posix()}  {p.stat().st_size / 1e6:.1f} MB -> {gz.stat().st_size / 1e6:.1f} MB")
                if gz.stat().st_size > 10 * 1024 * 1024:
                    sys.exit(f"{gz.name} is still over 10 MB after compression")
                n += 1
    print(f"{n} file(s) packed. List the originals under sync.exclude in databricks.yml (the preflight checks this).")


def databricks_preflight():
    sys.exit(py("scripts/databricks_preflight.py", *sys.argv[2:], check=False))


def demo_check():
    sys.exit(py("scripts/demo_check.py", *sys.argv[2:], check=False, env={"FOREWIND_PORT": PORT}))


def evidence():
    sys.exit(py("scripts/build_evidence.py", *sys.argv[2:], check=False))


def start_all():
    build_frontend()
    print(f"\nForewind: http://127.0.0.1:{PORT}  (API docs: /docs)\n", flush=True)
    start_backend()


def run_tests():
    rc = py("-m", "pytest", "backend/tests", "ml/tests", "-q", check=False)
    rc |= run([NPM, "run", "typecheck"], cwd=FE, check=False)
    try:
        build_frontend()  # same settings as start-all
    except subprocess.CalledProcessError as e:
        rc |= e.returncode
    sys.exit(rc)


def e2e():
    d = ROOT / "e2e"
    if not (d / "node_modules").exists():
        run([NPM, "install", "--no-audit", "--no-fund"], cwd=d)
        run([shutil.which("npx.cmd" if WIN else "npx") or "npx", "playwright", "install", "chromium"], cwd=d)
    sys.exit(run([shutil.which("npx.cmd" if WIN else "npx") or "npx", "playwright", "test"], cwd=d, env={"FOREWIND_URL": f"http://127.0.0.1:{PORT}"}, check=False))


def _get(path, method="GET", body=None, role="senior"):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"content-type": "application/json", "x-demo-role": role})
    with urllib.request.urlopen(req, timeout=120) as r:
        raw = r.read()
        return json.loads(raw) if raw else None


def verify_installation():
    ok = True

    def check(name, cond, detail=""):
        nonlocal ok
        ok &= bool(cond)
        print(f"  [{'PASS' if cond else 'FAIL'}] {name} {detail}")

    art = ROOT / "ml" / "artifacts"
    check("model manifest", (art / "model_manifest.json").exists())
    check("replay catalog", (art / "replay" / "catalog.json").exists())
    check("frontend build", (FE / "dist" / "index.html").exists(), "(run start-all once to build)")
    proc = None
    try:
        try:
            _get("/api/health")
        except Exception:
            proc = subprocess.Popen([str(VPY), "-m", "uvicorn", "backend.app.main:app", "--port", PORT], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(90):
                time.sleep(1)
                try:
                    _get("/api/health")
                    break
                except Exception:
                    pass
        r = _get("/api/models/status")
        check("models loaded", r["loaded"], f"version={r['version']}")
        sc = _get("/api/demo/scenarios")["scenarios"]
        for s in sc:
            print(f"      scenario {s['id']:20s} available={s['available']}  {s.get('care_description') or s.get('reason') or ''}")
        target = next((s["id"] for s in sc if s["id"] == "completed" and s["available"]), None)
        if target:
            res = _get(f"/api/demo/script/{target}", "POST")
            check("end-to-end replay scenario 'completed'", all(x["ok"] for x in res["log"]), json.dumps(res["log"]))
            snap = _get("/api/engine/snapshot")
            check("task completed + report generated", snap["scenario"]["phase"] == "completed" and any(e["step"] == 13 for e in snap["events"]))
            _get("/api/demo/reset", "POST")
        else:
            check("end-to-end replay scenario", False, "no detected yellow event in the replay catalog")
    finally:
        if proc:
            proc.terminate()
    sys.exit(0 if ok else 1)


def all_():
    setup(); download_data(); prepare_data(); train_models(); build_frontend(); verify_installation()


CMDS = {"setup": setup, "download-data": download_data, "prepare-data": prepare_data, "train-models": train_models, "evaluate-models": evaluate_models, "evaluate-untouched": evaluate_untouched, "compare-baseline": compare_baseline, "check-llm": check_llm,
        "start-backend": start_backend, "start-frontend": start_frontend, "start-all": start_all, "build-frontend": build_frontend, "run-tests": run_tests, "e2e": e2e,
        "verify-installation": verify_installation, "all": all_, "pack-artifacts": pack_artifacts, "databricks-preflight": databricks_preflight,
        "demo-check": demo_check, "evidence": evidence}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in CMDS:
        print(__doc__)
        sys.exit(1)
    try:
        CMDS[sys.argv[1]]()
    except subprocess.CalledProcessError as e:
        sys.exit(e.returncode)
    except KeyboardInterrupt:
        pass
