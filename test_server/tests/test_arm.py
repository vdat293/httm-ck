import asyncio
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from test_server import server
from test_server.arm_kinematics import ArmGeometry, ArmSetup, JointCalibration, Position


def arm_geometry():
    joints = [
        JointCalibration(servo_reference=90, physical_reference=angle, direction=direction,
                         minimum=20, maximum=160)
        for angle, direction in ((0, -1), (40, 1), (-65, 1), (-35, -1))
    ]
    return ArmGeometry(shoulder_height_mm=120, shoulder_offset_mm=15, upper_mm=135,
                       forearm_mm=115, tool_mm=45, minimum_z_mm=30, joints=joints)


def test_cartesian_jog_keeps_tool_pitch_and_gripper():
    geometry = arm_geometry()
    initial = [90, 90, 90, 90, 66, 123]
    origin = geometry.forward(initial)

    for axis in ("x", "y", "z"):
        desired = origin.model_copy(update={axis: getattr(origin, axis) + 5})
        pose, actual = geometry.jog(initial, desired)
        assert pose[4:] == initial[4:]
        assert actual.values() == pytest.approx(desired.values(), abs=2.5)
        before = sum(joint.physical(angle) for joint, angle in zip(geometry.joints[1:], initial[1:4]))
        after = sum(joint.physical(angle) for joint, angle in zip(geometry.joints[1:], pose[1:4]))
        assert after == pytest.approx(before, abs=0.03)

    with pytest.raises(ValueError, match="25 mm"):
        geometry.jog(initial, Position(x=origin.x + 100, y=origin.y, z=origin.z))
    restricted = geometry.model_copy(update={"minimum_z_mm": origin.z - 2})
    with pytest.raises(ValueError, match="giới hạn Z"):
        restricted.jog(initial, origin.model_copy(update={"z": origin.z - 5}))
    near_limit = geometry.model_copy(update={"joints": [
        joint.model_copy(update={"minimum": 89, "maximum": 91}) for joint in geometry.joints
    ]})
    with pytest.raises(ValueError, match="giới hạn góc"):
        near_limit.jog(initial, origin.model_copy(update={"y": origin.y + 20}))


def test_gripper_and_xyz_use_confirmed_serial_pose_and_keep_belt_stopped(monkeypatch, tmp_path):
    serial = server.SerialManager()
    serial.connected = True
    serial.belt_state = "STOPPED"
    serial.arm_capability = "unsupported"
    pose = [90, 90, 90, 90, 66, 123]

    async def reply(command="GETPOS", prefix="POS_CURRENT:", expected=None):
        if expected is not None:
            pose[:] = expected
        return pose.copy()

    read = AsyncMock(side_effect=reply)
    serial.read_pose = read
    monkeypatch.setattr(server, "serial_mgr", serial)
    monkeypatch.setattr(server, "ARM_SETUP_FILE", tmp_path / "arm_setup.json")
    server.save_arm_setup(ArmSetup(geometry=arm_geometry()))
    client = TestClient(server._station)

    assert client.post("/api/arm/gripper", json={"action": "save_open"}).json()["setup"]["gripper_open"] == 123
    assert client.post("/api/arm/gripper", json={"action": "step", "delta": -3}).json()["pose"][5] == 120
    assert client.post("/api/arm/gripper", json={"action": "save_closed"}).json()["setup"]["gripper_closed"] == 120
    assert client.post("/api/arm/gripper", json={"action": "open"}).json()["pose"][5] == 123
    assert client.post("/api/arm/gripper", json={"action": "close"}).json()["pose"][5] == 120

    # This board still handles one SERVO command even though it lacks ARM:MOVE.
    moved_joint = client.post("/api/arm/joint", json={"joint": 3, "delta": -5})
    assert moved_joint.status_code == 200
    assert moved_joint.json()["pose"] == [90, 90, 90, 85, 66, 120]
    assert read.await_args.args == ("SERVO:3:85",)

    assert client.post("/api/arm/jog", json={"axis": "z", "delta_mm": 5}).status_code == 409
    serial.arm_capability = "ready"
    moved = client.post("/api/arm/jog", json={"axis": "z", "delta_mm": 5})
    assert moved.status_code == 200
    command, prefix, expected = read.await_args.args
    assert command.startswith("ARM:MOVE:")
    assert prefix == "ARM:DONE:"
    assert expected[4:] == [66, 120]
    assert serial.belt_state == "STOPPED"

    serial.belt_state = "RUNNING"
    assert client.post("/api/arm/joint", json={"joint": 3, "delta": 2}).status_code == 409
    assert client.post("/api/arm/gripper", json={"action": "open"}).status_code == 409


