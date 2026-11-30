"""Financial calculation service (deterministic; the LLM never computes money).

Two clearly separated sources:
  * jobs created by the workflow in this session (planned cost / emergency cost / lost revenue from the optimiser);
  * an optional SYNTHETIC demonstration ledger for past months (FOREWIND_SEED_DEMO_LEDGER=1) so the executive
    charts are not empty. It is labelled synthetic everywhere and can be switched off.
Unit costs are simulated assumptions from config (not SKF or customer data).
"""
from __future__ import annotations

from datetime import datetime

from ..config import settings
from ..database.db import Job
from .replay import replay

_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
# synthetic ledger, k EUR per month for the 11 months before the current one
_PLANNED = [96, 102, 88, 110, 94, 118, 104, 99, 121, 108, 92]
_REACTIVE = [88, 0, 64, 0, 0, 71, 0, 0, 0, 52, 0]
_LOST = [54, 31, 49, 28, 33, 52, 26, 22, 29, 47, 25]
_AVOIDED = [210, 180, 236, 190, 260, 236, 180, 210, 236, 250, 208]
_PROGRAM_COST = 640_000


def job_dict(j: Job) -> dict:
    return {"id": j.id, "turbineId": j.turbine_id, "kind": j.kind, "status": j.status, "plannedCost": j.planned_cost, "lostRevenue": round(j.lost_revenue or 0, 2),
            "reactiveCostAvoided": j.reactive_cost_avoided, "label": j.label}


def summary(s) -> dict:
    jobs = s.query(Job).filter(Job.scenario_run == replay.run_id, Job.status != "cancelled").all()
    done, open_ = [j for j in jobs if j.status == "completed"], [j for j in jobs if j.status == "open"]
    d_cost, d_avoid, d_lost = sum(j.planned_cost for j in done), sum(j.reactive_cost_avoided for j in done), sum(j.lost_revenue or 0 for j in done)
    o_cost, o_lost = sum(j.planned_cost for j in open_), sum(j.lost_revenue or 0 for j in open_)
    seeded = settings.seed_demo_ledger
    k = 1000
    now = datetime.now()
    monthly = []
    if seeded:
        for i in range(11):
            m = _MONTHS[(now.month - 12 + i) % 12]
            monthly.append({"month": m, "planned": _PLANNED[i] * k, "reactive": _REACTIVE[i] * k, "lost": _LOST[i] * k, "avoided": _AVOIDED[i] * k, "kind": "realized"})
    monthly.append({"month": _MONTHS[now.month - 1] + " (now)", "planned": sum(j.planned_cost for j in done if j.kind == "planned"),
                    "reactive": sum(j.planned_cost for j in done if j.kind == "emergency"), "lost": d_lost, "avoided": d_avoid, "kind": "realized"})
    if open_:
        monthly.append({"month": "Open jobs", "planned": sum(j.planned_cost for j in open_ if j.kind == "planned"),
                        "reactive": sum(j.planned_cost for j in open_ if j.kind == "emergency"), "lost": o_lost,
                        "avoided": sum(j.reactive_cost_avoided for j in open_), "kind": "projected"})
    base_planned = sum(_PLANNED) * k if seeded else 0
    base_reactive = sum(_REACTIVE) * k if seeded else 0
    base_lost = sum(_LOST) * k if seeded else 0
    base_avoided = sum(_AVOIDED) * k if seeded else 0
    program = _PROGRAM_COST if seeded else 0
    planned_spend = base_planned + sum(j.planned_cost for j in done if j.kind == "planned")
    reactive_spend = base_reactive + sum(j.planned_cost for j in done if j.kind == "emergency")
    avoided = base_avoided + d_avoid
    savings = avoided - program - (d_cost + d_lost if not seeded else 0)
    return {
        "realized": {"spend": planned_spend + reactive_spend, "avoided": avoided, "savings": savings, "lostRevenue": base_lost + d_lost,
                     "plannedSpend": planned_spend, "reactiveSpend": reactive_spend, "prevented": (11 if seeded else 0) + len(done),
                     "predicted": (14 if seeded else 0) + len(done) + len(open_), "plannedJobs": (37 if seeded else 0) + sum(1 for j in done if j.kind == "planned"),
                     "reactiveJobs": (4 if seeded else 0) + sum(1 for j in done if j.kind == "emergency"), "programCost": program,
                     "roi": (savings / program) if program else 0},
        "projected": {"pendingSavings": sum(j.reactive_cost_avoided - j.planned_cost - (j.lost_revenue or 0) for j in open_),
                      "exposure": len(open_) * settings.reactive_failure_cost, "upcomingCost": o_cost, "upcomingLost": o_lost, "openJobs": len(open_)},
        "monthly": monthly,
        "assumptions": {"reactiveFailureCost": settings.reactive_failure_cost, "plannedJobCost": settings.planned_job_cost, "emergencyJobCost": settings.emergency_job_cost},
        "source": ("SYNTHETIC demonstration ledger for past months + jobs created in this session" if seeded else "jobs created in this session only"),
        "labels": {"unit_costs": "simulated assumptions", "avoided_cost": "hypothetical (assumed unplanned-failure cost), not a measured saving",
                   "lost_revenue": f"optimiser estimate: power curve × wind × price (rated power assumed; price source: {settings.price_source})",
                   "rated_power": __import__("backend.app.services.assumptions", fromlist=["rated_power_label"]).rated_power_label()},
        "synthetic": True,
    }
