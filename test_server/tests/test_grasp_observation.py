import cv2
import numpy as np
import pytest

from test_server.grasp_observation import measure_open_grip


def scene(offset=0):
    im = np.full((480,640,3), (110,130,65), np.uint8)
    cv2.ellipse(im, (320+offset,240), (76,85), 0, 0, 360, (182,55,80), -1)
    for x in (197,443):
        cv2.circle(im, (x,200), 22, (72,72,72), -1)
        cv2.circle(im, (x,200), 10, (225,225,225), -1, cv2.LINE_AA)
    cv2.circle(im, (197,200), 7, (52,52,52), -1, cv2.LINE_AA)
    return im


@pytest.mark.parametrize("angle,scale", [(0,1), (30,.9), (-15,.85), (90,1), (175,1)])
def test_relative_error_in_jaw_frame(angle, scale):
    transform = cv2.getRotationMatrix2D((320,240), angle, scale)
    transform[:,2] += (30, -20)
    im = cv2.warpAffine(scene(-18), transform, (640,480))
    result = measure_open_grip(im)
    assert result["lateral_ratio"] == pytest.approx(-18/246, abs=.012)
    assert result["rim_ratio"] == pytest.approx(125/246, abs=.02)


def test_no_measurement_for_missing_pin_multiple_objects_or_clipped_body():
    missing = scene()
    missing[:,410:] = 0
    multiple = scene()
    cv2.circle(multiple, (90,90), 51, (182,55,80), -1)
    for im in (None, missing, multiple, scene(-290), np.zeros_like(missing)):
        with pytest.raises(ValueError):
            measure_open_grip(im)


def test_observation_route_uses_only_preclose_photos(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from test_server import server
    from test_server.pick_history import PickHistory
    from test_server.teach import TeachStore

    monkeypatch.setattr(server, "TEACH_DB", tmp_path / "history.db")
    monkeypatch.setattr(server.serial_mgr, "send", lambda *_: pytest.fail("unexpected motion"))
    store = TeachStore(server.TEACH_DB)
    PickHistory(store).initialize()
    photo = cv2.imencode(".jpg", scene(-18))[1].tobytes()
    with store.connection() as db:
        for key, stage in (("new", "preclose"), ("old", "grip"), ("missing", "preclose")):
            db.execute("INSERT INTO pick_attempts VALUES (?,?,?,0,0,0,'success',1,?)",
                       (key, "usb", "demo", '{"photo_stage":"' + stage + '"}'))
            db.execute("INSERT INTO pick_attempt_photos VALUES (?,?,0,?)",
                       (key, "before" if key == "missing" else "confirm", photo))
    client = TestClient(server._station)
    def observation(key):
        return client.get(f"/api/train-tay/history/{key}/alignment")
    assert observation("unknown").status_code == 404
    assert not observation("old").json()["measured"]
    assert not observation("missing").json()["measured"]
    result = observation("new").json()
    assert result["measured"] and result["lateral_px"] == pytest.approx(-18, abs=2)


def test_lower_rail_reflection_does_not_extend_cylinder():
    image = np.roll(scene(), 15, axis=0)
    before = measure_open_grip(image)
    reflection = cv2.cvtColor(np.uint8([[[109, 68, 165]]]), cv2.COLOR_HSV2BGR)[0, 0]
    image[341:370, 304:336] = reflection
    after = measure_open_grip(image)
    assert after["bottom_px"] == before["bottom_px"]
    assert after["rim_ratio"] == pytest.approx(before["rim_ratio"], abs=.01)


def test_linkage_screws_are_not_diagonal_jaw_pairs(monkeypatch):
    from test_server import grasp_observation as go
    a, b = np.array([217., 217.]), np.array([487., 197.])
    upper = [np.array([198., 87.]), np.array([484., 66.])]
    im = np.full((480,640,3), (110,130,65), np.uint8)
    cv2.ellipse(im, (366,267), (87,68), 0, 0, 360, (182,55,80), -1)
    monkeypatch.setattr(go, "_pins", lambda *_: ([a], [b, *upper]))
    assert measure_open_grip(im)["pins_px"] == [a.tolist(), b.tolist()]
    upper.pop(0)
    with pytest.raises(ValueError):
        measure_open_grip(im)


def test_stationary_label_and_rim_veto_lift_despite_moving_jaws():
    from test_server.grasp_observation import stationary_cylinder
    grip = scene()
    label = np.random.default_rng(22).integers(0, 2, (16, 16), dtype=np.uint8) * 255
    grip[170:234, 288:352] = cv2.resize(label, (64, 64), interpolation=cv2.INTER_NEAREST)[:, :, None]
    raised = np.roll(grip, 1, axis=0)
    raised[:, :240] = np.roll(grip[:, :240], -25, axis=0)
    raised[:, 400:] = np.roll(grip[:, 400:], -25, axis=0)
    assert stationary_cylinder(grip, raised)
    assert not stationary_cylinder(grip, np.roll(grip, -25, axis=0))
    assert not stationary_cylinder(grip, scene())
    assert not stationary_cylinder(scene(), scene())
    assert not stationary_cylinder(grip, None)


def test_upper_cap_requires_matching_label_and_visible_lower_rim(monkeypatch):
    from test_server import grasp_observation as go
    before = np.full((480, 640, 3), (110, 130, 65), np.uint8)
    purple = (182, 55, 80)
    cv2.rectangle(before, (245, 46), (395, 125), purple, -1)
    cv2.ellipse(before, (320, 125), (75, 55), 0, 0, 360, purple, -1)
    cv2.ellipse(before, (320, 46), (75, 46), 0, 0, 360, purple, -1)
    before[8:82, 306:386] = np.random.default_rng(5).integers(0, 2, (74,80,1), dtype=np.uint8)*255
    monkeypatch.setattr(go, "_pins", lambda *_: ([np.array([200., 95.])], [np.array([440., 95.])]))
    live = before.copy()
    assert measure_open_grip(live, before=before)["bottom_px"] == [320.5, 181]
    with pytest.raises(ValueError):
        measure_open_grip(live)
    altered = live.copy()
    altered[10:75, 306:386] = 255
    damaged = live.copy()
    damaged[140:176, 306:326] = 0
    for im in (altered, damaged, np.roll(live, 9, axis=1), np.roll(live, -8, axis=0)):
        with pytest.raises(ValueError):
            measure_open_grip(im, before=before)
