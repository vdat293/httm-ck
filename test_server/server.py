"""Temporary Test Web Server for 2 USB Cameras + ESP32-S3 Serial Logs & Emergency Controls.

Uses native macOS AVFoundation helper (`cam_capture --dual`) supporting both:
- Shared USB 2.0 Hub mode (alternating capture, ~1.2 FPS on both USB cameras simultaneously)
- Parallel mode (2 separate USB ports, 15-25 FPS on both USB cameras simultaneously)

Delete the `test_server/` folder after final integration.
"""

from __future__ import annotations

import asyncio
import base64
import glob
import json
import os
import struct
import subprocess
import sys
import threading
import tempfile
import time
import uuid
from collections import deque
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import serial
import serial.tools.list_ports
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel

BASE_DIR = Path(__file__).resolve().parent
CAM_HELPER = BASE_DIR / "cam_capture"
CAM_FRAME_TTL = 5.0

# Include the repository root when this file is run directly.
if not __package__:
    sys.path.insert(0, str(BASE_DIR.parent))

from backend.app.ai.decoder import decode_image_codes
from test_server.arm_kinematics import ArmGeometry, ArmSetup, GripRequest, JogRequest, JointJogRequest
from test_server.belt_detection import BeltVision
from test_server.pick_controller import PickController
from test_server.pick_samples import ROUTE_NAMES, SampleDraft, SampleMap, SamplePickVision, SampleStore
from test_server.picking import PickSetup, PickVision, decode_jpeg

PICK_SETUP_FILE = BASE_DIR / "pick_setup.json"
BELT_BACKGROUND_FILE = BASE_DIR / "belt_background.json"
ARM_SETUP_FILE = BASE_DIR / "arm_setup.json"
PICK_SAMPLE_DB = BASE_DIR / "pick_samples.sqlite3"
SAMPLE_DRAFT_TTL = 1800
sample_drafts: dict[str, SampleDraft] = {}


def detect_serial_ports() -> list[str]:
    ports = []
    for p in serial.tools.list_ports.comports():
        if "Bluetooth" in p.device or "debug-console" in p.device:
            continue
        ports.append(p.device)
    if not ports:
        ports = sorted(glob.glob("/dev/cu.usb*"))
    return ports


def pick_default_port() -> str:
    ports = detect_serial_ports()
    for p in ports:
        if "usbmodem" in p or "usbserial" in p:
            return p
    return ports[0] if ports else "/dev/cu.usbmodem55650573201"


def list_av_cameras() -> list[dict[str, Any]]:
    try:
        raw = subprocess.check_output([str(CAM_HELPER), "--list"], timeout=5)
        cams_list = json.loads(raw.decode("utf-8"))
        cams_list.sort(key=lambda c: (0 if c.get("is_usb") else 1, c.get("uid", "")))
        return cams_list
    except Exception:
        return []


