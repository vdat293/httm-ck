"""Sinh ảnh QR, barcode và nhãn YOLO-OBB cho dự án bưu kiện."""

from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np
import zxingcpp as zx

DATASET = Path(__file__).resolve().parents[1] / "dataset"
SIDE = 640
SEED = 20261203
MODULE_SCALE = 4
SHEET_CELL = (560, 300)
# Mỗi phần tử là (tên định dạng, ZXing format, mã lớp, số phần trong mỗi nhóm 12 ảnh).
FORMATS = (
    ("qr", zx.BarcodeFormat.QRCode, 2, 6),
    ("code128", zx.BarcodeFormat.Code128, 3, 2),
    ("code39", zx.BarcodeFormat.Code39, 3, 2),
    ("ean13", zx.BarcodeFormat.EAN13, 3, 2),
)
SPLITS = {"train": 20, "val": 4, "test": 4, "decoder_fixtures": 2}
ZONES = ("BAC", "TRUNG", "NAM", "ERROR")
ALIASES = (("BAC", "HN", "MB"), ("TRUNG", "DANANG", "MT"), ("NAM", "HCM", "MN"), ("ZZ", "UNKNOWN", "INVALID"))
QR_ALIASES = ("Hà Nội", "Đà Nẵng", "Sài Gòn", "Không rõ")
BACKGROUND = (
    (125, 164, 193),  # carton
    (71, 76, 82),  # băng tải
    (157, 156, 144),  # mặt bàn
    (177, 165, 121),  # mặt bàn xanh
)
AXIS = np.linspace(-1, 1, SIDE, dtype=np.float32)
X, Y = np.meshgrid(AXIS, AXIS)