def test_console_waits_for_home_completion_before_releasing_belt(monkeypatch):
    serial = server.SerialManager()
    serial.connected = True
    serial.protocol = 2
    serial.belt_state = "STOPPED"
    handle = object()
    serial._transport.handle = handle
    commands = []

    def send(command):
        commands.append(command)
        if command == "HOME":
            serial._deliver_line(handle, "POS_CURRENT:35,77,100,78,90,90")
            assert not serial.taught_pose.done()
            asyncio.get_running_loop().call_soon(
                serial._deliver_line, handle, "HOME:DONE:77,77,100,78,90,90",
            )
        return True

    monkeypatch.setattr(serial, "send", send)
    monkeypatch.setattr(server, "serial_mgr", serial)
    response = TestClient(server._station).post("/api/system/start")
    assert response.status_code == 200 and response.json()["ok"]
    assert commands == ["HOME", "RELEASE_OBJECT"]


def test_six_angle_target_uses_confirmed_segments_then_wrist_and_gripper(monkeypatch):
    uart = server.SerialManager()
    uart.connected = True
    uart.belt_state = "STOPPED"
    uart.arm_capability = "ready"
    current = [81, 47, 5, 78, 90, 90]
    target = [77, 1, 5, 134, 84, 96]
    commands = []

    async def reply(command=None, prefix=None, expected=None, **kwargs):
        if command:
            commands.append(command)
            if command.startswith("ARM:MOVE:"):
                assert prefix == "ARM:DONE:"
                assert max(abs(a-b) for a,b in zip(current, expected)) <= 14
                assert expected[4:] == current[4:]
            current[:] = expected
        return current.copy()

    uart.read_pose = reply
    monkeypatch.setattr(server, "serial_mgr", uart)
    client = TestClient(server._station)
    def move(pose):
        return client.post("/api/pick/move-pose", json={"pose": pose})

    for invalid in (target[:-1], [181, *target[1:]], [-1, *target[1:]]):
        assert move(invalid).status_code >= 400
    uart.belt_state = "RUNNING"
    assert move(target).status_code == 409
    assert not commands
    uart.belt_state = "STOPPED"
    assert move(target).json()["pose"] == target
    assert len(commands) == 6
    assert commands[-3:] == ["ARM:MOVE:77,1,5,134,90,90", "SERVO:4:84", "SERVO:5:96"]
    assert move(target).is_success and len(commands) == 6


def test_six_angle_target_cannot_resume_after_stop(monkeypatch):
    uart = server.SerialManager()
    uart.connected = True
    uart.belt_state = "STOPPED"
    uart.arm_capability = "ready"
    sent = []

    async def reply(command=None, prefix=None, expected=None, **kwargs):
        if command is None:
            return [90] * 6
        sent.append(command)
        uart.interrupt_arm()
        return expected

    uart.read_pose = reply
    monkeypatch.setattr(server, "serial_mgr", uart)
    response = TestClient(server._station).post("/api/pick/move-pose", json={"pose": [20]*6})
    assert response.status_code == 409
    assert len(sent) == 1 and not uart.arm_busy


def test_smooth_capability_keeps_gripper_until_arm_arrives(monkeypatch):
    uart = server.SerialManager()
    uart.connected = True
    uart.belt_state = "STOPPED"
    uart._parse_rx("ARM:CAPS:XYZ1:SMOOTH1")
    monkeypatch.setattr(server, "serial_mgr", uart)
    commands = []

    async def reply(command=None, prefix=None, expected=None, **kwargs):
        if command is None:
            return [77, 77, 100, 78, 90, 90]
        commands.append(command)
        return expected

    uart.read_pose = reply
    client = TestClient(server._station)
    assert client.post("/api/pick/move-pose", json={"pose": [74, 38, 40, 129, 90, 55]}).is_success
    assert commands == ["ARM:SMOOTH:74,38,40,129,90,90", "SERVO:5:55"]
    uart._parse_rx("ARM:CAPS:XYZ1")
    assert not uart.arm_smooth_ready
