"""Quản lý kết nối SQLAlchemy và khởi tạo bảng cơ sở dữ liệu."""

from collections.abc import Generator
from sqlalchemy import create_engine, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.db.models import Base, Parcel, ZoneTrajectory

# Kịch bản mặc định (góc an toàn quanh homeAngles={77,77,100,78,90,90} của robot_teaching_web.ino)
DEFAULT_ZONE_TRAJECTORIES: dict[str, tuple[str, str]] = {
    "BAC": (
        "Miền Bắc",
        "77,77,100,78,90,40|77,95,110,85,90,40|77,95,110,85,90,115|77,77,100,78,90,115|40,85,105,82,90,115|40,85,105,82,90,40|77,77,100,78,90,90",
    ),
    "TRUNG": (
        "Miền Trung",
        "77,77,100,78,90,40|77,95,110,85,90,40|77,95,110,85,90,115|77,77,100,78,90,115|77,85,105,82,90,115|77,85,105,82,90,40|77,77,100,78,90,90",
    ),
    "NAM": (
        "Miền Nam",
        "77,77,100,78,90,40|77,95,110,85,90,40|77,95,110,85,90,115|77,77,100,78,90,115|115,85,105,82,90,115|115,85,105,82,90,40|77,77,100,78,90,90",
    ),
    "ERROR": (
        "Hàng lỗi / Kiểm tra lại",
        "77,77,100,78,90,40|77,95,110,85,90,40|77,95,110,85,90,115|77,77,100,78,90,115|145,85,105,82,90,115|145,85,105,82,90,40|77,77,100,78,90,90",
    ),
}


def is_untaught_trajectory(steps_payload: str) -> bool:
    """Đúng nếu chuỗi góc vẫn là kịch bản mặc định, chưa được dạy trên mô hình thật."""
    return any(steps_payload.strip() == steps for _, steps in DEFAULT_ZONE_TRAJECTORIES.values())


def build_engine(database_url: str | None = None):
    url = database_url or settings.database_url
    connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
    return create_engine(url, connect_args=connect_args, future=True)


engine = build_engine()
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)


def init_db(target_engine=None) -> None:
    """Tạo bảng và seed kịch bản mặc định cho 4 khu vực nếu chưa tồn tại."""
    eng = target_engine or engine
    settings.snapshots_dir.mkdir(parents=True, exist_ok=True)
    Base.metadata.create_all(bind=eng)

    with Session(eng) as db:
        db.execute(update(Parcel).where(Parcel.status == "PENDING_SORT").values(status="MANUAL_REVIEW"))
        for zone, (label, steps_payload) in DEFAULT_ZONE_TRAJECTORIES.items():
            if db.get(ZoneTrajectory, zone) is None:
                db.add(ZoneTrajectory(zone=zone, label=label, steps_payload=steps_payload))
        db.commit()


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
