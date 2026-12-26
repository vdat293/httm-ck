"""Measure a stopped box in teaching coordinates. This tool never commands motion."""
import base64
import getpass
import json
import os
import ssl
from pathlib import Path

import cv2
import httpx
import numpy as np

from test_server.belt_detection import ParcelOBBLocator
from test_server.teach import TeachStore
from test_server.view_alignment import check_view, project


def measure(image, reference, uid, locator):
    view = check_view(reference, uid, image)
    if view["state"] != "ok":
        raise ValueError(view["message"])
    obj = locator.locate(image, allow_multiple=False, conf=.60)
    if obj["status"] != "located" or len(obj["objects"]) != 1:
        raise ValueError("Cần một kiện nằm trọn trong ảnh.")
    center = np.mean(obj["obb"], axis=0)
    corrected = project(np.asarray(view["matrix"]), [center])[0]
    return dict(raw_px=center.tolist(), aligned_px=corrected.tolist(), error_px=view["error"],
                alignment=view["method"], obb=obj["obb"])


def compare(samples, baseline):
    points = np.asarray([s["aligned_px"] for s in samples])
    if len(points) < 3 or np.max(np.ptp(points, axis=0)) > 5:
        raise ValueError("Tâm hộp chưa ổn định.")
    center = np.median(points, axis=0)
    return dict(raw_px=np.median([s["raw_px"] for s in samples], axis=0).round(2).tolist(),
                aligned_px=center.round(2).tolist(), spread_px=np.ptp(points, axis=0).round(2).tolist(),
                delta_px=(center-baseline["aligned_px"]).round(2).tolist(),
                max_anchor_error_px=max(s["error_px"] for s in samples))


def observe(root):
    port = int(os.environ.get("TEST_SERVER_PORT", "8099"))
    tls = ssl.create_default_context()
    if not os.environ.get("HTTM_TLS_CERT"):
        ca = root / "backend/storage/mobile-private/station-ca.cer"
        tls.load_verify_locations(cadata=ca.read_bytes())
    with httpx.Client(base_url=f"https://127.0.0.1:{port}", verify=tls, trust_env=False,
                      headers={"X-Station": "mobile"}, timeout=3) as client:
        login = client.post("/mobile/login", json={
            "name": input("Tài khoản chủ quản: ").strip(), "password": getpass.getpass("Mật khẩu: "),
        })
        login.raise_for_status()
        try:
            if login.json()["role"] != "admin":
                raise ValueError("Cần tài khoản chủ quản để xem dữ liệu hiệu chuẩn.")
            return _observe(root, client)
        finally:
            client.post("/mobile/logout")


def _observe(root, client):
    def read(path):
        response = client.get("/api/" + path)
        response.raise_for_status()
        return response.json()

    def check_hold():
        state = read("status")
        serial = state["serial"]
        if (not serial["uart_live"] or not serial["sensor_blocked"] or serial["belt_state"] != "STOPPED"
                or state["pick_auto"]["active"] or state["pick_test"]["running"]):
            raise ValueError("Cần băng dừng, IR bị chắn và tay máy nghỉ.")
        return state["cameras"]["0"]["uid"]

    uid = check_hold()
    ref = TeachStore(root / "test_server/teach.sqlite3").reference("Mặc định")
    locator = ParcelOBBLocator.default()
    saved = json.loads((root / "output/ir-box/stop.json").read_text())
    baseline = measure(cv2.imread(str(root / "output/ir-box/held.jpg")), ref, saved["camera"], locator)
    samples = []
    seen = set()
    for _ in range(12):
        shot = read("pick/frame?slot=0")
        if shot["camera_uid"] != uid:
            raise ValueError("Camera đã đổi.")
        data = base64.b64decode(shot["jpeg"])
        if data in seen:
            continue
        seen.add(data)
        samples.append(measure(cv2.imdecode(np.frombuffer(data, np.uint8), 1), ref, uid, locator))
        if len(samples) == 5:
            break
    if check_hold() != uid:
        raise ValueError("Camera đã đổi.")
    return dict(camera=uid, reference=baseline, measurement=compare(samples, baseline),
                frames=len(samples), automatic_grasp=False)


if __name__ == "__main__":
    print(json.dumps(observe(Path(__file__).resolve().parents[1]), ensure_ascii=False, indent=2))
