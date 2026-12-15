"""Evidence for a single IR pick. Only a verified success can create a calibration point."""
from __future__ import annotations

import time
import uuid

import cv2
import numpy as np

from test_server.picking import decode_jpeg
from test_server.teach import Frame
from test_server.view_alignment import check_view, rectify


def purple_blob(image):
    """Measure the cylinder in camera pixels, excluding the lower conveyor rail."""
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv[:355], (105, 60, 40), (148, 255, 255))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return hsv, (0, 0, 0, 0)
    blob = max(contours, key=cv2.contourArea)
    x, y, w, h = cv2.boundingRect(blob)
    return hsv, (x + w/2, y + h/2, w, cv2.contourArea(blob))


class LiftEvidence:
    """For this overhead camera, a lifted cylinder grows before exiting at the top."""

    def __init__(self, image, center):
        _, self.base = purple_blob(image)
        x, y, width, area = self.base
        if area < 5500 or width < 95 or abs(x-center[0]) > 45 or abs(y-center[1]) > 65:
            raise ValueError("Chưa tách rõ thân trụ trước khi gắp.")
        self.remaining = 0
        self.growth = 0
        self.lifted = False
        self.clear_frames = 0

    def observe(self, image):
        hsv, (x, y, width, area) = purple_blob(image)
        bx, by, bw, ba = self.base
        present = (abs(x-bx) < 35 and abs(y-by) < 35 and .65*ba < area < 1.4*ba
                   and .8*bw < width < 1.2*bw)
        self.remaining = self.remaining + 1 if present else 0
        if not self.lifted:
            # Reject simple translation, disappearance, or a single noisy exposure.
            larger = (width >= 1.35*bw and area >= 1.8*ba and y < by-20
                      and abs(x-bx) < max(bw, 150))
            self.growth = self.growth + 1 if larger else 0
            self.lifted = self.growth >= 2
        if self.lifted:
            roi = hsv[max(0, int(by)-35):int(by)+35, max(0, int(bx)-40):int(bx)+40]
            green = cv2.inRange(roi, (55, 28, 22), (104, 255, 255))
            empty = area < 0.45*ba and cv2.countNonZero(green) > 0.7*green.size
            self.clear_frames = self.clear_frames + 1 if empty else 0


