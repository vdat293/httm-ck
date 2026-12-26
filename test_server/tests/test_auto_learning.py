import asyncio
import time
from unittest.mock import Mock

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from test_server import auto_learning, server
from test_server.auto_learning import AutoTrial
from test_server.pick_controller import PickController
from test_server.taught_line import TaughtLine
from test_server.teach import Frame, TeachStore


def photo(kind):
    image = np.full((480,640,3), (120,135,70), np.uint8)
    if kind == "lift":
        cv2.circle(image, (320,100), 119, (180,65,75), -1)
    if kind == "before":
        cv2.circle(image, (320,190), 74, (180,65,75), -1)
    if kind == "pushed":
        cv2.circle(image, (464,190), 74, (180,65,75), -1)
    return cv2.imencode(".jpg", image)[1].tobytes()


@pytest.fixture
def training(tmp_path, monkeypatch):
    store = TeachStore(tmp_path/"teach.sqlite3")
    group = "Mặc định"
    store.register_view(group,"usb",photo("empty"))
    for i,(x,y) in enumerate([(250,130),(390,130),(320,250)]):
        frame = Frame("usb",(640,480),group,time.time(),photo("before"),
                      [77+i*4,1,5,134-i*6,90,96],None,"111111",
                      dict(open_angle=63,lift_pose=[77+i*4,5,10,132-i*6,90,96]))
        store.save(str(i),frame,x,y)
    vision = TaughtLine("usb",store.reference(group),store.mapping("usb",(640,480),group).points,store=store)
    monkeypatch.setattr(auto_learning,"check_view",lambda *a:dict(state="ok",matrix=np.eye(3).tolist()))
    ctrl = PickController(Mock(return_value=True),lambda:True,lambda:"usb",lambda:(photo("empty"),time.time()))
    ctrl.vision = vision
    ctrl.state = "picking"
    ctrl.use_ir = True
    ctrl.learning = AutoTrial(vision,dict(center_px=[320,190]),photo("before"),time.time()-.4,"NAM")
    ctrl.learning.prepare()
    return ctrl, store


def observe_cycle(ctrl, *, kind="lift", ir=True, home=True, drop=True, end="empty"):
    trial = ctrl.learning
    def pose(angles):
        ctrl.on_serial("SORT:POSE:"+",".join(map(str,angles)))
    pose(trial.expected[0])
    pose(trial.expected[1])
    for i in range(3):
        trial.observe(photo(kind),time.time()-.3+i*.04,2)
    if ir:
        ctrl.on_serial("SENSOR:CLEAR")
    if drop:
        pose(trial.expected[2])
    for i in range(4):
        trial.observe(photo(end),time.time()-.15+i*.04,trial.confirmed)
    if home:
        ctrl.on_serial("POS_CURRENT:"+",".join(map(str,ctrl.vision.HOME)))


def points(store):
    return store.mapping("usb",(640,480),"Mặc định").points


def test_save_only_on_done_use_new_map_and_reject_repeat(training):
    ctrl,store=training
    observe_cycle(ctrl)
    assert len(points(store)) == 3
    ctrl.on_serial("SORT:DONE")
    ctrl.on_serial("SORT:DONE")
    assert ctrl.learned == 1 and len(points(store)) == 4
    p = points(store)[-1]
    assert p["trial"]["source"] == "auto" and p["trial"]["parents"]
    assert p["center_px"] == [320,190] and store.photo(p["id"])
    assert ctrl.vision.check_position({"center_px":[320,190]})["samples"] == [p["id"]]
    repeat = AutoTrial(ctrl.vision,{"center_px":[320,190]},photo("before"),time.time(),"NAM")
    assert repeat.duplicate and not repeat.failure
    assert ctrl.history[0]["saved"]


@pytest.mark.parametrize("case",["pushed","before","empty","missing_ir","blocked","no_home","no_drop",
                                 "fell_back","stale","camera","disconnected","error","stop","late_stop","reset"])
