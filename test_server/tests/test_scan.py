"""Kiểm tra đường quét camera bằng khung JPEG, không cần phần cứng."""

import json
import time
from collections import Counter

import cv2
import numpy as np
import zxingcpp
from fastapi.testclient import TestClient

from backend.app.ai.decoder import parse_parcel_payload
from test_server import server


def publish_frame(camera, slot, image, *, timestamp):
    ok, jpeg = cv2.imencode(".jpg", image)
    assert ok
    camera.latest_jpeg[slot] = jpeg.tobytes()
    camera.last_frame_ts[slot] = timestamp


def test_scan_camera_returns_each_code_and_ignores_repeated_frames(monkeypatch):
    camera = server.DualCameraManager()
    monkeypatch.setattr(server, "dual_cam", camera)

    samples = [
        ('{"id":"PK-QR-01","zone":"BAC"}', zxingcpp.BarcodeFormat.QRCode, "QR", "BAC"),
        ("TRUNG-2026-88", zxingcpp.BarcodeFormat.Code128, "BARCODE", "TRUNG"),
    ]
    frame = np.full((480, 640), 255, dtype=np.uint8)
    for (payload, format_, _, _), (x, y) in zip(samples, ((30, 30), (30, 220))):
        code = zxingcpp.create_barcode(payload, format_)
        symbol = np.asarray(zxingcpp.write_barcode_to_image(code, scale=3))
        height, width = symbol.shape
        frame[y:y + height, x:x + width] = symbol
    now = time.time()
    publish_frame(camera, 0, frame, timestamp=now)
    client = TestClient(server._station)

    result = client.get("/api/cam/0/scan").json()
    assert result["status"] == "ready"
    assert result["frame_time"] == now
    assert result["frame_size"] == [640, 480]
    assert {
        (code["payload"], code["symbology"], code["type"], code["zone"])
        for code in result["codes"]
    } == {(payload, str(format_), method, zone) for payload, format_, method, zone in samples}
    qr = next(code for code in result["codes"] if code["type"] == "QR")
    barcode = next(code for code in result["codes"] if code["type"] == "BARCODE")
    assert qr["tracking_code"] == "PK-QR-01"
    assert qr["payload_format"] == "JSON"
    assert len(qr["bbox"]) == len(barcode["bbox"]) == 4
    assert all(30 <= x < 640 and 30 <= y < 220 for x, y in qr["bbox"])
    assert all(30 <= x < 640 and 220 <= y < 480 for x, y in barcode["bbox"])

    assert client.get("/api/cam/0/scan", params={"after": now}).json() == {"status": "unchanged"}
    assert client.get("/api/cam/1/scan").json() == {"status": "offline"}
    assert client.get("/api/cam/2/scan").status_code == 404

    publish_frame(camera, 1, np.full_like(frame, 255), timestamp=now)
    assert client.get("/api/cam/1/scan").json()["codes"] == []

    camera.last_frame_ts[0] = now - server.CAM_FRAME_TTL - 1
    assert client.get("/api/cam/0/scan").json() == {"status": "offline"}


def test_scan_keeps_each_qr_location_and_recovers_low_contrast_code(monkeypatch):
    camera = server.DualCameraManager()
    monkeypatch.setattr(server, "dual_cam", camera)
    frame = np.full((480, 640), 242, dtype=np.uint8)
    frame[80:385, 250:550] = 170
    samples = [
        ("BAC-001", "BAC", 30, 40, 4),
        ("BAC-001", "BAC", 38, 292, 4),
        ("TRUNG-002", "TRUNG", 465, 350, 4),
        ("NAM-003", "NAM", 375, 230, 3),
    ]
    for payload, _, x, y, scale in samples:
        code = zxingcpp.create_barcode(payload, zxingcpp.BarcodeFormat.QRCode)
        symbol = np.asarray(zxingcpp.write_barcode_to_image(code, scale=scale))
        if payload == "NAM-003":
            noise = np.random.default_rng(5).normal(0, 1, symbol.shape)
            symbol = np.rint(164 + symbol.astype(np.float32) * (6 / 255) + noise).astype(np.uint8)
        h, w = symbol.shape
        frame[y:y + h, x:x + w] = symbol
    publish_frame(camera, 0, frame, timestamp=time.time())
    response = TestClient(server._station).get("/api/cam/0/scan")

    assert response.status_code == 200
    codes = response.json()["codes"]
    assert Counter((code["payload"], code["zone"]) for code in codes) == Counter(
        (payload, zone) for payload, zone, *_ in samples
    )
    north_codes = [code for code in codes if code["payload"] == "BAC-001"]
    assert len(north_codes) == 2 and north_codes[0]["bbox"] != north_codes[1]["bbox"]
    for code in codes:
        assert code["type"] == "QR"
        assert len(code["bbox"]) == 4


