"""Build curated v2 dual-USB-camera YOLO11n-OBB parcel localization dataset, train on MPS, and evaluate v1 vs v2."""

from __future__ import annotations

import argparse
import json
import math
import random
import shutil
import sys
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ai_training.scripts.train_parcel_locator import (
    _make_synthetic_box,
    _make_synthetic_cylinder,
    _transform_cutout,
)
from test_server.belt_detection import detect_green_belt_quad

CURATED_LABELS_PATH = ROOT / "runs" / "audit_v2" / "curated_labels.json"
AUDIT_REPORT_PATH = ROOT / "runs" / "audit_v2" / "audit_report.json"
REAL_CAPTURES_DIR = ROOT / "ai_training" / "real_captures"

DATASET_DIR = ROOT / "runs" / "parcel_locator_v2_dataset"
BASE_OBB_MODEL = ROOT / "ai_training" / "weights" / "yolo11n-obb.pt"
V1_BACKUP_WEIGHTS = ROOT / "ai_training" / "weights" / "parcel_locator_obb_v1_backup.pt"
DEPLOY_WEIGHTS = ROOT / "ai_training" / "weights" / "parcel_locator_obb.pt"
TRAIN_RUN_PROJECT = ROOT / "runs" / "obb"
TRAIN_RUN_NAME = "parcel_locator_v2"

AUDIT_V2_DIR = ROOT / "runs" / "audit_v2"


# ---------------------------------------------------------------------------
# Geometry & OBB Label Utilities
# ---------------------------------------------------------------------------

def poly_area(pts: np.ndarray) -> float:
    if len(pts) < 3:
        return 0.0
    return float(cv2.contourArea(pts.astype(np.float32)))


def poly_iou(poly_a: np.ndarray, poly_b: np.ndarray) -> float:
    """Compute exact convex polygon IoU between two (4, 2) polygons."""
    a = poly_a.astype(np.float32)
    b = poly_b.astype(np.float32)
    area_a = cv2.contourArea(a)
    area_b = cv2.contourArea(b)
    if area_a <= 1e-6 or area_b <= 1e-6:
        return 0.0
    inter_area, _ = cv2.intersectConvexConvex(a, b)
    union_area = area_a + area_b - inter_area
    if union_area <= 1e-6:
        return 0.0
    return float(inter_area / union_area)


def obbs_to_yolo_lines(obbs: list[dict[str, Any]], w: int, h: int) -> list[str]:
    """Convert pixel OBB dicts to validated YOLO-OBB label lines."""
    lines: list[str] = []
    for item in obbs:
        cls_id = int(item["class_id"])
        pts = np.array(item["obb"], dtype=np.float32).reshape(4, 2)
        pts[:, 0] = np.clip(pts[:, 0] / float(w), 0.0, 1.0)
        pts[:, 1] = np.clip(pts[:, 1] / float(h), 0.0, 1.0)
        if poly_area(pts) <= 1e-4:
            continue
        coords = " ".join(f"{pt[0]:.6f} {pt[1]:.6f}" for pt in pts)
        lines.append(f"{cls_id} {coords}")
    return lines


def validate_label_file(lbl_path: Path) -> None:
    """Strictly validate a YOLO-OBB label file."""
    text = lbl_path.read_text(encoding="utf-8").strip()
    if not text:
        return
    for line_idx, line in enumerate(text.splitlines(), 1):
        parts = line.strip().split()
        if len(parts) != 9:
            raise ValueError(f"{lbl_path}:{line_idx} expected 9 tokens, got {len(parts)}")
        cls_id = int(parts[0])
        if cls_id not in (0, 1):
            raise ValueError(f"{lbl_path}:{line_idx} invalid class id {cls_id}")
        coords = [float(x) for x in parts[1:]]
        for c in coords:
            if not (0.0 <= c <= 1.0):
                raise ValueError(f"{lbl_path}:{line_idx} coord out of [0, 1]: {c}")
        pts = np.array(coords, dtype=np.float32).reshape(4, 2)
        if poly_area(pts) <= 1e-4:
            raise ValueError(f"{lbl_path}:{line_idx} polygon area too small: {poly_area(pts)}")


def point_in_quad(pt: tuple[float, float], quad: list[list[float]]) -> bool:
    q = np.array(quad, dtype=np.float32)
    return cv2.pointPolygonTest(q, (float(pt[0]), float(pt[1])), False) >= 0


# ---------------------------------------------------------------------------
# Cutout Extraction from Real Train Frames
# ---------------------------------------------------------------------------