def test_no_bad_sample_survives_done(training,case):
    ctrl,store=training
    observe_cycle(ctrl,kind=case if case in ("pushed","before","empty") else "lift",
                  ir=case!="missing_ir",home=case!="no_home",drop=case!="no_drop",
                  end="before" if case=="fell_back" else "empty")
    if case=="stale":
        ctrl.learning.last_frame-=2
    if case=="camera":
        ctrl.camera_uid=lambda:"other"
    if case=="disconnected":
        ctrl.connected=lambda:False
    async def finish():
        if case=="late_stop":
            ctrl.stop()
        for name, line in [("blocked","SENSOR:BLOCK"),("error","ERROR:IR_NOT_CLEAR"),
                           ("stop","LOG:EMERGENCY_STOP"),("reset","READY")]:
            if name==case:
                ctrl.on_serial(line)
        ctrl.on_serial("SORT:DONE")
    asyncio.run(finish())
    assert len(points(store))==3 and ctrl.learned==0 and ctrl.learning is None
    assert not ctrl.history[0]["saved"]


def test_train_page_and_preview_are_read_only(training,monkeypatch,station_web):
    ctrl,store=training
    monkeypatch.setattr(server,"TEACH_DB",store.path)
    monkeypatch.setattr(server,"pick_snapshot",lambda slot:("usb",None,np.zeros((480,640,3))))
    monkeypatch.setattr(server,"check_view",lambda *a:dict(state="ok"))
    send=Mock()
    monkeypatch.setattr(server.serial_mgr,"send",send)
    client=TestClient(server._station)
    page = client.get("/train-tay").text
    assert 'id="toggle"' in page and 'type="module"' in page
    assert client.get("/api/train-tay/preview?x=320&y=190").json()["method"]=="delaunay"
    assert client.get("/api/train-tay/preview?x=520&y=300").status_code==409
    assert len(points(store))==3
    send.assert_not_called()


def test_active_controller_verifies_new_pose_before_reusing_it(training, monkeypatch):
    from test_server import pick_controller as pc
    ctrl, store = training
    vision = ctrl.vision
    ctrl.vision = ctrl.learning = None
    ctrl.state = "idle"
    frames = {key: photo(key) for key in ("before", "lift", "empty")}
    phase = ["before"]
    ctrl.frame = lambda: (frames[phase[0]], time.time())
    monkeypatch.setattr(vision, "locate", lambda _: dict(status="located", center_px=[320,190], parcel=[]))
    monkeypatch.setattr(pc, "read_zone", lambda *args:("NAM", "NAM-001"))
    steps = vision.steps({"center_px":[320,190]}, "NAM")
    sent = []
    step = [3]

    def send(cmd):
        sent.append(cmd)
        if cmd == "SORT:POSE":
            ctrl.on_serial("SORT:POSE:"+",".join(map(str, steps[step[0]])))
        return True
    ctrl.send = send

    async def wait_for(test):
        async with asyncio.timeout(3):
            while not test():
                await asyncio.sleep(.02)

    async def exercise():
        ctrl.start(vision)
        ctrl.on_serial("SORT:READY")
        ctrl.on_serial("SORT:HELD_IR")
        await wait_for(lambda: ctrl.learning and ctrl.learning.confirmed == 1)
        phase[0] = "lift"
        step[0] = 4
        await wait_for(lambda: ctrl.learning.status()["lift"])
        phase[0] = "empty"
        ctrl.on_serial("SENSOR:CLEAR")
        step[0] = 8
        await wait_for(lambda: ctrl.learning.aligned)
        assert len(points(store)) == 3
        ctrl.on_serial("POS_CURRENT:"+",".join(map(str,vision.HOME)))
        ctrl.on_serial("SORT:DONE")
        assert ctrl.learned == 1 and len(ctrl.vision.points) == 4
        assert sum(cmd.startswith("SORT:PICK:") for cmd in sent) == 1
        ctrl.stop()

    asyncio.run(exercise())


