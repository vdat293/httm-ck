import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from test_server import server


@pytest.fixture
def rig(monkeypatch, tmp_path):
    uart = server.SerialManager()
    uart.connected = True
    uart.belt_state = "STOPPED"
    uart.arm_capability = "ready"
    uart.send = Mock(side_effect=lambda cmd: uart._parse_rx("ARM:DIAG:outputs=111101,home_set=1"))
    uart.read_pose = AsyncMock()
    jpeg = cv2.imencode(".jpg", np.zeros((240, 320, 3), np.uint8))[1].tobytes()
    cam = SimpleNamespace(uids=["a", "b"], latest_frame=lambda slot: (jpeg, time.time()))
    monkeypatch.setattr(server, "TEACH_DB", tmp_path / "map.sqlite3")
    monkeypatch.setattr(server, "ARM_SETUP_FILE", tmp_path / "arm.json")
    monkeypatch.setattr(server, "PICK_SETUP_FILE", tmp_path / "pick.json")
    monkeypatch.setattr(server, "serial_mgr", uart)
    monkeypatch.setattr(server, "dual_cam", cam)
    monkeypatch.setattr(server, "teach_frames", {})
    monkeypatch.setattr(server, "locate_parcel_smart", lambda *a, **kw: {"status": "empty"})
    monkeypatch.setattr(server.TaughtLine, "detect_aligned", staticmethod(lambda image: {"status": "empty"}))
    return TestClient(server._station), uart, jpeg


def test_teach_capture_and_interpolate_all_six_axes(rig, station_web):
    client, uart, jpeg = rig
    page = client.get("/teach")
    assert page.is_success and 'type="module"' in page.text
    for x, y, base in [(10, 10, 30), (210, 10, 50), (10, 210, 70)]:
        pose = [base + i for i in range(6)]
        uart.read_pose.return_value = pose
        shot = client.post("/api/teach/capture").json()
        assert shot["outputs"] == "111101" and shot["pose"] == pose
        key = shot["id"]
        uart.read_pose.return_value = [90] * 6
        assert client.post(f"/api/teach/{key}/save?x={x}&y={y}").is_success
        assert client.get(f"/api/teach/{key}/image").content == jpeg
        assert client.post(f"/api/teach/{key}/save?x=60&y=50").status_code == 409
    assert len(client.get("/api/teach/map").json()["triangles"]) == 1
    for query in ("slot=1", "group=other"):
        assert not client.get("/api/teach/map?" + query).json()["points"]
    preview = client.post("/api/teach/capture?with_pose=false").json()
    url = "/api/teach/" + preview["id"]
    result = client.get(url + "/predict?x=60&y=60").json()
    assert result["pose"] == [45, 46, 47, 48, 49, 50]
    assert result["uncertain"] == [4]
    assert client.get(url + "/predict?x=210&y=210").status_code == 409
    assert client.post(url + "/save?x=60&y=60").status_code == 409
    assert uart.read_pose.await_count == 6
    assert all(c.args == ("ARM:DIAG",) for c in uart.send.call_args_list)
    assert client.delete("/api/teach/" + key).is_success
    assert client.get(url + "/predict?x=60&y=60").status_code == 409


def test_reject_motion_and_bad_coordinates(rig):
    client, uart, _ = rig
    uart.belt_state = "RUNNING"
    assert client.post("/api/teach/capture").status_code == 409
    uart.read_pose.assert_not_awaited()
    uart.belt_state = "STOPPED"
    uart.read_pose.side_effect = [[90]*6, [91]*6]
    assert client.post("/api/teach/capture").status_code == 409
    assert not server.teach_frames
    uart.read_pose.side_effect = None
    uart.read_pose.return_value = [90]*6
    key = client.post("/api/teach/capture").json()["id"]
    for coords in ("x=320&y=50", "x=20&y=-1"):
        assert client.post(f"/api/teach/{key}/save?{coords}").status_code == 409
    assert client.post(f"/api/teach/{key}/save?x=20&y=50").is_success
    key = client.post("/api/teach/capture").json()["id"]
    assert client.post(f"/api/teach/{key}/save?x=22&y=52").status_code == 409


