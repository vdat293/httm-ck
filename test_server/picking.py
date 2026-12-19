"""Camera calibration and taught trajectories for the conveyor test console."""

from __future__ import annotations

import base64
import binascii
import math
from typing import Annotated

import cv2
import numpy as np
from pydantic import BaseModel, Field, model_validator

from backend.app.ai.decoder import decode_image_codes
from test_server.belt_detection import BeltVision

ZONES = ("BAC", "TRUNG", "NAM", "ERROR")
POSE_NAMES = {
    "transit", "closed",
    *(f"pick_{corner}_{level}" for corner in range(4) for level in ("above", "down")),
    *(f"{zone}_{level}" for zone in ZONES for level in ("above", "down")),
}
Angle = Annotated[int, Field(strict=True, ge=0, le=180)]
Pose = Annotated[list[Angle], Field(min_length=6, max_length=6)]


def decode_jpeg(jpeg: bytes) -> np.ndarray | None:
    return cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR) if jpeg else None


class PickSetup(BaseModel):
    camera_uid: str = Field(min_length=1)
    frame_size: tuple[int, int]
    background: str = Field(min_length=1, max_length=2_000_000)
    points: list[tuple[float, float]] = Field(min_length=4, max_length=4)
    width_mm: float = Field(gt=0, allow_inf_nan=False)
    depth_mm: float = Field(gt=0, allow_inf_nan=False)
    light_top: bool = False
    poses: dict[str, Pose] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_setup(self):
        width, height = self.frame_size
        if not all(0 <= x < width and 0 <= y < height for x, y in self.points):
            raise ValueError("Bốn mốc phải nằm trong ảnh.")
        quad = np.float32(self.points)
        if not cv2.isContourConvex(quad) or cv2.contourArea(quad) < 400:
            raise ValueError("Chọn bốn mốc theo thứ tự quanh hình chữ nhật, với vùng đủ lớn.")
        if self.poses.keys() - POSE_NAMES:
            raise ValueError("Tên tư thế không hợp lệ.")
        try:
            image = decode_jpeg(base64.b64decode(self.background, validate=True))
        except (binascii.Error, cv2.error) as exc:
            raise ValueError("Ảnh nền không hợp lệ.") from exc
        if image is None or image.shape[:2] != (height, width):
            raise ValueError("Ảnh nền phải đúng kích thước camera.")
        return self

    def motion_problem(self) -> str | None:
        missing = POSE_NAMES - self.poses.keys()
        if missing:
            return f"Còn thiếu {len(missing)} tư thế servo."
        if self.poses["transit"][5] == self.poses["closed"][5]:
            return "Góc kẹp đóng phải khác góc kẹp mở tại điểm trung chuyển."
        for location in (*(f"pick_{corner}" for corner in range(4)), *ZONES):
            if self.poses[f"{location}_above"][:5] == self.poses[f"{location}_down"][:5]:
                return f"Hai tư thế trên và dưới ở {location} đang trùng nhau."
        return None


