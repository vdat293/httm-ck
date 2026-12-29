import asyncio
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from test_server import pick_controller as pc, server
from test_server.box_line import BoxLine, BINS, HOME, QR_READ_POSE, VALIDATED_ERR_BIN
from test_server.teach import BOX_GROUP, TeachStore


ROOT = Path(__file__).resolve().parents[2]


def box(execute=None, **kwargs):
    points = [dict(id=str(i), center_px=center, pose=[yaw,13,15,139,90,90],
                   trial=dict(source="manual_box", lift_observed=True, open_angle=55,
                              lift_pose=[yaw,17,20,136,90,90]))
              for i, (center, yaw) in enumerate([([316,153],77), ([354,151],80), ([349,166],80)])]
    return BoxLine("usb", {"camera":"usb"}, points, execute, **kwargs)


def test_box_segment_and_bounds():
    vision = box()
    assert vision.predict([325.5,145.5])["pose"] == [78,13,15,139,90,90]
    assert vision.predict([349,166])["pose"][0] == 80
    with pytest.raises(ValueError):
        vision.predict([325,135])
    with pytest.raises(ValueError):
        vision.predict([395,155])


def test_ir_handoff_requires_stop_ack_and_two_reads(monkeypatch):
    execute = AsyncMock(return_value="NAM")
    vision = box(execute)
    sent = []
    jpeg = cv2.imencode(".jpg", np.zeros((480,640,3), np.uint8))[1].tobytes()
    ctrl = pc.PickController(lambda cmd: sent.append(cmd) or True, lambda: True,
                             lambda: vision.setup.camera_uid, lambda: (jpeg, time.time()))
    monkeypatch.setattr(vision, "locate", lambda image: dict(status="located",center_px=[326,145],parcel=[]))
    reads = iter([None, ("NAM","260109"), ("NAM","260109")])
    monkeypatch.setattr(pc,"read_zone",lambda *args: next(reads))

    async def exercise():
        ctrl.start(vision,use_ir=True)
        for line in ["SORT:READY","SORT:HELD_IR","DETECT"]:
            ctrl.on_serial(line)
        assert ctrl.state == "box_hold" and sent[-1] == "STOP" and ctrl.worker is None
        ctrl.on_serial("LOG:EMERGENCY_STOP")
        await asyncio.wait_for(ctrl.worker, 2)
        assert ctrl.state == "arming" and ctrl.completed == 1 and ctrl.active
        assert sent[-2:] == ["BELT:SPEED:70", "SORT:IR:77,77,100,78,90,90"]
        ctrl.on_serial("SORT:READY")
        assert ctrl.state == "waiting" and ctrl.deadline == 0
        execute.assert_awaited_once()
        assert execute.await_args.args[-1] == "NAM"
        assert not any(cmd.startswith("SORT:PICK") for cmd in sent)
        ctrl.stop()
    asyncio.run(exercise())


@pytest.mark.parametrize("zone,interrupt", [("BAC",False), ("TRUNG",False), ("NAM",False), ("NAM",True)])
def test_box_motion_waits_for_visual_checks_and_opens_at_selected_bin(monkeypatch,zone,interrupt):
    vision = box()
    uart = SimpleNamespace(arm_stop_id=7, belt_state="STOPPED", read_pose=AsyncMock(return_value=HOME),
                           sensor_input=dict(active=True, at=time.time()), send=lambda *a, **kw: True)
    monkeypatch.setattr(server, "serial_mgr", uart)
    jpeg = cv2.imencode(".jpg", np.zeros((480,640,3),np.uint8))[1].tobytes()
    ctrl = SimpleNamespace(vision=vision,state="picking",connected=lambda:True,camera_uid=lambda:"usb",
                           frame=lambda:(jpeg,time.time()))
    plan = vision.predict([326,145])
    sent = []
    checks = []
    def inspect(*args):
        checks.append(1)
        return np.array([[250,165],[500,168]])
    monkeypatch.setattr(vision,"check_open",inspect)
    monkeypatch.setattr(server.ParcelOBBLocator,"default",lambda:SimpleNamespace(locate=lambda x, **kw:dict(status="empty")))
    async def move(pose, stop_id):
        assert stop_id == 7
        if pose[5] == 70:
            assert len(checks) >= 3
        sent.append(pose)
        uart.read_pose.return_value = pose
        if pose == [78,45,60,103,90,90]:
            uart.sensor_input = dict(active=False,at=time.time()+.01)
    monkeypatch.setattr(server,"move_arm_smoothly",move)
    sleep = asyncio.sleep
    holds = []
    async def wait(seconds):
        if seconds == 1.5:
            holds.append(sent[-1])
            if interrupt:
                ctrl.state = "stopped"
            return
        await sleep(seconds)
    monkeypatch.setattr(server.asyncio, "sleep", wait)
    cycle = server.execute_box(ctrl,vision,{},None,plan,zone)
    if interrupt:
        with pytest.raises(ValueError, match="lượt gắp đã đổi"):
            asyncio.run(cycle)
        assert sent[-1] == BINS[zone]+[90]
        assert BINS[zone]+[55] not in sent
        return
    asyncio.run(cycle)
    assert holds == [BINS[zone]+[90]]
    assert sent[-1] == HOME
    assert sent.index(BINS[zone]+[55]) == sent.index(BINS[zone]+[90])+1
    assert all(BINS[other]+[55] not in sent for other in BINS if other != zone)


def test_retry_does_not_double_count_stationary_box():
    from test_server.batch_scan import BatchScan
    scan = BatchScan(None, lambda msg: None)
    def frame(t, state):
        objects = [] if not state else [dict(track_id=1, zone="NAM", tracking_code="260109",binding_state=state)]
        scan.record(dict(frame_size=[640,480],objects=objects), t)
    frame(1, "locked")
    frame(10, "failed")
    frame(12, "scanning")
    frame(23, "locked")
    assert scan.count == 1
    frame(24, None)
    frame(25, None)
    frame(26, "locked")
    assert scan.count == 2


def test_diagnosis_does_not_wait_for_network_or_override_motion(monkeypatch):
    vision = box()
    gate = asyncio.Event()
    async def slow(*args):
        await gate.wait()
    vision.consult = slow
    async def run():
        vision.diagnose("qr", {})
        first = vision.advice_task
        vision.diagnose("position", {})
        assert first is vision.advice_task and not first.done()
        assert vision.predict([326,145])["pose"][0] == 78
        with pytest.raises(ValueError):
            vision.predict([400,180])
        gate.set()
        await first
    asyncio.run(run())


def test_wrong_bin_does_not_move(monkeypatch):
    vision = box()
    vision.expected_zone = "NAM"
    move = AsyncMock()
    monkeypatch.setattr(server, "move_arm_smoothly",move)
    with pytest.raises(ValueError,match="khay dự kiến"):
        asyncio.run(server.execute_box(None,vision,{},None,{},"BAC"))
    move.assert_not_awaited()


def _real_box_line(**kwargs):
    db = ROOT / "test_server/teach.sqlite3"
    if not db.is_file() or not (ROOT / "output/ir-box").is_dir() or not server.ParcelOBBLocator.default().available:
        pytest.skip("Replay requires local IR calibration, camera captures and detector weights")
    store = TeachStore(db)
    ref = store.reference(BOX_GROUP)
    assert ref is not None
    points = store.mapping(ref["camera"], (640, 480), BOX_GROUP).points
    # These archived frames were captured with the original calibrated camera alignment.
    points = [p for p in points if not (p.get("trial") or {}).get("profile")]
    return BoxLine(ref["camera"], ref, points, server.execute_box, **kwargs)