def test_trial_reference_corrects_shift_and_rejects_occlusion(rig, monkeypatch):
    from test_server.teach import Frame, TeachStore

    client, uart, _ = rig
    store = TeachStore(server.TEACH_DB)
    group = "Mặc định"
    ref = np.random.default_rng(21).integers(0, 255, (480, 640, 3), dtype=np.uint8)
    def encode(img):
        return cv2.imencode(".jpg", img)[1].tobytes()

    store.register_view(group, "a", encode(ref))
    for i, y in enumerate((148, 232)):
        f = Frame("a", (640, 480), group, time.time(), encode(ref),
                  [77, 1, 6, 136 - i*16, 90, 96], None, "111111", {"open_angle": 63})
        store.save(str(i), f, 310, y)
    image = ref.copy()
    image[90:290, 225:395] = (180, 70, 90)
    server.dual_cam.latest_frame = lambda slot: (encode(image), time.time())
    target = dict(status="located", objects=[{}], confidence=.94, parcel_class="parcel_ok",
                  center_px=[310, 149], obb=[[225,90], [395,90], [395,290], [225,290]])
    monkeypatch.setattr(server.TaughtLine, "detect_aligned", staticmethod(lambda image: target))
    check = client.get("/api/teach/check").json()
    assert check["view"]["state"] == "ok" and check["object"]["close"]
    assert client.get("/api/teach/check?slot=1").json()["view"]["state"] == "blocked"
    target["center_px"] = [310, 190]
    assert not client.get("/api/teach/check").json()["object"]["close"]
    key = client.post("/api/teach/capture?with_pose=false").json()["id"]
    path = f"/api/teach/{key}/predict?"
    assert client.get(path+"x=311&y=150").json()["method"] == "tested"
    estimate = client.get(path+"x=310&y=190").json()
    assert estimate["method"] == "segment" and estimate["pose"][3] == 128
    assert client.get(path+"x=320&y=190").status_code == 409
    assert client.get(path+"x=310&y=250").status_code == 409
    image = np.roll(ref, 7, axis=1)
    view = client.get("/api/teach/check").json()["view"]
    assert view["state"] == "ok" and view["method"] == "rails"
    assert view["drift"] == pytest.approx(7, abs=.5)
    assert client.get(path+"x=310&y=148").is_success
    image = np.roll(ref, 65, axis=1)
    assert client.get("/api/teach/check").json()["view"]["state"] == "blocked"
    assert client.get(path+"x=310&y=148").status_code == 409
    image = ref.copy()
    image[20:100,40:120] = 0
    assert client.get("/api/teach/check").json()["view"]["state"] == "blocked"
    uart.send.assert_not_called()


def with_tags(image, positions=((163, 35), (463, 35), (420, 422), (129, 422))):
    out = image.copy()
    dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
    for i, (x, y) in enumerate(positions):
        out[y-26:y+26, x-26:x+26] = 255
        tag = cv2.aruco.generateImageMarker(dictionary, i, 36)
        out[y-18:y+18, x-18:x+18] = tag[:, :, None]
    return out


def test_auto_bind_persist_correct_capture_and_fallback(rig, monkeypatch):
    import base64
    from test_server.teach import TeachStore
    from test_server.view_alignment import project

    client, uart, _ = rig
    ref = np.random.default_rng(95).integers(0, 255, (480, 640, 3), dtype=np.uint8)
    def jpg(im):
        return cv2.imencode(".jpg", im)[1].tobytes()

    store = TeachStore(server.TEACH_DB)
    store.register_view("Mặc định", "a", jpg(ref))
    tagged = with_tags(ref)
    image = np.roll(tagged, 6, axis=1)
    server.dual_cam.latest_frame = lambda slot: (jpg(image), time.time())
    assert client.get("/api/teach/check").json()["view"]["ids"] == [0, 1, 2, 3]
    assert client.post("/api/teach/register-markers").is_success
    saved = TeachStore(server.TEACH_DB).reference("Mặc định")["aruco"]
    assert saved
    image = tagged.copy()
    transform = np.float64([[1, -.018, 14], [.009, 1, -6], [.000035, -.00002, 1]])
    image = cv2.warpPerspective(image, transform, (640, 480))
    view = client.get("/api/teach/check").json()["view"]
    assert view["state"] == "ok" and view["method"] == "aruco", view
    pts = np.float64([[311, 148], [304, 232]])
    corrected = project(np.array(view["matrix"]), project(transform, pts))
    assert np.max(np.abs(corrected - pts)) < 1
    uart.read_pose.return_value = [77, 2, 0, 120, 90, 96]
    capture = client.post("/api/teach/capture").json()
    assert capture["view"]["method"] == "aruco"
    key = capture["id"]
    assert client.post(f"/api/teach/{key}/save?x=304&y=232").is_success
    assert store.photo(key) == base64.b64decode(capture["jpeg"])
    assert store.mapping("a", (640, 480), "Mặc định").points[0]["center_px"] == [304, 232]
    image = with_tags(ref, [(163,35), (463,35), (420,422)])
    fallback = client.get("/api/teach/check").json()["view"]
    assert fallback["state"] == "ok" and fallback["method"] == "rails" and fallback["registered"]
    image = with_tags(ref, [(163,35), (463,35), (420,422), (165,422)])
    assert client.get("/api/teach/check").json()["view"]["state"] == "blocked"
    assert client.post("/api/teach/capture?with_pose=false").status_code == 409
    assert client.post("/api/teach/register-markers").is_success
    assert store.reference("Mặc định")["aruco"] == saved
    assert all(c.args == ("ARM:DIAG",) for c in uart.send.call_args_list)


