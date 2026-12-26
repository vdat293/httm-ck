import json
import time

import cv2
import numpy as np
import pytest
import zxingcpp
from fastapi.testclient import TestClient

from test_server import detach as detach_mod
from test_server import server
from test_server.belt_detection import BeltVision
from test_server.detach import ParcelTracker, analyze_detach_frame


def _make_qr(text: str, scale: int = 3) -> np.ndarray:
    symbol = zxingcpp.create_barcode(text, zxingcpp.BarcodeFormat.QRCode)
    gray = np.asarray(zxingcpp.write_barcode_to_image(symbol, scale=scale))
    return cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)


def _paste_qr(img: np.ndarray, qr: np.ndarray, cx: int, cy: int) -> None:
    h, w = qr.shape[:2]
    x1, y1 = cx - w // 2, cy - h // 2
    img[y1 : y1 + h, x1 : x1 + w] = qr


def _jpeg(img: np.ndarray) -> bytes:
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return buf.tobytes()


def test_detach_binds_qr_codes_to_each_parcel_and_isolates_unmatched():
    bg = np.full((360, 640, 3), (72, 108, 48), np.uint8)
    quad = [[10, 40], [630, 40], [630, 320], [10, 320]]
    belt = BeltVision(bg, quad, allow_overhang=False)

    frame = bg.copy()
    cv2.rectangle(frame, (55, 85), (215, 255), (145, 78, 82), cv2.FILLED)
    cv2.rectangle(frame, (75, 100), (195, 220), (248, 248, 248), cv2.FILLED)
    payload_nam = json.dumps(
        {
            "id": "260108",
            "zone": "NAM",
            "sender": {"name": "Lý Quang Huy", "shop": "Nắng Studio"},
            "recipient": {"name": "Đinh Mai Vy", "province": "Cần Thơ"},
            "weight_g": 680,
        },
        ensure_ascii=False,
    )
    _paste_qr(frame, _make_qr(payload_nam, scale=2), 135, 160)

    cv2.rectangle(frame, (260, 90), (420, 260), (128, 132, 165), cv2.FILLED)
    cv2.rectangle(frame, (280, 105), (400, 225), (248, 248, 248), cv2.FILLED)
    _paste_qr(frame, _make_qr("BAC-042", scale=3), 340, 165)

    cv2.rectangle(frame, (465, 105), (585, 245), (170, 110, 65), cv2.FILLED)

    loose_qr = _make_qr("TRUNG-999", scale=1)
    h_l, w_l = loose_qr.shape[:2]
    frame[4 : 4 + h_l, 560 : 560 + w_l] = loose_qr

    res = analyze_detach_frame(frame, belt_vision=belt, detector="background", rescue_crop=True)
    assert res["status"] == "ready"
    assert res["summary"]["total"] == 3
    assert res["summary"]["bound"] == 2
    assert res["summary"]["zones"]["NAM"] == 1
    assert res["summary"]["zones"]["BAC"] == 1
    assert res["summary"]["zones"]["ERROR"] == 1

    p1, p2, p3 = res["objects"]
    assert p1["zone"] == "NAM" and p1["tracking_code"] == "260108"
    assert p1["shipment"]["recipient_name"] == "Đinh Mai Vy"
    assert p1["shipment"]["weight_g"] == 680
    assert len(p1["codes"]) == 1

    assert p2["zone"] == "BAC" and p2["tracking_code"] == "BAC-042"
    assert p2["zone_reason"] == "DECODED_QR"

    assert p3["zone"] == "ERROR" and p3["zone_reason"] == "UNREADABLE"
    assert p3["codes"] == []