def test_duplicate_success_and_miss_are_durable_without_duplicate_samples(training, monkeypatch):
    from test_server.pick_history import PickHistory
    ctrl, store = training
    observe_cycle(ctrl)
    ctrl.on_serial("SORT:DONE")
    for missed in (False, True):
        ctrl.state = "picking"
        ctrl.learning = AutoTrial(ctrl.vision,dict(center_px=[320,190]),photo("before"),time.time()-.4,"NAM")
        assert ctrl.learning.duplicate
        ctrl.learning.prepare()
        ctrl.vision.history.record(ctrl.learning,"pending","waiting")
        if missed:
            observe_cycle(ctrl,kind="before",end="before",ir=False)
            async def blocked():
                ctrl.on_serial("ERROR:IR_NOT_CLEAR")
            asyncio.run(blocked())
        else:
            observe_cycle(ctrl)
            ctrl.on_serial("SORT:DONE")
    assert len(points(store)) == 4
    history = PickHistory(TeachStore(store.path))
    history.recover()
    history.recover()
    page = history.page("usb","Mặc định",limit=2)
    assert page["counts"] == {"success":2,"failed":1}
    assert [r["feedback"] for r in page["entries"]] == [-1,1]
    assert len(history.page("usb","Mặc định",before=page["next"])["entries"]) == 1
    assert not history.page("other","Mặc định")["entries"]
    monkeypatch.setattr(server,"TEACH_DB",store.path)
    monkeypatch.setattr(server.dual_cam,"uids",["usb",""])
    result = TestClient(server._station).get("/api/train-tay/history").json()
    assert result["counts"] == page["counts"]
    assert result["entries"][0]["center"] == [320,190]
    assert len(result["entries"][0]["above_pose"]) == 6


def test_stop_and_process_restart_are_neutral(training):
    ctrl,store = training
    trial = ctrl.learning
    h = trial.vision.history
    h.record(trial,"pending","waiting")
    observe_cycle(ctrl)
    async def stop():
        ctrl.stop("Dừng khẩn cấp")
        ctrl.on_serial("SORT:DONE")
    asyncio.run(stop())
    other = AutoTrial(trial.vision,dict(center_px=[320,190]),photo("before"),time.time(),"NAM")
    h.record(other,"pending","waiting")
    h.recover()
    page = h.page("usb","Mặc định")
    assert page["counts"] == {"interrupted":2}
    assert not h.scores("usb","Mặc định") and len(points(store))==3


def test_rank_only_locally_verified_alternative_after_miss(training):
    ctrl,store = training
    vision = ctrl.vision
    target = dict(center_px=[320,190])
    def reload():
        return TaughtLine("usb",vision.ref,points(store),store=store)
    base = vision.check_position(target)
    for key, x, offset in (("first",320,0),("verified",326,1)):
        grip, lift = base["pose"].copy(), base["above_pose"].copy()
        grip[0] += offset
        lift[0] += offset
        store.save(key,Frame("usb",(640,480),"Mặc định",time.time(),photo("before"),
                   grip,None,"111111",dict(open_angle=63,lift_pose=lift)),x,190)
    trial = AutoTrial(reload(),target,photo("before"),time.time(),"NAM")
    trial.vision.history.record(trial,"failed","miss",-1)
    assert reload().check_position(target)["method"] != "verified_history"
    good = AutoTrial(reload(),dict(center_px=[326,190]),photo("before"),time.time(),"NAM")
    good.vision.history.record(good,"success","hit",1)
    result = reload().check_position(target)
    assert result["method"]=="verified_history" and result["pose"]==good.prediction["pose"]
    assert result["above_pose"]==good.prediction["above_pose"]
    store.delete("verified")
    assert reload().check_position(target)["method"] != "verified_history"


def test_recheck_alignment_during_lift_and_ignore_occluded_frames(training,monkeypatch):
    ctrl,store = training
    t = ctrl.learning
    t.confirmed = 3
    monkeypatch.setattr(auto_learning,"check_view",lambda *a:dict(state="blocked"))
    for _ in range(4):
        t.observe(photo("lift"),time.time(),3)
    assert not t.evidence.lifted and not t.aligned
    matrix = np.eye(3)
    matrix[0,2] = -15.5
    monkeypatch.setattr(auto_learning,"check_view",lambda *a:dict(state="ok",drift=15.5,matrix=matrix.tolist()))
    for kind in ["lift","lift","empty","empty","empty"]:
        t.observe(photo(kind),time.time(),3)
    assert t.evidence.lifted and t.aligned
    monkeypatch.setattr(auto_learning,"check_view",lambda *a:dict(state="blocked"))
    t.observe(photo("empty"),time.time(),3)
    assert not t.aligned and not t.missed()
    ctrl.on_serial("SORT:DONE")
    assert len(points(store)) == 3


