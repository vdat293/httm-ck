"""Sinh bộ dữ liệu ảnh QR, mã vạch và nhãn YOLO-OBB ở nhiều góc xoay và điều kiện ánh sáng khắc nghiệt."""

from __future__ import annotations

import json
import math
from pathlib import Path

import cv2
import numpy as np
import zxingcpp as zx

ROOT = Path(__file__).resolve().parents[2]
DATASET = Path(__file__).resolve().parents[1] / "dataset"
SAMPLE_SHIPMENTS_PATH = ROOT / "backend" / "app" / "ai" / "sample_shipments.json"

SIDE = 640
SEED = 20261204
MODULE_SCALE = 4
SHEET_CELL = (560, 300)

# (tên định dạng, ZXing format, mã lớp OBB, số phần trong mỗi nhóm 12 ảnh).
FORMATS = (
    ("qr", zx.BarcodeFormat.QRCode, 2, 6),
    ("code128", zx.BarcodeFormat.Code128, 3, 2),
    ("code39", zx.BarcodeFormat.Code39, 3, 2),
    ("ean13", zx.BarcodeFormat.EAN13, 3, 2),
)

# 100*12 = 1200 train, 20*12 = 240 val, 20*12 = 240 test, 2*12 = 24 decoder_fixtures
SPLITS = {"train": 100, "val": 20, "test": 20, "decoder_fixtures": 2}

PROFILES = (
    "clean",
    "camera",
    "overexposed",
    "lowlight",
    "shadow",
    "glare",
    "blur",
    "extreme",
)

ZONES = ("BAC", "TRUNG", "NAM", "ERROR")
ALIASES = (("BAC", "HN", "MB"), ("TRUNG", "DANANG", "MT"), ("NAM", "HCM", "MN"), ("ZZ", "UNKNOWN", "INVALID"))
QR_ALIASES = ("Hà Nội", "Đà Nẵng", "Sài Gòn", "Không rõ")

# Màu nền phẳng (BGR)
FLAT_BACKGROUNDS = (
    (125, 164, 193),  # carton
    (71, 76, 82),     # băng tải tối
    (157, 156, 144),  # mặt bàn xám
    (177, 165, 121),  # mặt bàn xanh
    (138, 175, 208),  # gỗ sáng
)

# Màu thân trụ / vật thể trên băng chuyền (BGR)
CYLINDER_COLORS = (
    (168, 86, 118),   # nắp tím (như mẫu thật)
    (112, 126, 186),  # trụ cam hồng (như mẫu thật)
    (188, 190, 194),  # trụ trắng xám
    (162, 128, 88),   # xanh dương nhạt
    (110, 148, 178),  # carton nâu
    (95, 102, 110),   # xám đậm
)

AXIS = np.linspace(-1, 1, SIDE, dtype=np.float32)
X, Y = np.meshgrid(AXIS, AXIS)


