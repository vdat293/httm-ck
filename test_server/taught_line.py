"""Interpolate paired grasp and lift poses in the registered camera view."""
from types import SimpleNamespace

import cv2
import numpy as np

from test_server.belt_detection import ParcelOBBLocator
from test_server.pick_samples import SampleMap
from test_server.pick_history import PickHistory, apply_review_adjustment, prefer_verified, superseded
from test_server.picking import PickVision, decode_jpeg
from test_server.teach import MAX_OFFSET, match_trial, normalize_cylinder
from test_server.view_alignment import check_view, project, rectify, same_camera_model


AUTO_BELT_SPEED_PCT = 70


class PoseFit:
    """Bounded affine extension of the manual calibration for one camera and cylinder."""

    @classmethod
    def build(cls, points):
        if len(points) < 6:
            return None
        xy = np.asarray([p["center_px"] for p in points], float)
        origin = xy.mean(axis=0)
        design = np.column_stack((xy-origin, np.ones(len(xy))))
        # A nearly straight row cannot constrain a two-dimensional model.
        if np.linalg.svd(xy-origin, compute_uv=False)[-1] < 2*MAX_OFFSET:
            return None
        angles = np.array([p["pose"]+p["above_pose"] for p in points])
        inverse = np.linalg.pinv(design)
        coeff = inverse @ angles
        if np.abs(design @ coeff - angles).max() > 2:
            return None
        model = cls()
        model.ids = [p["id"] for p in points]
        model.origin, model.coeff = origin, coeff
        model.cov = inverse @ inverse.T
        limits = np.column_stack((angles, angles[:,6:]-angles[:,:6]))
        model.low, model.high = limits.min(axis=0), limits.max(axis=0)
        model.start = np.maximum(xy.min(axis=0)-MAX_OFFSET, 0)
        model.end = np.minimum(xy.max(axis=0)+MAX_OFFSET, [639,479])
        return model

    def evaluate(self, xy):
        rows = np.column_stack((xy-self.origin, np.ones(len(xy))))
        raw = rows @ self.coeff
        poses = np.rint(raw).astype(int)
        # Round the relative motion once. Independent rounding of grip and lift
        # can otherwise introduce an extra degree at alternating pixels.
        delta = np.rint(raw[:,6:]-raw[:,:6]).astype(int)
        poses[:,6:] = poses[:,:6]+delta
        values = np.column_stack((poses, delta))
        # Bound uncertainty amplification, every joint and the grip-to-lift changes.
        leverage = np.sum((rows @ self.cov)*rows, axis=1)
        valid = ((leverage <= 1.6) & (values >= self.low).all(axis=1)
                 & (values <= self.high).all(axis=1)
                 & (xy >= self.start).all(axis=1) & (xy <= self.end).all(axis=1))
        return valid, poses

    def predict(self, center):
        valid, poses = self.evaluate(center[None,:])
        if not valid[0]:
            raise ValueError("Tâm vật vượt giới hạn ước tính từ các góc đã dạy.")
        angles = poses[0].tolist()
        return dict(pose=angles[:6], above_pose=angles[6:], samples=self.ids, method="affine")

    def outlines(self):
        # Display only. The controller evaluates the full-precision measured center.
        x,y = self.start.astype(int)
        right,bottom = self.end.astype(int)
        grid = np.mgrid[y:bottom+1:2,x:right+1:2]
        xy = grid[::-1].reshape(2,-1).T
        valid,_ = self.evaluate(xy)
        mask = valid.reshape(grid.shape[1:]).astype(np.uint8)
        contours,_ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        return [(c.reshape(-1,2)*2+[x,y]).tolist() for c in contours if len(c)>=3]