class SerialManager:
    def __init__(self, baudrate: int = 115200) -> None:
        self.port: str = pick_default_port()
        self.baudrate: int = baudrate
        self.connected: bool = False
        self._ser: serial.Serial | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.logs: deque[dict[str, Any]] = deque(maxlen=400)
        self._ws_clients: set[WebSocket] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self.on_line = None
        self.taught_pose: asyncio.Future | None = None
        self.pose_command = ""
        self.pose_prefix = ""
        self.pose_expected: list[int] | None = None
        self.arm_capability = "waiting"
        self.arm_busy = False
        self.arm_stop_id = 0
        self.belt_state: str = "UNKNOWN"
        self.belt_rpm: float = 0.0
        self.belt_stalled: bool | None = None
        self.sensor_blocked: bool = False
        self.sensor_input: dict[str, Any] = {"status": "waiting"}
        self.last_ir_event: dict[str, Any] | None = None
        self.last_uart_report = 0.0
        self.initial_stop_pending = False
        self._previous_reports = {}
        self.servo_angles: list[int] = [77, 77, 100, 78, 90, 90]
        self.servo_pose_reported = False

    def set_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def _push_log(self, direction: str, msg: str) -> None:
        entry = {
            "ts": time.strftime("%H:%M:%S"),
            "epoch": time.time(),
            "dir": direction,
            "msg": msg,
        }
        self.logs.append(entry)
        if self._loop and self._ws_clients:
            asyncio.run_coroutine_threadsafe(self._broadcast(entry), self._loop)

    async def _broadcast(self, entry: dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        for ws in list(self._ws_clients):
            try:
                await ws.send_json({"type": "log", "data": entry, "status": self.status()})
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._ws_clients.discard(ws)

    def connect(self, port: str | None = None) -> tuple[bool, str]:
        self.disconnect()
        if port:
            self.port = port
        with self._lock:
            try:
                port_handle = serial.Serial(baudrate=self.baudrate, timeout=0.5, write_timeout=0.5)
                port_handle.port = self.port
                port_handle.dtr = False
                port_handle.rts = False
                port_handle.open()
                self._ser = port_handle
                self.connected = True
                self.initial_stop_pending = True
                self._stop.clear()
                self._thread = threading.Thread(target=self._read_loop, args=(self._ser,), daemon=True)
                self._thread.start()
                self._push_log("SYS", f"Connected to {self.port} @ {self.baudrate}")
                return True, f"Connected to {self.port}"
            except Exception as exc:
                self.connected = False
                self._ser = None
                self._push_log("ERR", f"Failed to open {self.port}: {exc}")
                return False, str(exc)

    def disconnect(self) -> None:
        self._stop.set()
        with self._lock:
            if self._ser is not None:
                try:
                    self._ser.close()
                except Exception:
                    pass
                self._ser = None
            if self.connected:
                self._push_log("SYS", f"Disconnected from {self.port}")
            self.connected = False
            self.belt_state = "UNKNOWN"
            self.belt_rpm = 0.0
            self.belt_stalled = None
            self.sensor_blocked = False
            self.sensor_input = {"status": "waiting"}
            self.last_ir_event = None
            self.last_uart_report = 0.0
            self.initial_stop_pending = False
            self.arm_capability = "waiting"
            self.servo_pose_reported = False
            self._previous_reports.clear()

    def send(self, cmd: str, *, log: bool = True) -> bool:
        cmd = cmd.strip()
        if not cmd:
            return False
        with self._lock:
            if not self.connected or self._ser is None:
                self._push_log("ERR", f"Cannot send '{cmd}': ESP32 not connected")
                return False
            try:
                self._ser.write((cmd + "\n").encode("utf-8"))
                if log:
                    self._push_log("TX", cmd)
                return True
            except Exception as exc:
                self._push_log("ERR", f"Serial write error: {exc}")
                return False

    def _read_loop(self, ser) -> None:
        while not self._stop.is_set() and self._ser is ser:
            try:
                raw = ser.readline()
                if not raw:
                    continue
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                if self._ser is not ser:
                    break
                self._parse_rx(line)
                report = line.partition(":")[0]
                if report not in {"BELT_STATUS", "SENSOR_LEVEL"} or self._previous_reports.get(report) != line:
                    self._push_log("RX", line)
                if report in {"BELT_STATUS", "SENSOR_LEVEL"}:
                    self._previous_reports[report] = line
                if self._loop and self.on_line:
                    self._loop.call_soon_threadsafe(self._deliver_line, ser, line)
            except Exception as exc:
                if not self._stop.is_set() and self._ser is ser:
                    self._push_log("ERR", f"Serial read error: {exc}")
                    self.connected = False
                break

    def _deliver_line(self, ser, line: str) -> None:
        if self._ser is not ser:
            return
        if self.taught_pose and not self.taught_pose.done():
            if line in {"READY", "LOG:EMERGENCY_STOP"}:
                self.interrupt_arm()
            elif line == "ERROR:UNKNOWN_CMD:" + self.pose_command:
                self.taught_pose.set_exception(ValueError("Firmware hiện tại chưa hỗ trợ lệnh này."))
            elif self.pose_command.startswith(("ARM:MOVE:", "SERVO:")) and line.startswith("ERROR:ARM_"):
                message = {
                    "ERROR:ARM_PWM_WRITE": "ESP32 không ghi được PWM tới PCA9685.",
                    "ERROR:ARM_PWM_NOT_READY": "ESP32 chưa khởi tạo được PCA9685.",
                }.get(line, f"ESP32 từ chối di chuyển ({line}).")
                self.taught_pose.set_exception(ValueError(message))
            elif line.startswith(self.pose_prefix):
                try:
                    pose = [int(angle) for angle in line.removeprefix(self.pose_prefix).split(",")]
                    if (len(pose) == 6 and all(0 <= angle <= 180 for angle in pose)
                            and (self.pose_expected is None or pose == self.pose_expected)):
                        self.taught_pose.set_result(pose)
                except ValueError:
                    pass
        self.on_line(line)

    def interrupt_arm(self):
        self.arm_stop_id += 1
        if self.taught_pose and not self.taught_pose.done():
            self.taught_pose.set_exception(ValueError("Lệnh dừng đã ngắt thao tác cánh tay."))

    async def read_pose(self, command=None, prefix=None, expected=None) -> list[int]:
        if self.taught_pose is not None:
            raise ValueError("Đang đọc một tư thế khác.")
        if command is None:
            command, prefix = ("ARM:POSE", "ARM:POSE:") if self.arm_capability == "ready" else ("GETPOS", "POS_CURRENT:")
        elif prefix is None:
            prefix = "POS_CURRENT:"
        self.pose_command, self.pose_prefix, self.pose_expected = command, prefix, expected
        self.taught_pose = asyncio.get_running_loop().create_future()
        try:
            if not self.send(command):
                raise ValueError("ESP32 chưa kết nối.")
            return await asyncio.wait_for(self.taught_pose, timeout=4)
        except TimeoutError as exc:
            raise ValueError("ESP32 chưa trả tư thế. Kiểm tra phiên bản firmware.") from exc
        finally:
            self.taught_pose = None
            self.pose_command, self.pose_prefix, self.pose_expected = "", "", None

    def _parse_rx(self, line: str) -> None:
        now = time.time()
        if line in {"READY", "PONG"} or line.startswith(("BELT_STATUS:", "SENSOR:", "SENSOR_LEVEL:", "POS_CURRENT:")):
            self.last_uart_report = now
        if line == "SENSOR:BLOCK":
            self.sensor_blocked = True
            self.last_ir_event = {"blocked": True, "at": now}
        elif line == "SORT:HELD_CAMERA":
            self.belt_state = "STOPPED"
        elif line in {"SORT:READY", "SORT:DONE"}:
            self.belt_state = "RUNNING"
            self.sensor_blocked = False
        elif line == "LOG:EMERGENCY_STOP" or line == "ERROR:SORT_LINK_LOST":
            self.belt_state = "STOPPED"
            self.belt_rpm = 0.0
        elif line == "SENSOR:CLEAR":
            self.sensor_blocked = False
            self.last_ir_event = {"blocked": False, "at": now}
        elif line == "ERROR:UNKNOWN_CMD:SENSOR:STATUS":
            self.sensor_input = {"status": "unsupported"}
        elif line == "ARM:CAPS:XYZ1":
            self.arm_capability = "ready"
        elif line == "ERROR:UNKNOWN_CMD:ARM:CAPS":
            self.arm_capability = "unsupported"
        elif line == "ERROR:BELT_STALL":
            self.belt_stalled = True
        elif line.startswith("SENSOR_LEVEL:"):
            fields = dict(item.split("=", 1) for item in line.split(":", 1)[1].split(",") if "=" in item)
            if fields.get("level") in {"HIGH", "LOW"} and fields.get("active") in {"0", "1"}:
                self.sensor_input = {
                    "status": "ready", "level": fields["level"], "active": fields["active"] == "1",
                    "gpio": fields.get("gpio"), "role": fields.get("role"), "at": now,
                }
        elif line.startswith("BELT_STATUS:"):
            for kv in line.split(":", 1)[1].split(","):
                if "=" in kv:
                    k, v = kv.split("=", 1)
                    if k.strip() == "state":
                        self.belt_state = v.strip()
                        if self.belt_state == "STOPPED":
                            self.initial_stop_pending = False
                    elif k.strip() == "rpm":
                        try:
                            self.belt_rpm = float(v.strip())
                        except ValueError:
                            pass
                    elif k.strip() == "stalled" and v.strip() in {"0", "1"}:
                        self.belt_stalled = v.strip() == "1"
        elif line.startswith(("POS_CURRENT:", "ARM:POSE:", "ARM:DONE:")):
            parts = line.rsplit(":", 1)[1].split(",")
            if len(parts) == 6:
                try:
                    angles = [int(float(x)) for x in parts]
                    if all(0 <= angle <= 180 for angle in angles):
                        self.servo_angles = angles
                        self.servo_pose_reported = True
                except ValueError:
                    pass

    def status(self) -> dict[str, Any]:
        return {
            "connected": self.connected,
            "port": self.port,
            "baudrate": self.baudrate,
            "available_ports": detect_serial_ports(),
            "belt_state": self.belt_state,
            "belt_rpm": self.belt_rpm,
            "belt_stalled": self.belt_stalled,
            "sensor_blocked": self.sensor_blocked,
            "sensor_input": self.sensor_input,
            "last_ir_event": self.last_ir_event,
            "uart_live": self.connected and time.time() - self.last_uart_report < 5,
            "servo_angles": self.servo_angles,
            "servo_pose_reported": self.servo_pose_reported,
            "arm_capability": self.arm_capability,
        }


class DualCameraManager:
    """Manages 2 AVFoundation cameras via a single `cam_capture --dual` subprocess."""

    def __init__(self) -> None:
        self.uids: list[str] = ["", ""]
        self.labels: list[str] = ["", ""]
        self.parallel: bool = False  # False = Shared USB 2.0 Hub alternating mode
        self.latest_jpeg: list[bytes | None] = [None, None]
        self.frame_counts: list[int] = [0, 0]
        self.fps: list[float] = [0.0, 0.0]
        self.last_frame_ts: list[float] = [0.0, 0.0]
        self.last_error: str = ""
        self._conds = [threading.Condition(), threading.Condition()]
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def start(self, uid0: str | None = None, uid1: str | None = None, parallel: bool | None = None) -> None:
        self.stop()
        if uid0 is not None:
            self.uids[0] = uid0
        if uid1 is not None:
            self.uids[1] = uid1
        if parallel is not None:
            self.parallel = parallel
        elif not self.uids[0] or not self.uids[1]:
            # Nếu chỉ bật 1 cam thì luôn chạy parallel để đạt full FPS
            self.parallel = True

        for slot, condition in enumerate(self._conds):
            with condition:
                self.latest_jpeg[slot] = None
                self.frame_counts[slot] = 0
                self.fps[slot] = 0.0
                self.last_frame_ts[slot] = 0.0
        self.last_error = ""
        if not self.uids[0] and not self.uids[1]:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run_proc, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def _run_proc(self) -> None:
        cmd = [str(CAM_HELPER), "--dual", self.uids[0], self.uids[1]]
        if self.parallel:
            cmd.append("--parallel")
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
            )
        except Exception as exc:
            self.last_error = f"Cannot start cam_capture: {exc}"
            return

        with self._lock:
            self._proc = proc

        stdout = proc.stdout
        assert stdout is not None
        win_t0 = [time.time(), time.time()]
        win_f = [0, 0]

        try:
            while not self._stop.is_set():
                hdr = self._read_exact(stdout, 5)
                if not hdr:
                    break
                slot, length = struct.unpack(">BI", hdr)
                if slot not in (0, 1) or length == 0 or length > 10_000_000:
                    continue
                payload = self._read_exact(stdout, length)
                if not payload:
                    break
                now = time.time()
                with self._conds[slot]:
                    if self._stop.is_set() or proc is not self._proc:
                        break
                    self.latest_jpeg[slot] = payload
                    self.frame_counts[slot] += 1
                    self.last_frame_ts[slot] = now
                    self._conds[slot].notify_all()
                win_f[slot] += 1
                if now - win_t0[slot] >= 2.0:
                    self.fps[slot] = round(win_f[slot] / (now - win_t0[slot]), 1)
                    win_f[slot] = 0
                    win_t0[slot] = now
        except Exception as exc:
            if not self._stop.is_set():
                self.last_error = str(exc)
        finally:
            if proc.poll() is None:
                proc.terminate()

    @staticmethod
    def _read_exact(stream: Any, n: int) -> bytes | None:
        chunks = []
        rem = n
        while rem > 0:
            data = stream.read(rem)
            if not data:
                return None
            chunks.append(data)
            rem -= len(data)
        return b"".join(chunks)

    def placeholder_jpeg(self, slot: int) -> bytes:
        img = np.zeros((360, 640, 3), dtype=np.uint8)
        img[:] = (24, 28, 36)
        cv2.putText(
            img,
            f"CAMERA {slot + 1} ({self.uids[slot] or 'NONE'})",
            (36, 155),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.7,
            (80, 140, 255),
            2,
        )
        cv2.putText(
            img,
            (self.last_error or "Starting USB camera...")[:62],
            (36, 198),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            (180, 195, 215),
            1,
        )
        _, buf = cv2.imencode(".jpg", img)
        return buf.tobytes()

    def latest_frame(self, slot: int) -> tuple[bytes | None, float]:
        with self._conds[slot]:
            frame_time = self.last_frame_ts[slot]
            if time.time() - frame_time > CAM_FRAME_TTL:
                return None, frame_time
            return self.latest_jpeg[slot], frame_time

    def status_dict(self) -> dict[str, Any]:
        now = time.time()
        return {
            str(s): {
                "uid": self.uids[s],
                "label": self.labels[s],
                "active": self.latest_jpeg[s] is not None and (now - self.last_frame_ts[s] <= CAM_FRAME_TTL),
                "fps": self.fps[s],
                "frames": self.frame_counts[s],
                "error": self.last_error,
            }
            for s in (0, 1)
        }


