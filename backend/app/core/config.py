"""Cấu hình chung cho hệ thống phân loại bưu kiện thông minh."""

from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


BASE_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    app_name: str = "Smart Logistics Parcel Sorter API"
    debug: bool = True

    # Database
    database_url: str = f"sqlite:///{BASE_DIR / 'storage' / 'logistics.db'}"
    snapshots_dir: Path = BASE_DIR / "storage" / "snapshots"

    # ESP32-S3 UART (theo firmware/reference/robot_teaching_web.ino)
    serial_port: str = "/dev/cu.usbserial-0001"
    serial_baudrate: int = 115200
    serial_timeout: float = 1.0
    esp32_mock_mode: bool = True  # Bật giả lập mặc định khi chưa cắm mạch ESP32

    # Camera & AI Models
    camera_index: int = 0
    yolo_obb_weights: Path = BASE_DIR.parent / "ai_training" / "weights" / "best.pt"
    yolo_conf_threshold: float = 0.45
    enable_ocr_fallback: bool = True

    # Danh sách khu vực hợp lệ
    valid_zones: tuple[str, ...] = ("BAC", "TRUNG", "NAM", "ERROR")

    model_config = SettingsConfigDict(env_file=".env")


settings = Settings()
