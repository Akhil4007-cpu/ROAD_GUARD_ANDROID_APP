"""
Road-damage hotspot aggregation.

A hotspot is a geographic grouping of road-damage incidents of one type. It
describes where damage has been reported. It is not proof of danger, and it is
not a crash or accident probability.

Method (kept simple and explainable):

1. Only incidents of one type are grouped together. Potholes, cracks and
   manholes never share a hotspot.
2. Incidents are linked when their vehicle-position coordinates are within
   ``hotspot_radius_m`` of each other (single-linkage, via a union-find).
3. A hotspot is reported only when it has at least ``hotspot_min_reports``
   independent reports. Independent reports are distinct ride sessions, so one
   ride repeatedly passing a hazard does not inflate the count.
4. Severity is a bucket of the independent report count, not a probability:
   LOW below 3, MEDIUM below 6, HIGH from 6. These thresholds are documented
   constants, not learned values.
5. A hotspot is VERIFIED only when at least one of its incidents has been
   verified by an administrator. Several model detections alone never verify it.

Hotspots are recomputed from incidents on request. They are persisted so the
map can read them without repeating the work.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.database.models import IncidentObservation, RoadHotspot, RoadIncident
from app.services.geometry_service import haversine_m

SEVERITY_MEDIUM_FROM = 3
SEVERITY_HIGH_FROM = 6
EXCLUDED_STATUSES = ("REJECTED", "EXPIRED")


@dataclass(frozen=True)
class HotspotSummary:
    hotspot_id: int
    incident_type: str
    latitude: float
    longitude: float
    incident_count: int
    observation_count: int
    independent_report_count: int
    verified_count: int
    unverified_count: int
    severity: str
    verification_status: str
    first_reported_at: datetime
    last_reported_at: datetime


def severity_for(independent_reports: int) -> str:
    """Bucket an independent report count into LOW, MEDIUM or HIGH."""
    if independent_reports >= SEVERITY_HIGH_FROM:
        return "HIGH"
    if independent_reports >= SEVERITY_MEDIUM_FROM:
        return "MEDIUM"
    return "LOW"


def _cluster(incidents: list[RoadIncident], radius_m: float) -> list[list[RoadIncident]]:
    """Single-linkage clusters of incidents within ``radius_m`` of each other."""
    parent = list(range(len(incidents)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(incidents)):
        for j in range(i + 1, len(incidents)):
            a, b = incidents[i], incidents[j]
            if haversine_m(a.latitude, a.longitude, b.latitude, b.longitude) <= radius_m:
                parent[find(i)] = find(j)

    groups: dict[int, list[RoadIncident]] = {}
    for i, inc in enumerate(incidents):
        groups.setdefault(find(i), []).append(inc)
    return list(groups.values())


def _centre(group: list[RoadIncident]) -> tuple[float, float]:
    return (
        sum(i.latitude for i in group) / len(group),
        sum(i.longitude for i in group) / len(group),
    )


def rebuild_hotspots(db: Session, settings: Settings) -> list[HotspotSummary]:
    """Recompute all hotspots from current incidents and store them. Returns the qualifying ones."""
    incidents = list(
        db.scalars(
            select(RoadIncident).where(
                RoadIncident.latitude.is_not(None),
                RoadIncident.longitude.is_not(None),
                RoadIncident.verification_status.notin_(EXCLUDED_STATUSES),
            )
        ).all()
    )
    db.query(RoadHotspot).delete()

    summaries: list[HotspotSummary] = []
    by_type: dict[str, list[RoadIncident]] = {}
    for inc in incidents:
        by_type.setdefault(inc.incident_type, []).append(inc)

    for incident_type, group_list in by_type.items():
        for group in _cluster(group_list, settings.hotspot_radius_m):
            ids = [i.id for i in group]
            independent = int(
                db.scalar(
                    select(func.count(func.distinct(IncidentObservation.ride_session_id))).where(
                        IncidentObservation.incident_id.in_(ids),
                        IncidentObservation.ride_session_id.is_not(None),
                    )
                )
                or 0
            )
            if independent < settings.hotspot_min_reports:
                continue
            observations = int(
                db.scalar(select(func.count(IncidentObservation.id)).where(IncidentObservation.incident_id.in_(ids))) or 0
            )
            verified = sum(1 for i in group if i.verification_status == "VERIFIED")
            unverified = len(group) - verified
            lat, lon = _centre(group)
            status = "VERIFIED" if verified else "ACTIVE_UNVERIFIED"
            severity = severity_for(independent)
            first = min(i.first_observed_at for i in group)
            last = max(i.last_observed_at for i in group)
            row = RoadHotspot(
                incident_type=incident_type,
                latitude=lat,
                longitude=lon,
                incident_count=len(group),
                report_count=independent,
                verified_count=verified,
                severity=severity,
                verification_status=status,
                first_reported_at=first,
                last_reported_at=last,
            )
            db.add(row)
            db.flush()
            summaries.append(
                HotspotSummary(
                    hotspot_id=row.id,
                    incident_type=incident_type,
                    latitude=lat,
                    longitude=lon,
                    incident_count=len(group),
                    observation_count=observations,
                    independent_report_count=independent,
                    verified_count=verified,
                    unverified_count=unverified,
                    severity=severity,
                    verification_status=status,
                    first_reported_at=first,
                    last_reported_at=last,
                )
            )
    db.flush()
    return summaries
