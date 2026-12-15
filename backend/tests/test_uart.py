import queue
import sys
import threading
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api import routes
from app.db.database import DEFAULT_ZONE_TRAJECTORIES, build_engine, get_db, init_db
from app.db.models import ZoneTrajectory
from app.hardware import serial_transport
from app.hardware.esp32_serial import ESP32SerialClient
from app.main import app


class Wire:
    def __init__(self):
        self.handle = None
        self.commands = []

    def open(self, *args):
        self.handle = object()

    def close(self):
        self.handle = None

    def write(self, command):
        assert self.handle is not None
        self.commands.append(command)


def synchronized_device():
    client = ESP32SerialClient("COM9", mock_mode=False)
    wire = Wire()
    client._transport = wire
    assert client.connect()
    assert not client.ready
    client.service()
    assert wire.commands == ["STOP", "PING", "PROTO?", "BELT:STATUS", "GETPOS"]
    for line in ("PONG", "PROTO:2", "BELT_STATUS:state=STOPPED", "POS_CURRENT:77,77,100,78,90,90"):
        client._receive_line(wire.handle, line)
    assert not client.ready
    client.service()
    assert "LINK:PING" in wire.commands
    client._receive_line(wire.handle, "LINK:PONG")
    assert client.ready
    return client, wire


def test_uart_assembles_partial_lines_and_releases_port_on_loss(monkeypatch):
    received, errors, settings = [], [], {}
    loss = threading.Event()
    chunks = queue.Queue()

    class Port:
        def __init__(self, **kwargs):
            settings.update(kwargs)

        def open(self):
            assert not self.dtr and not self.rts

        def read_until(self, *, size):
            chunk = chunks.get(timeout=5)
            if isinstance(chunk, Exception):
                raise chunk
            return chunk

        def close(self):
            settings["closed"] = True

    def lost(error):
        errors.append(str(error))
        loss.set()

    monkeypatch.setattr(serial_transport.serial, "Serial", Port)
    transport = serial_transport.SerialTransport(lambda _, line: received.append(line), lost)
    transport.open("COM9", 115200, 0.5)
    for chunk in (b"PO", b"", b"NG\r\n", b"X" * 2048, b"STOP\n", b"READY\n", OSError("unplugged")):
        chunks.put(chunk)
    assert loss.wait(2)
    assert received == ["PONG", "READY"]
    assert errors == ["unplugged"]
    assert settings["closed"] and transport.handle is None
    assert settings["write_timeout"] == 0.5


def test_packet_timeout_stops_motion_and_requires_resynchronization():
    client, wire = synchronized_device()
    outcome = []
    command_id, reply = client.start_tracked_run("77,77,100,78,90,90", outcome.append)
    assert reply == "SENT"
    assert client.start_tracked_run("77,77,100,78,90,90", outcome.append) == (None, "ERROR:RUN_BUSY")
    client._pending_run.deadline = 0
    client.service()
    client.save_run_results()
    assert outcome == ["ERROR:ACK_TIMEOUT"]
    assert "STOP" in wire.commands[wire.commands.index(f"RUNID:{command_id}:77,77,100,78,90,90") + 1:]
    assert not client.ready
    client._receive_line(wire.handle, f"ACK:{command_id}")
    client._receive_line(wire.handle, f"DONE:{command_id}")
    client.save_run_results()
    assert outcome == ["ERROR:ACK_TIMEOUT"]


def test_parcel_requires_matching_ack_and_done_and_cable_loss_is_not_replayed(tmp_path, monkeypatch):
    client, wire = synchronized_device()
    monkeypatch.setattr(routes, "esp32_client", client)
    engine = build_engine(f"sqlite:///{tmp_path / 'uart.db'}")
    init_db(engine)
    with Session(engine) as db:
        for zone in ("BAC", "NAM"):
            db.get(ZoneTrajectory, zone).steps_payload = "77,77,100,78,90,90"
        db.commit()

    def test_database():
        with Session(engine) as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, test_database)
    http = TestClient(app)

    def submit(payload):
        response = http.post("/api/parcels/decode-text", json={"raw_text": payload})
        assert response.status_code == 200
        result = response.json()
        assert result["parcel"]["status"] == "PENDING_SORT"
        assert result["robot_reply"] == "SENT"
        return result["parcel"]["id"], result["robot_command_id"]

    def status(parcel_id):
        return http.get(f"/api/parcels/{parcel_id}").json()["status"]

    first, command_id = submit("BAC-123")
    for line in (f"DONE:{command_id}", f"ACK:{command_id}", "DONE", "DONE:other"):
        client._receive_line(wire.handle, line)
    client.save_run_results()
    assert status(first) == "PENDING_SORT"
    client._receive_line(wire.handle, f"DONE:{command_id}")
    client.save_run_results()
    assert status(first) == "SORTED"

    second, command_id = submit("NAM-321")
    client._receive_line(wire.handle, f"ACK:{command_id}")
    old_handle = wire.handle
    wire.close()
    client._link_lost(OSError("unplugged"))
    client.save_run_results()
    assert status(second) == "MANUAL_REVIEW"
    assert client.connect()
    client.service()
    client._receive_line(old_handle, f"DONE:{command_id}")
    assert not client.ready and status(second) == "MANUAL_REVIEW"
    assert sum(command.startswith(f"RUNID:{command_id}:") for command in wire.commands) == 1


def test_real_robot_refuses_untaught_default_trajectories(tmp_path, monkeypatch):
    client, wire = synchronized_device()
    monkeypatch.setattr(routes, "esp32_client", client)
    engine = build_engine(f"sqlite:///{tmp_path / 'untaught.db'}")
    init_db(engine)

    def test_database():
        with Session(engine) as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, test_database)
    http = TestClient(app)
    for payload, zone in (("BAC-1", "BAC"), ("DN-1", "TRUNG"), ("HCM-1", "NAM"), ("UNKNOWN-1", "ERROR")):
        assert zone in DEFAULT_ZONE_TRAJECTORIES
        result = http.post("/api/parcels/decode-text", json={"raw_text": payload}).json()
        assert result["parcel"]["zone"] == zone
        assert result["parcel"]["status"] == "MANUAL_REVIEW"
        assert not result["robot_dispatched"] and result["robot_command_id"] is None
        assert result["robot_reply"].startswith(f"ERROR:TRAJECTORY_NOT_TAUGHT: Khay {zone}")
    assert not any(command.startswith("RUN") for command in wire.commands)

    with Session(engine) as db:
        db.get(ZoneTrajectory, "BAC").steps_payload = "77,77,100,78,90,90"
        db.commit()
    assert http.post("/api/parcels/decode-text", json={"raw_text": "BAC-2"}).json()["robot_reply"] == "SENT"
