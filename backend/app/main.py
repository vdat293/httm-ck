"""Entrypoint FastAPI cho Hệ thống phân loại bưu kiện thông minh."""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import settings

app = FastAPI(title=settings.app_name, debug=settings.debug)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health_check():
    """Kiểm tra trạng thái dịch vụ Backend."""
    return {
        "status": "ok",
        "app": settings.app_name,
        "valid_zones": list(settings.valid_zones),
    }
