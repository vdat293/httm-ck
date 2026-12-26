import time

import cv2
import numpy as np
import pytest

from test_server import server
from test_server.teach import Frame, TeachStore
from test_server.taught_line import TaughtLine
from test_server.view_alignment import check_view, project

OLD = "0x1200004a545233"
NEW = "0x11110004a545233"
GROUP = "Mặc định"


@pytest.fixture
def conveyor(tmp_path):
    store = TeachStore(tmp_path / "teach.db")
    image = np.random.default_rng(13).integers(0, 255, (480, 640, 3), dtype=np.uint8)
    image = cv2.GaussianBlur(image, (5, 5), 1)
    image[75:355, 60:] = (78, 115, 52)
    jpeg = cv2.imencode(".jpg", image)[1].tobytes()
    store.register_view(GROUP, OLD, jpeg)
    for i, uid in enumerate((OLD, NEW)):
        frame = Frame(uid, (640, 480), GROUP, time.time(), jpeg, [77,1,6,136-i*16,90,96],
                      None, "111111", {"open_angle":63, "lift_pose":[77,5,11,133-i*16,90,96]})
        store.save(str(i), frame, 310, 148+84*i)
    image[20:75, 560:620] = 220  # loose cable no longer in the same place
    image[115:290, 230:400] = (173, 60, 94)
    return store, image


def test_moved_usb_and_belt_recover_original_coordinates(conveyor):
    store, image = conveyor
    ref = store.reference(GROUP)
    moved = cv2.warpAffine(image, np.float32([[1,0,45],[0,1,-20]]), (640,480))
    view = check_view(ref, NEW, moved)
    assert view["state"] == "ok" and view["method"] == "deck"
    assert np.allclose(project(np.array(view["matrix"]), [[355,170]]), [[310,190]], atol=.25)
    points = store.mapping(NEW, (640,480), GROUP).points
    assert len(points) == 2 and all(p["camera_uid"] == OLD for p in points)
    vision = TaughtLine(NEW, ref, points, store=store)
    assert vision.setup.camera_uid == NEW
    assert vision.check_position({"center_px":[310,190]})["method"] == "segment"
    with pytest.raises(ValueError):
        vision.check_position({"center_px":[500,190]})


def test_reject_wrong_edges_occlusion_and_different_model(conveyor):
    store, image = conveyor
    ref = store.reference(GROUP)
    assert check_view(ref, "0x11110004a545234", image)["state"] == "blocked"
    for part in (np.s_[75:120,430:580], np.s_[360:415,210:270], np.s_[:,:]):
        bad = image.copy()
        bad[part] = 0
        assert check_view(ref, NEW, bad)["state"] == "blocked"


def test_reconnect_only_unambiguous_usb():
    first = {"uid":NEW, "is_usb":True}
    second = {"uid":"0x11200004a545233", "is_usb":True}
    assert server.replacement_camera(OLD, [first], "") == first
    assert server.replacement_camera(OLD, [first, second], "") is None
    assert server.replacement_camera(OLD, [first], NEW) is None
    assert server.replacement_camera(NEW, [first, second], "") == first


def test_glare_near_rail_does_not_hide_a_second_parcel():
    from test_server.belt_detection import belt_glare

    image = np.full((200,200,3), (125,120,60), np.uint8)
    cv2.circle(image, (100,100), 62, (255,255,255), -1)
    image[:18] = (180,70,90)
    box = (0,0,200,200)
    assert not belt_glare(image, box)
    assert belt_glare(image, box, weak_detection=True)
    image[80:120,70:130] = (180,70,90)
    assert not belt_glare(image, box, weak_detection=True)
    image[80:120,70:130] = 0
    assert not belt_glare(image, box, weak_detection=True)


def test_multiple_strong_detections_are_not_retried_as_glare():
    def ambiguous(*scores):
        return TaughtLine.ambiguous_reflection(
            {"status": "multiple", "objects": [{"confidence": c} for c in scores]}
        )
    assert ambiguous(.62, .95)
    assert not ambiguous(.91, .95)
    assert not ambiguous(.61, .64)
    assert not ambiguous(.61, .91, .63)


def test_lift_observation_requires_four_anchors_and_same_transform(conveyor):
    from test_server.view_alignment import lift_view

    store, image = conveyor
    ref = store.reference(GROUP)
    initial = check_view(ref, NEW, image)
    assert initial["method"] == "deck"
    image[40:125, 420:600] = 0
    assert check_view(ref, NEW, image)["state"] == "blocked"
    assert lift_view(ref, image, initial)["state"] == "ok"
    assert lift_view(ref, np.roll(image, 6, axis=1), initial) is None
    image[350:420, 210:270] = 0
    assert lift_view(ref, image, initial) is None


def test_remeasure_small_roller_residual_but_reject_persistent_drift(monkeypatch):
    from test_server import view_alignment as va
    marks = np.float64([[80, 60], [36, 391], [241, 384], [507, 389]])
    frame = np.zeros((480,640),np.uint8)
    for errors, acceptable in [([0, 0, 2.2, 1.1], True), ([0, 0, 2.2, 2.3, 2.2], False),
                               ([0, 0, 5], False)]:
        def match(*_):
            out = marks.copy()
            out[1,1] += errors.pop(0)
            return out
        monkeypatch.setattr(va, "rail_matches", match)
        if acceptable:
            assert va.align_rails(frame, frame, marks)[1] <= va.MAX_ERROR
        else:
            with pytest.raises(ValueError):
                va.align_rails(frame, frame, marks)
        assert not errors


def test_tilted_camera_recovers_pick_coordinates_and_rejects_missing_edges(conveyor):
    store, image = conveyor
    ref = store.reference(GROUP)
    transform = np.float64([[.966, -.018, 9], [.025, .914, 18], [0, 0, 1]])
    moved = cv2.warpPerspective(image, transform, (640, 480))
    view = check_view(ref, NEW, moved)
    assert view["state"] == "ok" and view["method"] == "affine", view
    targets = np.float64([[310, 148], [310, 232], [380, 190]])
    corrected = project(np.asarray(view["matrix"]), project(transform, targets))
    assert np.linalg.norm(corrected-targets, axis=1).max() < 2
    for region in (np.s_[65:128, 420:560], np.s_[340:410, 205:265], np.s_[300:365, 420:560]):
        damaged = moved.copy()
        damaged[region] = 0
        assert check_view(ref, NEW, damaged)["state"] == "blocked"


def test_ir_box_compares_registered_coordinates_not_camera_pixels():
    from test_server.ir_box import compare
    baseline = dict(aligned_px=[332, 144])
    samples = [dict(raw_px=[322 + i*10, 156], aligned_px=[332 + i, 145], error_px=1.1) for i in range(3)]
    assert compare(samples, baseline)["delta_px"] == [1., 1.]
    samples[-1]["aligned_px"] = [352, 145]
    with pytest.raises(ValueError):
        compare(samples, baseline)
