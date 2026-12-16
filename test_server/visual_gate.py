"""Closed-loop pre-grasp check for the measured black jaws and purple cylinder."""
from __future__ import annotations

import math
import time
from collections import deque
from functools import lru_cache

import cv2
import numpy as np

from test_server.grasp_observation import measure_open_grip
from test_server.pick_history import superseded
from test_server.picking import decode_jpeg
from test_server.view_alignment import check_view, lift_view, probes, project

# Ratios are measured relative to the visible distance between pivots.
# These are acceptance limits, not a pixel-to-servo conversion.
SIDE_TOLERANCE = .019
RIM_TOLERANCE = .035
SETTLE = .18
WAIT_LIMIT = 2.35  # Firmware withdraws permission independently at 3 s.


@lru_cache(maxsize=32)
def _reference(jpeg):
    return measure_open_grip(decode_jpeg(jpeg))


def check_object_position(measurement, view, expected):
    # S4 is fixed at 90° on the taught line. In the registered frame the
    # lower pivots are nearly horizontal. A diagonal to an upper linkage
    # screw can look like the only pair when the lower screw is obscured.
    a, b, center = project(np.array(view["matrix"]), [*measurement["pins_px"], measurement["bottom_px"]])
    if b[0] <= a[0] or abs(b[1] - a[1]) > .25 * (b[0] - a[0]):
        raise ValueError("Hai chốt không cùng hàng. Kiểm tra lại ảnh kẹp mở.")
    bx, by = expected
    if abs(center[0]-bx) > 19 or abs(center[1]-by-100) > 14:
        raise ValueError("Trụ đã dịch khỏi vị trí trước khi hạ tay.")


def manual_references(vision):
    for point in vision.points:
        ref = point["trial"].get("open_reference")
        if not ref or point["pose"][:5] != ref["pose"][:5]:
            continue
        if superseded(dict(x=point["center_px"][0], y=point["center_px"][1],
                           pose=point["pose"], above_pose=point["above_pose"],
                           reviewed_at=None, at=point["captured_at"]), vision.reviews):
            continue
        yield point["center_px"], ref["measurement"]


def approved_references(vision, center):
    """Use only verified, approved pre-close photos from this calibration."""
    refs = [(math.dist(center, xy), ref) for xy, ref in manual_references(vision)
            if math.dist(center, xy) <= 55]
    refs.sort(key=lambda r: r[0])
    for r in sorted(vision.reviews, key=lambda r: math.dist(center, (r["x"], r["y"]))):
        distance = math.dist(center, (r["x"], r["y"]))
        if distance > 55:
            break
        if (r["rating"] != "good" or r["outcome"] != "success" or r["feedback"] != 1
                or r.get("photo_stage") != "preclose" or superseded(r, vision.reviews)):
            continue
        jpeg = vision.history.photo(r["id"], "confirm")
        if not jpeg:
            continue
        try:
            refs.append((distance, _reference(jpeg)))
        except (ValueError, cv2.error):
            continue
    if not refs:
        raise ValueError("Thiếu mẫu kẹp mở gần vị trí này. Vào Dạy điểm, ghi kẹp mở rồi xác nhận đã nâng trụ.")
    return sorted(refs, key=lambda r: r[0])[:8]


def relative_error(measured, refs):
    """Compare like viewpoints. Perspective makes zero pixel offset a poor target."""
    side, rim, weights = [], [], []
    axis = np.diff(measured["pins_px"], axis=0)[0] / measured["span_px"]
    for distance, ref in refs:
        other = np.diff(ref["pins_px"], axis=0)[0] / ref["span_px"]
        if not .88 <= measured["span_px"]/ref["span_px"] <= 1.12 or axis @ other < .985:
            continue
        weights.append(1 / (64 + distance**2))
        side.append(ref["lateral_ratio"])
        rim.append(ref["rim_ratio"])
    if not weights:
        raise ValueError("Góc nhìn kẹp khác mẫu đã xác nhận.")
    return (float(measured["lateral_ratio"] - np.average(side, weights=weights)),
            float(measured["rim_ratio"] - np.average(rim, weights=weights)))


