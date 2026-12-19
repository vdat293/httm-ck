import asyncio
import base64
import time

import cv2
import numpy as np
import zxingcpp
from fastapi.testclient import TestClient

from test_server import pick_controller, server
from test_server.belt_detection import BeltVision, detect_green_belt_quad
from test_server.pick_controller import PickController
from test_server.picking import PickSetup, PickVision, pick_sequence


def jpeg(image):
    ok, encoded = cv2.imencode(".jpg", image)
    assert ok
    return encoded.tobytes()


def setup_and_frames():
    background = np.full((360, 480, 3), (67, 103, 32), np.uint8)
    frame = background.copy()
    cv2.rectangle(frame, (165, 150), (310, 253), (72, 88, 139), cv2.FILLED)
    cv2.ellipse(frame, (237, 151), (74, 56), 0, 0, 360, (245, 245, 245), cv2.FILLED)
    symbol = zxingcpp.create_barcode("BAC-012", zxingcpp.BarcodeFormat.QRCode)
    mark = np.asarray(zxingcpp.write_barcode_to_image(symbol, scale=3))
    h, w = mark.shape
    frame[112:112 + h, 199:199 + w] = mark[:, :, None]
    cv2.rectangle(frame, (375, 105), (425, 155), (236, 236, 236), cv2.FILLED)
    # An unrelated label on the far side of the conveyor must not choose the zone.
    unrelated = zxingcpp.create_barcode("NAM-991", zxingcpp.BarcodeFormat.QRCode)
    mark = np.asarray(zxingcpp.write_barcode_to_image(unrelated, scale=3))
    h, w = mark.shape
    frame[75:75 + h, 388:388 + w] = mark[:, :, None]

    poses = {"transit": [77, 77, 100, 78, 90, 40], "closed": [77, 77, 100, 78, 90, 80]}
    for i, location in enumerate(("pick_0", "pick_1", "pick_2", "pick_3", "BAC", "TRUNG", "NAM", "ERROR")):
        poses[location + "_above"] = [60 + 10 * i, 65, 100, 78, 90, 40]
        poses[location + "_down"] = [60 + 10 * i, 75, 110, 78, 90, 40]

    setup = PickSetup(camera_uid="belt-camera", frame_size=(480, 360),
                      background=base64.b64encode(jpeg(background)).decode(),
                      points=[(80, 66), (380, 66), (380, 294), (80, 294)],
                      width_mm=300, depth_mm=228, light_top=True, poses=poses)
    # Keep the unrelated label entirely beyond the calibrated region.
    frame[:, 375:388] = background[:, 375:388]
    return setup, background, frame


def test_pick_preview_locates_light_top_and_only_uses_code_on_object(monkeypatch, tmp_path):
    setup, background, frame = setup_and_frames()
    camera = server.DualCameraManager()
    camera.uids[0] = setup.camera_uid
    camera.latest_jpeg[0] = jpeg(frame)
    camera.last_frame_ts[0] = time.time()
    monkeypatch.setattr(server, "dual_cam", camera)
    monkeypatch.setattr(server, "PICK_SETUP_FILE", tmp_path / "pick_setup.json")
    client = TestClient(server._station)

    assert client.post("/api/pick/setup", json=setup.model_dump(mode="json")).json() == {
        "ok": True, "motion_problem": None,
    }
    assert client.get("/api/pick/setup").json()["points"] == setup.model_dump(mode="json")["points"]
    result = client.get("/api/pick/frame?locate=true").json()["target"]

    assert result["status"] == "located"
    assert np.allclose(result["center_px"], [237, 151], atol=3)
    assert np.allclose(result["xy_mm"], [157, 85], atol=3)
    assert result["zone"] == "BAC"
    vision = PickVision(setup)
    assert vision.locate(background)["status"] == "empty"
    multiple = frame.copy()
    cv2.circle(multiple, (119, 215), 23, (240, 240, 240), cv2.FILLED)
    assert vision.locate(multiple)["status"] == "multiple"
    clipped = background.copy()
    cv2.circle(clipped, (84, 215), 28, (240, 240, 240), cv2.FILLED)
    assert vision.locate(clipped)["status"] == "edge"
    camera.last_frame_ts[0] -= 3
    assert client.get("/api/pick/frame?locate=true").status_code == 409


