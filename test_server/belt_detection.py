"""Shadow-invariant background subtraction and YOLO-OBB localization on the conveyor."""

from __future__ import annotations

import logging
import math
from pathlib import Path
from typing import Any

import cv2
import numpy as np

logger = logging.getLogger(__name__)

DEFAULT_PARCEL_WEIGHTS = (
    Path(__file__).resolve().parent.parent / "ai_training" / "weights" / "parcel_locator_obb.pt"
)


def _order_quad_points(pts: np.ndarray) -> list[list[float]]:
    """Order 4 points clockwise starting from top-left: TL, TR, BR, BL."""
    s = pts.sum(axis=1)
    d = np.diff(pts, axis=1).ravel()
    ordered = np.array(
        [
            pts[int(np.argmin(s))],
            pts[int(np.argmin(d))],
            pts[int(np.argmax(s))],
            pts[int(np.argmax(d))],
        ],
        dtype=np.float32,
    )
    return [[round(float(x), 1), round(float(y), 1)] for x, y in ordered]


def detect_green_belt_quad(image: np.ndarray) -> list[list[float]] | None:
    """Auto-detect a green conveyor belt polygon from an empty frame (both USB cams).

    Returns None when the frame is synthetic/uniform (>88% green) or lacks a clear belt (<15%).
    """
    if image is None or image.ndim != 3:
        return None
    h, w = image.shape[:2]
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    green = (
        (hsv[:, :, 0] >= 55)
        & (hsv[:, :, 0] <= 105)
        & (hsv[:, :, 1] >= 35)
        & (hsv[:, :, 2] >= 25)
        & (lab[:, :, 1] <= 122)
    ).astype(np.uint8) * 255

    raw_ratio = float(cv2.countNonZero(green)) / max(1, w * h)
    if raw_ratio < 0.14 or raw_ratio > 0.88:
        return None

    k_close = cv2.getStructuringElement(cv2.MORPH_RECT, (35, 11))
    k_open = cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9))
    mask = cv2.morphologyEx(green, cv2.MORPH_CLOSE, k_close, iterations=2)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, k_open)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    largest = max(contours, key=cv2.contourArea)
    area_ratio = cv2.contourArea(largest) / max(1, w * h)
    if area_ratio < 0.15 or area_ratio > 0.88:
        return None

    clean = np.zeros((h, w), np.uint8)
    cv2.drawContours(clean, [largest], 0, 1, cv2.FILLED)
    col_sums = clean.sum(axis=0)
    max_span = int(col_sums.max())
    if max_span < max(24, h * 0.15):
        return None
    valid_cols = np.where(col_sums >= max_span * 0.70)[0]
    if len(valid_cols) < 20:
        return None

    x_left = int(valid_cols[0])
    x_right = int(valid_cols[-1])
    xs = valid_cols[:: max(1, len(valid_cols) // 80)]
    y_tops = []
    y_bots = []
    for x in xs:
        ys = np.where(clean[:, x] > 0)[0]
        if len(ys):
            y_tops.append(int(ys[0]))
            y_bots.append(int(ys[-1]))
    if len(y_tops) < 6:
        return None

    pts_top = np.column_stack([xs[: len(y_tops)], y_tops]).astype(np.float32)
    pts_bot = np.column_stack([xs[: len(y_bots)], y_bots]).astype(np.float32)
    vx_t, vy_t, x0_t, y0_t = cv2.fitLine(pts_top, cv2.DIST_HUBER, 0, 0.01, 0.01).ravel()
    vx_b, vy_b, x0_b, y0_b = cv2.fitLine(pts_bot, cv2.DIST_HUBER, 0, 0.01, 0.01).ravel()

    def eval_y(vx: float, vy: float, x0: float, y0: float, x: float) -> float:
        denom = vx if abs(vx) > 1e-6 else 1e-6
        return float(y0 + (x - x0) * (vy / denom))

    inset = 4.0
    tl = [max(2.0, float(x_left)), max(2.0, min(h - 3.0, eval_y(vx_t, vy_t, x0_t, y0_t, x_left) + inset))]
    tr = [min(w - 3.0, float(x_right)), max(2.0, min(h - 3.0, eval_y(vx_t, vy_t, x0_t, y0_t, x_right) + inset))]
    br = [min(w - 3.0, float(x_right)), max(2.0, min(h - 3.0, eval_y(vx_b, vy_b, x0_b, y0_b, x_right) - inset))]
    bl = [max(2.0, float(x_left)), max(2.0, min(h - 3.0, eval_y(vx_b, vy_b, x0_b, y0_b, x_left) - inset))]
    quad = np.float32([tl, tr, br, bl])
    if not cv2.isContourConvex(quad) or cv2.contourArea(quad) < 400:
        return None
    return [[round(float(p[0]), 1), round(float(p[1]), 1)] for p in quad]


def _contour_obb(contour: np.ndarray) -> tuple[list[list[float]], float]:
    """Compute 4 OBB corners and normalized major-axis angle in [-90, 90) degrees."""
    rect = cv2.minAreaRect(contour)
    (rw, rh) = rect[1]
    angle = float(rect[2])
    if rw < rh:
        angle += 90.0
    while angle >= 90.0:
        angle -= 180.0
    while angle < -90.0:
        angle += 180.0
    box = cv2.boxPoints(rect)
    obb = [[round(float(x), 1), round(float(y), 1)] for x, y in box]
    return obb, round(angle, 1)


def _bright_top_center(
    image: np.ndarray,
    contour: np.ndarray,
    kernel: np.ndarray,
    min_area: float,
    area: float,
) -> tuple[list[float] | None, list[list[int]] | None]:
    """Opportunistically find a bright lid/label top face inside a parcel contour."""
    x, y, w, h = cv2.boundingRect(contour)
    if w < 12 or h < 12:
        return None, None
    roi = image[y : y + h, x : x + w]
    local_mask = np.zeros((h, w), np.uint8)
    shifted = contour - np.array([[[x, y]]], dtype=contour.dtype)
    cv2.drawContours(local_mask, [shifted], 0, 255, cv2.FILLED)
    lightness = cv2.cvtColor(roi, cv2.COLOR_BGR2LAB)[:, :, 0]
    light = cv2.bitwise_and(cv2.inRange(lightness, 185, 255), local_mask)
    light = cv2.morphologyEx(light, cv2.MORPH_CLOSE, kernel, iterations=2)
    light = cv2.morphologyEx(light, cv2.MORPH_OPEN, kernel)
    tops = cv2.findContours(light, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
    cut = max(min(min_area, 120.0), area * 0.12)
    tops = [t for t in tops if cv2.contourArea(t) >= cut]
    if len(tops) != 1:
        return None, None
    top = tops[0]
    moments = cv2.moments(top)
    if moments["m00"] <= 1e-6:
        return None, None
    tu = x + moments["m10"] / moments["m00"]
    tv = y + moments["m01"] / moments["m00"]
    outline = (cv2.approxPolyDP(top, 2, True)[:, 0, :] + np.array([x, y])).tolist()
    return [float(tu), float(tv)], outline


class BeltVision:
    def __init__(self, image: np.ndarray, points: list, *, allow_overhang: bool = True):
        height, width = image.shape[:2]
        self.size = (width, height)
        self.allow_overhang = allow_overhang
        quad = np.float32(points)
        if (
            quad.shape != (4, 2)
            or not np.isfinite(quad).all()
            or not ((quad >= 0) & (quad < (width, height))).all()
            or not cv2.isContourConvex(quad)
            or cv2.contourArea(quad) < 400
        ):
            raise ValueError("Chọn bốn mốc hợp lệ quanh băng chuyền.")
        self.points = [[float(x), float(y)] for x, y in quad]
        self.quad_center = [float(np.mean(quad[:, 0])), float(np.mean(quad[:, 1]))]
        self.mask = np.zeros((height, width), np.uint8)
        cv2.fillConvexPoly(self.mask, np.rint(quad).astype(np.int32), 1)
        self.search = self.mask
        self._overhang_kernel = None
        margin = 3
        if allow_overhang:
            # The visible top and sides can project just beyond the belt plane.
            padding = max(8, round(min(width, height) * 0.04))
            self._overhang_kernel = cv2.getStructuringElement(
                cv2.MORPH_ELLIPSE, (2 * padding + 1, 2 * padding + 1)
            )
            self.search = cv2.dilate(
                self.mask, np.ones((2 * padding + 1, 2 * padding + 1), np.uint8)
            )
            margin = max(4, round(min(width, height) * 0.018))
        self.interior = cv2.erode(
            self.search,
            np.ones((2 * margin + 1, 2 * margin + 1), np.uint8),
            borderType=cv2.BORDER_CONSTANT,
            borderValue=0,
        )
        self.area = cv2.countNonZero(self.search)
        self.min_area = (
            max(110, self.area * 0.009)
            if allow_overhang
            else max(80, cv2.contourArea(quad) * 0.005)
        )
        self.kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
        self.background = cv2.GaussianBlur(image, (7, 7), 0).astype(np.float32)

    def _foreground_mask(self, image: np.ndarray) -> tuple[np.ndarray, bool]:
        live_blur = cv2.GaussianBlur(image, (7, 7), 0).astype(np.float32)
        raw_delta = live_blur - self.background
        sample = raw_delta[::4, ::4][self.mask[::4, ::4] != 0]
        # Remove uniform auto-exposure shift while still rejecting drastic scene changes.
        shift = np.clip(np.median(sample, axis=0), -26, 26)
        bg_adj = np.clip(self.background + shift, 1.0, 255.0)
        delta = live_blur - bg_adj
        diff = np.max(np.abs(delta), axis=2)

        # Horprasert shadow suppression on colored conveyor belt backgrounds:
        # cast shadows darken the belt multiplicatively with tiny chromatic distortion,
        # while black objects drop below alpha < 0.42 and colored/white objects shift chroma or brighten.
        bg_chroma = np.max(bg_adj, axis=2) - np.min(bg_adj, axis=2)
        bg_norm_sq = np.sum(bg_adj * bg_adj, axis=2) + 1e-6
        alpha = np.sum(live_blur * bg_adj, axis=2) / bg_norm_sq
        chrom_dist = np.max(np.abs(live_blur - alpha[:, :, None] * bg_adj), axis=2)
        is_shadow = (
            (bg_chroma >= 12.0)
            & (alpha >= 0.42)
            & (alpha <= 1.02)
            & (chrom_dist < 14.0)
        )

        fg = ((diff >= 30) & (~is_shadow) & (self.search != 0)).astype(np.uint8)
        fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, self.kernel)
        if self.allow_overhang and self._overhang_kernel is not None:
            # Keep only overhang components that are ALREADY physically connected to foreground
            # on the belt itself (before MORPH_CLOSE can bridge across the aluminum rail to cables).
            num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(fg, connectivity=8)
            cleaned = np.zeros_like(fg)
            min_core = max(35, int(self.min_area * 0.25))
            for lbl in range(1, num_labels):
                comp = labels == lbl
                belt_px = int(np.count_nonzero(comp & (self.mask != 0)))
                total_px = int(stats[lbl, cv2.CC_STAT_AREA])
                if belt_px >= min_core and belt_px >= total_px * 0.45:
                    cleaned[comp] = 1
            fg = cleaned
        fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, self.kernel, iterations=2)
        fg &= self.search
        scene_changed = cv2.countNonZero(fg) > self.area * 0.45
        return fg, scene_changed

    def _describe_region(self, image: np.ndarray, region: np.ndarray) -> dict[str, Any]:
        area = float(cv2.contourArea(region))
        x, y, w, h = cv2.boundingRect(region)
        moments = cv2.moments(region)
        u = moments["m10"] / moments["m00"]
        v = moments["m01"] / moments["m00"]
        bbox = [int(x), int(y), int(x + w), int(y + h)]
        columns, rows = region[:, 0, :].T
        ui = max(0, min(self.size[0] - 1, round(u)))
        vi = max(0, min(self.size[1] - 1, round(v)))
        is_partial = (not self.mask[vi, ui]) or bool(np.any(self.interior[rows, columns] == 0))
        obb, angle_deg = _contour_obb(region)
        top_center, top_outline = _bright_top_center(image, region, self.kernel, self.min_area, area)
        info: dict[str, Any] = {
            "status": "partial" if is_partial else "located",
            "partial": is_partial,
            "center_px": [float(u), float(v)],
            "bbox": bbox,
            "obb": obb,
            "angle_deg": angle_deg,
            "area": round(area, 1),
            "detector": "background",
        }
        if top_center is not None:
            info["top_center_px"] = top_center
            info["top_outline"] = top_outline
        return info

    def locate(
        self,
        image: np.ndarray | None,
        *,
        include_contour: bool = False,
        allow_multiple: bool = False,
        select_index: int | None = None,
    ) -> dict[str, Any]:
        if image is None or image.shape[1::-1] != self.size:
            return {"status": "size_changed"}
        mask, scene_changed = self._foreground_mask(image)
        if scene_changed:
            return {"status": "scene_changed"}

        raw_regions = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
        regions: list[np.ndarray] = []
        for region in raw_regions:
            area = cv2.contourArea(region)
            if area < self.min_area:
                continue
            if self.allow_overhang:
                x, y, w, h = cv2.boundingRect(region)
                local_fg = np.zeros((h, w), np.uint8)
                shifted = region - np.array([[[x, y]]], dtype=region.dtype)
                cv2.drawContours(local_fg, [shifted], 0, 1, cv2.FILLED)
                belt_overlap = cv2.countNonZero(local_fg & self.mask[y : y + h, x : x + w])
                if belt_overlap < area * 0.45:
                    continue
            regions.append(region)

        if not regions:
            return {"status": "empty", "objects": []}

        # Sort left-to-right for deterministic object indexing.
        described = []
        for region in regions:
            info = self._describe_region(image, region)
            described.append((info, region))
        described.sort(key=lambda pair: (pair[0]["center_px"][0], pair[0]["center_px"][1]))

        objects = [{k: v for k, v in info.items() if k != "top_outline"} for info, _ in described]
        for idx, obj in enumerate(objects):
            obj["index"] = idx

        if len(described) > 1 and not allow_multiple:
            return {"status": "multiple", "objects": objects}

        if len(described) == 1:
            chosen_idx = 0
        elif select_index is not None and 0 <= select_index < len(described):
            chosen_idx = select_index
        else:
            # Prefer a fully interior object closest to the center of the belt quad.
            candidates = [i for i, (info, _) in enumerate(described) if not info["partial"]]
            if not candidates:
                candidates = list(range(len(described)))
            chosen_idx = min(
                candidates,
                key=lambda i: math.dist(described[i][0]["center_px"], self.quad_center),
            )

        info, region = described[chosen_idx]
        if info["partial"]:
            result: dict[str, Any] = {
                "status": "partial",
                "bbox": info["bbox"],
                "objects": objects,
                "selected_index": chosen_idx,
            }
            return result

        target: dict[str, Any] = {
            "status": "located",
            "center_px": info["center_px"],
            "bbox": info["bbox"],
            "obb": info["obb"],
            "angle_deg": info["angle_deg"],
            "area": info["area"],
            "detector": "background",
            "objects": objects,
            "selected_index": chosen_idx,
        }
        if "top_center_px" in info:
            target["top_center_px"] = info["top_center_px"]
        if include_contour:
            target["parcel"] = region
        return target


def belt_glare(image, bbox, *, weak_detection=False):
    """Reject reflections consisting almost entirely of green belt and clipped highlights."""
    x1,y1,x2,y2 = bbox
    crop = image[y1:y2,x1:x2]
    if crop.size == 0:
        return False
    h,s,v = cv2.split(cv2.cvtColor(crop,cv2.COLOR_BGR2HSV))
    belt = (h >= 70) & (h <= 105) & (s >= 34) & (v >= 70)
    light = (v >= 215) & (s < 55)
    if (belt.mean() > .54 and light.mean() > .10 and (belt | light).mean() > .935
            and (v < 90).mean() < .01):
        return True
    # Tight boxes around a saturated reflection contain less surrounding
    # green than a loose box. Require almost pure belt/light and no dark print.
    if (belt.mean() > .25 and light.mean() > .50 and (belt | light).mean() > .97
            and (v < 90).mean() < .003 and (v < 65).mean() < .0005):
        return True
    if min(v.shape) >= 50:
        dy, dx = (n // 5 for n in v.shape)
        core = np.s_[dy:-dy, dx:-dx]
        # A blown-out lamp reflection on the green belt has a nearly pure white
        # core with zero dark print/QR pixels, even when YOLO confidence is high.
        if (belt.mean() >= .20 and light.mean() >= .40 and (belt | light).mean() >= .88
                and (v < 70).mean() < .001 and light[core].mean() >= .90
                and (belt | light)[core].mean() >= .99):
            return True
    # A weak, rotated reflection box may include part of the rail or the
    # neighbouring parcel at its rim. Require a bright, texture-free core.
    if not weak_detection or min(v.shape) < 60 or belt.mean() < .25 or (v < 70).mean() > .005:
        return False
    dy, dx = (n // 5 for n in v.shape)
    core = np.s_[dy:-dy, dx:-dx]
    return bool(light[core].mean() > .45 and (belt | light)[core].mean() > .96
                and (v[core] < 100).mean() < .002 and (belt | light).mean() > .87)


class ParcelOBBLocator:
    """Optional YOLO11n-OBB parcel detector trained on both USB cameras."""

    _instance: ParcelOBBLocator | None = None
    _loaded_path: Path | None = None
    _loaded_mtime: int = 0

    def __init__(self, weights_path: Path = DEFAULT_PARCEL_WEIGHTS) -> None:
        self.weights_path = weights_path
        self._model = None
        self._load_error: str | None = None

    @classmethod
    def default(cls) -> ParcelOBBLocator:
        weights = DEFAULT_PARCEL_WEIGHTS
        mtime = weights.stat().st_mtime_ns if weights.exists() else 0
        if cls._instance is None or cls._loaded_path != weights or cls._loaded_mtime != mtime:
            cls._instance = cls(weights)
            cls._loaded_path = weights
            cls._loaded_mtime = mtime
        return cls._instance

    @property
    def available(self) -> bool:
        return self.weights_path.exists()

    def _ensure_model(self):
        if self._model is not None or self._load_error is not None:
            return self._model
        if not self.weights_path.exists():
            return None
        try:
            from ultralytics import YOLO

            self._model = YOLO(str(self.weights_path))
        except Exception as exc:
            self._load_error = str(exc)
            logger.warning("Cannot load parcel OBB model %s: %s", self.weights_path, exc)
        return self._model

    def locate(
        self,
        image: np.ndarray | None,
        *,
        quad: list[list[float]] | None = None,
        conf: float = 0.35,
        reject_glare: bool = False,
        allow_multiple: bool = True,
        select_index: int | None = None,
        include_contour: bool = False,
    ) -> dict[str, Any]:
        if image is None:
            return {"status": "size_changed"}
        model = self._ensure_model()
        if model is None:
            return {"status": "model_unavailable", "objects": []}

        h, w = image.shape[:2]
        belt_mask = None
        quad_center = [w / 2.0, h / 2.0]
        if quad and len(quad) == 4:
            pts = np.float32(quad)
            quad_center = [float(np.mean(pts[:, 0])), float(np.mean(pts[:, 1]))]
            belt_mask = np.zeros((h, w), np.uint8)
            cv2.fillConvexPoly(belt_mask, np.rint(pts).astype(np.int32), 1)

        results = model.predict(image, conf=conf, imgsz=640, verbose=False)
        if not results or results[0].obb is None or len(results[0].obb) == 0:
            return {"status": "empty", "objects": [], "detector": "yolo_obb"}

        obb_res = results[0].obb
        names = results[0].names or {}
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
        detected: list[tuple[dict[str, Any], np.ndarray]] = []

        xyxyxyxy = obb_res.xyxyxyxy.cpu().numpy()
        confs = obb_res.conf.cpu().numpy()
        clss = obb_res.cls.cpu().numpy().astype(int)

        for corners, score, cls_id in zip(xyxyxyxy, confs, clss):
            raw_pts = np.asarray(corners, dtype=np.float32).reshape(4, 2)
            raw_cx = float(np.mean(raw_pts[:, 0]))
            raw_cy = float(np.mean(raw_pts[:, 1]))
            pts = raw_pts.copy()
            pts[:, 0] = np.clip(pts[:, 0], 0, w - 1)
            pts[:, 1] = np.clip(pts[:, 1], 0, h - 1)
            cx = float(np.mean(pts[:, 0]))
            cy = float(np.mean(pts[:, 1]))
            if belt_mask is not None and not belt_mask[round(cy), round(cx)]:
                continue
            contour = np.rint(pts).astype(np.int32).reshape(-1, 1, 2)
            area = float(cv2.contourArea(contour))
            if area < 400:
                continue
            x1, y1 = int(np.floor(pts[:, 0].min())), int(np.floor(pts[:, 1].min()))
            x2, y2 = int(np.ceil(pts[:, 0].max())), int(np.ceil(pts[:, 1].max()))
            if reject_glare and belt_glare(image, (x1,y1,x2,y2), weak_detection=score < .80):
                continue
            margin = 6
            clipped_edges = {
                "left": x1 <= margin,
                "top": y1 <= margin,
                "right": x2 >= w - margin,
                "bottom": y2 >= h - margin,
            }
            is_partial = any(clipped_edges.values())
            clipped_top = clipped_edges["top"] and not (
                clipped_edges["left"] or clipped_edges["right"] or clipped_edges["bottom"]
            )
            obb_pts, angle_deg = _contour_obb(contour)
            top_center, _ = _bright_top_center(image, contour, kernel, 100.0, area)
            cls_name = str(names.get(int(cls_id), f"class_{cls_id}"))
            info: dict[str, Any] = {
                "status": "partial" if is_partial else "located",
                "partial": is_partial,
                "clipped_top": clipped_top,
                "clipped_edges": clipped_edges,
                "center_px": [cx, cy],
                "raw_center_px": [raw_cx, raw_cy],
                "bbox": [x1, y1, x2, y2],
                "obb": obb_pts,
                "angle_deg": angle_deg,
                "area": round(area, 1),
                "confidence": round(float(score), 3),
                "parcel_class": cls_name,
                "detector": "yolo_obb",
            }
            if top_center is not None:
                info["top_center_px"] = top_center
            detected.append((info, contour))

        # Class-agnostic NMS so one parcel predicted as both parcel_ok & parcel_damaged never triggers "multiple".
        if len(detected) > 1:
            detected.sort(key=lambda pair: pair[0]["confidence"], reverse=True)
            kept: list[tuple[dict[str, Any], np.ndarray]] = []
            for item in detected:
                ax1, ay1, ax2, ay2 = item[0]["bbox"]
                a_area = max(1.0, float((ax2 - ax1) * (ay2 - ay1)))
                duplicate = False
                for prev in kept:
                    bx1, by1, bx2, by2 = prev[0]["bbox"]
                    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
                    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
                    if ix2 > ix1 and iy2 > iy1:
                        inter = float((ix2 - ix1) * (iy2 - iy1))
                        b_area = max(1.0, float((bx2 - bx1) * (by2 - by1)))
                        if inter / max(1.0, a_area + b_area - inter) > 0.50:
                            duplicate = True
                            break
                if not duplicate:
                    kept.append(item)
            detected = kept

        if not detected:
            return {"status": "empty", "objects": [], "detector": "yolo_obb"}

        detected.sort(key=lambda pair: (pair[0]["center_px"][0], pair[0]["center_px"][1]))
        objects = []
        for idx, (info, _) in enumerate(detected):
            obj = dict(info)
            obj["index"] = idx
            objects.append(obj)

        if len(detected) > 1 and not allow_multiple:
            return {"status": "multiple", "objects": objects, "detector": "yolo_obb"}

        if len(detected) == 1:
            chosen_idx = 0
        elif select_index is not None and 0 <= select_index < len(detected):
            chosen_idx = select_index
        else:
            candidates = [i for i, (info, _) in enumerate(detected) if not info["partial"]]
            if not candidates:
                candidates = list(range(len(detected)))
            chosen_idx = min(
                candidates,
                key=lambda i: math.dist(detected[i][0]["center_px"], quad_center),
            )

        info, contour = detected[chosen_idx]
        if info["partial"]:
            return {
                "status": "partial",
                "bbox": info["bbox"],
                "clipped_top": info.get("clipped_top", False),
                "objects": objects,
                "selected_index": chosen_idx,
                "detector": "yolo_obb",
            }

        target = {
            **info,
            "status": "located",
            "objects": objects,
            "selected_index": chosen_idx,
        }
        if include_contour:
            target["parcel"] = contour
        return target


def locate_parcel_smart(
    image: np.ndarray | None,
    belt_vision: BeltVision | None = None,
    *,
    detector: str = "auto",
    reject_glare: bool = False,
    allow_multiple: bool = False,
    select_index: int | None = None,
    include_contour: bool = False,
) -> dict[str, Any]:
    """Unified parcel localization: shadow-free background subtraction + optional YOLO-OBB."""
    yolo = ParcelOBBLocator.default()
    quad = belt_vision.points if belt_vision is not None else None

    if detector == "yolo":
        return yolo.locate(
            image,
            quad=quad,
            reject_glare=reject_glare,
            allow_multiple=allow_multiple,
            select_index=select_index,
            include_contour=include_contour,
        )

    bg_result = (
        belt_vision.locate(
            image,
            include_contour=include_contour,
            allow_multiple=allow_multiple,
            select_index=select_index,
        )
        if belt_vision is not None
        else {"status": "no_background", "objects": []}
    )
    if detector == "background" or not yolo.available:
        return bg_result

    # In "auto" mode: fall back to YOLO-OBB when no background is captured or lighting/camera drifted.
    if bg_result["status"] in {"no_background", "scene_changed"}:
        yolo_result = yolo.locate(
            image,
            quad=quad,
            allow_multiple=allow_multiple,
            select_index=select_index,
            include_contour=include_contour,
        )
        if yolo_result["status"] in {"located", "multiple", "partial"}:
            return yolo_result
    return bg_result