def _local_yaw(trial):
    """Estimate only base rotation inside a triangle of verified manual grips."""
    if trial.prediction["method"] != "delaunay":
        return None
    vision = trial.vision
    manual = []
    for p in vision.points:
        ref = p["trial"].get("open_reference")
        x, y = p["center_px"]
        if (not ref or p["trial"].get("source") or math.dist(trial.center, (x,y)) > 55
                or ref.get("pose") != p["pose"][:5]+[63] or p["pose"][0] != p["above_pose"][0]
                or superseded(dict(x=x, y=y, pose=p["pose"], above_pose=p["above_pose"],
                                   at=p["captured_at"], reviewed_at=None), vision.reviews)):
            continue
        manual.append(p)
    if len(manual) < 6:
        return None
    try:
        active = vision.mapping.contributors(trial.center)
    except ValueError:
        return None
    ids = {p["id"] for p in manual}
    if len(active) != 3 or any(p["id"] not in ids for p, _ in active):
        return None
    xy = np.array([p["center_px"] for p in manual], float)
    xy -= xy.mean(axis=0)
    if np.linalg.svd(xy, compute_uv=False)[-1] < 16:
        return None
    design = np.column_stack((xy, np.ones(len(xy))))
    yaw = np.array([p["pose"][0] for p in manual])
    coeff = np.linalg.lstsq(design, yaw, rcond=None)[0]
    if np.max(np.abs(design @ coeff - yaw)) > 1:
        return None
    bounds = [p["pose"][0] for p, _ in active]
    return coeff[:2], min(bounds), max(bounds)


def choose_action(trial, measured, side, rim, previous):
    if abs(rim) > RIM_TOLERANCE:
        return "BACK", "Độ sâu trên ảnh khác mẫu. Giữ kẹp mở và rút tay."
    if abs(side) <= SIDE_TOLERANCE and (previous is None or abs(side) < abs(previous)):
        return "CLOSE", "Ba ảnh ổn định, độ lệch trong giới hạn. Cho phép đóng kẹp."
    if previous is not None:
        return "BACK", "Đã chỉnh một lần nhưng chưa khớp. Rút tay."
    vision = trial.vision
    if trial.prediction["method"] in {"edge_taught", "nearest_snap", "affine"}:
        return "BACK", "Thiếu dữ liệu để chỉnh tại biên. Rút tay."
    if vision.fit:
        gradient, low, high = vision.fit.coeff[:2,0], vision.fit.low[0], vision.fit.high[0]
    else:
        local = _local_yaw(trial)
        if local is None:
            return "BACK", "Thiếu mẫu để xác nhận góc đế. Rút tay."
        gradient, low, high = local
    # Project the jaw axis into the original teaching view. The fitted yaw
    # gradient comes only from measured samples (not the learned corrections).
    a, b = project(np.array(trial.initial_view["matrix"]), measured["pins_px"])
    gain = float((b-a) @ gradient)
    delta = side * gain
    if not .6 <= abs(delta) <= 1.4:
        return "BACK", "Không thể xác nhận bước chỉnh 1°. Rút tay."
    direction = 1 if delta > 0 else -1
    grip, lift = [list(p) for p in trial.expected[:2]]
    grip[0] += direction
    lift[0] += direction
    if (not low <= grip[0] <= high
            or any(math.dist(trial.center, (r["x"], r["y"])) <= 8
                   and r["pose"] == grip and r["above_pose"] == lift
                   and (r["rating"] in {"bad", "needs_tune"} or r["feedback"] == -1)
                   for r in vision.reviews)):
        return "BACK", "Góc chỉnh vượt mẫu hoặc từng gắp hụt. Rút tay."
    return ("PLUS" if direction > 0 else "MINUS"), f"Nâng kẹp mở, chỉnh đế {direction:+d}° và đo lại."