def test_shipment_qr_and_barcode_share_details_and_use_recipient_province(monkeypatch):
    catalog = server.BASE_DIR.parent / "backend/app/ai/sample_shipments.json"
    known = json.loads(catalog.read_text(encoding="utf-8"))[0]
    qr_text = json.dumps(dict(known, zone="NAM"), ensure_ascii=False, separators=(",", ":"))
    frame = np.full((480, 640), 255, np.uint8)
    for text, fmt, y in ((qr_text, zxingcpp.BarcodeFormat.QRCode, 25),
                         (known["id"], zxingcpp.BarcodeFormat.Code128, 280)):
        barcode = zxingcpp.create_barcode(text, fmt)
        symbol = np.asarray(zxingcpp.write_barcode_to_image(barcode, scale=4))
        height, width = symbol.shape
        frame[y:y + height, 40:40 + width] = symbol

    camera = server.DualCameraManager()
    monkeypatch.setattr(server, "dual_cam", camera)
    publish_frame(camera, 0, frame, timestamp=time.time())
    response = TestClient(server._station).get("/api/cam/0/scan")
    assert response.status_code == 200
    codes = {record["type"]: record for record in response.json()["codes"]}
    assert set(codes) == {"QR", "BARCODE"}
    for record in codes.values():
        assert record["tracking_code"] == known["id"]
        assert record["zone"] == "BAC"
    assert codes["QR"]["shipment"] == codes["BARCODE"]["shipment"] == {
        "sender_name": known["sender"]["name"], "shop": known["sender"]["shop"],
        "recipient_name": known["recipient"]["name"], "address": known["recipient"]["address"],
        "province": "Hà Nội", "weight_g": known["weight_g"],
    }

    unknown = parse_parcel_payload('{"id":"BAC-007","zone":"BAC","recipient":{"province":"Chưa xác định"}}')
    assert unknown.zone == "ERROR"
    assert parse_parcel_payload("260999", "CODE128").shipment_details() == {}


def test_refresh_cameras_prioritizes_usb_and_continuity(monkeypatch):
    sample = [
        {"uid": "mac", "is_usb": False, "is_continuity": False},
        {"uid": "iphone", "is_usb": False, "is_continuity": True},
        {"uid": "usb", "is_usb": True, "is_continuity": False},
    ]
    monkeypatch.setattr(server.subprocess, "check_output", lambda *a, **k: json.dumps(sample).encode())
    response = TestClient(server._station).post("/api/cam/refresh")
    assert response.status_code == 200
    assert [c["uid"] for c in response.json()["available_cameras"]] == ["usb", "iphone", "mac"]


def test_camera_preset_validates_both_slots_before_switching(monkeypatch):
    camera = server.DualCameraManager()
    monkeypatch.setattr(server, "dual_cam", camera)
    monkeypatch.setattr(server, "WAIT_FOR_IPHONE", False)
    monkeypatch.setattr(server, "available_cameras", [
        {"uid": uid, "name": uid, "model": "DSHOW"} for uid in ("cam-a", "cam-b")
    ])
    started = []
    monkeypatch.setattr(camera, "start", lambda **kwargs: started.append(kwargs))
    client = TestClient(server._station)
    for invalid in [["cam-a", "cam-a"], ["cam-a", "missing"]]:
        assert client.post("/api/cam/mode", json={"uids": invalid, "parallel": False}).status_code == 409
    assert not started
    assert client.post("/api/cam/mode", json={"uids": ["cam-b", "cam-a"], "parallel": False}).is_success
    assert started == [dict(uid0="cam-b", uid1="cam-a", parallel=False)]
    assert client.post("/api/cam/mode", json={"parallel": True}).is_success
    assert started[-1] == {"parallel": True}


def test_iphone_side_view_waits_for_one_phone_and_idle_robot(monkeypatch):
    monkeypatch.setattr(server, "WAIT_FOR_IPHONE", True)
    camera = server.DualCameraManager()
    camera.uids = ["usb", ""]
    monkeypatch.setattr(server, "dual_cam", camera)
    started = []
    monkeypatch.setattr(camera, "start", lambda **kwargs: started.append(kwargs))
    webcam = {"uid": "usb", "is_usb": True}
    mac = {"uid": "mac"}
    phone = {"uid": "iphone", "is_continuity": True, "name": "iPhone", "model": "iOS"}
    assert server.startup_cameras([mac, phone, webcam], []) == [webcam]
    assert server.startup_cameras([mac, phone], []) == []
    monkeypatch.setattr(server.serial_mgr, "belt_state", "RUNNING")
    monkeypatch.setattr(server.serial_mgr, "belt_rpm", 0)
    server.attach_side_camera([phone])
    monkeypatch.setattr(server.serial_mgr, "belt_state", "STOPPED")
    server.attach_side_camera([mac, webcam])
    server.attach_side_camera([dict(phone, connected=False)])
    server.attach_side_camera([phone, dict(phone, uid="other")])
    monkeypatch.setattr(server.serial_mgr, "arm_busy", True)
    server.attach_side_camera([phone])
    assert not started
    monkeypatch.setattr(server.serial_mgr, "arm_busy", False)
    server.attach_side_camera([mac, phone, webcam])
    assert started == [{"uid1": "iphone"}]
    assert TestClient(server._station).post("/api/cam/1/select", json={"uid": ""}).status_code == 200
    server.attach_side_camera([phone])
    assert started == [{"uid1": "iphone"}, {"uid1": ""}]
