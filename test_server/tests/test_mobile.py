import base64
import re
import sqlite3
import time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from unittest.mock import Mock
from collections import Counter

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from test_server import mobile_view, server
from test_server.batch_scan import BatchScan
from test_server.mobile_auth import Accounts, password_hash
from test_server.parcel_history import ParcelHistory, EventWriter
from backend.app.ai.decoder import decode_image


@pytest.fixture()
def monitor(tmp_path):
    accounts = Accounts(tmp_path)
    history = ParcelHistory(tmp_path / "logistics.db")
    app = mobile_view.mobile_app(server._station, server.mobile_snapshot, 8099, accounts=accounts, history=history)
    return app, accounts, history


def client(app, ip="192.168.1.10"):
    return TestClient(app, client=(ip, 4321), base_url="https://station", headers={"X-Station":"mobile"})


def signed(monitor, name="staff", role="manager"):
    app, accounts, _ = monitor
    accounts.save(name, role, "temporary test only")
    phone = client(app)
    result = phone.post("/mobile/login", json=dict(name=name,password="temporary test only"))
    assert result.json()["role"] == role
    assert "HttpOnly" in result.headers["set-cookie"] and "Secure" in result.headers["set-cookie"]
    return phone


def test_requires_login_when_local_dashboard_disabled(monkeypatch, station_web, monitor):
    uart = server.SerialManager()
    uart.send = Mock()
    monkeypatch.setattr(server, "serial_mgr", uart)
    app = monitor[0]
    phone = client(app)
    assert phone.get("/mobile/").is_success
    assert phone.get("/mobile/monitor.js").is_success
    assert phone.get("/mobile/monitor.css").is_success
    manifest = phone.get("/mobile/manifest.webmanifest").json()
    assert manifest["start_url"] == "/mobile/"
    for icon in manifest["icons"]:
        assert phone.get("/mobile/" + icon["src"]).is_success
    for path in ["/", "/console", "/docs"]:
        assert phone.get(path, follow_redirects=False).status_code == 303
    assert phone.get("/mobile/connect").status_code == 404
    for path in ["/api/line/status", "/api/cam/0/stream"]:
        assert phone.get(path, headers={"X-Forwarded-For": "127.0.0.1"}).status_code == 401
    assert phone.post("/api/line/start", headers={"Origin":"https://station"}).status_code == 401
    with pytest.raises(WebSocketDisconnect):
        with phone.websocket_connect("/ws/logs"):
            pytest.fail("Unexpected remote access")
    assert TestClient(app, client=("127.0.0.1", 4321)).get("/console").status_code == 403
    assert client(app, "127.0.0.1").get("/console", follow_redirects=False).status_code == 303
    assert signed(monitor, "boss", "admin").get("/console").is_success
    uart.send.assert_not_called()


def test_direct_dashboard_without_session(station_web, monitor):
    _, accounts, history = monitor
    app = mobile_view.mobile_app(server._station, server.mobile_snapshot, 8099,
                                 accounts=accounts, history=history, local_dashboard=True)
    origin = "https://127.0.0.1:8099"
    local = TestClient(app, base_url=origin, client=("127.0.0.1", 5001))
    for path in ("/", "/console", "/teach", "/train-tay", "/detach", "/detach-train"):
        assert local.get(path, follow_redirects=False).status_code == 200
    assert local.get("/web/me").json() == {"name": "Máy chủ", "role": "admin", "local": True}
    assert local.get("/web/status").json()["user"]["local"]
    assert not local.cookies
    assert local.get("/web/accounts", headers={"Host": "localhost:8099"}).is_success
    credentials = {"name": "staff", "role": "viewer", "password": "temporary test only"}
    assert local.post("/web/accounts", json=credentials, headers={"X-Station": "web", "Origin": origin}).is_success
    assert local.post("/api/line/start", headers={"Origin": "https://other"}).status_code == 403
    with local.websocket_connect("wss://127.0.0.1:8099/ws/logs", headers={"Origin": origin}) as ws:
        assert ws.receive_json()["type"] == "init"
    assert local.get("/mobile/me").status_code == 401
    assert local.get("/mobile/accounts").status_code == 401
    for client_type in ("app", "mobile"):
        headers = {"X-Station": client_type}
        assert local.get("/api/line/status", headers=headers).status_code == 401
        assert local.get("/web/me", headers=headers).status_code == 401
    login = local.post("/mobile/login", headers={"X-Station": "app"}, json=credentials).json()
    app_headers = {"X-Station": "app", "Authorization": "Bearer " + login["token"]}
    assert local.get("/mobile/me", headers=app_headers).json()["role"] == "viewer"
    assert local.get("/api/line/status", headers=app_headers).status_code == 403


