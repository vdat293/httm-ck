"""Interpolate paired grasp and lift poses in the registered camera view."""
from types import SimpleNamespace

import cv2
import numpy as np

from test_server.belt_detection import ParcelOBBLocator
from test_server.pick_samples import SampleMap
from test_server.pick_history import PickHistory, apply_review_adjustment, prefer_verified
from test_server.picking import PickVision
from test_server.teach import MAX_OFFSET, match_trial
from test_server.view_alignment import check_view, project, rectify


AUTO_BELT_SPEED_PCT = 75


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
            poisoned = self.history.rejected_sample_ids(uid, reference["group_name"])
            if poisoned:
                cleaned = [p for p in all_points if not (p["trial"].get("source") == "auto" and p["id"] in poisoned)]
                if len(cleaned) >= 2:
                    all_points = cleaned
        self.points = all_points
        if not reference or reference["camera"] != uid or len(self.points) < 2:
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
        return ParcelOBBLocator.default().locate(image, conf=.60, reject_glare=True,
                                                 allow_multiple=False, include_contour=include_contour)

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
        found["parcel"] = np.rint(project(inverse, found["parcel"])).astype(np.int32)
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
        self.scores = self.history.scores(self.setup.camera_uid, self.ref["group_name"])
        self.reviews = self.history.reviews(self.setup.camera_uid, self.ref["group_name"])

    def check_position(self, found):
        center = np.asarray(found["center_px"], float)
        if center.shape != (2,) or not np.isfinite(center).all():
            raise ValueError("Không xác định được vị trí gắp.")
        # A measured vertex may land just outside the hull on the next exposure.
        # Reuse only a verified pair within the original pixel tolerance.
        if not self.mapping.triangles:
            result = self._segment(center)
        else:
            try:
                result = self.mapping.predict_with_fallback(center, max_snap_px=MAX_OFFSET)
            except ValueError:
                if self.original:
                    result = self.original.check_position(found)
                elif self.fit:
                    result = self.fit.predict(center)
                else:
                    raise
        if result["pose"] == result["above_pose"]:
            raise ValueError("Góc nâng và gắp trùng nhau. Cần kiểm tra lại mẫu.")
        result = prefer_verified(result, center, self.points, self.scores)
        return apply_review_adjustment(result, center, self.points, self.reviews)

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
