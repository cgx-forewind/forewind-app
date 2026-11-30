"""Identity → role. Enforced on the backend for every request; the frontend only reflects it.

FOREWIND_AUTH_MODE
  demo        Local / hackathon demo. Role = X-Demo-Role header (the UI's demo role switcher). This is NOT
              authentication and is refused unless the mode is explicitly `demo`.
  databricks  Databricks Apps forwards the signed-in user's e-mail (X-Forwarded-Email). The role comes from
              FOREWIND_USER_ROLES ("a@x=senior,b@x=executive,c@x=technician:T-01"); the demo header is ignored.
"""
from __future__ import annotations

from dataclasses import dataclass

from fastapi import HTTPException, Request

from ..config import settings
from ..database import db
from ..database.db import Call, Task, Technician
from .replay import replay

ROLES = {"senior", "executive", "technician"}


@dataclass
class User:
    email: str
    role: str
    tech_id: str | None = None
    name: str | None = None
    demo: bool = False


def _role_map() -> dict:
    out = {}
    for item in settings.user_roles.split(","):
        if "=" in item:
            email, spec = item.strip().split("=", 1)
            role, _, tech = spec.partition(":")
            out[email.strip().lower()] = (role.strip(), tech.strip() or None)
    return out


def _demo_tech() -> str | None:
    """Demo technician identity: the technician currently being called / assigned, else the first roster entry."""
    with db.session() as s:
        c = s.query(Call).filter_by(scenario_run=replay.run_id, status="ringing").order_by(Call.started_at.desc()).first()
        if c and c.queue:
            return c.queue[c.candidate_idx]
        t = s.query(Task).filter(Task.scenario_run == replay.run_id, Task.tech_id.isnot(None)).order_by(Task.created_at.desc()).first()
        if t:
            return t.tech_id
        first = s.query(Technician).order_by(Technician.id).first()
        return first.id if first else None


def current_user(request: Request) -> User:
    if settings.auth_mode == "demo":
        role = (request.headers.get("x-demo-role") or "senior").lower()
        if role not in ROLES:
            raise HTTPException(400, {"error": f"unknown demo role '{role}'"})
        tech = None
        if role == "technician":
            tech = request.headers.get("x-demo-tech") or _demo_tech()
        return User(email=f"demo-{role}@forewind.local", role=role, tech_id=tech, demo=True)
    email = (request.headers.get("x-forwarded-email") or "").lower()
    if not email:
        raise HTTPException(401, {"error": "Not signed in (X-Forwarded-Email missing)."})
    role, tech = _role_map().get(email, (settings.default_role or None, None))
    if role not in ROLES:
        raise HTTPException(403, {"error": f"{email} has no Forewind role. Ask an administrator (FOREWIND_USER_ROLES)."})
    if role == "technician" and not tech:
        with db.session() as s:
            row = s.query(Technician).filter_by(user_email=email).first()
            tech = row.id if row else None
    return User(email=email, role=role, tech_id=tech)


def require(user: User, *roles: str) -> None:
    if user.role not in roles:
        raise HTTPException(403, {"error": f"Role '{user.role}' is not allowed to do this (requires {', '.join(roles)})."})