def test_marker_enrolment_needs_stationary_fresh_images(rig):
    from test_server.teach import TeachStore
    client, uart, _ = rig
    ref = np.random.default_rng(4).integers(0, 255, (480,640,3), dtype=np.uint8)
    store = TeachStore(server.TEACH_DB)
    store.register_view("Mặc định", "a", cv2.imencode(".jpg", ref)[1].tobytes())
    jpeg = cv2.imencode(".jpg", with_tags(ref))[1].tobytes()
    ts = time.time()
    server.dual_cam.latest_frame = lambda slot: (jpeg, ts)
    assert client.post("/api/teach/register-markers").status_code == 409
    uart.belt_state = "RUNNING"
    assert client.post("/api/teach/register-markers").status_code == 409
    assert not store.reference("Mặc định")["aruco"]
    uart.send.assert_not_called()


def test_reference_cannot_replace_existing_frame(rig):
    client, uart, _ = rig
    ref = np.random.default_rng(8).integers(0, 255, (480, 640, 3), dtype=np.uint8)
    jpeg = cv2.imencode(".jpg", ref)[1].tobytes()
    server.dual_cam.latest_frame = lambda slot: (jpeg, time.time())
    assert client.post("/api/teach/reference").is_success
    assert client.post("/api/teach/reference").status_code == 409
    assert client.get("/api/teach/check").json()["view"]["method"] == "rails"
    assert client.get("/teach/aruco.pdf").content.startswith(b"%PDF")
    uart.send.assert_not_called()


@pytest.mark.parametrize("edge,x,y", [(None,410,190), ("top",370,86), ("top",350,99), ("bottom",373,241)])
def test_record_auto_trial_from_unobstructed_center_and_two_reports(rig, monkeypatch, edge, x, y):
    from test_server.teach import Frame, TeachStore
    client, uart, _ = rig
    store = TeachStore(server.TEACH_DB)
    group = "Mặc định"
    ref = np.random.default_rng(21).integers(0, 255, (480, 640, 3), dtype=np.uint8)
    def encode():
        return cv2.imencode(".jpg", ref)[1].tobytes()
    store.register_view(group, "a", encode())
    for i, old_y in enumerate((140,240)):
        f = Frame("a", (640,480), group, time.time(), encode(), [77,1,6,136,90,96], None, "111111",
                  {"open_angle":63, "lift_pose":[77,5,11,133,90,96]})
        store.save(str(i), f, 300, old_y)
    left, top, right, bottom = x-85, max(0, y-100), x+85, y+100
    ref[top:bottom,left:right] = (180,70,90)
    server.dual_cam.latest_frame = lambda slot:(encode(),time.time())
    target = dict(status="located", objects=[{}], confidence=.94, parcel_class="parcel_ok",
                  center_px=[x,y], obb=[[left,top],[right,top],[right,bottom],[left,bottom]])
    monkeypatch.setattr(server.ParcelOBBLocator, "default", lambda: Mock(locate=Mock(return_value=target)))
    uart.send.side_effect = lambda cmd: uart._parse_rx("ARM:DIAG:outputs=111111,home_set=1")
    start = "/api/teach/trial/start"
    if edge:
        other = "top" if edge == "bottom" else "bottom"
        assert client.post(start, params={"edge": other}).status_code == 409
    draft = client.post(start, params={"edge": edge} if edge else {}).json()
    assert draft["center_px"] == [x,y] and draft["edge"] == edge
    path = "/api/teach/trial/" + draft["id"]
    uart.read_pose.return_value = [88,1,6,136,90,96]
    assert client.post(path+"/lift").status_code == 409
    if edge:
        assert client.post(path+"/open").status_code == 409
        uart.read_pose.return_value = [88,1,6,136,90,63]
        ref_open = dict(message="ok", bottom_px=[x,y+100], lateral_ratio=.01, rim_ratio=.45,
                        pins_px=[[x-120,y],[x+120,y]], span_px=240)
        monkeypatch.setattr(server, "measure_open_grip", lambda image, *, before: ref_open)
        assert client.post(path+"/open").is_success
        uart.read_pose.return_value = [89,1,6,136,90,96]
        assert client.post(path+"/grip").status_code == 409
        uart.read_pose.return_value = [88,1,6,136,90,96]
    assert client.post(path+"/grip").is_success
    assert client.post(path+"/lift").status_code == 409
    uart.read_pose.return_value = [88,5,11,133,90,96]
    with monkeypatch.context() as guard:
        guard.setattr(server, "stationary_cylinder", lambda grip, raised: True)
        assert client.post(path+"/lift").status_code == 409
        assert store.photo(draft["id"]) is None
    assert client.post(path+"/lift").is_success
    assert client.post(path+"/lift").status_code == 409
    mapping = client.get("/api/teach/map").json()
    assert len(mapping["auto"]["triangles"]) == 1
    if edge:
        assert len(mapping["points"]) == 3
        from test_server.visual_gate import approved_references
        assert mapping["points"][-1]["trial"]["edge"] == edge
        vision = server.TaughtLine("a", store.reference(group), mapping["points"], store=store)
        assert approved_references(vision, [x,y]) == [(0., ref_open)]
        assert vision.check_position({"center_px":[x,y]})["method"] == "edge_taught"
        assert mapping["edge_guides"][edge] == ({"top": [370,86], "bottom": [373,241]}[edge])
        assert mapping["edge_radii"] == {"top": 26, "bottom": 22}
        assert vision.edge_sample([x+9,y], edge) is None
        return
    shot = client.post("/api/teach/capture?with_pose=false").json()
    result = client.get("/api/teach/"+shot["id"]+"/predict?x=350&y=190").json()
    assert result["auto"] and result["pose"][0] == result["above_pose"][0] == 82