class AutoTrial:
    def __init__(self, vision, found, jpeg, stamp, zone):
        self.vision = vision
        self.key = "auto-" + uuid.uuid4().hex
        self.duplicate = False
        self.center = tuple(round(v) for v in found["center_px"])
        self.prediction = vision.check_position(found)
        self.alignment = found.get("alignment")
        self.measured_center = list(found["center_px"])
        self.zone = zone
        self.jpeg = jpeg
        self.stamp = stamp
        self.last_frame = stamp
        self.ir_clear = self.home = self.aligned = False
        self.evidence = None
        self.saved_jpeg = None
        self.grip_jpeg = None
        self.grip_at = None
        self.lift_jpeg = None
        self.lift_at = None
        self.after_jpeg = None
        self.after_at = None
        self.failure = None
        # ESP32 reports commanded joint angles, not physical encoder readings.
        steps = vision.steps(found, zone)
        self.expected = [steps[i] for i in (3, 4, 8)]
        self.confirmed = 0
        x, y = self.center
        if self.prediction["method"] in {
            "nearest_snap", "verified_history", "review_tuned", "miss_tuned", "rl_policy", "human_approved"
        } or any(
            (abs(p["center_px"][0]-x) < 5 and abs(p["center_px"][1]-y) < 5)
            or (p["pose"] == steps[3] and p["above_pose"] == steps[4])
            for p in vision.points
        ):
            self.duplicate = True

    def prepare(self):
        image = decode_jpeg(self.jpeg)
        view = check_view(self.vision.ref, self.vision.setup.camera_uid, image)
        if view["state"] != "ok":
            raise ValueError("Không xác minh được mốc camera trước khi gắp.")
        aligned = rectify(image, view)
        self.evidence = LiftEvidence(aligned, self.center)
        self.saved_jpeg = cv2.imencode(".jpg", aligned, [cv2.IMWRITE_JPEG_QUALITY, 95])[1].tobytes()

    def serial(self, line):
        if line.startswith("SORT:POSE:") and self.confirmed < len(self.expected):
            if line == "SORT:POSE:" + ",".join(map(str, self.expected[self.confirmed])):
                self.confirmed += 1
        elif line.startswith("POS_CURRENT:"):
            self.home = self.confirmed == 3 and line == "POS_CURRENT:" + ",".join(map(str, self.vision.HOME))
        elif line == "SENSOR:CLEAR" or (line.startswith("SENSOR_LEVEL:") and ",active=0," in line):
            self.ir_clear = True
        elif line == "SENSOR:BLOCK" or (line.startswith("SENSOR_LEVEL:") and ",active=1," in line):
            self.ir_clear = False

    def observe(self, jpeg, stamp, stage):
        image = decode_jpeg(jpeg)
        if image is None or image.shape[1::-1] != self.vision.setup.frame_size:
            raise ValueError("Mất ảnh trong lúc gắp.")
        if stage == 1 and self.grip_jpeg is None:
            self.grip_jpeg, self.grip_at = jpeg, stamp
        elif stage == 2 and self.lift_jpeg is None:
            self.lift_jpeg, self.lift_at = jpeg, stamp
        # The arm can cover a marker briefly. Do not count those frames as
        # evidence, and never apply an old transform to a newly shifted image.
        view = check_view(self.vision.ref, self.vision.setup.camera_uid, image)
        self.aligned = False
        if view["state"] == "ok":
            self.evidence.observe(rectify(image, view))
            self.aligned = stage == 3 and (self.evidence.clear_frames >= 3 or self.evidence.remaining >= 3)
        else:
            self.evidence.growth = self.evidence.clear_frames = self.evidence.remaining = 0
        if stage == 3:
            self.after_jpeg, self.after_at = jpeg, stamp
        self.last_frame = stamp

    def photos(self):
        """Return confirmation and reference photos captured during the pick cycle."""
        items = {}
        before = self.saved_jpeg or self.jpeg
        if before:
            items["before"] = (self.stamp, before)
        if self.after_jpeg:
            items["after"] = (self.after_at or self.last_frame, self.after_jpeg)
        if self.grip_jpeg:
            items["confirm"] = (self.grip_at or self.last_frame, self.grip_jpeg)
            stage = "grip"
        elif self.lift_jpeg:
            items["confirm"] = (self.lift_at or self.last_frame, self.lift_jpeg)
            stage = "lift"
        elif self.after_jpeg:
            items["confirm"] = (self.after_at or self.last_frame, self.after_jpeg)
            stage = "after"
        elif before:
            items["confirm"] = (self.stamp, before)
            stage = "before"
        else:
            stage = None
        return items, stage

    def status(self):
        return dict(center=self.center, prediction=self.prediction, reason=self.failure, alignment=self.alignment,
                    grip=self.confirmed >= 1, lift=self.confirmed >= 2 and bool(self.evidence and self.evidence.lifted),
                    clear=self.ir_clear and bool(self.evidence and self.evidence.clear_frames >= 3),
                    release=self.confirmed == 3, home=self.home)

    def missed(self):
        return (not self.failure and self.confirmed == 3 and self.aligned and self.evidence is not None
                and self.evidence.remaining >= 3 and 0 <= time.time()-self.last_frame <= .8)

    def verify(self):
        if self.failure:
            raise ValueError(self.failure)
        checks = self.status()
        for key, label in (("grip", "góc gắp"), ("lift", "trụ được nâng"),
                           ("clear", "băng trống và IR thông"), ("release", "góc thả"), ("home", "HOME")):
            if not checks[key]:
                raise ValueError("Chưa xác nhận " + label + ".")
        if not self.aligned or not 0 <= time.time() - self.last_frame <= .8:
            raise ValueError("Không xác minh được ảnh cuối chu trình.")

    def save_point(self):
        vision = self.vision
        trial = dict(source="auto", alignment=self.alignment, measured_center=self.measured_center,
                     open_angle=vision.WAYPOINT[5], lift_pose=self.expected[1],
                     photo_stage="before", method=self.prediction["method"],
                     parents=self.prediction["samples"], zone=self.zone, finished_at=time.time())
        frame = Frame(vision.setup.camera_uid, vision.setup.frame_size, vision.ref["group_name"],
                      self.stamp, self.saved_jpeg, self.expected[0], None, "111111", trial)
        key = self.key
        point = dict(id=key, center_px=list(self.center), **frame.metadata())
        # Build the next map first. Failed validation must never create a row.
        updated = type(vision)(frame.uid, vision.ref, [*vision.points, point], store=vision.store)
        vision.store.save(key, frame, *self.center)
        return updated