def test_repeat_success_can_resolve_rounding_only_near_verified_sample():
    import json
    from test_server.pick_history import prefer_verified
    p = dict(id="near",center_px=[363,146],pose=[83,1,5,134,90,96],above_pose=[83,5,10,132,90,96])
    estimate = dict(method="delaunay",samples=["near","other"],
                    pose=[83,1,5,133,90,96],above_pose=[83,5,10,132,90,96])
    row = (363,146,json.dumps(p["pose"]),json.dumps(p["above_pose"]),1,0)
    assert prefer_verified(estimate,[365,146],[p],[row]) == estimate
    assert prefer_verified(estimate,[365,146],[p],[row,row])["method"] == "verified_history"
    assert prefer_verified(estimate,[368,146],[p],[row,row]) == estimate
    assert prefer_verified(estimate,[365,146],[p],[row,row,(*row[:4],0,1)]) == estimate


def test_attempt_saves_preclose_photo_and_serves_image(training, monkeypatch):
    ctrl, store = training
    trial = ctrl.learning
    grip_img = photo("before")
    open_img = photo("pushed")
    frame_at = time.time()
    ctrl.frame = lambda: (open_img, frame_at)
    # Windows can give both reports and the intervening frame the same clock tick.
    with monkeypatch.context() as clock:
        clock.setattr(auto_learning, "time", Mock(time=Mock(side_effect=[frame_at - .02, frame_at + .02])))
        ctrl.on_serial(trial.open_pose_line)
        ctrl.on_serial(trial.open_pose_line)
    ctrl.on_serial("SORT:POSE:" + ",".join(map(str, trial.expected[0])))
    trial.observe(grip_img, time.time() - .35, 1)
    ctrl.on_serial("SORT:POSE:" + ",".join(map(str, trial.expected[1])))
    for i in range(3):
        trial.observe(photo("lift"), time.time() - .25 + i * .03, 2)
    ctrl.on_serial("SENSOR:CLEAR")
    ctrl.on_serial("SORT:POSE:" + ",".join(map(str, trial.expected[2])))
    for i in range(4):
        trial.observe(photo("empty"), time.time() - .12 + i * .03, 3)
    ctrl.on_serial("POS_CURRENT:" + ",".join(map(str, ctrl.vision.HOME)))
    ctrl.on_serial("SORT:DONE")

    monkeypatch.setattr(server, "TEACH_DB", store.path)
    monkeypatch.setattr(server.dual_cam, "uids", ["usb", ""])
    client = TestClient(server._station)
    hist = client.get("/api/train-tay/history").json()
    entry = hist["entries"][0]
    assert entry["outcome"] == "success"
    assert entry["has_photo"] is True
    assert entry["photo_stage"] == "preclose"
    assert set(entry["photos"]) >= {"confirm", "before", "after"}
    resp = client.get(f"/api/train-tay/history/{entry['id']}/image?kind=confirm")
    assert resp.status_code == 200 and resp.content == open_img and resp.content != grip_img
    assert client.get(f"/api/train-tay/history/{entry['id']}/image?kind=after").status_code == 200
    assert client.get("/api/train-tay/history/missing/image").status_code == 404