def test_local_dashboard_rejects_remote_and_proxy_requests(monitor):
    _, accounts, history = monitor
    app = mobile_view.mobile_app(server._station, server.mobile_snapshot, 8099,
                                 accounts=accounts, history=history, local_dashboard=True)
    for ip, host, headers in [
        ("192.168.1.20", "192.168.1.10:8099", {}),
        ("192.168.1.20", "127.0.0.1:8099", {"X-Forwarded-For": "127.0.0.1"}),
        ("192.168.1.20", "localhost:8099", {}),
        ("127.0.0.1", "localhost:8099", {"Forwarded": "for=192.168.1.20"}),
        ("127.0.0.1", "localhost:5173", {}),
        ("127.0.0.1", "station.example:8099", {}),
    ]:
        remote = TestClient(app, client=(ip, 5002), base_url="https://" + host, headers=headers)
        assert remote.get("/", follow_redirects=False).headers["location"] == "/login"
        assert remote.get("/web/accounts").status_code == 401
        assert remote.get("/api/line/status").status_code == 401
        with pytest.raises(WebSocketDisconnect):
            with remote.websocket_connect("wss://" + host + "/ws/logs", headers={"Origin": "https://" + host}):
                pytest.fail("Unexpected access to logs")


def test_web_entry_and_permissions_are_independent_of_mobile_ui(station_web, monitor):
    app, accounts, _ = monitor
    web = TestClient(app, base_url="https://station", headers={"X-Station": "web", "Origin": "https://station"})
    assert web.get("/").url.path == "/login"
    login = web.get("/console")
    assert login.url.path == "/login" and login.url.params["next"] == "/console"
    assert 'id="root"' in login.text and "monitor.js" not in login.text
    assert "monitor.js" in web.get("/mobile/").text
    for asset in re.findall(r'(?:src|href)="(/assets/[^"]+)"', login.text):
        assert web.get(asset).is_success
    for name, role in [("reader", "viewer"), ("lead", "manager"), ("owner", "admin")]:
        accounts.save(name, role, "temporary test only")
        credentials = {"name": name, "password": "temporary test only"}
        assert web.post("/web/login", headers={"Origin": "https://other"}, json=credentials).status_code == 403
        assert web.post("/web/login", json=credentials).json()["role"] == role
        assert web.get("/web/me").json()["name"] == name
        assert web.get("/web/history").json()["items"] == []
        assert web.get("/").url.path == ("/account" if role == "viewer" else "/")
        assert web.get("/console").status_code == (200 if role == "admin" else 403)
        assert web.get("/web/accounts").status_code == (200 if role == "admin" else 403)
        assert web.post("/web/logout").is_success
        assert web.get("/web/me").status_code == 401


def test_mobile_qr_points_to_monitor(monkeypatch, monitor):
    url = "https://192.168.1.20:8099/mobile/"
    monkeypatch.setattr(mobile_view, "mobile_urls", lambda port: [url])
    pc = client(monitor[0],"127.0.0.1")
    html = pc.get("/mobile/connect").text
    png = base64.b64decode(re.search('base64,([^"]+)', html)[1])
    image = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_GRAYSCALE)
    assert cv2.QRCodeDetector().detectAndDecode(image)[0] == url


@pytest.mark.parametrize("legacy", [False, True])
def test_initial_accounts_once(tmp_path, legacy):
    accounts = Accounts(tmp_path)
    if legacy:
        with sqlite3.connect(accounts.file) as db:
            db.execute("INSERT INTO users VALUES('existing','operator',?,?)",
                       (bytes(16), password_hash("keep this secret", bytes(16))))
        old = accounts.login("existing", "keep this secret", "local")
    handoff = accounts.provision()
    assert Counter(dict(accounts.list_users()).values()) == {"admin": 3, "manager": 2, "viewer": 6}
    if legacy:
        assert accounts.user(old) is None
        assert accounts.user(accounts.login("existing", "keep this secret", "local"))["role"] == "manager"
    rows = [line.split("\t") for line in handoff.read_text(encoding="utf-8-sig").splitlines() if "\t" in line]
    assert len(set(row[2] for row in rows)) == len(rows) == 11 - int(legacy)
    assert accounts.provision() is None
    accounts.save("nhanvien01", "disabled", "")
    assert accounts.provision() is None
    assert dict(accounts.list_users())["nhanvien01"] == "disabled"


