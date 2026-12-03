"""Định nghĩa bảng dữ liệu SQLAlchemy cho hệ thống phân loại bưu kiện."""

from datetime import datetime, timezone
from sqlalchemy import Column, DateTime, Float, Integer, String, Text
from sqlalchemy.orm import declarative_base

Base = declarative_base()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Parcel(Base):
    __tablename__ = "parcels"

    id = Column(Integer, primary_key=True, index=True)
    tracking_code = Column(String(64), index=True, nullable=True)
    raw_payload = Column(Text, nullable=True)
    payload_format = Column(String(16), default="NONE")  # STRING | JSON | OCR_TEXT | NONE
    zone = Column(String(16), index=True, nullable=False)  # BAC | TRUNG | NAM | ERROR
    detect_method = Column(String(16), nullable=False)  # QR | BARCODE | OCR | DAMAGED | UNREADABLE
    confidence = Column(Float, default=0.0)
    pos_x = Column(Float, nullable=True)
    pos_y = Column(Float, nullable=True)
    angle_deg = Column(Float, nullable=True)
    image_path = Column(String(255), nullable=True)
    status = Column(String(16), default="SORTED")  # SORTED | MANUAL_REVIEW | RESOLVED
    created_at = Column(DateTime(timezone=True), default=_utcnow, index=True)


class ZoneTrajectory(Base):
    """Lưu kịch bản chuỗi bước góc servo cho từng khu vực phân loại."""

    __tablename__ = "zone_trajectories"

    zone = Column(String(16), primary_key=True)  # BAC | TRUNG | NAM | ERROR
    label = Column(String(64), nullable=False)
    steps_payload = Column(Text, nullable=False)  # Dạng "b,s,e,w,t,g|b,s,e,w,t,g|..."
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)
