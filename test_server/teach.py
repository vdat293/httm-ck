"""Single-pose calibration sets, isolated from automatic pick trajectories."""
from __future__ import annotations

import json
import math
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

import cv2
import numpy as np

from test_server.pick_samples import SampleMap
from test_server.view_alignment import same_camera_model


@dataclass(frozen=True)
class Frame:
    uid: str
    size: tuple[int, int]
    group: str
    timestamp: float
    jpeg: bytes
    pose: list[int] | None
    xyz: dict | None
    outputs: str | None
    trial: dict | None = None
    source_jpeg: bytes | None = None
    trial_center: tuple[int, int] | None = None
    trial_edge: str | None = None
    trial_open: dict | None = None
    grip_jpeg: bytes | None = None

    def metadata(self):
        return dict(camera_uid=self.uid, frame_size=self.size, group=self.group,
                    captured_at=self.timestamp, pose=self.pose, xyz=self.xyz, outputs=self.outputs, trial=self.trial)

    def validate(self, x: int, y: int):
        if not (0 <= x < self.size[0] and 0 <= y < self.size[1]):
            raise ValueError("Điểm nằm ngoài ảnh.")


class TeachStore:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def connection(self, *, timeout=5.0):
        with closing(sqlite3.connect(self.path, timeout=timeout)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS samples (
                id TEXT PRIMARY KEY, camera TEXT, width INTEGER, height INTEGER,
                group_name TEXT, x INTEGER, y INTEGER, metadata TEXT, jpeg BLOB)""")
            db.row_factory = sqlite3.Row
            db.execute("""CREATE TABLE IF NOT EXISTS view_refs (
                group_name TEXT PRIMARY KEY, camera TEXT, width INTEGER, height INTEGER,
                marks TEXT, jpeg BLOB)""")
            db.execute("""CREATE TABLE IF NOT EXISTS marker_refs (
                group_name TEXT PRIMARY KEY, corners TEXT NOT NULL)""")
            yield db

    def reference(self, group):
        with self.connection() as db:
            return db.execute("""SELECT view_refs.*, marker_refs.corners AS aruco
                FROM view_refs LEFT JOIN marker_refs USING(group_name) WHERE group_name=?""",
                              (group,)).fetchone()

    def bind_markers(self, group, corners):
        # Never replace a good calibration on refresh or on a concurrent request.
        with self.connection() as db:
            db.execute("INSERT OR IGNORE INTO marker_refs VALUES (?,?)", (group, json.dumps(corners)))

    def register_view(self, group, camera, jpeg):
        image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        if image is None or image.shape[:2] != (480, 640):
            raise ValueError("Khung chuẩn cần ảnh 640 × 480.")
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM samples WHERE group_name=?", (group,)).fetchone():
                raise ValueError("Không thể đặt lại khung khi bộ mẫu đã có điểm.")
            if db.execute("SELECT 1 FROM view_refs WHERE group_name=?", (group,)).fetchone():
                raise ValueError("Bộ mẫu đã có khung chuẩn.")
            db.execute("INSERT INTO view_refs VALUES (?,?,?,?,?,?)",
                       (group, camera, 640, 480, json.dumps(RAIL_MARKS), jpeg))

    def calibration_uid(self, uid, group):
        ref = self.reference(group)
        return ref["camera"] if ref and same_camera_model(uid, ref["camera"]) else uid

    def save(self, key: str, frame: Frame, x: int, y: int):
        frame.validate(x, y)
        frame = replace(frame, uid=self.calibration_uid(frame.uid, frame.group))
        if frame.pose is None:
            raise ValueError("Chụp ảnh kèm góc tay trước khi lưu mẫu.")
        scope = (frame.uid, *frame.size, frame.group)
        learned = frame.trial and frame.trial.get("source") == "auto"
        # Don't block the controller on a busy database during Auto.
        with self.connection(timeout=.03 if learned else 5.0) as db:
            db.execute("BEGIN IMMEDIATE")
            if learned:
                rows = db.execute("""SELECT metadata FROM samples WHERE camera=? AND width=? AND height=?
                    AND group_name=?""", scope)
                for row in rows:
                    old = json.loads(row["metadata"])
                    if (old.get("pose") == frame.pose and old.get("trial")
                            and old["trial"].get("lift_pose") == frame.trial["lift_pose"]):
                        raise ValueError("Cặp góc gắp và nâng đã có mẫu.")
            if db.execute("""SELECT 1 FROM samples WHERE camera=? AND width=? AND height=?
                    AND group_name=? AND abs(x-?)<5 AND abs(y-?)<5""", (*scope, x, y)).fetchone():
                raise ValueError("Đã có mẫu sát điểm này. Chọn vị trí khác hoặc xóa mẫu cũ.")
            db.execute("INSERT INTO samples VALUES (?,?,?,?,?,?,?,?,?)",
                       (key, *scope, x, y, json.dumps(frame.metadata()), frame.jpeg))

    def groups(self):
        with self.connection() as db:
            return [r[0] for r in db.execute("SELECT DISTINCT group_name FROM samples ORDER BY group_name")]

    def mapping(self, uid: str, size: tuple[int, int], group: str):
        uid = self.calibration_uid(uid, group)
        with self.connection() as db:
            rows = db.execute("""SELECT id,x,y,metadata FROM samples
                WHERE camera=? AND width=? AND height=? AND group_name=? ORDER BY rowid""",
                              (uid, *size, group)).fetchall()
        return SampleMap([dict(id=key, center_px=[x, y], above_pose=None, **json.loads(meta))
                          for key, x, y, meta in rows], size)

    def photo(self, key: str):
        with self.connection() as db:
            row = db.execute("SELECT jpeg FROM samples WHERE id=?", (key,)).fetchone()
            return row[0] if row else None

    def delete(self, key: str):
        with self.connection() as db:
            return db.execute("DELETE FROM samples WHERE id=?", (key,)).rowcount == 1

    def promote_pose(self, key: str, uid: str, size: tuple[int, int], group: str,
                     x: int, y: int, pose: list[int], lift_pose: list[int],
                     jpeg: bytes | None, *, open_angle: int = 63, note: str = "") -> dict:
        """Update a nearby calibration point (<5 px) or insert a new human-approved sample."""
        if not (0 <= x < size[0] and 0 <= y < size[1]):
            raise ValueError("Điểm nằm ngoài ảnh.")
        scope = (uid, *size, group)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            near = db.execute(
                """SELECT id, x, y, metadata, jpeg FROM samples
                   WHERE camera=? AND width=? AND height=? AND group_name=?
                     AND abs(x-?)<5 AND abs(y-?)<5
                   ORDER BY (x-?)*(x-?)+(y-?)*(y-?) LIMIT 1""",
                (*scope, x, y, x, x, y, y),
            ).fetchone()
            if near:
                meta = json.loads(near["metadata"])
                trial = dict(meta.get("trial") or {})
                trial["previous_pose"] = meta.get("pose")
                trial["previous_lift_pose"] = trial.get("lift_pose")
                trial["lift_pose"] = lift_pose
                trial["open_angle"] = open_angle
                trial["promoted_from"] = key
                trial["source"] = "reviewed"
                if note:
                    trial["review_note"] = note
                meta["pose"] = pose
                meta["outputs"] = "111111"
                meta["trial"] = trial
                db.execute(
                    "UPDATE samples SET metadata=?, jpeg=? WHERE id=?",
                    (json.dumps(meta, ensure_ascii=False), jpeg or near["jpeg"], near["id"]),
                )
                return {"action": "updated", "sample_id": near["id"], "center_px": [near["x"], near["y"]]}
            if not jpeg:
                raise ValueError("Thiếu ảnh để lưu điểm chuẩn mới.")
            meta = dict(
                camera_uid=uid, frame_size=list(size), group=group,
                captured_at=0.0, pose=pose, xyz=None, outputs="111111",
                trial=dict(source="reviewed", open_angle=open_angle, lift_pose=lift_pose,
                           promoted_from=key, review_note=note),
            )
            db.execute(
                "INSERT INTO samples VALUES (?,?,?,?,?,?,?,?,?)",
                (key, *scope, x, y, json.dumps(meta, ensure_ascii=False), jpeg),
            )
            return {"action": "created", "sample_id": key, "center_px": [x, y]}


# Fixed rail, roller and mount landmarks on the USB camera, in 640 × 480 pixels.
RAIL_MARKS = ((80, 60), (36, 391), (241, 384), (507, 389), (591, 50))
MAX_OFFSET = 8


def preview_point(mapping, center):
    """Retrieve tested poses first. The two-point estimate is preview-only."""
    tested = [p for p in mapping.points if p.get("trial")]
    if tested:
        near = min(tested, key=lambda p: math.dist(center, p["center_px"]))
        if math.dist(center, near["center_px"]) <= MAX_OFFSET:
            return dict(pose=near["pose"], samples=[near["id"]], method="tested", trial=near["trial"])
    if len(mapping.points) == len(tested) == 2:
        a, b = tested
        start, end = np.array(a["center_px"]), np.array(b["center_px"])
        delta = end - start
        t = float(np.dot(center-start, delta) / np.dot(delta, delta))
        if 0 <= t <= 1 and math.dist(center, start + t*delta) <= MAX_OFFSET:
            pose = [round((1-t)*i + t*j) for i, j in zip(a["pose"], b["pose"])]
            return dict(pose=pose, samples=[a["id"], b["id"]], method="segment")
        raise ValueError("Ngoài dải nối hai điểm đã thử. Cần dạy thêm điểm.")
    return mapping.predict(center)


# Guides in the registered view, measured from the two operator images.
# These are visual placement hints, never substitutes for a measured pose.
EDGE_GUIDES = {"top": (370, 86), "bottom": (373, 241)}
# Placement hint only. A measured grip still applies within MAX_OFFSET (8 px).
EDGE_RADIUS = 22
# IR can stop a top-edge parcel near (350, 99), 24 px from the guide.
# This affects manual placement only, never Auto's MAX_OFFSET.
EDGE_RADII = {"top": 26, "bottom": EDGE_RADIUS}


def edge_center(target, image):
    """Locate the top-edge cylinder by its full lower rim, not the cropped QR."""
    if (image.shape[:2] != (480, 640) or len(target.get("objects", [])) != 1
            or target.get("status") not in ("located", "partial")):
        return None
    obj = target if target["status"] == "located" else target["objects"][0]
    if (obj.get("confidence", 0) < .80 or obj.get("parcel_class") != "parcel_ok"
            or "bbox" not in obj or obj["bbox"][1] > 30):
        return None
    mask = cv2.inRange(cv2.cvtColor(image, cv2.COLOR_BGR2HSV), (105,55,40), (148,255,255))
    # In the registered view the blue roller above the green belt can
    # merge with the purple cap. Only the lower body defines the rim.
    mask[:65] = 0
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((5,5), np.uint8))
    components = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
    bodies = [c for c in components if cv2.contourArea(c) >= 5500]
    if len(bodies) != 1:
        return None
    x, y, width, height = cv2.boundingRect(bodies[0])
    rim = y + height
    if (not 140 <= width <= 175 or height < 105 or x < 6 or x+width >= 634
            or abs(obj["center_px"][0] - x - width/2) > MAX_OFFSET
            or abs(rim-obj["bbox"][3]) > 16 or not 164 <= rim <= 207):
        return None
    # Before-pick photos at the upper end put the bottom 98–100 px below
    # the center. For less clipped detections retain the normal OBB center.
    if rim - obj["center_px"][1] >= 92 and target["status"] == "located":
        return None
    return [float(obj["center_px"][0]), float(rim-99)]


def normalize_cylinder(target, image):
    center = edge_center(target, image)
    if center is None:
        return target
    obj = target["objects"][0]
    return {**target, **obj, "status": "located", "center_px": center,
            "rim_verified": True, "parcel": np.int32(obj["obb"]).reshape(-1,1,2)}


def validate_cylinder(target, image):
    if target.get("status") != "located" or len(target.get("objects", [])) != 1:
        return {"message": "Cần đúng một vật trọn vẹn trong ảnh."}
    if target.get("confidence", 0) < .80 or target.get("parcel_class") != "parcel_ok":
        return {"message": "Chưa nhận diện chắc chắn vật mẫu."}
    # Both recorded trials use the same purple cylinder. Exclude other sizes and colors.
    mask = np.zeros(image.shape[:2], np.uint8)
    cv2.fillConvexPoly(mask, np.int32(target["obb"]), 255)
    purple = cv2.inRange(cv2.cvtColor(image, cv2.COLOR_BGR2HSV), (105, 45, 35), (148, 255, 255))
    area = cv2.countNonZero(mask)
    min_area = 22000 if target.get("rim_verified") else 28000
    if not min_area <= area <= 46000 or cv2.countNonZero(purple & mask) < area * .18:
        return {"message": "Màu hoặc kích thước khác mẫu trụ tím."}
    return {}


BOX_GROUP = "Hộp IR"


def match_box(target, points):
    """Position comparison only. Never used as permission to move the arm."""
    if (target.get("status") != "located" or len(target.get("objects", [])) != 1
            or target.get("confidence", 0) < .8 or target.get("parcel_class") != "parcel_ok"):
        return {"message": "Cần một kiện rõ và trọn vẹn để đối chiếu mẫu hộp."}
    trials = [p for p in points if (p.get("trial") or {}).get("source") == "manual_box"
              and p["trial"].get("lift_observed") is True]
    if not trials:
        return {"message": "Chưa có mẫu nâng hộp."}
    center = target["center_px"]
    point = min(trials, key=lambda p: math.dist(center, p["center_px"]))
    delta = np.subtract(point["center_px"], center)
    distance = float(np.linalg.norm(delta))
    return dict(center_px=center, sample=point["id"], offset=round(distance, 1),
                dx=round(float(delta[0])), dy=round(float(delta[1])), close=distance <= MAX_OFFSET)


def match_trial(target, image, points):
    problem = validate_cylinder(target, image)
    if problem:
        return problem
    x, y = target["center_px"]
    tests = [p for p in points if p.get("trial")]
    if not tests:
        return {"message": "Chưa có điểm gắp đã thử."}
    p = min(tests, key=lambda q: math.dist(q["center_px"], (x, y)))
    dx, dy = p["center_px"][0]-x, p["center_px"][1]-y
    return dict(center_px=[x, y], sample=p["id"], offset=round(math.hypot(dx, dy), 1),
                dx=round(dx), dy=round(dy), close=math.hypot(dx, dy) <= MAX_OFFSET)