def test_authorization_matrix_and_session_revocation(monitor):
    _, accounts, store = monitor
    # A stand-in records every request reaching the device layer, including invalid routes.
    calls = []

    async def fake(scope, receive, send):
        calls.append(scope["path"])
        await mobile_view.JSONResponse({"ok": True})(scope, receive, send)

    service = mobile_view.mobile_app(fake, lambda: {}, 8099, accounts=accounts, history=store)
    endpoints = service, accounts, store
    viewer = signed(endpoints, "reader", "viewer")
    manager = signed(endpoints, "lead", "manager")
    admin = signed(endpoints, "owner", "admin")
    origin = {"Origin":"https://station"}
    for path in ["/api/arm/servo", "/api/arm/gripper", "/api/serial/command", "/api/line/grip/save_open",
                 "/api/teach/reference", "/api/pick/setup", "/api/new-function"]:
        for account in (viewer, manager):
            assert account.post(path, headers=origin).status_code == 403
    for account in (viewer, manager):
        assert account.get("/console").status_code == 403
        assert account.get("/mobile/accounts").status_code == 403
        assert account.post("/mobile/accounts", json={"name":"reader", "role":"admin",
                            "password":"a new password"}).status_code == 403
    for path in mobile_view.MANAGER_COMMANDS:
        assert viewer.post(path, headers=origin).status_code == 403
        assert manager.post(path, headers={"Origin":"https://elsewhere"}).status_code == 403
    assert viewer.get("/api/line/status").status_code == 403
    assert manager.post("/api/line/start?mode=train", headers=origin).status_code == 403
    assert calls == []
    for path in mobile_view.MANAGER_COMMANDS:
        assert manager.post(path, headers=origin).is_success
    for path in ["/", "/api/line/status", "/api/line/readiness", "/api/cam/1/stream",
                 "/api/train-tay/history/auto-" + "a"*32 + "/alignment",
                 "/api/train-tay/history/auto-" + "a"*32 + "/image"]:
        assert manager.get(path).is_success
    assert admin.get("/console").is_success
    assert admin.post("/api/serial/command", headers=origin).is_success
    assert all(set(row) == {"name", "role"} for row in admin.get("/mobile/accounts").json())
    assert admin.post("/mobile/accounts", json={"name":"lead","role":"disabled"}).is_success
    assert manager.post("/api/line/start", headers=origin).status_code == 401
    assert admin.post("/mobile/accounts", json={"name":"OWNER","role":"disabled"}).status_code == 400
    with pytest.raises(ValueError):
        accounts.save("owner", "disabled", "")
    assert viewer.post("/mobile/password", json={"current":"wrong","password":"a new password"}).status_code == 400
    assert viewer.post("/mobile/password", json={"current":"temporary test only",
                       "password":"a new password","role":"admin"}).is_success
    assert viewer.get("/mobile/me").status_code == 401
    assert viewer.post("/mobile/login",json={"name":"reader","password":"a new password"}).json()["role"] == "viewer"


def test_manager_cannot_adjust_angles_or_bypass_motion_interlocks(monitor, monkeypatch):
    uart = server.SerialManager()
    uart.belt_state = "RUNNING"
    uart.connected = True
    uart.send = Mock()
    monkeypatch.setattr(server, "serial_mgr", uart)
    manager = signed(monitor)
    manager.headers["Origin"] = "https://station"
    assert manager.post("/api/line/review-continue", json={"rating":"needs_tune","delta":[1,0,0,0]}).status_code == 403
    for path in ["/api/line/grip/open", "/api/line/grip/close", "/api/arm/home"]:
        assert manager.post(path).status_code == 409
    uart.send.assert_not_called()


