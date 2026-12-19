import time
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from test_server import server
from test_server.pick_samples import ROUTE_NAMES, SampleMap, SamplePickVision


def test_piecewise_interpolation_uses_only_surrounding_points():
    centers = [(30, 30), (130, 30), (30, 130), (130, 130)]
    points = [
        {
            "id": str(index), "center_px": [x, y], "pose": [x, y, 60, 75, 90, 110],
            "above_pose": [x, y, 45, 75, 90, 80],
        }
        for index, (x, y) in enumerate(centers)
    ]
    mapping = SampleMap(points, (160, 160))
    guessed = mapping.predict([56, 82])
    assert guessed["pose"] == [56, 82, 60, 75, 90, 110]
    assert guessed["above_pose"] == [56, 82, 45, 75, 90, 80]
    assert mapping.predict([130, 30])["pose"] == points[1]["pose"]
    with pytest.raises(ValueError, match="ngoài vùng"):
        mapping.predict([10, 10])
    assert not SampleMap([*points[:2], dict(points[2], center_px=[90, 30])], (160, 160)).triangles


def test_sample_saves_camera_anchor_two_photos_and_fresh_pose(monkeypatch, tmp_path):
    empty = np.full((360, 480, 3), (62, 95, 39), np.uint8)
    camera = server.DualCameraManager()
    camera.uids[0] = "test-camera"
    serial = server.SerialManager()
    serial.connected = True
    serial.belt_state = "STOPPED"
    serial.arm_capability = "unsupported"
    serial.read_pose = AsyncMock()
    serial.send = Mock()
    monkeypatch.setattr(server, "dual_cam", camera)
    monkeypatch.setattr(server, "serial_mgr", serial)
    monkeypatch.setattr(server, "PICK_SAMPLE_DB", tmp_path / "samples.sqlite3")
    monkeypatch.setattr(server, "PICK_SETUP_FILE", tmp_path / "pick_setup.json")
    monkeypatch.setattr(server, "BELT_BACKGROUND_FILE", tmp_path / "background.json")
    monkeypatch.setattr(server, "sample_drafts", {})
    client = TestClient(server._station)

    def publish(image):
        ok, encoded = cv2.imencode(".jpg", image)
        assert ok
        camera.latest_jpeg[0] = encoded.tobytes()
        camera.last_frame_ts[0] = time.time()
        return camera.latest_jpeg[0]

    def put_object(point):
        image = empty.copy()
        cv2.circle(image, point, 31, (165, 50, 135), cv2.FILLED)
        return image

    publish(empty)
    assert client.post("/api/pick/background", json={}).status_code == 200

    samples = []
    for index, location in enumerate(((130, 100), (345, 100), (130, 262))):
        picture = put_object(location)
        clean_photo = publish(picture)
        capture = client.post("/api/pick/samples/capture").json()
        key = capture["id"]
        assert capture["target"]["center_px"] == pytest.approx(location, abs=2)
        serial.read_pose.return_value = [72 + 30 * index, 83, 87, 88, 90, 74]
        assert client.post(f"/api/pick/samples/{key}/above").status_code == 200
        cv2.rectangle(picture, (location[0] - 15, 0), (location[0] + 15, location[1]), (90, 90, 90), cv2.FILLED)
        grip_photo = publish(picture)
        serial.read_pose.return_value = [72 + 30 * index, 93, 97, 88, 90, 110]
        saved = client.post(f"/api/pick/samples/{key}/save")
        assert saved.status_code == 200
        assert saved.json()["pose"] == serial.read_pose.return_value
        assert client.get(f"/api/pick/samples/{key}/image").content == clean_photo
        assert client.get(f"/api/pick/samples/{key}/image?at_grip=true").content == grip_photo
        samples.append(key)

    publish(put_object((201, 154)))
    preview = client.get("/api/pick/samples/preview").json()
    assert preview["predicted"]["pose"] == [102, 93, 97, 88, 90, 110]
    assert preview["predicted"]["above_pose"] == [102, 83, 87, 88, 90, 74]
    for route in ("/api/pick/start", "/api/pick/start?samples=true", "/api/pick/camera-trial"):
        assert client.post(route).status_code == 404
    serial.send.assert_not_called()

    serial.arm_capability = "ready"
    for name in ROUTE_NAMES:
        if name == "closed":
            route = [77, 77, 100, 78, 90, 110]
        else:
            route = [77, 77, 100 if name.endswith("down") else 85, 78, 90, 74]
        serial.read_pose.return_value = route
        assert client.post(f"/api/pick/samples/route/{name}").status_code == 200
    saved = client.get("/api/pick/samples").json()
    vision = SamplePickVision("test-camera", server.belt_background("test-camera"),
                              saved["points"], saved["routes"])
    sequence = vision.sequence(preview["target"], "BAC").split("|")
    assert len(sequence) == 10 and sequence[0] == "102,83,87,88,90,74"
    assert sequence[2] == "102,93,97,88,90,110"

    publish(put_object((365, 235)))
    assert client.get("/api/pick/samples/preview").status_code == 409
    assert client.delete(f"/api/pick/samples/{samples[0]}").status_code == 200
    assert client.get(f"/api/pick/samples/{samples[0]}/image").status_code == 404


def test_startup_puts_taught_camera_in_first_slot():
    cameras = [{"uid": uid} for uid in ("cam0", "cam1", "cam2")]

    def slots(*taught):
        return [c["uid"] for c in server.startup_cameras(cameras, [{"camera_uid": uid} for uid in taught])]

    assert slots() == ["cam0", "cam1"]
    assert slots("cam1") == ["cam1", "cam0"]
    assert slots("cam0", "cam2") == ["cam2", "cam0"]
    assert slots("missing") == ["cam0", "cam1"]
    assert server.startup_cameras([], []) == []