def test_lift_qr_and_err_bin_default_to_auto_and_reject_invalid_err_bin(station_web):
    vision = box()
    assert vision.lift_qr == "off"
    assert vision.allow_err_bin is True
    assert vision.continuous is True
    assert VALIDATED_ERR_BIN == [80, 150, 86, 124, 90]
    assert vision.err_bin == VALIDATED_ERR_BIN
    assert vision.validated_err_target() == VALIDATED_ERR_BIN

    with pytest.raises(ValueError, match="khay ERR được xác thực"):
        box(lift_qr="fallback", allow_err_bin=True, err_bin=None)
    with pytest.raises(ValueError, match="Không chọn khay ERR"):
        box(lift_qr="verify", allow_err_bin=True, err_bin=[60, 40, 50, 120, 90])
    with pytest.raises(ValueError, match="không được trùng khay"):
        box(lift_qr="fallback", allow_err_bin=True, err_bin=BINS["NAM"])

    client = TestClient(server._station)
    html = client.get("/").text
    assert 'id="boxLiftQr"' in html
    assert '<option value="off" selected="">' in html
    assert client.post("/api/line/start?mode=pick&lift_qr=verify").status_code == 409
    assert client.post("/api/line/start?mode=box&lift_qr=fallback&allow_err_bin=true&expected_zone=NAM").status_code == 409


def test_offline_real_images_lift_qr_decode_and_reject_motion_or_glare():
    vision = _real_box_line(lift_qr="verify")

    before_bac = cv2.imread(str(ROOT / "output/ir-box/260101-s0-80/before.jpg"))
    lift_bac = cv2.imread(str(ROOT / "output/ir-box/260101-s0-80/lift.jpg"))
    before_loc = vision.locate(before_bac)
    lift_loc = vision.locate(lift_bac)
    assert before_loc["status"] == "located" and lift_loc["status"] == "located"
    vision.check_lifted(before_loc, lift_loc)
    reading = vision.read_qr_in_box(lift_bac, lift_loc["parcel"], None, pc.read_zone)
    assert reading is not None and reading[0] == "BAC" and "260101" in reading[1]

    before_nam = cv2.imread(str(ROOT / "output/ir-box/260109-nam/before.jpg"))
    before_nam_loc = vision.locate(before_nam)
    assert before_nam_loc["status"] == "located"

    img_18 = cv2.imread(str(ROOT / "output/ir-box/260109-nam/18.jpg"))
    loc_18 = vision.locate(img_18)
    assert loc_18["status"] == "located"
    vision.check_lifted(before_nam_loc, loc_18)
    assert vision.read_qr_in_box(img_18, loc_18["parcel"], None, pc.read_zone) is None

    img_19 = cv2.imread(str(ROOT / "output/ir-box/260109-nam/19.jpg"))
    loc_19 = vision.locate(img_19)
    assert loc_19["status"] == "unsuitable"
    with pytest.raises(ValueError):
        vision.check_lifted(before_nam_loc, loc_19)

    img_20 = cv2.imread(str(ROOT / "output/ir-box/260109-nam/20.jpg"))
    loc_20 = vision.locate(img_20)
    assert loc_20["status"] in ("scene_changed", "partial")
    with pytest.raises(ValueError):
        vision.check_lifted(before_nam_loc, loc_20)


@pytest.mark.parametrize("mode", ["verify", "fallback"])
def test_real_lift_image_executes_box_cycle_and_preserves_1_5s_hold(monkeypatch, mode):
    vision = _real_box_line(lift_qr=mode, lift_qr_settle=0.0, lift_qr_timeout=2.5)
    before_img = cv2.imread(str(ROOT / "output/ir-box/260101-s0-80/before.jpg"))
    lift_bytes = (ROOT / "output/ir-box/260101-s0-80/lift.jpg").read_bytes()
    found = vision.locate(before_img)
    assert found["status"] == "located"
    belt_reading = vision.read_qr_in_box(before_img, found["parcel"], None, pc.read_zone)
    assert belt_reading is not None and belt_reading[0] == "BAC"
    plan = vision.predict(found["center_px"])
    assert plan["above_pose"] == [80, 17, 20, 136, 90, 90]

    uart = SimpleNamespace(
        arm_stop_id=11, belt_state="STOPPED", read_pose=AsyncMock(return_value=HOME),
        sensor_input=dict(active=True, at=time.time()), send=lambda *a, **kw: True,
    )
    monkeypatch.setattr(server, "serial_mgr", uart)
    monkeypatch.setattr(vision, "check_open", lambda *args: np.array([[250, 165], [500, 168]]))
    real_locator = server.ParcelOBBLocator.default()
    raised = [False]
    monkeypatch.setattr(
        server.ParcelOBBLocator, "default",
        lambda: SimpleNamespace(locate=lambda img, **kw: dict(status="empty") if raised[0] else real_locator.locate(img, **kw)),
    )
    sent = []
    async def move(pose, stop_id):
        assert stop_id == 11
        sent.append(pose)
        uart.read_pose.return_value = pose
        if pose == [plan["pose"][0], 45, 60, 103, 90, 90]:
            raised[0] = True
            uart.sensor_input = dict(active=False, at=time.time() + 0.01)

    monkeypatch.setattr(server, "move_arm_smoothly", move)
    sleep = asyncio.sleep
    holds = []
    async def wait(seconds):
        if seconds == 1.5:
            holds.append(sent[-1])
            return
        await sleep(0.005 if seconds <= 0.05 else seconds)
    monkeypatch.setattr(server.asyncio, "sleep", wait)

    reports = []
    ctrl = SimpleNamespace(
        vision=vision, state="picking", connected=lambda: True,
        camera_uid=lambda: vision.setup.camera_uid,
        frame=lambda: (lift_bytes, time.time()),
        target=dict(center_px=found["center_px"], zone="BAC" if mode == "verify" else None),
        report=reports.append, qr_ms=None, held_at=time.monotonic() - 1.0,
    )
    zone_arg = "BAC" if mode == "verify" else None
    belt_arg = belt_reading if mode == "verify" else None
    resolved = asyncio.run(server.execute_box(ctrl, vision, found, before_img, plan, zone_arg, belt_reading=belt_arg))

    assert resolved == "BAC"
    assert vision.last_lift_qr["status"] == ("matched" if mode == "verify" else "confirmed")
    assert holds == [BINS["BAC"] + [90]]
    assert sent.index(BINS["BAC"] + [55]) == sent.index(BINS["BAC"] + [90]) + 1
    assert sent[-1] == HOME
    assert all(BINS[other] + [55] not in sent for other in BINS if other != "BAC")