serial_mgr = SerialManager()
dual_cam = DualCameraManager()
available_cameras: list[dict[str, Any]] = []
pick_controller = PickController(
    lambda cmd: serial_mgr.send(cmd), lambda: serial_mgr.connected,
    lambda: dual_cam.uids[0], lambda: dual_cam.latest_frame(0),
)


def pick_setup_from_disk() -> PickSetup | None:
    if not PICK_SETUP_FILE.exists():
        return None
    try:
        return PickSetup.model_validate_json(PICK_SETUP_FILE.read_bytes())
    except (ValueError, OSError) as exc:
        raise HTTPException(409, "Không đọc được cấu hình gắp đã lưu.") from exc


def require_manual():
    if pick_controller.active:
        raise HTTPException(409, "Dừng chế độ tự động trước khi chỉnh phần cứng hoặc camera.")
    if serial_mgr.arm_busy:
        raise HTTPException(409, "Đang chờ ESP32 xác nhận thao tác cánh tay.")


def handle_hardware_line(line: str):
    if line == "READY" and not pick_controller.active:
        serial_mgr.send("BELT:STOP")
    if line not in {"ERROR:UNKNOWN_CMD:SENSOR:STATUS", "ERROR:UNKNOWN_CMD:ARM:CAPS"}:
        pick_controller.on_serial(line)