def _load_sample_shipments() -> list[dict]:
    if not SAMPLE_SHIPMENTS_PATH.exists():
        return []
    try:
        return json.loads(SAMPLE_SHIPMENTS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return []


SAMPLE_SHIPMENTS = _load_sample_shipments()


def _zone_for_province(province: str) -> str:
    p = province.lower()
    if "hà nội" in p or "hải phòng" in p:
        return "BAC"
    if "đà nẵng" in p or "huế" in p:
        return "TRUNG"
    if "hcm" in p or "cần thơ" in p:
        return "NAM"
    return "ERROR"


def payload_for(format_name: str, index: int, serial: int) -> tuple[str, str, str]:
    """Trả về (payload, expected_zone, label_caption)."""
    # Xen kẽ 25% mẫu từ vận đơn thật (JSON dày + mã 6 chữ số như 260102/260108 trên tem thật).
    if SAMPLE_SHIPMENTS and format_name in ("qr", "code128") and (index % 4 == 0):
        rec = SAMPLE_SHIPMENTS[(serial + index) % len(SAMPLE_SHIPMENTS)]
        zone = _zone_for_province(rec["recipient"]["province"])
        caption = f"{rec['id']}  {zone}"
        if format_name == "qr":
            return json.dumps(rec, ensure_ascii=False, separators=(",", ":")), zone, caption
        return str(rec["id"]), zone, caption

    if format_name == "ean13":
        code = f"200{(serial * 618_033_989) % 1_000_000_000:09d}"
        return code, "ERROR", code

    zone_index = index % len(ZONES)
    zone = ZONES[zone_index]
    alias = ALIASES[zone_index][(index // 4) % 3]
    token = f"{(serial * 2_654_435_761) & 0xffffff:06X}"
    variant = (index // 4 + zone_index) % 4
    if format_name == "qr" and variant >= 2:
        data = {"id": f"PK-{token}", "zone": alias}
        if variant == 3:
            data = {"tracking_code": f"PK-{token}", "region": QR_ALIASES[zone_index]}
        return json.dumps(data, ensure_ascii=False, separators=(",", ":")), zone, f"PK-{token[:4]} {zone}"

    if format_name == "code39":
        text = f"{alias}-{token[-5:]}"
        return text, zone, text
    templates = ("{}-{}", "PKG/{}/{}", "{}/{}-TEST", "{} {}")
    text = templates[variant].format(alias, token)
    return text, zone, f"{alias} {token[:4]}"


def rectangle(left: float, top: float, right: float, bottom: float) -> np.ndarray:
    return np.array(((left, top), (right, top), (right, bottom), (left, bottom)), dtype=np.float32)


def _render_conveyor_background(rng: np.random.Generator) -> np.ndarray:
    """Vẽ nền băng chuyền xanh lá kèm thanh nhôm, vạch đỏ và mặt bàn gỗ như camera thực tế."""
    scene = np.empty((SIDE, SIDE, 3), dtype=np.float32)
    # Nền gỗ ở trên và dưới
    wood = np.array((155, 192, 218), dtype=np.float32) * rng.uniform(0.82, 1.12)
    grain = np.sin(Y * rng.uniform(35, 70) + rng.uniform(0, 6)) * rng.uniform(4, 11)
    scene[:] = wood + grain[..., None]

    # Dải băng chuyền xanh PVC nằm ngang (có thể hơi nghiêng nhẹ)
    belt_top = int(rng.integers(75, 145))
    belt_bot = int(rng.integers(SIDE - 145, SIDE - 75))
    tilt = int(rng.integers(-18, 19))

    # Thanh nhôm định hình trên & dưới băng chuyền
    rail_h = int(rng.integers(16, 28))
    rail_top_poly = np.array([
        [0, belt_top - rail_h], [SIDE, belt_top - rail_h + tilt],
        [SIDE, belt_top + tilt], [0, belt_top],
    ], dtype=np.int32)
    rail_bot_poly = np.array([
        [0, belt_bot], [SIDE, belt_bot + tilt],
        [SIDE, belt_bot + rail_h + tilt], [0, belt_bot + rail_h],
    ], dtype=np.int32)
    rail_color = tuple(int(c) for c in (np.array((178, 182, 185)) * rng.uniform(0.85, 1.12)))
    cv2.fillConvexPoly(scene, rail_top_poly, rail_color, cv2.LINE_AA)
    cv2.fillConvexPoly(scene, rail_bot_poly, rail_color, cv2.LINE_AA)

    # Mặt băng chuyền xanh lá (BGR)
    belt_poly = np.array([
        [0, belt_top], [SIDE, belt_top + tilt],
        [SIDE, belt_bot + tilt], [0, belt_bot],
    ], dtype=np.int32)
    belt_bgr = np.array((
        rng.uniform(52, 82),
        rng.uniform(86, 124),
        rng.uniform(42, 70),
    ), dtype=np.float32)
    belt_mask = np.zeros((SIDE, SIDE), dtype=np.uint8)
    cv2.fillConvexPoly(belt_mask, belt_poly, 255, cv2.LINE_AA)

    # Phản quang mờ dọc băng chuyền + vân hạt mịn PVC
    glare_x = rng.uniform(-0.8, 0.9)
    glare_y = rng.uniform(-0.5, 0.5)
    sheen = rng.uniform(18, 52) * np.exp(-((X - glare_x) ** 2 / rng.uniform(0.15, 0.5) + (Y - glare_y) ** 2 / rng.uniform(0.12, 0.35)))
    belt_tex = belt_bgr + sheen[..., None] + rng.normal(0, 2.2, size=(SIDE, SIDE, 1))
    alpha = belt_mask[..., None].astype(np.float32) / 255.0
    scene = scene * (1.0 - alpha) + belt_tex * alpha

    # Dấu băng keo đỏ trên thanh nhôm (giống mốc căn băng tải)
    if rng.random() < 0.7:
        mx = int(rng.integers(140, SIDE - 140))
        mw = int(rng.integers(12, 22))
        my_bot = int(belt_bot + tilt * (mx / SIDE))
        cv2.rectangle(scene, (mx, my_bot - 2), (mx + mw, my_bot + rail_h + 2), (48, 54, 152), -1)

    # Đường nối băng tải hoặc bóng mờ của dây cáp ở rìa trên
    if rng.random() < 0.65:
        y_line = int(rng.integers(belt_top + 10, belt_bot - 10))
        cv2.line(scene, (0, y_line), (SIDE, y_line + tilt), tuple(float(c * 0.84) for c in belt_bgr), 1, cv2.LINE_AA)
    if rng.random() < 0.45:
        wire_y = int(rng.integers(12, max(20, belt_top - 15)))
        pts = np.array([[0, wire_y], [SIDE // 2, wire_y + int(rng.integers(-25, 25))], [SIDE, wire_y + int(rng.integers(-20, 20))]], dtype=np.int32)
        cv2.polylines(scene, [pts], False, (36, 38, 42), int(rng.integers(4, 9)), cv2.LINE_AA)

    return scene


def _render_flat_background(rng: np.random.Generator) -> np.ndarray:
    color = np.array(FLAT_BACKGROUNDS[int(rng.integers(len(FLAT_BACKGROUNDS)))], dtype=np.float32)
    illumination = (
        1.0
        + rng.uniform(-0.22, 0.22) * X
        + rng.uniform(-0.22, 0.22) * Y
        + rng.uniform(-0.12, 0.08) * (X**2 + Y**2)
    )
    scene = np.clip(color * illumination[..., None], 0, 255)
    seam = int(rng.integers(30, SIDE - 30))
    seam_color = tuple(float(channel * 0.76) for channel in color)
    cv2.line(scene, (0, seam), (SIDE, seam + int(rng.integers(-140, 140))), seam_color, 2, cv2.LINE_AA)
    return scene


def _make_sticker(symbol: np.ndarray, class_id: int, caption: str, rng: np.random.Generator) -> tuple[np.ndarray, np.ndarray]:
    """Tạo tem giấy trắng bao quanh mã (có thể kèm chữ mã vận đơn như tem thật)."""
    h, w = symbol.shape
    margin_x = int(rng.integers(12, 38))
    margin_top = int(rng.integers(12, 34))
    add_caption = rng.random() < 0.55
    margin_bot = int(rng.integers(28, 54)) if add_caption else int(rng.integers(12, 34))

    paper = cv2.copyMakeBorder(
        symbol, margin_top, margin_bot, margin_x, margin_x, cv2.BORDER_CONSTANT, value=255
    )
    rows, cols = np.where(symbol < 128)
    corners = rectangle(
        margin_x + cols.min() - 0.5,
        margin_top + rows.min() - 0.5,
        margin_x + cols.max() + 0.5,
        margin_top + rows.max() + 0.5,
    )

    if add_caption and caption:
        font_scale = max(0.32, min(0.65, w / 260.0))
        text_size, _ = cv2.getTextSize(caption, cv2.FONT_HERSHEY_SIMPLEX, font_scale, 1)
        tx = max(4, (paper.shape[1] - text_size[0]) // 2)
        ty = min(paper.shape[0] - 6, margin_top + h + int(margin_bot * 0.68))
        ink_val = int(rng.integers(45, 115))
        cv2.putText(paper, caption, (tx, ty), cv2.FONT_HERSHEY_SIMPLEX, font_scale, ink_val, 1, cv2.LINE_AA)

    return paper, corners


def _place_code_on_scene(
    scene: np.ndarray,
    symbol: np.ndarray,
    class_id: int,
    caption: str,
    profile: str,
    rng: np.random.Generator,
    occupied_boxes: list[tuple[float, float, float, float]],
    on_conveyor: bool,
) -> tuple[np.ndarray, np.ndarray] | None:
    paper, code_corners = _make_sticker(symbol, class_id, caption, rng)
    paper_h, paper_w = paper.shape

    # Dải kích thước bao phủ cả tem nhỏ trên nắp trụ (65–130 px) lẫn tem lớn (180–340 px).
    if class_id == 2:  # QR
        min_w, max_w = (68, 175) if on_conveyor else (80, 250)
        if profile in ("extreme", "blur", "lowlight"):
            min_w, max_w = 60, 165
    else:  # Barcode 1D
        min_w, max_w = (88, 220) if on_conveyor else (120, 360)
        if profile in ("extreme", "blur", "lowlight"):
            min_w, max_w = 78, 210

    if len(occupied_boxes) > 0:
        max_w = min(max_w, 185)

    for _attempt in range(28):
        target_w = rng.uniform(min_w, max_w)
        factor = target_w / paper_w
        aspect = rng.uniform(0.75, 1.35) if class_id == 3 else rng.uniform(0.92, 1.08)

        pts = rectangle(-paper_w / 2, -paper_h / 2, paper_w / 2, paper_h / 2)
        pts *= (factor, factor * aspect)

        # Xoay tự do toàn bộ 360 độ cho cả QR lẫn barcode!
        angle = np.deg2rad(rng.uniform(-180.0, 180.0))
        rotation = np.array(((math.cos(angle), math.sin(angle)), (-math.sin(angle), math.cos(angle))), dtype=np.float32)
        pts = pts @ rotation

        # Biến dạng phối cảnh 3D (nhìn xiên xuống mặt nắp / hộp)
        if profile != "clean":
            jitter = 0.16 if profile in ("extreme", "blur", "glare") else 0.08
            pts += rng.uniform(-jitter, jitter, size=(4, 2)).astype(np.float32) * (max(paper_h, paper_w) * factor * 0.65)

        min_xy = pts.min(axis=0)
        max_xy = pts.max(axis=0)
        pad_x = 24.0
        y_lo = 95.0 if on_conveyor else 24.0
        y_hi = SIDE - 95.0 if on_conveyor else SIDE - 24.0
        lo_x, hi_x = pad_x - min_xy[0], SIDE - pad_x - max_xy[0]
        lo_y, hi_y = y_lo - min_xy[1], y_hi - max_xy[1]
        if lo_x >= hi_x or lo_y >= hi_y:
            continue

        offset = np.array([rng.uniform(lo_x, hi_x), rng.uniform(lo_y, hi_y)], dtype=np.float32)
        placed = pts + offset
        bx0, by0 = float(placed[:, 0].min()), float(placed[:, 1].min())
        bx1, by1 = float(placed[:, 0].max()), float(placed[:, 1].max())

        # Tránh chồng lấn các mã khác trong cùng khung hình
        margin_sep = 16.0
        overlap = any(
            not (bx1 + margin_sep < ox0 or bx0 - margin_sep > ox1 or by1 + margin_sep < oy0 or by0 - margin_sep > oy1)
            for ox0, oy0, ox1, oy1 in occupied_boxes
        )
        if overlap:
            continue

        occupied_boxes.append((bx0, by0, bx1, by1))
        transform = cv2.getPerspectiveTransform(
            rectangle(0, 0, paper_w - 1, paper_h - 1), placed.astype(np.float32)
        )
        warped_corners = cv2.perspectiveTransform(code_corners[None], transform)[0]
        # Đảm bảo cả 4 góc mã nằm gọn trong ảnh
        if np.any(warped_corners < 2) or np.any(warped_corners > SIDE - 3):
            continue

        cx, cy = float(placed[:, 0].mean()), float(placed[:, 1].mean())
        radius = int(max(bx1 - bx0, by1 - by0) * rng.uniform(0.48, 0.62))

        # Vẽ thân trụ / vật thể 3D dưới tem nếu trên băng chuyền hoặc xác suất 55%
        draw_cylinder = on_conveyor and (rng.random() < 0.75)
        if draw_cylinder:
            cyl_bgr = np.array(CYLINDER_COLORS[int(rng.integers(len(CYLINDER_COLORS)))], dtype=np.float32)
            body_dy = int(rng.integers(22, 48))
            body_dx = int(rng.integers(-12, 13))
            # Bóng đổ xuống băng tải
            shadow_c = (int(cx + body_dx - 10), int(cy + body_dy + 12))
            shadow_layer = np.zeros((SIDE, SIDE), dtype=np.uint8)
            cv2.ellipse(shadow_layer, shadow_c, (int(radius * 1.05), int(radius * 0.92)), 0, 0, 360, 255, -1, cv2.LINE_AA)
            shadow_layer = cv2.GaussianBlur(shadow_layer, (0, 0), 9)
            s_alpha = (shadow_layer[..., None].astype(np.float32) / 255.0) * rng.uniform(0.28, 0.45)
            scene = scene * (1.0 - s_alpha)

            # Thân trụ (vẽ nhiều lát elip tạo cảm giác nổi 3D)
            for step in range(body_dy, 0, -2):
                frac = step / max(1, body_dy)
                shade = 0.72 + 0.25 * (1.0 - frac)
                c_col = tuple(float(c * shade) for c in cyl_bgr)
                cv2.ellipse(
                    scene,
                    (int(cx + body_dx * frac), int(cy + step)),
                    (radius, int(radius * rng.uniform(0.84, 0.96))),
                    0, 0, 360, c_col, -1, cv2.LINE_AA,
                )
            # Nắp trên của trụ
            top_col = tuple(float(min(255, c * 1.08)) for c in cyl_bgr)
            cv2.ellipse(scene, (int(cx), int(cy)), (radius, int(radius * 0.92)), 0, 0, 360, top_col, -1, cv2.LINE_AA)
        else:
            # Bóng đổ mỏng của nhãn giấy / hộp
            shadow = np.round(placed + (rng.uniform(4, 9), rng.uniform(5, 11))).astype(np.int32)
            shadow_mask = np.zeros((SIDE, SIDE), dtype=np.uint8)
            cv2.fillConvexPoly(shadow_mask, shadow, 255, cv2.LINE_AA)
            shadow_mask = cv2.GaussianBlur(shadow_mask, (0, 0), 4)
            s_alpha = (shadow_mask[..., None].astype(np.float32) / 255.0) * 0.30
            scene = scene * (1.0 - s_alpha)

        # Độ đậm mực & độ sáng giấy (các profile xấu có mực nhạt hoặc giấy chói)
        if profile in ("overexposed", "glare"):
            ink = rng.uniform(22, 68)
            white = rng.uniform(238, 255)
        elif profile == "lowlight":
            ink = rng.uniform(12, 42)
            white = rng.uniform(165, 225)
        elif profile == "extreme":
            ink = rng.uniform(25, 85)
            white = rng.uniform(185, 255)
        else:
            ink = rng.uniform(8, 34)
            white = rng.uniform(205, 254)

        paper_toned = (ink + paper.astype(np.float32) * ((white - ink) / 255.0)).astype(np.uint8)
        warped = cv2.warpPerspective(paper_toned, transform, (SIDE, SIDE), flags=cv2.INTER_LINEAR)
        mask = cv2.warpPerspective(np.full_like(paper_toned, 255), transform, (SIDE, SIDE), flags=cv2.INTER_LINEAR)
        alpha = mask[..., None].astype(np.float32) / 255.0
        # Tem giấy hơi ngả màu ánh sáng môi trường
        tint = np.array([rng.uniform(0.95, 1.04), rng.uniform(0.96, 1.03), rng.uniform(0.95, 1.04)], dtype=np.float32)
        scene = scene * (1.0 - alpha) + (warped[..., None].astype(np.float32) * tint) * alpha
        return scene, warped_corners

    return None


def _apply_motion_blur(image: np.ndarray, ksize: int, angle_deg: float) -> np.ndarray:
    kernel = np.zeros((ksize, ksize), dtype=np.float32)
    kernel[ksize // 2, :] = 1.0
    rot = cv2.getRotationMatrix2D((ksize / 2 - 0.5, ksize / 2 - 0.5), angle_deg, 1.0)
    kernel = cv2.warpAffine(kernel, rot, (ksize, ksize))
    total = kernel.sum()
    if total > 0:
        kernel /= total
    return cv2.filter2D(image, -1, kernel)


def _apply_harsh_optics(scene: np.ndarray, profile: str, rng: np.random.Generator) -> np.ndarray:
    """Mô phỏng các điều kiện ánh sáng & quang học bất lợi (chói, tối, bóng đổ, nhòe, nhiễu)."""
    out = scene.astype(np.float32)

    if profile == "clean":
        return np.clip(out, 0, 255).astype(np.uint8)

    # 1. Dịch chuyển nhiệt độ màu (đèn vàng / đèn trắng lạnh)
    wb = np.array([rng.uniform(0.88, 1.12), rng.uniform(0.94, 1.06), rng.uniform(0.88, 1.12)], dtype=np.float32)
    out *= wb

    # 2. Biến đổi theo profile ánh sáng
    if profile in ("overexposed", "glare", "extreme"):
        # Tăng phơi sáng + điểm lóa specular (cháy trắng trên nắp/tem giống đèn bàn)
        gain = rng.uniform(1.15, 1.48) if profile != "glare" else rng.uniform(1.02, 1.25)
        out = out * gain + rng.uniform(8, 30)
        for _ in range(int(rng.integers(1, 3))):
            gx, gy = rng.uniform(-0.75, 0.75), rng.uniform(-0.65, 0.65)
            rx, ry = rng.uniform(0.18, 0.55), rng.uniform(0.18, 0.55)
            intensity = rng.uniform(55, 135)
            hotspot = intensity * np.exp(-((X - gx) ** 2 / rx + (Y - gy) ** 2 / ry))
            out += hotspot[..., None]

    if profile in ("lowlight", "extreme"):
        factor = rng.uniform(0.32, 0.62) if profile == "lowlight" else rng.uniform(0.45, 0.85)
        gamma = rng.uniform(1.25, 1.85) if profile == "lowlight" else rng.uniform(0.75, 1.55)
        out = np.clip(out, 0, 255)
        out = 255.0 * np.power(out / 255.0, gamma) * factor

    if profile in ("shadow", "camera", "extreme"):
        # Dải bóng đổ chéo cắt ngang vùng mã
        ang = rng.uniform(0, math.pi)
        proj = X * math.cos(ang) + Y * math.sin(ang)
        shift = rng.uniform(-0.6, 0.6)
        sharpness = rng.uniform(3.5, 11.0)
        strength = rng.uniform(0.32, 0.60) if profile in ("shadow", "extreme") else rng.uniform(0.10, 0.25)
        shadow_ramp = 1.0 - strength / (1.0 + np.exp(-sharpness * (proj - shift)))
        out *= shadow_ramp[..., None]

    # Gradient sáng không đều + tối góc (vignette)
    vignette = 1.0 - rng.uniform(0.04, 0.24) * (X**2 + Y**2)
    out *= vignette[..., None]

    # 3. Nhòe lấy nét (defocus) và nhòe chuyển động băng chuyền (motion blur)
    if profile == "blur":
        if rng.random() < 0.55:
            out = cv2.GaussianBlur(out, (0, 0), rng.uniform(0.85, 1.9))
        else:
            k = int(rng.choice([3, 5, 7, 9]))
            out = _apply_motion_blur(out, k, rng.uniform(-25, 25))
    elif profile == "extreme":
        if rng.random() < 0.7:
            out = cv2.GaussianBlur(out, (0, 0), rng.uniform(0.55, 1.45))
        if rng.random() < 0.45:
            k = int(rng.choice([3, 5]))
            out = _apply_motion_blur(out, k, rng.uniform(-30, 30))
    else:
        sigma = rng.uniform(0.25, 0.85)
        out = cv2.GaussianBlur(out, (0, 0), sigma)

    # 4. Nhiễu cảm biến camera (cao hơn ở điều kiện thiếu sáng)
    noise_std = {
        "lowlight": rng.uniform(6.5, 14.0),
        "extreme": rng.uniform(5.0, 12.0),
        "blur": rng.uniform(2.5, 6.0),
    }.get(profile, rng.uniform(2.0, 5.5))
    out += rng.normal(0.0, noise_std, size=out.shape).astype(np.float32)

    return np.clip(out, 0, 255).astype(np.uint8)


def save_image(path: Path, image: np.ndarray, quality: int = 92) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    params = [cv2.IMWRITE_JPEG_QUALITY, quality] if path.suffix == ".jpg" else []
    if not cv2.imwrite(str(path), image, params):
        raise OSError(f"Không ghi được ảnh {path}")


def save_sheet(name: str, entries: list[tuple[np.ndarray, str]]) -> None:
    cell_w, cell_h = SHEET_CELL
    sheet = np.full((cell_h * 4, cell_w * 3), 255, dtype=np.uint8)
    for index, (symbol, label) in enumerate(entries):
        row, col = divmod(index, 3)
        left, top = col * cell_w, row * cell_h
        modules = symbol[::MODULE_SCALE, ::MODULE_SCALE]
        h, w = modules.shape
        scale = min((cell_w - 56) // w, (cell_h - 66) // h)
        mark = cv2.resize(modules, (w * scale, h * scale), interpolation=cv2.INTER_NEAREST)
        h, w = mark.shape
        x, y = left + (cell_w - w) // 2, top + (cell_h - 30 - h) // 2
        sheet[y : y + h, x : x + w] = mark
        cv2.rectangle(sheet, (left, top), (left + cell_w - 1, top + cell_h - 1), 215, 1)
        cv2.putText(sheet, label, (left + 20, top + cell_h - 17), cv2.FONT_HERSHEY_SIMPLEX, 0.6, 50, 1, cv2.LINE_AA)
    save_image(DATASET / "decoder_fixtures" / name, sheet)


def _clean_old_synthetic_files() -> None:
    for split in ("train", "val", "test"):
        for folder, ext in ((DATASET / "images" / split, "synthetic_*.jpg"), (DATASET / "labels" / split, "synthetic_*.txt")):
            if folder.exists():
                for f in folder.glob(ext):
                    f.unlink()


def generate() -> None:
    rng = np.random.default_rng(SEED)
    _clean_old_synthetic_files()

    rows = []
    qr_sheet = []
    barcode_sheet = []
    serial = 0

    for split, groups in SPLITS.items():
        for name, fmt, class_id, per_group in FORMATS:
            for index in range(groups * per_group):
                serial += 1
                text, zone, caption = payload_for(name, index, serial)
                barcode = zx.create_barcode(text, fmt)
                symbol = np.asarray(zx.write_barcode_to_image(barcode, scale=MODULE_SCALE))
                stem = f"synthetic_{split}_{name}_{index + 1:03d}"
                label_path = None

                if split == "decoder_fixtures":
                    profile = "plain"
                    image_path = Path(split) / "images" / f"{stem}.png"
                    image = cv2.copyMakeBorder(symbol, 16, 16, 16, 16, cv2.BORDER_CONSTANT, value=255)
                    sheet = qr_sheet if class_id == 2 else barcode_sheet
                    sheet.append((symbol, f"{name.upper()} {index + 1:02d}   |   {zone}"))
                    quality = 92
                    save_image(DATASET / image_path, image, quality)
                    rows.append({
                        "split": split,
                        "image": image_path.as_posix(),
                        "label": None,
                        "class_id": class_id,
                        "format": name,
                        "profile": profile,
                        "payload": barcode.text,
                        "expected_zone": zone,
                        "expected_detect_method": "QR" if class_id == 2 else "BARCODE",
                    })
                    continue

                profile = PROFILES[(index + index // 3 + serial) % len(PROFILES)]
                on_conveyor = rng.random() < 0.65
                scene = _render_conveyor_background(rng) if on_conveyor else _render_flat_background(rng)
                occupied: list[tuple[float, float, float, float]] = []
                obb_lines: list[str] = []

                placed = _place_code_on_scene(scene, symbol, class_id, caption, profile, rng, occupied, on_conveyor)
                if placed is None:
                    # Fallback an toàn nếu placement random trùng lề
                    placed = _place_code_on_scene(scene, symbol, class_id, caption, "clean", rng, [], False)
                    assert placed is not None
                scene, corners = placed
                coords = " ".join(f"{coord:.6f}" for coord in (corners / SIDE).ravel())
                obb_lines.append(f"{class_id} {coords}")

                extra_codes = []
                # 35% ảnh có thêm 1 mã phụ (thường khác loại QR + Barcode cạnh nhau như ảnh thực tế)
                if rng.random() < 0.35:
                    other_formats = [f for f in FORMATS if f[2] != class_id] if rng.random() < 0.75 else list(FORMATS)
                    o_name, o_fmt, o_cls, _ = other_formats[int(rng.integers(len(other_formats)))]
                    serial += 1
                    o_text, o_zone, o_caption = payload_for(o_name, index + 1, serial)
                    o_bc = zx.create_barcode(o_text, o_fmt)
                    o_sym = np.asarray(zx.write_barcode_to_image(o_bc, scale=MODULE_SCALE))
                    o_placed = _place_code_on_scene(scene, o_sym, o_cls, o_caption, profile, rng, occupied, on_conveyor)
                    if o_placed is not None:
                        scene, o_corners = o_placed
                        o_coords = " ".join(f"{coord:.6f}" for coord in (o_corners / SIDE).ravel())
                        obb_lines.append(f"{o_cls} {o_coords}")
                        extra_codes.append({
                            "class_id": o_cls,
                            "format": o_name,
                            "payload": o_bc.text,
                            "expected_zone": o_zone,
                        })

                image = _apply_harsh_optics(scene, profile, rng)
                image_path = Path("images") / split / f"{stem}.jpg"
                label_path = Path("labels") / split / f"{stem}.txt"
                (DATASET / label_path).parent.mkdir(parents=True, exist_ok=True)
                (DATASET / label_path).write_text("\n".join(obb_lines) + "\n", encoding="utf-8")

                if profile in ("extreme", "blur"):
                    quality = int(rng.integers(48, 78))
                elif profile == "clean":
                    quality = int(rng.integers(88, 97))
                else:
                    quality = int(rng.integers(68, 94))

                save_image(DATASET / image_path, image, quality)
                rows.append({
                    "split": split,
                    "image": image_path.as_posix(),
                    "label": label_path.as_posix(),
                    "class_id": class_id,
                    "format": name,
                    "profile": profile,
                    "conveyor_scene": on_conveyor,
                    "object_count": len(obb_lines),
                    "payload": barcode.text,
                    "expected_zone": zone,
                    "expected_detect_method": "QR" if class_id == 2 else "BARCODE",
                    "extra_codes": extra_codes,
                })

    save_sheet("qr-print.png", qr_sheet)
    save_sheet("barcodes-print.png", barcode_sheet)
    (DATASET / "synthetic_codes.json").write_text(
        json.dumps({"seed": SEED, "profiles": list(PROFILES), "samples": rows}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    total_objs = sum(r.get("object_count", 1) for r in rows if r["split"] != "decoder_fixtures")
    print(f"Đã tạo {len(rows)} ảnh ({total_objs} nhãn OBB trên train/val/test) và 2 tờ mã tại {DATASET}")


if __name__ == "__main__":
    generate()