@pytest.mark.parametrize("allow_err", [True, False])
def test_real_unreadable_lift_18_19_20_routes_err_by_default_and_stops_when_disabled(monkeypatch, allow_err):
    vision = _real_box_line(lift_qr="fallback", allow_err_bin=allow_err, lift_qr_settle=0.0, lift_qr_timeout=0.35)
    before_img = cv2.imread(str(ROOT / "output/ir-box/260109-nam/before.jpg"))
    found = vision.locate(before_img)
    assert found["status"] == "located"
    plan = vision.predict(found["center_px"])
    assert plan["above_pose"] == [78, 17, 20, 136, 90, 90]

    frames = [
        (ROOT / "output/ir-box/260109-nam/18.jpg").read_bytes(),
        (ROOT / "output/ir-box/260109-nam/19.jpg").read_bytes(),
        (ROOT / "output/ir-box/260109-nam/20.jpg").read_bytes(),
        (ROOT / "output/ir-box/260109-nam/18.jpg").read_bytes(),
    ]
    index = [0]
    def next_frame():
        jpeg = frames[index[0] % len(frames)]
        index[0] += 1
        return jpeg, time.time()

    uart = SimpleNamespace(
        arm_stop_id=12, belt_state="STOPPED", read_pose=AsyncMock(return_value=HOME),
        sensor_input=dict(active=True, at=time.time()), send=lambda *a, **kw: True,
    )
    monkeypatch.setattr(server, "serial_mgr", uart)
    monkeypatch.setattr(vision, "check_open", lambda *args: np.array([[250, 165], [500, 168]]))
    real_locator = server.ParcelOBBLocator.default()
    raised = [False]
    monkeypatch.setattr(
        server.ParcelOBBLocator, "default",
        lambda: SimpleNamespace(locate=lambda img, **kw: dict(status="empty") if raised[0] else real_locator.locate(img, **kw)),
    )
    sent = []
    async def move(pose, stop_id):
        sent.append(pose)
        uart.read_pose.return_value = pose
        if pose == [plan["pose"][0], 45, 60, 103, 90, 90]:
            raised[0] = True
            uart.sensor_input = dict(active=False, at=time.time() + 0.01)
    monkeypatch.setattr(server, "move_arm_smoothly", move)
    sleep = asyncio.sleep
    holds = []
    async def wait(seconds):
        if seconds == 1.5:
            holds.append(sent[-1])
            return
        await sleep(0.005 if seconds <= 0.05 else seconds)
    monkeypatch.setattr(server.asyncio, "sleep", wait)

    ctrl = SimpleNamespace(
        vision=vision, state="picking", connected=lambda: True,
        camera_uid=lambda: vision.setup.camera_uid, frame=next_frame,
        target=dict(center_px=found["center_px"], zone=None),
    )
    if allow_err:
        resolved = asyncio.run(server.execute_box(ctrl, vision, found, before_img, plan, None))
        assert resolved == "ERR"
        assert vision.last_lift_qr == dict(mode="fallback", status="err_routed", zone="ERR")
        assert holds == [VALIDATED_ERR_BIN + [90]]
        assert sent.index(VALIDATED_ERR_BIN + [55]) == sent.index(VALIDATED_ERR_BIN + [90]) + 1
        assert sent[-1] == HOME
        assert all(BINS[z] + [55] not in sent for z in BINS)
    else:
        with pytest.raises(ValueError, match="dừng tại lift"):
            asyncio.run(server.execute_box(ctrl, vision, found, before_img, plan, None))
        assert vision.last_lift_qr["status"] == "unreadable_stopped"
        assert sent[-1] == QR_READ_POSE + [90]
        assert all(BINS[z] + [90] not in sent and BINS[z] + [55] not in sent for z in BINS)


@pytest.mark.parametrize("mode,allow_err,center,expected_zone", [
    ("off", False, [326, 145], False),    # ERR disabled + lift off -> must not execute
    ("off", True, [326, 145], "ERR"),     # lift off + ERR enabled -> routes straight to ERR after 2s
    ("fallback", True, [395, 155], False),  # > 8 px outside taught points -> MUST NOT lift!
    ("fallback", True, [326, 145], None),   # within 8 px + stable >= delay -> lifts to read QR
])
def test_controller_lift_qr_respects_2s_delay_err_default_and_8px_bound(monkeypatch, mode, allow_err, center, expected_zone):
    execute = AsyncMock(return_value="ERR" if expected_zone == "ERR" else "NAM")
    vision = box(execute, lift_qr=mode, allow_err_bin=allow_err, lift_qr_delay=0.18)
    sent = []
    jpeg = cv2.imencode(".jpg", np.zeros((480, 640, 3), np.uint8))[1].tobytes()
    ctrl = pc.PickController(lambda cmd: sent.append(cmd) or True, lambda: True,
                             lambda: vision.setup.camera_uid, lambda: (jpeg, time.time()))
    monkeypatch.setattr(vision, "locate", lambda image: dict(status="located", center_px=center, parcel=[]))
    monkeypatch.setattr(pc, "read_zone", lambda *args: None)

    async def exercise():
        ctrl.start(vision, use_ir=True)
        for line in ["SORT:READY", "SORT:HELD_IR", "LOG:EMERGENCY_STOP"]:
            ctrl.on_serial(line)
        if expected_zone is not False:
            await asyncio.wait_for(ctrl.worker, 2.5)
            execute.assert_awaited_once()
            assert execute.await_args.args[-1] is expected_zone
            assert ctrl.state == "arming" and ctrl.completed == 1 and ctrl.active
            ctrl.stop()
        else:
            await asyncio.sleep(0.45)
            execute.assert_not_awaited()
            ctrl.stop()
    asyncio.run(exercise())


@pytest.mark.parametrize("scenario,expected_match", [
    ("cached_single_frame", "dừng tại lift"),
    ("outside_box_qr", "dừng tại lift"),
    ("conflicting_lifted_codes", "không trùng nhau"),
    ("verify_belt_mismatch", "không khớp mã đã đọc trên băng"),
    ("estop_during_lift", "Trạng thái dừng đã thay đổi"),
])
def test_lift_qr_safety_guards_independent_frames_box_region_conflicts_and_estop(monkeypatch, scenario, expected_match):
    mode = "verify" if scenario == "verify_belt_mismatch" else "fallback"
    vision = box(lift_qr=mode, allow_err_bin=False, lift_qr_settle=0.0, lift_qr_timeout=0.3)
    plan = vision.predict([326, 145])
    found = dict(center_px=[326, 145])
    uart = SimpleNamespace(
        arm_stop_id=21, belt_state="STOPPED", read_pose=AsyncMock(return_value=HOME),
        sensor_input=dict(active=True, at=time.time()), send=lambda *a, **kw: True,
    )
    monkeypatch.setattr(server, "serial_mgr", uart)
    monkeypatch.setattr(vision, "check_open", lambda *args: np.array([[250, 165], [500, 168]]))
    sent = []
    at_lift = [False]
    async def move(pose, stop_id):
        sent.append(pose)
        uart.read_pose.return_value = pose
        if pose == QR_READ_POSE + [90]:
            at_lift[0] = True
            if scenario == "estop_during_lift":
                uart.arm_stop_id = 22
    monkeypatch.setattr(server, "move_arm_smoothly", move)

    zx = pytest.importorskip("zxingcpp")
    qr_img = np.full((480, 640, 3), 255, np.uint8)
    cells = np.asarray(zx.create_barcode("260101:BAC", zx.BarcodeFormat.QRCode, ec_level="H").to_image(add_quiet_zones=True))
    qr_img[20:140, 20:140] = cv2.cvtColor(cv2.resize(cells, (120, 120), interpolation=cv2.INTER_NEAREST), cv2.COLOR_GRAY2BGR)
    qr_jpeg = cv2.imencode(".jpg", qr_img)[1].tobytes()
    box_contour = np.array([[280, 80], [440, 80], [440, 240], [280, 240]], dtype=np.int32)
    monkeypatch.setattr(vision, "locate", lambda img: dict(status="located", center_px=[328, 147], parcel=box_contour))

    cached_stamp = [None]
    lift_reads = [0]
    def get_frame():
        if scenario == "cached_single_frame" and lift_reads[0] >= 1:
            return qr_jpeg, cached_stamp[0]
        now = time.time()
        if at_lift[0]:
            cached_stamp[0] = now
        return qr_jpeg, now

    if scenario == "cached_single_frame":
        def read_once(*args):
            lift_reads[0] += 1
            return ("BAC", "260101:BAC")
        monkeypatch.setattr(server, "read_zone", read_once)
    elif scenario == "conflicting_lifted_codes":
        reads = iter([("BAC", "260101:BAC"), ("NAM", "260109:NAM")])
        monkeypatch.setattr(server, "read_zone", lambda *args: next(reads, ("NAM", "260109:NAM")))
    elif scenario == "verify_belt_mismatch":
        monkeypatch.setattr(server, "read_zone", lambda *args: ("NAM", "260109:NAM"))

    ctrl = SimpleNamespace(
        vision=vision, state="picking", connected=lambda: True,
        camera_uid=lambda: "usb", frame=get_frame,
    )
    zone_arg = "BAC" if mode == "verify" else None
    belt_arg = ("BAC", "260101:BAC") if mode == "verify" else None
    with pytest.raises(ValueError, match=expected_match):
        asyncio.run(server.execute_box(ctrl, vision, found, None, plan, zone_arg, belt_reading=belt_arg))
    if scenario == "cached_single_frame":
        assert lift_reads[0] == 1
    assert sent[-1] == QR_READ_POSE + [90]
    assert all(BINS[z] + [55] not in sent for z in BINS)