async def poll_serial_status():
    while True:
        if serial_mgr.connected:
            if serial_mgr.initial_stop_pending:
                serial_mgr.send("BELT:STOP", log=False)
                await asyncio.sleep(0.35)
                continue
            serial_mgr.send("BELT:STATUS", log=False)
            if serial_mgr.sensor_input["status"] != "unsupported":
                serial_mgr.send("SENSOR:STATUS", log=False)
            if serial_mgr.arm_capability == "waiting":
                serial_mgr.send("ARM:CAPS", log=False)
            if not serial_mgr.servo_pose_reported and not serial_mgr.arm_busy:
                serial_mgr.send("GETPOS", log=False)
        await asyncio.sleep(1)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global available_cameras
    serial_mgr.set_loop(asyncio.get_running_loop())
    serial_mgr.on_line = handle_hardware_line
    if serial_mgr.connect()[0]:
        serial_mgr.send("BELT:STOP")
    available_cameras = list_av_cameras()
    usb_cams = [c for c in available_cameras if c.get("is_usb")]
    chosen = usb_cams[:1] if len(usb_cams) >= 1 else available_cameras[:1]
    uid0 = chosen[0]["uid"] if len(chosen) > 0 else ""
    if len(chosen) > 0:
        dual_cam.labels[0] = f"{chosen[0]['name']} ({chosen[0]['model']})"
    dual_cam.labels[1] = "OFF"
    # Chỉ bật 1 cam mặc định để đạt full FPS, không nghẽn Hub USB
    dual_cam.start(uid0=uid0, uid1="", parallel=True)
    telemetry = asyncio.create_task(poll_serial_status())
    try:
        yield
    finally:
        telemetry.cancel()
        if pick_controller.active:
            pick_controller.stop()
        serial_mgr.disconnect()
        dual_cam.stop()


app = FastAPI(title="Temporary Hardware Test Server", lifespan=lifespan)


class CommandReq(BaseModel):
    command: str


class ConnectReq(BaseModel):
    port: str


class CamSelectReq(BaseModel):
    uid: str


class CamModeReq(BaseModel):
    parallel: bool


class SpeedReq(BaseModel):
    speed_pct: int


class ServoReq(BaseModel):
    servo_id: int
    angle: int


class BeltBackgroundReq(BaseModel):
    points: list[tuple[float, float]] | None = None


@app.get("/", response_class=HTMLResponse)
async def index() -> HTMLResponse:
    return HTMLResponse(
        content=(BASE_DIR / "index.html").read_text(encoding="utf-8"),
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )


@app.get("/pick.js")
async def pick_script():
    return FileResponse(BASE_DIR / "pick.js", headers={"Cache-Control": "no-cache"})


@app.get("/arm.js")
async def arm_script():
    return FileResponse(BASE_DIR / "arm.js", headers={"Cache-Control": "no-cache"})


@app.get("/samples.js")
async def samples_script():
    return FileResponse(BASE_DIR / "samples.js", headers={"Cache-Control": "no-cache"})


@app.get("/api/status")
async def get_status():
    return {
        "serial": serial_mgr.status(),
        "pick": pick_controller.status(),
        "available_cameras": available_cameras,
        "cam_parallel_mode": dual_cam.parallel,
        "cameras": dual_cam.status_dict(),
        "logs": list(serial_mgr.logs)[-100:],
    }


@app.post("/api/cam/mode")
async def set_cam_mode(req: CamModeReq):
    require_manual()
    dual_cam.start(parallel=req.parallel)
    return {"ok": True, "parallel": dual_cam.parallel}


@app.post("/api/cam/{slot_id}/select")
async def select_cam(slot_id: int, req: CamSelectReq):
    require_manual()
    if slot_id not in (0, 1):
        return JSONResponse({"ok": False, "error": "Invalid camera slot"}, status_code=404)
    label = req.uid
    for c in available_cameras:
        if c["uid"] == req.uid:
            label = f"{c['name']} ({c['model']})"
            break
    dual_cam.labels[slot_id] = label
    if slot_id == 0:
        dual_cam.start(uid0=req.uid)
    else:
        dual_cam.start(uid1=req.uid)
    return {"ok": True, "slot": slot_id, "uid": req.uid}


