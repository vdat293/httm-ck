import asyncio
import json

import cv2
import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient

from test_server import deepseek_advisor as ds, server


def test_offsets_and_wrong_camera():
    image = np.random.default_rng(8).integers(25, 230, (480, 640, 3), np.uint8)
    jpeg = cv2.imencode(".jpg", image)[1].tobytes()
    ref = dict(camera="usb", width=640, height=480, jpeg=jpeg, aruco=None,
               marks=json.dumps([[80,60],[36,391],[241,384],[507,389],[591,50]]))
    shifted = np.roll(image, 48, axis=0)
    data, action, _ = ds.measure(ref, "usb", shifted, np.zeros_like(image))
    assert action == "restore_view" and data["secondary"] == "dark"
    assert data["median_px"] == pytest.approx([0, 48], abs=.2)
    assert ds.measure(ref,"other",shifted,None)[1] == "check_camera"
    assert ds.measure(ref,"usb",None,None)[1] == "check_camera"


def test_no_key(monkeypatch, tmp_path):
    monkeypatch.delenv("DEEPSEEK_API_KEY",raising=False)
    monkeypatch.setattr(ds, "KEY_FILE", tmp_path/"missing")
    result = asyncio.run(ds.Advisor().analyze({}, "restore_view", "local"))
    assert result["source"] == "local" and "khóa" in result["note"]


@pytest.mark.parametrize("response,expected", [
    ({"action":"restore_view","reason":"Góc lệch."}, "deepseek"),
    ({"action":"verify","reason":"OK"}, "local"),
    ({"action":"restore_view","reason":"OK","command":"HOME"}, "local"),
    ({"action":"move","reason":"OK"}, "local"),
    ({}, "local"), (None,"local"), ("timeout","local")
])
def test_remote(monkeypatch,response,expected):
    monkeypatch.setenv("DEEPSEEK_API_KEY","test-secret")
    calls = []
    async def post(self,url,headers,json):
        calls.append(url)
        assert url == ds.ENDPOINT and headers["Authorization"] == "Bearer test-secret"
        assert json["messages"][1]["content"] == '{"aligned": false}'
        if response == "timeout":
            raise httpx.ReadTimeout("test-secret")
        return httpx.Response(200,request=httpx.Request("POST",url),
            json={"choices":[{"finish_reason":"stop","message":{"content":__import__("json").dumps(response)}}]})
    monkeypatch.setattr(httpx.AsyncClient,"post",post)
    a=ds.Advisor()
    result=asyncio.run(a.analyze({"aligned":False},"restore_view","local"))
    assert result["source"]==expected and "test-secret" not in str(result)
    assert asyncio.run(a.analyze({},"restore_view","local"))["source"]=="local"
    assert len(calls)==1


def test_endpoint_has_no_motor_access(monkeypatch):
    client=TestClient(server._station,client=("127.0.0.1",1234))
    path="/api/line/advisor"
    head={"X-HTTM-Advisor":"1"}
    monkeypatch.setattr(server.serial_mgr,"send",lambda *a: pytest.fail("motor command"))
    monkeypatch.setattr(ds,"api_key",lambda:"")
    assert client.post(path).status_code==403
    monkeypatch.setattr(server.serial_mgr,"belt_state","RUNNING")
    assert client.post(path,headers=head).status_code==409
    monkeypatch.setattr(server.serial_mgr,"belt_state","STOPPED")
    monkeypatch.setattr(server,"advisor_measurements",lambda slot: ({},"check_camera","local"))
    assert client.post(path,headers=head).json()["source"]=="local"
    assert client.post(path+"?slot=3",headers=head).status_code==404


def test_box_lift_context_only_shares_measured_values():
    from test_server.teach import match_box
    point = dict(id="private-id", center_px=[349, 166], pose=[80, 13, 15, 139, 90, 90],
                 camera_uid="private-camera", trial=dict(source="manual_box", lift_observed=True,
                 lift_pose=[80, 17, 20, 136, 90, 90], tracking_code="private-qr"))
    target = dict(status="located", objects=[{}], parcel_class="parcel_ok",
                  confidence=.96, center_px=[352, 170])
    match = match_box(target, [point])
    assert match["close"] and match["offset"] == 5
    data = ds.box_context([point], match)
    assert data == [dict(center_px=[349, 166], grasp_deg=point["pose"],
                         lift_deg=point["trial"]["lift_pose"], lift_observed=True,
                         arrival_verified=False, current_offset_px=5)]
    assert "private" not in json.dumps(data)
    target["objects"].append({})
    assert "current_offset_px" not in ds.box_context([point], match_box(target, [point]))[0]
    assert not ds.box_context([dict(point, pose=["private"]*6)])
    assert not ds.box_context([dict(point, trial=dict(point["trial"], lift_observed=False))])
    assert not ds.box_context([dict(point, trial=dict(point["trial"], source="auto"))])


def test_measure_teaches_conveyor_corners_and_accepts_shifted_belt_view():
    from pathlib import Path
    from test_server.teach import BOX_GROUP, TeachStore

    root = Path(__file__).resolve().parents[2]
    if not (root / "test_server/teach.sqlite3").is_file() or not (root / "output/ir-box/260109-nam/before.jpg").is_file():
        pytest.skip("Replay requires a local reference and IR camera capture")
    store = TeachStore(root / "test_server/teach.sqlite3")
    ref = store.reference(BOX_GROUP)
    before = cv2.imread(str(root / "output/ir-box/260109-nam/before.jpg"))
    shifted = np.zeros_like(before)
    shifted[:435, 25:] = before[45:, :615]

    data, action, message = ds.measure(ref, ref["camera"], shifted, None)
    assert action == "verify"
    assert data["belt_visible"] is True
    assert data["camera_view_mode"] == "belt_only_flexible"
    assert set(data["conveyor"]["corners_px"]) == {"top_left", "top_right", "bottom_right", "bottom_left"}
    assert set(data["conveyor"]["edges_px"]) == {"left", "top", "right", "bottom"}
    assert data["ir_grasp_profile"]["hold_deg"] == 96
    assert data["ir_grasp_profile"]["bins_deg"]["ERR"] == [50, 150, 95, 135, 90]
    assert "IR" in message


def test_urgent_difficult_angle_bypasses_normal_cooldown_and_deduplicates_event(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-secret")
    calls = []

    async def post(self, url, headers, json):
        calls.append(json["messages"][1]["content"])
        return httpx.Response(
            200, request=httpx.Request("POST", url),
            json={"choices": [{"finish_reason": "stop", "message": {"content": '{"action":"check_teaching","reason":"Nằm ngoài tam giác 2D đã dạy."}'}}]},
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    adv = ds.Advisor()
    # Normal call sets 30s cooldown
    r1 = asyncio.run(adv.analyze({"issue": "normal"}, "check_teaching", "local", min_interval=30.0))
    assert r1["source"] == "deepseek"
    # Urgent difficult-angle call MUST bypass the 30s cooldown!
    r2 = asyncio.run(adv.analyze({"issue": "difficult_angle"}, "check_teaching", "local", min_interval=0.0, urgent=True, event_id="evt-1"))
    assert r2["source"] == "deepseek" and "tam giác 2D" in r2["reason"]
    # Duplicate same event_id is skipped cleanly
    r3 = asyncio.run(adv.analyze({"issue": "difficult_angle"}, "check_teaching", "local", min_interval=0.0, urgent=True, event_id="evt-1"))
    assert r3["source"] == "local"
    assert len(calls) == 2
