"""Module giải mã Barcode / QR Code và chuẩn hóa dữ liệu bưu kiện (Chuỗi đơn giản & JSON)."""

from __future__ import annotations

import json
import os
import re
import threading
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
DEFAULT_OBB_WEIGHTS = Path(__file__).resolve().parents[3] / "ai_training" / "weights" / "best.pt"
OBB_CODE_CLASSES = {2, 3}  # 2: qr_code, 3: barcode

_obb_lock = threading.Lock()
_obb_model: Any = None
_obb_loaded_path: Path | None = None
_obb_failed = False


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

    # Compact routing label. Do not join a demo recipient by tracking ID.
    compact = re.fullmatch(r"([0-9]{6}):(BAC|TRUNG|NAM)", cleaned)
    if compact:
        tracking, zone = compact.groups()
        return _parse_record(cleaned, method, {"id": tracking, "zone": zone}, "STRING")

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


def _gamma_lut(gamma: float) -> np.ndarray:
    return np.array([min(255, int(round(((i / 255.0) ** gamma) * 255.0))) for i in range(256)], dtype=np.uint8)


_GAMMA_DARK = _gamma_lut(2.2)   # Giảm chói cho tem trắng bị lóa sáng
_GAMMA_BRIGHT = _gamma_lut(0.55)  # Kéo sáng cho vùng tối / bóng đổ


def _unsharp(gray: np.ndarray, alpha: float = 1.8, sigma: float = 1.4) -> np.ndarray:
    blur = cv2.GaussianBlur(gray, (0, 0), sigma)
    return cv2.addWeighted(gray, alpha, blur, 1.0 - alpha, 0)


def _preprocess_variants(image_bgr: np.ndarray) -> list[np.ndarray]:
    """Tạo các biến thể ảnh (gốc, xám, CLAHE, làm nét) để tăng tỷ lệ đọc mã toàn khung."""
    variants = [image_bgr]
    if cv2 is None:
        return variants

    gray = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY) if image_bgr.ndim == 3 else image_bgr
    variants.append(gray)

    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    variants.append(clahe.apply(gray))
    variants.append(_unsharp(gray, alpha=1.7, sigma=1.2))
    return variants


def _preprocess_roi_variants(roi_bgr: np.ndarray, class_id: int = 2) -> list[np.ndarray]:
    """Tạo bộ biến thể tăng cường chuyên biệt trên vùng ROI đã cắt & nắn thẳng từ YOLO-OBB."""
    if cv2 is None:
        return [roi_bgr]
    gray = cv2.cvtColor(roi_bgr, cv2.COLOR_BGR2GRAY) if roi_bgr.ndim == 3 else roi_bgr
    clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8)).apply(gray)
    darkened = cv2.LUT(gray, _GAMMA_DARK)
    brightened = cv2.LUT(gray, _GAMMA_BRIGHT)
    _, otsu = cv2.threshold(cv2.GaussianBlur(gray, (3, 3), 0), 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    variants = [
        gray,
        _unsharp(gray, alpha=1.85, sigma=1.4),
        _unsharp(gray, alpha=2.3, sigma=2.8),
        _unsharp(clahe, alpha=1.85, sigma=1.6),
        _unsharp(darkened, alpha=2.2, sigma=2.4),
        cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8)).apply(brightened),
        otsu,
    ]
    if class_id == 3:
        # Làm mượt dọc theo thanh mã vạch để khử nhiễu hạt/phản quang rồi tăng nét ngang
        vert_smooth = cv2.GaussianBlur(gray, (1, 13), 0)
        variants.insert(2, _unsharp(vert_smooth, alpha=2.4, sigma=3.0))
    return variants


def _load_obb_model() -> Any | None:
    """Tải lười mô hình YOLO-OBB (nếu đã huấn luyện best.pt và có ultralytics)."""
    global _obb_model, _obb_loaded_path, _obb_failed
    if os.environ.get("DISABLE_OBB_DECODER") == "1":
        return None
    weights_env = os.environ.get("YOLO_OBB_WEIGHTS")
    weights_path = Path(weights_env) if weights_env else DEFAULT_OBB_WEIGHTS
    if not weights_path.exists():
        return None

    with _obb_lock:
        if _obb_model is not None and _obb_loaded_path == weights_path:
            return _obb_model
        if _obb_failed and _obb_loaded_path == weights_path:
            return None
        try:
            from ultralytics import YOLO  # type: ignore

            _obb_model = YOLO(str(weights_path))
            _obb_loaded_path = weights_path
            _obb_failed = False
            return _obb_model
        except Exception:
            _obb_loaded_path = weights_path
            _obb_failed = True
            return None


