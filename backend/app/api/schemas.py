"""Pydantic schemas cho REST API của hệ thống phân loại bưu kiện."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


ZoneLiteral = Literal["BAC", "TRUNG", "NAM", "ERROR"]


class DecodeTextRequest(BaseModel):
    raw_text: str = Field(..., description="Chuỗi giải mã từ QR/Barcode (dạng chuỗi đơn giản hoặc JSON)")
    code_type: Literal["QR", "BARCODE"] = "QR"
    dispatch_robot: bool = Field(True, description="Gửi lệnh RUN xuống ESP32 để gắp-thả theo khu vực")


class ResolveParcelRequest(BaseModel):
    zone: ZoneLiteral
    tracking_code: str | None = None


class BeltControlRequest(BaseModel):
    action: Literal["START", "STOP", "STATUS"] = "STATUS"
    speed_pct: int | None = Field(None, ge=0, le=100)
    direction: Literal["FWD", "REV"] | None = None


class ServoControlRequest(BaseModel):
    servo_id: int = Field(..., ge=0, le=5)
    angle: int = Field(..., ge=0, le=180)


class ParcelOut(BaseModel):
    id: int
    tracking_code: str | None
    raw_payload: str | None
    payload_format: str
    zone: str
    detect_method: str
    confidence: float
    pos_x: float | None
    pos_y: float | None
    angle_deg: float | None
    image_path: str | None
    status: str
    created_at: datetime

    model_config = {"from_attributes": True}


class SortResultOut(BaseModel):
    parcel: ParcelOut
    robot_dispatched: bool
    robot_reply: str | None = None
    robot_command_id: str | None = None
