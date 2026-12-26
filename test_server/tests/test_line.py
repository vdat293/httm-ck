import asyncio
import time
from unittest.mock import Mock

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from test_server import batch_scan, server
from test_server.batch_scan import BatchScan


def test_main_console_and_incomplete_motion_do_not_move(monkeypatch, tmp_path, station_web):
    uart = server.SerialManager()
    uart.connected = True
    uart.protocol = 2
    uart.belt_state = "STOPPED"
    uart.last_uart_report = time.time()
    uart.send = Mock()
    monkeypatch.setattr(server, "serial_mgr", uart)
    monkeypatch.setattr(server, "pick_snapshot", lambda slot: ("camera", b"", np.zeros((480,640,3))))
    monkeypatch.setattr(server, "PICK_SAMPLE_DB", tmp_path/"test.sqlite3")
    monkeypatch.setattr(server, "PICK_SETUP_FILE", tmp_path/"empty.json")
    monkeypatch.setattr(server, "BELT_BACKGROUND_FILE", tmp_path/"background.json")
    client = TestClient(server._station)
    main = client.get("/").text
    assert 'id="toggle"' in main and 'id="armHome"' not in main
    assert 'id="armHome"' in client.get("/console").text
    assert 'type="module"' in main
    assert not client.get("/api/line/readiness").json()["ready"]
    assert client.post("/api/line/start?mode=pick").status_code == 409
    assert client.post("/api/line/start?mode=bad").status_code == 422
    uart.send.assert_not_called()


def test_scan_continues_across_parcels_and_stops_on_camera_change(monkeypatch):
    log = []
    camera = ["a"]
    jpeg = cv2.imencode(".jpg", np.zeros((80, 100, 3), np.uint8))[1].tobytes()
    scan = BatchScan(lambda slot:(camera[0],jpeg,time.time()),log.append)
    codes = iter(["A","A","B","B"])

    def analyze(*args, **kwargs):
        code = next(codes, "B")
        return dict(frame_size=[100,80],objects=[dict(track_id=1,tracking_code=code,
                    binding_state="locked", zone="NAM", shipment={"recipient_name": "Nguyễn An"})])

    monkeypatch.setattr(batch_scan, "analyze_detach_frame", analyze)

    async def exercise():
        scan.start(0)
        with pytest.raises(ValueError):
            scan.start(0)
        for _ in range(40):
            if scan.count == 2:
                break
            await asyncio.sleep(.03)
        assert scan.count == 2 and scan.active
        assert scan.latest == {"tracking_code": "B", "zone": "NAM", "shipment": {"recipient_name": "Nguyễn An"}}
        camera[0] = "b"
        await asyncio.wait_for(scan.task, 1)
        assert not scan.active and not scan.objects and scan.latest is None
        assert len([entry for entry in log if entry.startswith("#")]) == 2

    asyncio.run(exercise())


def test_emergency_always_interrupts_scan_and_sends_stop(monkeypatch):
    scan = BatchScan(lambda slot:("a", b"frame", time.time()), lambda msg: None)
    uart = server.SerialManager()
    uart.send = Mock(return_value=True)
    monkeypatch.setattr(server,"serial_mgr",uart)
    monkeypatch.setattr(server,"batch_scan",scan)

    async def exercise():
        scan.start(0)
        assert (await server.system_estop())["ok"]
        assert not scan.active
        uart.send.assert_called_once_with("STOP")
    asyncio.run(exercise())


def _trial_line():
    from test_server.taught_line import TaughtLine
    points = []
    for key, center, grip, lifted in zip(
        ("first", "second"), ([311, 148], [304, 232]),
        ([77, 1, 6, 136, 90, 96], [77, 2, 0, 120, 90, 96]),
        ([77, 5, 11, 133, 90, 96], [77, 6, 6, 120, 90, 96]),
    ):
        points.append(dict(id=key, center_px=center, pose=grip, outputs="111111",
                           trial=dict(open_angle=63, lift_pose=lifted)))
    return TaughtLine("usb", {"camera":"usb"}, points)


