"""Module giải mã Barcode / QR Code và chuẩn hóa dữ liệu bưu kiện (Chuỗi đơn giản & JSON)."""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterator
from copy import deepcopy
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np

try:
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None  # type: ignore

try:
    import zxingcpp
except ImportError:  # pragma: no cover
    zxingcpp = None  # type: ignore


ZONE_ALIASES: dict[str, str] = {
    # Miền Bắc
    "BAC": "BAC",
    "MIENBAC": "BAC",
    "MB": "BAC",
    "HN": "BAC",
    "HANOI": "BAC",
    "HAIPHONG": "BAC",
    "NORTH": "BAC",
    "ZONEA": "BAC",
    "A": "BAC",
    # Miền Trung
    "TRUNG": "TRUNG",
    "MIENTRUNG": "TRUNG",
    "MT": "TRUNG",
    "DN": "TRUNG",
    "DANANG": "TRUNG",
    "HUE": "TRUNG",
    "CENTRAL": "TRUNG",
    "ZONEB": "TRUNG",
    "B": "TRUNG",
    # Miền Nam
    "NAM": "NAM",
    "MIENNAM": "NAM",
    "MN": "NAM",
    "HCM": "NAM",
    "TPHCM": "NAM",
    "SG": "NAM",
    "SAIGON": "NAM",
    "CANTHO": "NAM",
    "SOUTH": "NAM",
    "ZONEC": "NAM",
    "C": "NAM",
}

QR_FORMATS = {"QRCODE", "QR_CODE", "MICROQRCODE", "RMQRCODE"}


@dataclass
class DecodedParcel:
    raw_payload: str | None
    payload_format: str  # STRING | JSON | NONE
    tracking_code: str | None
    zone: str  # BAC | TRUNG | NAM | ERROR
    detect_method: str  # QR | BARCODE | UNREADABLE
    confidence: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)
    bbox: list[tuple[int, int]] | None = None
    symbology: str | None = None

    def shipment_details(self) -> dict[str, str | int]:
        sender = self.metadata.get("sender")
        recipient = self.metadata.get("recipient")
        sender = sender if isinstance(sender, dict) else {}
        recipient = recipient if isinstance(recipient, dict) else {}
        fields = {
            "sender_name": sender.get("name"),
            "shop": sender.get("shop"),
            "recipient_name": recipient.get("name"),
            "address": recipient.get("address"),
            "province": recipient.get("province"),
        }
        details: dict[str, str | int] = {
            key: value.strip() for key, value in fields.items() if isinstance(value, str) and value.strip()
        }
        weight = self.metadata.get("weight_g")
        if type(weight) is int and weight > 0:
            details["weight_g"] = weight
        return details


def _normalize_token(text: str) -> str:
    """Bỏ dấu tiếng Việt, giữ chữ & số, viết hoa để đối chiếu từ khóa khu vực."""
    normalized = unicodedata.normalize("NFD", text.strip())
    no_accent = "".join(ch for ch in normalized if unicodedata.category(ch) != "Mn")
    no_accent = no_accent.replace("đ", "d").replace("Đ", "D")
    return re.sub(r"[^A-Z0-9]", "", no_accent.upper())


def resolve_zone(value: str | None) -> str:
    """Ánh xạ chuỗi khu vực/tỉnh thành về chuẩn BAC | TRUNG | NAM | ERROR."""
    if not value:
        return "ERROR"

    # Thử khớp trực tiếp sau khi chuẩn hóa
    compact = _normalize_token(value)
    if compact in ZONE_ALIASES:
        return ZONE_ALIASES[compact]

    # Thử tách theo dấu phân cách (-, _, :, /, khoảng trắng)
    tokens = re.split(r"[\s\-_:/|,]+", value.strip())
    for token in tokens:
        key = _normalize_token(token)
        if key in ZONE_ALIASES:
            return ZONE_ALIASES[key]

    return "ERROR"


@lru_cache(maxsize=1)
def _shipment_catalog() -> dict[str, dict[str, Any]]:
    path = Path(__file__).with_name("sample_shipments.json")
    records = json.loads(path.read_text(encoding="utf-8"))
    return {record["id"]: record for record in records}


def _parse_record(raw: str, method: str, data: dict[str, Any], payload_format: str) -> DecodedParcel:
    tracking = data.get("id") or data.get("tracking_code") or data.get("code") or data.get("order_id")
    recipient = data.get("recipient")
    if isinstance(recipient, dict) and "province" in recipient:
        province = recipient["province"]
        zone = ZONE_ALIASES.get(_normalize_token(province), "ERROR") if isinstance(province, str) else "ERROR"
    else:
        zone_value = (
            data.get("zone") or data.get("region") or data.get("area")
            or data.get("khu_vuc") or data.get("destination")
        )
        zone = resolve_zone(str(zone_value) if zone_value is not None else None)
        if zone == "ERROR" and tracking:
            zone = resolve_zone(str(tracking))

    return DecodedParcel(
        raw_payload=raw,
        payload_format=payload_format,
        tracking_code=str(tracking) if tracking is not None else None,
        zone=zone,
        detect_method=method,
        confidence=1.0 if zone != "ERROR" else 0.5,
        metadata=data,
    )