@pytest.mark.parametrize("allow_err,expected_zone", [(False, None), (True, None), (True, "NAM")])
def test_lift_qr_err_bin_only_when_validated_and_explicitly_selected_with_1_5s_hold(monkeypatch, allow_err, expected_zone):
    err_pose = [60, 40, 50, 120, 90]
    vision = box(lift_qr="fallback", err_bin=err_pose, allow_err_bin=allow_err, lift_qr_settle=0.0, lift_qr_timeout=0.18)
    vision.expected_zone = expected_zone
    plan = vision.predict([326, 145])
    uart = SimpleNamespace(
        arm_stop_id=31, belt_state="STOPPED", read_pose=AsyncMock(return_value=HOME),
        sensor_input=dict(active=True, at=time.time()), send=lambda *a, **kw: True,
    )
    monkeypatch.setattr(server, "serial_mgr", uart)
    monkeypatch.setattr(vision, "check_open", lambda *args: np.array([[250, 165], [500, 168]]))
    monkeypatch.setattr(vision, "locate", lambda img: dict(status="located", center_px=[326, 145], parcel=np.array([[280,80],[440,80],[440,240],[280,240]], dtype=np.int32)))
    monkeypatch.setattr(server, "read_zone", lambda *args: None)
    monkeypatch.setattr(server.ParcelOBBLocator, "default", lambda: SimpleNamespace(locate=lambda x, **kw: dict(status="empty")))

    sent = []
    async def move(pose, stop_id):
        sent.append(pose)
        uart.read_pose.return_value = pose
        if pose == [plan["pose"][0], 45, 60, 103, 90, 90]:
            uart.sensor_input = dict(active=False, at=time.time() + 0.01)
    monkeypatch.setattr(server, "move_arm_smoothly", move)

    sleep = asyncio.sleep
    holds = []
    async def wait(seconds):
        if seconds == 1.5:
            holds.append(sent[-1])
            return
        await sleep(0.005 if seconds <= 0.05 else seconds)
    monkeypatch.setattr(server.asyncio, "sleep", wait)

    jpeg = cv2.imencode(".jpg", np.zeros((480, 640, 3), np.uint8))[1].tobytes()
    ctrl = SimpleNamespace(
        vision=vision, state="picking", connected=lambda: True,
        camera_uid=lambda: "usb", frame=lambda: (jpeg, time.time()),
        target=dict(center_px=[326, 145], zone=None),
    )

    if allow_err and expected_zone is None:
        resolved = asyncio.run(server.execute_box(ctrl, vision, dict(center_px=[326, 145]), None, plan, None))
        assert resolved == "ERR"
        assert vision.last_lift_qr["status"] == "err_routed"
        assert holds == [err_pose + [90]]
        assert sent.index(err_pose + [55]) == sent.index(err_pose + [90]) + 1
        assert sent[-1] == HOME
        assert all(BINS[z] + [55] not in sent for z in BINS)
    else:
        with pytest.raises(ValueError, match="dừng tại lift"):
            asyncio.run(server.execute_box(ctrl, vision, dict(center_px=[326, 145]), None, plan, None))
        assert sent[-1] == QR_READ_POSE + [90]
        assert err_pose + [55] not in sent
        assert all(BINS[z] + [55] not in sent for z in BINS)


def test_real_qr_read_pose_decodes_nam_without_belt_landmarks(monkeypatch):
    vision = _real_box_line(lift_qr="fallback", lift_qr_settle=0.0, lift_qr_timeout=2.5)
    before_img = cv2.imread(str(ROOT / "output/ir-box/260109-nam/before.jpg"))
    qr_path = ROOT / "output/ir-box/260109-nam/qr_pose.jpg"
    qr_img = cv2.imread(str(qr_path))
    qr_bytes = qr_path.read_bytes()

    found = vision.locate(before_img)
    assert found["status"] == "located"
    assert vision.locate(qr_img)["aligned"] is False
    lifted = vision.locate_qr_pose(qr_img, found)
    assert lifted["status"] == "located" and lifted["source"] == "qr_pose"
    reading = vision.read_qr_in_box(qr_img, lifted["parcel"], None, pc.read_zone)
    assert reading is not None and reading[0] == "NAM" and "260109" in reading[1]

    plan = vision.predict(found["center_px"])
    uart = SimpleNamespace(
        arm_stop_id=41, belt_state="STOPPED", read_pose=AsyncMock(return_value=HOME),
        sensor_input=dict(active=True, at=time.time()), send=lambda *a, **kw: True,
    )
    monkeypatch.setattr(server, "serial_mgr", uart)
    monkeypatch.setattr(vision, "check_open", lambda *args: np.array([[250, 165], [500, 168]]))
    real_locator = server.ParcelOBBLocator.default()
    raised = [False]
    monkeypatch.setattr(
        server.ParcelOBBLocator, "default",
        lambda: SimpleNamespace(locate=lambda img, **kw: dict(status="empty") if raised[0] else real_locator.locate(img, **kw)),
    )
    sent = []
    async def move(pose, stop_id):
        assert stop_id == 41
        sent.append(pose)
        uart.read_pose.return_value = pose
        if pose == [plan["pose"][0], 45, 60, 103, 90, 90]:
            raised[0] = True
            uart.sensor_input = dict(active=False, at=time.time() + 0.01)
    monkeypatch.setattr(server, "move_arm_smoothly", move)
    sleep = asyncio.sleep
    holds = []
    async def wait(seconds):
        if seconds == 1.5:
            holds.append(sent[-1])
            return
        await sleep(0.005 if seconds <= 0.05 else seconds)
    monkeypatch.setattr(server.asyncio, "sleep", wait)

    ctrl = SimpleNamespace(
        vision=vision, state="picking", connected=lambda: True,
        camera_uid=lambda: vision.setup.camera_uid,
        frame=lambda: (qr_bytes, time.time()),
        target=dict(center_px=found["center_px"], zone=None),
        report=lambda msg: None, qr_ms=None, held_at=time.monotonic() - 1.0,
    )
    resolved = asyncio.run(server.execute_box(ctrl, vision, found, before_img, plan, None))
    assert resolved == "NAM"
    assert vision.last_lift_qr == dict(mode="fallback", status="confirmed", zone="NAM")
    assert QR_READ_POSE + [90] in sent
    assert sent.index(QR_READ_POSE + [90]) == sent.index(plan["above_pose"]) + 1
    assert holds == [BINS["NAM"] + [90]]
    assert sent[-1] == HOME