@app.get("/api/cam/{slot_id}/scan")
def scan_camera(slot_id: int, after: float | None = None):
    if slot_id not in (0, 1):
        raise HTTPException(status_code=404, detail="Camera không tồn tại.")
    jpeg, frame_time = dual_cam.latest_frame(slot_id)
    if jpeg is None:
        return {"status": "offline"}
    if after == frame_time:
        return {"status": "unchanged"}

    image = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
    codes = [
        {
            "type": code.detect_method,
            "symbology": code.symbology,
            "payload": code.raw_payload,
            "payload_format": code.payload_format,
            "tracking_code": code.tracking_code,
            "zone": code.zone,
            "shipment": code.shipment_details(),
            "bbox": code.bbox,
        }
        for code in decode_image_codes(image)
    ]
    frame_size = [image.shape[1], image.shape[0]] if image is not None else None
    return {"status": "ready", "frame_time": frame_time, "frame_size": frame_size, "codes": codes}


@app.post("/api/serial/connect")
async def serial_connect(req: ConnectReq):
    require_manual()
    ok, msg = serial_mgr.connect(req.port)
    return {"ok": ok, "message": msg, "status": serial_mgr.status()}


@app.post("/api/serial/disconnect")
async def serial_disconnect():
    require_manual()
    serial_mgr.disconnect()
    return {"ok": True, "status": serial_mgr.status()}


@app.post("/api/serial/command")
async def serial_command(req: CommandReq):
    command = req.command.strip()
    if "\r" in command or "\n" in command or command.startswith(("SORT:", "ARM:MOVE:")):
        raise HTTPException(400, "Dùng bảng điều khiển tương ứng để gửi lệnh gắp hoặc di chuyển XYZ.")
    if command == "STOP":
        serial_mgr.interrupt_arm()
        ok = pick_controller.stop()
    else:
        if command not in {"PING", "GETPOS", "BELT:STATUS", "SENSOR:STATUS"}:
            require_manual()
        ok = serial_mgr.send(command)
    return {"ok": ok, "command": command}


@app.post("/api/system/start")
async def system_start():
    """Bật hệ thống: đưa cánh tay về HOME, reset trạng thái cảm biến và chạy băng chuyền."""
    require_manual()
    ok_home = serial_mgr.send("HOME")
    ok_rel = ok_home and serial_mgr.send("RELEASE_OBJECT")
    return {"ok": ok_home and ok_rel, "action": "SYSTEM_START"}


@app.post("/api/system/estop")
async def system_estop():
    """Dừng khẩn cấp: ngắt ngay băng chuyền và dừng chuỗi chuyển động cánh tay."""
    serial_mgr.interrupt_arm()
    ok = pick_controller.stop()
    return {"ok": ok, "action": "EMERGENCY_STOP"}


@app.post("/api/belt/start")
async def belt_start():
    require_manual()
    return {"ok": serial_mgr.send("BELT:START")}


@app.post("/api/belt/stop")
async def belt_stop():
    require_manual()
    return {"ok": serial_mgr.send("BELT:STOP")}


@app.post("/api/belt/dir/{direction}")
async def belt_dir(direction: str):
    require_manual()
    d = direction.upper()
    if d not in ("FWD", "REV"):
        return JSONResponse({"ok": False, "error": "Invalid direction"}, status_code=400)
    return {"ok": serial_mgr.send(f"BELT:DIR:{d}")}


@app.post("/api/belt/speed")
async def belt_speed(req: SpeedReq):
    require_manual()
    pct = max(0, min(100, req.speed_pct))
    return {"ok": serial_mgr.send(f"BELT:SPEED:{pct}")}


@app.post("/api/arm/home")
async def arm_home():
    require_manual()
    return {"ok": serial_mgr.send("HOME")}


@app.post("/api/arm/servo")
async def arm_servo(req: ServoReq):
    require_manual()
    return {"ok": serial_mgr.send(f"SERVO:{req.servo_id}:{req.angle}")}


def arm_setup_from_disk() -> ArmSetup:
    try:
        if ARM_SETUP_FILE.exists():
            return ArmSetup.model_validate_json(ARM_SETUP_FILE.read_bytes())
        taught = pick_setup_from_disk()
        if taught is not None:
            opened = taught.poses.get("transit")
            closed = taught.poses.get("closed")
            return ArmSetup(gripper_open=opened[5] if opened else None,
                            gripper_closed=closed[5] if closed and (not opened or opened[5] != closed[5]) else None)
        return ArmSetup()
    except (ValueError, OSError) as exc:
        raise HTTPException(409, "Không đọc được cấu hình điều khiển cánh tay.") from exc


def save_arm_setup(setup: ArmSetup):
    file = tempfile.NamedTemporaryFile(dir=ARM_SETUP_FILE.parent, delete=False)
    path = Path(file.name)
    try:
        with file:
            file.write(setup.model_dump_json().encode())
        path.replace(ARM_SETUP_FILE)
    finally:
        path.unlink(missing_ok=True)


@asynccontextmanager
async def arm_session():
    require_manual()
    if not serial_mgr.connected or serial_mgr.belt_state != "STOPPED":
        raise HTTPException(409, "Kết nối ESP32 và dừng băng chuyền trước khi chỉnh cánh tay.")
    serial_mgr.arm_busy = True
    try:
        yield serial_mgr.arm_stop_id
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    finally:
        serial_mgr.arm_busy = False


def check_arm_session(stop_id: int):
    if stop_id != serial_mgr.arm_stop_id or serial_mgr.belt_state != "STOPPED":
        raise ValueError("Trạng thái dừng đã thay đổi. Đọc lại vị trí trước khi di chuyển.")


