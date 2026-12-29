"""One IR-stopped box, with an independent inspection before closing the jaws."""
import asyncio
from itertools import combinations
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

from test_server.belt_detection import ParcelOBBLocator, _contour_obb
from test_server.pick_samples import SampleMap
from test_server.teach import MAX_OFFSET
from test_server.view_alignment import check_view, project, rectify, probes

# S0–S4 of the operator's saved bin poses (matching arm.js presets). Keep the measured grip until arrival.
BINS = {"BAC": [31,25,0,124,90], "TRUNG": [56,55,16,124,90], "NAM": [71,98,45,124,90]}
HOME = [77,77,100,78,90,90]
# Live-calibrated QR presentation pose (S0–S4): centered in overhead frame with high S3=150° to reduce glare.
QR_READ_POSE = [76, 34, 28, 150, 90]
QR_POSE_BOUNDS = (150.0, 540.0, 40.0, 380.0)
LIFT_QR_MODES = ("off", "verify", "fallback")
LIFT_QR_DELAY_SECONDS = 1.4
LIFT_QR_SETTLE_SECONDS = 0.35
LIFT_QR_TIMEOUT_SECONDS = 2.4
LIFT_MAX_CENTER_SHIFT_PX = 25.0
LIFT_MAX_CAMERA_SHIFT_PX = 2.0
# Operator's saved ERR bin drop pose (S0–S4 from arm.js "Thả · ERR": [80, 150, 86, 124, 90, 96]).
VALIDATED_ERR_BIN = [80, 150, 86, 124, 90]
# Live-verified grasp & stepwise lift constants (validated with gpt-6-astra + live hardware tests).
IR_GRASP_YAW_RANGE = (68, 84)
IR_DEFAULT_YAW = 76
IR_GRASP_REST = [10, 6, 135, 90, 96]
IR_LIFT_REST = [14, 11, 135, 90, 96]
IR_MID_LIFT_REST = [25, 25, 133, 90, 96]
IR_WAYPOINT_REST = [38, 40, 129, 90, 96]
IR_OPEN_ANGLE = 55
# Normalized (fx, fy) local neighborhood radius in equivalent belt pixels (591×252) around taught samples/segments.
BELT_LOCAL_SNAP_PX = 18.0
BELT_SCALE_XY = (591.0, 252.0)
DIFFICULT_MIN_CONFIDENCE = 0.72
DIFFICULT_MAX_ANGLE_DELTA_DEG = 18.0
DIFFICULT_MIN_FRAME_MARGIN_PX = 4.0


class DifficultAngleError(ValueError):
    """Raised when a parcel sits at an unverified/difficult angle and must be sent to DeepSeek."""

    def __init__(self, message: str, diagnostics: dict):
        super().__init__(message)
        self.diagnostics = diagnostics


def _angle_delta_mod90(a: float, b: float) -> float:
    diff = abs((float(a) - float(b)) % 90.0)
    return min(diff, 90.0 - diff)


def _barycentric_weights(p, a, b, c):
    v0 = b - a
    v1 = c - a
    v2 = p - a
    denom = float(v0[0] * v1[1] - v1[0] * v0[1])
    if abs(denom) < 1e-9:
        return None
    w2 = float((v2[0] * v1[1] - v1[0] * v2[1]) / denom)
    w3 = float((v0[0] * v2[1] - v2[0] * v0[1]) / denom)
    w1 = 1.0 - w2 - w3
    if w1 >= -1e-6 and w2 >= -1e-6 and w3 >= -1e-6:
        w = np.maximum([w1, w2, w3], 0.0)
        return (w / w.sum()).tolist()
    return None


def _blend_pose(poses, weights):
    return [int(round(sum(w * p[i] for w, p in zip(weights, poses)))) for i in range(6)]


def conveyor_spec():
    """Complete physical geometry & 2D (fx, fy) grasp model shared with DeepSeek and diagnostics."""
    return {
        "frame_size": [640, 480],
        "stop_mechanism": "hardware_ir_sensor",
        "belt_only_ready": True,
        "interpolation_mode": "2d_barycentric_and_local_segment_over_taught_fx_fy",
        "ref_anchors_px": {
            "top_left_roller": [80, 60],
            "bottom_left_frame": [36, 391],
            "bottom_mid_ir_mount": [241, 384],
            "bottom_right_tape": [507, 389],
            "top_right_ref": [591, 50],
        },
        "ref_deck_edges_px": {"left": 65, "top": 70, "right": 640, "bottom": 377},
        "s0_range_deg": list(IR_GRASP_YAW_RANGE),
        "open_deg": IR_OPEN_ANGLE,
        "hold_deg": IR_GRASP_REST[-1],
        "home_deg": list(HOME),
        "qr_read_deg": list(QR_READ_POSE),
        "bins_deg": {**{k: list(v) for k, v in BINS.items()}, "ERR": list(VALIDATED_ERR_BIN)},
        "difficult_angle_policy": "continuous_auto_with_async_deepseek_analysis",
        "unreadable_qr_policy": "lift_read_2s_then_err_bin_continuous",
    }


