"""Store manual pickup samples and interpolate poses within their taught area."""

from __future__ import annotations

import json
import math
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

from test_server.belt_detection import BeltVision
from test_server.picking import PickVision, ZONES, build_pick_steps, encode_pick_sequence

ROUTE_NAMES = (
    "transit", "closed",
    *(f"{zone}_{level}" for zone in ZONES for level in ("above", "down")),
)


@dataclass
class SampleDraft:
    key: str
    camera_uid: str
    frame_size: tuple[int, int]
    center_px: tuple[float, float]
    bbox: list[int]
    frame_time: float
    photo: bytes
    above_pose: list[int] | None = None


class SampleStore:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            with db:
                db.execute("""
                    CREATE TABLE IF NOT EXISTS points (
                        id TEXT PRIMARY KEY, camera_uid TEXT NOT NULL,
                        width INTEGER NOT NULL, height INTEGER NOT NULL,
                        u REAL NOT NULL, v REAL NOT NULL, bbox TEXT NOT NULL,
                        captured_at REAL NOT NULL, saved_at REAL NOT NULL,
                        pose TEXT NOT NULL, above_pose TEXT,
                        photo BLOB NOT NULL, grip_photo BLOB NOT NULL
                    )
                """)
                db.execute("""
                    CREATE TABLE IF NOT EXISTS routes (
                        name TEXT PRIMARY KEY, pose TEXT NOT NULL
                    )
                """)
                yield db

    def save(self, draft: SampleDraft, pose: list[int], grip_photo: bytes, now: float):
        width, height = draft.frame_size
        u, v = draft.center_px
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            nearby = db.execute(
                """SELECT id FROM points WHERE camera_uid=? AND width=? AND height=?
                   AND abs(u-?) < 5 AND abs(v-?) < 5""",
                (draft.camera_uid, width, height, u, v),
            ).fetchone()
            if nearby:
                raise ValueError("Đã có điểm mẫu sát vị trí này. Đặt vật sang chỗ khác hoặc xóa điểm cũ trước.")
            db.execute(
                "INSERT INTO points VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (draft.key, draft.camera_uid, width, height, u, v, json.dumps(draft.bbox),
                 draft.frame_time, now, json.dumps(pose),
                 json.dumps(draft.above_pose) if draft.above_pose else None,
                 draft.photo, grip_photo),
            )

    def points(self) -> list[dict]:
        with self.connection() as db:
            rows = db.execute(
                """SELECT id, camera_uid, width, height, u, v, bbox, captured_at, saved_at,
                          pose, above_pose FROM points ORDER BY saved_at"""
            ).fetchall()
        return [{
            "id": row["id"], "camera_uid": row["camera_uid"], "frame_size": [row["width"], row["height"]],
            "center_px": [row["u"], row["v"]], "bbox": json.loads(row["bbox"]),
            "captured_at": row["captured_at"], "saved_at": row["saved_at"], "pose": json.loads(row["pose"]),
            "above_pose": json.loads(row["above_pose"]) if row["above_pose"] else None,
        } for row in rows]

    def photo(self, key: str, at_grip: bool) -> bytes | None:
        with self.connection() as db:
            row = db.execute("SELECT photo, grip_photo FROM points WHERE id=?", (key,)).fetchone()
        return row["grip_photo" if at_grip else "photo"] if row else None

    def delete(self, key: str) -> bool:
        with self.connection() as db:
            return db.execute("DELETE FROM points WHERE id=?", (key,)).rowcount == 1

    def routes(self) -> dict[str, list[int]]:
        with self.connection() as db:
            return {row["name"]: json.loads(row["pose"]) for row in db.execute("SELECT * FROM routes")}

    def save_route(self, name: str, pose: list[int]):
        if name not in ROUTE_NAMES:
            raise ValueError("Tư thế không hợp lệ.")
        with self.connection() as db:
            db.execute("INSERT OR REPLACE INTO routes (name, pose) VALUES (?, ?)", (name, json.dumps(pose)))