class TaughtLine:
    # The shared route is calibrated for the purple cylinder.
    AUTO_BELT_SPEED_PCT = AUTO_BELT_SPEED_PCT
    HOME = [77, 77, 100, 78, 90, 90]
    WAYPOINT = [77, 45, 60, 103, 90, 63]
    # Operator's shared drop pose from the ESP32 position report.
    DROP = [5, 21, 0, 150, 90, 90]
    description = f"Auto · Băng {AUTO_BELT_SPEED_PCT}% · Dừng theo IR · Đọc QR và gắp tới điểm thả chung."
    zone_for = staticmethod(PickVision.zone_for)

    @classmethod
    def validate_trial(cls, p):
        trial = p["trial"]
        if p.get("outputs") != "111111" or trial.get("open_angle") != cls.WAYPOINT[5]:
            raise ValueError("Cần xác nhận xung cả 6 khớp và góc mở kẹp 63°.")
        grip, lift = p["pose"], trial.get("lift_pose")
        for pose in (grip, lift):
            if not pose or len(pose) != 6 or not all(type(a) is int and 0 <= a <= 180 for a in pose):
                raise ValueError("Góc gắp hoặc nâng không hợp lệ.")
            if pose[4:] != [90, 96]:
                raise ValueError("Giữ S4 ở 90° và S5 ở 96° khi gắp và nâng trụ tím.")
        if grip[0] != lift[0] or grip == lift:
            raise ValueError("Nâng vật khỏi băng, giữ nguyên góc đế S0 khi nâng.")

    def __init__(self, uid, reference, points, *, store=None):
        self.store = store
        all_points = [dict(p, above_pose=p["trial"].get("lift_pose")) for p in points if p.get("trial")]
        self.history = PickHistory(store) if store else None
        if self.history and reference:
            self.history.initialize()
            poisoned = self.history.rejected_sample_ids(reference["camera"], reference["group_name"])
            if poisoned:
                cleaned = [p for p in all_points if not (p["trial"].get("source") == "auto" and p["id"] in poisoned)]
                if len(cleaned) >= 2:
                    all_points = cleaned
        self.points = all_points
        if not reference or not same_camera_model(uid, reference["camera"]) or len(self.points) < 2:
            raise ValueError("Cần khung chuẩn và ít nhất hai mẫu gắp và nâng cho camera này.")
        for p in self.points:
            self.validate_trial(p)
        self.ref = reference
        self.setup = SimpleNamespace(camera_uid=uid, frame_size=(640,480), poses={"transit":self.HOME})
        self.scores = []
        self.reviews = []
        if self.history:
            self.refresh_history()
        self.mapping = SampleMap(self.points, self.setup.frame_size)
        self._top_references = {}
        # A new point can split a valid triangle into very narrow triangles
        # that the mesh excludes. Keep the original calibration as a fallback.
        manual = [p for p in self.points if p["trial"].get("source") != "auto"]
        self.original = (TaughtLine(uid, reference, manual)
                         if 2 <= len(manual) < len(self.points) else None)
        # Never bootstrap the extrapolation range with the model's own predictions.
        self.fit = self.original.fit if self.original else (PoseFit.build(manual) if self.mapping.triangles else None)
        if not self.mapping.triangles:
            # Order collinear samples along their longest axis, including horizontal rows.
            axis = int(np.argmax(np.ptp(self.mapping.vertices, axis=0)))
            self.row = sorted(self.points, key=lambda p: p["center_px"][axis])
            if np.linalg.norm(np.subtract(self.row[-1]["center_px"], self.row[0]["center_px"])) <= 2*MAX_OFFSET:
                raise ValueError("Các mẫu gắp quá gần nhau.")

    @staticmethod
    def detect_aligned(image, *, include_contour=False):
        # Share the confidence threshold and glare checks with the live preview.
        target = ParcelOBBLocator.default().locate(image, conf=.60, reject_glare=True,
                                                   allow_multiple=False, include_contour=include_contour)
        return normalize_cylinder(target, image)

    @staticmethod
    def ambiguous_reflection(found):
        # Never choose one of several boxes. Allow a fresh frame only if
        # the extra box is weak and exactly one object is well recognized.
        objects = found.get("objects", [])
        return (found["status"] == "multiple" and len(objects) == 2
                and sum(obj.get("confidence", 1) >= .80 for obj in objects) == 1)

    @staticmethod
    def _top_body(aligned, center):
        """Return the width and lower rim of one complete body below the roller."""
        if aligned is None or aligned.shape[:2] != (480, 640):
            return None
        mask = cv2.inRange(cv2.cvtColor(aligned, cv2.COLOR_BGR2HSV), (105,55,40), (148,255,255))
        mask[:65] = 0
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((5,5), np.uint8))
        components = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
        bodies = [c for c in components if cv2.contourArea(c) >= 5500]
        if len(bodies) != 1:
            return None
        x, y, width, height = cv2.boundingRect(bodies[0])
        if not (140 <= width <= 175 and height >= 105 and abs(x + width/2 - center[0]) <= MAX_OFFSET):
            return None
        return width, y + height

    def _interpolated_top(self, aligned, center):
        """Match the lower rim to the same local triangle as the grip and lift."""
        if self.store is None:
            return False
        try:
            active = self.mapping.contributors(center)
        except ValueError:
            return False
        top = [np.asarray(p["center_px"], float) for p, _ in active if p["trial"].get("edge") == "top"]
        if len(top) < 2:
            return False
        if len(top) == 2:
            # Stay between the taught edge positions and within two snap
            # tolerances of their segment, even for a long, thin triangle.
            axis = top[1] - top[0]
            t = (center-top[0]) @ axis / (axis @ axis)
            if not 0 <= t <= 1 or np.linalg.norm(center - (top[0] + t*axis)) > 2*MAX_OFFSET:
                return False
        body = self._top_body(aligned, center)
        if body is None or not 92 <= body[1] - center[1] <= 110:
            return False
        expected = np.zeros(2)
        for point, weight in active:
            xy, trial = point["center_px"], point["trial"]
            reference = trial.get("open_reference")
            if (trial.get("source") or trial.get("photo_stage") != "before" or not reference
                    or reference.get("pose") != point["pose"][:5] + [self.WAYPOINT[5]]
                    or np.linalg.norm(np.subtract(xy, center)) > 4*MAX_OFFSET
                    or superseded(dict(x=xy[0], y=xy[1], pose=point["pose"],
                                       above_pose=point["above_pose"], reviewed_at=None,
                                       at=point.get("captured_at", 0)), self.reviews)):
                return False
            key = point["id"]
            if key not in self._top_references:
                self._top_references[key] = self._top_body(decode_jpeg(self.store.photo(key)), xy)
            shape = self._top_references[key]
            if shape is None or not 92 <= shape[1] - xy[1] <= 110:
                return False
            expected += weight * np.asarray(shape)
        return bool(abs(body[0]-expected[0]) <= MAX_OFFSET and abs(body[1]-expected[1]) <= 3)

    def top_edge_supported(self, aligned, found, contour):
        """An OBB corner can leave the raw frame while the cylinder body
        and the lower rim are visible. Verify both against the taught view.
        """
        raw = contour.reshape(-1, 2)
        w, h = self.setup.frame_size
        if (raw[:, 0].min() < 6 or raw[:, 0].max() >= w-6 or raw[:, 1].max() >= h-6
                or not -20 <= raw[:, 1].min() < 6):
            return False
        center = np.asarray(found["center_px"])
        nearby = [p for p in self.points if p["trial"].get("photo_stage") == "before"
                  and np.linalg.norm(center-p["center_px"]) <= MAX_OFFSET]
        if not nearby:
            return self._interpolated_top(aligned, center)
        body = self._top_body(aligned, center)
        if body is None:
            return False
        width, rim = body
        offset = rim - center[1]
        if abs(offset - 102) <= MAX_OFFSET:
            return True
        # edge_center keeps the original OBB center from 92 px onward.
        # In the 92–94 px gap require the actual registered pre-grasp photo
        # of a nearby manually taught lift, not an extrapolated pose.
        if self.store is None or not 92 <= offset < 102 - MAX_OFFSET:
            return False
        point = min(nearby, key=lambda p: np.linalg.norm(center-p["center_px"]))
        trial = point["trial"]
        if trial.get("source") or not trial.get("open_reference"):
            return False
        reference = self._top_body(decode_jpeg(self.store.photo(point["id"])), point["center_px"])
        if reference is None:
            return False
        ref_width, ref_rim = reference
        return (abs(ref_width - width) <= MAX_OFFSET and abs(ref_rim - rim) <= MAX_OFFSET
                and abs(ref_rim - point["center_px"][1] - offset) <= 3)

    def locate(self, image):
        if image is None or image.shape[1::-1] != self.setup.frame_size:
            return {"status":"size_changed"}
        view = check_view(self.ref, self.setup.camera_uid, image)
        if view["state"] != "ok":
            return {"status":"scene_changed", "message":view["message"]}
        # Exclude weak detections from glare on the belt. The object itself
        # must also pass the stricter class, confidence, area and colour checks.
        aligned = rectify(image, view)
        found = self.detect_aligned(aligned, include_contour=True)
        if found["status"] != "located":
            return found
        match = match_trial(found, aligned, self.points)
        if "message" in match:
            return {"status":"unsuitable", "message":match["message"]}
        # Detection, interpolation and learning use the teaching frame. Only QR
        # containment needs the contour in the original, unwarped camera image.
        inverse = np.linalg.inv(np.asarray(view["matrix"]))
        raw = project(inverse, [found["center_px"]])[0]
        contour = project(inverse, found["parcel"])
        if (found.get("rim_verified") and not self.edge_sample(found["center_px"], "top")
                and not self._interpolated_top(aligned, found["center_px"])):
            x, y = found["center_px"]
            return {"status":"partial", "message":f"Đã thấy trụ tại ({x:.0f}, {y:.0f}). Chọn Dạy mép trên để ghi góc gắp và nâng."}
        if np.any(contour < 6) or np.any(contour >= np.asarray(self.setup.frame_size) - 6):
            if not self.top_edge_supported(aligned, found, contour):
                x, y = found["center_px"]
                return {"status": "partial", "message": f"Đã thấy trụ sát mép tại ({x:.0f}, {y:.0f}). Cần thấy đủ mã QR và dạy điểm gắp ở đây."}
            contour[..., 1] = np.maximum(contour[..., 1], 0)
        found["parcel"] = np.rint(contour).astype(np.int32)
        found["alignment"] = dict(method=view["method"], error=view["error"], drift=view["drift"],
                                  raw_px=raw.tolist(), corrected_px=found["center_px"])
        return found

    @staticmethod
    def combine(previous, found):
        # Both detections have already been independently registered to the
        # original reference, even if the camera moved between exposures.
        center = [(a+b)/2 for a,b in zip(previous["center_px"],found["center_px"])]
        return {**found, "center_px": center}

    def _segment(self, center):
        candidates = []
        for a, b in zip(self.row, self.row[1:]):
            start = np.asarray(a["center_px"], float)
            axis = b["center_px"] - start
            t = float(np.clip((center - start) @ axis / (axis @ axis), 0, 1))
            aim = start + t * axis
            candidates.append((np.linalg.norm(aim - center), aim, a, b, t))
        distance, aim, a, b, t = min(candidates, key=lambda item: item[0])
        if distance > MAX_OFFSET:
            delta = aim - center
            side = "trái" if delta[0] < 0 else "phải"
            raise ValueError(
                f"Tâm vật ({center[0]:.0f}, {center[1]:.0f}) ngoài dải gắp. Điểm gần nhất "
                f"({aim[0]:.0f}, {aim[1]:.0f}) ở bên {side} {abs(delta[0]):.0f} px, "
                f"lệch dọc {abs(delta[1]):.0f} px. Dạy thêm mẫu gắp và nâng lệch khỏi đường nối để phủ vùng 2D."
            )

        def blend(key):
            return [round((1-t)*i + t*j) for i,j in zip(a[key], b[key])]

        return dict(pose=blend("pose"), above_pose=blend("above_pose"),
                    samples=[a["id"], b["id"]], method="segment")

    def refresh_history(self):
        if not self.history:
            return
        self.scores = self.history.scores(self.ref["camera"], self.ref["group_name"])
        self.reviews = self.history.reviews(self.ref["camera"], self.ref["group_name"])

    def edge_sample(self, center, side=None):
        candidates = [p for p in self.points if p["trial"].get("edge")
                      and (side is None or p["trial"]["edge"] == side)
                      and np.linalg.norm(np.subtract(p["center_px"], center)) <= MAX_OFFSET]
        return min(candidates, key=lambda p: np.linalg.norm(np.subtract(p["center_px"], center)), default=None)

    def check_position(self, found):
        center = np.asarray(found["center_px"], float)
        if center.shape != (2,) or not np.isfinite(center).all():
            raise ValueError("Không xác định được vị trí gắp.")
        edge = self.edge_sample(center)
        if edge:
            # Do not propagate old review offsets onto a newly measured grasp.
            if any(r["at"] > edge.get("captured_at", 0)
                   and np.linalg.norm(center-[r["x"], r["y"]]) <= MAX_OFFSET
                   and r["pose"] == edge["pose"] and r["above_pose"] == edge["above_pose"]
                   and (r["feedback"] == -1 or r["rating"] == "bad") for r in self.reviews):
                raise ValueError("Mẫu mép này đã gắp hụt. Kiểm tra và dạy lại trước khi chạy.")
            return dict(pose=edge["pose"], above_pose=edge["above_pose"],
                        samples=[edge["id"]], method="edge_taught")
        # A measured vertex may land just outside the hull on the next exposure.
        # Reuse only a verified pair within the original pixel tolerance.
        if not self.mapping.triangles:
            result = self._segment(center)
        else:
            try:
                result = self.mapping.predict_with_fallback(center, max_snap_px=MAX_OFFSET)
            except ValueError:
                try:
                    if self.original:
                        result = self.original.check_position(found)
                    elif self.fit:
                        result = self.fit.predict(center)
                    else:
                        raise
                except ValueError as exc:
                    nearest = min(self.points, key=lambda p: np.linalg.norm(p["center_px"] - center))
                    dx, dy = np.rint(nearest["center_px"] - center).astype(int)
                    directions = []
                    if abs(dx) >= 3:
                        directions.append(f"sang {'phải' if dx > 0 else 'trái'} {abs(dx)} px")
                    if abs(dy) >= 3:
                        directions.append(f"{'xuống' if dy > 0 else 'lên'} {abs(dy)} px")
                    if not directions:
                        raise
                    raise ValueError(f"Đã thấy trụ tại ({center[0]:.0f}, {center[1]:.0f}). Cần dạy gắp và nâng tại đây. "
                                     "Điểm đã dạy gần nhất nằm " + ", ".join(directions) + ".") from exc
        if result["pose"] == result["above_pose"]:
            raise ValueError("Góc nâng và gắp trùng nhau. Cần kiểm tra lại mẫu.")
        result = prefer_verified(result, center, self.points, self.scores)
        adjusted = apply_review_adjustment(result, center, self.points, self.reviews)
        # At the limits a blind yaw adjustment can push the cylinder into
        # the rail. Only explicit corrections or local successful poses may
        # supersede the measured pair there.
        if (result["method"] in {"nearest_snap", "affine"}
                and adjusted["method"] in {"review_tuned", "miss_tuned", "rl_policy"}
                and not adjusted.get("review_delta")):
            rejected = any(np.linalg.norm(center-[r["x"],r["y"]]) <= MAX_OFFSET
                           and r["pose"] == result["pose"] and r["above_pose"] == result["above_pose"]
                           and (r["feedback"] == -1 or r["rating"] == "bad") for r in self.reviews)
            if rejected:
                raise ValueError("Tư thế tại đây đã gắp hụt. Dạy lại góc gắp và nâng trước khi chạy.")
            return result
        return adjusted

    def steps(self, found, zone):
        if zone not in ("BAC","TRUNG","NAM"):
            raise ValueError("Chưa xác nhận được vùng giao hàng từ QR.")
        prediction = self.check_position(found)
        grip, lift = prediction["pose"], prediction["above_pose"]
        opened = self.WAYPOINT[5:]
        approach, release = lift[:5]+opened, grip[:5]+opened
        # Raise before swinging the base. Reach the taught drop pose with
        # the parcel held, then open fully before retracing the clearance path.
        waypoint = grip[:1] + self.WAYPOINT[1:]
        carrying = waypoint[:5] + grip[5:]
        turned = self.DROP[:1] + carrying[1:]
        return [
            waypoint, approach, release, grip, lift,
            carrying, turned, self.DROP[:5] + grip[5:], self.DROP,
            self.DROP[:5] + opened, turned[:5] + opened, self.WAYPOINT, self.HOME,
        ]

    def sequence(self, found, zone):
        steps = self.steps(found, zone)
        return "|".join(",".join(map(str, pose)) for pose in steps)
