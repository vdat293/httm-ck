"""Subtract a captured empty scene to locate foreground on the conveyor."""

import cv2
import numpy as np


class BeltVision:
    def __init__(self, image: np.ndarray, points: list, *, allow_overhang: bool = True):
        height, width = image.shape[:2]
        self.size = (width, height)
        quad = np.float32(points)
        if (quad.shape != (4, 2) or not np.isfinite(quad).all()
                or not ((quad >= 0) & (quad < (width, height))).all()
                or not cv2.isContourConvex(quad) or cv2.contourArea(quad) < 400):
            raise ValueError("Chọn bốn mốc hợp lệ quanh băng chuyền.")
        self.mask = np.zeros((height, width), np.uint8)
        cv2.fillConvexPoly(self.mask, np.rint(quad).astype(np.int32), 1)
        self.search = self.mask
        margin = 3
        if allow_overhang:
            # The visible top and sides can project just beyond the belt plane.
            padding = max(8, round(min(width, height) * 0.04))
            self.search = cv2.dilate(self.mask, np.ones((2 * padding + 1, 2 * padding + 1), np.uint8))
            margin = max(4, round(min(width, height) * 0.018))
        self.interior = cv2.erode(
            self.search, np.ones((2 * margin + 1, 2 * margin + 1), np.uint8),
            borderType=cv2.BORDER_CONSTANT, borderValue=0,
        )
        self.area = cv2.countNonZero(self.search)
        self.min_area = (max(110, self.area * 0.009) if allow_overhang
                         else max(80, cv2.contourArea(quad) * 0.005))
        self.kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
        self.background = cv2.GaussianBlur(image, (7, 7), 0).astype(np.float32)

    def locate(self, image: np.ndarray | None, *, include_contour: bool = False) -> dict:
        if image is None or image.shape[1::-1] != self.size:
            return {"status": "size_changed"}
        delta = cv2.GaussianBlur(image, (7, 7), 0).astype(np.float32) - self.background
        sample = delta[::4, ::4][self.mask[::4, ::4] != 0]
        # Remove a uniform exposure shift while retaining each pixel's local contrast.
        delta -= np.clip(np.median(sample, axis=0), -23, 23)
        diff = np.max(np.abs(delta), axis=2)
        mask = ((diff >= 31) & (self.search != 0)).astype(np.uint8)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, self.kernel)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, self.kernel, iterations=2)
        mask &= self.search
        if cv2.countNonZero(mask) > self.area * 0.45:
            return {"status": "scene_changed"}
        regions = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
        regions = [region for region in regions if cv2.contourArea(region) >= self.min_area]
        if len(regions) != 1:
            return {"status": "empty" if not regions else "multiple"}
        region = regions[0]
        x, y, w, h = cv2.boundingRect(region)
        moments = cv2.moments(region)
        u, v = moments["m10"] / moments["m00"], moments["m01"] / moments["m00"]
        bbox = [x, y, x + w, y + h]
        columns, rows = region[:, 0, :].T
        if not self.mask[round(v), round(u)] or np.any(self.interior[rows, columns] == 0):
            return {"status": "partial", "bbox": bbox}
        target = {
            "status": "located",
            "center_px": [u, v],
            "bbox": bbox,
        }
        if include_contour:
            target["parcel"] = region
        return target