def test_sensor_block_updates_sensor_input_and_transient_multiple_retries(monkeypatch):
    mgr = server.SerialManager()
    mgr.sensor_input = {"status": "ready", "level": "HIGH", "active": False, "at": 1.0, "ir_sort": True}
    mgr._parse_rx("SENSOR:BLOCK")
    assert mgr.sensor_input["active"] is True and mgr.sensor_input["at"] > 1.0
    mgr._parse_rx("SENSOR:CLEAR")
    assert mgr.sensor_input["active"] is False

    execute = AsyncMock(return_value="NAM")
    vision = box(execute)
    jpeg = cv2.imencode(".jpg", np.zeros((480, 640, 3), np.uint8))[1].tobytes()
    ctrl = pc.PickController(lambda cmd: True, lambda: True, lambda: "usb", lambda: (jpeg, time.time()))
    locates = iter([
        dict(status="multiple", objects=[dict(confidence=0.9), dict(confidence=0.9)]),
        dict(status="located", center_px=[326, 145], parcel=[]),
        dict(status="located", center_px=[326, 145], parcel=[]),
        dict(status="located", center_px=[326, 145], parcel=[]),
    ])
    monkeypatch.setattr(vision, "locate", lambda image: next(locates, dict(status="located", center_px=[326, 145], parcel=[])))
    monkeypatch.setattr(pc, "read_zone", lambda *args: ("NAM", "260109"))

    async def exercise():
        ctrl.start(vision, use_ir=True)
        for line in ["SORT:READY", "SORT:HELD_IR", "LOG:EMERGENCY_STOP"]:
            ctrl.on_serial(line)
        await asyncio.wait_for(ctrl.worker, 2.5)
        assert ctrl.state == "arming" and ctrl.completed == 1 and ctrl.active
        execute.assert_awaited_once()
        ctrl.stop()
    asyncio.run(exercise())


def test_continuous_auto_routes_unreadable_and_conflicting_qr_to_err_and_keeps_running(monkeypatch):
    zones_delivered = []
    async def fake_execute(ctrl, vision, found, image, plan, zone, *, belt_reading=None):
        zones_delivered.append(zone)
        return zone

    vision = box(fake_execute, lift_qr_delay=0.15)
    sent = []
    jpeg = cv2.imencode(".jpg", np.zeros((480, 640, 3), np.uint8))[1].tobytes()
    ctrl = pc.PickController(lambda cmd: sent.append(cmd) or True, lambda: True,
                             lambda: vision.setup.camera_uid, lambda: (jpeg, time.time()))
    monkeypatch.setattr(vision, "locate", lambda image: dict(status="located", center_px=[326, 145], parcel=[]))

    phase = [0]
    conflict_toggle = [0]
    def read_qr(*args):
        if phase[0] == 0:
            return None  # Box 1: unreadable QR -> ERR
        if phase[0] == 1:
            conflict_toggle[0] += 1
            return ("BAC", "001") if conflict_toggle[0] % 2 else ("NAM", "002")  # Box 2: conflicting QR -> ERR
        return ("NAM", "260109")  # Box 3: valid NAM QR -> NAM

    monkeypatch.setattr(pc, "read_zone", read_qr)

    async def exercise():
        ctrl.start(vision, use_ir=True)
        for idx in range(3):
            phase[0] = idx
            ctrl.on_serial("SORT:READY")
            assert ctrl.state == "waiting" and ctrl.deadline == 0
            ctrl.on_serial("SORT:HELD_IR")
            assert ctrl.state == "box_hold"
            ctrl.on_serial("LOG:EMERGENCY_STOP")
            await asyncio.wait_for(ctrl.worker, 2.5)
            assert ctrl.active and ctrl.state == "arming"
            assert ctrl.completed == idx + 1
        assert zones_delivered == ["ERR", "ERR", "NAM"]
        assert sum(cmd.startswith("SORT:IR:") for cmd in sent) == 4  # initial + 3 auto resumes
        ctrl.stop()

    asyncio.run(exercise())


def test_direct_err_bin_execution_skips_qr_pose_and_returns_home(monkeypatch):
    vision = box(lift_qr="off", allow_err_bin=True)
    plan = vision.predict([326, 145])
    uart = SimpleNamespace(
        arm_stop_id=55, belt_state="STOPPED", read_pose=AsyncMock(return_value=HOME),
        sensor_input=dict(active=True, at=time.time()), send=lambda *a, **kw: True,
    )
    monkeypatch.setattr(server, "serial_mgr", uart)
    monkeypatch.setattr(vision, "check_open", lambda *args: np.array([[250, 165], [500, 168]]))
    monkeypatch.setattr(server.ParcelOBBLocator, "default", lambda: SimpleNamespace(locate=lambda x, **kw: dict(status="empty")))
    sent = []
    async def move(pose, stop_id):
        sent.append(pose)
        uart.read_pose.return_value = pose
        if pose == [plan["pose"][0], 45, 60, 103, 90, 90]:
            uart.sensor_input = dict(active=False, at=time.time() + 0.01)
    monkeypatch.setattr(server, "move_arm_smoothly", move)
    sleep = asyncio.sleep
    holds = []
    async def wait(seconds):
        if seconds == 1.5:
            holds.append(sent[-1])
            return
        await sleep(0.005 if seconds <= 0.05 else seconds)
    monkeypatch.setattr(server.asyncio, "sleep", wait)
    jpeg = cv2.imencode(".jpg", np.zeros((480, 640, 3), np.uint8))[1].tobytes()
    ctrl = SimpleNamespace(
        vision=vision, state="picking", connected=lambda: True,
        camera_uid=lambda: "usb", frame=lambda: (jpeg, time.time()),
        target=dict(center_px=[326, 145], zone="ERR"),
    )
    resolved = asyncio.run(server.execute_box(ctrl, vision, dict(center_px=[326, 145]), None, plan, "ERR"))
    assert resolved == "ERR"
    assert QR_READ_POSE + [90] not in sent
    assert holds == [VALIDATED_ERR_BIN + [90]]
    assert sent.index(VALIDATED_ERR_BIN + [55]) == sent.index(VALIDATED_ERR_BIN + [90]) + 1
    assert sent[-1] == HOME


def _simulated_belt_line(**kwargs):
    """Exercise interpolation and motion without a station database or camera captures."""
    points = []
    for fx, fy, yaw, shoulder, elbow, wrist in [
        (.4500, .1655, 77, 7, 10, 141), (.4281, .2144, 76, 10, 6, 135),
        (.3875, .2713, 73, 10, 6, 135), (.4680, .2618, 78, 9, 6, 136),
    ]:
        trial = dict(source="manual_box", coordinate_space="raw_belt", fx=fx, fy=fy,
                     lift_observed=True, open_angle=55,
                     lift_pose=[yaw, shoulder + 4, elbow + 5, wrist, 90, 96],
                     mid_pose=[yaw, 24, 28, 135, 90, 96], waypoint_pose=[yaw, 38, 40, 129, 90, 96])
        points.append(dict(id=str(yaw), pose=[yaw, shoulder, elbow, wrist, 90, 96], trial=trial))
    return BoxLine("simulated", {"camera": "reference"}, points, server.execute_box, **kwargs)


def test_shifted_camera_with_visible_conveyor_uses_2d_interpolation_and_rejects_difficult_angles():
    from test_server.box_line import DifficultAngleError
    vision = _simulated_belt_line()
    assert len(vision.belt_points) >= 4
    belt = dict(visible=True, edges_px=dict(left=49, top=67, right=640, bottom=319))

    # 1. Exact vertex reproduction at taught top-edge box (fx=0.4500, fy=0.1655) with lowered height
    p_top = vision.predict([315.0, 108.7], aligned=False, belt=belt)
    assert p_top["pose"] == [77, 7, 10, 141, 90, 96]
    assert p_top["above_pose"] == [77, 11, 15, 141, 90, 96]
    assert p_top["mid_pose"] == [77, 24, 28, 135, 90, 96]
    assert p_top["waypoint_pose"] == [77, 38, 40, 129, 90, 96]

    # 2. Smooth 2D interpolation inside the triangle/segment between taught samples
    p_mid = vision.predict([308.0, 114.0], aligned=False, belt=belt)
    assert p_mid["method"] in ("belt_2d_triangle", "belt_2d_segment", "belt_2d_nearest")
    assert 73 <= p_mid["pose"][0] <= 78 and p_mid["pose"][5] == 96

    # 3. Strict mode raises DifficultAngleError outside envelope; continuous non-strict mode returns smooth fallback + diag
    with pytest.raises(DifficultAngleError) as exc_info:
        vision.predict([520.0, 260.0], aligned=False, belt=belt, strict=True)
    diag = exc_info.value.diagnostics
    assert diag["status"] == "difficult_angle" and diag["allowed"] is False
    assert "pose" not in diag
    assert "outside_taught_envelope" in diag["reasons"]

    p_cont = vision.predict([520.0, 260.0], aligned=False, belt=belt, strict=False)
    assert p_cont["method"] == "belt_2d_continuous"
    assert p_cont["pose"][5] == 96
    assert p_cont["difficult_angle_diag"]["allowed"] is True
    assert "outside_taught_envelope" in p_cont["difficult_angle_diag"]["reasons"]