def test_human_needs_tune_triggers_safe_1_to_2_degree_auto_adjustment_and_converges(training, monkeypatch):
    ctrl, store = training
    monkeypatch.setattr(server, "TEACH_DB", store.path)
    monkeypatch.setattr(server.dual_cam, "uids", ["usb", ""])
    client = TestClient(server._station)

    # First pick succeeds with base interpolated pose P0.
    observe_cycle(ctrl)
    first_id = ctrl.learning.key
    base_pose = list(ctrl.learning.prediction["pose"])
    base_above = list(ctrl.learning.prediction["above_pose"])
    ctrl.on_serial("SORT:DONE")

    # Human rates it "Chưa đủ tốt" (needs_tune) with automatic ±1-2° mode.
    r1 = client.post(f"/api/train-tay/history/{first_id}/review",
                     json={"rating": "needs_tune", "note": "Hơi chạm mép"}).json()
    assert r1["ok"] and r1["review"]["rating"] == "needs_tune"
    p1 = r1["next_prediction"]
    assert p1["method"] == "review_tuned"
    assert p1["pose"] != base_pose
    assert all(abs(a - b) <= 2 for a, b in zip(p1["pose"][:4], base_pose[:4]))
    assert p1["pose"][4:] == [90, 96] and p1["above_pose"][4:] == [90, 96]
    assert p1["pose"][0] == p1["above_pose"][0]
    assert [a - b for a, b in zip(p1["above_pose"], p1["pose"])] == [a - b for a, b in zip(base_above, base_pose)]
    assert p1["pose"][1] >= 1  # Never dips below minimum taught shoulder angle.

    # Next AutoTrial using review_tuned must be marked duplicate (wait for human approval before saving sample).
    reloaded = TaughtLine("usb", ctrl.vision.ref, points(store), store=store)
    t2 = AutoTrial(reloaded, {"center_px": [320, 190]}, photo("before"), time.time(), "NAM")
    assert t2.duplicate is True and t2.prediction["pose"] == p1["pose"]
    t2.prepare()
    reloaded.history.record(t2, "success", "Đã xác nhận nâng vật và mở kẹp.", 1)

    # Human ALSO rates attempt #2 as needs_tune -> attempt #3 must move to a 3rd distinct safe pose.
    r2 = client.post(f"/api/train-tay/history/{t2.key}/review", json={"rating": "needs_tune"}).json()
    p2 = r2["next_prediction"]
    assert p2["method"] == "review_tuned"
    assert p2["pose"] not in (base_pose, p1["pose"])
    assert all(abs(a - b) <= 2 for a, b in zip(p2["pose"][:4], base_pose[:4]))

    # Attempt #3 succeeds with p2 and human approves it as "Đạt chuẩn" (good).
    reloaded2 = TaughtLine("usb", ctrl.vision.ref, points(store), store=store)
    t3 = AutoTrial(reloaded2, {"center_px": [320, 190]}, photo("before"), time.time(), "NAM")
    assert t3.prediction["pose"] == p2["pose"]
    t3.prepare()
    reloaded2.history.record(t3, "success", "Đã xác nhận nâng vật và mở kẹp.", 1)
    r3 = client.post(f"/api/train-tay/history/{t3.key}/review",
                     json={"rating": "good", "note": "Gắp gọn chính giữa"}).json()
    assert r3["next_prediction"]["method"] == "human_approved"
    assert r3["next_prediction"]["pose"] == p2["pose"]
    assert r3["next_prediction"]["above_pose"] == p2["above_pose"]