def parse_parcel_payload(raw_text: str | None, code_type: str = "QR") -> DecodedParcel:
    """Phân tích nội dung giải mã từ Barcode/QR (hỗ trợ cả dạng JSON và chuỗi đơn giản)."""
    if not raw_text or not raw_text.strip():
        return DecodedParcel(
            raw_payload=None,
            payload_format="NONE",
            tracking_code=None,
            zone="ERROR",
            detect_method="UNREADABLE",
            confidence=0.0,
        )

    cleaned = raw_text.strip()
    normalized_type = re.sub(r"[^A-Z]", "", code_type.upper())
    method = "QR" if (normalized_type in QR_FORMATS or "QR" in normalized_type) else "BARCODE"

    # 1. Thử parse dạng JSON chi tiết: {"id": "PK001", "zone": "NAM", ...}
    if cleaned.startswith("{") and cleaned.endswith("}"):
        try:
            data = json.loads(cleaned)
            if isinstance(data, dict):
                return _parse_record(cleaned, method, data, "JSON")
        except json.JSONDecodeError:
            pass

    # 2. Mã vận đơn tra cùng dữ liệu với QR trên tem.
    listed = _shipment_catalog().get(cleaned)
    if listed is not None:
        return _parse_record(cleaned, method, deepcopy(listed), "STRING")

    # 3. Dạng chuỗi đơn giản: BAC-001, HN-202601, HCM-108, TRUNG_042...
    zone = resolve_zone(cleaned)
    return DecodedParcel(
        raw_payload=cleaned,
        payload_format="STRING",
        tracking_code=cleaned[:64],
        zone=zone,
        detect_method=method,
        confidence=1.0 if zone != "ERROR" else 0.5,
    )


def _preprocess_variants(image_bgr: np.ndarray) -> list[np.ndarray]:
    """Tạo các biến thể ảnh (gốc, xám, tăng tương phản CLAHE) để tăng tỷ lệ đọc mã."""
    variants = [image_bgr]
    if cv2 is None:
        return variants

    gray = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY) if image_bgr.ndim == 3 else image_bgr
    variants.append(gray)

    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    variants.append(clahe.apply(gray))
    return variants


def _iter_decoded_codes(image_bgr: np.ndarray, *, multiple: bool = False) -> Iterator[DecodedParcel]:
    if image_bgr is None or image_bgr.size == 0:
        return

    # Ưu tiên 1: zxing-cpp (đọc tốt cả 1D Barcode lẫn QR Code)
    variants = _preprocess_variants(image_bgr)
    if zxingcpp is not None:
        found = False
        for variant in variants:
            results = [res for res in zxingcpp.read_barcodes(variant) if res.valid and res.text]
            for res in results:
                format_name = str(res.format).split(".")[-1]
                parsed = parse_parcel_payload(res.text, code_type=format_name)
                parsed.symbology = format_name
                pos = res.position
                parsed.bbox = [
                    (int(pos.top_left.x), int(pos.top_left.y)),
                    (int(pos.top_right.x), int(pos.top_right.y)),
                    (int(pos.bottom_right.x), int(pos.bottom_right.y)),
                    (int(pos.bottom_left.x), int(pos.bottom_left.y)),
                ]
                yield parsed
            if results:
                found = True
                if not multiple:
                    return
        if found:
            return

    # Ưu tiên 2: OpenCV QRCodeDetector dự phòng
    if cv2 is not None:
        detector = cv2.QRCodeDetector()
        if multiple:
            found = False
            for variant in variants:
                ok, texts, points, _ = detector.detectAndDecodeMulti(variant)
                if not ok or points is None:
                    continue
                for text, corners in zip(texts, points):
                    if text:
                        found = True
                        yield _parse_opencv_qr(text, corners)
            if found:
                return
        for variant in variants:
            text, points, _ = detector.detectAndDecode(variant)
            if text:
                corners = points[0] if points is not None and len(points) else None
                yield _parse_opencv_qr(text, corners)
                return


def _parse_opencv_qr(text: str, corners: np.ndarray | None) -> DecodedParcel:
    parsed = parse_parcel_payload(text, code_type="QR")
    parsed.symbology = "QR Code"
    if corners is not None:
        parsed.bbox = [(int(x), int(y)) for x, y in corners]
    return parsed


def _same_code_location(first: DecodedParcel, second: DecodedParcel) -> bool:
    if first.detect_method != second.detect_method:
        return False
    if not first.bbox or not second.bbox:
        return first.raw_payload == second.raw_payload

    first_x, first_y = zip(*first.bbox)
    second_x, second_y = zip(*second.bbox)
    width = max(0, min(max(first_x), max(second_x)) - max(min(first_x), min(second_x)) + 1)
    height = max(0, min(max(first_y), max(second_y)) - max(min(first_y), min(second_y)) + 1)
    first_area = (max(first_x) - min(first_x) + 1) * (max(first_y) - min(first_y) + 1)
    second_area = (max(second_x) - min(second_x) + 1) * (max(second_y) - min(second_y) + 1)
    return width * height >= 0.6 * min(first_area, second_area)


def decode_image_codes(image_bgr: np.ndarray) -> list[DecodedParcel]:
    """Gộp các mã từ các biến thể ảnh và giữ riêng từng vị trí đọc được."""
    codes: list[DecodedParcel] = []
    for code in _iter_decoded_codes(image_bgr, multiple=True):
        if not any(_same_code_location(code, previous) for previous in codes):
            codes.append(code)
    return codes


def decode_image(image_bgr: np.ndarray) -> DecodedParcel:
    """Trả về mã đọc được đầu tiên từ ảnh OpenCV (numpy BGR array)."""
    return next(_iter_decoded_codes(image_bgr), None) or parse_parcel_payload(None)


def decode_image_bytes(raw_bytes: bytes) -> tuple[DecodedParcel, np.ndarray | None]:
    """Đọc bytes ảnh (JPG/PNG) và giải mã Barcode/QR."""
    if cv2 is None:
        raise RuntimeError("OpenCV (cv2) chưa được cài đặt trong môi trường Python.")
    arr = np.frombuffer(raw_bytes, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        return parse_parcel_payload(None), None
    return decode_image(img), img