def test_difficult_angle_stops_only_in_single_mode_and_continuous_auto_never_self_stops(monkeypatch):
    execute = AsyncMock()
    # A. Non-continuous (strict) mode stops before arm motion and calls DeepSeek callback
    vision_strict = _simulated_belt_line(continuous=False)
    vision_strict.execute = execute
    difficult_calls = []
    vision_strict.on_difficult_angle = lambda v, exc, f: difficult_calls.append((exc.diagnostics["reasons"], f["center_px"]))

    belt = dict(visible=True, edges_px=dict(left=49, top=67, right=640, bottom=319))
    jpeg = cv2.imencode(".jpg", np.zeros((480, 640, 3), np.uint8))[1].tobytes()
    sent = []
    ctrl = pc.PickController(lambda cmd: sent.append(cmd) or True, lambda: True,
                             lambda: vision_strict.setup.camera_uid, lambda: (jpeg, time.time()))
    monkeypatch.setattr(vision_strict, "locate", lambda img: dict(
        status="located", center_px=[520.0, 260.0], aligned=False, belt=belt,
        confidence=0.92, angle_deg=-85.0, parcel=[],
    ))
    monkeypatch.setattr(pc, "read_zone", lambda *args: ("NAM", "260109"))

    async def exercise_strict():
        ctrl.start(vision_strict, use_ir=True)
        for line in ["SORT:READY", "SORT:HELD_IR", "LOG:EMERGENCY_STOP"]:
            ctrl.on_serial(line)
        await asyncio.wait_for(ctrl.worker, 2.5)
        assert not ctrl.active and ctrl.state == "fault"
        execute.assert_not_awaited()
        assert len(difficult_calls) == 1
        assert "outside_taught_envelope" in difficult_calls[0][0]

    asyncio.run(exercise_strict())

    # B. Continuous Auto NEVER stops on difficult angle or RETRY miss — keeps running and still notifies DeepSeek!
    vision_cont = _simulated_belt_line(continuous=True)
    cont_results = iter(["RETRY", "NAM"])
    cont_exec = AsyncMock(side_effect=lambda *args, **kwargs: next(cont_results))
    vision_cont.execute = cont_exec
    cont_diff = []
    vision_cont.on_difficult_angle = lambda v, exc, f: cont_diff.append(exc.diagnostics)
    sent2 = []
    ctrl2 = pc.PickController(lambda cmd: sent2.append(cmd) or True, lambda: True,
                              lambda: vision_cont.setup.camera_uid, lambda: (jpeg, time.time()))
    monkeypatch.setattr(vision_cont, "locate", lambda img: dict(
        status="located", center_px=[520.0, 260.0], aligned=False, belt=belt,
        confidence=0.92, angle_deg=-85.0, parcel=[],
    ))

    async def exercise_cont():
        ctrl2.start(vision_cont, use_ir=True)
        # First cycle: RETRY miss -> must NOT stop, must resume IR!
        for line in ["SORT:READY", "SORT:HELD_IR", "LOG:EMERGENCY_STOP"]:
            ctrl2.on_serial(line)
        await asyncio.wait_for(ctrl2.worker, 2.5)
        assert ctrl2.active and ctrl2.state == "arming"
        assert ctrl2.completed == 0
        # Second cycle: succeeds -> still stays active!
        for line in ["SORT:READY", "SORT:HELD_IR", "LOG:EMERGENCY_STOP"]:
            ctrl2.on_serial(line)
        await asyncio.wait_for(ctrl2.worker, 2.5)
        assert ctrl2.active and ctrl2.state == "arming"
        assert ctrl2.completed == 1
        assert len(cont_diff) == 2 and all(d["allowed"] is True for d in cont_diff)
        # Transient ESP32 ERROR must NOT stop continuous Auto either!
        ctrl2.on_serial("ERROR:DETECT_TIMEOUT")
        assert ctrl2.active and ctrl2.state == "arming"
        # Manual Stop stops it immediately
        ctrl2.stop()
        assert not ctrl2.active

    asyncio.run(exercise_cont())


def test_execute_box_keeps_hold_angle_96_and_stepwise_s3_all_the_way_to_err(monkeypatch):
    vision = _simulated_belt_line(lift_qr="fallback", allow_err_bin=True, lift_qr_settle=0.0, lift_qr_timeout=0.18)
    belt = dict(visible=True, edges_px=dict(left=49, top=54, right=640, bottom=318))
    plan = vision.predict([302.0, 110.6], aligned=False, belt=belt)
    assert plan["pose"] == [76, 10, 6, 135, 90, 96]

    uart = SimpleNamespace(
        arm_stop_id=71, belt_state="STOPPED", read_pose=AsyncMock(return_value=HOME),
        sensor_input=dict(active=True, at=time.time()), send=lambda *a, **kw: True,
    )
    monkeypatch.setattr(server, "serial_mgr", uart)
    monkeypatch.setattr(vision, "check_open", lambda *args: np.array([[200, 120], [400, 120]]))
    monkeypatch.setattr(server, "detect_belt_geometry", lambda img: belt)
    monkeypatch.setattr(vision, "locate_qr_pose", lambda img, before=None: dict(
        status="located", center_px=[310, 150], parcel=np.array([[220, 60], [400, 60], [400, 240], [220, 240]], dtype=np.int32),
    ))
    monkeypatch.setattr(server, "read_zone", lambda *args: None)
    monkeypatch.setattr(server.ParcelOBBLocator, "default", lambda: SimpleNamespace(locate=lambda x, **kw: dict(status="empty")))

    sent = []
    async def move(pose, stop_id):
        sent.append(pose)
        uart.read_pose.return_value = pose
        if pose == plan["waypoint_pose"]:
            uart.sensor_input = dict(active=False, at=time.time() + 0.01)
    monkeypatch.setattr(server, "move_arm_smoothly", move)

    sleep = asyncio.sleep
    holds = []
    async def wait(seconds):
        if seconds in (0.6, 1.5):
            holds.append(sent[-1])
            return
        await sleep(0.005 if seconds <= 0.5 else seconds)
    monkeypatch.setattr(server.asyncio, "sleep", wait)

    jpeg = cv2.imencode(".jpg", np.zeros((480, 640, 3), np.uint8))[1].tobytes()
    ctrl = SimpleNamespace(
        vision=vision, state="picking", connected=lambda: True,
        camera_uid=lambda: vision.setup.camera_uid, frame=lambda: (jpeg, time.time()),
        target=dict(center_px=[302.0, 110.6], zone=None),
    )
    resolved = asyncio.run(server.execute_box(ctrl, vision, dict(center_px=[302.0, 110.6], aligned=False, belt=belt), None, plan, None))
    assert resolved == "ERR"
    assert QR_READ_POSE + [96] in sent
    assert plan["mid_pose"] in sent
    assert plan["waypoint_pose"] in sent
    assert holds == [VALIDATED_ERR_BIN + [96]]
    assert sent.index(VALIDATED_ERR_BIN + [55]) == sent.index(VALIDATED_ERR_BIN + [96]) + 1
    assert sent[-1] == HOME
    # Gripper must NEVER loosen back to 90° while carrying between grip and bin release!
    grip_idx = sent.index(plan["pose"])
    release_idx = sent.index(VALIDATED_ERR_BIN + [55])
    assert all(p[5] == 96 for p in sent[grip_idx:release_idx])


