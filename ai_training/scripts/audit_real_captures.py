"""Audit and dual cross-check auto-labeling for real conveyor captures.

Inspects all frames in `ai_training/real_captures/manifest.json`:
1. Computes per-camera median empty frames and detects green belt quads.
2. Audits empty frames for foreground anomalies, YOLO detections, blur, and intrusions.
3. Runs dual cross-check (YOLO-OBB + shadow-free BeltVision) on all object frames.
4. Renders contact sheets and writes `runs/audit_v2/audit_report.json`.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Any

import cv2
import numpy as np

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from test_server.belt_detection import (  # noqa: E402
    BeltVision,
    ParcelOBBLocator,
    detect_green_belt_quad,
)

CAPTURES_DIR = ROOT_DIR / "ai_training" / "real_captures"
MANIFEST_PATH = CAPTURES_DIR / "manifest.json"
OUT_DIR = ROOT_DIR / "runs" / "audit_v2"

TILE_W = 320
TILE_H = 240
COLS = 4
ROWS = 4
PER_SHEET = COLS * ROWS


def compute_blur_score(image: np.ndarray) -> float:
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    return round(float(cv2.Laplacian(gray, cv2.CV_64F).var()), 2)


def poly_iou(pts_a: list[list[float]], pts_b: list[list[float]], shape: tuple[int, int]) -> float:
    """Compute exact polygon IoU between two 4-corner OBBs."""
    h, w = shape
    a = np.rint(np.asarray(pts_a, dtype=np.float32)).astype(np.int32)
    b = np.rint(np.asarray(pts_b, dtype=np.float32)).astype(np.int32)
    x1 = max(0, int(min(a[:, 0].min(), b[:, 0].min())))
    y1 = max(0, int(min(a[:, 1].min(), b[:, 1].min())))
    x2 = min(w, int(max(a[:, 0].max(), b[:, 0].max())) + 1)
    y2 = min(h, int(max(a[:, 1].max(), b[:, 1].max())) + 1)
    if x2 <= x1 or y2 <= y1:
        return 0.0
    rw, rh = x2 - x1, y2 - y1
    ma = np.zeros((rh, rw), dtype=np.uint8)
    mb = np.zeros((rh, rw), dtype=np.uint8)
    cv2.fillConvexPoly(ma, a - np.array([x1, y1], dtype=np.int32), 1)
    cv2.fillConvexPoly(mb, b - np.array([x1, y1], dtype=np.int32), 1)
    inter = int(np.count_nonzero(ma & mb))
    if inter == 0:
        return 0.0
    union = int(np.count_nonzero(ma | mb))
    return float(inter) / float(union) if union > 0 else 0.0


def poly_overlap_ratio(inner_pts: list[list[float]], outer_pts: list[list[float]], shape: tuple[int, int]) -> float:
    """Fraction of inner_pts area that lies inside outer_pts."""
    h, w = shape
    a = np.rint(np.asarray(inner_pts, dtype=np.float32)).astype(np.int32)
    b = np.rint(np.asarray(outer_pts, dtype=np.float32)).astype(np.int32)
    x1 = max(0, int(min(a[:, 0].min(), b[:, 0].min())))
    y1 = max(0, int(min(a[:, 1].min(), b[:, 1].min())))
    x2 = min(w, int(max(a[:, 0].max(), b[:, 0].max())) + 1)
    y2 = min(h, int(max(a[:, 1].max(), b[:, 1].max())) + 1)
    if x2 <= x1 or y2 <= y1:
        return 0.0
    rw, rh = x2 - x1, y2 - y1
    ma = np.zeros((rh, rw), dtype=np.uint8)
    mb = np.zeros((rh, rw), dtype=np.uint8)
    cv2.fillConvexPoly(ma, a - np.array([x1, y1], dtype=np.int32), 1)
    cv2.fillConvexPoly(mb, b - np.array([x1, y1], dtype=np.int32), 1)
    area_a = int(np.count_nonzero(ma))
    if area_a == 0:
        return 0.0
    inter = int(np.count_nonzero(ma & mb))
    return float(inter) / float(area_a)


def check_hand_or_intrusion(
    image: np.ndarray,
    fg_mask: np.ndarray,
    belt_quad: list[list[float]],
    belt_mask: np.ndarray,
    motion_mask: np.ndarray | None = None,
) -> list[str]:
    """Detect giant blobs, rail/edge intrusions, or suspected hand/arm presence."""
    flags: list[str] = []
    h, w = image.shape[:2]
    belt_area = max(1, int(np.count_nonzero(belt_mask)))
    fg_area = int(np.count_nonzero(fg_mask))

    if fg_area > 0.38 * belt_area:
        flags.append("giant_blob")

    quad_arr = np.asarray(belt_quad, dtype=np.float32)
    belt_top_y = float(min(quad_arr[0][1], quad_arr[1][1]))
    belt_bot_y = float(max(quad_arr[2][1], quad_arr[3][1]))
    belt_h = max(1.0, belt_bot_y - belt_top_y)

    contours, _ = cv2.findContours(fg_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    ycrcb = cv2.cvtColor(image, cv2.COLOR_BGR2YCrCb)
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    skin_mask = (
        (ycrcb[:, :, 0] > 75)
        & (ycrcb[:, :, 1] >= 135)
        & (ycrcb[:, :, 1] <= 173)
        & (ycrcb[:, :, 2] >= 80)
        & (ycrcb[:, :, 2] <= 125)
        & (hsv[:, :, 0] <= 22)
        & (hsv[:, :, 1] >= 35)
        & (hsv[:, :, 1] <= 170)
    )

    for cnt in contours:
        area = cv2.contourArea(cnt)
        if area < 250:
            continue
        x, y, bw, bh = cv2.boundingRect(cnt)
        touches_frame_edge = x <= 3 or y <= 3 or (x + bw) >= (w - 3) or (y + bh) >= (h - 3)
        way_outside_rail = (y < belt_top_y - 0.18 * belt_h) or ((y + bh) > belt_bot_y + 0.18 * belt_h)

        if area > 0.38 * belt_area and "giant_blob" not in flags:
            flags.append("giant_blob")

        if way_outside_rail and area > 0.12 * belt_area:
            if "rail_or_edge_intrusion" not in flags:
                flags.append("rail_or_edge_intrusion")

        cnt_mask = np.zeros((h, w), dtype=np.uint8)
        cv2.drawContours(cnt_mask, [cnt], 0, 1, cv2.FILLED)
        cnt_px = max(1, int(np.count_nonzero(cnt_mask)))
        skin_ratio = float(np.count_nonzero((cnt_mask > 0) & skin_mask)) / float(cnt_px)
        if skin_ratio > 0.30 and (touches_frame_edge or way_outside_rail or area > 0.10 * belt_area):
            if "suspected_hand_or_arm" not in flags:
                flags.append("suspected_hand_or_arm")

    # On fixed-mount cameras, check changed/moving pixels near the belt overhang for hands/fingers
    if motion_mask is not None:
        dilated_belt = cv2.dilate(belt_mask, np.ones((55, 55), np.uint8))
        moving_skin = (skin_mask & (motion_mask > 0) & (dilated_belt > 0)).astype(np.uint8)
        moving_skin = cv2.morphologyEx(moving_skin, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
        n_lbl, _, stats, _ = cv2.connectedComponentsWithStats(moving_skin, connectivity=8)
        for lbl in range(1, n_lbl):
            if stats[lbl, cv2.CC_STAT_AREA] > 650 and stats[lbl, cv2.CC_STAT_HEIGHT] >= 22:
                if "suspected_hand_or_arm" not in flags:
                    flags.append("suspected_hand_or_arm")
                break

    return flags


def green_belt_fg_locate(image: np.ndarray, belt_quad: list[list[float]]) -> tuple[dict[str, Any], np.ndarray]:
    """Fallback foreground detector for moving-camera frames using green belt color."""
    h, w = image.shape[:2]
    bmask = np.zeros((h, w), dtype=np.uint8)
    cv2.fillConvexPoly(bmask, np.rint(np.asarray(belt_quad, dtype=np.float32)).astype(np.int32), 1)
    # Inset slightly to avoid picking up thin rail/wood strips along the quad boundary
    bmask_inner = cv2.erode(bmask, np.ones((7, 15), np.uint8))
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    is_green = (
        (hsv[:, :, 0] >= 45)
        & (hsv[:, :, 0] <= 110)
        & (hsv[:, :, 1] >= 18)
        & (hsv[:, :, 2] >= 20)
        & (lab[:, :, 1] <= 127)
    )
    fg = ((~is_green) & (bmask_inner > 0)).astype(np.uint8)
    k_open = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
    k_close = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
    fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, k_open)
    fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, k_close, iterations=2)

    belt_area = max(1, int(np.count_nonzero(bmask)))
    min_area = max(300.0, belt_area * 0.012)
    contours, _ = cv2.findContours(fg, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    objects: list[dict[str, Any]] = []
    for cnt in contours:
        area = float(cv2.contourArea(cnt))
        if area < min_area:
            continue
        x, y, bw, bh = cv2.boundingRect(cnt)
        # Ignore thin wood/rail slivers along the far left/right border
        if bw < 28 and (x <= 14 or (x + bw) >= (w - 14)) and area < 0.04 * belt_area:
            continue
        rect = cv2.minAreaRect(cnt)
        box = cv2.boxPoints(rect)
        obb = [[round(float(px), 1), round(float(py), 1)] for px, py in box]
        m = cv2.moments(cnt)
        cx = m["m10"] / m["m00"] if m["m00"] > 1e-6 else x + bw / 2.0
        cy = m["m01"] / m["m00"] if m["m00"] > 1e-6 else y + bh / 2.0
        objects.append({
            "status": "located",
            "partial": False,
            "center_px": [float(cx), float(cy)],
            "bbox": [int(x), int(y), int(x + bw), int(y + bh)],
            "obb": obb,
            "area": round(area, 1),
            "detector": "green_belt_fg",
        })
    objects.sort(key=lambda o: (o["center_px"][0], o["center_px"][1]))
    for idx, o in enumerate(objects):
        o["index"] = idx
    return {"status": "located" if objects else "empty", "objects": objects}, fg


def draw_dashed_rect(img: np.ndarray, bbox: list[int], color: tuple[int, int, int], thickness: int = 2) -> None:
    x1, y1, x2, y2 = bbox
    dash = 8
    for (p1, p2) in [((x1, y1), (x2, y1)), ((x2, y1), (x2, y2)), ((x2, y2), (x1, y2)), ((x1, y2), (x1, y1))]:
        dist = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
        if dist < 1:
            continue
        steps = max(1, int(dist / dash))
        for i in range(0, steps, 2):
            t0 = i / steps
            t1 = min(1.0, (i + 1) / steps)
            q1 = (int(round(p1[0] + (p2[0] - p1[0]) * t0)), int(round(p1[1] + (p2[1] - p1[1]) * t0)))
            q2 = (int(round(p1[0] + (p2[0] - p1[0]) * t1)), int(round(p1[1] + (p2[1] - p1[1]) * t1)))
            cv2.line(img, q1, q2, color, thickness, cv2.LINE_AA)


def draw_obb(img: np.ndarray, obb: list[list[float]], color: tuple[int, int, int], thickness: int = 2) -> None:
    pts = np.rint(np.asarray(obb, dtype=np.float32)).astype(np.int32).reshape((-1, 1, 2))
    cv2.polylines(img, [pts], isClosed=True, color=color, thickness=thickness, lineType=cv2.LINE_AA)


def render_tile(
    image: np.ndarray,
    belt_quad: list[list[float]] | None,
    yolo_objs: list[dict[str, Any]],
    bg_objs: list[dict[str, Any]],
    proposed_obbs: list[dict[str, Any]],
    title: str,
    is_flagged: bool,
) -> np.ndarray:
    vis = image.copy()
    if belt_quad is not None:
        q = np.rint(np.asarray(belt_quad, dtype=np.float32)).astype(np.int32).reshape((-1, 1, 2))
        cv2.polylines(vis, [q], isClosed=True, color=(180, 180, 180), thickness=1, lineType=cv2.LINE_AA)

    # Cyan for YOLO OBBs
    for obj in yolo_objs:
        draw_obb(vis, obj["obb"], (255, 255, 0), thickness=2)

    # Yellow dashed for Method B BG bboxes
    for obj in bg_objs:
        draw_dashed_rect(vis, obj["bbox"], (0, 255, 255), thickness=2)

    # Green for proposed OBBs
    for prop in proposed_obbs:
        draw_obb(vis, prop["obb"], (0, 255, 0), thickness=2)

    tile = cv2.resize(vis, (TILE_W, TILE_H), interpolation=cv2.INTER_AREA)

    # Header bar
    header_color = (0, 0, 170) if is_flagged else (30, 30, 30)
    cv2.rectangle(tile, (0, 0), (TILE_W, 22), header_color, cv2.FILLED)
    cv2.putText(
        tile,
        title[:48],
        (4, 15),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.38,
        (255, 255, 255),
        1,
        cv2.LINE_AA,
    )
    if is_flagged:
        cv2.rectangle(tile, (0, 0), (TILE_W - 1, TILE_H - 1), (0, 0, 255), 2)
    return tile


def save_contact_sheets(tiles: list[np.ndarray], prefix: str, single_sheet: bool = False) -> list[str]:
    if not tiles:
        return []
    saved: list[str] = []
    if single_sheet:
        rows = math.ceil(len(tiles) / COLS)
        canvas = np.zeros((rows * TILE_H, COLS * TILE_W, 3), dtype=np.uint8)
        for i, tile in enumerate(tiles):
            r, c = divmod(i, COLS)
            canvas[r * TILE_H : (r + 1) * TILE_H, c * TILE_W : (c + 1) * TILE_W] = tile
        out_path = OUT_DIR / f"{prefix}.jpg"
        cv2.imwrite(str(out_path), canvas, [cv2.IMWRITE_JPEG_QUALITY, 92])
        saved.append(str(out_path))
        return saved

    num_sheets = math.ceil(len(tiles) / PER_SHEET)
    for s_idx in range(num_sheets):
        chunk = tiles[s_idx * PER_SHEET : (s_idx + 1) * PER_SHEET]
        rows = math.ceil(len(chunk) / COLS)
        canvas = np.zeros((rows * TILE_H, COLS * TILE_W, 3), dtype=np.uint8)
        for i, tile in enumerate(chunk):
            r, c = divmod(i, COLS)
            canvas[r * TILE_H : (r + 1) * TILE_H, c * TILE_W : (c + 1) * TILE_W] = tile
        out_path = OUT_DIR / f"{prefix}_{s_idx + 1}.jpg"
        cv2.imwrite(str(out_path), canvas, [cv2.IMWRITE_JPEG_QUALITY, 92])
        saved.append(str(out_path))
    return saved


def fuse_detections(
    yolo_objs: list[dict[str, Any]],
    bg_objs: list[dict[str, Any]],
    bg_status: str,
    shape: tuple[int, int],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Compare YOLO-OBB and BG subtraction, propose clean OBBs, and emit flags."""
    flags: list[str] = []
    proposed: list[dict[str, Any]] = []

    if bg_status == "scene_changed":
        flags.append("scene_changed")

    n_y = len(yolo_objs)
    n_b = len(bg_objs)

    if n_y == 0 and n_b == 0:
        flags.append("zero_detections")
        return proposed, flags

    if n_y != n_b:
        flags.append("count_mismatch")

    # Compute IoU matrix
    iou_mat = np.zeros((n_y, n_b), dtype=np.float32)
    for i, yo in enumerate(yolo_objs):
        for j, bo in enumerate(bg_objs):
            iou_mat[i, j] = poly_iou(yo["obb"], bo["obb"], shape)

    # Check if BG merged 2+ YOLO boxes into 1 BG contour
    used_yolo: set[int] = set()
    used_bg: set[int] = set()

    for j, bo in enumerate(bg_objs):
        contained_y = [
            i for i, yo in enumerate(yolo_objs)
            if poly_overlap_ratio(yo["obb"], bo["obb"], shape) >= 0.60
        ]
        if len(contained_y) >= 2:
            # YOLO split touching parcels that BG merged
            for i in contained_y:
                proposed.append({"cls": 0, "obb": yolo_objs[i]["obb"], "source": "yolo_split"})
                used_yolo.add(i)
            used_bg.add(j)

    # Greedy 1-to-1 matching for remaining
    pairs: list[tuple[float, int, int]] = []
    for i in range(n_y):
        if i in used_yolo:
            continue
        for j in range(n_b):
            if j in used_bg:
                continue
            pairs.append((float(iou_mat[i, j]), i, j))
    pairs.sort(reverse=True)

    for iou_val, i, j in pairs:
        if i in used_yolo or j in used_bg:
            continue
        if iou_val >= 0.45:
            proposed.append({"cls": 0, "obb": bg_objs[j]["obb"], "source": "bg_agreed", "iou": round(iou_val, 3)})
            used_yolo.add(i)
            used_bg.add(j)
        elif iou_val > 0.05:
            flags.append("low_iou")
            proposed.append({"cls": 0, "obb": yolo_objs[i]["obb"], "source": "yolo_low_iou", "iou": round(iou_val, 3)})
            used_yolo.add(i)
            used_bg.add(j)

    # Unmatched YOLO
    for i in range(n_y):
        if i not in used_yolo:
            proposed.append({"cls": 0, "obb": yolo_objs[i]["obb"], "source": "yolo_only"})

    # Unmatched BG
    for j in range(n_b):
        if j not in used_bg:
            proposed.append({"cls": 0, "obb": bg_objs[j]["obb"], "source": "bg_only"})

    # Deduplicate flags preserving order
    dedup_flags = list(dict.fromkeys(flags))
    return proposed, dedup_flags


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    manifest: list[dict[str, Any]] = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    yolo = ParcelOBBLocator.default()
    if not yolo.available:
        raise RuntimeError(f"YOLO weights not found at {yolo.weights_path}")

    cameras = sorted({item["camera_tag"] for item in manifest})
    belt_quads: dict[str, list[list[float]]] = {}
    belt_masks: dict[str, np.ndarray] = {}
    median_empties: dict[str, np.ndarray] = {}
    cam_is_moving: dict[str, bool] = {}
    empty_imgs_by_cam: dict[str, list[np.ndarray]] = {}

    # 1. Per-camera empty belt reference
    empty_items_by_cam: dict[str, list[dict[str, Any]]] = {
        cam: [it for it in manifest if it["camera_tag"] == cam and it["category"] == "empty"]
        for cam in cameras
    }

    for cam in cameras:
        imgs = []
        for it in empty_items_by_cam[cam]:
            p = CAPTURES_DIR / it["rel_path"]
            img = cv2.imread(str(p))
            if img is None:
                raise RuntimeError(f"Failed to read {p}")
            imgs.append(img)
        empty_imgs_by_cam[cam] = imgs
        med = np.median(np.stack(imgs, axis=0), axis=0).astype(np.uint8)
        mean_l1 = float(np.mean([np.mean(np.abs(im.astype(np.float32) - med.astype(np.float32))) for im in imgs]))
        cam_is_moving[cam] = mean_l1 > 12.0

        quad = detect_green_belt_quad(med)
        if quad is None:
            for img in imgs:
                quad = detect_green_belt_quad(img)
                if quad is not None:
                    break
        if quad is None:
            raise RuntimeError(f"Could not detect green belt quad for {cam}")

        belt_quads[cam] = quad
        h, w = med.shape[:2]
        bmask = np.zeros((h, w), dtype=np.uint8)
        cv2.fillConvexPoly(bmask, np.rint(np.asarray(quad, dtype=np.float32)).astype(np.int32), 1)
        belt_masks[cam] = bmask
        median_empties[cam] = med

    # Audit empty frames against initial median + YOLO; if any are flagged, recompute clean median
    audit_items: list[dict[str, Any]] = []
    empty_tiles_by_cam: dict[str, list[np.ndarray]] = {cam: [] for cam in cameras}
    flagged_tiles: list[np.ndarray] = []

    for cam in cameras:
        is_moving = cam_is_moving[cam]
        bv_init = None if is_moving else BeltVision(median_empties[cam], belt_quads[cam], allow_overhang=True)
        clean_imgs: list[np.ndarray] = []
        cam_empty_results: list[tuple[dict[str, Any], np.ndarray, list[list[float]], dict[str, Any], dict[str, Any], list[str], float]] = []

        for idx, it in enumerate(empty_items_by_cam[cam]):
            img = empty_imgs_by_cam[cam][idx]
            h, w = img.shape[:2]
            blur = compute_blur_score(img)
            frame_quad = (detect_green_belt_quad(img) or belt_quads[cam]) if is_moving else belt_quads[cam]
            frame_bmask = np.zeros((h, w), dtype=np.uint8)
            cv2.fillConvexPoly(frame_bmask, np.rint(np.asarray(frame_quad, dtype=np.float32)).astype(np.int32), 1)

            if is_moving:
                bg_res, fg_mask = green_belt_fg_locate(img, frame_quad)
                scene_changed = False
                motion_mask = None
            else:
                assert bv_init is not None
                fg_mask, scene_changed = bv_init._foreground_mask(img)
                bg_res = bv_init.locate(img, allow_multiple=True)
                diff_med = np.max(np.abs(img.astype(np.float32) - median_empties[cam].astype(np.float32)), axis=2)
                motion_mask = (diff_med >= 45).astype(np.uint8)

            yolo_res = yolo.locate(img, quad=frame_quad, conf=0.25, allow_multiple=True)

            flags: list[str] = []
            if blur < 25.0:
                flags.append("extreme_blur")
            if scene_changed or bg_res.get("status") == "scene_changed":
                flags.append("scene_changed")
            bg_objs = bg_res.get("objects", [])
            yolo_objs = yolo_res.get("objects", [])
            if bg_objs:
                flags.append("empty_has_bg_fg")
            if yolo_objs:
                flags.append("empty_has_yolo_obj")

            fg_ratio = float(np.count_nonzero(fg_mask & frame_bmask)) / max(1, int(np.count_nonzero(frame_bmask)))
            if fg_ratio > 0.03 and "empty_has_bg_fg" not in flags:
                flags.append("empty_fg_diff")

            intrusion_flags = check_hand_or_intrusion(img, fg_mask, frame_quad, frame_bmask, motion_mask=motion_mask)
            flags.extend([f for f in intrusion_flags if f not in flags])

            if not flags:
                clean_imgs.append(img)
            cam_empty_results.append((it, img, frame_quad, yolo_res, bg_res, flags, blur))

        # Recompute clean median if we have clean frames and some were dropped
        if clean_imgs and len(clean_imgs) < len(empty_items_by_cam[cam]):
            clean_med = np.median(np.stack(clean_imgs, axis=0), axis=0).astype(np.uint8)
            median_empties[cam] = clean_med
        cv2.imwrite(str(OUT_DIR / f"median_{cam}_empty.jpg"), median_empties[cam], [cv2.IMWRITE_JPEG_QUALITY, 95])

        for idx, (it, img, frame_quad, yolo_res, bg_res, flags, blur) in enumerate(cam_empty_results):
            yolo_objs = yolo_res.get("objects", [])
            bg_objs = bg_res.get("objects", [])
            is_flagged = len(flags) > 0
            rec_action = "drop" if is_flagged else "keep"
            id_suffix = it["id"][-6:]
            status_str = ",".join(flags) if flags else "CLEAN"
            title = f"#{idx+1} {cam} {id_suffix} | n={len(yolo_objs)}/{len(bg_objs)} | {status_str}"
            tile = render_tile(img, frame_quad, yolo_objs, bg_objs, [], title, is_flagged)
            empty_tiles_by_cam[cam].append(tile)
            if is_flagged:
                flagged_tiles.append(tile)

            audit_items.append({
                "id": it["id"],
                "rel_path": it["rel_path"],
                "camera_tag": cam,
                "category": "empty",
                "blur_score": blur,
                "flags": flags,
                "yolo_objects": yolo_objs,
                "bg_objects": bg_objs,
                "proposed_obbs": [],
                "recommended_action": rec_action,
            })

    # 2. Dual cross-check auto-labeling on all objects/ frames
    object_tiles_by_cam: dict[str, list[np.ndarray]] = {cam: [] for cam in cameras}
    bv_by_cam = {
        cam: BeltVision(median_empties[cam], belt_quads[cam], allow_overhang=True)
        for cam in cameras
        if not cam_is_moving[cam]
    }

    for cam in cameras:
        is_moving = cam_is_moving[cam]
        cam_obj_items = [it for it in manifest if it["camera_tag"] == cam and it["category"] == "object"]
        for idx, it in enumerate(cam_obj_items):
            img = cv2.imread(str(CAPTURES_DIR / it["rel_path"]))
            h, w = img.shape[:2]
            blur = compute_blur_score(img)
            frame_quad = (detect_green_belt_quad(img) or belt_quads[cam]) if is_moving else belt_quads[cam]
            frame_bmask = np.zeros((h, w), dtype=np.uint8)
            cv2.fillConvexPoly(frame_bmask, np.rint(np.asarray(frame_quad, dtype=np.float32)).astype(np.int32), 1)

            if is_moving:
                bg_res, fg_mask = green_belt_fg_locate(img, frame_quad)
                motion_mask = None
            else:
                bv = bv_by_cam[cam]
                fg_mask, _ = bv._foreground_mask(img)
                bg_res = bv.locate(img, allow_multiple=True)
                raw_d = img.astype(np.float32) - median_empties[cam].astype(np.float32)
                shift = np.clip(np.median(raw_d[::4, ::4][frame_bmask[::4, ::4] != 0], axis=0), -26, 26)
                diff_med = np.max(np.abs(raw_d - shift), axis=2)
                motion_mask = (diff_med >= 55).astype(np.uint8)

            yolo_res = yolo.locate(img, quad=frame_quad, conf=0.25, allow_multiple=True)

            yolo_objs = yolo_res.get("objects", [])
            bg_objs = bg_res.get("objects", [])
            bg_status = str(bg_res.get("status", ""))

            proposed_obbs, flags = fuse_detections(yolo_objs, bg_objs, bg_status, (h, w))
            if is_moving:
                q_arr = np.asarray(frame_quad, dtype=np.float32)
                q_span_x = float(q_arr[:, 0].max() - q_arr[:, 0].min())
                if q_span_x < 0.72 * w:
                    flags.append("belt_occluded_by_hand_or_edge")
            if blur < 25.0:
                flags.append("extreme_blur")
            intrusion_flags = check_hand_or_intrusion(img, fg_mask, frame_quad, frame_bmask, motion_mask=motion_mask)
            for f in intrusion_flags:
                if f not in flags:
                    flags.append(f)

            is_flagged = len(flags) > 0
            if not is_flagged:
                rec_action = "keep"
            elif any(f in flags for f in ("suspected_hand_or_arm", "scene_changed", "extreme_blur", "zero_detections")):
                rec_action = "drop"
            else:
                rec_action = "review"

            id_suffix = it["id"][-6:]
            status_str = ",".join(flags) if flags else "OK"
            title = f"#{idx+1} {cam} {id_suffix} | n={len(proposed_obbs)} | {status_str}"
            tile = render_tile(img, frame_quad, yolo_objs, bg_objs, proposed_obbs, title, is_flagged)
            object_tiles_by_cam[cam].append(tile)
            if is_flagged:
                flagged_tiles.append(tile)

            audit_items.append({
                "id": it["id"],
                "rel_path": it["rel_path"],
                "camera_tag": cam,
                "category": "object",
                "blur_score": blur,
                "flags": flags,
                "yolo_objects": yolo_objs,
                "bg_objects": bg_objs,
                "proposed_obbs": proposed_obbs,
                "recommended_action": rec_action,
            })

    # 3. Render contact sheets
    generated_sheets: list[str] = []
    for cam in cameras:
        generated_sheets.extend(save_contact_sheets(empty_tiles_by_cam[cam], f"empty_{cam}_sheet"))
    for cam in cameras:
        generated_sheets.extend(save_contact_sheets(object_tiles_by_cam[cam], f"objects_{cam}_sheet"))
    generated_sheets.extend(save_contact_sheets(flagged_tiles, "flagged_sheet", single_sheet=True))

    # 4. Write audit_report.json
    empty_items = [x for x in audit_items if x["category"] == "empty"]
    obj_items = [x for x in audit_items if x["category"] == "object"]
    summary = {
        "total": len(audit_items),
        "clean_empty": sum(1 for x in empty_items if not x["flags"]),
        "flagged_empty": sum(1 for x in empty_items if x["flags"]),
        "clean_objects": sum(1 for x in obj_items if not x["flags"]),
        "flagged_objects": sum(1 for x in obj_items if x["flags"]),
        "by_camera": {
            cam: {
                "clean_empty": sum(1 for x in empty_items if x["camera_tag"] == cam and not x["flags"]),
                "flagged_empty": sum(1 for x in empty_items if x["camera_tag"] == cam and x["flags"]),
                "clean_objects": sum(1 for x in obj_items if x["camera_tag"] == cam and not x["flags"]),
                "flagged_objects": sum(1 for x in obj_items if x["camera_tag"] == cam and x["flags"]),
            }
            for cam in cameras
        },
    }

    report = {
        "belt_quad": belt_quads,
        "summary": summary,
        "generated_sheets": generated_sheets,
        "items": audit_items,
    }
    report_path = OUT_DIR / "audit_report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    print("SUMMARY:", json.dumps(summary, indent=2))
    print("SHEETS:", json.dumps(generated_sheets, indent=2))
    print("REPORT:", str(report_path))


if __name__ == "__main__":
    main()