def test_interpolated_lift_has_limits_and_returns_to_home():
    vision = _trial_line()
    target = dict(center_px=[307.5, 190], fraction=.5)
    sequence = vision.sequence(target, "NAM")
    steps = [list(map(int, step.split(","))) for step in sequence.split("|")]
    assert len(steps) == 13 and steps[-1] == vision.HOME
    assert steps[2][:5] == steps[3][:5]
    assert steps[8] == [5,21,0,150,90,90]
    assert steps[7][:5] == steps[8][:5] == steps[9][:5]
    assert [p[5] for p in steps[7:10]] == [96,90,63]
    assert steps[6][:5] == steps[10][:5] and steps[11] == vision.WAYPOINT
    assert steps[3][2:4] == [3,128] and steps[4][2:4] == [8,126]
    assert [p[-1] for p in steps[2:7]] == [63,96,96,96,96]
    with pytest.raises(ValueError):
        vision.sequence(target, "ERROR")
    with pytest.raises(ValueError):
        vision.sequence(dict(target, center_px=[358,190]), "NAM")


def test_main_auto_waits_for_esp_ir_ack_before_each_pick(monkeypatch):
    from test_server import pick_controller as pc
    vision = _trial_line()
    sent = []
    position = [358]
    jpeg = cv2.imencode(".jpg", np.zeros((480,640,3), np.uint8))[1].tobytes()
    uart = server.SerialManager()
    uart.connected, uart.protocol, uart.belt_state = True, 2, "STOPPED"
    uart.servo_pose_reported, uart.servo_angles = True, vision.HOME
    uart._parse_rx("SENSOR_LEVEL:gpio=19,level=HIGH,active=0,role=infeed,ir_sort=1")
    uart.last_uart_report = time.time()
    camera = server.DualCameraManager()
    camera.uids[0] = "usb"
    camera.latest_jpeg[0], camera.last_frame_ts[0] = jpeg, time.time()
    controller = pc.PickController(lambda cmd: sent.append(cmd) or True, lambda:True, lambda:"usb",
                                   lambda:(jpeg,time.time(),b"hd"))
    scan = BatchScan(lambda _: ("usb",jpeg,time.time()), lambda msg:None)
    monkeypatch.setattr(server,"serial_mgr",uart)
    monkeypatch.setattr(server,"pick_controller",controller)
    monkeypatch.setattr(server,"dual_cam",camera)
    monkeypatch.setattr(server,"batch_scan",scan)
    monkeypatch.setattr(server,"line_pick_config",lambda slot:vision)
    monkeypatch.setattr(pc,"SETTLE_SECONDS",.01)
    monkeypatch.setattr(batch_scan,"analyze_detach_frame",lambda *a,**k:dict(frame_size=[640,480],objects=[]))
    zones = iter([None] + [("NAM", "NAM-001")] * 4)
    def read(image,contour,detail):
        assert detail == b"hd" and controller.state == "locating"
        return next(zones)
    monkeypatch.setattr(pc,"read_zone",read)
    def locate(image):
        x = position[0]
        if x is None:
            return {"status":"empty"}
        return dict(status="located", center_px=[x,190], offset_x=x-307.5, fraction=.5, parcel=[])
    monkeypatch.setattr(vision,"locate",locate)

    async def exercise():
        await server.line_observe(0)
        assert scan.active and not sent
        await server.line_start(0)
        assert sent[:2] == ["BELT:SPEED:70", "SORT:IR:77,77,100,78,90,90"]
        controller.on_serial("SORT:READY")
        assert "70%" in controller.message and "70%" in vision.description
        for n in (1,2):
            position[0] = 308
            controller.on_serial("SENSOR:BLOCK")
            await asyncio.sleep(.08)
            assert controller.state == "waiting" and controller.worker is None
            assert "SORT:HOLD" not in sent
            controller.on_serial("SORT:HELD_IR")
            controller.on_serial("DETECT")
            await asyncio.wait_for(controller.worker,2)
            assert sent[-1].startswith("SORT:PICK:") and controller.target["zone"] == "NAM"
            assert 0 < controller.qr_ms < 1000
            controller.on_serial("SORT:HELD_IR")
            controller.on_serial("SENSOR:CLEAR")
            controller.on_serial("SORT:DONE")
            assert controller.completed == n and controller.state == "waiting"
            assert sum(s.startswith("SORT:PICK:") for s in sent) == n
        await server.line_stop()
        assert sent[-1] == "STOP" and scan.active and not controller.active
        scan.stop()
    asyncio.run(exercise())


