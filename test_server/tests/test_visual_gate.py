"""Software-only tests of the open-gripper UART handshake."""
import asyncio
import time
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import HTTPException

from test_server import server, visual_gate as vg
from test_server.tests.test_auto_learning import training, photo, observe_cycle


def measurement(side=-.03, rim=.46):
    return dict(lateral_ratio=side, rim_ratio=rim, span_px=250., pins_px=[[195,160],[445,160]],
                bottom_px=[320,290])


@pytest.fixture
def guided(training, monkeypatch):
    ctrl, store = training
    trial = ctrl.learning
    trial.vision.fit = SimpleNamespace(coeff=np.array([[.1],[0.],[0.]]),
                                       low=np.array([77]), high=np.array([85]))
    monkeypatch.setattr(vg, "approved_references", lambda *_: [(1, measurement())])
    trial.visual = vg.VisualCheck(trial)
    ctrl.guided = ctrl.review_pause = True
    ctrl.send = lambda cmd: sent.append(cmd) or True
    sent = []
    ctrl.vision.history.record(trial, "pending", "đang đo")
    return ctrl, trial, sent


def opened(ctrl, trial):
    gate = trial.visual
    ctrl.on_serial(f"SORT:OPEN:{gate.token}:{gate.round}")
    ctrl.on_serial(trial.open_pose_line)
    gate.opened -= .25


async def sample(ctrl, trial, result, count=3):
    gate = trial.visual
    gate.measure = lambda *_: result
    for _ in range(count):
        ctrl.on_serial(trial.open_pose_line)
        await ctrl._check_open(trial, photo("before"), time.time())


def test_trim_then_only_close_after_three_new_measurements(guided):
    ctrl, trial, sent = guided
    token = trial.visual.token
    old = list(trial.expected[0])
    async def exercise():
        opened(ctrl, trial)
        await sample(ctrl, trial, measurement(-.07))
        assert sent == [f"SORT:DECIDE:{token}:0:MINUS"]
        assert trial.expected[0][0] == old[0]-1 == trial.expected[1][0]
        assert trial.preclose is None and trial.prediction["base_pose"] == old
        opened(ctrl, trial)
        await sample(ctrl, trial, measurement(), 2)
        assert len(sent) == 1
        await sample(ctrl, trial, measurement(), 1)
        assert sent[-1] == f"SORT:DECIDE:{token}:1:CLOSE"
        observe_cycle(ctrl)
        ctrl.on_serial("SORT:DONE")
        assert ctrl.state == "awaiting_review" and sent[-1] == "STOP"
        entry = trial.vision.history.get_attempt(trial.key)
        assert [v["action"] for v in entry["visual_checks"]] == ["MINUS", "CLOSE"]
        assert entry["pose"] == trial.expected[0] and entry["photo_stage"] == "preclose"
        ctrl.stop()
    asyncio.run(exercise())


@pytest.mark.parametrize("case", ["bad_token", "stop", "pose", "stale", "camera", "timeout", "ir"])
def test_invalid_gate_never_closes(guided, case):
    ctrl, trial, sent = guided
    async def exercise():
        if case == "bad_token":
            ctrl.on_serial("SORT:OPEN:previous:0")
        else:
            opened(ctrl, trial)
            if case == "stop":
                ctrl.stop()
            elif case == "pose":
                ctrl.on_serial("SORT:POSE:80,1,2,3,90,70")
            elif case == "stale":
                for _ in range(4):
                    await ctrl._check_open(trial, photo("before"), trial.visual.opened-.01)
            else:
                if case == "camera":
                    ctrl.camera_uid = lambda: "other"
                if case == "timeout":
                    trial.visual.deadline = 0.
                if case == "ir":
                    ctrl.on_serial("SENSOR:CLEAR")
                with pytest.raises(ValueError):
                    await sample(ctrl, trial, measurement())
        assert not any(c.startswith("SORT:DECIDE:") for c in sent)
        if ctrl.active:
            ctrl.stop()
    asyncio.run(exercise())


def test_no_second_trim_or_depth_guess(guided):
    ctrl, trial, sent = guided
    async def exercise():
        opened(ctrl, trial)
        await sample(ctrl, trial, measurement(-.07))
        opened(ctrl, trial)
        await sample(ctrl, trial, measurement(-.07))
        assert sent[-1].endswith(":1:BACK")
        assert vg.choose_action(trial, measurement(), 0, .12, None)[0] == "BACK"
        ctrl.on_serial("ERROR:VISION_REJECTED")
        assert ctrl.state == "fault"
        assert trial.vision.history.get_attempt(trial.key)["outcome"] == "interrupted"
    asyncio.run(exercise())