def test_pick_vision_compensates_exposure_and_blocks_scene_changes():
    setup, _, _ = setup_and_frames()
    background = np.full((360, 480, 3), 75, np.uint8)
    vision = PickVision(setup.model_copy(update={
        "background": base64.b64encode(jpeg(background)).decode(), "light_top": False,
    }))
    brighter = background + 34
    assert vision.locate(brighter)["status"] == "empty"
    assert vision.locate(background + 80)["status"] == "scene_changed"
    cv2.rectangle(brighter, (170, 115), (280, 215), (180, 165, 150), cv2.FILLED)
    target = vision.locate(brighter)
    assert target["status"] == "located"
    assert np.allclose(target["center_px"], [225, 165], atol=2)
    assert np.allclose(target["bbox"], [170, 115, 281, 216], atol=2)


def test_background_capture_reuses_points_only_for_the_same_camera(monkeypatch, tmp_path):
    setup, background, _ = setup_and_frames()
    camera = server.DualCameraManager()
    camera.uids[0] = setup.camera_uid
    camera.latest_jpeg[0] = jpeg(background)
    camera.last_frame_ts[0] = time.time()
    monkeypatch.setattr(server, "dual_cam", camera)
    monkeypatch.setattr(server, "BELT_BACKGROUND_FILE", tmp_path / "belt_background.json")
    monkeypatch.setattr(server, "PICK_SETUP_FILE", tmp_path / "pick_setup.json")
    client = TestClient(server._station)

    response = client.post("/api/pick/background", json={
        "camera_uid": "old-camera", "frame_size": [1920, 1080],
        "points": [[500, 100], [1200, 100], [1200, 800], [500, 800]],
    })
    assert response.status_code == 200
    assert response.json()["points"] == [[0, 0], [479, 0], [479, 359], [0, 359]]

    assert client.post("/api/pick/setup", json=setup.model_dump(mode="json")).status_code == 200
    current = background.copy()
    cv2.circle(current, (40, 150), 25, (245, 245, 245), cv2.FILLED)
    camera.latest_jpeg[0] = jpeg(current)
    camera.last_frame_ts[0] = time.time()
    assert client.get("/api/pick/frame?locate=true").json()["target"]["status"] == "empty"
    target = client.get("/api/pick/frame?locate=true&calibrated=false").json()["target"]
    assert target["status"] == "located"
    assert np.allclose(target["center_px"], [40, 150], atol=2)
    assert "xy_mm" not in target


def test_taught_sequence_approaches_grips_lifts_and_returns_to_transit():
    setup, _, _ = setup_and_frames()
    sequence = pick_sequence(setup, [150, 114], "TRUNG")
    steps = [list(map(int, pose.split(","))) for pose in sequence.split("|")]
    assert len(steps) == 10
    assert steps[0] == [75, 65, 100, 78, 90, 40]
    assert steps[1][:5] == steps[2][:5] == [75, 75, 110, 78, 90]
    assert steps[2][5] == steps[3][5] == steps[4][5] == 80
    assert steps[5][:5] == setup.poses["TRUNG_above"][:5]
    assert steps[6][:5] == steps[7][:5] == setup.poses["TRUNG_down"][:5]
    assert steps[7][5] == 40
    assert steps[-1] == setup.poses["transit"]