def _order_obb_corners(pts: np.ndarray) -> tuple[np.ndarray, float, float]:
    """Chuẩn hóa 4 góc OBB theo thứ tự [TL, TR, BR, BL] sao cho cạnh dài nằm ngang."""
    pts = np.asarray(pts, dtype=np.float32).reshape(4, 2)
    edge01 = float(np.linalg.norm(pts[1] - pts[0]))
    edge12 = float(np.linalg.norm(pts[2] - pts[1]))
    if edge12 > edge01:
        pts = np.roll(pts, -1, axis=0)
        edge01, edge12 = edge12, edge01
    # Đảm bảo chiều kim đồng hồ trong hệ tọa độ ảnh (y hướng xuống) mà vẫn giữ edge01 là cạnh dài
    v1 = pts[1] - pts[0]
    v2 = pts[3] - pts[0]
    if v1[0] * v2[1] - v1[1] * v2[0] < 0:
        pts = np.array([pts[1], pts[0], pts[3], pts[2]], dtype=np.float32)
    return pts, max(edge01, 1.0), max(edge12, 1.0)


def _expand_obb(pts: np.ndarray, pad_x: float, pad_y: float) -> np.ndarray:
    """Nới rộng OBB theo 2 trục cục bộ để giữ vùng yên tĩnh (quiet zone) cho bộ giải mã."""
    ux = pts[1] - pts[0]
    uy = pts[3] - pts[0]
    return np.array(
        [
            pts[0] - ux * pad_x - uy * pad_y,
            pts[1] + ux * pad_x - uy * pad_y,
            pts[2] + ux * pad_x + uy * pad_y,
            pts[3] - ux * pad_x + uy * pad_y,
        ],
        dtype=np.float32,
    )