def test_legacy_firmware_cannot_silently_run_guided_path(training, monkeypatch):
    ctrl, _ = training
    uart = server.SerialManager()
    monkeypatch.setattr(server, "serial_mgr", uart)
    status = "SENSOR_LEVEL:gpio=19,level=HIGH,active=0,role=infeed,ir_sort=1"
    uart._parse_rx(status)
    with pytest.raises(HTTPException, match="ESP32"):
        server.require_visual_gate(ctrl.vision)
    uart._parse_rx(status + ",visual_gate=1")
    with pytest.raises(HTTPException, match="Thiếu ảnh"):
        server.require_visual_gate(ctrl.vision)
    ctrl.vision.reviews = [dict(photo_stage="preclose", rating="good", outcome="success")]
    assert server.require_visual_gate(ctrl.vision)


@pytest.mark.parametrize("interrupt", [False, True])
def test_guided_controller_waits_for_open_and_honours_stop(training, monkeypatch, interrupt):
    from threading import Event
    from test_server import pick_controller as pc

    ctrl, _ = training
    vision = ctrl.vision
    ctrl.vision = ctrl.learning = None
    ctrl.state = "idle"
    frame = photo("before")
    ctrl.frame = lambda: (frame, time.time())
    monkeypatch.setattr(vision, "locate", lambda _: dict(status="located", center_px=[320,190], parcel=[]))
    monkeypatch.setattr(pc, "read_zone", lambda *_: ("NAM", "NAM-001"))
    monkeypatch.setattr(vg, "approved_references", lambda *_: [(1, measurement())])
    sent, calls = [], []
    entered, release = Event(), Event()

    def measure(*_):
        calls.append(time.time())
        if len(calls) == 3 and interrupt:
            entered.set()
            release.wait(2)
        return measurement()

    monkeypatch.setattr(vg.VisualCheck, "measure", measure)

    def send(cmd):
        sent.append(cmd)
        if cmd == "SORT:POSE" and ctrl.learning:
            ctrl.on_serial(ctrl.learning.open_pose_line)
        return True
    ctrl.send = send

    async def wait_for(test):
        async with asyncio.timeout(3):
            while not test():
                await asyncio.sleep(.01)

    async def exercise():
        ctrl.start(vision, use_ir=True, review_pause=True, guided=True)
        ctrl.on_serial("SORT:READY")
        ctrl.on_serial("SORT:HELD_IR")
        try:
            await wait_for(lambda: ctrl.learning is not None)
            gate = ctrl.learning.visual
            assert any(c.startswith(f"SORT:GUIDE:{gate.token}:") for c in sent)
            assert not any(c.startswith("SORT:PICK:") for c in sent)
            await asyncio.sleep(.21)
            assert not calls
            ctrl.on_serial(f"SORT:OPEN:{gate.token}:0")
            if interrupt:
                await wait_for(entered.is_set)
                ctrl.stop()
                release.set()
                await asyncio.sleep(.08)
                assert sent[-1] == "STOP"
                assert not any(c.startswith("SORT:DECIDE:") for c in sent)
            else:
                await wait_for(lambda: gate.phase == "closing")
                assert len(calls) == 3 and min(calls) >= gate.opened + vg.SETTLE
                assert [c for c in sent if c.startswith("SORT:DECIDE:")] == [
                    f"SORT:DECIDE:{gate.token}:0:CLOSE"]
        finally:
            release.set()
            if ctrl.active:
                ctrl.stop()

    asyncio.run(exercise())


def test_registered_jaw_rejects_single_diagonal_to_upper_link():
    view = {"matrix": np.eye(3)}
    ref = measurement()
    vg.check_object_position(ref, view, [320, 190])
    ref["pins_px"] = [[217, 217], [485, 66]]
    with pytest.raises(ValueError, match="không cùng hàng"):
        vg.check_object_position(ref, view, [320, 190])


def test_local_yaw_only_inside_a_verified_triangle():
    from test_server.taught_line import TaughtLine
    points = []
    for x,y,yaw in [(381,92,84), (360,88,82), (362,127,82), (351,99,82), (370,124,84), (366,112,83)]:
        grip = [yaw,7,10,142,90,96]
        points.append(dict(id=str(x), center_px=[x,y], pose=grip, captured_at=1, outputs="111111",
                           trial=dict(open_angle=63, lift_pose=[yaw,11,15,139,90,96],
                                      open_reference=dict(pose=grip[:5]+[63]))))
    vision = TaughtLine("usb", {"camera":"usb"}, points)
    vision.fit = None
    trial = SimpleNamespace(vision=vision, center=[364,119], initial_view={"matrix":np.eye(3)},
                            prediction=vision.check_position({"center_px":[364,119]}))
    trial.expected = [trial.prediction["pose"], trial.prediction["above_pose"]]
    measured = dict(pins_px=[[243.5,112.5],[474.5,89.5]])
    def decision(side=-.04, previous=None):
        return vg.choose_action(trial, measured, side, .008, previous)[0]
    assert decision() == "MINUS"
    assert decision(previous=-.04) == "BACK"
    assert decision(.04) == "BACK"  # outside the contributing vertices' base range
    trial.center = [340,105]
    assert decision() == "BACK"
    trial.center = [364,119]
    points[1]["trial"]["source"] = "auto"
    assert decision() == "BACK"