def test_detect_only_picks_fresh_stable_frames_and_estop_cancels(monkeypatch):
    setup, _, frame = setup_and_frames()
    stale_timestamp = time.time() - 0.25
    monkeypatch.setattr(pick_controller, "SETTLE_SECONDS", 0.01)
    monkeypatch.setattr(pick_controller, "LOCATE_TIMEOUT_SECONDS", 0.85)

    async def exercise():
        commands = []
        encoded = jpeg(frame)
        frame_time = None

        def record_motion(cmd):
            # A one-second keepalive can arrive between the camera task and this assertion.
            if cmd != "SORT:PING":
                commands.append(cmd)
            return True

        controller = PickController(
            record_motion,
            lambda: True, lambda: setup.camera_uid,
            lambda: (encoded, time.time() if frame_time is None else frame_time),
        )

        async def confirm_camera_hold():
            await asyncio.wait_for(controller.watcher, timeout=1)
            assert commands[-1] == "SORT:HOLD"
            assert controller.state == "requesting_hold"
            controller.on_serial("SORT:HELD_CAMERA")
            controller.on_serial("DETECT")
            assert controller.state == "locating"

        controller.start(PickVision(setup))
        assert commands == ["SORT:ARM:77,77,100,78,90,40"]
        controller.on_serial("SORT:READY")
        controller.on_serial("SENSOR:BLOCK")
        assert controller.state == "waiting"
        assert len(commands) == 1
        await confirm_camera_hold()
        frame_time = time.time() - 0.15
        await asyncio.sleep(0.15)
        assert len(commands) == 2
        frame_time = time.time()
        await asyncio.sleep(0.18)
        assert len(commands) == 2  # Same JPEG timestamp never counts twice.
        frame_time = time.time()
        await asyncio.wait_for(controller.worker, timeout=1)
        assert commands[-1].startswith("SORT:PICK:")
        assert controller.target["zone"] == "BAC"
        controller.on_serial("DONE")  # Manual HOME/RUN acknowledgement.
        assert controller.state == "picking"
        controller.on_serial("SORT:DONE")
        assert controller.state == "waiting"
        assert controller.completed == 1

        frame_time = None
        await confirm_camera_hold()
        await asyncio.wait_for(controller.worker, timeout=1)
        assert commands[-1].startswith("SORT:PICK:")
        controller.on_serial("SORT:DONE")
        assert controller.completed == 2 and controller.state == "waiting"

        await confirm_camera_hold()
        worker = controller.worker
        controller.stop()
        await asyncio.gather(worker, return_exceptions=True)
        assert commands[-1] == "STOP"
        assert sum(command.startswith("SORT:PICK:") for command in commands) == 2

        controller.start(PickVision(setup))
        controller.on_serial("SORT:READY")
        await confirm_camera_hold()
        frame_time = stale_timestamp
        await asyncio.wait_for(controller.worker, timeout=1.5)
        assert controller.state == "fault"
        assert commands[-1] == "STOP"

        frame_time = None
        controller.start(PickVision(setup))
        controller.on_serial("SORT:READY")
        await confirm_camera_hold()
        encoded = jpeg(np.full_like(frame, 245))
        await asyncio.wait_for(controller.worker, timeout=1)
        assert controller.state == "fault"
        assert controller.message == pick_controller.VISION_ERRORS["scene_changed"]
        assert commands[-1] == "STOP"
        assert sum(command.startswith("SORT:PICK:") for command in commands) == 2

    asyncio.run(exercise())


def test_camera_trial_boxes_objects_of_different_colors_and_stops_with_legacy_firmware():
    empty = np.full((360, 480, 3), (148, 175, 197), np.uint8)
    cv2.rectangle(empty, (65, 75), (479, 285), (68, 99, 42), cv2.FILLED)
    frame = empty.copy()
    cv2.rectangle(frame, (165, 143), (285, 239), (119, 127, 149), cv2.FILLED)
    cv2.ellipse(frame, (225, 144), (60, 47), 0, 0, 360, (244, 244, 244), cv2.FILLED)
    vision = BeltVision(empty, [(65, 75), (479, 75), (479, 285), (65, 285)])
    target = vision.locate(frame)
    assert target["status"] == "located"
    assert abs(target["center_px"][0] - 225) < 5
    assert target["bbox"][3] >= 237
    assert vision.locate(empty)["status"] == "empty"
    partial = empty.copy()
    cv2.circle(partial, (468, 158), 55, (156, 52, 114), cv2.FILLED)
    assert vision.locate(partial)["status"] == "partial"
    assert "center_px" not in vision.locate(partial)

    for color in ((156, 52, 114), (24, 25, 24), (43, 152, 53)):
        colored = empty.copy()
        cv2.rectangle(colored, (165, 105), (285, 239), color, cv2.FILLED)
        assert np.allclose(vision.locate(colored)["bbox"], [165, 105, 286, 240], atol=2)

    async def exercise():
        commands = []
        current = jpeg(empty)
        controller = PickController(
            lambda cmd: commands.append(cmd) or True,
            lambda: True, lambda: "belt-camera", lambda: (current, time.time()),
        )
        controller.start_camera_trial(vision, vision.locate(empty))
        assert commands == ["BELT:START"]
        controller.on_serial("SENSOR:BLOCK")
        current = jpeg(partial)
        await asyncio.sleep(0.22)
        assert controller.state == "trial"
        assert commands == ["BELT:START"]
        current = jpeg(frame)
        await asyncio.wait_for(controller.watcher, timeout=1)
        assert commands == ["BELT:START", "BELT:STOP"]
        controller.on_serial("BELT_STATUS:rpm=0.0,duty=0,state=STOPPED")
        assert controller.state == "holding" and not controller.active

        controller.start_camera_trial(vision, target)
        assert commands[-1] == "BELT:STOP"
        assert commands.count("BELT:START") == 1
        controller.on_serial("BELT_STATUS:rpm=0.0,duty=0,state=STOPPED")

    asyncio.run(exercise())


