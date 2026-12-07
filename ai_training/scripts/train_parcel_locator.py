"""Generate a dual-USB-camera parcel localization dataset and train YOLO11n-OBB.

Trains a dedicated 2-class OBB localizer (0: parcel_ok, 1: parcel_damaged) using
real empty-belt backgrounds from BOTH USB cameras (Cam 1 + Cam 2), real parcel
cutouts, and diverse synthetic cylinders/boxes under realistic shadows, glare,
and 360-degree rotations. Saves weights to ai_training/weights/parcel_locator_obb.pt.
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import random
import shutil
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from test_server.belt_detection import BeltVision, detect_green_belt_quad

DEFAULT_OUT = ROOT / "runs" / "parcel_locator_dataset"
DEFAULT_WEIGHTS = ROOT / "ai_training" / "weights" / "parcel_locator_obb.pt"
BASE_OBB_MODEL = ROOT / "ai_training" / "weights" / "yolo11n-obb.pt"


def _load_cam1_bg(path: Path | None) -> np.ndarray:
    if path is not None and path.exists():
        img = cv2.imread(str(path))
        if img is not None:
            return img
    bg_json = ROOT / "test_server" / "belt_background.json"
    if bg_json.exists():
        data = json.loads(bg_json.read_bytes())
        raw = base64.b64decode(data["jpeg"])
        img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
        if img is not None:
            return img
    raise FileNotFoundError("Cannot find Cam 1 empty background image.")


def _extract_real_cutouts(bg1: np.ndarray, live1: np.ndarray | None) -> list[tuple[np.ndarray, np.ndarray]]:
    """Extract clean (bgr, alpha_mask) cutouts of real parcels from a live Cam 1 frame."""
    if live1 is None:
        return []
    quad = detect_green_belt_quad(bg1)
    if quad is None:
        h, w = bg1.shape[:2]
        quad = [[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]]
    bv = BeltVision(bg1, quad, allow_overhang=True)
    fg, scene_changed = bv._foreground_mask(live1)
    if scene_changed:
        return []
    contours, _ = cv2.findContours(fg, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cutouts: list[tuple[np.ndarray, np.ndarray]] = []
    for c in contours:
        if cv2.contourArea(c) < bv.min_area:
            continue
        x, y, w, h = cv2.boundingRect(c)
        pad = 4
        x1, y1 = max(0, x - pad), max(0, y - pad)
        x2, y2 = min(live1.shape[1], x + w + pad), min(live1.shape[0], y + h + pad)
        crop_bgr = live1[y1:y2, x1:x2].copy()
        crop_mask = np.zeros((y2 - y1, x2 - x1), np.uint8)
        shifted = c - np.array([[[x1, y1]]], dtype=c.dtype)
        cv2.drawContours(crop_mask, [shifted], 0, 255, cv2.FILLED)
        # Slightly feather edges for natural blending
        crop_mask = cv2.GaussianBlur(crop_mask, (3, 3), 0)
        cutouts.append((crop_bgr, crop_mask))
    return cutouts


def _draw_mini_code(img: np.ndarray, cx: int, cy: int, size: int, rng: random.Random) -> None:
    """Draw a realistic mini QR or 1D barcode sticker on a synthetic parcel."""
    half = max(8, size // 2)
    x1, y1 = max(2, cx - half), max(2, cy - half)
    x2, y2 = min(img.shape[1] - 2, cx + half), min(img.shape[0] - 2, cy + half)
    if x2 - x1 < 12 or y2 - y1 < 12:
        return
    cv2.rectangle(img, (x1, y1), (x2, y2), (242, 244, 246), cv2.FILLED)
    if rng.random() < 0.5:
        # 1D barcode bars
        bar_y1 = y1 + (y2 - y1) // 5
        bar_y2 = y2 - (y2 - y1) // 4
        x = x1 + 4
        while x < x2 - 4:
            bw = rng.choice([1, 2, 3])
            if rng.random() < 0.55:
                cv2.rectangle(img, (x, bar_y1), (min(x2 - 3, x + bw), bar_y2), (25, 25, 25), cv2.FILLED)
            x += bw + rng.choice([1, 2])
    else:
        # QR-like module grid
        step = max(2, (x2 - x1 - 8) // 9)
        for gy in range(y1 + 4, y2 - 4 - step, step):
            for gx in range(x1 + 4, x2 - 4 - step, step):
                if rng.random() < 0.52:
                    cv2.rectangle(img, (gx, gy), (gx + step - 1, gy + step - 1), (28, 28, 30), cv2.FILLED)


def _make_synthetic_cylinder(rng: random.Random, damaged: bool = False) -> tuple[np.ndarray, np.ndarray]:
    """Render a realistic 3D-perspective cylinder parcel (like the real lab samples)."""
    rx = rng.randint(48, 84)
    ry = int(rx * rng.uniform(0.70, 0.92))
    body_h = int(rx * rng.uniform(0.65, 1.25))
    pad = 16
    w = 2 * rx + 2 * pad
    h = 2 * ry + body_h + 2 * pad
    canvas = np.zeros((h, w, 3), np.uint8)
    mask = np.zeros((h, w), np.uint8)

    palette = [
        (145, 78, 82),    # purple (like real sample 1)
        (128, 132, 165),  # pink/terracotta (like real sample 2)
        (165, 110, 62),   # blue
        (65, 95, 175),    # red/orange
        (95, 145, 185),   # cardboard tan
        (45, 48, 52),     # charcoal / black
        (215, 215, 210),  # light gray / white
        (65, 155, 170),   # mustard yellow
        (135, 125, 75),   # teal
    ]
    base_col = np.array(rng.choice(palette), dtype=np.float32)
    base_col = np.clip(base_col + np.array([rng.uniform(-18, 18) for _ in range(3)]), 15, 245)

    cx = w // 2
    top_cy = pad + ry
    bot_cy = top_cy + body_h

    # Cylindrical body with horizontal shading gradient
    body_mask = np.zeros((h, w), np.uint8)
    cv2.ellipse(body_mask, (cx, bot_cy), (rx, ry), 0, 0, 360, 255, cv2.FILLED)
    cv2.rectangle(body_mask, (cx - rx, top_cy), (cx + rx, bot_cy), 255, cv2.FILLED)
    cv2.ellipse(body_mask, (cx, top_cy), (rx, ry), 0, 0, 360, 255, cv2.FILLED)

    xs = np.linspace(-1.0, 1.0, w, dtype=np.float32)[None, :]
    shade = 0.72 + 0.36 * np.cos(xs * 1.15 + rng.uniform(-0.35, 0.35))
    body_bgr = np.broadcast_to(
        np.clip(base_col[None, None, :] * shade[:, :, None], 0, 255).astype(np.uint8),
        (h, w, 3),
    ).copy()
    # Add subtle texture/ribbing
    if rng.random() < 0.5:
        ribs = (np.sin(np.arange(w) * rng.uniform(0.45, 0.85)) * 10.0).astype(np.float32)
        body_bgr = np.clip(body_bgr.astype(np.float32) + ribs[None, :, None], 0, 255).astype(np.uint8)
    else:
        noise = np.random.normal(0, 7, (h, w, 3)).astype(np.float32)
        body_bgr = np.clip(body_bgr.astype(np.float32) + noise, 0, 255).astype(np.uint8)

    canvas[body_mask > 0] = body_bgr[body_mask > 0]
    mask = body_mask.copy()

    # Top lid (usually white/bright or matching tinted cap)
    top_col = (
        tuple(int(rng.randint(225, 252)) for _ in range(3))
        if rng.random() < 0.80
        else tuple(int(min(255, c * 1.18)) for c in base_col)
    )
    cv2.ellipse(canvas, (cx, top_cy), (int(rx * 0.96), int(ry * 0.96)), 0, 0, 360, top_col, cv2.FILLED)
    _draw_mini_code(canvas, cx, top_cy, int(min(rx, ry) * rng.uniform(0.9, 1.45)), rng)

    if damaged:
        # Simulate crushed side, dark crease, or tear
        for _ in range(rng.randint(2, 4)):
            p1 = (cx + rng.randint(-rx, rx), top_cy + rng.randint(-ry // 2, body_h))
            p2 = (cx + rng.randint(-rx, rx), top_cy + rng.randint(-ry // 2, body_h))
            cv2.line(canvas, p1, p2, (28, 28, 35), rng.randint(3, 7))
        # Indent one edge of the mask
        dent_x = cx + rng.choice([-rx, rx])
        dent_y = rng.randint(top_cy, bot_cy)
        cv2.circle(mask, (dent_x, dent_y), rng.randint(14, 28), 0, cv2.FILLED)

    return canvas, mask


def _make_synthetic_box(rng: random.Random, damaged: bool = False) -> tuple[np.ndarray, np.ndarray]:
    """Render a realistic cardboard/plastic rectangular parcel box."""
    bw = rng.randint(80, 175)
    bh = rng.randint(70, 155)
    pad = 16
    w, h = bw + 2 * pad, bh + 2 * pad
    canvas = np.zeros((h, w, 3), np.uint8)
    mask = np.zeros((h, w), np.uint8)

    palette = [
        (95, 138, 178),   # classic brown cardboard
        (110, 148, 188),  # kraft cardboard
        (230, 232, 235),  # white mailer box
        (55, 58, 62),     # dark/black box
        (165, 115, 70),   # blue shipping box
        (115, 115, 170),  # pink/red box
    ]
    col = np.array(rng.choice(palette), dtype=np.float32)
    col = np.clip(col + np.array([rng.uniform(-15, 15) for _ in range(3)]), 15, 245)

    cv2.rectangle(mask, (pad, pad), (pad + bw, pad + bh), 255, cv2.FILLED)
    noise = np.random.normal(0, 6, (h, w, 3)).astype(np.float32)
    fill = np.clip(col[None, None, :] + noise, 0, 255).astype(np.uint8)
    canvas[mask > 0] = fill[mask > 0]
    cv2.rectangle(canvas, (pad, pad), (pad + bw, pad + bh), tuple(int(c * 0.72) for c in col), 2)

    # Packing tape seam
    if rng.random() < 0.65:
        mid_y = pad + bh // 2
        cv2.rectangle(canvas, (pad, mid_y - 6), (pad + bw, mid_y + 6), tuple(int(min(255, c * 1.1)) for c in col), cv2.FILLED)

    # Shipping label
    _draw_mini_code(
        canvas,
        pad + int(bw * rng.uniform(0.35, 0.65)),
        pad + int(bh * rng.uniform(0.35, 0.65)),
        int(min(bw, bh) * rng.uniform(0.45, 0.7)),
        rng,
    )

    if damaged:
        # Crushed corner + dark tear lines
        corner = rng.choice([(pad, pad), (pad + bw, pad), (pad + bw, pad + bh), (pad, pad + bh)])
        cv2.circle(mask, corner, rng.randint(18, 34), 0, cv2.FILLED)
        for _ in range(rng.randint(2, 4)):
            p1 = (rng.randint(pad, pad + bw), rng.randint(pad, pad + bh))
            p2 = (rng.randint(pad, pad + bw), rng.randint(pad, pad + bh))
            cv2.line(canvas, p1, p2, (25, 25, 32), rng.randint(3, 6))

    return canvas, mask


def _transform_cutout(
    bgr: np.ndarray, mask: np.ndarray, angle_deg: float, scale: float, cam_id: int, rng: random.Random
) -> tuple[np.ndarray, np.ndarray]:
    """Rotate, scale, and color-adapt a cutout to match Cam 1 or Cam 2 lighting."""
    h, w = bgr.shape[:2]
    nw = max(24, int(round(w * scale)))
    nh = max(24, int(round(h * scale)))
    bgr = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
    mask = cv2.resize(mask, (nw, nh), interpolation=cv2.INTER_LINEAR)

    # Adapt brightness/contrast to camera domain (Cam 2 is noticeably darker & higher contrast)
    if cam_id == 2:
        alpha = rng.uniform(0.68, 0.95)
        beta = rng.uniform(-22, 5)
    else:
        alpha = rng.uniform(0.82, 1.15)
        beta = rng.uniform(-18, 16)
    bgr = cv2.convertScaleAbs(bgr, alpha=alpha, beta=beta)

    # Rotate with expanded canvas
    diag = int(math.ceil(math.hypot(nw, nh))) + 4
    M = cv2.getRotationMatrix2D((nw / 2.0, nh / 2.0), angle_deg, 1.0)
    M[0, 2] += (diag - nw) / 2.0
    M[1, 2] += (diag - nh) / 2.0
    rot_bgr = cv2.warpAffine(bgr, M, (diag, diag), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    rot_mask = cv2.warpAffine(mask, M, (diag, diag), flags=cv2.INTER_LINEAR, borderValue=0)

    ys, xs = np.where(rot_mask > 20)
    if len(xs) < 20:
        return rot_bgr, rot_mask
    x1, x2 = int(xs.min()), int(xs.max()) + 1
    y1, y2 = int(ys.min()), int(ys.max()) + 1
    return rot_bgr[y1:y2, x1:x2], rot_mask[y1:y2, x1:x2]


def _augment_background(bg: np.ndarray, cam_id: int, rng: random.Random) -> np.ndarray:
    """Apply subtle realistic camera exposure, color, glare, and tiny camera jitter."""
    h, w = bg.shape[:2]
    out = bg.copy()
    # Tiny micro-jitter (±3 px, ±0.8 deg)
    if rng.random() < 0.7:
        M = cv2.getRotationMatrix2D((w / 2, h / 2), rng.uniform(-0.8, 0.8), rng.uniform(0.99, 1.01))
        M[0, 2] += rng.uniform(-3.0, 3.0)
        M[1, 2] += rng.uniform(-3.0, 3.0)
        out = cv2.warpAffine(out, M, (w, h), borderMode=cv2.BORDER_REPLICATE)
    # Exposure & white balance variation
    gain = rng.uniform(0.78, 1.16)
    bias = rng.uniform(-24, 18) if cam_id == 1 else rng.uniform(-16, 22)
    out = cv2.convertScaleAbs(out, alpha=gain, beta=bias)
    # Occasional glare band or uneven lighting gradient
    if rng.random() < 0.35:
        gx = np.linspace(rng.uniform(-16, 16), rng.uniform(-16, 16), w, dtype=np.float32)[None, :, None]
        out = np.clip(out.astype(np.float32) + gx, 0, 255).astype(np.uint8)
    return out


def _paste_with_shadow(
    scene: np.ndarray,
    cut_bgr: np.ndarray,
    cut_mask: np.ndarray,
    cx: int,
    cy: int,
    rng: random.Random,
) -> np.ndarray | None:
    """Composite a parcel onto the conveyor belt with a soft cast shadow; return OBB corners (4,2)."""
    sh, sw = scene.shape[:2]
    ch, cw = cut_bgr.shape[:2]
    x1 = cx - cw // 2
    y1 = cy - ch // 2
    x2 = x1 + cw
    y2 = y1 + ch

    # Clip to frame
    sx1, sy1 = max(0, x1), max(0, y1)
    sx2, sy2 = min(sw, x2), min(sh, y2)
    if sx2 - sx1 < 24 or sy2 - sy1 < 24:
        return None
    cx1, cy1 = sx1 - x1, sy1 - y1
    cx2, cy2 = cx1 + (sx2 - sx1), cy1 + (sy2 - sy1)

    alpha = (cut_mask[cy1:cy2, cx1:cx2].astype(np.float32) / 255.0)
    visible_ratio = float((alpha > 0.3).sum()) / max(1.0, float((cut_mask > 76).sum()))
    if visible_ratio < 0.65:
        return None

    # Cast realistic dark shadow offset slightly down-left or down-right on the belt
    dx = rng.randint(-18, 18)
    dy = rng.randint(6, 22)
    shx1, shy1 = max(0, x1 + dx), max(0, y1 + dy)
    shx2, shy2 = min(sw, x2 + dx), min(sh, y2 + dy)
    if shx2 > shx1 and shy2 > shy1:
        scx1, scy1 = shx1 - (x1 + dx), shy1 - (y1 + dy)
        scx2, scy2 = scx1 + (shx2 - shx1), scy1 + (shy2 - shy1)
        sh_mask = cv2.GaussianBlur(cut_mask[scy1:scy2, scx1:scx2], (21, 21), 0).astype(np.float32) / 255.0
        strength = rng.uniform(0.22, 0.45)
        scene[shy1:shy2, shx1:shx2] = np.clip(
            scene[shy1:shy2, shx1:shx2].astype(np.float32) * (1.0 - strength * sh_mask[:, :, None]),
            0,
            255,
        ).astype(np.uint8)

    # Blend parcel onto scene
    roi = scene[sy1:sy2, sx1:sx2].astype(np.float32)
    fg = cut_bgr[cy1:cy2, cx1:cx2].astype(np.float32)
    scene[sy1:sy2, sx1:sx2] = np.clip(
        fg * alpha[:, :, None] + roi * (1.0 - alpha[:, :, None]), 0, 255
    ).astype(np.uint8)

    # Compute tight OBB from placed visible mask
    placed_mask = (alpha > 0.35).astype(np.uint8)
    contours, _ = cv2.findContours(placed_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    largest = max(contours, key=cv2.contourArea)
    if cv2.contourArea(largest) < 350:
        return None
    rect = cv2.minAreaRect(largest)
    box = cv2.boxPoints(rect)
    box[:, 0] = np.clip(box[:, 0] + sx1, 0, sw - 1)
    box[:, 1] = np.clip(box[:, 1] + sy1, 0, sh - 1)
    return box


def generate_dataset(
    out_dir: Path,
    cam1_bg: np.ndarray,
    cam2_bg: np.ndarray | None,
    real_cutouts: list[tuple[np.ndarray, np.ndarray]],
    *,
    train_count: int = 760,
    val_count: int = 160,
    test_count: int = 80,
    seed: int = 42,
) -> Path:
    rng = random.Random(seed)
    np.random.seed(seed)

    if out_dir.exists():
        shutil.rmtree(out_dir)

    bgs: list[tuple[int, np.ndarray, list[list[float]]]] = []
    q1 = detect_green_belt_quad(cam1_bg) or [[20, 105], [620, 115], [620, 350], [20, 375]]
    bgs.append((1, cam1_bg, q1))
    if cam2_bg is not None:
        q2 = detect_green_belt_quad(cam2_bg) or [[20, 135], [545, 85], [545, 325], [20, 360]]
        bgs.append((2, cam2_bg, q2))

    splits = [("train", train_count), ("val", val_count), ("test", test_count)]
    stats = {"cam1": 0, "cam2": 0, "empty": 0, "parcel_ok": 0, "parcel_damaged": 0}

    for split_name, count in splits:
        img_dir = out_dir / "images" / split_name
        lbl_dir = out_dir / "labels" / split_name
        img_dir.mkdir(parents=True, exist_ok=True)
        lbl_dir.mkdir(parents=True, exist_ok=True)

        for idx in range(count):
            cam_id, base_bg, quad = bgs[idx % len(bgs)]
            stats[f"cam{cam_id}"] += 1
            scene = _augment_background(base_bg, cam_id, rng)
            sh, sw = scene.shape[:2]

            quad_arr = np.array(quad, dtype=np.float32)
            min_x = int(quad_arr[:, 0].min()) + 38
            max_x = int(quad_arr[:, 0].max()) - 38
            min_y = int(quad_arr[:, 1].min()) + 55
            max_y = int(quad_arr[:, 1].max()) - 45

            labels: list[str] = []
            # 12% hard-negative empty belt scenes
            if rng.random() < 0.12:
                stats["empty"] += 1
            else:
                n_obj = rng.choices([1, 2, 3], weights=[0.48, 0.40, 0.12])[0]
                placed_centers: list[tuple[int, int, float]] = []
                for _ in range(n_obj):
                    # Choose real cutout (45% when available) vs synthetic cylinder (30%) vs synthetic box (25%)
                    is_damaged = rng.random() < 0.14
                    r_choice = rng.random()
                    if not is_damaged and real_cutouts and r_choice < 0.50:
                        raw_bgr, raw_mask = rng.choice(real_cutouts)
                        scale = rng.uniform(0.68, 1.15)
                        angle = rng.uniform(-180, 180)
                    elif r_choice < 0.78:
                        raw_bgr, raw_mask = _make_synthetic_cylinder(rng, damaged=is_damaged)
                        scale = rng.uniform(0.75, 1.15)
                        angle = rng.uniform(-25, 25) if rng.random() < 0.7 else rng.uniform(-180, 180)
                    else:
                        raw_bgr, raw_mask = _make_synthetic_box(rng, damaged=is_damaged)
                        scale = rng.uniform(0.72, 1.12)
                        angle = rng.uniform(-180, 180)

                    cut_bgr, cut_mask = _transform_cutout(raw_bgr, raw_mask, angle, scale, cam_id, rng)
                    radius = max(cut_bgr.shape[:2]) * 0.42

                    # Pick non-overlapping belt center (sometimes tightly adjacent!)
                    pos = None
                    min_sep_factor = rng.uniform(0.86, 1.25)
                    for _attempt in range(25):
                        cx = rng.randint(min_x, max(min_x + 1, max_x))
                        cy = rng.randint(min_y, max(min_y + 1, max_y))
                        if all(math.hypot(cx - px, cy - py) >= (radius + pr) * min_sep_factor for px, py, pr in placed_centers):
                            pos = (cx, cy)
                            break
                    if pos is None:
                        continue

                    box = _paste_with_shadow(scene, cut_bgr, cut_mask, pos[0], pos[1], rng)
                    if box is None:
                        continue
                    placed_centers.append((pos[0], pos[1], radius))
                    cls_id = 1 if is_damaged else 0
                    stats["parcel_damaged" if is_damaged else "parcel_ok"] += 1
                    coords = " ".join(f"{pt[0] / sw:.6f} {pt[1] / sh:.6f}" for pt in box)
                    labels.append(f"{cls_id} {coords}")

            # Occasional webcam defocus blur & sensor noise (matching real USB cams)
            if rng.random() < 0.35:
                k = rng.choice([3, 5])
                scene = cv2.GaussianBlur(scene, (k, k), 0)
            if rng.random() < 0.4:
                noise = np.random.normal(0, rng.uniform(2, 6), scene.shape).astype(np.float32)
                scene = np.clip(scene.astype(np.float32) + noise, 0, 255).astype(np.uint8)

            stem = f"cam{cam_id}_{idx:04d}"
            cv2.imwrite(str(img_dir / f"{stem}.jpg"), scene, [cv2.IMWRITE_JPEG_QUALITY, rng.randint(72, 92)])
            (lbl_dir / f"{stem}.txt").write_text("\n".join(labels), encoding="utf-8")

    yaml_path = out_dir / "parcel_locator.yaml"
    yaml_path.write_text(
        f"path: {out_dir.resolve()}\n"
        "train: images/train\n"
        "val: images/val\n"
        "test: images/test\n\n"
        "names:\n"
        "  0: parcel_ok\n"
        "  1: parcel_damaged\n",
        encoding="utf-8",
    )
    print("Dataset generated:", json.dumps(stats))
    return yaml_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Train dual-USB-camera YOLO11n-OBB parcel localizer.")
    parser.add_argument("--cam1-bg", type=Path, default=None)
    parser.add_argument("--cam2-bg", type=Path, default=None)
    parser.add_argument("--cam1-live", type=Path, default=None)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--weights-out", type=Path, default=DEFAULT_WEIGHTS)
    parser.add_argument("--epochs", type=int, default=16)
    parser.add_argument("--batch", type=int, default=32)
    parser.add_argument("--imgsz", type=int, default=640)
    parser.add_argument("--device", type=str, default="auto")
    parser.add_argument("--generate-only", action="store_true")
    parser.add_argument("--skip-generate", action="store_true")
    args = parser.parse_args()

    yaml_path = args.out_dir / "parcel_locator.yaml"
    if not args.skip_generate:
        cam1_bg = _load_cam1_bg(args.cam1_bg)
        cam2_bg = cv2.imread(str(args.cam2_bg)) if args.cam2_bg and args.cam2_bg.exists() else None
        cam1_live = cv2.imread(str(args.cam1_live)) if args.cam1_live and args.cam1_live.exists() else None
        cutouts = _extract_real_cutouts(cam1_bg, cam1_live)
        print(f"Loaded Cam 1 bg {cam1_bg.shape}, Cam 2 bg {None if cam2_bg is None else cam2_bg.shape}, real cutouts: {len(cutouts)}")
        yaml_path = generate_dataset(args.out_dir, cam1_bg, cam2_bg, cutouts)

    if args.generate_only:
        return

    import torch
    from ultralytics import YOLO

    if args.device == "auto":
        device = "mps" if torch.backends.mps.is_available() else ("0" if torch.cuda.is_available() else "cpu")
    else:
        device = args.device

    model_src = str(BASE_OBB_MODEL) if BASE_OBB_MODEL.exists() else "yolo11n-obb.pt"
    model = YOLO(model_src)
    train_res = model.train(
        data=str(yaml_path),
        epochs=args.epochs,
        imgsz=args.imgsz,
        batch=args.batch,
        device=device,
        project=str(ROOT / "runs" / "obb"),
        name="parcel_locator_dual_usb",
        exist_ok=True,
        degrees=180.0,
        hsv_h=0.03,
        hsv_s=0.55,
        hsv_v=0.45,
        fliplr=0.5,
        flipud=0.5,
        mosaic=0.6,
        workers=2,
        verbose=True,
    )
    best_pt = Path(train_res.save_dir) / "weights" / "best.pt"
    if best_pt.exists():
        args.weights_out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(best_pt, args.weights_out)
        print(f"Saved parcel locator weights to {args.weights_out}")

        best_model = YOLO(str(args.weights_out))
        metrics = best_model.val(data=str(yaml_path), split="test", imgsz=args.imgsz, device=device, verbose=False)
        print(
            f"Test metrics: mAP50={metrics.box.map50:.4f}, mAP50-95={metrics.box.map:.4f}, "
            f"P={metrics.box.mp:.4f}, R={metrics.box.mr:.4f}"
        )


if __name__ == "__main__":
    main()