def test_bounded_decode_locks_after_confirm_reads_and_keeps_live_qr_box(monkeypatch):
    bg = np.full((360, 480, 3), (72, 108, 48), np.uint8)
    quad = [[10, 30], [470, 30], [470, 330], [10, 330]]
    belt = BeltVision(bg, quad, allow_overhang=False)

    frame = bg.copy()
    cv2.rectangle(frame, (140, 90), (300, 250), (145, 78, 82), cv2.FILLED)
    cv2.rectangle(frame, (160, 105), (280, 225), (248, 248, 248), cv2.FILLED)
    _paste_qr(frame, _make_qr("NAM-777", scale=3), 220, 165)

    decode_calls = 0
    real_decode = detach_mod.decode_image_codes

    def counted_decode(img):
        nonlocal decode_calls
        decode_calls += 1
        return real_decode(img)

    monkeypatch.setattr(detach_mod, "decode_image_codes", counted_decode)
    monkeypatch.setattr(
        detach_mod,
        "_detect_live_code_boxes",
        lambda _img: [{"class": "qr_code", "bbox": [[175, 120], [265, 120], [265, 210], [175, 210]], "confidence": 0.96, "source": "live_obb"}],
    )

    tracker = ParcelTracker(confirm_reads=2, max_attempts=5)

    # Frame 1: read #1 (scanning, confirm 1/2)
    r1 = analyze_detach_frame(frame, belt_vision=belt, detector="background", tracker=tracker)
    assert decode_calls == 1
    assert r1["objects"][0]["binding_state"] == "scanning"
    assert r1["objects"][0]["confirm_count"] == 1
    assert r1["objects"][0]["decoded_this_frame"] is True

    # Frame 2: read #2 (confirms 2/2 -> LOCKS!)
    r2 = analyze_detach_frame(frame, belt_vision=belt, detector="background", tracker=tracker)
    assert decode_calls == 2
    assert r2["objects"][0]["binding_state"] == "locked"
    assert r2["objects"][0]["zone"] == "NAM" and r2["objects"][0]["tracking_code"] == "NAM-777"

    # Frame 3 & 4: LOCKED -> MUST NOT call decode_image_codes again, yet MUST keep live QR box!
    r3 = analyze_detach_frame(frame, belt_vision=belt, detector="background", tracker=tracker)
    r4 = analyze_detach_frame(frame, belt_vision=belt, detector="background", tracker=tracker)
    assert decode_calls == 2
    assert r3["objects"][0]["decoded_this_frame"] is False
    assert r3["summary"]["decoded_this_frame"] == 0
    assert r3["objects"][0]["zone"] == "NAM" and r3["objects"][0]["tracking_code"] == "NAM-777"
    assert len(r4["objects"][0]["live_code_boxes"]) == 1
    assert r4["objects"][0]["live_code_boxes"][0]["source"] == "live_obb"

    # Rescan unlocks ONLY this track
    assert tracker.rescan(1) is True
    r5 = analyze_detach_frame(frame, belt_vision=belt, detector="background", tracker=tracker)
    assert decode_calls == 3
    assert r5["objects"][0]["binding_state"] == "scanning"


def test_unreadable_parcel_stops_decoding_after_max_attempts(monkeypatch):
    bg = np.full((360, 480, 3), (72, 108, 48), np.uint8)
    quad = [[10, 30], [470, 30], [470, 330], [10, 330]]
    belt = BeltVision(bg, quad, allow_overhang=False)
    frame = bg.copy()
    cv2.rectangle(frame, (150, 95), (290, 245), (145, 78, 82), cv2.FILLED)

    calls = 0

    def empty_decode(_img):
        nonlocal calls
        calls += 1
        return []

    monkeypatch.setattr(detach_mod, "decode_image_codes", empty_decode)
    monkeypatch.setattr(detach_mod, "_detect_live_code_boxes", lambda _img: [])

    tracker = ParcelTracker(confirm_reads=2, max_attempts=3)
    for _ in range(6):
        res = analyze_detach_frame(frame, belt_vision=belt, detector="background", tracker=tracker)
    assert calls == 3
    assert res["objects"][0]["binding_state"] == "failed"
    assert res["objects"][0]["decoded_this_frame"] is False
    assert res["objects"][0]["zone"] == "ERROR"


def test_detach_and_detach_train_endpoints(monkeypatch, tmp_path):
    bg = np.full((360, 480, 3), (72, 108, 48), np.uint8)
    frame = bg.copy()
    cv2.rectangle(frame, (150, 90), (310, 250), (145, 78, 82), cv2.FILLED)
    cv2.rectangle(frame, (170, 105), (290, 225), (248, 248, 248), cv2.FILLED)
    _paste_qr(frame, _make_qr("NAM-777", scale=3), 230, 165)

    camera = server.DualCameraManager()
    camera.uids = ["0x1110004a545233", "0x1200001bcf0d1a"]
    now = time.time()
    camera.latest_jpeg = [_jpeg(bg), _jpeg(bg)]
    camera.last_frame_ts = [now, now]

    monkeypatch.setattr(server, "dual_cam", camera)
    monkeypatch.setattr(server, "BELT_BACKGROUND_FILE", tmp_path / "bg.json")
    monkeypatch.setattr(server, "PICK_SETUP_FILE", tmp_path / "setup.json")
    monkeypatch.setattr(server, "DETACH_CAPTURE_DIR", tmp_path / "real_captures")
    monkeypatch.setattr(server, "detach_trackers", [ParcelTracker(), ParcelTracker()])

    client = TestClient(server._station)

    # /detach & bounded API
    assert client.get("/detach").status_code == 200
    assert client.post("/api/pick/background", json={"slot": 0}).status_code == 200
    camera.latest_jpeg[0] = _jpeg(frame)
    camera.last_frame_ts[0] = time.time()

    r1 = client.get("/api/detach/live?slot=0&detector=background&confirm_reads=2").json()
    assert r1["objects"][0]["binding_state"] == "scanning" and r1["objects"][0]["confirm_count"] == 1
    duplicate = client.get("/api/detach/snapshot?slot=0&detector=background").json()
    assert duplicate["objects"][0]["binding_state"] == "scanning"
    assert duplicate["objects"][0]["confirm_count"] == 1
    camera.last_frame_ts[0] = time.time()
    r2 = client.get("/api/detach/snapshot?slot=0&detector=background&confirm_reads=2").json()
    assert r2["objects"][0]["binding_state"] == "locked" and r2["objects"][0]["zone"] == "NAM"
    assert client.post("/api/detach/rescan/1?slot=0").status_code == 200
    assert client.post("/api/detach/reset?slot=0").json() == {"ok": True, "reset": 0}

    # /detach-train capture studio endpoints (empty + object across Cam 1 and Cam 2)
    assert client.get("/detach-train").status_code == 200
    c_empty = client.post("/api/detach-train/capture", json={"slot": 0, "category": "empty"}).json()
    c_obj1 = client.post(
        "/api/detach-train/capture",
        json={"slot": 0, "category": "object", "subcategory": "rotated", "note": "tru tim"},
    ).json()
    c_empty2 = client.post("/api/detach-train/capture", json={"slot": 1, "category": "empty"}).json()
    assert c_empty["ok"] and c_obj1["ok"] and c_empty2["ok"]
    assert c_empty2["counts"]["total"] == 3
    assert c_empty2["counts"]["empty"] == 2 and c_empty2["counts"]["object"] == 1
    assert c_empty2["counts"]["by_camera"]["cam1"]["total"] == 2
    assert c_empty2["counts"]["by_camera"]["cam2"]["empty"] == 1

    listed = client.get("/api/detach-train/list?category=object").json()
    assert len(listed["items"]) == 1 and listed["items"][0]["subcategory"] == "rotated"
    item_id = listed["items"][0]["id"]
    img_res = client.get(f"/api/detach-train/image/{item_id}")
    assert img_res.status_code == 200 and img_res.headers["content-type"] == "image/jpeg"

    assert client.delete(f"/api/detach-train/item/{item_id}").json()["counts"]["total"] == 2
    assert client.delete("/api/detach-train/clear?category=empty").json()["removed"] == 2
    assert client.get("/api/detach-train/list").json()["counts"]["total"] == 0


