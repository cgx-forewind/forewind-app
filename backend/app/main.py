"""Forewind unified intelligence engine — FastAPI application.

    uvicorn backend.app.main:app --port 8787

Serves the API under /api and, when the frontend has been built (Frontend/cgx-connect/dist), the existing web
application from the same origin (Databricks Apps friendly).
"""
from __future__ import annotations

import json
import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

import math

from .api.routes import api, legacy
from .config import settings
from .database import db
from .intelligence.orchestrator import Forbidden
from .services import demo
from .services.replay import replay
from .services import uc_data
from .services.tasks import TransitionError

logging.basicConfig(level=logging.INFO, format='{"ts":"%(asctime)s","level":"%(levelname)s","logger":"%(name)s","msg":%(message)r}')
log = logging.getLogger("forewind.api")


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init_db()
    demo.seed_technicians()
    uc_data.sync()  # optional: runtime data from a Unity Catalog volume (FOREWIND_UC_VOLUME); falls back to the shipped files
    replay.load()  # models are loaded ONCE here, never per request
    if replay.models:
        try:
            first = next((s["id"] for s in replay.scenarios() if s.get("available") and s["id"] == "healthy"), None) or next(s["id"] for s in replay.scenarios() if s.get("available"))
            demo.start(first)
        except Exception as e:  # noqa: BLE001
            replay.load_error = f"no replay scenario could be started: {e}"
            log.error(replay.load_error)
    yield


def _clean(o):
    """NaN / inf are not valid JSON: a missing value is always sent as null (the UI renders it as n/a)."""
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    return o


class SafeJSONResponse(JSONResponse):
    def render(self, content) -> bytes:
        return super().render(_clean(content))


app = FastAPI(title="Forewind Unified Intelligence Engine", version="1.0.0", lifespan=lifespan, default_response_class=SafeJSONResponse,
              description="Predictive-maintenance engine for wind turbines (Team CGX). Historical replay of real CARE to Compare SCADA data scored by trained models; "
                          "operations (technicians, calls, prices, costs) are simulated and labelled as such.")
app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()], allow_methods=["GET", "POST", "OPTIONS"],
                   allow_headers=["authorization", "content-type", "x-demo-role", "x-demo-tech"])


@app.middleware("http")
async def access_log(request: Request, call_next):
    t0 = time.time()
    response = await call_next(request)
    if request.url.path.startswith("/api") and not request.url.path.endswith("/snapshot"):
        log.info(json.dumps({"method": request.method, "path": request.url.path, "status": response.status_code, "ms": round((time.time() - t0) * 1000, 1),
                             "role": request.headers.get("x-demo-role") if settings.auth_mode == "demo" else None}))
    if request.url.path.startswith("/api"):
        response.headers["cache-control"] = "no-store"
    return response


def _err(status: int, msg) -> JSONResponse:
    if isinstance(msg, dict):
        return JSONResponse(msg if "error" in msg else {"error": str(msg)}, status_code=status)
    return JSONResponse({"error": str(msg)}, status_code=status)


@app.exception_handler(HTTPException)
async def http_exc(_: Request, e: HTTPException):
    return _err(e.status_code, e.detail)


@app.exception_handler(TransitionError)
async def transition_exc(_: Request, e: TransitionError):
    return _err(e.status, str(e))


@app.exception_handler(Forbidden)
async def forbidden_exc(_: Request, e: Forbidden):
    return _err(403, str(e))


@app.exception_handler(RequestValidationError)
async def validation_exc(_: Request, e: RequestValidationError):
    first = e.errors()[0] if e.errors() else {}
    return JSONResponse({"error": f"Invalid request: {'.'.join(str(x) for x in first.get('loc', []))} — {first.get('msg', 'validation error')}", "details": e.errors()[:5]}, status_code=422)


@app.exception_handler(Exception)
async def unhandled(_: Request, e: Exception):
    log.exception("unhandled error")
    return _err(500, f"Internal error ({type(e).__name__}).")


app.include_router(api)
app.include_router(legacy)

# ---- existing frontend, same origin (only if it has been built)
DIST = settings.frontend_dist


@app.get("/healthz", include_in_schema=False)
def healthz():
    return {"status": "ok", "app": "forewind"}


@app.get("/{path:path}", include_in_schema=False)
def spa(path: str):
    if path.startswith("api/"):
        return _err(404, f"No route /{path}")
    if not DIST.exists():
        return _err(404, "Frontend build not found. Run `npm run build` in Frontend/cgx-connect (or use the Vite dev server).")
    f = (DIST / path).resolve()
    if path and DIST.resolve() in f.parents and f.is_file():
        return FileResponse(f, headers={"cache-control": "public, max-age=31536000, immutable" if "assets" in f.parts else "no-cache"})
    return FileResponse(DIST / "index.html", headers={"cache-control": "no-cache"})