def test_human_guided_delta_validation_promote_and_report_profile(training, monkeypatch, tmp_path):
    ctrl, store = training
    monkeypatch.setattr(server, "TEACH_DB", store.path)
    monkeypatch.setattr(server, "REPORT_PROFILE_FILE", tmp_path / "report_profile.json")
    monkeypatch.setattr(server.dual_cam, "uids", ["usb", ""])
    monkeypatch.setattr(server.pick_controller, "vision", None)
    client = TestClient(server._station)

    # Pending attempt cannot be reviewed.
    pending_id = ctrl.learning.key
    ctrl.vision.history.record(ctrl.learning, "pending", "Đang chạy.")
    assert client.post(f"/api/train-tay/history/{pending_id}/review", json={"rating": "good"}).status_code == 400

    # Finish attempt #1.
    observe_cycle(ctrl)
    base_pose = list(ctrl.learning.prediction["pose"])
    ctrl.on_serial("SORT:DONE")

    # Reject out-of-range delta (> ±2°).
    assert client.post(f"/api/train-tay/history/{pending_id}/review",
                       json={"rating": "needs_tune", "delta": [3, 0, 0, 0]}).status_code == 400

    # Apply guided delta [+1, 0, -1, -1].
    res = client.post(f"/api/train-tay/history/{pending_id}/review",
                      json={"rating": "needs_tune", "delta": [1, 0, -1, -1], "note": "Lệch trái"}).json()
    expected_pose = [base_pose[0] + 1, base_pose[1], base_pose[2] - 1, base_pose[3] - 1, 90, 96]
    assert res["next_prediction"]["method"] == "review_tuned"
    assert res["next_prediction"]["pose"] == expected_pose

    # Report profile warns while unresolved needs_tune exists.
    prof_warn = client.get("/api/train-tay/report-profile").json()
    assert not prof_warn["summary"]["ready_for_report"]
    assert prof_warn["summary"]["unresolved_count"] == 1

    # Run and approve the tuned pose.
    reloaded = TaughtLine("usb", ctrl.vision.ref, points(store), store=store)
    t2 = AutoTrial(reloaded, {"center_px": [320, 190]}, photo("before"), time.time(), "NAM")
    assert t2.prediction["pose"] == expected_pose
    t2.prepare()
    reloaded.history.record(t2, "success", "OK", 1)
    # Cannot promote before human rates it 'good'.
    assert client.post(f"/api/train-tay/history/{t2.key}/promote").status_code == 409

    client.post(f"/api/train-tay/history/{t2.key}/review", json={"rating": "good", "note": "Chuẩn báo cáo"})

    # Save & export report profile: now ready_for_report is True and best_points reflects approved pose!
    saved = client.post("/api/train-tay/report-profile/save").json()
    assert saved["ok"] and (tmp_path / "report_profile.json").exists()
    profile = saved["profile"]
    assert profile["summary"]["ready_for_report"] is True
    assert profile["summary"]["unresolved_count"] == 0
    assert any(p["pose"] == expected_pose and p["source"] == "human_approved" for p in profile["best_points"])

    # Promote updates the nearby sample at (320, 190) in samples table.
    promoted = client.post(f"/api/train-tay/history/{t2.key}/promote").json()
    assert promoted["ok"] and promoted["action"] == "updated"
    updated_sample = [p for p in points(store) if p["id"] == promoted["sample_id"]][0]
    assert updated_sample["pose"] == expected_pose
    assert updated_sample["trial"]["source"] == "reviewed"