@app.get("/api/arm/setup")
def get_arm_setup():
    return arm_setup_from_disk()


@app.post("/api/arm/geometry")
async def set_arm_geometry(geometry: ArmGeometry):
    require_manual()
    setup = arm_setup_from_disk()
    setup.geometry = geometry
    save_arm_setup(setup)
    return setup


@app.post("/api/arm/position")
async def arm_position():
    async with arm_session():
        pose = await serial_mgr.read_pose()
        geometry = arm_setup_from_disk().geometry
        return {"pose": pose, "xyz": geometry.forward(pose) if geometry else None}


@app.post("/api/arm/jog")
async def arm_jog(req: JogRequest):
    async with arm_session() as stop_id:
        geometry = arm_setup_from_disk().geometry
        if geometry is None:
            raise ValueError("Cần lưu kích thước và mốc khớp trước khi di chuyển XYZ.")
        if serial_mgr.arm_capability != "ready":
            raise ValueError("ESP32 chưa có firmware hỗ trợ di chuyển XYZ đồng bộ.")
        current = await serial_mgr.read_pose()
        target = req.destination(geometry.forward(current))
        pose, xyz = geometry.jog(current, target)
        check_arm_session(stop_id)
        if pose != current:
            command = "ARM:MOVE:" + ",".join(map(str, pose))
            try:
                await serial_mgr.read_pose(command, "ARM:DONE:", pose)
            except ValueError:
                serial_mgr.send("STOP")
                raise
        return {"pose": pose, "xyz": xyz}


@app.post("/api/arm/joint")
async def arm_joint(req: JointJogRequest):
    async with arm_session() as stop_id:
        current = await serial_mgr.read_pose()
        geometry = arm_setup_from_disk().geometry
        angle = current[req.joint] + req.delta
        limits = geometry.joints[req.joint] if geometry and req.joint < len(geometry.joints) else None
        minimum, maximum = (limits.minimum, limits.maximum) if limits else (0, 180)
        if not minimum <= angle <= maximum:
            raise ValueError(f"Khớp này chỉ nhận góc từ {minimum}° đến {maximum}°.")
        check_arm_session(stop_id)
        target = current.copy()
        target[req.joint] = angle
        try:
            pose = await serial_mgr.read_pose(f"SERVO:{req.joint}:{angle}", expected=target)
        except ValueError:
            serial_mgr.send("STOP")
            raise
        return {"pose": pose, "xyz": geometry.forward(pose) if geometry else None}


@app.post("/api/arm/gripper")
async def arm_gripper(req: GripRequest):
    async with arm_session() as stop_id:
        setup = arm_setup_from_disk()
        current = await serial_mgr.read_pose()
        check_arm_session(stop_id)
        if req.action.startswith("save_"):
            other = setup.gripper_closed if req.action == "save_open" else setup.gripper_open
            if current[5] == other:
                raise ValueError("Chỉnh kẹp sang góc khác trước khi lưu.")
            if req.action == "save_open":
                setup.gripper_open = current[5]
            else:
                setup.gripper_closed = current[5]
            save_arm_setup(setup)
        else:
            if req.action == "step":
                angle = current[5] + req.delta
                if not 0 <= angle <= 180:
                    raise ValueError("Servo kẹp đã chạm giới hạn góc lệnh.")
            else:
                angle = setup.gripper_open if req.action == "open" else setup.gripper_closed
                if angle is None:
                    raise ValueError("Dạy và lưu góc kẹp trước khi bấm nút.")
            if angle != current[5]:
                target = [*current[:5], angle]
                current = await serial_mgr.read_pose(f"SERVO:5:{angle}", expected=target)
        return {"pose": current, "setup": setup}


@app.get("/api/pick/setup")
def get_pick_setup():
    return pick_setup_from_disk()


@app.post("/api/pick/setup")
async def save_pick_setup(setup: PickSetup):
    require_manual()
    if setup.camera_uid != dual_cam.uids[0]:
        raise HTTPException(409, "Cấu hình phải dùng đúng thiết bị đang gán cho Camera 1.")
    file = tempfile.NamedTemporaryFile(dir=PICK_SETUP_FILE.parent, delete=False)
    temp_path = Path(file.name)
    try:
        with file:
            file.write(setup.model_dump_json().encode())
        temp_path.replace(PICK_SETUP_FILE)
    finally:
        temp_path.unlink(missing_ok=True)
    return {"ok": True, "motion_problem": setup.motion_problem()}


def pick_snapshot():
    uid = dual_cam.uids[0]
    jpeg, frame_time = dual_cam.latest_frame(0)
    if not uid or jpeg is None or time.time() - frame_time > 2:
        raise HTTPException(409, "Camera 1 chưa có khung hình mới.")
    image = decode_jpeg(jpeg)
    if image is None:
        raise HTTPException(409, "Không đọc được khung hình Camera 1.")
    return uid, jpeg, image


@lru_cache(maxsize=2)
def load_belt_background(path: Path, modified: int) -> tuple[str, list, BeltVision]:
    data = json.loads(path.read_bytes())
    image = decode_jpeg(base64.b64decode(data["jpeg"]))
    if image is None:
        raise ValueError("Không đọc được ảnh nền.")
    return data["camera_uid"], data["points"], BeltVision(image, data["points"])


def belt_background(uid: str) -> BeltVision | None:
    try:
        camera_uid, _, vision = load_belt_background(
            BELT_BACKGROUND_FILE, BELT_BACKGROUND_FILE.stat().st_mtime_ns,
        )
        return vision if camera_uid == uid else None
    except (OSError, ValueError, KeyError):
        return None


