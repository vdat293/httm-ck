"""Định nghĩa bảng dữ liệu SQLAlchemy cho hệ thống phân loại bưu kiện."""

from datetime import datetime
from sqlalchemy import Column, DateTime, Float, Integer, String, Text
from sqlalchemy.orm import declarative_base

Base = declarative_base()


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
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