def test_review_pause_holds_belt_until_operator_rates_and_only_saves_good(training, monkeypatch):
    ctrl, store = training
    sent = []
    ctrl.send = lambda cmd: sent.append(cmd) or True
    ctrl.review_pause = True
    ctrl.auto_retry_miss = True
    monkeypatch.setattr(server, "TEACH_DB", store.path)
    monkeypatch.setattr(server, "pick_controller", ctrl)
    client = TestClient(server._station)

    # Pick #1 succeeds -> pauses belt for operator review, does NOT auto-save into samples yet.
    base_pose = list(ctrl.learning.prediction["pose"])
    ctrl.on_serial(ctrl.learning.open_pose_line)
    capture = (photo("before"), time.time())
    ctrl.frame = lambda: capture
    ctrl.on_serial(ctrl.learning.open_pose_line)
    observe_cycle(ctrl)
    ctrl.on_serial("SORT:DONE")
    assert ctrl.state == "awaiting_review" and ctrl.active
    assert ctrl.pending_review is not None and ctrl.pending_review["has_photo"]
    assert sent[-1] == "STOP"
    assert len(points(store)) == 3  # Still only the 3 manual samples!

    stale = client.post("/api/line/review-continue", json={"attempt_id": "previous", "rating": "good"})
    assert stale.status_code == 409 and ctrl.state == "awaiting_review"
    assert sent[-1] == "STOP" and len(points(store)) == 3

    # Intentional pause STOP ack must NOT kill Auto.
    ctrl.on_serial("LOG:EMERGENCY_STOP")
    assert ctrl.state == "awaiting_review" and ctrl.active

    # Operator clicks "Chưa tốt" (needs_tune) -> imperfect pose is NOT added to samples, Auto resumes!
    r1 = client.post("/api/line/review-continue", json={"rating": "needs_tune", "note": "Hơi lệch"}).json()
    assert r1["ok"] and r1["resumed"]
    assert len(points(store)) == 3
    assert r1["next_prediction"]["method"] == "review_tuned"
    assert r1["next_prediction"]["pose"] != base_pose
    assert sent[-2:] == ["BELT:SPEED:70", "SORT:IR:" + ",".join(map(str, ctrl.vision.HOME))]
    assert ctrl.state == "arming"
    ctrl.on_serial("SORT:READY")
    assert ctrl.state == "waiting"

    # Pick #2 runs the tuned pose, succeeds, and operator clicks "Tốt" -> promoted & saved cleanly!
    ctrl.state = "picking"
    ctrl.learning = AutoTrial(ctrl.vision, {"center_px": [320, 190]}, photo("before"), time.time() - .4, "NAM")
    assert ctrl.learning.prediction["method"] == "review_tuned"
    tuned_pose = list(ctrl.learning.prediction["pose"])
    ctrl.learning.prepare()
    ctrl.vision.history.record(ctrl.learning, "pending", "picking")
    observe_cycle(ctrl)
    ctrl.on_serial("SORT:DONE")
    assert ctrl.state == "awaiting_review"
    r2 = client.post("/api/line/review-continue", json={"rating": "good", "note": "Chuẩn"}).json()
    assert r2["ok"] and r2["resumed"]
    assert len(points(store)) == 4
    assert any(p["pose"] == tuned_pose for p in points(store))


def test_miss_marks_interpolation_wrong_and_auto_retries_at_new_position(training, monkeypatch):
    ctrl, store = training
    sent = []
    ctrl.send = lambda cmd: sent.append(cmd) or True
    ctrl.review_pause = True
    ctrl.auto_retry_miss = True

    # Pick #1 at (320, 190) misses -> ESP32 returns to HOME and reports ERROR:IR_NOT_CLEAR.
    base_pose = list(ctrl.learning.prediction["pose"])
    ctrl.vision.history.record(ctrl.learning, "pending", "picking")
    observe_cycle(ctrl, kind="before", end="before", ir=False)
    async def trigger_miss():
        ctrl.on_serial("ERROR:IR_NOT_CLEAR")
    asyncio.run(trigger_miss())

    # 1. Interpolation was recorded as failed (-1) -> next prediction at same spot auto-adjusts ±1-2°!
    assert ctrl.active and ctrl.consecutive_misses == 1
    assert ctrl.state == "arming"
    assert sent[-2:] == ["BELT:SPEED:70", "SORT:IR:" + ",".join(map(str, ctrl.vision.HOME))]
    recheck_same = ctrl.vision.check_position({"center_px": [320, 190]})
    assert recheck_same["method"] == "miss_tuned" and recheck_same["pose"] != base_pose

    # 2. If cylinder shifted to a new position (334, 196), brain handles the new position cleanly.
    recheck_shifted = ctrl.vision.check_position({"center_px": [334, 196]})
    assert recheck_shifted["pose"][4:] == [90, 96]

    # 3. Safety guard: 3 consecutive misses stop Auto cleanly.
    for _ in range(2):
        ctrl.state = "picking"
        ctrl.learning = AutoTrial(ctrl.vision, {"center_px": [320, 190]}, photo("before"), time.time() - .4, "NAM")
        ctrl.learning.prepare()
        ctrl.vision.history.record(ctrl.learning, "pending", "picking")
        observe_cycle(ctrl, kind="before", end="before", ir=False)
        asyncio.run(trigger_miss())
    assert not ctrl.active and ctrl.state == "fault" and "3 lần liên tiếp" in ctrl.message