class PickVision:
    def __init__(self, setup: PickSetup):
        self.setup = setup
        background = decode_jpeg(base64.b64decode(setup.background))
        self.belt = BeltVision(background, setup.points, allow_overhang=False)
        quad = np.float32(setup.points)
        rect = np.float32([(0, 0), (setup.width_mm, 0),
                           (setup.width_mm, setup.depth_mm), (0, setup.depth_mm)])
        self.transform = cv2.getPerspectiveTransform(quad, rect)

    def to_mm(self, point_px: list[float] | tuple[float, float]) -> list[float]:
        x, y = cv2.perspectiveTransform(
            np.array([[[float(point_px[0]), float(point_px[1])]]], np.float64),
            self.transform,
        )[0, 0]
        return [float(x), float(y)]

    def locate(
        self,
        image: np.ndarray | None,
        *,
        allow_multiple: bool = False,
        select_index: int | None = None,
    ) -> dict:
        found = self.belt.locate(
            image,
            include_contour=True,
            allow_multiple=allow_multiple,
            select_index=select_index,
        )
        # Annotate every detected object with mm coordinates when available.
        for obj in found.get("objects", []):
            ref_pt = obj.get("top_center_px") if self.setup.light_top and "top_center_px" in obj else obj["center_px"]
            ox, oy = self.to_mm(ref_pt)
            obj["xy_mm"] = [round(ox, 1), round(oy, 1)]
        if found["status"] == "partial":
            found["status"] = "edge"
        if found["status"] != "located":
            return found

        parcel = found["parcel"]
        target = parcel
        u, v = found["center_px"]
        if self.setup.light_top:
            mask = np.zeros_like(self.belt.mask)
            cv2.drawContours(mask, [parcel], 0, 255, cv2.FILLED)
            lightness = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)[:, :, 0]
            light = cv2.bitwise_and(cv2.inRange(lightness, 185, 255), mask)
            light = cv2.morphologyEx(light, cv2.MORPH_CLOSE, self.belt.kernel, iterations=2)
            light = cv2.morphologyEx(light, cv2.MORPH_OPEN, self.belt.kernel)
            tops = cv2.findContours(light, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
            cut = max(self.belt.min_area, cv2.contourArea(parcel) * 0.18)
            tops = [top for top in tops if cv2.contourArea(top) >= cut]
            if len(tops) != 1:
                return {"status": "no_top", "objects": found.get("objects", [])}
            target = tops[0]
            moments = cv2.moments(target)
            u, v = moments["m10"] / moments["m00"], moments["m01"] / moments["m00"]

        x, y = self.to_mm((u, v))
        if not (0 <= x <= self.setup.width_mm and 0 <= y <= self.setup.depth_mm):
            return {"status": "edge", "bbox": found["bbox"], "objects": found.get("objects", [])}
        return {
            **found,
            "center_px": [float(u), float(v)],
            "xy_mm": [float(x), float(y)],
            "outline": cv2.approxPolyDP(target, 2, True)[:, 0, :].tolist(),
        }

    @staticmethod
    def zone_for(image: np.ndarray, parcel: np.ndarray, identity=None) -> str:
        x, y, width, height = cv2.boundingRect(parcel)
        border = 12
        left, top = max(0, x - border), max(0, y - border)
        crop = image[top:y + height + border, left:x + width + border]
        matches = []
        for code in decode_image_codes(crop):
            if code.bbox:
                cx = left + sum(px for px, _ in code.bbox) / len(code.bbox)
                cy = top + sum(py for _, py in code.bbox) / len(code.bbox)
                if cv2.pointPolygonTest(parcel, (cx, cy), False) >= 0:
                    matches.append(code)
        zones = {code.zone for code in matches if code.zone in ZONES}
        tracking = {code.tracking_code for code in matches if code.tracking_code}
        if identity is not None and len(tracking) == 1 and len(zones) == 1:
            identity["code"] = next(iter(tracking))
        return zones.pop() if len(zones) == 1 and len(tracking) <= 1 else "ERROR"

    @staticmethod
    def zone_for_bbox(image: np.ndarray, bbox: list[int]) -> dict:
        x1, y1, x2, y2 = bbox
        h, w = image.shape[:2]
        border = 14
        left, top = max(0, x1 - border), max(0, y1 - border)
        right, bottom = min(w, x2 + border), min(h, y2 + border)
        crop = image[top:bottom, left:right]
        if crop.size == 0:
            return {"zone": "ERROR", "tracking_code": None, "codes": []}
        matches = []
        for code in decode_image_codes(crop):
            if code.bbox:
                cx = left + sum(px for px, _ in code.bbox) / len(code.bbox)
                cy = top + sum(py for _, py in code.bbox) / len(code.bbox)
                if x1 - 6 <= cx <= x2 + 6 and y1 - 6 <= cy <= y2 + 6:
                    matches.append(code)
            else:
                matches.append(code)
        zones = {code.zone for code in matches if code.zone in ZONES}
        tracking = [code.tracking_code for code in matches if code.tracking_code]
        zone = zones.pop() if len(zones) == 1 and len(set(tracking)) <= 1 else "ERROR"
        return {
            "zone": zone,
            "tracking_code": tracking[0] if len(set(tracking)) == 1 else None,
            "codes_count": len(matches),
        }

    def sequence(self, found: dict, zone: str) -> str:
        return pick_sequence(self.setup, found["xy_mm"], zone)


PICK_STEP_LABELS = (
    "Di chuyển lên phía trên vật",
    "Hạ kẹp xuống điểm gắp",
    "Đóng kẹp giữ vật",
    "Nhấc vật lên phía trên",
    "Đưa vật về điểm trung chuyển",
    "Đưa vật lên phía trên khay thả",
    "Hạ vật xuống khay thả",
    "Mở kẹp thả vật",
    "Nhấc tay lên khỏi khay",
    "Trở về điểm trung chuyển",
)


def build_pick_steps(
    above: list[int], down: list[int], poses: dict[str, list[int]], zone: str,
) -> list[dict]:
    transit = poses["transit"]
    opened, closed = transit[5], poses["closed"][5]
    bin_above = poses[f"{zone}_above"][:5]
    bin_down = poses[f"{zone}_down"][:5]
    raw_steps = [
        above + [opened],
        down + [opened],
        down + [closed],
        above + [closed],
        transit[:5] + [closed],
        bin_above + [closed],
        bin_down + [closed],
        bin_down + [opened],
        bin_above + [opened],
        list(transit),
    ]
    return [
        {"index": idx + 1, "label": label, "pose": step}
        for idx, (label, step) in enumerate(zip(PICK_STEP_LABELS, raw_steps))
    ]


def encode_pick_sequence(
    above: list[int], down: list[int], poses: dict[str, list[int]], zone: str,
) -> str:
    steps = [item["pose"] for item in build_pick_steps(above, down, poses, zone)]
    return "|".join(",".join(map(str, step)) for step in steps)


def interpolate_pick_poses(setup: PickSetup, xy_mm: list[float]) -> tuple[list[int], list[int]]:
    x, y = xy_mm[0] / setup.width_mm, xy_mm[1] / setup.depth_mm
    if not (0 <= x <= 1 and 0 <= y <= 1):
        raise ValueError("Vị trí hoặc khay nằm ngoài cấu hình gắp.")
    weights = [(1 - x) * (1 - y), x * (1 - y), x * y, (1 - x) * y]

    def interpolate(level: str) -> list[int]:
        corners = [setup.poses[f"pick_{corner}_{level}"] for corner in range(4)]
        return [round(sum(weight * pose[joint] for weight, pose in zip(weights, corners)))
                for joint in range(5)]

    return interpolate("above"), interpolate("down")


def pick_sequence(setup: PickSetup, xy_mm: list[float], zone: str) -> str:
    if zone not in ZONES:
        raise ValueError("Vị trí hoặc khay nằm ngoài cấu hình gắp.")
    above, down = interpolate_pick_poses(setup, xy_mm)
    return encode_pick_sequence(above, down, setup.poses, zone)


def stable_target(previous: dict, current: dict, width: int) -> bool:
    return math.dist(previous["center_px"], current["center_px"]) <= max(3, width * 0.008)
