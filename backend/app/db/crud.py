"""Các thao tác CRUD với bảng Parcel và ZoneTrajectory."""

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.db.models import Parcel, ZoneTrajectory


def create_parcel(
    db: Session,
    *,
    tracking_code: str | None,
    raw_payload: str | None,
    payload_format: str,
    zone: str,
    detect_method: str,
    confidence: float = 0.0,
    pos_x: float | None = None,
    pos_y: float | None = None,
    angle_deg: float | None = None,
    image_path: str | None = None,
    status: str | None = None,
) -> Parcel:
    resolved_status = status or ("MANUAL_REVIEW" if zone == "ERROR" else "DECODED")
    parcel = Parcel(
        tracking_code=tracking_code,
        raw_payload=raw_payload,
        payload_format=payload_format,
        zone=zone,
        detect_method=detect_method,
        confidence=confidence,
        pos_x=pos_x,
        pos_y=pos_y,
        angle_deg=angle_deg,
        image_path=image_path,
        status=resolved_status,
    )
    db.add(parcel)
    db.commit()
    db.refresh(parcel)
    return parcel


def list_parcels(
    db: Session,
    *,
    zone: str | None = None,
    status: str | None = None,
    search: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[Parcel]:
    stmt = select(Parcel).order_by(Parcel.created_at.desc(), Parcel.id.desc())
    if zone:
        stmt = stmt.where(Parcel.zone == zone.upper())
    if status:
        stmt = stmt.where(Parcel.status == status.upper())
    if search:
        stmt = stmt.where(Parcel.tracking_code.ilike(f"%{search}%"))
    stmt = stmt.offset(offset).limit(limit)
    return list(db.scalars(stmt).all())


def get_parcel(db: Session, parcel_id: int) -> Parcel | None:
    return db.get(Parcel, parcel_id)


def finish_dispatch(db: Session, parcel_id: int, *, sorted_ok: bool) -> None:
    db.execute(
        update(Parcel)
        .where(Parcel.id == parcel_id, Parcel.status == "PENDING_SORT")
        .values(status="SORTED" if sorted_ok else "MANUAL_REVIEW")
    )
    db.commit()


def resolve_parcel(
    db: Session,
    parcel: Parcel,
    *,
    zone: str,
    tracking_code: str | None = None,
) -> Parcel:
    parcel.zone = zone.upper()
    if tracking_code is not None:
        parcel.tracking_code = tracking_code
    parcel.status = "RESOLVED"
    db.commit()
    db.refresh(parcel)
    return parcel


def get_stats_summary(db: Session) -> dict:
    total = db.scalar(select(func.count(Parcel.id))) or 0

    by_zone_rows = db.execute(
        select(Parcel.zone, func.count(Parcel.id)).group_by(Parcel.zone)
    ).all()
    by_zone = {"BAC": 0, "TRUNG": 0, "NAM": 0, "ERROR": 0}
    for z, cnt in by_zone_rows:
        by_zone[z] = cnt

    by_method_rows = db.execute(
        select(Parcel.detect_method, func.count(Parcel.id)).group_by(Parcel.detect_method)
    ).all()
    by_method = {m: cnt for m, cnt in by_method_rows}

    pending_review = (
        db.scalar(select(func.count(Parcel.id)).where(Parcel.status == "MANUAL_REVIEW"))
        or 0
    )

    return {
        "total": total,
        "by_zone": by_zone,
        "by_method": by_method,
        "pending_manual_review": pending_review,
    }


def get_zone_trajectory(db: Session, zone: str) -> ZoneTrajectory | None:
    return db.get(ZoneTrajectory, zone.upper())