def extract_real_train_cutouts(
    train_items: list[dict[str, Any]],
) -> list[tuple[np.ndarray, np.ndarray]]:
    """Extract clean (bgr, alpha_mask) parcel cutouts ONLY from split=='train' object frames."""
    cutouts: list[tuple[np.ndarray, np.ndarray]] = []
    for item in train_items:
        if item["category"] != "object" or not item["obbs"]:
            continue
        img_path = REAL_CAPTURES_DIR / item["rel_path"]
        img = cv2.imread(str(img_path))
        if img is None:
            continue
        h, w = img.shape[:2]

        for obb_entry in item["obbs"]:
            pts = np.array(obb_entry["obb"], dtype=np.float32).reshape(4, 2)
            x_min = max(0, int(np.floor(pts[:, 0].min())) - 6)
            y_min = max(0, int(np.floor(pts[:, 1].min())) - 6)
            x_max = min(w, int(np.ceil(pts[:, 0].max())) + 6)
            y_max = min(h, int(np.ceil(pts[:, 1].max())) + 6)
            if x_max - x_min < 20 or y_max - y_min < 20:
                continue

            crop = img[y_min:y_max, x_min:x_max].copy()
            ch, cw = crop.shape[:2]
            shifted_pts = (pts - np.array([x_min, y_min], dtype=np.float32)).astype(np.int32)

            obb_mask = np.zeros((ch, cw), np.uint8)
            cv2.fillPoly(obb_mask, [shifted_pts], 255)

            # Non-green HSV mask to exclude green conveyor belt pixels
            hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
            green_mask = cv2.inRange(hsv, np.array([35, 38, 35]), np.array([96, 255, 255]))
            non_green = cv2.bitwise_and(obb_mask, cv2.bitwise_not(green_mask))

            # Clean up with morphology
            kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
            fg_seed = cv2.morphologyEx(non_green, cv2.MORPH_OPEN, kernel)
            fg_seed = cv2.morphologyEx(fg_seed, cv2.MORPH_CLOSE, kernel)

            # Refine with GrabCut when seed has enough foreground & background pixels
            final_mask = fg_seed
            if int((fg_seed > 0).sum()) > 120 and int((obb_mask == 0).sum()) > 50:
                gc_mask = np.full((ch, cw), cv2.GC_PR_BGD, dtype=np.uint8)
                gc_mask[obb_mask == 0] = cv2.GC_BGD
                eroded_fg = cv2.erode(fg_seed, kernel, iterations=1)
                if int((eroded_fg > 0).sum()) > 60:
                    gc_mask[eroded_fg > 0] = cv2.GC_FGD
                    gc_mask[(fg_seed > 0) & (eroded_fg == 0)] = cv2.GC_PR_FGD
                    bgd_model = np.zeros((1, 65), np.float64)
                    fgd_model = np.zeros((1, 65), np.float64)
                    try:
                        cv2.grabCut(crop, gc_mask, None, bgd_model, fgd_model, 3, cv2.GC_INIT_WITH_MASK)
                        refined = np.where((gc_mask == cv2.GC_FGD) | (gc_mask == cv2.GC_PR_FGD), 255, 0).astype(np.uint8)
                        refined = cv2.bitwise_and(refined, obb_mask)
                        if int((refined > 0).sum()) >= 200:
                            final_mask = refined
                    except cv2.error:
                        pass

            if int((final_mask > 0).sum()) < 200:
                # Fallback to non_green inside obb_mask
                final_mask = non_green
            if int((final_mask > 0).sum()) < 200:
                continue

            # Tight crop to mask
            ys, xs = np.where(final_mask > 0)
            mx1, mx2 = max(0, int(xs.min()) - 2), min(cw, int(xs.max()) + 3)
            my1, my2 = max(0, int(ys.min()) - 2), min(ch, int(ys.max()) + 3)
            cut_bgr = crop[my1:my2, mx1:mx2].copy()
            cut_mask = cv2.GaussianBlur(final_mask[my1:my2, mx1:mx2], (3, 3), 0)
            cutouts.append((cut_bgr, cut_mask))

    return cutouts


# ---------------------------------------------------------------------------
# Augmentations for Real Train Frames & Backgrounds
# ---------------------------------------------------------------------------

