"""Cartesian jogging for a base yaw and three planar pitch joints."""

from __future__ import annotations

import math
from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

from test_server.picking import Angle

MAX_CARTESIAN_STEP_MM = 25
MAX_JOINT_STEP_DEG = 15


class Position(BaseModel):
    x: float = Field(allow_inf_nan=False)
    y: float = Field(allow_inf_nan=False)
    z: float = Field(allow_inf_nan=False)

    def values(self) -> tuple[float, float, float]:
        return self.x, self.y, self.z


class JointCalibration(BaseModel):
    servo_reference: Angle
    physical_reference: float = Field(ge=-180, le=180, allow_inf_nan=False)
    direction: Literal[-1, 1]
    minimum: Angle
    maximum: Angle

    @model_validator(mode="after")
    def check_range(self):
        if self.minimum >= self.maximum or not self.minimum <= self.servo_reference <= self.maximum:
            raise ValueError("Góc servo tham chiếu phải nằm trong giới hạn thấp/cao đã đo.")
        return self

    def physical(self, servo_angle: float) -> float:
        return math.radians(self.physical_reference + self.direction * (servo_angle - self.servo_reference))

    def servo(self, radians: float) -> float:
        return self.servo_reference + self.direction * (math.degrees(radians) - self.physical_reference)


class ArmGeometry(BaseModel):
    shoulder_height_mm: float = Field(ge=0, le=1000, allow_inf_nan=False)
    shoulder_offset_mm: float = Field(ge=-200, le=200, allow_inf_nan=False)
    upper_mm: float = Field(gt=0, le=1000, allow_inf_nan=False)
    forearm_mm: float = Field(gt=0, le=1000, allow_inf_nan=False)
    tool_mm: float = Field(ge=0, le=500, allow_inf_nan=False)
    minimum_z_mm: float = Field(ge=0, le=1000, allow_inf_nan=False)
    joints: Annotated[list[JointCalibration], Field(min_length=4, max_length=4)]

    def forward(self, pose: list[float]) -> Position:
        yaw, shoulder, elbow, wrist = (joint.physical(angle) for joint, angle in zip(self.joints, pose))
        forearm = shoulder + elbow
        pitch = forearm + wrist
        radius = (self.shoulder_offset_mm + self.upper_mm * math.cos(shoulder)
                  + self.forearm_mm * math.cos(forearm) + self.tool_mm * math.cos(pitch))
        return Position(
            x=radius * math.cos(yaw),
            y=radius * math.sin(yaw),
            z=(self.shoulder_height_mm + self.upper_mm * math.sin(shoulder)
               + self.forearm_mm * math.sin(forearm) + self.tool_mm * math.sin(pitch)),
        )

    def jog(self, current: list[int], target: Position) -> tuple[list[int], Position]:
        origin = self.forward(current)
        if math.dist(origin.values(), target.values()) > MAX_CARTESIAN_STEP_MM:
            raise ValueError(f"Mỗi lệnh tối đa {MAX_CARTESIAN_STEP_MM} mm. Chia quãng đường thành các bước nhỏ.")
        if min(origin.z, target.z) < self.minimum_z_mm - 1e-6:
            raise ValueError("Điểm hiện tại hoặc điểm đích thấp hơn giới hạn Z đã lưu.")
        if any(not joint.minimum <= angle <= joint.maximum for joint, angle in zip(self.joints, current)):
            raise ValueError("Đưa tay về trong giới hạn góc đã lưu trước khi dùng tọa độ.")

        yaw_now, shoulder_now, elbow_now, wrist_now = (
            joint.physical(angle) for joint, angle in zip(self.joints, current)
        )
        pitch = shoulder_now + elbow_now + wrist_now
        radius = math.hypot(target.x, target.y)
        if radius < 1:
            raise ValueError("Điểm đích quá gần trục đế để xác định hướng.")
        yaw = math.atan2(target.y, target.x)
        yaw = yaw_now + math.remainder(yaw - yaw_now, math.tau)
        wr = radius - self.shoulder_offset_mm - self.tool_mm * math.cos(pitch)
        wz = target.z - self.shoulder_height_mm - self.tool_mm * math.sin(pitch)
        cosine = (wr * wr + wz * wz - self.upper_mm**2 - self.forearm_mm**2) / (
            2 * self.upper_mm * self.forearm_mm
        )
        if not -1 <= cosine <= 1:
            raise ValueError("Điểm đích nằm ngoài tầm với ở hướng đầu kẹp hiện tại.")

        candidates = []
        for elbow in (math.acos(cosine), -math.acos(cosine)):
            shoulder = math.atan2(wz, wr) - math.atan2(
                self.forearm_mm * math.sin(elbow), self.upper_mm + self.forearm_mm * math.cos(elbow),
            )
            physical = (yaw, shoulder, elbow, pitch - shoulder - elbow)
            candidate = [
                round(joint.servo(now + math.remainder(angle - now, math.tau)))
                for joint, angle, now in zip(self.joints, physical, (yaw_now, shoulder_now, elbow_now, wrist_now))
            ] + current[4:]
            if any(not joint.minimum <= angle <= joint.maximum for joint, angle in zip(self.joints, candidate)):
                continue
            delta = [abs(a - b) for a, b in zip(current, candidate)]
            if max(delta) > MAX_JOINT_STEP_DEG:
                continue
            if any(self.forward([a + (b - a) * step / 12 for a, b in zip(current, candidate)]).z
                   < self.minimum_z_mm - 1e-6 for step in range(1, 13)):
                continue
            candidates.append((sum(delta), candidate))
        if not candidates:
            raise ValueError("Quỹ đạo vượt giới hạn góc hoặc Z. Thử một bước nhỏ hơn.")
        pose = min(candidates, key=lambda item: item[0])[1]
        return pose, self.forward(pose)


class ArmSetup(BaseModel):
    geometry: ArmGeometry | None = None
    gripper_open: Angle | None = None
    gripper_closed: Angle | None = None

    @model_validator(mode="after")
    def check_gripper(self):
        if self.gripper_open is not None and self.gripper_open == self.gripper_closed:
            raise ValueError("Góc mở và góc đóng kẹp phải khác nhau.")
        return self


class JogRequest(BaseModel):
    target: Position | None = None
    axis: Literal["x", "y", "z"] | None = None
    delta_mm: float | None = Field(default=None, ge=-MAX_CARTESIAN_STEP_MM, le=MAX_CARTESIAN_STEP_MM,
                                   allow_inf_nan=False)

    @model_validator(mode="after")
    def check_target(self):
        if self.target is not None and self.axis is None and self.delta_mm is None:
            return self
        if self.target is None and self.axis is not None and self.delta_mm:
            return self
        raise ValueError("Chọn một bước theo trục hoặc nhập một điểm XYZ.")

    def destination(self, origin: Position) -> Position:
        if self.target is not None:
            return self.target
        coords = origin.model_dump()
        coords[self.axis] += self.delta_mm
        return Position(**coords)


class GripRequest(BaseModel):
    action: Literal["open", "close", "step", "save_open", "save_closed"]
    delta: Literal[-3, 3] | None = None

    @model_validator(mode="after")
    def check_delta(self):
        if (self.action == "step") != (self.delta is not None):
            raise ValueError("Bước kẹp phải là -3° hoặc +3°.")
        return self


class JointJogRequest(BaseModel):
    joint: Literal[0, 1, 2, 3, 4]
    delta: Literal[-10, -5, -2, 2, 5, 10]