def test_serial_status_distinguishes_unsupported_ir_and_real_gpio_reports():
    serial = server.SerialManager()
    serial.connected = True
    assert not serial.status()["uart_live"]
    serial._parse_rx("PONG")
    assert serial.status()["uart_live"]
    serial._parse_rx("ERROR:UNKNOWN_CMD:SENSOR:STATUS")
    assert serial.status()["sensor_input"]["status"] == "unsupported"
    serial._parse_rx("SENSOR_LEVEL:gpio=19,level=HIGH,active=0")
    assert not serial.status()["sensor_input"]["active"]
    serial._parse_rx("SENSOR_LEVEL:gpio=19,level=LOW,active=1")
    assert serial.status()["sensor_input"]["active"]
    assert serial.status()["sensor_input"]["gpio"] == "19"
    serial._parse_rx("BELT_STATUS:rpm=15.0,duty=60,state=RUNNING")
    serial._parse_rx("SENSOR:BLOCK")
    assert serial.status()["last_ir_event"]["blocked"]
    assert serial.status()["belt_state"] == "RUNNING"
    assert serial.status()["belt_rpm"] == 15.0
    serial._parse_rx("SORT:HELD_CAMERA")
    assert serial.status()["belt_state"] == "STOPPED"


def test_shadow_suppression_overhang_clutter_and_multi_object_selection():
    # Realistic desk (tan) + green conveyor belt + aluminum rail
    bg = np.full((360, 480, 3), (148, 175, 197), np.uint8)
    cv2.rectangle(bg, (0, 80), (479, 280), (125, 138, 92), cv2.FILLED)
    quad = detect_green_belt_quad(bg)
    assert quad is not None
    vision = BeltVision(bg, quad, allow_overhang=True)

    frame = bg.copy()
    # Add a moved black USB cable in the overhang zone ABOVE the belt rail -> must be ignored!
    cv2.rectangle(frame, (180, 62), (380, 74), (20, 20, 20), cv2.FILLED)
    # Two adjacent parcels with a dark green cast shadow bridging between them!
    cv2.rectangle(frame, (170, 150), (250, 230), (80, 88, 60), cv2.FILLED)  # cast shadow on green belt
    cv2.circle(frame, (140, 185), 40, (145, 78, 82), cv2.FILLED)  # purple cylinder
    cv2.circle(frame, (140, 170), 22, (248, 248, 245), cv2.FILLED)  # bright white lid
    cv2.circle(frame, (290, 185), 40, (128, 132, 165), cv2.FILLED)  # pink cylinder
    cv2.circle(frame, (290, 170), 22, (248, 248, 245), cv2.FILLED)  # bright white lid

    strict = vision.locate(frame, allow_multiple=False)
    assert strict["status"] == "multiple"
    assert len(strict["objects"]) == 2
    assert all(not obj["partial"] for obj in strict["objects"])
    assert np.allclose(strict["objects"][0]["center_px"], [140, 185], atol=6)
    assert np.allclose(strict["objects"][1]["center_px"], [290, 185], atol=6)
    assert np.allclose(strict["objects"][0]["top_center_px"], [140, 170], atol=4)

    multi = vision.locate(frame, allow_multiple=True)
    assert multi["status"] == "located"
    assert len(multi["objects"]) == 2
    assert "obb" in multi and len(multi["obb"]) == 4
    assert -90.0 <= multi["angle_deg"] < 90.0