def payload_for(format_name: str, index: int, serial: int) -> tuple[str, str]:
    if format_name == "ean13":
        # ZXing thêm số kiểm tra. Dữ liệu EAN số không mã hóa vùng giao hàng.
        return f"200{(serial * 618_033_989) % 1_000_000_000:09d}", "ERROR"

    zone_index = index % len(ZONES)
    zone = ZONES[zone_index]
    alias = ALIASES[zone_index][(index // 4) % 3]
    token = f"{(serial * 2_654_435_761) & 0xffffff:06X}"
    variant = (index // 4 + zone_index) % 4
    if format_name == "qr" and variant >= 2:
        data = {"id": f"PK-{token}", "zone": alias}
        if variant == 3:
            data = {"tracking_code": f"PK-{token}", "region": QR_ALIASES[zone_index]}
        return json.dumps(data, ensure_ascii=False, separators=(",", ":")), zone

    if format_name == "code39":
        # Tránh các cặp ký tự trùng ký hiệu mở rộng Full ASCII của Code 39.
        return f"{alias}-{token[-5:]}", zone
    templates = ("{}-{}", "PKG/{}/{}", "{}/{}-TEST", "{} {}")
    return templates[variant].format(alias, token), zone


def rectangle(left: float, top: float, right: float, bottom: float) -> np.ndarray:
    return np.array(((left, top), (right, top), (right, bottom), (left, bottom)), dtype=np.float32)


def render_scene(
    symbol: np.ndarray, class_id: int, profile: str, rng: np.random.Generator
) -> tuple[np.ndarray, np.ndarray]:
    height, width = symbol.shape
    margin = int(rng.integers(9, 33))
    # Giữ vùng trắng chuẩn của ZXing và thêm lề giấy quanh mã.
    paper = cv2.copyMakeBorder(symbol, margin, margin, margin, margin, cv2.BORDER_CONSTANT, value=255)
    rows, cols = np.where(symbol < 128)
    corners = rectangle(
        margin + cols.min() - 0.5,
        margin + rows.min() - 0.5,
        margin + cols.max() + 0.5,
        margin + rows.max() + 0.5,
    )

    paper_h, paper_w = paper.shape
    minimum = 95 if class_id == 2 else 370
    maximum = 270 if class_id == 2 else 500
    if profile == "challenging":
        minimum = 75 if class_id == 2 else 215
        maximum = 200 if class_id == 2 else 400
    factor = rng.uniform(minimum, maximum) / paper_w
    aspect = rng.uniform(0.75, 1.3) if class_id == 3 else 1.0
    points = rectangle(-paper_w / 2, -paper_h / 2, paper_w / 2, paper_h / 2)
    points *= (factor, factor * aspect)
    angle_limit = 180 if class_id == 2 or profile == "challenging" else 12
    angle = np.deg2rad(rng.uniform(-angle_limit, angle_limit))
    if angle_limit == 12:
        angle += rng.integers(0, 4) * (np.pi / 2)
    rotation = np.array(((np.cos(angle), np.sin(angle)), (-np.sin(angle), np.cos(angle))))
    points = points @ rotation
    if profile != "clean":
        jitter = 0.18 if profile == "challenging" else 0.055
        points += rng.uniform(-jitter, jitter, size=(4, 2)) * (paper_h * factor * aspect)
    points += rng.uniform(16 - points.min(axis=0), SIDE - 16 - points.max(axis=0))
    transform = cv2.getPerspectiveTransform(
        rectangle(0, 0, paper_w - 1, paper_h - 1), points.astype(np.float32)
    )
    corners = cv2.perspectiveTransform(corners[None], transform)[0]

    color = np.array(BACKGROUND[int(rng.integers(len(BACKGROUND)))], dtype=np.float32)
    illumination = (
        1 + rng.uniform(-0.19, 0.19) * X + rng.uniform(-0.19, 0.19) * Y
        + rng.uniform(-0.10, 0.08) * (X**2 + Y**2)
    )
    scene = np.clip(color * illumination[..., None], 0, 255).astype(np.uint8)
    seam = int(rng.integers(30, SIDE - 30))
    seam_color = tuple(int(channel * 0.76) for channel in color)
    cv2.line(scene, (0, seam), (SIDE, seam + int(rng.integers(-140, 140))), seam_color, 2, cv2.LINE_AA)
    shadow = np.round(points + (5, 8)).astype(np.int32)
    shadow_color = tuple(int(channel * 0.68) for channel in color)
    cv2.fillConvexPoly(scene, shadow, shadow_color, cv2.LINE_AA)

    ink = rng.uniform(8, 29)
    white = rng.uniform(201, 254)
    paper = (ink + paper.astype(np.float32) * ((white - ink) / 255)).astype(np.uint8)
    warped = cv2.warpPerspective(paper, transform, (SIDE, SIDE))
    mask = cv2.warpPerspective(np.full_like(paper, 255), transform, (SIDE, SIDE))
    # Warp cũng nhân cường độ của các pixel mép với phần phủ của giấy.
    scene = scene.astype(np.float32) * (1 - mask[..., None] / 255) + warped[..., None]

    if profile != "clean":
        sigma = rng.uniform(0.45, 1.15) if profile == "challenging" else rng.uniform(0.15, 0.65)
        scene = cv2.GaussianBlur(scene, (0, 0), sigma)
        noise = rng.normal(0, 5 if profile == "challenging" else 2.6, size=(SIDE, SIDE, 1))
        shade = 1 - rng.uniform(0.09, 0.26) * np.exp(-5 * (X - Y * 0.6 - rng.uniform(-1, 1)) ** 2)
        scene = (scene + noise) * shade[..., None]
    return np.clip(scene, 0, 255).astype(np.uint8), corners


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


def generate() -> None:
    rng = np.random.default_rng(SEED)
    rows = []
    qr_sheet = []
    barcode_sheet = []
    serial = 0
    for split, groups in SPLITS.items():
        for name, fmt, class_id, per_group in FORMATS:
            for index in range(groups * per_group):
                serial += 1
                text, zone = payload_for(name, index, serial)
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
                else:
                    profile = ("camera", "clean", "challenging", "camera")[(index + index // 4) % 4]
                    image, corners = render_scene(symbol, class_id, profile, rng)
                    image_path = Path("images") / split / f"{stem}.jpg"
                    label_path = Path("labels") / split / f"{stem}.txt"
                    coords = " ".join(f"{coord:.6f}" for coord in (corners / SIDE).ravel())
                    (DATASET / label_path).parent.mkdir(parents=True, exist_ok=True)
                    (DATASET / label_path).write_text(f"{class_id} {coords}\n", encoding="utf-8")
                    quality = int(rng.integers(64 if profile == "challenging" else 80, 97))

                save_image(DATASET / image_path, image, quality)
                rows.append(
                    {
                        "split": split,
                        "image": image_path.as_posix(),
                        "label": label_path.as_posix() if label_path else None,
                        "class_id": class_id,
                        "format": name,
                        "profile": profile,
                        "payload": barcode.text,
                        "expected_zone": zone,
                        "expected_detect_method": "QR" if class_id == 2 else "BARCODE",
                    }
                )

    save_sheet("qr-print.png", qr_sheet)
    save_sheet("barcodes-print.png", barcode_sheet)
    (DATASET / "synthetic_codes.json").write_text(
        json.dumps({"seed": SEED, "samples": rows}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Đã tạo {len(rows)} ảnh và 2 tờ mã tại {DATASET}")


if __name__ == "__main__":
    generate()