def test_app_login_is_separate_from_browser_and_keeps_roles(monitor, monkeypatch):
    service, accounts, _ = monitor
    phone = signed(monitor, "boss", "admin")
    assert phone.get("/mobile/station").json() == {"service": "httm-station", "version": 1}
    phone.headers["X-Station"] = "app"
    assert phone.get("/mobile/status").status_code == 401  # Ignore existing browser cookie.
    accounts.save("lead", "manager", "temporary test only")
    credentials = {"name": "lead", "password": "temporary test only"}
    assert phone.post("/mobile/login", headers={"Origin":"https://other"}, json=credentials).status_code == 403
    response = phone.post("/mobile/login", json=credentials)
    assert "set-cookie" not in response.headers
    phone.headers["Authorization"] = "Bearer " + response.json()["token"]
    assert phone.get("/mobile/me").json() == {"name":"lead", "role":"manager"}
    assert phone.get("/mobile/accounts").status_code == 403
    assert phone.post("/api/serial/command").status_code == 403
    monkeypatch.setattr(server.dual_cam, "latest_frame", lambda slot: (b"jpeg" if slot == 0 else None, 0))
    assert phone.get("/api/line/frame/0").content == b"jpeg"
    assert phone.get("/api/line/frame/1").status_code == 409
    assert phone.post("/api/line/start?mode=train").status_code == 403
    assert phone.post("/mobile/logout").is_success
    assert phone.get("/mobile/me").status_code == 401
    accounts.save("lead", "viewer", "temporary test only")
    phone.headers["Authorization"] = "Bearer " + phone.post("/mobile/login", json=credentials).json()["token"]
    assert phone.get("/api/line/frame/0").content == b"jpeg"
    for path in ["/api/line/status", "/api/line/readiness", "/api/cam/0/stream", "/api/line/frame/2"]:
        assert phone.get(path).status_code == 403
    assert phone.post("/api/line/start").status_code == 403
    assert phone.get("/mobile/status").is_success
    accounts.save("lead", "disabled", "")
    assert phone.get("/mobile/status").status_code == 401
    assert phone.get("/api/line/frame/0").status_code == 401


def test_mobile_counts_deduplicates_and_limits_history(monkeypatch, monitor):
    scan = BatchScan(None, lambda msg: None)
    monkeypatch.setattr(server, "batch_scan", scan)
    uart = server.SerialManager()
    uart.belt_state = "RUNNING"
    monkeypatch.setattr(server, "serial_mgr", uart)
    now = time.time()
    for i in range(55):
        parcel = dict(binding_state="locked", zone="NAM", tracking_code=str(i),
                      shipment={"recipient_name": "Private"})
        scan.record(dict(frame_size=(1, 1), objects=[parcel, parcel]), now)
    scan.record(dict(frame_size=(1, 1), objects=[dict(binding_state="damaged", track_id=99)]), now)
    response = signed(monitor).get("/mobile/status")
    assert response.headers["cache-control"] == "no-store"
    data = response.json()
    assert data["belt"] == "UNKNOWN"
    assert data["counts"] == {"BAC": 0, "TRUNG": 0, "NAM": 55, "ERROR": 1}
    assert len(data["recent"]) == 50
    assert data["recent"][0] == dict(number=56, code=None, zone="ERROR", at=now)
    assert "Private" not in response.text


def test_mobile_authentication_and_role_checks(monitor):
    app, accounts, history = monitor
    history.scan("parcel", time.time(), "abc", "ERROR", "DAMAGED", "DAMAGED", b"jpeg")
    assert TestClient(app).get("/mobile/status").status_code == 403
    phone = client(app)
    for url in ("status", "history", "history/1", "history/1/photo"):
        assert phone.get("/mobile/"+url).status_code == 401
    phone = signed(monitor, "reader", "viewer")
    assert phone.get("/mobile/history").json()["items"][0]["code"] == "abc"
    assert phone.get("/mobile/history/1/photo").status_code == 403
    assert phone.patch("/mobile/history/1/resolve",json=dict(version=0,zone="BAC")).status_code == 403
    assert phone.post("/mobile/rescan").status_code == 403
    assert phone.post("/mobile/logout", headers={"Origin":"https://different.test"}).status_code == 403
    assert phone.post("/mobile/logout").is_success
    assert phone.get("/mobile/status").status_code == 401
    phone = signed(monitor)
    accounts.save("staff","disabled","")
    assert phone.get("/mobile/status").status_code == 401