class SampleMap:
    def __init__(self, points: list[dict], size: tuple[int, int]):
        self.points = points
        self.vertices = np.float32([point["center_px"] for point in points]).reshape(-1, 2)
        self.triangles: list[tuple[int, int, int]] = []
        if len(points) < 3:
            return

        mesh = cv2.Subdiv2D((0, 0, *size))
        vertex_ids = {}
        for index, vertex in enumerate(self.vertices):
            key = tuple(float(value) for value in vertex)
            mesh.insert(key)
            vertex_ids[key] = index
        for triangle in np.asarray(mesh.getTriangleList(), dtype=np.float32).reshape(-1, 3, 2):
            ids = [vertex_ids.get(tuple(float(value) for value in vertex)) for vertex in triangle]
            if any(index is None for index in ids):
                continue
            if abs(cv2.contourArea(triangle)) >= 40:
                self.triangles.append(tuple(ids))

    def contributors(self, center):
        """Return the measured vertices and barycentric weights inside the mesh."""
        if not self.triangles:
            raise ValueError("Cần ít nhất ba điểm mẫu cách nhau và không nằm trên một đường thẳng.")
        for triangle in self.triangles:
            a, b, c = self.vertices[list(triangle)].astype(np.float64)
            matrix = np.column_stack((b - a, c - a))
            s, t = np.linalg.solve(matrix, np.asarray(center) - a)
            weights = [1 - s - t, s, t]
            if min(weights) < -1e-6:
                continue
            points = [self.points[index] for index in triangle]
            return [(point, weight) for point, weight in zip(points, weights) if weight > 1e-6]
        raise ValueError("Tâm vật nằm ngoài vùng các điểm đã dạy. Đặt thêm mẫu ở vị trí này.")

    def predict(self, center: list[float]) -> dict:
        active = self.contributors(center)

        def interpolate(key):
            if any(point[key] is None for point, _ in active):
                return None
            return [round(sum(point[key][joint] * weight for point, weight in active)) for joint in range(6)]

        return {
            "pose": interpolate("pose"),
            "above_pose": interpolate("above_pose"),
            "samples": [point["id"] for point, _ in active],
            "method": "delaunay",
        }

    def predict_with_fallback(self, center: list[float], *, max_snap_px: float = 32.0) -> dict:
        """Predict via Delaunay triangulation, or snap to a close taught point when <3 samples."""
        if self.triangles:
            try:
                return self.predict(center)
            except ValueError:
                pass
        if not self.points:
            raise ValueError("Chưa có điểm mẫu nào cho camera này.")
        nearest = min(self.points, key=lambda p: math.dist(p["center_px"], center))
        dist = math.dist(nearest["center_px"], center)
        if dist <= max_snap_px:
            return {
                "pose": list(nearest["pose"]),
                "above_pose": list(nearest["above_pose"]) if nearest["above_pose"] else None,
                "samples": [nearest["id"]],
                "method": "nearest_snap",
                "snap_distance_px": round(dist, 1),
            }
        if not self.triangles:
            raise ValueError(
                f"Cần ít nhất ba điểm mẫu không thẳng hàng (hoặc đặt vật cách điểm đã dạy ≤ {int(max_snap_px)} px; hiện lệch {dist:.0f} px)."
            )
        raise ValueError("Tâm vật nằm ngoài vùng các điểm đã dạy. Đặt thêm mẫu ở vị trí này.")


class SamplePickVision:
    def __init__(self, camera: str, belt: BeltVision, points: list[dict], routes: dict[str, list[int]]):
        complete = [p for p in points if p["above_pose"] and p["above_pose"][:5] != p["pose"][:5]]
        self.map = SampleMap(complete, belt.size)
        if not self.map.triangles:
            raise ValueError("Cần ba điểm mẫu không thẳng hàng có cả tư thế phía trên và tư thế gắp.")
        missing = set(ROUTE_NAMES) - routes.keys()
        if missing:
            raise ValueError(f"Còn thiếu {len(missing)} tư thế trung chuyển, đóng kẹp hoặc thả khay.")
        if routes["transit"][5] == routes["closed"][5]:
            raise ValueError("Góc mở ở tư thế trung chuyển phải khác góc đóng kẹp.")
        for zone in ZONES:
            if routes[f"{zone}_above"][:5] == routes[f"{zone}_down"][:5]:
                raise ValueError(f"Cần dạy hai độ cao khác nhau cho khay {zone}.")
        self.belt = belt
        self.setup = SimpleNamespace(camera_uid=camera, frame_size=belt.size, poses=routes)

    def locate(self, image: np.ndarray | None) -> dict:
        return self.belt.locate(image, include_contour=True)

    zone_for = staticmethod(PickVision.zone_for)

    def steps(self, found: dict, zone: str) -> list[dict]:
        predicted = self.map.predict(found["center_px"])
        above, down = predicted["above_pose"][:5], predicted["pose"][:5]
        if above == down:
            raise ValueError("Tư thế tiếp cận và tư thế gắp nội suy trùng nhau ở vị trí này.")
        return build_pick_steps(above, down, self.setup.poses, zone)

    def sequence(self, found: dict, zone: str) -> str:
        predicted = self.map.predict(found["center_px"])
        above, down = predicted["above_pose"][:5], predicted["pose"][:5]
        if above == down:
            raise ValueError("Tư thế tiếp cận và tư thế gắp nội suy trùng nhau ở vị trí này.")
        return encode_pick_sequence(above, down, self.setup.poses, zone)