def test_scanner_retries_failed_track_without_counting_it_twice(monkeypatch):
    jpeg = cv2.imencode(".jpg", np.zeros((80,100,3), np.uint8))[1].tobytes()
    scan = BatchScan(lambda _:("usb",jpeg,time.time()),lambda msg:None)
    rescanned = []
    monkeypatch.setattr(batch_scan.ParcelTracker, "rescan", lambda self, tid:rescanned.append(tid))
    def analyze(*args, **kwargs):
        obj = dict(track_id=9,binding_state="failed")
        if rescanned:
            obj.update(binding_state="locked",tracking_code="TEST-A",zone="NAM")
        return dict(frame_size=[100,80],objects=[obj])
    monkeypatch.setattr(batch_scan,"analyze_detach_frame",analyze)
    async def exercise():
        scan.start(0)
        await asyncio.sleep(.12)
        assert scan.count == 0 and "đọc lại" in scan.objects[0]["label"]
        await asyncio.sleep(.8)
        assert rescanned == [9] and scan.count == 1 and scan.objects[0]["label"] == "TEST-A · Miền Nam"
        scan.stop()
    asyncio.run(exercise())


def test_detail_code_maps_back_to_preview_without_guessing():
    import zxingcpp
    from test_server.detail_qr import detail_codes

    symbol = zxingcpp.create_barcode("NAM-098765", zxingcpp.BarcodeFormat.QRCode)
    label = np.asarray(zxingcpp.write_barcode_to_image(symbol, scale=6))
    height,width = label.shape
    image = np.full((1080,1440),255,np.uint8)
    image[360:360+height,675:675+width] = label
    jpeg = cv2.imencode(".jpg",image)[1].tobytes()
    code, = detail_codes(jpeg,(640,480),(260,120,455,320))
    assert code.tracking_code == "NAM-098765" and code.zone == "NAM"
    assert all(300 <= x <= 300+width/2.25 and 160 <= y <= 160+height/2.25 for x,y in code.bbox)
    assert not detail_codes(jpeg,(640,480),(0,0,180,180))


def test_ir_status_and_glare_are_independent_of_parcel_count():
    from test_server.belt_detection import belt_glare

    uart = server.SerialManager()
    uart._parse_rx("SENSOR_LEVEL:gpio=19,level=HIGH,active=0,role=infeed,ir_sort=1")
    assert uart.sensor_input["ir_sort"]
    uart._parse_rx("SORT:READY")
    assert uart.belt_state == "RUNNING"
    uart._parse_rx("SORT:HELD_IR")
    assert uart.belt_state == "STOPPED"

    image = np.full((200,160,3),(125,120,60),np.uint8)
    cv2.circle(image,(80,110),48,(255,255,255),-1)
    assert belt_glare(image, (0,0,160,200))
    cv2.rectangle(image,(22,120),(130,187),(190,94,84),-1)
    assert not belt_glare(image, (0,0,160,200))


def test_ir_occupied_at_finish_does_not_count_or_start_another_pick():
    from test_server.pick_controller import PickController
    async def exercise():
        sent = []
        controller = PickController(lambda cmd:sent.append(cmd) or True,lambda:True,lambda:"usb",
                                    lambda:(b"img",time.time()))
        controller.start(_trial_line())
        controller.on_serial("SORT:READY")
        controller.on_serial("SORT:HELD_IR")
        assert controller.state == "locating"
        worker = controller.worker
        controller.on_serial("ERROR:IR_NOT_CLEAR")
        await asyncio.gather(worker, return_exceptions=True)
        controller.on_serial("SORT:DONE")
        assert not controller.active and controller.completed == 0
        assert "IR" in controller.message and sent[-1] == "STOP"
        assert not any(cmd.startswith("SORT:PICK") for cmd in sent)
    asyncio.run(exercise())