def test_overlay_tracks_unreadable_qr_without_decoding_or_counting(monkeypatch):
    frame = np.full((480, 640, 3), 120, np.uint8)
    camera = server.DualCameraManager()
    camera.uids[0] = "test-camera"
    camera.latest_jpeg[0] = _jpeg(frame)
    camera.last_frame_ts[0] = time.time()
    monkeypatch.setattr(server, "dual_cam", camera)
    monkeypatch.setattr(server, "_run_detach_on_slot", lambda *a, **k: pytest.fail("must not decode"))
    parcel = dict(obb=[[50, 40], [220, 40], [220, 200], [50, 200]],
                  bbox=[50, 40, 220, 200], confidence=.43)
    monkeypatch.setattr(detach_mod, "_detect_parcels", lambda *a, **k: [parcel])
    qr = {"class": "qr_code", "bbox": [[80, 60], [150, 60], [150, 130], [80, 130]]}
    orphan = {"class": "qr_code", "bbox": [[400, 60], [470, 60], [470, 130], [400, 130]]}
    screw = {"class": "qr_code", "bbox": [[0, 0], [15, 0], [15, 15], [0, 15]]}
    monkeypatch.setattr(detach_mod, "_detect_live_code_boxes", lambda im: [qr, orphan, screw])
    client = TestClient(server._station)
    before = server.batch_scan.count
    data = client.get("/api/detach/live?slot=0&overlay_only=true").json()
    assert data["objects"][0]["candidate"] and data["objects"][0]["live_code_boxes"] == [qr]
    assert data["unmatched_live_boxes"] == [orphan]
    assert "tracking_code" not in data["objects"][0] and server.batch_scan.count == before
    assert client.get("/api/detach/live", params={"overlay_only": True, "after": data["frame_time"]}).json()["status"] == "unchanged"


def test_overlay_finds_qr_without_parcel_or_weights(monkeypatch):
    monkeypatch.setattr(detach_mod, "_detect_live_code_boxes", lambda im: [])
    monkeypatch.setattr(detach_mod, "_detect_parcels", lambda *a, **k: [])
    image = np.full((480, 640, 3), 255, np.uint8)
    _paste_qr(image, _make_qr("CAMERA-ONLY", scale=6), 320, 240)
    result = detach_mod.line_overlay(image)
    assert not result["objects"]
    assert result["unmatched_live_boxes"][0]["source"] == "finder"


def test_overlay_belt_candidate_disappears_when_empty(monkeypatch):
    monkeypatch.setattr(detach_mod, "_detect_live_code_boxes", lambda im: [])
    monkeypatch.setattr(detach_mod, "_detect_parcels", lambda *a, **k: [])
    image = np.full((480, 640, 3), (90, 135, 48), np.uint8)
    cv2.rectangle(image, (180, 100), (320, 245), (28, 30, 22), -1)
    result = detach_mod.line_overlay(image)
    assert result["objects"][0]["candidate"] and not result["objects"][0]["live_code_boxes"]
    image[:] = (90, 135, 48)
    result = detach_mod.line_overlay(image)
    assert not result["objects"] and not result["unmatched_live_boxes"]