class VisualCheck:
    def __init__(self, trial):
        self.token = trial.key.removeprefix("auto-")
        self.refs = approved_references(trial.vision, trial.center)
        self.phase = "descent"
        self.round = 0
        self.opened = self.pose_at = self.deadline = 0.
        self.frames = deque(maxlen=3)
        self.trace = []
        self.problem = "Chưa có ba ảnh rõ và ổn định."
        self.previous = None

    def report(self, trial, line):
        if line.startswith("SORT:OPEN:"):
            if self.phase != "descent" or line != f"SORT:OPEN:{self.token}:{self.round}":
                raise ValueError("ESP32 báo sai lượt kiểm tra kẹp.")
            self.opened = time.time()
            self.deadline = time.monotonic() + WAIT_LIMIT
            self.phase = "checking"
            self.pose_at = 0.
            self.frames.clear()
        elif self.phase == "checking" and line.startswith("SORT:POSE:"):
            if line != trial.open_pose_line:
                raise ValueError("Tư thế tay thay đổi khi đang kiểm tra kẹp mở.")
            self.pose_at = time.time()
        elif self.phase not in ("closing", "returning") and line == "SORT:DONE":
            raise ValueError("ESP32 kết thúc trước khi xác nhận đóng kẹp.")

    def measure(self, trial, jpeg):
        image = decode_jpeg(jpeg)
        if image is None or image.shape[1::-1] != trial.vision.setup.frame_size:
            raise ValueError("Ảnh kiểm tra kẹp sai kích thước.")
        view = check_view(trial.vision.ref, trial.vision.setup.camera_uid, image)
        if view["state"] != "ok":
            view = lift_view(trial.vision.ref, image, trial.initial_view)
        if not view:
            raise ValueError("Chưa xác nhận được mốc cố định khi hạ tay.")
        grid = probes(image.shape[:2])
        before = project(np.array(trial.initial_view["matrix"]), grid)
        now = project(np.array(view["matrix"]), grid)
        if np.linalg.norm(before-now, axis=1).max() > 2:
            raise ValueError("Camera đã dịch chuyển trong lúc hạ tay.")
        measurement = measure_open_grip(image, before=decode_jpeg(trial.jpeg))
        # Distinguish a small jaw offset from an object pushed during descent.
        check_object_position(measurement, view, trial.center)
        return measurement

    def evaluate(self, trial, measurement, stamp):
        if self.frames and (stamp <= self.frames[-1][0] or stamp-self.frames[-1][0] > .16):
            self.frames.clear()
        self.frames.append((stamp, measurement))
        if len(self.frames) < 3:
            return None
        pins = np.array([m["pins_px"] for _, m in self.frames])
        features = np.array([[m["lateral_ratio"], m["rim_ratio"]] for _, m in self.frames])
        if np.ptp(pins, axis=0).max() > 4 or np.ptp(features, axis=0).max() > .015:
            self.problem = "Vị trí trụ hoặc hai má kẹp chưa ổn định."
            return None
        stable = dict(measurement)
        stable["lateral_ratio"], stable["rim_ratio"] = np.median(features, axis=0).tolist()
        side, rim = relative_error(stable, self.refs)
        action, reason = choose_action(trial, stable, side, rim, self.previous)
        self.trace.append(dict(measurement=stable, side_error=round(side, 5),
                               rim_error=round(rim, 5), action=action, reason=reason,
                               pose=trial.expected[0][:], at=stamp))
        return action, reason

    def commit(self, trial, action):
        if action in ("MINUS", "PLUS"):
            self.previous = self.trace[-1]["side_error"]
            trial.correct_yaw(1 if action == "PLUS" else -1)
            self.round += 1
            self.phase = "descent"
        else:
            self.phase = "closing" if action == "CLOSE" else "returning"
