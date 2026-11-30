"""Operational storage (SQLAlchemy). SQLite locally; Lakebase/Postgres on Databricks via DATABASE_URL.

Only operational/workflow state lives here. Sensor data and model outputs come from the Gold replay pack + trained
models (see app.services.replay) and are never written by the LLM.
"""
from __future__ import annotations

import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import JSON, Boolean, Column, Float, Integer, String, Text, UniqueConstraint, create_engine
from sqlalchemy.orm import declarative_base, sessionmaker
from sqlalchemy.pool import StaticPool

from ..config import settings

Base = declarative_base()
now_ms = lambda: int(time.time() * 1000)  # noqa: E731
new_id = lambda p: f"{p}-{uuid.uuid4().hex[:8]}"  # noqa: E731

# One process-wide lock serialises every state-changing workflow step (approve / respond / transition / advance).
# Together with the DB uniqueness constraints this prevents duplicate dispatch and racing transitions.
WRITE_LOCK = threading.RLock()


class Technician(Base):
    __tablename__ = "technicians"
    id = Column(String, primary_key=True)
    name = Column(String, nullable=False)
    user_email = Column(String)
    base = Column(String)
    x = Column(Float)
    y = Column(Float)
    status = Column(String, default="available")  # available | busy | off_shift
    on_call = Column(Boolean, default=False)
    transport = Column(String)
    speed_kmh = Column(Float)
    skills = Column(JSON, default=list)
    certs = Column(JSON, default=list)
    equipment = Column(JSON, default=list)
    site_access = Column(JSON, default=list)
    rating = Column(Float)
    phone = Column(String)
    unavailable_days = Column(JSON, default=list)
    workload_h = Column(Float, default=0)
    synthetic = Column(Boolean, default=True)


class Alert(Base):
    __tablename__ = "alerts"
    id = Column(String, primary_key=True)
    turbine_id = Column(String, index=True)
    level = Column(String)  # yellow | red
    status = Column(String, default="open")  # open | acknowledged | resolved
    raised_at = Column(Integer)
    source_ts = Column(String)  # timestamp of the dataset row that triggered the alert
    scenario_run = Column(String, index=True)
    risk_index = Column(Float)
    detail = Column(JSON, default=dict)
    acknowledged_by = Column(String)
    __table_args__ = (UniqueConstraint("scenario_run", "turbine_id", "level", name="uq_alert_once"),)


class Advisory(Base):
    """Advisory from the GENERAL anomaly detector (phase-1 models). Informational / senior-review only: nothing in the
    engine reads this table to create a plan, a task or a call."""
    __tablename__ = "advisories"
    id = Column(String, primary_key=True)
    turbine_id = Column(String, index=True)
    tier = Column(String)  # informational | senior_review
    status = Column(String, default="open")  # open | acknowledged
    raised_at = Column(Integer)
    source_ts = Column(String)
    scenario_run = Column(String, index=True)
    detail = Column(JSON, default=dict)
    acknowledged_by = Column(String)
    __table_args__ = (UniqueConstraint("scenario_run", "turbine_id", "tier", name="uq_advisory_once"),)


class Plan(Base):
    __tablename__ = "plans"
    id = Column(String, primary_key=True)
    alert_id = Column(String, index=True)
    turbine_id = Column(String, index=True)
    kind = Column(String)  # planned | emergency
    status = Column(String, default="awaiting_approval")  # awaiting_approval | approved | rejected | superseded
    windows = Column(JSON, default=list)
    selected_window_id = Column(String)
    candidates = Column(JSON, default=list)
    selection_note = Column(Text, default="")
    created_at = Column(Integer)
    decided_at = Column(Integer)
    decided_by = Column(String)
    reject_reason = Column(Text)
    scenario_run = Column(String, index=True)