def test_fractional_camera_shift_rotates_back_to_teaching_frame(tmp_path):
    from test_server.teach import TeachStore
    from test_server.view_alignment import check_view, project

    store = TeachStore(tmp_path / "ref.db")
    texture = np.random.default_rng(41).integers(0,255,(480,640,3),dtype=np.uint8)
    image = cv2.GaussianBlur(texture, (7,7), 1.25)
    store.register_view("v", "cam", cv2.imencode(".jpg", image)[1].tobytes())
    ref = store.reference("v")
    centers = np.float64([[304,232], [384,192], [365,112]])
    for dx,dy,angle,scale in [(3.4,-1.65,0,1),(-8.7,4.6,1.2,1.01)]:
        affine = cv2.getRotationMatrix2D((320,240),angle,scale)
        affine[:,2] += [dx,dy]
        shifted = cv2.warpAffine(image,affine,(640,480))
        view = check_view(ref,"cam",shifted)
        assert view["state"] == "ok",view
        raw = project(np.vstack([affine,[0,0,1]]),centers)
        restored = project(np.asarray(view["matrix"]),raw)
        assert np.linalg.norm(restored-centers,axis=1).max() < .25
    damaged = image.copy()
    damaged[360:420,480:540] = image[360:420,475:535]
    assert check_view(ref,"cam",damaged)["state"] == "blocked"


@pytest.mark.parametrize("x,y", [(370, 86), (373, 241)])
def test_first_edge_center_is_visible_without_enabling_motion(rig, monkeypatch, x, y):
    client, uart, _ = rig
    image = np.random.default_rng(21).integers(0, 255, (480, 640, 3), dtype=np.uint8)
    encode = lambda: cv2.imencode(".jpg", image)[1].tobytes()
    server.TeachStore(server.TEACH_DB).register_view("Mặc định", "a", encode())
    server.dual_cam.latest_frame = lambda slot: (encode(), time.time())
    assert "center_px" not in client.get("/api/teach/check").json()["object"]
    top = max(0, y-100)
    image[top:y+100, x-85:x+85] = (180,70,90)
    target = dict(status="located", objects=[{}], confidence=.94, parcel_class="parcel_ok",
                  center_px=[x,y], obb=[[x-85,top], [x+85,top], [x+85,y+100], [x-85,y+100]])
    monkeypatch.setattr(server.TaughtLine, "detect_aligned", staticmethod(lambda image: target))
    assert client.get("/api/teach/check").json()["object"] == {"center_px":[x,y], "untrained":True}
    assert client.get("/api/teach/map").json()["auto"] is None
    assert client.get(f"/api/train-tay/preview?x={x}&y={y}").status_code == 409
    uart.send.assert_not_called()
