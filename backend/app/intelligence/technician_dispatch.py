"""Deterministic technician selection: eligibility gates first, then ranking.

Travel time is an ESTIMATE: straight-line distance on the schematic site map × a detour factor / average speed
+ mobilisation time. It is not a driving route and is labelled as such in every response.
Technician identities and locations are synthetic demonstration data.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from ..config import REQUIRED_CERTS, REQUIRED_EQUIPMENT, REQUIRED_SKILL

KM_PER_UNIT = 0.18  # schematic map units → km (synthetic layout)
DETOUR_FACTOR = 1.3  # straight line → approximate road distance
MOBILISE_MIN = {"Helicopter transfer": 25}
TRAVEL_NOTE = "Estimated travel time (straight-line distance × 1.3 detour factor ÷ average speed + mobilisation). Not a routed driving time."


@dataclass
class Tech:
    id: str
    name: str
    base: str
    x: float
    y: float
    status: str
    on_call: bool
    transport: str
    speed_kmh: float
    skills: list
    certs: list
    equipment: list
    site_access: list
    rating: float
    phone: str
    unavailable_days: list
    workload_h: float
    current_assignment: str | None = None

    def ui(self, *, private: bool = True) -> dict:
        """Frontend `Technician` shape. private=False strips phone and location (executive / other technicians)."""
        return {
            "id": self.id, "name": self.name, "base": self.base, "x": self.x if private else 50.0, "y": self.y if private else 50.0,
            "status": self.status, "onCall": self.on_call, "transport": self.transport, "speedKmh": self.speed_kmh,
            "skills": self.skills, "certs": self.certs, "equipment": self.equipment, "rating": self.rating,
            "phone": self.phone if private else "restricted", "currentAssignment": self.current_assignment,
            "unavailableDays": self.unavailable_days, "workloadH": self.workload_h,
        }


def distance_km(ax: float, ay: float, bx: float, by: float) -> float:
    return math.hypot(ax - bx, ay - by) * KM_PER_UNIT * DETOUR_FACTOR


def eta_minutes(t: Tech, tx: float, ty: float) -> int:
    km = distance_km(t.x, t.y, tx, ty)
    return int(round(km / max(t.speed_kmh, 1) * 60 + MOBILISE_MIN.get(t.transport, 10)))


def missing_qualifications(t: Tech) -> list[str]:
    missing = []
    if REQUIRED_SKILL not in t.skills:
        missing.append(REQUIRED_SKILL)
    missing += [c for c in REQUIRED_CERTS if c not in t.certs]
    missing += [e for e in REQUIRED_EQUIPMENT if e not in t.equipment]
    return missing


def available_on_day(t: Tech, day_offset: int) -> bool:
    return t.status != "off_shift" and day_offset not in (t.unavailable_days or []) and t.current_assignment is None


def rank(techs: list[Tech], *, turbine_id: str, tx: float, ty: float, site: str, emergency: bool,
         day_offset: int | None = None, exclude_ids: tuple | list = ()) -> list[dict]:
    """Return frontend `Candidate` dicts: eligible first (best first), then rejected with the reason."""
    out = []
    for t in techs:
        km = distance_km(t.x, t.y, tx, ty)
        eta = eta_minutes(t, tx, ty)
        missing = missing_qualifications(t)
        excluded = None
        if missing:
            excluded = f"Missing: {', '.join(missing)}"
        elif site not in (t.site_access or []):
            excluded = "No site access permission for this wind farm"
        elif t.status == "off_shift":
            excluded = "Off shift for the planning horizon"
        elif not emergency and day_offset is not None and day_offset in (t.unavailable_days or []):
            excluded = "Not available on the selected day"
        elif emergency and not t.on_call:
            excluded = "Not on emergency call rota"
        elif t.id in exclude_ids:
            excluded = "Already contacted / declined for this task"
        elif t.current_assignment or t.status == "busy":
            excluded = "Currently assigned elsewhere"
        reasons = []
        if not missing:
            reasons.append(f"Holds all {len(REQUIRED_CERTS)} required certifications and the bearing-replacement skill")
        reasons.append(f"Est. arrival {eta} min by {t.transport.lower()} (~{km:.1f} km, estimate — not a routed distance)")
        if not emergency:
            reasons.append(f"Weekly workload {t.workload_h:g} h · rating {t.rating:.1f}")
        score = 1000 - eta if emergency else 100 - eta * 0.22 - t.workload_h * 0.55 + t.rating * 4
        out.append({"tech": t.ui(), "etaMin": eta, "distanceKm": round(km, 1), "score": round(score, 1),
                    "qualified": excluded is None, "reasons": reasons, **({"excluded": excluded} if excluded else {})})
    out.sort(key=lambda c: (not c["qualified"], -c["score"]))
    return out


def explain(cands: list[dict], emergency: bool) -> str:
    q = [c for c in cands if c["qualified"]]
    if not q:
        return ("No eligible technician is currently available. The engine will not dispatch an unqualified person; "
                "the incident is escalated to the senior.")
    top = q[0]
    if emergency:
        why = (f"Emergency prioritisation: among {len(q)} eligible on-call technicians, {top['tech']['name']} has the shortest "
               f"estimated response time ({top['etaMin']} min by {top['tech']['transport'].lower()}).")
    else:
        why = (f"{top['tech']['name']} ranks first of {len(q)} eligible technicians on the travel-time / workload / rating blend "
               f"({top['etaMin']} min, {top['tech']['workloadH']:g} h weekly load, rating {top['tech']['rating']:.1f}).")
    alt = f" Next in line: {q[1]['tech']['name']} ({q[1]['etaMin']} min)." if len(q) > 1 else ""
    ex = [c for c in cands if not c["qualified"]]
    ex_txt = (" Rejected: " + "; ".join(f"{c['tech']['name']} ({c['excluded']})" for c in ex) + ".") if ex else ""
    return why + alt + ex_txt + " " + TRAVEL_NOTE + " Selection never replaces on-site safety clearance. Technician data is synthetic."


SEED_TECHNICIANS = [
    dict(id="T-01", name="Omar Haddad", base="North depot", x=30, y=38, status="available", on_call=True, transport="Service van", speed_kmh=55,
         skills=[REQUIRED_SKILL, "Condition monitoring", "Rope access"], certs=[*REQUIRED_CERTS, "LV switching"],
         equipment=["Hydraulic bearing puller", "Torque kit", "Alignment laser", "Fall-arrest set"], rating=4.8, phone="+00 555 0101", unavailable_days=[], workload_h=14),
    dict(id="T-02", name="Lena Brandt", base="Central hub", x=58, y=56, status="available", on_call=True, transport="4x4 pickup", speed_kmh=45,
         skills=[REQUIRED_SKILL, "Lubrication systems", "Vibration analysis"], certs=[*REQUIRED_CERTS, "Confined space"],
         equipment=["Hydraulic bearing puller", "Torque kit", "Borescope", "Fall-arrest set"], rating=4.7, phone="+00 555 0102", unavailable_days=[2], workload_h=22),
    dict(id="T-03", name="Mateo Silva", base="South hub", x=76, y=84, status="available", on_call=True, transport="4x4 pickup", speed_kmh=45,
         skills=[REQUIRED_SKILL, "Rope access", "Blade inspection"], certs=[*REQUIRED_CERTS],
         equipment=["Torque kit", "Hydraulic bearing puller", "Fall-arrest set"], rating=4.5, phone="+00 555 0103", unavailable_days=[0, 1], workload_h=31),
    dict(id="T-04", name="Aisha Rahman", base="Mobile crew", x=14, y=70, status="available", on_call=False, transport="Service van", speed_kmh=55,
         skills=["Condition monitoring", "Lubrication systems", "Gearbox service"], certs=["GWO Basic Safety", "GWO Working at Heights"],
         equipment=["Borescope", "Grease pump kit", "Fall-arrest set"], rating=4.6, phone="+00 555 0104", unavailable_days=[], workload_h=9),
    dict(id="T-05", name="Jonas Weber", base="Transfer pad", x=92, y=18, status="available", on_call=True, transport="Helicopter transfer", speed_kmh=180,
         skills=[REQUIRED_SKILL, "Rope access", "Crane coordination"], certs=[*REQUIRED_CERTS, "Helicopter hoist (HUET)"],
         equipment=["Hydraulic bearing puller", "Torque kit", "Fall-arrest set", "Lift-plan kit"], rating=4.9, phone="+00 555 0105", unavailable_days=[3], workload_h=18),
    dict(id="T-06", name="Priya Nair", base="North depot", x=34, y=42, status="off_shift", on_call=False, transport="Service van", speed_kmh=55,
         skills=[REQUIRED_SKILL, "Vibration analysis"], certs=[*REQUIRED_CERTS],
         equipment=["Torque kit", "Borescope"], rating=4.4, phone="+00 555 0106", unavailable_days=[0, 1, 2, 3, 4, 5, 6], workload_h=0),
]