@app.post("/api/pick/background")
async def capture_belt_background(req: BeltBackgroundReq):
    require_manual()
    if serial_mgr.connected and serial_mgr.belt_state != "STOPPED":
        raise HTTPException(409, "Dừng băng chuyền và lấy vật ra trước khi chụp nền.")
    uid, jpeg, image = pick_snapshot()
    height, width = image.shape[:2]
    points = req.points
    if points is None:
        existing = belt_background(uid)
        if existing and existing.size == (width, height):
            _, points, _ = load_belt_background(BELT_BACKGROUND_FILE, BELT_BACKGROUND_FILE.stat().st_mtime_ns)
        else:
            points = [(0, 0), (width - 1, 0), (width - 1, height - 1), (0, height - 1)]
    try:
        BeltVision(image, points)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    data = {"camera_uid": uid, "points": points, "jpeg": base64.b64encode(jpeg).decode("ascii")}
    file = tempfile.NamedTemporaryFile(dir=BELT_BACKGROUND_FILE.parent, delete=False)
    temp_path = Path(file.name)
    try:
        with file:
            file.write(json.dumps(data).encode())
        temp_path.replace(BELT_BACKGROUND_FILE)
    finally:
        temp_path.unlink(missing_ok=True)
    return {"ok": True, **data, "background": data["jpeg"], "frame_size": [width, height]}


@app.get("/api/pick/frame")
def get_pick_frame(locate: bool = False):
    uid, jpeg, image = pick_snapshot()
    result = {
        "camera_uid": uid, "frame_size": [image.shape[1], image.shape[0]],
        "jpeg": base64.b64encode(jpeg).decode("ascii"),
    }
    if locate:
        setup = pick_setup_from_disk()
        if setup is None or setup.camera_uid != uid:
            vision = belt_background(uid)
            found = vision.locate(image) if vision else {"status": "no_background"}
        else:
            found = PickVision(setup).locate(image)
            parcel = found.pop("parcel", None)
            if parcel is not None:
                found["zone"] = PickVision.zone_for(image, parcel)
        result["target"] = found
    return result


@app.get("/api/pick/live")
def locate_belt_live(after: float | None = None):
    jpeg, timestamp = dual_cam.latest_frame(0)
    if jpeg is None or time.time() - timestamp > 0.8:
        return {"status": "offline"}
    if after == timestamp:
        return {"status": "unchanged"}
    image = decode_jpeg(jpeg)
    if image is None:
        return {"status": "offline"}
    vision = belt_background(dual_cam.uids[0])
    return {
        "status": "ready",
        "frame_time": timestamp,
        "frame_size": [image.shape[1], image.shape[0]],
        "target": vision.locate(image) if vision else {"status": "no_background"},
    }


@app.post("/api/pick/camera-trial")
async def start_camera_trial():
    require_manual()
    if serial_mgr.belt_state != "STOPPED":
        raise HTTPException(409, "Dừng băng chuyền trước khi bật chạy thử bằng camera.")
    uid, _, image = pick_snapshot()
    vision = belt_background(uid)
    if vision is None:
        raise HTTPException(409, "Chụp ảnh băng chuyền trống trước khi chạy thử.")
    found = await asyncio.to_thread(vision.locate, image)
    try:
        pick_controller.start_camera_trial(vision, found)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return pick_controller.status()


@app.post("/api/pick/pose")
async def get_pick_pose():
    require_manual()
    try:
        return {"pose": await serial_mgr.read_pose()}
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


def sample_camera():
    uid, jpeg, image = pick_snapshot()
    vision = belt_background(uid)
    if vision is None:
        raise HTTPException(409, "Chụp ảnh băng chuyền trống trước khi dạy điểm gắp.")
    if image.shape[1::-1] != vision.size:
        raise HTTPException(409, "Kích thước ảnh đã thay đổi. Chụp lại nền trống.")
    return uid, jpeg, image, vision


def current_sample_target():
    uid, jpeg, image, vision = sample_camera()
    target = vision.locate(image)
    if target["status"] != "located":
        raise HTTPException(409, "Đặt một vật trọn trong Camera 1 và đưa tay kẹp ra khỏi ảnh trước khi chụp.")
    return uid, jpeg, vision, target


def compatible_points(store: SampleStore, camera_uid: str, size: tuple[int, int]) -> list[dict]:
    return [p for p in store.points() if p["camera_uid"] == camera_uid and tuple(p["frame_size"]) == size]


def effective_routes(store: SampleStore):
    old = pick_setup_from_disk()
    routes = {name: pose for name, pose in old.poses.items() if name in ROUTE_NAMES} if old else {}
    routes.update(store.routes())
    return routes


@app.get("/api/pick/samples")
def list_pick_samples():
    store = SampleStore(PICK_SAMPLE_DB)
    return {"points": store.points(), "routes": effective_routes(store)}


@app.post("/api/pick/samples/capture")
async def capture_pick_sample():
    require_manual()
    if serial_mgr.belt_state != "STOPPED":
        raise HTTPException(409, "Dừng băng chuyền trước khi chụp mẫu.")
    uid, jpeg, vision, target = current_sample_target()
    now = time.time()
    for key, draft in list(sample_drafts.items()):
        if now - draft.frame_time > SAMPLE_DRAFT_TTL:
            del sample_drafts[key]
    if len(sample_drafts) >= 8:
        del sample_drafts[next(iter(sample_drafts))]
    draft = SampleDraft(uuid.uuid4().hex, uid, vision.size,
                        tuple(target["center_px"]), target["bbox"], now, jpeg)
    sample_drafts[draft.key] = draft
    return {
        "id": draft.key, "frame_size": draft.frame_size, "target": target,
        "jpeg": base64.b64encode(jpeg).decode("ascii"),
    }