def test_mobile_history_conflict_audit_and_restart(monitor):
    app, accounts, history = monitor
    at = 1735747200  # 1 January 2025 UTC
    for n in range(55):
        history.scan(str(n), at, str(n), "ERROR", "UNREADABLE", "UNREADABLE", b"jpeg")
    assert history.scan("0", at, "0", "ERROR", "UNREADABLE", "UNREADABLE", b"jpeg") == 1
    first, second = signed(monitor,"alice"), signed(monitor,"bob")
    page = first.get("/mobile/history").json()
    assert len(page["items"]) == 30 and page["next"] == 26
    assert len(first.get("/mobile/history?before=26").json()["items"]) == 25
    assert first.get("/mobile/history/1/photo").content == b"jpeg"
    def update(phone):
        return phone.patch("/mobile/history/1/resolve",json=dict(version=0, zone="BAC",code="NEW-A",note="Đọc lại"))
    with ThreadPoolExecutor(max_workers=2) as workers:
        responses = list(workers.map(update, [first, second]))
    assert sorted(r.status_code for r in responses) == [200,409]
    history = ParcelHistory(history.path)
    result = history.detail(1)
    assert result["version"] == 1 and result["status"] == "RESOLVED"
    assert len(result["edits"]) == 1
    assert result["edits"][0]["username"] == ("alice" if responses[0].is_success else "bob")
    assert result["edits"][0]["old_code"] == "0"
    assert history.totals()["errors"] == 54
    assert len(history.records(search="new-a", zone="BAC", day=date(2025,1,1))["items"]) == 1
    assert not history.records(search="new-a", day=date(2025,1,3))["items"]


def test_mobile_real_labels_and_rescan(monitor):
    history = monitor[2]
    writer = EventWriter(history)
    scan = BatchScan(None, lambda msg:None)
    scan.persist = writer.submit
    phone = signed(monitor)
    try:
        for n in range(1,13):
            image = cv2.imread(str(Path(__file__).resolve().parents[2]/"qr"/f"{260100+n}.png"))
            parcel = decode_image(image)
            jpeg = cv2.imencode(".jpg", image)[1].tobytes()
            obj = dict(binding_state="locked", track_id=n, zone=parcel.zone, tracking_code=parcel.tracking_code)
            scan.record(dict(frame_size=(520,606),objects=[obj,obj]),time.time(),jpeg)
            resp = phone.post("/mobile/rescan", content=jpeg, headers={"Content-Type":"image/jpeg"})
            assert resp.json()["code"] == str(260100+n)
        assert scan.zone_counts == dict(BAC=3,TRUNG=3,NAM=4,ERROR=2)
    finally:
        writer.close()
    assert not writer.failed and len(history.records()["items"]) == 12
    assert history.totals()["errors"] == 2
    assert history.photo(12)==jpeg


def test_mobile_unreadable_retries_and_pick_results(monitor,monkeypatch):
    history = monitor[2]
    writer = EventWriter(history)
    scan = BatchScan(None, lambda msg:None)
    scan.persist = writer.submit
    scan.task = object()
    monkeypatch.setattr(server, "batch_scan",scan)
    monkeypatch.setattr(server, "event_writer",writer)
    monkeypatch.setattr(server, "auto_pick_slot",0)
    ctrl = server.PickController(lambda _:True,lambda:True,lambda:"usb",lambda:None)
    ctrl.event_sink = server.persist_pick
    try:
        for at in [1,1.2,2.1,3.4]:
            scan.record(dict(frame_size=(1,1),objects=[dict(track_id=5,binding_state="failed")]),at,b"photo")
        assert scan.count == 1
        scan.record(dict(frame_size=(1,1),objects=[dict(track_id=6,binding_state="locked",
                    tracking_code="X",zone="BAC")]),4,b"pic")
        ctrl.vision,ctrl.use_ir,ctrl.state = object(),True,"picking"
        ctrl.event_id = "attempt1"
        ctrl.event_sink("begin_pick","attempt1","X","BAC",4.2)
        ctrl.on_serial("SORT:DONE")
        ctrl.on_serial("SORT:DONE")
        ctrl.event_sink("begin_pick","attempt2","Y","BAC",4.3)
        ctrl.event_sink("end_pick","attempt2","failed",4.5)
    finally:
        writer.close()
    assert not writer.failed
    assert history.detail(1)["reason"] == "UNREADABLE" and history.photo(1)==b"photo"
    assert history.detail(2)["status"] == "SORTED"
    assert len(history.detail(2)["picks"]) == 1
    totals = history.totals()
    assert totals.pop("latest_error")["reason"] == "UNREADABLE"
    assert totals == dict(errors=1, attempts=2,completed=1,unlinked=0,pending=0)


def test_mobile_cert_ip_change_retains_ca(tmp_path,monkeypatch):
    from cryptography import x509
    from test_server.mobile_tls import certificate
    monkeypatch.delenv("HTTM_TLS_CERT",raising=False)
    monkeypatch.delenv("HTTM_TLS_KEY",raising=False)
    for address in ("192.168.0.9","192.168.0.20"):
        cert, _ = certificate([address],tmp_path)
        root = x509.load_der_x509_certificate((tmp_path/"station-ca.cer").read_bytes())
        if address.endswith("9"):
            original = root
        assert root == original
        leaf = x509.load_pem_x509_certificate(Path(cert).read_bytes())
        leaf.verify_directly_issued_by(root)
        names = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        assert address in [str(ip) for ip in names.get_values_for_type(x509.IPAddress)]