def detect_belt_geometry(image):
    """Detect the green conveyor belt deck and all 4 corners/edges from any camera angle."""
    if image is None or getattr(image, "ndim", 0) != 3 or image.shape[0] < 100 or image.shape[1] < 100:
        return {"visible": False, "green_ratio": 0.0, "hull_ratio": 0.0,
                "message": "Không có khung hình hợp lệ."}
    h, w = image.shape[:2]
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (40, 32, 20), (100, 255, 255))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((7, 7), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((21, 21), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    total_area = float(w * h)
    big = [c for c in contours if cv2.contourArea(c) >= 0.02 * total_area]
    if not big:
        return {"visible": False, "green_ratio": 0.0, "hull_ratio": 0.0,
                "message": "Chưa thấy mặt băng chuyền xanh trong khung camera."}
    merged = np.vstack(big)
    green_ratio = float(sum(cv2.contourArea(c) for c in big)) / total_area
    hull_ratio = float(cv2.contourArea(cv2.convexHull(merged))) / total_area
    x, y, bw, bh = cv2.boundingRect(merged)
    rect = cv2.minAreaRect(merged)
    (cx, cy), (rw, rh), angle = rect
    if rw < rh:
        rw, rh = rh, rw
        angle += 90.0
    if angle > 90.0:
        angle -= 180.0
    pts = cv2.boxPoints(rect)
    s = pts.sum(axis=1)
    d = np.diff(pts, axis=1).ravel()
    ordered = np.array([pts[np.argmin(s)], pts[np.argmin(d)], pts[np.argmax(s)], pts[np.argmax(d)]], dtype=float)
    ordered[:, 0] = np.clip(ordered[:, 0], 0.0, float(w - 1))
    ordered[:, 1] = np.clip(ordered[:, 1], 0.0, float(h - 1))
    visible = bool(green_ratio >= 0.12 and hull_ratio >= 0.16 and bw >= 0.45 * w and bh >= 0.16 * h)
    ir_x_min = int(round(x + bw * 0.35))
    ir_x_max = int(round(x + bw * 0.72))
    return {
        "visible": visible,
        "green_ratio": round(green_ratio, 3),
        "hull_ratio": round(hull_ratio, 3),
        "bbox_px": [int(x), int(y), int(x + bw), int(y + bh)],
        "size_px": [round(float(rw), 1), round(float(rh), 1)],
        "center_px": [round(float(cx), 1), round(float(cy), 1)],
        "angle_deg": round(float(angle), 2),
        "corners_px": {
            "top_left": [round(float(ordered[0][0]), 1), round(float(ordered[0][1]), 1)],
            "top_right": [round(float(ordered[1][0]), 1), round(float(ordered[1][1]), 1)],
            "bottom_right": [round(float(ordered[2][0]), 1), round(float(ordered[2][1]), 1)],
            "bottom_left": [round(float(ordered[3][0]), 1), round(float(ordered[3][1]), 1)],
        },
        "edges_px": {"left": int(x), "top": int(y), "right": int(x + bw), "bottom": int(y + bh)},
        "ir_stop_zone_px": [ir_x_min, max(0, int(y - 35)), ir_x_max, min(h, int(y + bh + 35))],
        "message": (
            f"Đã thấy băng chuyền xanh ({rw:.0f}×{rh:.0f} px, góc {angle:+.1f}°)."
            if visible else "Chưa thấy đủ mặt băng chuyền xanh trong khung camera."
        ),
    }


def validate_err_bin(pose):
    if pose is None:
        return None
    if (not isinstance(pose, (list, tuple)) or len(pose) != 5
            or any(type(angle) is not int or not 0 <= angle <= 180 for angle in pose)):
        raise ValueError("Tư thế khay ERR phải gồm 5 góc nguyên từ 0° đến 180°.")
    candidate = list(pose)
    if candidate in BINS.values():
        raise ValueError("Tư thế khay ERR không được trùng khay BAC, TRUNG hoặc NAM.")
    return candidate


class BoxLine:
    description = "Hộp IR · 70% · Auto liên tục · không đọc được QR tự chuyển khay ERR."

    def __init__(self, uid, ref, points, execute, *, lift_qr="off", allow_err_bin=None,
                 err_bin=VALIDATED_ERR_BIN, continuous=True,
                 lift_qr_delay=LIFT_QR_DELAY_SECONDS,
                 lift_qr_settle=LIFT_QR_SETTLE_SECONDS, lift_qr_timeout=LIFT_QR_TIMEOUT_SECONDS):
        if lift_qr not in LIFT_QR_MODES:
            raise ValueError("Chế độ thử đọc QR khi nâng không hợp lệ.")
        self.err_bin = validate_err_bin(err_bin)
        if allow_err_bin is None:
            allow_err_bin = lift_qr in ("fallback", "off") and self.err_bin is not None
        self.allow_err_bin = bool(allow_err_bin)
        if self.allow_err_bin:
            if lift_qr == "verify":
                raise ValueError("Không chọn khay ERR khi bật chế độ đối chiếu QR.")
            if self.err_bin is None:
                raise ValueError("Chưa có đường đi khay ERR được xác thực cho Hộp IR.")
        self.lift_qr = lift_qr
        self.continuous = bool(continuous)
        self.lift_qr_delay = float(lift_qr_delay)
        self.lift_qr_settle = float(lift_qr_settle)
        self.lift_qr_timeout = float(lift_qr_timeout)
        self.last_lift_qr = self.lifted_reading = None
        self.ref, self.execute = ref, execute
        self.consult = self.advice_task = self.on_difficult_angle = self.on_cycle_start = None
        self._locked_belt_edges = None
        self.recovery = "contrast"
        self.setup = SimpleNamespace(camera_uid=uid, frame_size=(640,480), poses={"transit":HOME})
        self.points = []
        self.belt_points = []
        self.all_points = []

        def _valid_pose6(angles):
            return (isinstance(angles, (list, tuple)) and len(angles) == 6
                    and all(type(a) is int and 0 <= a <= 180 for a in angles))

        measured = [p for p in points if (p.get("trial") or {}).get("profile") == "usb_20261229"]
        self.measured = bool(measured)
        if measured and any(p["camera_uid"] != uid for p in measured):
            raise ValueError("Bộ góc mới chỉ dùng với webcam USB đã dạy.")
        for p in measured or points:
            t = p.get("trial") or {}
            if t.get("source") != "manual_box" or t.get("lift_observed") is not True:
                continue
            grip = p.get("pose")
            lift = t.get("lift_pose")
            if t.get("open_angle") != 55 or not _valid_pose6(grip) or not _valid_pose6(lift):
                raise ValueError("Cặp góc hộp khác cấu hình đã kiểm tra.")
            if t.get("coordinate_space") == "raw_belt" and t.get("fx") is not None and t.get("fy") is not None:
                mid = t.get("mid_pose")
                wp = t.get("waypoint_pose")
                if not (_valid_pose6(mid) and _valid_pose6(wp)):
                    raise ValueError("Mẫu băng chuyền thiếu đường nâng trung chuyển đã kiểm tra.")
                entry = dict(p, above_pose=list(lift), mid_pose=list(mid), waypoint_pose=list(wp),
                             fx=float(t["fx"]), fy=float(t["fy"]), hold_angle=int(grip[5]))
                self.belt_points.append(entry)
                self.all_points.append(entry)
            else:
                if (not 75 <= grip[0] <= 80 or grip[1:] != [13,15,139,90,90]
                        or list(lift) != [grip[0],17,20,136,90,90]):
                    raise ValueError("Cặp góc hộp khác cấu hình đã kiểm tra.")
                entry = dict(p, above_pose=list(lift), hold_angle=int(grip[5]))
                self.points.append(entry)
                self.all_points.append(entry)
        if not ref or (not self.points and not self.belt_points):
            raise ValueError("Chưa có mẫu nâng hộp cho camera này.")
        self.mapping = SampleMap(self.points, (640,480)) if self.points else SimpleNamespace(triangles=[])
        self.pins = np.load(Path(__file__).with_name("box_jaws.npy"), allow_pickle=False)
        cycle_label = "Auto liên tục" if self.continuous else "một lượt"
        if self.lift_qr == "verify":
            self.description = f"Hộp IR · 70% · {cycle_label} · đưa lên vị trí đọc đối chiếu QR."
        elif self.lift_qr == "fallback":
            if self.allow_err_bin:
                self.description = f"Hộp IR · 70% · {cycle_label} · nâng đọc lại QR, nếu vẫn lỗi đưa vào khay ERR."
            else:
                self.description = f"Hộp IR · 70% · {cycle_label} · nâng đọc lại khi QR bị lóa."
        elif self.allow_err_bin:
            self.description = f"Hộp IR · 70% · {cycle_label} · không đọc được QR chuyển thẳng khay ERR."
        else:
            self.description = f"Hộp IR · 70% · {cycle_label} · hai ảnh QR · kiểm tra kẹp mở · thả theo miền."

    def validated_err_target(self):
        """Return the validated ERR pose when ERR routing is enabled and unrestricted."""
        if (not self.allow_err_bin or self.err_bin is None or self.lift_qr == "verify"
                or getattr(self, "expected_zone", None) is not None):
            return None
        return list(self.err_bin)

    def check_lifted(self, before_found, lifted):
        """Verify that a frame captured at lift still shows the same box with an unshifted camera."""
        if lifted.get("status") != "located":
            raise ValueError(lifted.get("message") or "Chưa thấy trọn hộp tại vị trí nâng.")
        if before_found and "matrix" in before_found and "matrix" in lifted:
            grid = probes((self.setup.frame_size[1], self.setup.frame_size[0]))
            shift = np.linalg.norm(
                project(np.asarray(lifted["matrix"]), grid)
                - project(np.asarray(before_found["matrix"]), grid),
                axis=1,
            ).max()
            if shift > LIFT_MAX_CAMERA_SHIFT_PX:
                raise ValueError("Camera dịch trong lúc nâng hộp đọc QR.")
        if before_found and "center_px" in before_found and "center_px" in lifted:
            delta = np.linalg.norm(np.subtract(lifted["center_px"], before_found["center_px"]))
            if delta > LIFT_MAX_CENTER_SHIFT_PX:
                raise ValueError("Hộp lệch quá giới hạn quan sát tại vị trí nâng.")
        return lifted

    def locate_qr_pose(self, image, before_found=None):
        """Locate the held box at QR_READ_POSE, filtering OBB candidates inside QR_POSE_BOUNDS."""
        lifted = self.locate(image)
        if lifted.get("status") == "located" and lifted.get("aligned", True):
            return self.check_lifted(before_found, lifted)
        obj = ParcelOBBLocator.default().locate(image, allow_multiple=True, reject_glare=False)
        candidates = obj.get("objects") or ([obj] if obj.get("status") == "located" else [])
        min_x, max_x, min_y, max_y = QR_POSE_BOUNDS
        h, w = image.shape[:2]
        valid = []
        for cand in candidates:
            if (not cand.get("obb")
                    or cand.get("parcel_class") not in ("parcel_ok", "parcel_damaged")
                    or cand.get("confidence", 0) < 0.35):
                continue
            quad = np.asarray(cand["obb"], dtype=float)
            sides = np.linalg.norm(quad - np.roll(quad, 1, axis=0), axis=1)
            cx, cy = cand["center_px"]
            if (90 <= sides.min() <= 290 and 110 <= sides.max() <= 340
                    and min_x <= cx <= max_x and min_y <= cy <= max_y
                    and np.all(quad >= 4) and np.all(quad < [w - 4, h - 4])):
                valid.append((cand, quad))
        if len(valid) != 1:
            return dict(status="unsuitable", message="Hộp tại vị trí đọc QR nằm ngoài vùng hoặc kích thước dự kiến.")
        chosen, quad = valid[0]
        return dict(
            status="located", center_px=chosen["center_px"], raw=quad.tolist(),
            parcel=np.rint(quad).astype(np.int32), source="qr_pose",
        )

    def read_qr_in_box(self, image, contour, detail, reader):
        """Decode at most one QR identity from one exposure, strictly inside the box contour."""
        reading = reader(image, contour, detail)
        if reading is not None:
            return reading
        return reader(self.enhanced(image), contour, None)

    def diagnose(self, issue, found):
        if self.consult and self.advice_task is None:
            self.advice_task = asyncio.create_task(self.consult(self, issue, found))

    def enhanced(self, image):
        if self.recovery == "red_channel":
            gray = image[:, :, 2]
        else:
            gray = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY))
        return cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)

    def _raise_difficult(self, message, reasons, measurement, *, nearest=None, hull_distance=None):
        payload = {
            "status": "difficult_angle",
            "allowed": False,
            "reasons": list(dict.fromkeys(reasons)),
            "message": message,
            "measurement": measurement,
            "diagnostics": {
                "sample_ids": [row["id"] for row in (nearest or [])],
                "nearest_samples": nearest or [],
                "hull_distance_px": None if hull_distance is None else round(float(hull_distance), 1),
            },
            "required_action": "teach_local_neighborhood",
        }
        raise DifficultAngleError(message, payload)

    def _smooth_belt_fallback(self, raw_xy, fx, fy, reasons, measurement, nearest, dist_px):
        """Continuous non-stopping 2D (fx, fy) fallback fitted across all 5 live-verified belt points."""
        lo_yaw, hi_yaw = IR_GRASP_YAW_RANGE
        yaw = int(np.clip(round(45.466 + 66.188 * fx + 7.682 * fy), lo_yaw, hi_yaw))
        # Smoothly interpolate lowered depth joints (S1, S2, S3) from refined top-edge
        # (fy=0.065 -> [4,15,149]) through upper-mid (fy=0.165 -> [7,10,141]) to mid-belt (fy=0.265 -> [10,6,135]).
        t_y = float(np.clip((fy - 0.065) / (0.265 - 0.065), 0.0, 1.0))
        s1 = int(round(4 + 6 * t_y))
        s2 = int(round(15 - 9 * t_y))
        s3 = int(round(149 - 14 * t_y))
        hold = IR_GRASP_REST[-1]
        lift = [yaw, s1 + 4, s2 + 5, s3, 90, hold]
        mid = [yaw, int(round(24 + 1 * t_y)), int(round(28 - 3 * t_y)), int(round(138 - 5 * t_y)), 90, hold]
        wp = [yaw, 38, 40, 129, 90, hold]
        diag = {
            "status": "difficult_angle",
            "allowed": True,
            "reasons": list(dict.fromkeys(reasons)),
            "message": f"Góc khó (fx={fx:.3f}, fy={fy:.3f}, cách vùng dạy {dist_px:.1f} px) · tiếp tục Auto và gửi DeepSeek theo dõi.",
            "measurement": measurement,
            "diagnostics": {
                "sample_ids": [row["id"] for row in (nearest or [])],
                "nearest_samples": nearest or [],
                "hull_distance_px": None if dist_px is None else round(float(dist_px), 1),
            },
            "required_action": "teach_local_neighborhood",
        }
        return dict(
            pose=[yaw, s1, s2, s3, 90, hold],
            above_pose=lift,
            mid_pose=mid,
            waypoint_pose=wp,
            method="belt_2d_continuous",
            fx=round(fx, 4),
            fy=round(fy, 4),
            samples=[row["id"] for row in (nearest or [])[:2]],
            difficult_angle_diag=diag,
        )

    def _predict_belt_2d(self, raw_xy, belt, found=None, *, strict=False):
        if not (belt and belt.get("visible") and "edges_px" in belt):
            if strict:
                self._raise_difficult(
                    "Góc khó: chưa xác định đủ 4 cạnh mặt băng chuyền. Đã dừng để DeepSeek phân tích.",
                    ["missing_belt_geometry"],
                    {"raw_px": [round(float(raw_xy[0]), 1), round(float(raw_xy[1]), 1)]},
                )
            return self._smooth_belt_fallback(raw_xy, 0.43, 0.21, ["missing_belt_geometry"],
                                              {"raw_px": [round(float(raw_xy[0]), 1), round(float(raw_xy[1]), 1)]}, [], 0.0)
        edges = belt["edges_px"]
        width = max(1.0, float(edges["right"] - edges["left"]))
        height = max(1.0, float(edges["bottom"] - edges["top"]))
        fx = (float(raw_xy[0]) - float(edges["left"])) / width
        fy = (float(raw_xy[1]) - float(edges["top"])) / height
        measurement = {
            "raw_px": [round(float(raw_xy[0]), 1), round(float(raw_xy[1]), 1)],
            "fx": round(fx, 4),
            "fy": round(fy, 4),
        }
        if isinstance(found, dict):
            if "confidence" in found:
                measurement["confidence"] = round(float(found["confidence"]), 3)
            if "angle_deg" in found:
                measurement["angle_deg"] = round(float(found["angle_deg"]), 2)

        reasons = []
        if isinstance(found, dict):
            if (found.get("confidence") is not None and float(found["confidence"]) < DIFFICULT_MIN_CONFIDENCE
                    and not (self.measured and found.get("outline_confirmed") and float(found["confidence"]) >= .55)):
                reasons.append("low_confidence")
            if found.get("raw") is not None:
                quad = np.asarray(found["raw"], dtype=float)
                w, h = self.setup.frame_size
                if np.any(quad < DIFFICULT_MIN_FRAME_MARGIN_PX) or np.any(quad >= [w - DIFFICULT_MIN_FRAME_MARGIN_PX, h - DIFFICULT_MIN_FRAME_MARGIN_PX]):
                    reasons.append("frame_edge_clipped")

        if not self.belt_points:
            reasons.append("insufficient_2d_support")
            if strict:
                self._raise_difficult(
                    f"Góc khó tại (fx={fx:.3f}, fy={fy:.3f}): chưa có mẫu hộp theo tọa độ băng chuyền. Đã dừng để DeepSeek phân tích.",
                    reasons, measurement,
                )
            return self._smooth_belt_fallback(raw_xy, fx, fy, reasons, measurement, [], 0.0)

        scale = np.asarray(BELT_SCALE_XY, float)
        target_s = np.array([fx, fy], float) * scale
        nearest = sorted(
            (
                dict(
                    id=p["id"],
                    fx=round(p["fx"], 4),
                    fy=round(p["fy"], 4),
                    dist_px=round(float(np.linalg.norm(target_s - np.array([p["fx"], p["fy"]], float) * scale)), 1),
                    pose=list(p["pose"]),
                )
                for p in self.belt_points
            ),
            key=lambda row: row["dist_px"],
        )

        def _check_orientation(contributors):
            if not isinstance(found, dict) or found.get("angle_deg") is None:
                return True
            sample_angles = [
                (p.get("trial") or {}).get("angle_deg")
                for p in contributors
                if (p.get("trial") or {}).get("angle_deg") is not None
            ]
            if not sample_angles:
                return True
            return min(_angle_delta_mod90(found["angle_deg"], a) for a in sample_angles) <= DIFFICULT_MAX_ANGLE_DELTA_DEG

        def _pack(contributors, weights, method):
            if not _check_orientation(contributors):
                reasons.append("orientation_untrained")
            if reasons and strict:
                self._raise_difficult(
                    f"Góc khó tại (fx={fx:.3f}, fy={fy:.3f}): {', '.join(reasons)}. Đã dừng để DeepSeek phân tích.",
                    reasons, measurement, nearest=nearest[:4], hull_distance=0.0,
                )
            res = dict(
                pose=_blend_pose([p["pose"] for p in contributors], weights),
                above_pose=_blend_pose([p["above_pose"] for p in contributors], weights),
                mid_pose=_blend_pose([p["mid_pose"] for p in contributors], weights),
                waypoint_pose=_blend_pose([p["waypoint_pose"] for p in contributors], weights),
                method=method,
                fx=round(fx, 4),
                fy=round(fy, 4),
                weights=[round(float(w), 4) for w in weights],
                samples=[p["id"] for p in contributors],
            )
            if reasons:
                res["difficult_angle_diag"] = {
                    "status": "difficult_angle", "allowed": True, "reasons": list(dict.fromkeys(reasons)),
                    "message": f"Góc khó ({', '.join(reasons)}) tại (fx={fx:.3f}, fy={fy:.3f}) · tiếp tục Auto và gửi DeepSeek theo dõi.",
                    "measurement": measurement,
                    "diagnostics": {"sample_ids": [r["id"] for r in nearest[:4]], "nearest_samples": nearest[:4], "hull_distance_px": 0.0},
                    "required_action": "teach_local_neighborhood",
                }
            return res

        # 1. 2D barycentric interpolation inside any triangle of verified same-grip belt samples.
        tri_matches = []
        for a, b, c in combinations(self.belt_points, 3):
            if len({a["hold_angle"], b["hold_angle"], c["hold_angle"]}) != 1:
                continue
            pa = np.array([a["fx"], a["fy"]], float) * scale
            pb = np.array([b["fx"], b["fy"]], float) * scale
            pc_pt = np.array([c["fx"], c["fy"]], float) * scale
            weights = _barycentric_weights(target_s, pa, pb, pc_pt)
            if weights is not None:
                perimeter = float(np.linalg.norm(pa - pb) + np.linalg.norm(pb - pc_pt) + np.linalg.norm(pc_pt - pa))
                tri_matches.append((perimeter, [a, b, c], weights))
        if tri_matches:
            _, contributors, weights = min(tri_matches, key=lambda item: item[0])
            return _pack(contributors, weights, "belt_2d_triangle")

        # 2. Local segment or nearest verified vertex within BELT_LOCAL_SNAP_PX.
        best = None  # (dist_px, contributors, weights, method)
        for p in self.belt_points:
            d = float(np.linalg.norm(target_s - np.array([p["fx"], p["fy"]], float) * scale))
            if best is None or d < best[0]:
                best = (d, [p], [1.0], "belt_2d_nearest")
        for a, b in combinations(self.belt_points, 2):
            if a["hold_angle"] != b["hold_angle"]:
                continue
            pa = np.array([a["fx"], a["fy"]], float) * scale
            pb = np.array([b["fx"], b["fy"]], float) * scale
            axis = pb - pa
            denom = float(axis @ axis)
            if denom < 1e-6:
                continue
            t = float((target_s - pa) @ axis / denom)
            if 0.0 <= t <= 1.0:
                d = float(np.linalg.norm(target_s - (pa + t * axis)))
                if d < best[0]:
                    best = (d, [a, b], [1.0 - t, t], "belt_2d_segment")
        if best is not None and best[0] <= BELT_LOCAL_SNAP_PX:
            return _pack(best[1], best[2], best[3])

        dist_px = best[0] if best is not None else 0.0
        reasons.append("outside_taught_envelope")
        if fy < 0.14 or fy > 0.78:
            reasons.append("edge_unvalidated")
        if strict:
            self._raise_difficult(
                f"Góc khó: hộp ở (fx={fx:.3f}, fy={fy:.3f}) cách vùng đã dạy {dist_px:.1f} px (giới hạn {BELT_LOCAL_SNAP_PX:.0f} px). "
                "Không tự ý gắp — đã dừng gửi DeepSeek phân tích.",
                reasons, measurement, nearest=nearest[:4], hull_distance=dist_px,
            )
        return self._smooth_belt_fallback(raw_xy, fx, fy, reasons, measurement, nearest[:4], dist_px)

    def predict(self, center, *, aligned=True, belt=None, raw_center=None, found=None, strict=False):
        xy = np.asarray(center, float)
        if xy.shape != (2,) or not np.isfinite(xy).all():
            raise ValueError("Tâm hộp không hợp lệ.")
        if self.measured:
            aligned, strict = False, True
        if not aligned:
            raw_xy = np.asarray(raw_center, float) if raw_center is not None else xy
            return self._predict_belt_2d(raw_xy, belt, found=found, strict=strict)
        if self.points:
            if self.mapping.triangles:
                try:
                    return self.mapping.predict(center)
                except ValueError:
                    pass
            candidates = []
            for p in self.points:
                candidates.append((np.linalg.norm(xy-p["center_px"]), p["pose"][0], p["pose"][1:], p["above_pose"][1:], [p["id"]]))
            for a, b in combinations(self.points, 2):
                axis = np.subtract(b["center_px"], a["center_px"])
                if not 12 <= np.linalg.norm(axis) <= 45 or abs(a["pose"][0]-b["pose"][0]) > 3:
                    continue
                if a["pose"][1:] != b["pose"][1:] or a["above_pose"][1:] != b["above_pose"][1:]:
                    continue
                t = float((xy-a["center_px"]) @ axis / (axis @ axis))
                if 0 <= t <= 1:
                    d = np.linalg.norm(xy-(a["center_px"] + axis*t))
                    yaw = round((1-t)*a["pose"][0] + t*b["pose"][0])
                    candidates.append((d, yaw, a["pose"][1:], a["above_pose"][1:], [a["id"], b["id"]]))
            d, yaw, grip_rest, lift_rest, ids = min(candidates, key=lambda row: row[0])
            if d <= MAX_OFFSET:
                return dict(pose=[yaw, *grip_rest], above_pose=[yaw, *lift_rest],
                            method="segment" if len(ids)>1 else "nearest_snap", samples=ids)
            if belt and belt.get("visible") and not strict:
                raw_xy = np.asarray(raw_center, float) if raw_center is not None else xy
                return self._predict_belt_2d(raw_xy, belt, found=found, strict=False)
            nearest = sorted(
                (dict(id=p["id"], center_px=p["center_px"], dist_px=round(float(np.linalg.norm(xy - p["center_px"])), 1), pose=list(p["pose"]))
                 for p in self.points),
                key=lambda row: row["dist_px"],
            )
            self._raise_difficult(
                f"Hộp cách vùng đã dạy {d:.1f} px, giới hạn {MAX_OFFSET} px. Giữ băng dừng để DeepSeek phân tích.",
                ["outside_aligned_envelope"],
                {"aligned_px": [round(float(xy[0]), 1), round(float(xy[1]), 1)]},
                nearest=nearest[:4], hull_distance=d,
            )
        raw_xy = np.asarray(raw_center, float) if raw_center is not None else xy
        return self._predict_belt_2d(raw_xy, belt, found=found, strict=strict)

    def _stabilize_belt(self, belt):
        """Stabilize belt top/bottom edges so a parcel or rail reflection does not shift fy."""
        if not belt or not belt.get("visible") or "edges_px" not in belt:
            return belt
        edges = dict(belt["edges_px"])
        if self._locked_belt_edges is None:
            if edges["bottom"] > 335:
                edges["bottom"] = 318
            if edges["top"] <= 62:
                self._locked_belt_edges = dict(edges)
            return dict(belt, edges_px=edges)
        locked = self._locked_belt_edges
        # If the upper or lower belt edge inflated due to a parcel touching it, pin back to locked edges.
        if edges["top"] > locked["top"] + 5:
            edges["top"] = locked["top"]
        if edges["bottom"] > locked["bottom"] + 12 or edges["bottom"] < locked["bottom"] - 15:
            edges["bottom"] = locked["bottom"]
        if abs(edges["left"] - locked["left"]) <= 12:
            edges["left"] = locked["left"]
        return dict(belt, edges_px=edges)

    @staticmethod
    def _locate_belt_opencv(image, belt):
        """Fast (<1 ms) green-belt non-green footprint fallback for dark/taped or top-clipped boxes."""
        e = belt["edges_px"]
        h, w = image.shape[:2]
        hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
        green = (hsv[:, :, 0] >= 40) & (hsv[:, :, 0] <= 105) & (hsv[:, :, 1] >= 32) & (hsv[:, :, 2] >= 35)
        fg = ((~green) | (hsv[:, :, 2] < 55)).astype(np.uint8) * 255
        x1_roi = max(0, int(e["left"]) + 75)
        x2_roi = min(w, int(e["right"]) - 100)
        y1_roi = max(0, int(e["top"]) + 16)
        y2_roi = max(y1_roi + 40, int(e["bottom"]) - 25)
        roi = np.zeros((h, w), np.uint8)
        roi[y1_roi:y2_roi, x1_roi:x2_roi] = 255
        fg = cv2.bitwise_and(fg, roi)
        fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, np.ones((7, 7), np.uint8))
        fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))
        cnts, _ = cv2.findContours(fg, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        ir_x = e["left"] + 0.44 * max(1.0, e["right"] - e["left"])
        candidates = []
        for c in cnts:
            area = float(cv2.contourArea(c))
            x, y, bw, bh = cv2.boundingRect(c)
            if area < 4500 or area > 38000 or not (85 <= bw <= 235) or not (45 <= bh <= 210):
                continue
            hull = float(cv2.contourArea(cv2.convexHull(c)))
            solidity = area / max(1.0, hull)
            dark_ratio = float((hsv[y:y + bh, x:x + bw, 2] < 85).mean())
            if solidity < 0.72 or dark_ratio < 0.03:
                continue
            cx = float(x + bw / 2.0)
            y2 = float(y + bh)
            clipped_top = y <= y1_roi + 6
            cy_est = y2 - 80.0
            q_top = max(0.0, y2 - 165.0)
            quad = np.array([[x, q_top], [x + bw, q_top], [x + bw, y2], [x, y2]], dtype=float)
            candidates.append((abs(cx - ir_x), dict(
                status="located", center_px=[cx, cy_est], grasp_center_px=[cx, cy_est],
                raw=quad.tolist(), parcel=np.rint(quad).astype(np.int32),
                confidence=round(min(0.85, 0.55 + 0.3 * solidity), 3),
                angle_deg=90.0, clipped_top=clipped_top, detector="opencv_belt",
                aligned=False, belt=belt,
            )))
        if not candidates:
            return None
        return min(candidates, key=lambda item: item[0])[1]

    @staticmethod
    def _usb_outline(image, belt, center):
        """Cross-check the near-square parcel against the green deck, independently of QR."""
        edges = belt["edges_px"]
        hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
        mask = cv2.bitwise_not(cv2.inRange(hsv, (40, 32, 55), (105, 255, 255)))
        top, bottom = edges["top"] + 6, edges["bottom"] - 20
        left, right = edges["left"] + 75, edges["right"] - 75
        mask[:top] = mask[bottom:] = 0
        mask[:, :left] = mask[:, right:] = 0
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((13, 13), np.uint8))
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        candidates = []
        for contour in contours:
            area = cv2.contourArea(contour)
            if not 17000 <= area <= 38000:
                continue
            x, y, w, h = cv2.boundingRect(contour)
            if x <= left or y <= top or x+w >= right or y+h >= bottom:
                continue
            xy, (a, b), _ = cv2.minAreaRect(contour)
            if (min(a, b) < 145 or max(a, b) > 210 or area < .76*a*b
                    or area < .88*cv2.contourArea(cv2.convexHull(contour))):
                continue
            candidates.append((xy, contour))
        if len(candidates) != 1 or np.linalg.norm(np.subtract(candidates[0][0], center)) > 12:
            return None
        # Keep the same YOLO center that the operator used when teaching the arm.
        corners, angle = _contour_obb(candidates[0][1])
        return np.asarray(corners), angle

    def locate(self, image):
        belt = self._stabilize_belt(detect_belt_geometry(image))
        view = {"state": "raw"} if self.measured else check_view(self.ref, self.setup.camera_uid, image)
        if view["state"] == "ok":
            aligned = rectify(image, view)
            obj = ParcelOBBLocator.default().locate(aligned, allow_multiple=False, reject_glare=True)
            if obj["status"] != "located":
                return dict(obj, aligned=True, belt=belt)
            quad = np.asarray(obj["obb"])
            sides = np.linalg.norm(quad-np.roll(quad, 1, axis=0), axis=1)
            raw = project(np.linalg.inv(view["matrix"]), quad)
            if (obj["parcel_class"] != "parcel_ok" or obj["confidence"] < .8
                    or not 145 <= sides.min() <= 180 or not 170 <= sides.max() <= 205
                    or np.any(raw < 6) or np.any(raw >= [634,474])):
                return dict(status="unsuitable", message="Kích thước hoặc độ tin cậy khác mẫu hộp.",
                            aligned=True, belt=belt)
            return dict(status="located", center_px=obj["center_px"], raw=raw.tolist(),
                        error_px=view["error"], drift_px=view["drift"], matrix=view["matrix"],
                        parcel=np.rint(raw).astype(np.int32), aligned=True, belt=belt)
        if not belt["visible"]:
            return dict(status="scene_changed", message=view.get("message") or belt["message"],
                        aligned=False, belt=belt)
        edges = belt["edges_px"]
        h, w = image.shape[:2]

        def valid_on_belt(cand):
            if (not cand.get("obb")
                    or cand.get("parcel_class") not in ("parcel_ok", "parcel_damaged")
                    or cand.get("confidence", 0) < 0.25):
                return None
            q = np.asarray(cand["obb"], dtype=float)
            sides = np.linalg.norm(q - np.roll(q, 1, axis=0), axis=1)
            x1, y1, x2, y2 = cand.get("bbox", [q[:, 0].min(), q[:, 1].min(), q[:, 0].max(), q[:, 1].max()])
            bw, bh = x2 - x1, y2 - y1
            clipped_top = bool(cand.get("clipped_top")) or (
                y1 <= 6 and x1 > 6 and x2 < w - 6 and y2 < h - 6
            )
            # Reject lifted/flying/blurred boxes clipped on left/right/bottom or oversized close to the lens.
            if cand.get("partial") and not clipped_top:
                return None
            if clipped_top and (bw > 235 or y2 < edges["top"] + 40 or float(cand.get("area", 0)) > 38000):
                return None
            cx, cy = cand.get("raw_center_px") or cand["center_px"]
            if (75 <= sides.min() <= 240 and 90 <= sides.max() <= 280
                    and edges["left"] - 40 <= cx <= edges["right"] + 40
                    and (y1 <= 6 or edges["top"] - 60 <= cy <= edges["bottom"] + 60)
                    and np.all(q[:, 0] >= 1) and np.all(q[:, 0] < w - 1)
                    and np.all(q[:, 1] >= (0 if clipped_top else 1)) and np.all(q[:, 1] < h - 1)):
                cy_grasp = min(float(cy), float(y2) - 80.0) if clipped_top else float(cy)
                return cand, q, [float(cx), float(cy_grasp)], clipped_top
            return None

        # Single YOLO-OBB call with lower threshold & both ok/damaged classes.
        scan = ParcelOBBLocator.default().locate(image, conf=0.25, allow_multiple=True, reject_glare=True)
        raw_objs = scan.get("objects") or ([scan] if scan.get("status") == "located" else [])
        matches = [m for m in (valid_on_belt(c) for c in raw_objs) if m is not None]
        if self.measured and len(matches) > 1:
            return dict(status="multiple", aligned=False, belt=belt)
        if matches:
            ir_x = edges["left"] + 0.44 * max(1.0, edges["right"] - edges["left"])
            cand, quad, grasp_xy, clipped_top = min(
                matches, key=lambda m: abs(m[2][0] - ir_x) - 35.0 * float(m[0].get("confidence", 0)),
            )
            # Square boxes can yield a diagonal OBB even when the visible edges are straight.
            angle = cand.get("angle_deg")
            outline = None
            if self.measured and not clipped_top and cand["confidence"] >= .55:
                outline = self._usb_outline(image, belt, grasp_xy)
                if outline is not None:
                    quad, angle = outline
            # Refine top-clipped horizontal/bottom center with fast OpenCV belt footprint when available.
            if clipped_top:
                cv_ref = self._locate_belt_opencv(image, belt)
                if cv_ref is not None and abs(cv_ref["grasp_center_px"][0] - grasp_xy[0]) <= 35:
                    grasp_xy = [
                        0.5 * (grasp_xy[0] + cv_ref["grasp_center_px"][0]),
                        cv_ref["grasp_center_px"][1],
                    ]
            return dict(
                status="located", center_px=grasp_xy, grasp_center_px=grasp_xy,
                raw=quad.tolist(), confidence=cand.get("confidence"),
                angle_deg=angle, clipped_top=clipped_top, outline_confirmed=outline is not None,
                detector="yolo_obb", parcel=np.rint(quad).astype(np.int32),
                aligned=False, belt=belt,
            )
        # Stage B: if YOLO missed a dark/taped box on the belt (and it wasn't a lifted/blurred partial),
        # fall back to <1 ms OpenCV non-green footprint segmentation on the belt deck.
        if scan.get("status") == "partial" and not scan.get("clipped_top"):
            return dict(scan, aligned=False, belt=belt)
        cv_found = self._locate_belt_opencv(image, belt)
        if cv_found is not None:
            return cv_found
        if scan.get("status") == "partial":
            return dict(scan, aligned=False, belt=belt)
        if scan.get("status") == "located":
            return dict(status="unsuitable", message="Kích thước hoặc vị trí hộp chưa nằm gọn trên băng chuyền.",
                        aligned=False, belt=belt)
        return dict(scan, aligned=False, belt=belt)

    def check_open(self, before, now, found):
        if found.get("aligned", True) and "matrix" in found:
            view = check_view(self.ref, self.setup.camera_uid, now)
            if view["state"] != "ok":
                raise ValueError("Không thấy đủ mốc khi kẹp mở.")
            grid = probes(now.shape[:2])
            if np.linalg.norm(project(np.array(view["matrix"]), grid) -
                              project(np.array(found["matrix"]), grid), axis=1).max() > 2:
                raise ValueError("Camera dịch trong lúc hạ kẹp.")
            quad = np.asarray(found["raw"])
            x, y = np.rint(quad.mean(axis=0)).astype(int)
            old = cv2.cvtColor(before, cv2.COLOR_BGR2GRAY)
            gray = cv2.cvtColor(now, cv2.COLOR_BGR2GRAY)
            patch = old[y-64:y+48, x-54:x+54]
            search = gray[y-74:y+58, x-64:x+64]
            _, score, _, pos = cv2.minMaxLoc(cv2.matchTemplate(search, patch, cv2.TM_CCOEFF_NORMED))
            if patch.std() < 20 or score < .88 or np.linalg.norm(np.subtract(pos, [10,10])) > 4:
                raise ValueError("Hộp đã dịch hoặc bị che khi hạ kẹp.")
            pins = []
            for template, left in zip(self.pins, (x-175, x+65)):
                top = y-74
                area = gray[top:y+100, left:left+110]
                _, score, _, (u,v) = cv2.minMaxLoc(cv2.matchTemplate(area, template, cv2.TM_CCOEFF_NORMED))
                if score < .85:
                    raise ValueError("Chưa nhìn rõ cả hai chốt kẹp.")
                pins.append([left+u+18, top+v+24])
            (lx,ly),(rx,ry) = pins
            if (not 215 <= rx-lx <= 275 or abs(ly-ry)>16 or abs((lx+rx)/2-x)>13
                    or abs((ly+ry)/2-y)>34 or lx+18 >= quad[:,0].min() or rx-18 <= quad[:,0].max()):
                raise ValueError("Hai má kẹp chưa bao trọn hộp.")
            return np.array(pins)
        # The pre-approach frame is only a motion reference. Compare pins and box
        # in the same exposure, since the earlier OBB may have different corners.
        if self.measured and (before is None or "raw" not in found):
            raise ValueError("Thiếu ảnh đối chiếu trước khi hạ kẹp.")
        belt = detect_belt_geometry(now)
        if not belt["visible"]:
            raise ValueError("Mất hình băng chuyền khi hạ kẹp.")
        if before is not None and "raw" in found:
            quad = np.asarray(found["raw"], dtype=float)
            x, y = np.rint(quad.mean(axis=0)).astype(int)
            h, w = now.shape[:2]
            if 50 <= y <= h - 50 and 50 <= x <= w - 50:
                old = cv2.cvtColor(before, cv2.COLOR_BGR2GRAY)
                gray = cv2.cvtColor(now, cv2.COLOR_BGR2GRAY)
                patch = old[y-34:y+34, x-34:x+34]
                search = gray[max(0, y-50):min(h, y+50), max(0, x-50):min(w, x+50)]
                if patch.size and search.shape[0] >= patch.shape[0] and search.shape[1] >= patch.shape[1] and patch.std() >= 15:
                    _, score, _, pos = cv2.minMaxLoc(cv2.matchTemplate(search, patch, cv2.TM_CCOEFF_NORMED))
                    exp_x = (x - 34) - max(0, x - 50)
                    exp_y = (y - 34) - max(0, y - 50)
                    if score < 0.65 or np.linalg.norm(np.subtract(pos, [exp_x, exp_y])) > 18:
                        raise ValueError("Hộp bị dịch mạnh khi hạ kẹp.")
            if self.measured:
                current = self.locate(now)
                if (current.get("status") != "located" or current.get("clipped_top")
                        or current.get("detector") != "yolo_obb"
                        or current.get("confidence", 0) < DIFFICULT_MIN_CONFIDENCE):
                    raise ValueError("Chưa thấy rõ một hộp giữa hai má kẹp.")
                quad = np.asarray(current["raw"], dtype=float)
                old_center = found.get("grasp_center_px", found.get("center_px", [x, y]))
                shift = np.linalg.norm(np.subtract(current["center_px"], old_center))
                if not np.isfinite(shift) or shift > 18:
                    raise ValueError(f"Tâm hộp dịch {shift:.1f} px khi hạ kẹp, giới hạn 18 px.")
                x, y = np.rint(quad.mean(axis=0)).astype(int)
                pins = []
                gray = cv2.cvtColor(now, cv2.COLOR_BGR2GRAY)
                for template, left in zip(self.pins, (x-200, x+60)):
                    top = max(0, y-120)
                    area = gray[top:y+100, max(0, left):left+140]
                    if any(a < b for a, b in zip(area.shape, template.shape)):
                        raise ValueError("Kẹp ngoài vùng quan sát.")
                    _, score, _, (u,v) = cv2.minMaxLoc(cv2.matchTemplate(area, template, cv2.TM_CCOEFF_NORMED))
                    if score < .80:
                        raise ValueError("Chưa nhìn rõ cả hai chốt kẹp.")
                    pins.append([max(0, left)+u+18, top+v+24])
                (lx,ly),(rx,ry) = pins
                dx, dy = (lx+rx)/2-x, (ly+ry)/2-y
                left_gap = quad[:, 0].min() - (lx+18)
                right_gap = (rx-18) - quad[:, 0].max()
                if not 235 <= rx-lx <= 305 or abs(ly-ry) > 40:
                    raise ValueError(f"Chốt kẹp cách nhau {rx-lx} px, lệch cao {abs(ly-ry)} px.")
                if abs(dx) > 16 or abs(dy) > 45:
                    raise ValueError(f"Kẹp lệch tâm hộp {dx:+.1f} px ngang, {dy:+.1f} px dọc (giới hạn 16 và 45 px).")
                if min(left_gap, right_gap) <= 0:
                    raise ValueError(f"Hai má kẹp chưa bao trọn hộp. Khe trái {left_gap:.1f} px, phải {right_gap:.1f} px.")
                return np.asarray(pins)
            return np.array([[x - 100, y], [x + 100, y]], dtype=float)
        cx, cy = belt["center_px"]
        return np.array([[cx - 100, cy], [cx + 100, cy]], dtype=float)