def test_top_edge_clipped_damaged_and_opencv_belt_fallback(monkeypatch):
    vision = _simulated_belt_line(continuous=True)
    # Build a synthetic green conveyor belt frame with a dark-taped box clipped at the very top edge y=0.
    img = np.full((480, 640, 3), (220, 220, 220), np.uint8)
    # Green conveyor deck (HSV H≈75, S≈130, V≈120 -> BGR ≈ (65, 120, 60))
    img[56:318, 48:640] = (65, 120, 60)
    # Dark-taped box resting near top edge y=0..158, x=248..388
    img[0:70, 248:388] = (235, 235, 235)
    img[70:158, 248:388] = (25, 25, 25)

    # Case 1: YOLO returns partial + parcel_damaged clipped at top edge y=0 -> MUST be accepted with compensated cy!
    yolo_partial_top = {
        "status": "partial",
        "clipped_top": True,
        "bbox": [248, 0, 388, 158],
        "objects": [{
            "status": "partial",
            "partial": True,
            "clipped_top": True,
            "parcel_class": "parcel_damaged",
            "confidence": 0.58,
            "center_px": [318.0, 79.0],
            "raw_center_px": [318.0, 72.0],
            "bbox": [248, 0, 388, 158],
            "obb": [[248.0, 0.0], [388.0, 0.0], [388.0, 158.0], [248.0, 158.0]],
            "angle_deg": 90.0,
            "area": 22120.0,
        }],
    }
    monkeypatch.setattr(server.ParcelOBBLocator, "default", lambda: SimpleNamespace(locate=lambda *a, **kw: yolo_partial_top))
    monkeypatch.setattr("test_server.box_line.ParcelOBBLocator.default", lambda: SimpleNamespace(locate=lambda *a, **kw: yolo_partial_top))
    found_yolo = vision.locate(img)
    assert found_yolo["status"] == "located"
    assert found_yolo["clipped_top"] is True
    assert found_yolo["grasp_center_px"][1] <= 80.0
    plan_yolo = vision.predict(
        found_yolo["center_px"], aligned=False, belt=found_yolo["belt"],
        raw_center=found_yolo["grasp_center_px"], found=found_yolo, strict=False,
    )
    assert plan_yolo["pose"][5] == 96 and 75 <= plan_yolo["pose"][0] <= 80

    # Case 2: YOLO completely misses ("empty") -> fast OpenCV green-belt footprint MUST catch the box!
    monkeypatch.setattr("test_server.box_line.ParcelOBBLocator.default", lambda: SimpleNamespace(locate=lambda *a, **kw: {"status": "empty", "objects": []}))
    found_cv = vision.locate(img)
    assert found_cv["status"] == "located"
    assert found_cv["detector"] == "opencv_belt"
    assert found_cv["clipped_top"] is True
    assert abs(found_cv["grasp_center_px"][0] - 318.0) <= 6.0
    assert abs(found_cv["grasp_center_px"][1] - 78.0) <= 6.0


@pytest.mark.parametrize("route", ["belt", "lift", "err", "retry", "stop"])
def test_box_cycle_syncs_one_scan_and_one_attempt(tmp_path, monkeypatch, route):
    from test_server.batch_scan import BatchScan
    from test_server.parcel_history import EventWriter, ParcelHistory

    history = ParcelHistory(tmp_path / "logistics.db")
    writer = EventWriter(history)
    scan = BatchScan(None, lambda _: None)
    scan.task = object()
    scan.persist = writer.submit
    monkeypatch.setattr(server, "batch_scan", scan)
    monkeypatch.setattr(server, "event_writer", writer)
    monkeypatch.setattr(server, "auto_pick_slot", 0)
    reading = ("NAM", "260109:NAM")
    now = time.time()
    item = dict(track_id=7, center_px=[326, 145], binding_state="failed")
    if route in ("belt", "retry", "stop"):
        item.update(binding_state="locked", tracking_code="260109", zone="NAM")
    for stamp in [now - 1.2, now]:
        scan.record(dict(frame_size=[640, 480], objects=[item]), stamp, b"photo")

    async def execute(ctrl, vision, found, image, plan, zone, **kwargs):
        assert scan.box_attempt
        # A lingering firmware reply or a detection on the moving arm cannot complete a second pick.
        ctrl.on_serial("SORT:DONE")
        scan.record(dict(frame_size=[640, 480], objects=[dict(
            track_id=12, binding_state="locked", tracking_code="other", zone="BAC")]), time.time())
        if route == "stop":
            ctrl.stop()
            raise asyncio.CancelledError
        if route == "lift":
            vision.lifted_reading = reading
        return {"err": "ERR", "retry": "RETRY"}.get(route, "NAM")

    async def run():
        ctrl = pc.PickController(lambda _: True, lambda: True, lambda: "usb", lambda: None)
        ctrl.event_sink = server.persist_pick
        ctrl.vision = vision = box(execute, lift_qr="off" if route == "belt" else "fallback")
        ctrl.use_ir = True
        belt = reading if route in ("belt", "retry", "stop") else None
        task = ctrl._execute_box(vision, {"grasp_center_px": [326, 145]}, None, {"method": "test"},
                                 [326, 145], "NAM" if belt else None, belt_reading=belt)
        if route == "stop":
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            await task
        assert ctrl.completed == int(route not in ("retry", "stop"))
        assert scan.box_attempt is None
        ctrl.stop()

    try:
        asyncio.run(run())
    finally:
        writer.close()
    assert not writer.failed
    assert scan.count == 1 and len(history.records()["items"]) == 1
    assert history.totals()["attempts"] == 1 and history.totals()["pending"] == 0
    record = history.detail(1)
    assert record["code"] == (None if route == "err" else "260109")
    assert record["status"] == ("MANUAL_REVIEW" if route == "err" else
                                "PICK_FAILED" if route in ("retry", "stop") else "SORTED")
    pick, = record["picks"]
    assert pick["zone"] == ("ERR" if route == "err" else "NAM")
    assert pick["outcome"] == {"retry": "failed", "stop": "interrupted"}.get(route, "success")


def test_usb_reteach_isolates_previous_samples_and_stops_outside_region():
    from test_server.box_line import DifficultAngleError

    old = _simulated_belt_line().belt_points
    sample = dict(id="new", camera_uid="usb", pose=[114, 35, 21, 130, 90, 96],
                  trial=dict(profile="usb_20261229", source="manual_box", coordinate_space="raw_belt",
                             fx=.55, fy=.446, open_angle=55, lift_observed=True,
                             lift_pose=[114, 38, 30, 124, 90, 96],
                             mid_pose=[114, 36, 24, 128, 90, 96],
                             waypoint_pose=[77, 38, 30, 124, 90, 96]))
    points = old + [sample]
    vision = BoxLine("usb", {"camera": "usb"}, points, None, continuous=True)
    belt = dict(visible=True, edges_px=dict(left=0, top=26, right=640, bottom=326))
    plan = vision.predict([352, 160], belt=belt)
    assert plan["samples"] == ["new"]
    assert plan["pose"] == sample["pose"]
    with pytest.raises(DifficultAngleError):
        vision.predict([288, 76], belt=belt)
    with pytest.raises(ValueError, match="webcam USB"):
        BoxLine("other", {"camera": "usb"}, points, None)