class Task(Base):
    __tablename__ = "tasks"
    id = Column(String, primary_key=True)
    plan_id = Column(String, index=True)
    alert_id = Column(String)
    turbine_id = Column(String, index=True)
    kind = Column(String)  # planned | emergency
    state = Column(String, default="proposed")
    tech_id = Column(String, index=True)
    window_id = Column(String)
    action = Column(Text)
    eta_min = Column(Float)
    offered_at = Column(Integer)
    accepted_at = Column(Integer)
    clearance = Column(JSON, default=list)  # confirmations per SAFETY_CHECKLIST item
    clearance_confirmed_at = Column(Integer)
    decline_reason = Column(Text)
    completion_notes = Column(Text)
    findings = Column(Text)
    declined_by = Column(JSON, default=list)  # technicians that already declined (never re-offered)
    active = Column(Boolean, default=True)  # False once completed / cancelled / escalated
    active_key = Column(String, unique=True)  # "<run>:<turbine>" while active → one active task per turbine
    scenario_run = Column(String, index=True)
    created_at = Column(Integer)
    version = Column(Integer, default=0)  # optimistic concurrency token


class TaskHistory(Base):
    __tablename__ = "task_history"
    id = Column(Integer, primary_key=True, autoincrement=True)
    task_id = Column(String, index=True)
    ts = Column(Integer)
    from_state = Column(String)
    to_state = Column(String)
    actor = Column(String)
    note = Column(Text)


class EngineEvent(Base):
    __tablename__ = "engine_events"
    id = Column(String, primary_key=True)
    seq = Column(Integer, index=True)
    ts = Column(Integer)
    step = Column(Integer)
    title = Column(String)
    status = Column(String)
    explanation = Column(Text)
    details = Column(JSON, default=list)
    turbine_id = Column(String)
    actor = Column(String)
    scenario_run = Column(String, index=True)


class Notice(Base):
    __tablename__ = "notices"
    id = Column(String, primary_key=True)
    ts = Column(Integer)
    roles = Column(JSON, default=list)
    tech_id = Column(String)  # when set, technician-role visibility is limited to this technician
    severity = Column(String)
    title = Column(String)
    body = Column(Text)
    link = Column(String)
    read_by = Column(JSON, default=list)
    scenario_run = Column(String, index=True)


class Call(Base):
    """Simulated emergency call sequence. No real telephony is ever contacted."""
    __tablename__ = "calls"
    id = Column(String, primary_key=True)
    alert_id = Column(String)
    task_id = Column(String)
    turbine_id = Column(String)
    status = Column(String, default="ringing")  # ringing | connected | escalated | ended
    candidate_idx = Column(Integer, default=0)
    attempts = Column(JSON, default=list)
    transcript = Column(JSON, default=list)
    queue = Column(JSON, default=list)  # ordered eligible technician ids fixed when the incident started
    started_at = Column(Integer)
    simulated = Column(Boolean, default=True)
    scenario_run = Column(String, index=True)


class Job(Base):
    __tablename__ = "jobs"
    id = Column(String, primary_key=True)
    task_id = Column(String)
    turbine_id = Column(String)
    kind = Column(String)
    status = Column(String, default="open")  # open | completed | cancelled
    planned_cost = Column(Float)
    lost_revenue = Column(Float)
    reactive_cost_avoided = Column(Float)
    label = Column(String)
    created_at = Column(Integer)
    completed_at = Column(Integer)
    scenario_run = Column(String, index=True)


class Report(Base):
    __tablename__ = "reports"
    id = Column(String, primary_key=True)
    kind = Column(String)
    title = Column(String)
    created_at = Column(Integer)
    created_by = Column(String)
    turbine_id = Column(String)
    body = Column(Text)
    data = Column(JSON, default=dict)
    scenario_run = Column(String, index=True)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id = Column(Integer, primary_key=True, autoincrement=True)
    ts = Column(Integer)
    actor = Column(String)
    role = Column(String)
    action = Column(String)
    target = Column(String)
    ok = Column(Boolean)
    detail = Column(JSON, default=dict)


class KV(Base):
    __tablename__ = "kv"
    k = Column(String, primary_key=True)
    v = Column(JSON)


def _sqlite_path(url: str) -> str:
    """The SQLite file must be writable. On a read-only source tree (some hosted runtimes) fall back to the temp dir."""
    import tempfile

    p = Path(url.split("///", 1)[1])
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        probe = p.parent / ".write-probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return url
    except OSError:
        d = Path(tempfile.gettempdir()) / "forewind"
        d.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{(d / p.name).as_posix()}"


