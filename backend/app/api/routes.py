"""REST API endpoints cho Giai đoạn 1: Giải mã Barcode/QR, Điều khiển ESP32 và Lưu DB."""

from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from starlette.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from app.ai.decoder import DecodedParcel, decode_image_bytes, parse_parcel_payload
from app.api.schemas import (
    BeltControlRequest,
    DecodeTextRequest,
    ParcelOut,
    ResolveParcelRequest,
    ServoControlRequest,
    SortResultOut,
)
from app.core.config import settings
from app.db import crud
from app.db.database import get_db, is_untaught_trajectory
from app.hardware.esp32_serial import ESP32SerialClient

router = APIRouter(prefix="/api", tags=["Core Logistics"])

# Singleton client ESP32 (kết nối tự động trong lifespan của FastAPI)
esp32_client = ESP32SerialClient(
    port=settings.serial_port,
    baudrate=settings.serial_baudrate,
    timeout=settings.serial_timeout,
    mock_mode=settings.esp32_mock_mode,
)


def _save_and_dispatch(
    db: Session,
    decoded: DecodedParcel,
    *,
    dispatch_robot: bool,
    image_path: str | None = None,
) -> SortResultOut:
    status = "PENDING_SORT" if dispatch_robot else None
    parcel = crud.create_parcel(
        db,
        tracking_code=decoded.tracking_code,
        raw_payload=decoded.raw_payload,
        payload_format=decoded.payload_format,
        zone=decoded.zone,
        detect_method=decoded.detect_method,
        confidence=decoded.confidence,
        image_path=image_path,
        status=status,
    )

    robot_reply: str | None = None
    command_id = None
    if dispatch_robot:
        traj = crud.get_zone_trajectory(db, decoded.zone)
        if traj is None:
            robot_reply = "ERROR:NO_TRAJECTORY"
            crud.finish_dispatch(db, parcel.id, sorted_ok=False)
        elif not esp32_client.state.mock_mode and is_untaught_trajectory(traj.steps_payload):
            robot_reply = (f"ERROR:TRAJECTORY_NOT_TAUGHT: Khay {decoded.zone} vẫn dùng chuỗi góc mặc định. "
                           "Dạy và lưu chuỗi góc trên mô hình thật trước khi cho tay chạy.")
            crud.finish_dispatch(db, parcel.id, sorted_ok=False)
        else:
            bind = db.get_bind()
            parcel_id = parcel.id
            steps = traj.steps_payload
            db.commit()

            def on_result(reply: str) -> None:
                with Session(bind) as result_db:
                    crud.finish_dispatch(result_db, parcel_id, sorted_ok=reply == "DONE" and decoded.zone != "ERROR")

            command_id, robot_reply = esp32_client.start_tracked_run(steps, on_result)
            if command_id is None:
                crud.finish_dispatch(db, parcel_id, sorted_ok=False)
        db.refresh(parcel)

    return SortResultOut(
        parcel=ParcelOut.model_validate(parcel),
        robot_dispatched=command_id is not None,
        robot_reply=robot_reply,
        robot_command_id=command_id,
    )


@router.get("/health")
def health_check():
    return {
        "status": "ok",
        "app": settings.app_name,
        "valid_zones": list(settings.valid_zones),
        "esp32": esp32_client.status_dict(),
    }


# ==================== PARCELS & DECODING ====================


@router.post("/parcels/decode-text", response_model=SortResultOut)
def decode_text_and_sort(req: DecodeTextRequest, db: Session = Depends(get_db)):
    """Test giải mã chuỗi/JSON, phân loại khu vực, điều khiển ESP32 và lưu DB."""
    decoded = parse_parcel_payload(req.raw_text, code_type=req.code_type)
    return _save_and_dispatch(db, decoded, dispatch_robot=req.dispatch_robot)


@router.post("/parcels/decode-image", response_model=SortResultOut)
async def decode_image_and_sort(
    file: UploadFile = File(...),
    dispatch_robot: bool = Query(True),
    db: Session = Depends(get_db),
):
    """Upload ảnh chụp bưu kiện → giải mã Barcode/QR → lưu snapshot + DB → gắp thả."""
    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="File ảnh rỗng.")

    try:
        decoded, _ = await run_in_threadpool(decode_image_bytes, raw_bytes)
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    settings.snapshots_dir.mkdir(parents=True, exist_ok=True)
    ext = Path(file.filename or "snapshot.jpg").suffix.lower() or ".jpg"
    filename = f"{uuid.uuid4().hex[:12]}{ext}"
    snap_path = settings.snapshots_dir / filename
    snap_path.write_bytes(raw_bytes)

    return await run_in_threadpool(
        _save_and_dispatch,
        db,
        decoded,
        dispatch_robot=dispatch_robot,
        image_path=f"snapshots/{filename}",
    )


@router.get("/parcels", response_model=list[ParcelOut])
def get_parcels(
    zone: str | None = Query(None),
    status: str | None = Query(None),
    search: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    return crud.list_parcels(db, zone=zone, status=status, search=search, limit=limit, offset=offset)


@router.get("/parcels/{parcel_id}", response_model=ParcelOut)
def get_parcel_detail(parcel_id: int, db: Session = Depends(get_db)):
    parcel = crud.get_parcel(db, parcel_id)
    if parcel is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy bưu kiện.")
    return parcel


@router.patch("/parcels/{parcel_id}/resolve", response_model=ParcelOut)
def resolve_error_parcel(
    parcel_id: int,
    req: ResolveParcelRequest,
    db: Session = Depends(get_db),
):
    """Nhân viên xác nhận/phân loại thủ công cho bưu kiện lỗi từ Web hoặc Mobile App."""
    parcel = crud.get_parcel(db, parcel_id)
    if parcel is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy bưu kiện.")
    return crud.resolve_parcel(db, parcel, zone=req.zone, tracking_code=req.tracking_code)


@router.get("/stats/summary")
def stats_summary(db: Session = Depends(get_db)):
    return crud.get_stats_summary(db)


# ==================== HARDWARE (ESP32-S3) ====================


@router.get("/hardware/status")
def hardware_status():
    return esp32_client.status_dict()


@router.get("/hardware/logs")
def hardware_logs(limit: int = Query(30, ge=1, le=100)):
    return {"logs": esp32_client.get_logs(limit=limit)}


@router.post("/hardware/belt")
def control_belt(req: BeltControlRequest):
    try:
        reply = esp32_client.set_belt(req.action, speed_pct=req.speed_pct, direction=req.direction)
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc
    return {"reply": reply, "status": esp32_client.status_dict()}


@router.post("/hardware/robot/home")
def robot_home():
    try:
        reply = esp32_client.home()
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc
    return {"reply": reply, "status": esp32_client.status_dict()}


@router.post("/hardware/robot/servo")
def robot_servo(req: ServoControlRequest):
    try:
        reply = esp32_client.set_servo(req.servo_id, req.angle)
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc
    return {"reply": reply, "status": esp32_client.status_dict()}


@router.post("/hardware/stop")
def emergency_stop():
    try:
        reply = esp32_client.stop()
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc
    return {"reply": reply, "status": esp32_client.status_dict()}


@router.post("/hardware/simulate-detect")
def simulate_detect():
    """Giả lập tín hiệu IR 1 khi vật vào băng chuyền."""
    if not esp32_client.state.mock_mode:
        raise HTTPException(status_code=400, detail="Chỉ dùng simulate-detect khi đang bật mock_mode.")
    esp32_client.simulate_detect()
    return {"message": "Đã phát sự kiện SENSOR:BLOCK (mock).", "status": esp32_client.status_dict()}