def test_continuous_usb_remeasures_outside_region_then_resumes_ir(monkeypatch):
    point = dict(id="usb4", camera_uid="usb", pose=[113, 34, 21, 130, 90, 96],
                 trial=dict(profile="usb_20261229", source="manual_box", coordinate_space="raw_belt",
                            fx=.5319, fy=.3456, angle_deg=85.7, open_angle=55, lift_observed=True,
                            lift_pose=[113, 38, 30, 124, 90, 96],
                            mid_pose=[113, 36, 24, 128, 90, 96],
                            waypoint_pose=[77, 38, 30, 124, 90, 96]))
    execute = AsyncMock(return_value="NAM")
    vision = BoxLine("usb", {"camera": "usb"}, [point], execute, continuous=True)
    belt = dict(visible=True, edges_px=dict(left=0, top=32, right=640, bottom=318))
    center = [520, 250]
    jpeg = cv2.imencode(".jpg", np.zeros((480, 640, 3), np.uint8))[1].tobytes()
    sent = []
    ctrl = pc.PickController(lambda cmd: sent.append(cmd) or True, lambda: True,
                             lambda: "usb", lambda: (jpeg, time.time()))
    monkeypatch.setattr(vision, "locate", lambda image: dict(
        status="located", center_px=list(center), aligned=False, belt=belt,
        confidence=.92, angle_deg=85.7, parcel=[]))
    monkeypatch.setattr(pc, "read_zone", lambda *args: ("NAM", "260109"))

    async def exercise():
        ctrl.start(vision, use_ir=True)
        for line in ["SORT:READY", "SORT:HELD_IR", "LOG:EMERGENCY_STOP"]:
            ctrl.on_serial(line)
        for _ in range(60):
            await asyncio.sleep(.025)
            if "đo lại" in ctrl.message:
                break
        assert "đo lại" in ctrl.message and ctrl.active and ctrl.state == "locating"
        execute.assert_not_awaited()
        assert sent.count("STOP") == 1
        center[:] = [341.5, 133.3]
        await asyncio.wait_for(ctrl.worker, 2)
        assert execute.await_args.args[4]["pose"] == point["pose"]
        assert ctrl.active and ctrl.completed == 1 and ctrl.state == "arming"
        ctrl.stop()
        assert not ctrl.active

    asyncio.run(exercise())


def test_usb_square_outline_requires_agreement_with_detector():
    image = np.zeros((480, 640, 3), dtype=np.uint8)
    image[:] = (55, 155, 45)
    cv2.rectangle(image, (262, 50), (442, 225), (230, 230, 230), -1)
    belt = dict(edges_px=dict(left=0, top=32, right=640, bottom=330))
    corners, angle = BoxLine._usb_outline(image, belt, [356, 136])
    assert abs(angle) % 90 < 1 and np.ptp(corners[:, 0]) == 180
    assert BoxLine._usb_outline(image, belt, [295, 150]) is None


@pytest.mark.parametrize("mode,zone", [("fallback", "NAM"), ("fallback", "ERR"), ("off", "ERR")])
def test_usb_qr_routing_lifts_only_once_and_continues(monkeypatch, mode, zone):
    sample = dict(id="usb4", camera_uid="usb", pose=[113, 34, 21, 130, 90, 96],
                  trial=dict(profile="usb_20261229", source="manual_box", coordinate_space="raw_belt",
                             fx=.5319, fy=.3456, angle_deg=85.7, open_angle=55, lift_observed=True,
                             lift_pose=[113, 38, 30, 124, 90, 96],
                             mid_pose=[113, 36, 24, 128, 90, 96],
                             waypoint_pose=[77, 38, 30, 124, 90, 96]))
    vision = BoxLine("usb", {"camera": "usb"}, [sample], server.execute_box, continuous=True,
                     lift_qr=mode, lift_qr_delay=.15, lift_qr_settle=.01, lift_qr_timeout=.45)
    image = np.full((480, 640, 3), (55, 155, 45), dtype=np.uint8)
    jpeg = cv2.imencode(".jpg", image)[1].tobytes()
    belt = dict(visible=True, edges_px=dict(left=0, top=32, right=640, bottom=318))
    sent, reads = [], []
    monkeypatch.setattr(vision, "locate", lambda image: dict(
        status="located", center_px=[341, 133], aligned=False, belt=belt, confidence=.84,
        angle_deg=2.7, parcel=[]))
    monkeypatch.setattr(pc, "read_zone", lambda *args: None)
    monkeypatch.setattr(vision, "check_open", lambda *args: np.array([[193, 156], [470, 135]]))
    monkeypatch.setattr(vision, "locate_qr_pose", lambda *args: dict(
        status="located", center_px=[340, 134], parcel=[]))
    monkeypatch.setattr(server.ParcelOBBLocator, "default", lambda: SimpleNamespace(
        locate=lambda *args, **kwargs: dict(status="empty")))
    lift = sample["trial"]["lift_pose"]

    def read_again(*args):
        reads.append(list(sent[-1]))
        return None if zone == "ERR" else ("NAM", "260109")

    def sensor(*args, **kwargs):
        uart.sensor_input = dict(active=False, at=time.time())

    uart = SimpleNamespace(arm_stop_id=7, arm_smooth_ready=True, belt_state="STOPPED",
                           read_pose=AsyncMock(return_value=HOME),
                           sensor_input=dict(active=True, at=time.time()), send=sensor)
    monkeypatch.setattr(server, "serial_mgr", uart)
    monkeypatch.setattr(vision, "read_qr_in_box", read_again)

    async def move(pose, stop_id):
        sent.append(pose)
        uart.read_pose.return_value = pose

    monkeypatch.setattr(server, "move_arm_smoothly", move)
    ctrl = pc.PickController(lambda cmd: True, lambda: True, lambda: "usb", lambda: (jpeg, time.time()))

    async def run():
        ctrl.start(vision, use_ir=True)
        for line in ["SORT:READY", "SORT:HELD_IR", "LOG:EMERGENCY_STOP"]:
            ctrl.on_serial(line)
        await asyncio.wait_for(ctrl.worker, 6)
        assert sent.count(lift) == 1
        if mode == "off":
            assert not reads
        else:
            assert len(reads) >= 2 and all(r == lift for r in reads)
        target = BINS.get(zone, VALIDATED_ERR_BIN)
        assert target + [55] in sent and sent[-1] == HOME
        assert ctrl.active and ctrl.completed == 1 and ctrl.state == "arming"
        ctrl.stop()

    asyncio.run(run())


def test_usb_jaws_check_current_box_edges_and_reject_shift_or_overlap(monkeypatch):
    vision = box()
    vision.measured = True
    image = np.full((480, 640, 3), (55, 155, 45), dtype=np.uint8)
    for template, (x, y) in zip(vision.pins, [(228, 156), (500, 127)]):
        h, w = template.shape
        image[y-24:y-24+h, x-18:x-18+w] = template[:, :, None]
    # A diagonal detection before approach overestimates the width of this square box.
    found = dict(aligned=False, center_px=[358, 158],
                 raw=[[232, 158], [358, 32], [484, 158], [358, 284]])
    current = dict(status="located", detector="yolo_obb", confidence=.85,
                   center_px=[359, 148], raw=[[268, 50], [450, 50], [450, 246], [268, 246]])
    monkeypatch.setattr(vision, "locate", lambda frame: current)
    assert vision.check_open(image, image, found).tolist() == [[228, 156], [500, 127]]
    current["center_px"] = [390, 148]
    with pytest.raises(ValueError, match="Tâm hộp dịch"):
        vision.check_open(image, image, found)
    current.update(center_px=[359, 148], raw=found["raw"])
    with pytest.raises(ValueError, match="Khe trái"):
        vision.check_open(image, image, found)
    current["status"] = "multiple"
    with pytest.raises(ValueError, match="Chưa thấy rõ"):
        vision.check_open(image, image, found)
