"""Optional Mira Connect (pygdo-hub) bridge: "Explain this alert" answered by a hub agent.

Off unless FOREWIND_HUB=1 and MIRA_SUBMIT_URL / MIRA_STATUS_URL / MIRA_TOKEN are set. Read-only: the hub never writes
or dispatches. The deterministic explanation is returned at once; the hub answer is extra and labelled as such.

A click pins turbine + replay run + source timestamp. The agent gets a signed, expiring data_url that serves the replay
rows UP TO that pinned tick (WindApp page format: columns, rows, matched_rows, next_offset), so the answer explains
what the user saw even while the replay moves on.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import time
import uuid

import httpx
import pandas as pd
from fastapi import APIRouter, HTTPException, Query, Request

from ..services import fleet
from ..database import db as _db
from ..intelligence import orchestrator as _orch
from ..intelligence import maintenance_optimizer as _opt
from ..services.auth import User, current_user, require
from ..services.replay import DATA_SOURCE, replay
from fastapi import Depends

hub = APIRouter(prefix="/api/hub", tags=["hub (optional)"])
U = Depends(current_user)
PAGE = 1000
TICKET_LIFETIME_S = 30 * 60
WINDOW_H_DEFAULT = 7 * 24
HUB_ARGS_MAX = 4000
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def _cfg() -> dict | None:
    if os.environ.get("FOREWIND_HUB", "0") != "1":
        return None
    c = {k: os.environ.get(k, "") for k in ("MIRA_SUBMIT_URL", "MIRA_STATUS_URL", "MIRA_TOKEN")}
    return c if all(c.values()) else None


def _need_cfg() -> dict:
    c = _cfg()
    if c is None:
        raise HTTPException(503, {"error": "hub_off"})
    return c


def _sign(encoded: str) -> str:
    key = _need_cfg()["MIRA_TOKEN"].encode()
    return base64.urlsafe_b64encode(hmac.new(key, b"forewind/hub-readings/v1:" + encoded.encode(), hashlib.sha256).digest()).decode().rstrip("=")


def _ticket(grant: dict) -> str:
    encoded = base64.urlsafe_b64encode(json.dumps(grant, separators=(",", ":")).encode()).decode().rstrip("=")
    return encoded + "." + _sign(encoded)


def _grant(ticket: str) -> dict:
    parts = ticket.split(".")
    if len(parts) != 2 or not hmac.compare_digest(_sign(parts[0]), parts[1]):
        raise HTTPException(403, {"error": "invalid_ticket"})
    g = json.loads(base64.urlsafe_b64decode(parts[0] + "=" * (-len(parts[0]) % 4)))
    if time.time() >= g["expires"]:
        raise HTTPException(410, {"error": "expired_ticket"})
    return g


def _hub_request(url: str, body: dict | None = None) -> dict:
    c = _need_cfg()
    headers = {"Authorization": "Bearer " + c["MIRA_TOKEN"], "Accept": "application/json"}
    data = None if body is None else {**body, "args": json.dumps(body["args"])}
    try:
        r = httpx.request("POST" if data else "GET", url, headers=headers, data=data, timeout=20, follow_redirects=False)
    except httpx.HTTPError:
        raise HTTPException(502, {"error": "hub_unreachable"})
    if r.status_code >= 400:
        raise HTTPException(502 if r.status_code >= 500 else r.status_code, {"error": "hub_request_failed", "hub_status": r.status_code})
    return r.json()


def _columns(tid: str) -> list[str]:
    fm = replay.fm()
    cols = ["wind", "power", "rotor_rpm", "gen_rpm", "ambient", "status_type_id"]
    for ch in fm.channels:
        cols += [ch, f"pred_{ch}", f"resid_{ch}", f"z_{ch}"]
    cols += ["score", "persistent", "risk_index", "level", "lead_channel"]
    have = set(replay.by_turbine[tid].columns)
    return [c for c in cols if c in have]


def _val(v):
    if isinstance(v, (pd.Timestamp,)):
        return str(v)
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None if v is None else str(v)
    return None if f != f else round(f, 4)


@hub.get("/status")
def status():
    return {"enabled": _cfg() is not None}


@hub.post("/explain")
async def explain(request: Request, user: User = U):
    require(user, "senior", "executive")
    c = _need_cfg()
    body = await request.json()
    tid = body.get("turbine") if isinstance(body, dict) else None
    question = (body.get("question") or "").strip()[:1000] if isinstance(body, dict) else ""
    if not isinstance(tid, str) or tid not in replay.turbines():
        raise HTTPException(404, {"error": "unknown_turbine"})
    row = replay.latest(tid)
    if row is None:
        raise HTTPException(409, {"error": "no_data_at_cursor"})
    pinned = pd.Timestamp(row["ts"])
    det = fleet.explanation(tid)  # deterministic, shown at once
    frm = pinned - pd.Timedelta(hours=WINDOW_H_DEFAULT)
    grant = {"t": tid, "run": replay.run_id, "from": str(frm), "to": str(pinned)}
    grant["expires"] = int(time.time()) + TICKET_LIFETIME_S
    origin = os.environ.get("FOREWIND_PUBLIC_ORIGIN", "https://forewind.codegeex.dev").rstrip("/")
    data_url = f"{origin}/api/hub/readings?ticket={_ticket(grant)}"
    rid = "fw-" + uuid.uuid4().hex[:24]
    summary = {k: det.get(k) for k in ("risk_level", "risk_index", "observed", "expected", "residual", "anomaly", "trend", "suggested_next_action")}
    if isinstance(summary.get("expected"), dict):
        summary["expected"] = {k: v for k, v in summary["expected"].items() if k != "shap_attribution"}
    kind = body.get("kind", "alert")
    if kind not in ("alert", "plan", "question"):
        raise HTTPException(400, {"error": "invalid_kind"})
    plan = None
    if kind == "plan":
        require(user, "senior")
        with _db.session() as s:
            ws = _orch.compute_windows(s, tid)
        # compact one-liners: hub job args are limited (~4 KB); recommended + eligible first, then the cheapest rejected
        def line(w):
            st = "RECOMMENDED" if w.get("cheapestEligible") else ("eligible" if w.get("eligible") else
                 "rejected: " + "; ".join(c["label"] for c in w.get("checks", []) if not c.get("ok"))[:120])
            return f'{w["id"]} {pd.Timestamp(w["start"], unit="ms"):%Y-%m-%d %H:%M} lost EUR {w.get("lostRevenue") or 0:.0f} wind {w.get("windMs")} -> {st}'
        order = sorted(ws, key=lambda w: (not w.get("cheapestEligible"), not w.get("eligible"), w.get("lostRevenue") or 0))
        plan = {"summary": _opt.explain(ws)[:700], "policy": "simulated demo thresholds, not SKF-approved; site clearance always pending",
                "windows_total": len(ws), "eligible": sum(1 for w in ws if w.get("eligible")), "windows": [line(w) for w in order[:8]]}
        summary = {k: summary.get(k) for k in ("risk_level", "risk_index", "suggested_next_action")}
        default_q = (f"Explain the maintenance plan for turbine {tid}: why the recommended window won, why the cheaper or earlier "
                     "windows were rejected (name the failed constraint), and what is still pending (site clearance).")
    elif kind == "question":
        if not question:
            raise HTTPException(400, {"error": "question_required"})
        default_q = question
    else:
        default_q = f"Explain the current alert state of turbine {tid} at the pinned replay time, using the data."
    args = {
        "skill": "forewind", "question": question or default_q, "kind": "explain_plan" if plan else ("follow_up" if kind == "question" else "explain_alert"), "maintenance_plan": plan,
        "dataset": "forewind-replay", "turbines": [tid], "from": str(frm), "to": str(pinned),
        "turbine": tid, "run_id": replay.run_id, "pinned_source_timestamp": str(pinned), "data_source": DATA_SOURCE,
        "data_mode": "historical_replay (real SCADA, time-shifted; dispatch simulated)", "model_version": replay.model_version,
        "engine_explanation": summary, "limitations": det.get("limitations"), "data_url": data_url,
        "instructions": "Read data_url (follow next_offset). Explain what changed vs the healthy expectation (pred_* = healthy expectation, resid_* = measured minus expected, z_* = residual in sigma), "
                        "how long it persisted, and why expert review is or is not recommended. Cite source timestamps. "
                        "Temperatures only, no vibration: no spall location, no remaining-life estimate. Short, for a maintenance planner. "
                        "For explain_plan: Forewind already did the math; explain maintenance_plan, do not recompute or invent windows. "
                        "If no window is eligible, say what ruled them out and recommend none. Site clearance always stays pending.",
    }
    if len(json.dumps(args, separators=(",", ":"))) > HUB_ARGS_MAX:
        args["limitations"] = "historical replay; temperatures only; no spall location; no remaining-life estimate"
    if len(json.dumps(args, separators=(",", ":"))) > HUB_ARGS_MAX:
        raise HTTPException(413, {"error": "hub_args_too_large"})  # the hub stores job args as TEXT(4096)
    job = _hub_request(c["MIRA_SUBMIT_URL"], {"request_id": rid, "action": "wind_question_ai", "args": args})
    return {"request_id": rid, "hub_status": job.get("status"), "pinned": {"turbine": tid, "run_id": replay.run_id, "source_timestamp": str(pinned)},
            "engine_explanation": det}


@hub.get("/explain/{rid}")
def explain_status(rid: str, user: User = U):
    require(user, "senior", "executive")
    c = _need_cfg()
    if not ID_RE.match(rid):
        raise HTTPException(400, {"error": "invalid_request_id"})
    return _hub_request(c["MIRA_STATUS_URL"].replace("{id}", rid))


@hub.get("/readings")
def readings(ticket: str, offset: int = Query(0, ge=0), limit: int = Query(PAGE, ge=1, le=PAGE)):
    """Agent data feed (no user session: the signed ticket is the permission). Rows up to the pinned tick only."""
    g = _grant(ticket)
    if g["run"] != replay.run_id or g["t"] not in replay.turbines():
        raise HTTPException(409, {"error": "replay_run_changed", "pinned_run": g["run"]})
    to = pd.Timestamp(g["to"])
    d = replay.rows(g["t"], upto=to)
    d = d[d["ts"] > pd.Timestamp(g["from"])]
    cols = _columns(g["t"])
    page = d.iloc[offset: offset + limit]
    rows = [{"turbine": g["t"], "timestamp": str(r["ts"]), "values": [_val(r[c]) for c in cols]} for _, r in page.iterrows()]
    n = len(d)
    fm = replay.fm()
    return {"dataset": "forewind-replay", "data_source": DATA_SOURCE, "run_id": g["run"], "from": g["from"], "to": g["to"],
            "turbines": [g["t"]], "columns": {g["t"]: cols},
            "channels": {ch: fm.channel_meta[ch] for ch in fm.channels},
            "coverage": "10-minute SCADA rows of the replay, up to the pinned tick. level: 0 green, 1 yellow, 2 red.",
            "matched_rows": n, "next_offset": offset + limit if offset + limit < n else None, "rows": rows}