def test_late_read_reuses_event_without_overwriting_operator(monitor):
    history = monitor[2]
    scan = BatchScan(None, lambda msg:None)
    scan.persist = lambda action,*args: getattr(history, action)(*args)
    def frame(state, ts, track, **kw):
        scan.record(dict(frame_size=(1,1),objects=[dict(track_id=track,binding_state=state,**kw)]), ts, b"jpg")
    frame("failed",1,7)
    frame("failed",2.1,7)
    frame("locked",2.5,7,tracking_code="X",zone="NAM")
    assert scan.count == 1 and scan.zone_counts["NAM"] == 1 and scan.zone_counts["ERROR"] == 0
    assert history.detail(1)["code"] == "X"
    assert history.detail(1)["edits"][0]["method"] == "automatic"
    frame("failed",4,9)
    frame("failed",5.1,9)
    history.resolve(2,"staff",0,"BAC","MANUAL","manual","")
    frame("locked",5.5,9,tracking_code="Y",zone="NAM")
    assert history.detail(2)["code"] == "MANUAL"
    assert len(history.records()["items"]) == 2



def test_box_mode_and_advisor_respect_station_permissions(monitor, monkeypatch):
    sender = Mock()
    monkeypatch.setattr(server.serial_mgr, "send", sender)
    origin = {"Origin": "https://station", "X-HTTM-Advisor": "1"}
    manager = signed(monitor, "leader", "manager")
    admin = signed(monitor, "owner", "admin")
    assert manager.post("/api/line/start?mode=box", headers=origin).status_code == 403
    assert manager.get("/api/line/anchors").status_code == 403
    assert manager.get("/api/line/advisor").status_code == 403
    assert admin.get("/api/line/advisor").is_success
    assert admin.post("/api/line/advisor", headers=origin).status_code == 403
    assert admin.post("/api/line/start?mode=box&slot=1", headers=origin).status_code == 409
    sender.assert_not_called()


def test_authenticated_admin_box_readiness_matches_start(monitor, monkeypatch):
    from test_server.box_line import BoxLine, HOME
    from unittest.mock import AsyncMock

    uart = server.SerialManager()
    uart.connected, uart.protocol, uart.belt_state = True, 2, "STOPPED"
    uart.servo_pose_reported, uart.servo_angles = True, HOME
    uart._parse_rx("SENSOR_LEVEL:gpio=19,level=HIGH,active=0,role=infeed,ir_sort=1")
    uart.send = Mock()
    camera = server.DualCameraManager()
    camera.uids[0] = "usb"
    camera.latest_jpeg[0] = b"preview"
    monkeypatch.setattr(server, "serial_mgr", uart)
    monkeypatch.setattr(server, "dual_cam", camera)
    monkeypatch.setattr(server, "line_observe", AsyncMock())
    monkeypatch.setattr(server, "pick_controller", server.PickController(uart.send, lambda: True, lambda: "usb", lambda: None))
    monkeypatch.setattr(server.pick_controller, "start", Mock())
    points = [dict(id=str(i), center_px=center, pose=[yaw, 13, 15, 139, 90, 90],
                   trial=dict(source="manual_box", lift_observed=True, open_angle=55,
                              lift_pose=[yaw, 17, 20, 136, 90, 90]))
              for i, (center, yaw) in enumerate([([316, 153], 77), ([354, 151], 80), ([349, 166], 80)])]
    def config(slot, **options):
        assert slot == 0
        return BoxLine("usb", {"camera": "usb"}, points, server.execute_box, **options)
    monkeypatch.setattr(server, "box_config", config)
    admin = signed(monitor, "owner", "admin")
    camera.last_frame_ts[0] = time.time()
    params = {"slot": 0, "mode": "box", "lift_qr": "fallback"}
    result = admin.get("/api/line/readiness", params=params).json()
    assert result["ready"] and result["continuous"] and result["allow_err_bin"]
    assert admin.post("/api/line/start", params=params, headers={
        "Origin": "https://station", "X-HTTM-Advisor": "1"}).is_success
    vision, = server.pick_controller.start.call_args.args
    assert vision.lift_qr == result["lift_qr"] and vision.consult is None
    uart.send.assert_not_called()