def _apply_photometric_jitter(
    img: np.ndarray, rng: random.Random, strong_glare: bool = False
) -> np.ndarray:
    out = img.astype(np.float32)

    # Gamma
    gamma = rng.uniform(0.82, 1.22)
    if abs(gamma - 1.0) > 0.02:
        table = ((np.arange(256, dtype=np.float32) / 255.0) ** gamma) * 255.0
        out = cv2.LUT(np.clip(out, 0, 255).astype(np.uint8), table.astype(np.uint8)).astype(np.float32)

    # Brightness / contrast
    alpha = rng.uniform(0.82, 1.18)
    beta = rng.uniform(-18.0, 18.0)
    out = out * alpha + beta

    # HSV jitter
    if rng.random() < 0.75:
        hsv = cv2.cvtColor(np.clip(out, 0, 255).astype(np.uint8), cv2.COLOR_BGR2HSV).astype(np.float32)
        hsv[:, :, 0] = (hsv[:, :, 0] + rng.uniform(-6.0, 6.0)) % 180.0
        hsv[:, :, 1] = np.clip(hsv[:, :, 1] * rng.uniform(0.82, 1.18), 0, 255)
        hsv[:, :, 2] = np.clip(hsv[:, :, 2] * rng.uniform(0.85, 1.15), 0, 255)
        out = cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR).astype(np.float32)

    # Specular glare / uneven lighting band (especially helpful for Cam 2 empty)
    if strong_glare or rng.random() < 0.35:
        h, w = out.shape[:2]
        gx = np.linspace(rng.uniform(-18, 24), rng.uniform(-18, 24), w, dtype=np.float32)[None, :, None]
        out = out + gx
        if strong_glare and rng.random() < 0.6:
            cx = rng.randint(w // 6, 5 * w // 6)
            cy = rng.randint(h // 4, 3 * h // 4)
            rx = rng.randint(40, 110)
            ry = rng.randint(15, 45)
            glare_map = np.zeros((h, w), np.float32)
            cv2.ellipse(glare_map, (cx, cy), (rx, ry), rng.uniform(-25, 25), 0, 360, rng.uniform(20, 48), cv2.FILLED)
            glare_map = cv2.GaussianBlur(glare_map, (41, 41), 0)
            out = out + glare_map[:, :, None]

    # Mild blur / sensor noise
    if rng.random() < 0.30:
        k = rng.choice([3, 5])
        out = cv2.GaussianBlur(out, (k, k), 0)
    if rng.random() < 0.35:
        noise = np.random.normal(0, rng.uniform(1.5, 5.0), out.shape).astype(np.float32)
        out = out + noise

    return np.clip(out, 0, 255).astype(np.uint8)


def augment_real_train_sample(
    img: np.ndarray,
    obbs: list[dict[str, Any]],
    rng: random.Random,
    *,
    is_cam2_empty: bool = False,
) -> tuple[np.ndarray, list[dict[str, Any]]]:
    """Apply realistic geometric + photometric augmentation with exact OBB transform."""
    h, w = img.shape[:2]
    out_img = img.copy()
    out_obbs = [{"class_id": o["class_id"], "obb": np.array(o["obb"], dtype=np.float32).reshape(4, 2).copy()} for o in obbs]

    # Horizontal flip
    if rng.random() < 0.5:
        out_img = cv2.flip(out_img, 1)
        for o in out_obbs:
            o["obb"][:, 0] = (w - 1) - o["obb"][:, 0]

    # 180-deg flip (avoid on cam2_empty if we want table/belt orientation preserved, or occasional)
    if not is_cam2_empty and rng.random() < 0.28:
        out_img = cv2.flip(out_img, -1)
        for o in out_obbs:
            o["obb"][:, 0] = (w - 1) - o["obb"][:, 0]
            o["obb"][:, 1] = (h - 1) - o["obb"][:, 1]

    # Slight affine shift / rotation +-4 deg
    if rng.random() < 0.85:
        angle = rng.uniform(-4.0, 4.0)
        scale = rng.uniform(0.97, 1.03)
        tx = rng.uniform(-8.0, 8.0)
        ty = rng.uniform(-8.0, 8.0)
        M = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), angle, scale)
        M[0, 2] += tx
        M[1, 2] += ty
        out_img = cv2.warpAffine(out_img, M, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        for o in out_obbs:
            pts_h = np.hstack([o["obb"], np.ones((4, 1), dtype=np.float32)])
            warped = (M @ pts_h.T).T
            warped[:, 0] = np.clip(warped[:, 0], 0.0, float(w - 1))
            warped[:, 1] = np.clip(warped[:, 1], 0.0, float(h - 1))
            o["obb"] = warped

    out_img = _apply_photometric_jitter(out_img, rng, strong_glare=is_cam2_empty)
    valid_obbs = [o for o in out_obbs if poly_area(o["obb"]) > 250.0]
    return out_img, valid_obbs


# ---------------------------------------------------------------------------
# Copy-Paste Compositing (On-Belt & Off-Belt Hard Negatives)
# ---------------------------------------------------------------------------

def _paste_cutout_with_shadow(
    scene: np.ndarray,
    cut_bgr: np.ndarray,
    cut_mask: np.ndarray,
    cx: int,
    cy: int,
    rng: random.Random,
    *,
    min_visible_ratio: float = 0.60,
) -> np.ndarray | None:
    sh, sw = scene.shape[:2]
    ch, cw = cut_bgr.shape[:2]
    x1 = cx - cw // 2
    y1 = cy - ch // 2
    x2 = x1 + cw
    y2 = y1 + ch

    sx1, sy1 = max(0, x1), max(0, y1)
    sx2, sy2 = min(sw, x2), min(sh, y2)
    if sx2 - sx1 < 20 or sy2 - sy1 < 20:
        return None
    cx1, cy1 = sx1 - x1, sy1 - y1
    cx2, cy2 = cx1 + (sx2 - sx1), cy1 + (sy2 - sy1)

    alpha = cut_mask[cy1:cy2, cx1:cx2].astype(np.float32) / 255.0
    total_fg = float((cut_mask > 76).sum())
    if total_fg < 1.0:
        return None
    visible_ratio = float((alpha > 0.3).sum()) / total_fg
    if visible_ratio < min_visible_ratio:
        return None

    # Soft cast shadow
    dx = rng.randint(-16, 16)
    dy = rng.randint(5, 20)
    shx1, shy1 = max(0, x1 + dx), max(0, y1 + dy)
    shx2, shy2 = min(sw, x2 + dx), min(sh, y2 + dy)
    if shx2 > shx1 and shy2 > shy1:
        scx1, scy1 = shx1 - (x1 + dx), shy1 - (y1 + dy)
        scx2, scy2 = scx1 + (shx2 - shx1), scy1 + (shy2 - shy1)
        sh_mask = cv2.GaussianBlur(cut_mask[scy1:scy2, scx1:scx2], (21, 21), 0).astype(np.float32) / 255.0
        strength = rng.uniform(0.20, 0.44)
        scene[shy1:shy2, shx1:shx2] = np.clip(
            scene[shy1:shy2, shx1:shx2].astype(np.float32) * (1.0 - strength * sh_mask[:, :, None]),
            0,
            255,
        ).astype(np.uint8)

    roi = scene[sy1:sy2, sx1:sx2].astype(np.float32)
    fg = cut_bgr[cy1:cy2, cx1:cx2].astype(np.float32)
    scene[sy1:sy2, sx1:sx2] = np.clip(
        fg * alpha[:, :, None] + roi * (1.0 - alpha[:, :, None]), 0, 255
    ).astype(np.uint8)

    placed_mask = (alpha > 0.35).astype(np.uint8)
    contours, _ = cv2.findContours(placed_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    largest = max(contours, key=cv2.contourArea)
    if cv2.contourArea(largest) < 300:
        return None
    rect = cv2.minAreaRect(largest)
    box = cv2.boxPoints(rect)
    box[:, 0] = np.clip(box[:, 0] + sx1, 0, sw - 1)
    box[:, 1] = np.clip(box[:, 1] + sy1, 0, sh - 1)
    return box


def _sample_point_in_quad(
    quad: list[list[float]], rng: random.Random, margin_x: int = 24, margin_y: int = 34, edge_clip: bool = False
) -> tuple[int, int]:
    q = np.array(quad, dtype=np.float32)
    min_x = int(q[:, 0].min())
    max_x = int(q[:, 0].max())
    min_y = int(q[:, 1].min()) + margin_y
    max_y = int(q[:, 1].max()) - margin_y
    if max_y <= min_y:
        min_y, max_y = int(q[:, 1].min()), int(q[:, 1].max())

    for _ in range(30):
        if edge_clip:
            cx = rng.choice([rng.randint(max(2, min_x - 10), min_x + 32), rng.randint(max(min_x, max_x - 32), min(638, max_x + 10))])
        else:
            cx = rng.randint(min_x + margin_x, max(min_x + margin_x + 1, max_x - margin_x))
        cy = rng.randint(min_y, max(min_y + 1, max_y))
        if point_in_quad((cx, cy), quad):
            return cx, cy
    return (min_x + max_x) // 2, (min_y + max_y) // 2


def _sample_point_off_belt(quad: list[list[float]], w: int, h: int, rng: random.Random) -> tuple[int, int] | None:
    q = np.array(quad, dtype=np.float32)
    min_y = int(q[:, 1].min())
    max_y = int(q[:, 1].max())
    max_x = int(q[:, 0].max())
    candidates: list[tuple[int, int]] = []
    if min_y > 45:
        candidates.append((rng.randint(40, w - 40), rng.randint(18, min_y - 18)))
    if max_y < h - 45:
        candidates.append((rng.randint(40, w - 40), rng.randint(max_y + 18, h - 18)))
    if max_x < w - 45:
        candidates.append((rng.randint(max_x + 18, w - 18), rng.randint(40, h - 40)))
    if not candidates:
        return None
    for _ in range(15):
        pt = rng.choice(candidates)
        if not point_in_quad(pt, quad):
            return pt
    return None


# ---------------------------------------------------------------------------
# Dataset Generation
# ---------------------------------------------------------------------------

def build_v2_dataset(seed: int = 42) -> dict[str, Any]:
    rng = random.Random(seed)
    np.random.seed(seed)

    curated = json.loads(CURATED_LABELS_PATH.read_text(encoding="utf-8"))
    audit_rep = json.loads(AUDIT_REPORT_PATH.read_text(encoding="utf-8"))
    cam2_belt_quad = audit_rep["belt_quad"]["cam2"]

    items = curated["items"]
    by_split: dict[str, list[dict[str, Any]]] = {"train": [], "val": [], "test": []}
    for it in items:
        by_split[it["split"]].append(it)

    if DATASET_DIR.exists():
        shutil.rmtree(DATASET_DIR)

    for split_name in ("train", "val", "test"):
        (DATASET_DIR / "images" / split_name).mkdir(parents=True, exist_ok=True)
        (DATASET_DIR / "labels" / split_name).mkdir(parents=True, exist_ok=True)

    counts: dict[str, Any] = {
        "train": {"real_verbatim": 0, "real_aug": 0, "composite_on_belt": 0, "composite_off_belt_neg": 0, "total": 0, "parcel_ok": 0, "parcel_damaged": 0},
        "val": {"total": 0, "parcel_ok": 0, "parcel_damaged": 0},
        "test": {"total": 0, "parcel_ok": 0, "parcel_damaged": 0},
    }

    # 1. Pure Real val/ and test/ (ZERO synthetic mixed in)
    for split_name in ("val", "test"):
        img_dir = DATASET_DIR / "images" / split_name
        lbl_dir = DATASET_DIR / "labels" / split_name
        for it in by_split[split_name]:
            src = REAL_CAPTURES_DIR / it["rel_path"]
            img = cv2.imread(str(src))
            if img is None:
                raise FileNotFoundError(f"Missing real image: {src}")
            h, w = img.shape[:2]
            stem = it["id"]
            shutil.copy2(src, img_dir / f"{stem}.jpg")
            lines = obbs_to_yolo_lines(it["obbs"], w, h)
            lbl_path = lbl_dir / f"{stem}.txt"
            lbl_path.write_text("\n".join(lines), encoding="utf-8")
            validate_label_file(lbl_path)

            counts[split_name]["total"] += 1
            for o in it["obbs"]:
                counts[split_name]["parcel_damaged" if o["class_id"] == 1 else "parcel_ok"] += 1

    # 2. Train: strictly from split == "train"
    train_items = by_split["train"]
    train_img_dir = DATASET_DIR / "images" / "train"
    train_lbl_dir = DATASET_DIR / "labels" / "train"

    def _save_train(stem: str, img: np.ndarray, obbs: list[dict[str, Any]], quality: int = 92) -> None:
        h, w = img.shape[:2]
        cv2.imwrite(str(train_img_dir / f"{stem}.jpg"), img, [cv2.IMWRITE_JPEG_QUALITY, quality])
        lines = obbs_to_yolo_lines(obbs, w, h)
        lbl_path = train_lbl_dir / f"{stem}.txt"
        lbl_path.write_text("\n".join(lines), encoding="utf-8")
        validate_label_file(lbl_path)
        counts["train"]["total"] += 1
        for line in lines:
            cls_id = int(line.split()[0])
            counts["train"]["parcel_damaged" if cls_id == 1 else "parcel_ok"] += 1

    # 2a. Real train frames upweighted & augmented
    mult_map = {
        ("cam1", "object"): 6,   # 18 * 6 = 108
        ("cam2", "object"): 4,   # 30 * 4 = 120
        ("cam1", "empty"): 3,    # 23 * 3 = 69
        ("cam2", "empty"): 35,   # 2 * 35 = 70
    }
    cam1_empty_bgs: list[tuple[np.ndarray, list[list[float]]]] = []
    cam2_empty_bgs: list[tuple[np.ndarray, list[list[float]]]] = []

    for it in train_items:
        src = REAL_CAPTURES_DIR / it["rel_path"]
        img = cv2.imread(str(src))
        if img is None:
            raise FileNotFoundError(f"Missing train image: {src}")

        if it["category"] == "empty":
            if it["camera_tag"] == "cam1":
                q = detect_green_belt_quad(img) or audit_rep["belt_quad"]["cam1"]
                cam1_empty_bgs.append((img, q))
            else:
                cam2_empty_bgs.append((img, cam2_belt_quad))

        # Verbatim 1x
        _save_train(f"real_{it['id']}_orig", img, it["obbs"], quality=95)
        counts["train"]["real_verbatim"] += 1

        total_copies = mult_map[(it["camera_tag"], it["category"])]
        is_c2_empty = (it["camera_tag"] == "cam2" and it["category"] == "empty")
        for aug_i in range(1, total_copies):
            aug_img, aug_obbs = augment_real_train_sample(img, it["obbs"], rng, is_cam2_empty=is_c2_empty)
            _save_train(f"real_{it['id']}_aug{aug_i:02d}", aug_img, aug_obbs, quality=rng.randint(76, 92))
            counts["train"]["real_aug"] += 1

    # 2b. Real train cutouts
    real_cutouts = extract_real_train_cutouts(train_items)
    print(f"Extracted {len(real_cutouts)} clean real parcel cutouts strictly from train split.")

    # 2c. Copy-paste on-belt composites (490 images: 245 Cam 1 + 245 Cam 2)
    n_on_belt = 490
    for idx in range(n_on_belt):
        cam_id = 1 if idx % 2 == 0 else 2
        base_bg, quad = rng.choice(cam1_empty_bgs if cam_id == 1 else cam2_empty_bgs)
        scene = _apply_photometric_jitter(base_bg, rng, strong_glare=(cam_id == 2 and rng.random() < 0.35))
        sh, sw = scene.shape[:2]

        n_obj = rng.choices([1, 2, 3], weights=[0.45, 0.40, 0.15])[0]
        placed_centers: list[tuple[int, int, float]] = []
        comp_obbs: list[dict[str, Any]] = []

        for _ in range(n_obj):
            is_damaged = rng.random() < 0.20
            r_choice = rng.random()
            if not is_damaged and real_cutouts and r_choice < 0.55:
                raw_bgr, raw_mask = rng.choice(real_cutouts)
                scale = rng.uniform(0.72, 1.15)
                angle = rng.uniform(-180, 180)
            elif r_choice < 0.80:
                raw_bgr, raw_mask = _make_synthetic_cylinder(rng, damaged=is_damaged)
                scale = rng.uniform(0.75, 1.12)
                angle = rng.uniform(-180, 180)
            else:
                raw_bgr, raw_mask = _make_synthetic_box(rng, damaged=is_damaged)
                scale = rng.uniform(0.72, 1.10)
                angle = rng.uniform(-180, 180)

            cut_bgr, cut_mask = _transform_cutout(raw_bgr, raw_mask, angle, scale, cam_id, rng)
            radius = max(cut_bgr.shape[:2]) * 0.40
            edge_clip = rng.random() < 0.15

            pos = None
            min_sep_factor = rng.uniform(0.84, 1.22)  # allows touching/close pairs
            for _attempt in range(25):
                cx, cy = _sample_point_in_quad(quad, rng, margin_x=24, margin_y=36, edge_clip=edge_clip)
                if all(math.hypot(cx - px, cy - py) >= (radius + pr) * min_sep_factor for px, py, pr in placed_centers):
                    pos = (cx, cy)
                    break
            if pos is None:
                continue

            box = _paste_cutout_with_shadow(
                scene, cut_bgr, cut_mask, pos[0], pos[1], rng,
                min_visible_ratio=0.45 if edge_clip else 0.62,
            )
            if box is None:
                continue
            placed_centers.append((pos[0], pos[1], radius))
            comp_obbs.append({"class_id": 1 if is_damaged else 0, "obb": box})

        _save_train(f"comp_onbelt_cam{cam_id}_{idx:04d}", scene, comp_obbs, quality=rng.randint(74, 92))
        counts["train"]["composite_on_belt"] += 1

    # 2d. Off-belt distractor hard-negative composites (50 images: 25 Cam 1 + 25 Cam 2, EMPTY labels)
    n_off_belt = 50
    for idx in range(n_off_belt):
        cam_id = 1 if idx % 2 == 0 else 2
        base_bg, quad = rng.choice(cam1_empty_bgs if cam_id == 1 else cam2_empty_bgs)
        scene = _apply_photometric_jitter(base_bg, rng, strong_glare=(cam_id == 2))
        n_dist = rng.randint(1, 2)
        for _ in range(n_dist):
            pt = _sample_point_off_belt(quad, scene.shape[1], scene.shape[0], rng)
            if pt is None:
                continue
            if real_cutouts and rng.random() < 0.6:
                raw_bgr, raw_mask = rng.choice(real_cutouts)
            else:
                raw_bgr, raw_mask = _make_synthetic_cylinder(rng, damaged=False)
            cut_bgr, cut_mask = _transform_cutout(raw_bgr, raw_mask, rng.uniform(-180, 180), rng.uniform(0.55, 0.95), cam_id, rng)
            _paste_cutout_with_shadow(scene, cut_bgr, cut_mask, pt[0], pt[1], rng, min_visible_ratio=0.35)

        _save_train(f"comp_offbelt_neg_cam{cam_id}_{idx:04d}", scene, [], quality=rng.randint(74, 92))
        counts["train"]["composite_off_belt_neg"] += 1

    # Write data.yaml
    yaml_path = DATASET_DIR / "data.yaml"
    yaml_path.write_text(
        f"path: {DATASET_DIR.resolve()}\n"
        "train: images/train\n"
        "val: images/val\n"
        "test: images/test\n\n"
        "names:\n"
        "  0: parcel_ok\n"
        "  1: parcel_damaged\n",
        encoding="utf-8",
    )

    # Save 16-tile sanity check contact sheet
    _render_train_sanity_sheet(train_img_dir, train_lbl_dir, AUDIT_V2_DIR / "v2_train_samples_check.jpg", rng)
    print("Dataset counts:", json.dumps(counts, indent=2))
    return counts


def _draw_obb_poly(
    img: np.ndarray,
    pts: np.ndarray,
    color: tuple[int, int, int],
    thickness: int = 2,
    dashed: bool = False,
    label: str | None = None,
) -> None:
    p = pts.astype(np.int32).reshape(4, 2)
    if not dashed:
        cv2.polylines(img, [p], True, color, thickness, cv2.LINE_AA)
    else:
        for i in range(4):
            a = p[i]
            b = p[(i + 1) % 4]
            dist = float(np.linalg.norm(b - a))
            steps = max(1, int(dist / 10))
            for s in range(0, steps, 2):
                p1 = tuple((a + (b - a) * (s / steps)).astype(int))
                p2 = tuple((a + (b - a) * (min(steps, s + 1) / steps)).astype(int))
                cv2.line(img, p1, p2, color, thickness, cv2.LINE_AA)
    if label:
        tx = int(p[:, 0].min())
        ty = max(14, int(p[:, 1].min()) - 4)
        cv2.putText(img, label, (tx, ty), cv2.FONT_HERSHEY_SIMPLEX, 0.48, color, 2, cv2.LINE_AA)


def _render_train_sanity_sheet(img_dir: Path, lbl_dir: Path, out_path: Path, rng: random.Random) -> None:
    all_imgs = sorted(img_dir.glob("*.jpg"))
    sample_imgs = rng.sample(all_imgs, min(16, len(all_imgs)))
    tw, th = 320, 240
    cols, rows = 4, 4
    canvas = np.zeros((rows * th, cols * tw, 3), np.uint8)
    for idx, ipath in enumerate(sample_imgs):
        img = cv2.imread(str(ipath))
        h, w = img.shape[:2]
        lpath = lbl_dir / f"{ipath.stem}.txt"
        txt = lpath.read_text(encoding="utf-8").strip()
        if txt:
            for line in txt.splitlines():
                parts = line.split()
                cls_id = int(parts[0])
                pts = np.array([float(x) for x in parts[1:]], dtype=np.float32).reshape(4, 2)
                pts[:, 0] *= w
                pts[:, 1] *= h
                col = (0, 220, 0) if cls_id == 0 else (0, 0, 255)
                _draw_obb_poly(img, pts, col, 2, label="ok" if cls_id == 0 else "dmg")
        tile = cv2.resize(img, (tw, th))
        cv2.putText(tile, ipath.stem[:26], (6, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1, cv2.LINE_AA)
        r, c = divmod(idx, cols)
        canvas[r * th:(r + 1) * th, c * tw:(c + 1) * tw] = tile
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_path), canvas, [cv2.IMWRITE_JPEG_QUALITY, 90])


# ---------------------------------------------------------------------------
# Training
# ---------------------------------------------------------------------------

def train_v2(yaml_path: Path) -> dict[str, Any]:
    from ultralytics import YOLO

    t0 = time.time()
    model_src = str(BASE_OBB_MODEL) if BASE_OBB_MODEL.exists() else "yolo11n-obb.pt"
    train_kwargs = dict(
        data=str(yaml_path),
        epochs=35,
        imgsz=640,
        batch=32,
        device="mps",
        project=str(TRAIN_RUN_PROJECT),
        name=TRAIN_RUN_NAME,
        exist_ok=True,
        patience=12,
        cos_lr=True,
        lr0=0.005,
        lrf=0.05,
        degrees=15.0,
        translate=0.08,
        scale=0.25,
        fliplr=0.5,
        flipud=0.15,
        hsv_h=0.015,
        hsv_s=0.45,
        hsv_v=0.35,
        mosaic=0.4,
        close_mosaic=10,
        workers=4,
        seed=42,
        verbose=True,
    )
    try:
        model = YOLO(model_src)
        res = model.train(**train_kwargs)
    except Exception as exc:
        print(f"Training with workers=4 failed ({exc}), retrying with workers=0...")
        train_kwargs["workers"] = 0
        model = YOLO(model_src)
        res = model.train(**train_kwargs)

    duration_s = round(time.time() - t0, 2)
    save_dir = Path(res.save_dir)
    results_csv = save_dir / "results.csv"
    best_epoch = None
    best_map50 = None
    best_map50_95 = None
    if results_csv.exists():
        import csv
        with results_csv.open("r", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        if rows:
            # Find row with max metrics/mAP50-95(B)
            best_row = max(rows, key=lambda r: float(r.get("metrics/mAP50-95(B)", 0.0)))
            best_epoch = int(float(best_row["epoch"]))
            best_map50 = round(float(best_row.get("metrics/mAP50(B)", 0.0)), 4)
            best_map50_95 = round(float(best_row.get("metrics/mAP50-95(B)", 0.0)), 4)

    return {
        "duration_seconds": duration_s,
        "save_dir": str(save_dir),
        "best_pt": str(save_dir / "weights" / "best.pt"),
        "best_epoch": best_epoch,
        "best_val_map50": best_map50,
        "best_val_map50_95": best_map50_95,
    }


# ---------------------------------------------------------------------------
# Evaluation (Raw YOLO, no belt_quad post-filtering)
# ---------------------------------------------------------------------------

def _predict_obbs(model: Any, img: np.ndarray, conf: float = 0.45, iou: float = 0.45) -> list[dict[str, Any]]:
    preds = model.predict(img, imgsz=640, conf=conf, iou=iou, verbose=False)
    out: list[dict[str, Any]] = []
    if not preds or preds[0].obb is None:
        return out
    obb_obj = preds[0].obb
    xyxyxyxy = obb_obj.xyxyxyxy.cpu().numpy()
    confs = obb_obj.conf.cpu().numpy()
    clss = obb_obj.cls.cpu().numpy()
    for poly, c, cls_id in zip(xyxyxyxy, confs, clss):
        out.append({
            "class_id": int(cls_id),
            "conf": float(c),
            "obb": poly.reshape(4, 2).astype(np.float32),
        })
    return out


def _eval_split_manual(
    model: Any,
    items: list[dict[str, Any]],
    cam1_quad_default: list[list[float]],
    cam2_quad: list[list[float]],
    iou_thresh: float = 0.5,
) -> dict[str, Any]:
    buckets: dict[str, dict[str, Any]] = {}
    for bname in ("overall", "cam1", "cam2"):
        buckets[bname] = {
            "empty_frames": 0,
            "empty_fp": 0,
            "empty_off_belt_fp": 0,
            "object_frames": 0,
            "gt_objects": 0,
            "tp": 0,
            "fp": 0,
            "off_belt_fp": 0,
            "fn": 0,
            "matched_ious": [],
        }

    per_item_preds: dict[str, list[dict[str, Any]]] = {}

    for it in items:
        img = cv2.imread(str(REAL_CAPTURES_DIR / it["rel_path"]))
        cam = it["camera_tag"]
        quad = cam2_quad if cam == "cam2" else (detect_green_belt_quad(img) or cam1_quad_default)
        preds = _predict_obbs(model, img, conf=0.45, iou=0.45)
        per_item_preds[it["id"]] = preds

        if it["category"] == "empty":
            n_fp = len(preds)
            n_off = sum(1 for p in preds if not point_in_quad(tuple(p["obb"].mean(axis=0)), quad))
            for bname in ("overall", cam):
                buckets[bname]["empty_frames"] += 1
                buckets[bname]["empty_fp"] += n_fp
                buckets[bname]["empty_off_belt_fp"] += n_off
        else:
            gt_obbs = [np.array(o["obb"], dtype=np.float32).reshape(4, 2) for o in it["obbs"]]
            # Greedy max-IoU matching
            pairs: list[tuple[float, int, int]] = []
            for gi, gpoly in enumerate(gt_obbs):
                for pi, pred in enumerate(preds):
                    val = poly_iou(gpoly, pred["obb"])
                    if val >= iou_thresh:
                        pairs.append((val, gi, pi))
            pairs.sort(key=lambda x: x[0], reverse=True)
            matched_g: set[int] = set()
            matched_p: set[int] = set()
            ious: list[float] = []
            for val, gi, pi in pairs:
                if gi not in matched_g and pi not in matched_p:
                    matched_g.add(gi)
                    matched_p.add(pi)
                    ious.append(val)

            tp = len(matched_g)
            fn = len(gt_obbs) - tp
            unmatched_preds = [preds[i] for i in range(len(preds)) if i not in matched_p]
            fp = len(unmatched_preds)
            off_fp = sum(1 for p in unmatched_preds if not point_in_quad(tuple(p["obb"].mean(axis=0)), quad))

            for bname in ("overall", cam):
                buckets[bname]["object_frames"] += 1
                buckets[bname]["gt_objects"] += len(gt_obbs)
                buckets[bname]["tp"] += tp
                buckets[bname]["fp"] += fp
                buckets[bname]["off_belt_fp"] += off_fp
                buckets[bname]["fn"] += fn
                buckets[bname]["matched_ious"].extend(ious)

    summary: dict[str, Any] = {}
    for bname, b in buckets.items():
        tp, fp, fn = b["tp"], b["fp"], b["fn"]
        prec = tp / (tp + fp) if (tp + fp) > 0 else (1.0 if b["object_frames"] > 0 else 0.0)
        rec = tp / (tp + fn) if (tp + fn) > 0 else 0.0
        f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
        mean_iou = float(np.mean(b["matched_ious"])) if b["matched_ious"] else 0.0
        summary[bname] = {
            "empty_frames": b["empty_frames"],
            "empty_fp": b["empty_fp"],
            "empty_off_belt_fp": b["empty_off_belt_fp"],
            "object_frames": b["object_frames"],
            "gt_objects": b["gt_objects"],
            "tp": tp,
            "fp": fp,
            "off_belt_fp": b["off_belt_fp"],
            "fn": fn,
            "precision": round(prec, 4),
            "recall": round(rec, 4),
            "f1": round(f1, 4),
            "mean_iou": round(mean_iou, 4),
        }
    return {"summary": summary, "preds": per_item_preds}


def _eval_damaged_sanity(v2_model: Any, train_items: list[dict[str, Any]], cam2_quad: list[list[float]], seed: int = 123) -> dict[str, Any]:
    rng = random.Random(seed)
    sanity_dir = DATASET_DIR / "damaged_sanity"
    if sanity_dir.exists():
        shutil.rmtree(sanity_dir)
    sanity_dir.mkdir(parents=True, exist_ok=True)

    empty_train = [x for x in train_items if x["category"] == "empty"]
    bgs = [(x["camera_tag"], cv2.imread(str(REAL_CAPTURES_DIR / x["rel_path"]))) for x in empty_train]
    bgs = [(c, im) for c, im in bgs if im is not None]

    total_gt = 0
    detected_any = 0
    detected_cls1 = 0
    for idx in range(24):
        cam_tag, base_bg = rng.choice(bgs)
        cam_id = 1 if cam_tag == "cam1" else 2
        quad = cam2_quad if cam_id == 2 else (detect_green_belt_quad(base_bg) or [[20, 140], [620, 155], [620, 395], [20, 420]])
        scene = base_bg.copy()
        n_obj = rng.randint(1, 2)
        gt_boxes: list[np.ndarray] = []
        for _ in range(n_obj):
            if rng.random() < 0.5:
                raw_bgr, raw_mask = _make_synthetic_cylinder(rng, damaged=True)
            else:
                raw_bgr, raw_mask = _make_synthetic_box(rng, damaged=True)
            cut_bgr, cut_mask = _transform_cutout(raw_bgr, raw_mask, rng.uniform(-180, 180), rng.uniform(0.8, 1.1), cam_id, rng)
            cx, cy = _sample_point_in_quad(quad, rng, margin_x=45, margin_y=45, edge_clip=False)
            box = _paste_cutout_with_shadow(scene, cut_bgr, cut_mask, cx, cy, rng)
            if box is not None:
                gt_boxes.append(box)
        cv2.imwrite(str(sanity_dir / f"dmg_{idx:02d}.jpg"), scene)

        preds = _predict_obbs(v2_model, scene, conf=0.45, iou=0.45)
        for gbox in gt_boxes:
            total_gt += 1
            best_p = max(preds, key=lambda p: poly_iou(gbox, p["obb"]), default=None)
            if best_p is not None and poly_iou(gbox, best_p["obb"]) >= 0.5:
                detected_any += 1
                if best_p["class_id"] == 1:
                    detected_cls1 += 1

    return {
        "images": 24,
        "gt_damaged_objects": total_gt,
        "detected_any_class": detected_any,
        "detected_class1": detected_cls1,
        "recall_any": round(detected_any / max(1, total_gt), 4),
        "class1_accuracy": round(detected_cls1 / max(1, total_gt), 4),
    }


def _render_test_predictions_sheet(
    test_items: list[dict[str, Any]],
    v2_preds: dict[str, list[dict[str, Any]]],
    out_path: Path,
) -> None:
    tw, th = 400, 300
    cols, rows = 4, 4
    canvas = np.zeros((rows * th, cols * tw, 3), np.uint8)
    for idx, it in enumerate(test_items[:16]):
        img = cv2.imread(str(REAL_CAPTURES_DIR / it["rel_path"]))
        # GT thin yellow dashed
        for o in it["obbs"]:
            _draw_obb_poly(img, np.array(o["obb"], dtype=np.float32), (0, 235, 255), thickness=1, dashed=True)
        # v2 preds solid
        for p in v2_preds.get(it["id"], []):
            col = (0, 230, 0) if p["class_id"] == 0 else (0, 0, 255)
            lbl = f"{'ok' if p['class_id'] == 0 else 'dmg'} {p['conf']:.2f}"
            _draw_obb_poly(img, p["obb"], col, thickness=2, dashed=False, label=lbl)
        tile = cv2.resize(img, (tw, th))
        tag = f"{it['camera_tag']} {it['category']} (gt={len(it['obbs'])}, pred={len(v2_preds.get(it['id'], []))})"
        cv2.putText(tile, tag, (8, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 2, cv2.LINE_AA)
        r, c = divmod(idx, cols)
        canvas[r * th:(r + 1) * th, c * tw:(c + 1) * tw] = tile
    cv2.imwrite(str(out_path), canvas, [cv2.IMWRITE_JPEG_QUALITY, 90])


def _render_v1_vs_v2_compare(
    test_items: list[dict[str, Any]],
    v1_preds: dict[str, list[dict[str, Any]]],
    v2_preds: dict[str, list[dict[str, Any]]],
    out_path: Path,
) -> None:
    # Pick key test frames: cam2 empty, cam2 objects, cam1 empty, cam1 objects
    cam2_empty = [x for x in test_items if x["camera_tag"] == "cam2" and x["category"] == "empty"]
    cam2_obj = [x for x in test_items if x["camera_tag"] == "cam2" and x["category"] == "object"][:3]
    cam1_empty = [x for x in test_items if x["camera_tag"] == "cam1" and x["category"] == "empty"][:1]
    cam1_obj = [x for x in test_items if x["camera_tag"] == "cam1" and x["category"] == "object"][:3]
    selected = (cam2_empty + cam2_obj + cam1_empty + cam1_obj)[:8]

    tw, th = 420, 315
    canvas = np.zeros((len(selected) * th, 2 * tw, 3), np.uint8)
    for r, it in enumerate(selected):
        base = cv2.imread(str(REAL_CAPTURES_DIR / it["rel_path"]))
        for c_idx, (title, preds_map) in enumerate([("v1", v1_preds), ("v2", v2_preds)]):
            vis = base.copy()
            for o in it["obbs"]:
                _draw_obb_poly(vis, np.array(o["obb"], dtype=np.float32), (0, 235, 255), thickness=1, dashed=True)
            for p in preds_map.get(it["id"], []):
                col = (0, 230, 0) if p["class_id"] == 0 else (0, 0, 255)
                _draw_obb_poly(vis, p["obb"], col, thickness=2, label=f"{'ok' if p['class_id'] == 0 else 'dmg'} {p['conf']:.2f}")
            tile = cv2.resize(vis, (tw, th))
            cv2.putText(tile, f"{title} | {it['camera_tag']} {it['category']} ({it['id'][-6:]})", (8, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (255, 255, 255), 2, cv2.LINE_AA)
            canvas[r * th:(r + 1) * th, c_idx * tw:(c_idx + 1) * tw] = tile
    cv2.imwrite(str(out_path), canvas, [cv2.IMWRITE_JPEG_QUALITY, 90])


def evaluate_v1_vs_v2(yaml_path: Path, train_info: dict[str, Any], dataset_counts: dict[str, Any]) -> dict[str, Any]:
    from ultralytics import YOLO

    curated = json.loads(CURATED_LABELS_PATH.read_text(encoding="utf-8"))
    audit_rep = json.loads(AUDIT_REPORT_PATH.read_text(encoding="utf-8"))
    cam1_quad_default = audit_rep["belt_quad"]["cam1"]
    cam2_quad = audit_rep["belt_quad"]["cam2"]

    items = curated["items"]
    train_items = [x for x in items if x["split"] == "train"]
    val_items = [x for x in items if x["split"] == "val"]
    test_items = [x for x in items if x["split"] == "test"]

    v2_best_pt = Path(train_info["best_pt"])
    v1_model = YOLO(str(V1_BACKUP_WEIGHTS))
    v2_model = YOLO(str(v2_best_pt))

    v1_test_manual = _eval_split_manual(v1_model, test_items, cam1_quad_default, cam2_quad)
    v2_test_manual = _eval_split_manual(v2_model, test_items, cam1_quad_default, cam2_quad)
    v1_val_manual = _eval_split_manual(v1_model, val_items, cam1_quad_default, cam2_quad)
    v2_val_manual = _eval_split_manual(v2_model, val_items, cam1_quad_default, cam2_quad)

    def _ultra_val(model: Any, split: str) -> dict[str, float]:
        m = model.val(data=str(yaml_path), split=split, imgsz=640, conf=0.45, iou=0.45, device="mps", verbose=False)
        return {
            "mAP50": round(float(m.box.map50), 4),
            "mAP50_95": round(float(m.box.map), 4),
            "P": round(float(m.box.mp), 4),
            "R": round(float(m.box.mr), 4),
        }

    v1_ultra_test = _ultra_val(v1_model, "test")
    v2_ultra_test = _ultra_val(v2_model, "test")
    v1_ultra_val = _ultra_val(v1_model, "val")
    v2_ultra_val = _ultra_val(v2_model, "val")

    damaged_sanity = _eval_damaged_sanity(v2_model, train_items, cam2_quad)

    # Deployment gate
    v2_t = v2_test_manual["summary"]
    v1_t = v1_test_manual["summary"]
    gate_checks = {
        "zero_empty_fp_test": v2_t["overall"]["empty_fp"] == 0,
        "zero_off_belt_fp_cam2_test": (v2_t["cam2"]["off_belt_fp"] == 0 and v2_t["cam2"]["empty_off_belt_fp"] == 0),
        "recall_ge_095": v2_t["overall"]["recall"] >= 0.95,
        "precision_ge_095": v2_t["overall"]["precision"] >= 0.95,
        "ge_v1_recall": v2_t["overall"]["recall"] >= v1_t["overall"]["recall"],
        "ge_v1_precision": v2_t["overall"]["precision"] >= v1_t["overall"]["precision"],
        "ge_v1_map50": v2_ultra_test["mAP50"] >= v1_ultra_test["mAP50"],
        "ge_v1_map50_95": v2_ultra_test["mAP50_95"] >= v1_ultra_test["mAP50_95"],
    }
    deployed = all(gate_checks.values())
    if deployed:
        shutil.copy2(v2_best_pt, DEPLOY_WEIGHTS)

    _render_test_predictions_sheet(test_items, v2_test_manual["preds"], AUDIT_V2_DIR / "v2_test_predictions.jpg")
    _render_v1_vs_v2_compare(test_items, v1_test_manual["preds"], v2_test_manual["preds"], AUDIT_V2_DIR / "v1_vs_v2_compare.jpg")

    report = {
        "dataset_counts": dataset_counts,
        "training": train_info,
        "v1": {
            "weights": str(V1_BACKUP_WEIGHTS),
            "test_manual": v1_test_manual["summary"],
            "val_manual": v1_val_manual["summary"],
            "test_ultralytics": v1_ultra_test,
            "val_ultralytics": v1_ultra_val,
        },
        "v2": {
            "weights": str(v2_best_pt),
            "test_manual": v2_test_manual["summary"],
            "val_manual": v2_val_manual["summary"],
            "test_ultralytics": v2_ultra_test,
            "val_ultralytics": v2_ultra_val,
        },
        "damaged_sanity": damaged_sanity,
        "deployment_gate": gate_checks,
        "deployed": deployed,
        "deployed_path": str(DEPLOY_WEIGHTS) if deployed else None,
    }
    report_path = AUDIT_V2_DIR / "v2_eval_report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Build curated v2 parcel locator dataset, train, and evaluate v1 vs v2.")
    parser.add_argument("--skip-generate", action="store_true")
    parser.add_argument("--skip-train", action="store_true")
    args = parser.parse_args()

    yaml_path = DATASET_DIR / "data.yaml"
    if not args.skip_generate:
        dataset_counts = build_v2_dataset(seed=42)
    else:
        dataset_counts = {"skipped_generate": True}

    if not args.skip_train:
        train_info = train_v2(yaml_path)
    else:
        train_info = {"best_pt": str(TRAIN_RUN_PROJECT / TRAIN_RUN_NAME / "weights" / "best.pt")}

    evaluate_v1_vs_v2(yaml_path, train_info, dataset_counts)


if __name__ == "__main__":
    main()