def _rectify_obb_roi(
    image_bgr: np.ndarray, corners: np.ndarray, class_id: int
) -> tuple[np.ndarray, np.ndarray] | None:
    """Cắt, nắn thẳng phối cảnh và phóng to vùng OBB kèm quiet zone."""
    if cv2 is None:
        return None
    ordered, width, height = _order_obb_corners(corners)
    pad_x = 0.24 if class_id == 3 else 0.22
    pad_y = 0.28 if class_id == 3 else 0.22
    expanded = _expand_obb(ordered, pad_x=pad_x, pad_y=pad_y)

    exp_w = width * (1.0 + 2.0 * pad_x)
    exp_h = height * (1.0 + 2.0 * pad_y)
    if class_id == 2:
        side = int(np.clip(max(exp_w, exp_h) * 2.5, 280, 640))
        dst_w = dst_h = side
    else:
        scale = max(2.2, 360.0 / max(exp_w, 1.0))
        dst_w = int(np.clip(round(exp_w * scale), 320, 900))
        dst_h = int(np.clip(round(exp_h * scale), 140, 480))

    dst = np.array(
        [[0, 0], [dst_w - 1, 0], [dst_w - 1, dst_h - 1], [0, dst_h - 1]],
        dtype=np.float32,
    )
    matrix = cv2.getPerspectiveTransform(expanded, dst)
    roi = cv2.warpPerspective(
        image_bgr, matrix, (dst_w, dst_h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE
    )
    try:
        inv_matrix = np.linalg.inv(matrix)
    except np.linalg.LinAlgError:
        return None
    return roi, inv_matrix


def _project_points(points: list[tuple[int, int]], inv_matrix: np.ndarray, img_shape: tuple[int, ...]) -> list[tuple[int, int]]:
    arr = np.array(points, dtype=np.float32).reshape(-1, 1, 2)
    mapped = cv2.perspectiveTransform(arr, inv_matrix).reshape(-1, 2)
    h, w = img_shape[:2]
    return [
        (int(np.clip(round(x), 0, w - 1)), int(np.clip(round(y), 0, h - 1)))
        for x, y in mapped
    ]


def _box_iou_overlaps(first_bbox: list[tuple[int, int]], second_bbox: list[tuple[int, int]]) -> bool:
    fx, fy = zip(*first_bbox)
    sx, sy = zip(*second_bbox)
    width = max(0, min(max(fx), max(sx)) - max(min(fx), min(sx)) + 1)
    height = max(0, min(max(fy), max(sy)) - max(min(fy), min(sy)) + 1)
    first_area = (max(fx) - min(fx) + 1) * (max(fy) - min(fy) + 1)
    second_area = (max(sx) - min(sx) + 1) * (max(sy) - min(sy) + 1)
    return width * height >= 0.45 * min(first_area, second_area)


def _decode_from_variants(variants: list[np.ndarray], *, multiple: bool) -> list[DecodedParcel]:
    found: list[DecodedParcel] = []
    if zxingcpp is not None:
        for variant in variants:
            results = [
                res
                for res in zxingcpp.read_barcodes(variant, try_rotate=True, try_downscale=True, try_invert=True)
                if res.valid and res.text
            ]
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
                if not any(_same_code_location(parsed, prev) for prev in found):
                    found.append(parsed)
            if found and not multiple:
                return found

    if found:
        return found

    if cv2 is not None:
        detector = cv2.QRCodeDetector()
        if multiple:
            for variant in variants:
                ok, texts, points, _ = detector.detectAndDecodeMulti(variant)
                if not ok or points is None:
                    continue
                for text, corners in zip(texts, points):
                    if text:
                        parsed = _parse_opencv_qr(text, corners)
                        if not any(_same_code_location(parsed, prev) for prev in found):
                            found.append(parsed)
            if found:
                return found
        for variant in variants:
            text, points, _ = detector.detectAndDecode(variant)
            if text:
                corners = points[0] if points is not None and len(points) else None
                found.append(_parse_opencv_qr(text, corners))
                return found
    return found


def _iter_obb_decoded_codes(
    image_bgr: np.ndarray, existing: list[DecodedParcel], *, multiple: bool
) -> Iterator[DecodedParcel]:
    if cv2 is None:
        return
    model = _load_obb_model()
    if model is None:
        return

    with _obb_lock:
        try:
            predictions = model.predict(image_bgr, conf=0.40, imgsz=640, verbose=False)
        except Exception:
            return

    if not predictions or predictions[0].obb is None or len(predictions[0].obb) == 0:
        return

    obb = predictions[0].obb
    polys = obb.xyxyxyxy.cpu().numpy()
    classes = obb.cls.cpu().numpy().astype(int)
    confs = obb.conf.cpu().numpy()
    order = np.argsort(-confs)

    for idx in order:
        class_id = int(classes[idx])
        if class_id not in OBB_CODE_CLASSES:
            continue
        poly = polys[idx]
        poly_bbox = [(int(round(x)), int(round(y))) for x, y in poly]
        # Bỏ qua vùng mã đã được đọc thành công ở bước quét toàn khung.
        if any(prev.bbox and _box_iou_overlaps(poly_bbox, prev.bbox) for prev in existing):
            continue

        rectified = _rectify_obb_roi(image_bgr, poly, class_id)
        if rectified is None:
            continue
        roi, inv_matrix = rectified
        roi_codes = _decode_from_variants(_preprocess_roi_variants(roi, class_id=class_id), multiple=False)
        for code in roi_codes:
            code.bbox = _project_points(code.bbox, inv_matrix, image_bgr.shape) if code.bbox else poly_bbox
            yield code
            if not multiple:
                return


def _iter_decoded_codes(image_bgr: np.ndarray, *, multiple: bool = False) -> Iterator[DecodedParcel]:
    if image_bgr is None or image_bgr.size == 0:
        return

    full_codes = _decode_from_variants(_preprocess_variants(image_bgr), multiple=multiple)
    for code in full_codes:
        yield code
        if not multiple:
            return

    # Bước 2: Dùng YOLO-OBB xác định vùng mã bị xoay/lóa/tối, nắn thẳng ROI rồi giải mã lại.
    for obb_code in _iter_obb_decoded_codes(image_bgr, full_codes, multiple=multiple):
        yield obb_code
        if not multiple:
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