def test_ir_blocked_outside_strip_reports_target_and_direction():
    vision = _trial_line()
    with pytest.raises(ValueError, match=r"308, 179.*trái.*52 px"):
        vision.check_position({"center_px":[360,183], "fraction":35/84})
    vision.check_position({"center_px":[309,183], "fraction":35/84})


def test_auto_mesh_interpolates_grip_lift_and_base_over_entire_rectangle():
    from test_server.taught_line import TaughtLine
    points = []
    for x, y in [(300,140), (420,140), (420,240), (300,240)]:
        base = 77 + (x-300)//10
        shoulder = 1 + (y-140)//10
        points.append(dict(id=f"{x}-{y}", center_px=[x,y], outputs="111111",
                           pose=[base,shoulder,6,136,90,96],
                           trial=dict(open_angle=63, lift_pose=[base,shoulder+4,11,133,90,96])))
    points.append(dict(id="preview", center_px=[380,159], pose=[10]*6, trial=None))
    vision = TaughtLine("usb", {"camera":"usb"}, points)
    for x in range(300,421,10):
        for y in range(140,241,10):
            steps = vision.steps({"center_px":[x,y]}, "NAM")
            assert len(steps) == 13
            assert steps[3][:2] == [77+(x-300)//10, 1+(y-140)//10]
            assert steps[4][:2] == [steps[3][0], steps[3][1]+4]
            assert len({step[0] for step in steps[:6]}) == 1
    assert vision.check_position({"center_px":[380,159]})["pose"][:2] == [85,3]
    assert vision.check_position({"center_px":[421,240]})["samples"] == ["420-240"]
    for xy in ([299,160], [429,240], [float("nan"),190]):
        with pytest.raises(ValueError):
            vision.sequence({"center_px":xy}, "NAM")
    points[0]["trial"]["lift_pose"][0] += 1
    with pytest.raises(ValueError):
        TaughtLine("usb", {"camera":"usb"}, points)


def test_taught_one_cycle_previews_and_executes_once_without_belt(monkeypatch):
    from unittest.mock import AsyncMock
    vision = _trial_line()
    uart = server.SerialManager()
    uart.connected, uart.belt_state, uart.arm_capability = True, "STOPPED", "ready"
    uart.read_pose = AsyncMock(return_value=vision.HOME)
    uart.send = Mock()
    monkeypatch.setattr(server, "serial_mgr", uart)
    monkeypatch.setattr(server, "pick_test_state", {})
    monkeypatch.setattr(server.dual_cam, "uids", ["usb",""])
    monkeypatch.setattr(server.dual_cam, "paired_frame", lambda slot:(b"frame",time.time(),None))
    monkeypatch.setattr(server, "decode_jpeg", lambda jpeg: None)
    monkeypatch.setattr(server, "TeachStore", lambda _: Mock())
    monkeypatch.setattr(server, "TaughtLine", Mock(return_value=vision, HOME=vision.HOME))
    monkeypatch.setattr(vision, "locate", lambda image:dict(status="located", center_px=[308,190], parcel=[]))
    monkeypatch.setattr(server, "read_zone", lambda *args:("NAM", "NAM-001"))
    move = AsyncMock()
    monkeypatch.setattr(server, "move_arm_smoothly", move)
    client = TestClient(server._station)
    def cycle(dry):
        return client.post("/api/pick/test-cycle",json=dict(mode="taught", dry_run=dry))
    assert len(cycle(True).json()["steps"]) == 13
    move.assert_not_awaited()
    assert cycle(False).is_success
    assert [c.args[0] for c in move.await_args_list] == [vision.HOME] + vision.steps({"center_px":[308,190]}, "NAM")
    uart.send.assert_not_called()


def test_measured_vertex_jitter_uses_verified_grip_and_lift_only():
    from test_server.taught_line import TaughtLine
    points = _trial_line().points + [
        dict(id=key, center_px=center, pose=[83,1,5,134,90,96], outputs="111111",
             trial=dict(open_angle=63, lift_pose=[83,5,10,132,90,96]))
        for key, center in (("third", [368,147]), ("fourth", [376,151]))
    ]
    points.append(dict(id="preview", center_px=[390,151], pose=[99]*6, trial=None))
    line = TaughtLine("usb", {"camera":"usb"}, points)
    assert len(line.mapping.triangles) == 2
    assert line.check_position({"center_px":[340,165]})["method"] == "delaunay"
    near = line.check_position({"center_px":[370.57,146.30]})
    assert near["method"] == "nearest_snap" and near["samples"] == ["third"]
    assert near["pose"] == [83,1,5,134,90,96] and near["above_pose"] == [83,5,10,132,90,96]
    assert line.check_position({"center_px":[384,151]})["samples"] == ["fourth"]
    for xy in ([384.1,151], [390,151], [340,137]):
        with pytest.raises(ValueError):
            line.sequence({"center_px":xy}, "NAM")


def _cylinder_map():
    from test_server.taught_line import TaughtLine
    samples = [
        (311,148,77,1,6,136,11,133),
        (304,232,77,2,0,120,6,120),
        (368,147,83,1,5,134,10,132),
        (376,151,83,1,5,134,10,132),
        (361,110,83,2,10,144,15,141),
        (369,131,83,1,8,139,13,136),
        (380,130,84,1,8,139,13,136),
    ]
    return TaughtLine("usb", {"camera":"usb"}, [
        dict(id=str(x),center_px=[x,y],pose=[base,shoulder,elbow,wrist,90,96],outputs="111111",
             trial=dict(open_angle=63,lift_pose=[base,shoulder+4,up,tilt,90,96]))
        for x,y,base,shoulder,elbow,wrist,up,tilt in samples
    ])


def test_affine_extension_uses_only_consistent_manual_calibration():
    line = _cylinder_map()
    target = {"center_px":[384,192]}
    result = line.check_position(target)
    assert result["method"] == "affine"
    assert result["pose"] == [84,1,2,126,90,96]
    assert result["above_pose"] == [84,5,7,125,90,96]
    assert line.fit.outlines()
    assert line.check_position({"center_px":[340,165]})["method"] == "delaunay"
    for xy in ([382,188],[380,159],[383.9,192.4],[385,193]):
        assert line.check_position({"center_px":xy})["method"] == "affine"
    with pytest.raises(ValueError):
        line.check_position({"center_px":[430,192]})
    # A successful estimate may join the mesh, but must not teach further extrapolation.
    point = dict(id="new",center_px=[384,192],pose=result["pose"],outputs="111111",
                 trial=dict(open_angle=63,lift_pose=result["above_pose"],source="auto"))
    expanded = type(line)("usb",line.ref,[*line.points,point])
    assert expanded.check_position(target)["samples"] == ["new"]
    assert expanded.fit.ids == line.fit.ids
    assert np.allclose(expanded.fit.coeff,line.fit.coeff)
    line.points[3]["pose"][3] += 10
    bad = type(line)("usb",line.ref,line.points)
    assert bad.fit is None
    with pytest.raises(ValueError):
        bad.sequence(target,"NAM")


def test_auto_picks_in_place_twice_without_adjustment_or_restart(monkeypatch):
    from test_server import pick_controller as pc
    vision = _cylinder_map()
    sent = []
    jpeg = cv2.imencode(".jpg", np.zeros((480,640,3),np.uint8))[1].tobytes()
    ctrl = pc.PickController(lambda cmd: sent.append(cmd) or True,lambda:True,
                             lambda:"usb",lambda:(jpeg,time.time()))
    monkeypatch.setattr(pc,"read_zone",lambda *a:("NAM", "NAM-001"))
    async def exercise():
        ctrl.start(vision)
        ctrl.on_serial("SORT:READY")
        for center in ([384,192],[380,159]):
            monkeypatch.setattr(vision,"locate",lambda image:dict(status="located",center_px=center,parcel=[]))
            ctrl.on_serial("SORT:HELD_IR")
            await asyncio.wait_for(ctrl.worker,2)
            assert ctrl.state=="picking"
            assert sent[-1]=="SORT:PICK:"+vision.sequence({"center_px":center},"NAM")
            ctrl.on_serial("SENSOR:CLEAR")
            ctrl.on_serial("SORT:DONE")
            assert ctrl.active and ctrl.state=="waiting"
        assert ctrl.completed == 2
        assert sum(cmd.startswith("SORT:IR:") for cmd in sent) == 1
        assert not any(cmd.startswith(("STOP","BELT:START","BELT:DIR","SORT:SHIFT")) for cmd in sent)
        ctrl.stop()
    asyncio.run(exercise())


def test_auto_realigns_after_vibration_and_averages_only_new_stable_frames(monkeypatch):
    from test_server import pick_controller as pc
    vision = _cylinder_map()
    jpeg = cv2.imencode(".jpg", np.zeros((480,640,3), np.uint8))[1].tobytes()
    sent = []
    ctrl = pc.PickController(lambda cmd: sent.append(cmd) or True,lambda:True,
                             lambda:"usb",lambda:(jpeg,time.time()))
    readings = iter([320, None, 363.2, 364.4])
    def locate(image):
        x = next(readings)
        if x is None:
            return dict(status="scene_changed",message="Rung")
        return dict(status="located",center_px=[x,150],parcel=[])
    monkeypatch.setattr(vision,"locate",locate)
    monkeypatch.setattr(pc,"read_zone",lambda *a:("NAM", "NAM-001"))
    async def exercise():
        ctrl.start(vision)
        ctrl.on_serial("SORT:READY")
        ctrl.on_serial("SORT:HELD_IR")
        await asyncio.wait_for(ctrl.worker,2)
        assert ctrl.state == "picking"
        assert np.allclose(ctrl.target["center_px"], [363.8,150])
        assert "STOP" not in sent and sum(c.startswith("SORT:PICK:") for c in sent)==1
        ctrl.stop()
    asyncio.run(exercise())


def test_remote_depth_is_not_transferred_to_untaught_base():
    line = _cylinder_map()
    for xy in ([377,229], [378,226], [373,241], [370,86]):
        with pytest.raises(ValueError):
            line.check_position({"center_px":xy})
    assert line.check_position({"center_px":[304,232]})["pose"][0] == 77


def test_top_edge_requires_visible_body_and_measured_location():
    line = _cylinder_map()
    for p in line.points:
        p["trial"]["photo_stage"] = "before"
    contour = np.int32([[[280,-3]],[[446,-5]],[[446,198]],[[280,198]]])
    image = np.zeros((480,640,3), np.uint8)
    found = {"center_px":[362,117]}
    assert not line.top_edge_supported(image, found, contour)
    image[65:214,285:438] = (180,70,90)
    assert line.top_edge_supported(image, found, contour)
    assert not line.top_edge_supported(image, found, contour - [0,30])
    assert not line.top_edge_supported(image, {"center_px":[300,115]}, contour)
    image[170:] = 0
    assert not line.top_edge_supported(image, found, contour)


def test_clipped_box_with_short_rim_needs_matching_manual_photo():
    line = _cylinder_map()
    point = next(p for p in line.points if p["center_px"] == [361,110])
    point["trial"].update(photo_stage="before", open_reference={"pose": [83,2,10,144,90,63]})
    found = {"center_px": [358,112]}
    contour = np.int32([[[255,-14]],[[442,-9]],[[442,190]],[[255,190]]])
    image = np.zeros((480,640,3), np.uint8)
    image[79:205,284:436] = (180,70,90)
    def accepted():
        return line.top_edge_supported(image, found, contour)
    assert not accepted()
    line.store = Mock()
    line.store.photo.return_value = None
    assert not accepted()
    line.store.photo.return_value = cv2.imencode(".jpg", image)[1].tobytes()
    assert accepted()
    line.store.photo.assert_called_with(point["id"])
    assert not line.top_edge_supported(image, found, contour - [0, 10])
    assert not line.top_edge_supported(image, {"center_px": [352,112]}, contour)
    point["trial"]["source"] = "auto"
    assert not accepted()
    del point["trial"]["source"]
    line.store.photo.return_value = cv2.imencode(".jpg", np.roll(image, 12, axis=0))[1].tobytes()
    assert not accepted()
    image[202:] = 0
    line.store.photo.return_value = cv2.imencode(".jpg", image)[1].tobytes()
    assert not accepted()


def test_edge_box_visible_without_false_qr_count():
    scan = BatchScan(lambda slot: None, lambda msg: None)
    scan.record({"frame_size":[640,480],"objects":[
        {"partial":True,"obb":[[280,0],[450,0],[450,165],[280,165]],"binding_state":"scanning"}
    ]}, time.time())
    assert scan.objects[0]["state"] == "partial" and scan.count == 0


def test_edge_teaching_and_detection_share_lower_rim_coordinates():
    from test_server.teach import normalize_cylinder, validate_cylinder
    image = np.zeros((480,640,3), np.uint8)
    image[52:185,295:441] = (180,70,90)
    obj = dict(center_px=[370,105], bbox=[289,23,451,187], confidence=.92,
               parcel_class="parcel_ok", obb=[[289,23],[451,23],[451,187],[289,187]])
    found = normalize_cylinder(dict(status="located", objects=[obj], **obj), image)
    assert found["center_px"] == [370,86] and not validate_cylinder(found, image)
    image[41:60,210:325] = (180,70,90)  # roller connects to the purple cap
    assert normalize_cylinder(dict(status="located", objects=[obj], **obj), image)["center_px"] == [370,86]
    assert not normalize_cylinder(dict(status="multiple", objects=[obj,obj]), image).get("rim_verified")
    line = _cylinder_map()
    for edge, xy in (("top",[370,86]),("bottom",[373,241])):
        p = line.points[2]
        new = dict(p, id=edge, center_px=xy, trial={**p["trial"], "edge":edge, "photo_stage":"before"})
        trained = type(line)("usb",line.ref,[*line.points,new])
        result = trained.check_position({"center_px":[xy[0]+2,xy[1]-3]})
        assert result["method"] == "edge_taught" and result["samples"] == [edge]
        assert result["pose"] == p["pose"] and result["above_pose"] == p["above_pose"]

def test_partial_target_message_mentioning_qr_is_not_a_decode_failure(monkeypatch):
    from test_server import pick_controller as pc
    vision = _cylinder_map()
    jpeg = cv2.imencode(".jpg", np.zeros((480,640,3), np.uint8))[1].tobytes()
    message = "Cần thấy đủ mã QR và dạy điểm gắp ở đây."
    monkeypatch.setattr(pc, "LOCATE_TIMEOUT_SECONDS", .45)
    monkeypatch.setattr(vision, "locate", lambda _: dict(status="partial", message=message))
    sent = []
    ctrl = pc.PickController(lambda cmd: sent.append(cmd) or True, lambda: True,
                             lambda: "usb", lambda: (jpeg, time.time()))
    async def exercise():
        ctrl.start(vision)
        ctrl.on_serial("SORT:READY")
        ctrl.on_serial("SORT:HELD_IR")
        await asyncio.wait_for(ctrl.worker, 2)
        assert ctrl.state == "fault" and ctrl.message == message
        assert not any(cmd.startswith("SORT:PICK:") for cmd in sent)
    asyncio.run(exercise())


def test_top_gap_interpolates_only_between_verified_manual_photos():
    from test_server.taught_line import TaughtLine

    def point(key, x, y, base, shoulder, elbow, wrist, edge):
        grip = [base, shoulder, elbow, wrist, 90, 96]
        lift = [base, shoulder+4, elbow+5, wrist-3, 90, 96]
        return dict(id=key, center_px=[x,y], pose=grip, outputs="111111",
                    trial=dict(open_angle=63, lift_pose=lift, photo_stage="before", edge=edge,
                               open_reference=dict(pose=grip[:5]+[63])))

    points = [point("left",360,88,82,5,13,147,"top"),
              point("right",381,92,84,3,13,149,"top"),
              point("inner",366,112,83,6,10,144,None)]
    line = TaughtLine("usb", {"camera":"usb"}, points)
    def photo(x, y):
        im = np.zeros((480,640,3), np.uint8)
        im[65:y+99,x-76:x+76] = (180,70,90)
        return im
    images = {p["id"]:cv2.imencode(".jpg",photo(*p["center_px"]))[1].tobytes() for p in points}
    line.store = Mock()
    line.store.photo.side_effect = images.get
    contour = np.int32([[[280,-4]],[[450,-6]],[[450,195]],[[280,195]]])
    for xy in ([370.5,90], [370,95]):
        found = dict(center_px=xy, rim_verified=True)
        assert line.edge_sample(xy) is None
        assert line.top_edge_supported(photo(370, int(xy[1])), found, contour)
        prediction = line.check_position(found)
        assert prediction["method"] == "delaunay"
        assert prediction["pose"][0] == prediction["above_pose"][0] == 83
        assert prediction["above_pose"][1] == prediction["pose"][1]+4
    assert not line._interpolated_top(photo(370,89), [370,89])
    assert not line._interpolated_top(photo(370,100), [370,95])
    assert not line._interpolated_top(photo(367,110), [367,110])
    assert not line.top_edge_supported(photo(370,95), found, contour-[0,22])
    points[1]["trial"]["source"] = "auto"
    assert not line._interpolated_top(photo(370,95), [370,95])
    del points[1]["trial"]["source"]
    line.reviews = [dict(rating="bad", at=1, reviewed_at=2, x=381, y=92,
                         pose=points[1]["pose"], above_pose=points[1]["trial"]["lift_pose"])]
    assert not line._interpolated_top(photo(370,95), [370,95])


def test_startup_wait_only_connects_the_pinned_controller_once(monkeypatch):
    uart = server.SerialManager()
    uart.port = "usb-controller"
    uart.send = Mock()
    uart.connect = Mock(side_effect=lambda port: setattr(uart, "connected", True))
    uart.initial_stop_pending = True
    monkeypatch.setattr(server, "serial_mgr", uart)
    monkeypatch.setattr(server, "detect_serial_ports", Mock(side_effect=[["other"], [uart.port]]))
    ticks = []
    async def tick(_):
        ticks.append(1)
        if len(ticks) == 2:
            uart.connected = False
        if len(ticks) == 3:
            raise asyncio.CancelledError
    monkeypatch.setattr(server.asyncio, "sleep", tick)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(server.poll_serial_status(uart.port))
    uart.connect.assert_called_once_with(uart.port)
    assert [c.args[0] for c in uart.send.call_args_list] == ["STOP", "BELT:STATUS"]


def test_auto_rejects_different_codes_even_for_same_zone(monkeypatch):
    from test_server import pick_controller as pc
    vision = _cylinder_map()
    sent = []
    jpeg = cv2.imencode(".jpg", np.zeros((480, 640, 3), np.uint8))[1].tobytes()
    ctrl = pc.PickController(lambda cmd: sent.append(cmd) or True, lambda: True,
                             lambda: "usb", lambda: (jpeg, time.time()))
    readings = iter([("BAC", "BAC-001"), ("BAC", "BAC-002")])
    monkeypatch.setattr(pc, "read_zone", lambda *args: next(readings))
    monkeypatch.setattr(vision, "locate", lambda image: dict(status="located", center_px=[384, 192], parcel=[]))

    async def exercise():
        ctrl.start(vision)
        ctrl.on_serial("SORT:READY")
        ctrl.on_serial("SORT:HELD_IR")
        await asyncio.wait_for(ctrl.worker, 2)
        assert ctrl.state == "fault" and "không trùng" in ctrl.message
        assert not any(cmd.startswith(("SORT:PICK", "SORT:GUIDE")) for cmd in sent)

    asyncio.run(exercise())


def test_ir_trial_stops_without_picking_or_rearming():
    from test_server import pick_controller as pc
    sent = []
    ctrl = pc.PickController(lambda cmd: sent.append(cmd) or True, lambda: True,
                             lambda: "usb", lambda: (None, time.time()))

    async def exercise():
        ctrl.start(_trial_line(), use_ir=True, ir_trial=True)
        ctrl.on_serial("SORT:READY")
        assert 0 < ctrl.deadline - time.monotonic() <= 10
        ctrl.on_serial("SORT:HELD_IR")
        ctrl.on_serial("DETECT")
        ctrl.on_serial("SORT:HELD_IR")
        assert ctrl.state == "holding" and not ctrl.active and ctrl.worker is None
        assert sent == ["BELT:SPEED:70", "SORT:IR:77,77,100,78,90,90", "STOP"]

    asyncio.run(exercise())