def test_dual_usb_cameras_keep_independent_backgrounds_and_pick_test_cycle(monkeypatch, tmp_path):
    bg0 = np.full((360, 480, 3), (148, 175, 197), np.uint8)
    cv2.rectangle(bg0, (0, 70), (479, 290), (125, 138, 92), cv2.FILLED)
    bg1 = np.full((360, 480, 3), (110, 145, 170), np.uint8)
    cv2.rectangle(bg1, (0, 80), (430, 280), (65, 92, 52), cv2.FILLED)

    camera = server.DualCameraManager()
    camera.uids = ["usb-cam-0", "usb-cam-1"]
    now = time.time()
    camera.latest_jpeg = [jpeg(bg0), jpeg(bg1)]
    camera.last_frame_ts = [now, now]

    serial = server.SerialManager()
    serial.connected = True
    serial.belt_state = "STOPPED"
    serial.arm_capability = "ready"
    pose = [77, 77, 100, 78, 90, 90]
    sent_commands = []

    async def fake_read_pose(command=None, prefix=None, expected=None, timeout=4):
        sent_commands.append(command or "ARM:POSE")
        if expected is not None:
            pose[:] = list(expected)
        return pose.copy()

    monkeypatch.setattr(serial, "read_pose", fake_read_pose)
    monkeypatch.setattr(server, "dual_cam", camera)
    monkeypatch.setattr(server, "serial_mgr", serial)
    monkeypatch.setattr(server, "BELT_BACKGROUND_FILE", tmp_path / "belt_background.json")
    monkeypatch.setattr(server, "PICK_SETUP_FILE", tmp_path / "pick_setup.json")
    monkeypatch.setattr(server, "PICK_SAMPLE_DB", tmp_path / "pick_samples.sqlite3")
    monkeypatch.setattr(server, "sample_drafts", {})
    client = TestClient(server._station)

    # Capture independent backgrounds for BOTH USB cameras (slot 0 and slot 1)
    assert client.post("/api/pick/background", json={"slot": 0}).status_code == 200
    assert client.post("/api/pick/background", json={"slot": 1}).status_code == 200
    sum0 = client.get("/api/pick/setup?summary=true&slot=0").json()
    sum1 = client.get("/api/pick/setup?summary=true&slot=1").json()
    assert sum0["camera_uid"] == "usb-cam-0" and sum0["background_frame_size"] == [480, 360]
    assert sum1["camera_uid"] == "usb-cam-1" and sum1["background_frame_size"] == [480, 360]
    assert set(sum0["saved_background_uids"]) == {"usb-cam-0", "usb-cam-1"}

    # Place one parcel on Cam 0 and one on Cam 1; verify both locate independently
    frame0 = bg0.copy()
    cv2.circle(frame0, (240, 180), 36, (145, 78, 82), cv2.FILLED)
    frame1 = bg1.copy()
    cv2.circle(frame1, (200, 180), 34, (130, 130, 175), cv2.FILLED)
    camera.latest_jpeg = [jpeg(frame0), jpeg(frame1)]
    camera.last_frame_ts = [time.time(), time.time()]

    loc0 = client.get("/api/pick/frame?slot=0&locate=true&calibrated=false&detector=background").json()["target"]
    loc1 = client.get("/api/pick/frame?slot=1&locate=true&calibrated=false&detector=background").json()["target"]
    assert loc0["status"] == "located" and np.allclose(loc0["center_px"], [240, 180], atol=4)
    assert loc1["status"] == "located" and np.allclose(loc1["center_px"], [200, 180], atol=4)

    # Teach 1 sample point on Cam 0 + minimal routes (transit, closed, BAC_above, BAC_down)
    cap = client.post("/api/pick/samples/capture?slot=0").json()
    key = cap["id"]
    pose[:] = [90, 68, 95, 80, 90, 45]
    assert client.post(f"/api/pick/samples/{key}/above").status_code == 200
    pose[:] = [90, 92, 112, 84, 90, 45]
    assert client.post(f"/api/pick/samples/{key}/save").status_code == 200

    for name, rpose in [
        ("transit", [77, 77, 100, 78, 90, 45]),
        ("closed", [77, 77, 100, 78, 90, 110]),
        ("BAC_above", [45, 72, 95, 80, 90, 45]),
        ("BAC_down", [45, 90, 108, 82, 90, 45]),
    ]:
        pose[:] = rpose
        assert client.post(f"/api/pick/samples/route/{name}").status_code == 200

    # Dry-run 10-step pick-and-place test (must NOT send motion commands)
    sent_commands.clear()
    dry = client.post("/api/pick/test-cycle", json={
        "slot": 0, "mode": "samples", "zone": "BAC", "detector": "background", "dry_run": True,
    })
    assert dry.status_code == 200
    body = dry.json()
    assert body["dry_run"] is True and body["zone"] == "BAC" and len(body["steps"]) == 10
    assert sent_commands == []

    # Execute stationary 10-step pick-and-place cycle (must use segmented ARM:MOVE <= 14 deg + SERVO:5, belt stays STOPPED)
    pose[:] = [77, 77, 100, 78, 90, 45]
    live_res = client.post("/api/pick/test-cycle", json={
        "slot": 0, "mode": "samples", "zone": "BAC", "detector": "background", "dry_run": False,
    })
    assert live_res.status_code == 200
    assert pose == [77, 77, 100, 78, 90, 45]
    assert serial.belt_state == "STOPPED"
    assert any(c.startswith("ARM:MOVE:") for c in sent_commands)
    assert "SERVO:5:110" in sent_commands and "SERVO:5:45" in sent_commands
    assert all(not c.startswith("RUN:") for c in sent_commands)
