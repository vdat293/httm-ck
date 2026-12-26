import cv2
import numpy as np
import pytest

from test_server.detail_qr import detail_codes
from test_server.detach import ParcelTracker
from test_server.qr_restore import rectified_labels


def test_real_decoder_rectifies_skew_and_reads_inverted_print():
    zx = pytest.importorskip("zxingcpp")
    symbol = zx.create_barcode("BAC-07384", zx.BarcodeFormat.QRCode)
    cells = np.asarray(symbol.to_image(add_quiet_zones=False))
    source = np.float32([[0, 0], [120, 0], [120, 120], [0, 120]])
    dest = np.float32([[37, 32], [152, 47], [165, 149], [25, 164]])
    image = cv2.warpPerspective(cv2.resize(cells, (120, 120), interpolation=cv2.INTER_NEAREST),
                                cv2.getPerspectiveTransform(source, dest), (200, 200), borderValue=255)
    assert [s.text for s, _ in rectified_labels(image)] == ["BAC-07384"]
    jpeg = cv2.imencode(".jpg", 255 - image)[1].tobytes()
    assert {c.raw_payload for c in detail_codes(jpeg, (200, 200))} == {"BAC-07384"}
    blank = cv2.imencode(".jpg", np.full_like(image, 210))[1].tobytes()
    assert not detail_codes(blank, (200, 200))


@pytest.mark.parametrize("second, expected", [(None, "UNCONFIRMED"), ("BAC-002", "CONFLICT_CODES")])
def test_one_read_or_conflicting_ids_never_lock(second, expected):
    tracker = ParcelTracker(max_attempts=2)
    obj = dict(bbox=[0, 0, 100, 100], center_px=[50, 50])
    _, rec, _ = tracker.associate([obj], now=1)[0]

    def vote(payload, stamp):
        result = dict(code_bound=bool(payload), zone="BAC", zone_reason="DECODED_QR",
                      tracking_code=payload, codes=[dict(payload=payload)])
        tracker.commit_decode(rec, obj, result, now=stamp)

    vote("BAC-001", 1)
    vote("BAC-001", 1)
    assert rec.confirm_count == rec.decode_attempts == 1
    vote(second, 2)
    assert rec.binding_state == "failed" and rec.zone_reason == expected
    assert rec.zone == "ERROR" and not rec.codes and not rec.tracking_code


def test_single_pick_auto_rejects_cached_exposure(monkeypatch):
    from test_server import server
    import time

    cam = server.DualCameraManager()
    cam.uids[0] = "usb"
    cam.latest_jpeg[0] = cv2.imencode(".jpg", np.zeros((120, 120, 3), np.uint8))[1].tobytes()
    cam.last_frame_ts[0] = time.time()
    monkeypatch.setattr(server, "dual_cam", cam)
    monkeypatch.setattr(server, "_locate_on_image", lambda *a, **kw: dict(
        status="located", center_px=[60, 60], parcel=[]))
    monkeypatch.setattr(server, "read_zone", lambda *a: ("BAC", "BAC-001"))
    with pytest.raises(server.HTTPException) as exc:
        server._plan_single_pick_cycle(server.PickTestReq(zone="AUTO"))
    assert exc.value.status_code == 409 and "hai ảnh mới" in exc.value.detail


@pytest.mark.parametrize("zone", ["BAC", "TRUNG", "NAM"])
def test_compact_route_does_not_attach_demo_recipient(zone):
    zx = pytest.importorskip("zxingcpp")
    symbol = zx.create_barcode(f"260101:{zone}", zx.BarcodeFormat.QRCode, ec_level="H")
    cells = np.asarray(symbol.to_image(add_quiet_zones=True))
    image = cv2.resize(cells, (200, 200), interpolation=cv2.INTER_NEAREST)
    jpeg = cv2.imencode(".jpg", image)[1].tobytes()
    code, = detail_codes(jpeg, (200, 200))
    assert (code.tracking_code, code.zone) == ("260101", zone)
    assert code.shipment_details() == {}


def test_glare_recovery_keeps_location_and_requires_valid_qr():
    from test_server.qr_restore import glare_labels
    zx = pytest.importorskip("zxingcpp")
    symbol = zx.create_barcode("260101:BAC", zx.BarcodeFormat.QRCode, ec_level="H")
    cells = np.asarray(symbol.to_image(add_quiet_zones=False))
    gray = np.full((280, 320), 255, np.uint8)
    gray[61:187, 111:237] = cv2.resize(cells, (126, 126), interpolation=cv2.INTER_NEAREST)
    white = np.linspace(.89, .1, 320)
    faded = np.uint8(gray * (1-white) + 255 * white)
    found = list(glare_labels(faded))
    assert found and all(s.text == "260101:BAC" for s, _ in found)
    for _, quad in found:
        assert np.linalg.norm(quad.mean(0) - [174, 124]) < 4
    assert not list(glare_labels(np.full_like(gray, 255)))