class LakebaseToken:
    """Postgres password for Lakebase = a short-lived OAuth token of the app's service principal (valid one hour,
    checked only at login). Fetched through the Databricks SDK and refreshed two minutes before it expires.
    NOT VALIDATED against a workspace — see docs/DATABRICKS_DEPLOYMENT.md."""

    def __init__(self, instance: str = "", endpoint: str = "", client=None, ttl_s: float = 3600.0):
        self.instance, self.endpoint, self._client, self.ttl_s = instance, endpoint, client, ttl_s
        self._token, self._exp, self._lock = None, 0.0, threading.Lock()

    def _fetch(self) -> str:
        if self._client is None:
            from databricks.sdk import WorkspaceClient  # imported late: only needed for Lakebase

            self._client = WorkspaceClient()
        if self.endpoint:  # Lakebase Autoscaling: projects/<p>/branches/<b>/endpoints/<e>
            return self._client.postgres.generate_database_credential(endpoint=self.endpoint).token
        return self._client.database.generate_database_credential(request_id=str(uuid.uuid4()), instance_names=[self.instance]).token

    def __call__(self) -> str:
        with self._lock:
            if self._token is None or time.time() >= self._exp:
                self._token, self._exp = self._fetch(), time.time() + self.ttl_s - 120
            return self._token


def lakebase_url(env) -> str | None:
    """SQLAlchemy URL from the PG* variables Databricks Apps injects for an attached Lakebase resource (no password)."""
    host, user = env.get("PGHOST"), env.get("PGUSER")
    if not (host and user):
        return None
    from urllib.parse import quote

    return (f"postgresql+psycopg://{quote(user, safe='')}@{host}:{env.get('PGPORT', '5432')}/{quote(env.get('PGDATABASE', 'databricks_postgres'), safe='')}"
            f"?sslmode={env.get('PGSSLMODE', 'require')}")


def _make_engine():
    import os

    from sqlalchemy import event

    url = settings.database_url
    if settings.storage == "lakebase":
        pg = lakebase_url(os.environ)
        if pg is None:
            raise RuntimeError("FOREWIND_STORAGE=lakebase but PGHOST / PGUSER are not set: attach a Lakebase database resource to the app.")
        eng = create_engine(pg, pool_pre_ping=True, pool_recycle=1800)
        token = LakebaseToken(instance=os.environ.get("LAKEBASE_INSTANCE", ""), endpoint=os.environ.get("LAKEBASE_ENDPOINT", ""))

        @event.listens_for(eng, "do_connect")
        def _provide_token(dialect, conn_rec, cargs, cparams):  # noqa: ANN001
            cparams["password"] = token()

        return eng
    if url.startswith("sqlite"):
        if ":memory:" in url:
            return create_engine(url, connect_args={"check_same_thread": False}, poolclass=StaticPool)
        return create_engine(_sqlite_path(url), connect_args={"check_same_thread": False, "timeout": 15})
    return create_engine(url, pool_pre_ping=True)


engine = _make_engine()
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, autoflush=True)


def init_db() -> None:
    Base.metadata.create_all(engine)


def storage_info() -> dict:
    """What the operational store is, without ever exposing the connection string."""
    name = engine.dialect.name
    if name == "sqlite":
        return {"backend": "sqlite", "durable_across_restarts": ":memory:" not in settings.database_url,
                "note": "local file store. On Databricks Apps the app's disk is not persistent: workflow state and the audit log are lost when the app restarts or redeploys."}
    return {"backend": name, "durable_across_restarts": True, "note": "external database (Lakebase / Postgres)"}


@contextmanager
def session():
    s = SessionLocal()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def kv_get(s, key: str, default=None):
    row = s.get(KV, key)
    return default if row is None else row.v


def kv_set(s, key: str, value) -> None:
    row = s.get(KV, key)
    if row is None:
        s.add(KV(k=key, v=value))
    else:
        row.v = value


def audit(s, actor: str, role: str, action: str, target: str = "", ok: bool = True, **detail) -> None:
    s.add(AuditLog(ts=now_ms(), actor=actor or "unknown", role=role or "", action=action, target=target, ok=ok, detail=detail))