def active_sample_draft(key: str):
    draft = sample_drafts.get(key)
    if draft is None or time.time() - draft.frame_time > SAMPLE_DRAFT_TTL:
        raise ValueError("Ảnh mẫu đã hết hạn. Chụp lại vật trước khi ghi điểm.")
    uid, jpeg, image = pick_snapshot()
    if uid != draft.camera_uid or image.shape[1::-1] != draft.frame_size:
        raise ValueError("Camera 1 đã đổi sau khi chụp ảnh mẫu.")
    return draft, jpeg


@app.post("/api/pick/samples/{key}/above")
async def get_sample_above(key: str):
    async with arm_session() as stop_id:
        draft, _ = active_sample_draft(key)
        pose = await serial_mgr.read_pose()
        check_arm_session(stop_id)
        draft.above_pose = pose
        return {"above_pose": pose}


@app.post("/api/pick/samples/{key}/save")
async def save_pick_sample(key: str):
    async with arm_session() as stop_id:
        draft, grip_photo = active_sample_draft(key)
        pose = await serial_mgr.read_pose()
        check_arm_session(stop_id)
        store = SampleStore(PICK_SAMPLE_DB)
        store.save(draft, pose, grip_photo, time.time())
        del sample_drafts[key]
        return {"id": key, "center_px": draft.center_px, "pose": pose, "above_pose": draft.above_pose}


@app.get("/api/pick/samples/{key}/image")
def get_sample_image(key: str, at_grip: bool = False):
    jpeg = SampleStore(PICK_SAMPLE_DB).photo(key, at_grip)
    if jpeg is None:
        raise HTTPException(404, "Không tìm thấy ảnh điểm mẫu.")
    return Response(jpeg, media_type="image/jpeg")


@app.delete("/api/pick/samples/{key}")
async def delete_pick_sample(key: str):
    require_manual()
    if not SampleStore(PICK_SAMPLE_DB).delete(key):
        raise HTTPException(404, "Không tìm thấy điểm mẫu.")
    return {"ok": True}


@app.post("/api/pick/samples/route/{name}")
async def save_sample_route(name: str):
    if name not in ROUTE_NAMES:
        raise HTTPException(400, "Tư thế không hợp lệ.")
    async with arm_session() as stop_id:
        pose = await serial_mgr.read_pose()
        check_arm_session(stop_id)
        SampleStore(PICK_SAMPLE_DB).save_route(name, pose)
        return {"pose": pose}


@app.get("/api/pick/samples/preview")
def preview_sample_map():
    uid, jpeg, vision, target = current_sample_target()
    points = compatible_points(SampleStore(PICK_SAMPLE_DB), uid, vision.size)
    try:
        predicted = SampleMap(points, vision.size).predict(target["center_px"])
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {
        "frame_size": vision.size, "target": target, "predicted": predicted,
        "jpeg": base64.b64encode(jpeg).decode("ascii"),
    }


@app.post("/api/pick/start")
async def start_pick(samples: bool = False):
    require_manual()
    if serial_mgr.taught_pose is not None:
        raise HTTPException(409, "Chờ đọc xong tư thế servo.")
    if samples:
        if serial_mgr.belt_state != "STOPPED":
            raise HTTPException(409, "Dừng băng chuyền trước khi bật gắp theo mẫu.")
        if serial_mgr.arm_capability != "ready" and serial_mgr.sensor_input.get("role") != "infeed":
            raise HTTPException(409, "Cần nạp firmware hỗ trợ chu trình gắp. Bạn vẫn có thể lưu điểm và xem nội suy.")
        uid, _, _, belt = sample_camera()
        store = SampleStore(PICK_SAMPLE_DB)
        try:
            pick_controller.start(SamplePickVision(uid, belt, compatible_points(store, uid, belt.size),
                                                  effective_routes(store)))
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return pick_controller.status()
    setup = pick_setup_from_disk()
    if setup is None:
        raise HTTPException(409, "Chưa lưu hiệu chuẩn vùng gắp và tư thế servo.")
    if problem := setup.motion_problem():
        raise HTTPException(409, problem)
    uid, _, image = pick_snapshot()
    if uid != setup.camera_uid or (image.shape[1], image.shape[0]) != setup.frame_size:
        raise HTTPException(409, "Camera 1 hoặc độ phân giải đã đổi. Hãy hiệu chuẩn lại.")
    try:
        pick_controller.start(PickVision(setup))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return pick_controller.status()


def mjpeg_generator(slot_id: int):
    cond = dual_cam._conds[slot_id]
    last_sent = -1
    while True:
        with cond:
            if dual_cam.frame_counts[slot_id] == last_sent:
                cond.wait(timeout=1.0)
            jpg = (
                dual_cam.latest_jpeg[slot_id]
                if (dual_cam.latest_jpeg[slot_id] is not None and time.time() - dual_cam.last_frame_ts[slot_id] <= CAM_FRAME_TTL)
                else None
            )
            last_sent = dual_cam.frame_counts[slot_id]
        if jpg is None:
            jpg = dual_cam.placeholder_jpeg(slot_id)
        yield (
            b"--frame\r\n"
            b"Content-Type: image/jpeg\r\n\r\n" + jpg + b"\r\n"
        )


@app.get("/api/cam/{slot_id}/stream")
async def cam_stream(slot_id: int):
    if slot_id not in (0, 1):
        return JSONResponse({"ok": False, "error": "Invalid camera slot"}, status_code=404)
    return StreamingResponse(
        mjpeg_generator(slot_id),
        media_type="multipart/x-mixed-replace; boundary=frame",
    )


@app.websocket("/ws/logs")
async def ws_logs(ws: WebSocket):
    await ws.accept()
    serial_mgr._ws_clients.add(ws)
    try:
        await ws.send_json({
            "type": "init",
            "logs": list(serial_mgr.logs)[-100:],
            "status": serial_mgr.status(),
        })
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        serial_mgr._ws_clients.discard(ws)


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("TEST_SERVER_PORT", "8099"))
    uvicorn.run(app, host="0.0.0.0", port=port, timeout_graceful_shutdown=3)
