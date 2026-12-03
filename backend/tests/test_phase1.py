"""Unit & integration tests cho Giai đoạn 1: Decoder (Chuỗi & JSON), ESP32 Mock UART, DB & API."""

import sys
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

# Đảm bảo import được package `app` từ thư mục backend
BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.ai.decoder import decode_image_bytes, parse_parcel_payload
from app.db.database import build_engine, get_db, init_db
from app.hardware.esp32_serial import ESP32SerialClient
from app.main import app


def test_parse_simple_string_formats():
    p_bac = parse_parcel_payload("BAC-001", code_type="BARCODE")
    assert p_bac.zone == "BAC"
    assert p_bac.payload_format == "STRING"
    assert p_bac.detect_method == "BARCODE"
    assert p_bac.tracking_code == "BAC-001"

    p_trung = parse_parcel_payload("DN-2026-042", code_type="CODE128")
    assert p_trung.zone == "TRUNG"
    assert p_trung.detect_method == "BARCODE"

    p_nam = parse_parcel_payload("HCM_999", code_type="QR")
    assert p_nam.zone == "NAM"
    assert p_nam.detect_method == "QR"

    p_err = parse_parcel_payload("UNKNOWN-123", code_type="QR")
    assert p_err.zone == "ERROR"


def test_parse_json_format():
    raw_json = '{"id": "PK-2026-0001", "zone": "Miền Nam", "weight_kg": 1.2}'
    parsed = parse_parcel_payload(raw_json, code_type="QRCODE")
    assert parsed.payload_format == "JSON"
    assert parsed.tracking_code == "PK-2026-0001"
    assert parsed.zone == "NAM"
    assert parsed.detect_method == "QR"
    assert parsed.metadata["weight_kg"] == 1.2

    raw_empty = ""
    parsed_empty = parse_parcel_payload(raw_empty)
    assert parsed_empty.zone == "ERROR"
    assert parsed_empty.detect_method == "UNREADABLE"


def test_esp32_mock_protocol():
    events: list[str] = []
    client = ESP32SerialClient(port="/dev/null", mock_mode=True)
    client.add_event_callback(events.append)

    assert client.connect() is True
    assert client.ping() == "PONG"
    assert "RUNNING" in client.set_belt("START", speed_pct=80, direction="FWD")
    assert client.state.belt_speed_pct == 80

    client.simulate_detect()
    assert client.state.sensor_blocked is True
    assert client.state.belt_state == "RUNNING"
    assert "SENSOR:BLOCK" in events
    assert "DETECT" not in events

    reply = client.run_sequence("77,77,100,78,90,40|40,85,105,82,90,115")
    assert reply == "DONE"
    assert client.state.sensor_blocked is True
    assert client.state.servo_angles == [40, 85, 105, 82, 90, 115]

    assert client.home() == "DONE"
    assert client.state.servo_angles == [77, 77, 100, 78, 90, 90]


def test_api_end_to_end_with_sqlite(tmp_path):
    test_db_url = f"sqlite:///{tmp_path / 'test_logistics.db'}"
    test_engine = build_engine(test_db_url)
    init_db(test_engine)
    TestSession = sessionmaker(autocommit=False, autoflush=False, bind=test_engine, future=True)

    def override_get_db():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            r_health = client.get("/api/health")
            assert r_health.status_code == 200
            assert r_health.json()["esp32"]["connected"] is True

            # 1. Giải mã chuỗi đơn giản -> BAC
            r1 = client.post(
                "/api/parcels/decode-text",
                json={"raw_text": "HN-2026-001", "code_type": "BARCODE", "dispatch_robot": True},
            )
            assert r1.status_code == 200
            d1 = r1.json()
            assert d1["parcel"]["zone"] == "BAC"
            assert d1["parcel"]["status"] == "SORTED"
            assert d1["robot_dispatched"] is True
            assert d1["robot_reply"] == "DONE"

            # 2. Giải mã JSON -> NAM
            r2 = client.post(
                "/api/parcels/decode-text",
                json={
                    "raw_text": '{"id":"PK-002","zone":"NAM","destination":"TP.HCM"}',
                    "code_type": "QR",
                    "dispatch_robot": True,
                },
            )
            assert r2.status_code == 200
            assert r2.json()["parcel"]["zone"] == "NAM"
            assert r2.json()["parcel"]["payload_format"] == "JSON"

            # 3. Mã không hợp lệ -> ERROR (MANUAL_REVIEW) -> Resolve thủ công
            r3 = client.post(
                "/api/parcels/decode-text",
                json={"raw_text": "INVALID-999", "code_type": "QR", "dispatch_robot": True},
            )
            assert r3.status_code == 200
            err_id = r3.json()["parcel"]["id"]
            assert r3.json()["parcel"]["zone"] == "ERROR"
            assert r3.json()["parcel"]["status"] == "MANUAL_REVIEW"

            r_res = client.patch(
                f"/api/parcels/{err_id}/resolve",
                json={"zone": "TRUNG", "tracking_code": "DN-999"},
            )
            assert r_res.status_code == 200
            assert r_res.json()["zone"] == "TRUNG"
            assert r_res.json()["status"] == "RESOLVED"

            # 4. Kiểm tra thống kê
            r_stats = client.get("/api/stats/summary")
            assert r_stats.status_code == 200
            stats = r_stats.json()
            assert stats["total"] == 3
            assert stats["by_zone"] == {"BAC": 1, "TRUNG": 1, "NAM": 1, "ERROR": 0}
            assert stats["pending_manual_review"] == 0
    finally:
        app.dependency_overrides.clear()


def test_real_qr_and_barcode_image_decoding():
    import cv2
    import numpy as np
    import zxingcpp

    # 1. Tạo ảnh QR chứa JSON thật và giải mã
    qr_bc = zxingcpp.create_barcode('{"id":"PK-QR-01","zone":"BAC"}', zxingcpp.BarcodeFormat.QRCode)
    qr_mat = zxingcpp.write_barcode_to_image(qr_bc, scale=6)
    qr_bgr = cv2.cvtColor(np.array(qr_mat, dtype=np.uint8), cv2.COLOR_GRAY2BGR)
    ok, qr_png = cv2.imencode(".png", qr_bgr)
    assert ok
    decoded_qr, _ = decode_image_bytes(qr_png.tobytes())
    assert decoded_qr.zone == "BAC"
    assert decoded_qr.payload_format == "JSON"
    assert decoded_qr.tracking_code == "PK-QR-01"
    assert decoded_qr.detect_method == "QR"

    # 2. Tạo ảnh Barcode Code128 chứa chuỗi đơn giản thật và giải mã
    bc_obj = zxingcpp.create_barcode("TRUNG-2026-88", zxingcpp.BarcodeFormat.Code128)
    bc_mat = zxingcpp.write_barcode_to_image(bc_obj, scale=3)
    bc_bgr = cv2.cvtColor(np.array(bc_mat, dtype=np.uint8), cv2.COLOR_GRAY2BGR)
    ok, bc_png = cv2.imencode(".png", bc_bgr)
    assert ok
    decoded_bc, _ = decode_image_bytes(bc_png.tobytes())
    assert decoded_bc.zone == "TRUNG"
    assert decoded_bc.payload_format == "STRING"
    assert decoded_bc.tracking_code == "TRUNG-2026-88"
    assert decoded_bc.detect_method == "BARCODE"