def test_rl_policy_generalizes_approved_correction_and_excludes_poisoned_auto(training, monkeypatch):
    ctrl, store = training
    monkeypatch.setattr(server, "TEACH_DB", store.path)
    monkeypatch.setattr(server.dual_cam, "uids", ["usb", ""])
    client = TestClient(server._station)

    # Auto-save an initial sample at (320, 190), then human marks it 'needs_tune' -> poisoned auto point excluded!
    observe_cycle(ctrl)
    first_id = ctrl.learning.key
    ctrl.on_serial("SORT:DONE")
    assert len(points(store)) == 4
    client.post(f"/api/train-tay/history/{first_id}/review",
                json={"rating": "needs_tune", "delta": [1, 0, 0, 0], "note": "Lệch trái 1°"})
    cleaned_vision = TaughtLine("usb", ctrl.vision.ref, points(store), store=store)
    assert all(p["id"] != first_id for p in cleaned_vision.points)

    # Approve a +1° S0 corrected attempt at (320, 190).
    t2 = AutoTrial(cleaned_vision, {"center_px": [320, 190]}, photo("before"), time.time(), "NAM")
    assert t2.prediction["adjustment"] == [1, 0, 0, 0]
    t2.prepare()
    cleaned_vision.history.record(t2, "success", "OK", 1)
    client.post(f"/api/train-tay/history/{t2.key}/review", json={"rating": "good", "note": "Chuẩn"})

    # Nearby unvisited pixel (334, 194) (14.5 px away) inherits the learned +1° S0 RL residual!
    rl_vision = TaughtLine("usb", ctrl.vision.ref, points(store), store=store)
    nearby = rl_vision.check_position({"center_px": [334, 194]})
    assert nearby["method"] == "rl_policy"
    assert nearby["adjustment"] == [1, 0, 0, 0]
    assert nearby["pose"][0] == nearby["base_pose"][0] + 1

    # Exported report profile carries the complete rl_policy experiences for production server.
    prof = client.get("/api/train-tay/report-profile").json()
    assert prof["rl_policy"]["experiences"]
    assert prof["rl_policy"]["experiences"][0]["delta"] == [1, 0, 0, 0]
    assert prof["rl_policy"]["experiences"][0]["reward"] == 1.0


def test_missing_preclose_never_substitutes_lift_or_after(training):
    ctrl, store = training
    trial = ctrl.learning
    stale = (photo("before"), time.time()-1)
    ctrl.frame = lambda: stale
    ctrl.on_serial(trial.open_pose_line)
    ctrl.on_serial(trial.open_pose_line)
    ctrl.on_serial(trial.open_pose_line.rsplit(",", 1)[0] + ",70")
    ctrl.frame = lambda: (photo("lift"), time.time())
    ctrl.on_serial(trial.open_pose_line)
    observe_cycle(ctrl)
    ctrl.on_serial("SORT:DONE")
    assert trial.photos()[1] is None
    assert trial.vision.history.photo(trial.key, "confirm") is None
    assert trial.vision.history.photo(trial.key, "after")


def test_shifted_cylinder_is_a_miss(training):
    ctrl, store = training
    observe_cycle(ctrl, kind="pushed", end="pushed")
    ctrl.on_serial("SORT:DONE")
    assert ctrl.history[0]["outcome"] == "failed"
    assert len(points(store)) == 3

def test_dont_copy_wrist_correction_across_belt_or_reuse_after_miss(training):
    from test_server.pick_history import apply_review_adjustment
    ctrl, _ = training
    vision = ctrl.vision
    base = ctrl.learning.prediction
    grip, lift = list(base["pose"]), list(base["above_pose"])
    grip[3] += 1
    lift[3] += 1
    approved = dict(id="approved", x=369, y=141, at=1, reviewed_at=2, rating="good",
                    pose=grip, above_pose=lift, feedback=1, base_pose=None, delta=None)
    def choose(center, reviews):
        return apply_review_adjustment(base, center, vision.points, reviews)
    assert choose((369,141), [approved])["pose"] == grip
    assert choose((366,143), [approved])["pose"] == base["pose"]
    miss = dict(approved, id="miss", x=366, y=143, at=3, reviewed_at=None, rating=None, feedback=-1)
    assert choose((369,141), [miss, approved])["pose"] == base["pose"]
