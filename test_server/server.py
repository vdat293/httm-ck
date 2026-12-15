"""Temporary test console for two cameras and the ESP32-S3."""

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
from typing import Any, Literal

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
from backend.app.hardware.serial_transport import SerialTransport
from test_server.arm_kinematics import ArmGeometry, ArmSetup, GripRequest, JogRequest, JointJogRequest
from test_server.belt_detection import (
    BeltVision,
    ParcelOBBLocator,
    detect_green_belt_quad,
    locate_parcel_smart,
)
from test_server.detach import ParcelTracker, analyze_detach_frame
from test_server.detach_train import DEFAULT_CAPTURE_DIR, RealCaptureStore
from test_server.pick_controller import PickController
from test_server.pick_samples import ROUTE_NAMES, SampleDraft, SampleMap, SamplePickVision, SampleStore
from test_server.picking import (
    ZONES,
    PickSetup,
    PickVision,
    build_pick_steps,
    decode_jpeg,
    interpolate_pick_poses,
)

PICK_SETUP_FILE = BASE_DIR / "pick_setup.json"
BELT_BACKGROUND_FILE = BASE_DIR / "belt_background.json"
ARM_SETUP_FILE = BASE_DIR / "arm_setup.json"
PICK_SAMPLE_DB = BASE_DIR / "pick_samples.sqlite3"
DETACH_CAPTURE_DIR = DEFAULT_CAPTURE_DIR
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
    return ports[0] if ports else ""


def camera_helper_command(*args: str) -> list[str]:
    if sys.platform == "win32":
        return [sys.executable, str(BASE_DIR / "windows_camera.py"), *args]
    return [str(CAM_HELPER), *args]


def list_cameras() -> list[dict[str, Any]]:
    try:
        raw = subprocess.check_output(
            camera_helper_command("--list"), stderr=subprocess.DEVNULL, timeout=15,
        )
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
        self._transport = SerialTransport(self._receive_line, self._link_lost)
        self.logs: deque[dict[str, Any]] = deque(maxlen=400)
        self._ws_clients: set[WebSocket] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self.on_line = None
        self.taught_pose: asyncio.Future | None = None
        self.pose_command = ""
        self.pose_prefix = ""
        self.pose_expected: list[int] | None = None
        self.arm_capability = "waiting"
        self.protocol = None
        self.arm_busy = False
        self.arm_stop_id = 0
        self.belt_state: str = "UNKNOWN"
        self.belt_rpm: float = 0.0
        self.belt_stalled: bool | None = None
        self.belt_direction: str | None = None
        self.belt_speed_pct: int | None = None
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
        if not self.port:
            return False, "Chưa tìm thấy cổng serial của ESP32."
        try:
            self._transport.open(self.port, self.baudrate, timeout=0.5)
        except (OSError, RuntimeError) as exc:
            self._push_log("ERR", f"Failed to open {self.port}: {exc}")
            return False, str(exc)
        self.connected = True
        self.initial_stop_pending = True
        self._push_log("SYS", f"Connected to {self.port} @ {self.baudrate}")
        return True, f"Connected to {self.port}"

    def disconnect(self) -> None:
        if self._transport.handle is not None:
            self.send("STOP", log=False)
        self._transport.close()
        if self.connected:
            self._push_log("SYS", f"Disconnected from {self.port}")
        self._reset_link()

    def _reset_link(self) -> None:
        self.connected = False
        self.belt_state = "UNKNOWN"
        self.belt_rpm = 0.0
        self.belt_stalled = None
        self.belt_direction = None
        self.belt_speed_pct = None
        self.sensor_blocked = False
        self.sensor_input = {"status": "waiting"}
        self.last_ir_event = None
        self.last_uart_report = 0.0
        self.initial_stop_pending = False
        self.arm_capability = "waiting"
        self.protocol = None
        self.servo_pose_reported = False
        self._previous_reports.clear()
        self.interrupt_arm()

    def _link_lost(self, error: Exception) -> None:
        if self._loop and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._handle_link_loss, error)
        else:
            self._handle_link_loss(error)

    def _handle_link_loss(self, error: Exception) -> None:
        if self._transport.handle is None:
            self._reset_link()
            self._push_log("ERR", f"Serial link lost: {error}")

    def send(self, cmd: str, *, log: bool = True) -> bool:
        cmd = cmd.strip()
        try:
            self._transport.write(cmd)
        except (RuntimeError, ValueError) as exc:
            if log:
                self._push_log("ERR", str(exc))
            return False
        if cmd.startswith("BELT:SPEED:"):
            try:
                self.belt_speed_pct = max(0, min(100, int(cmd.rsplit(":", 1)[1])))
            except ValueError:
                self.belt_speed_pct = None
        if log:
            self._push_log("TX", cmd)
        return True

    def _receive_line(self, handle, line: str) -> None:
        if self._loop and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._deliver_line, handle, line)

    def _deliver_line(self, ser, line: str) -> None:
        if self._transport.handle is not ser:
            return
        self._parse_rx(line)
        report = line.partition(":")[0]
        if report in {"BELT_STATUS", "SENSOR_LEVEL", "LINK"}:
            if self._previous_reports.get(report) != line:
                self._push_log("RX", line)
            self._previous_reports[report] = line
        else:
            self._push_log("RX", line)
        if self.taught_pose and not self.taught_pose.done():
            if line in {"READY", "LOG:EMERGENCY_STOP", "ERROR:LINK_LOST"}:
                self.interrupt_arm()
            elif line == "ERROR:UNKNOWN_CMD:" + self.pose_command:
                self.taught_pose.set_exception(ValueError("Firmware hiện tại chưa hỗ trợ lệnh này."))
            elif (self.pose_command == "HOME" or self.pose_command.startswith(("ARM:MOVE:", "SERVO:"))) and line.startswith("ERROR:ARM_"):
                message = {
                    "ERROR:ARM_PWM_WRITE": "ESP32 không ghi được PWM tới PCA9685.",
                    "ERROR:ARM_PWM_NOT_READY": "ESP32 chưa khởi tạo được PCA9685.",
                    "ERROR:ARM_HOME_NOT_SET": "Firmware chưa có góc HOME. Đặt HOME đã kiểm tra trước khi dùng lệnh này.",
                    "ERROR:ARM_POSE_UNKNOWN": "Chưa biết tư thế tay vì còn servo chưa được cấp xung. Về HOME trước khi di chuyển.",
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
        if self.on_line:
            self.on_line(line)

    def interrupt_arm(self):
        self.arm_stop_id += 1
        if self.taught_pose and not self.taught_pose.done():
            self.taught_pose.set_exception(ValueError("Lệnh dừng đã ngắt thao tác cánh tay."))

    async def read_pose(self, command=None, prefix=None, expected=None, timeout: float = 4) -> list[int]:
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
            return await asyncio.wait_for(self.taught_pose, timeout=timeout)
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
        elif line in {"LOG:EMERGENCY_STOP", "ERROR:SORT_LINK_LOST", "ERROR:LINK_LOST"}:
            self.belt_state = "STOPPED"
            self.belt_rpm = 0.0
        elif line == "SENSOR:CLEAR":
            self.sensor_blocked = False
            self.last_ir_event = {"blocked": False, "at": now}
        elif line == "ERROR:UNKNOWN_CMD:SENSOR:STATUS":
            self.sensor_input = {"status": "unsupported"}
        elif line == "ARM:CAPS:XYZ1":
            self.arm_capability = "ready"
        elif line == "PROTO:2":
            self.protocol = 2
        elif line == "ERROR:UNKNOWN_CMD:PROTO?":
            self.protocol = 1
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
                    elif k.strip() == "dir" and v.strip() in {"FWD", "REV"}:
                        self.belt_direction = v.strip()
        elif line.startswith(("POS_CURRENT:", "ARM:POSE:", "ARM:DONE:", "HOME:DONE:")):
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
            "belt_direction": self.belt_direction,
            "belt_speed_pct": self.belt_speed_pct,
            "sensor_blocked": self.sensor_blocked,
            "sensor_input": self.sensor_input,
            "last_ir_event": self.last_ir_event,
            "uart_live": self.connected and time.time() - self.last_uart_report < 5,
            "servo_angles": self.servo_angles,
            "servo_pose_reported": self.servo_pose_reported,
            "arm_capability": self.arm_capability,
        }


class DualCameraManager:
    """Receive JPEG frames from the camera helper for the current platform."""

    def __init__(self) -> None:
        self.uids: list[str] = ["", ""]
        self.labels: list[str] = ["", ""]
        self.parallel = False
        self.latest_jpeg: list[bytes | None] = [None, None]
        self.frame_counts: list[int] = [0, 0]
        self.fps: list[float] = [0.0, 0.0]
        self.last_frame_ts: list[float] = [0.0, 0.0]
        self.last_error: str = ""
        self.errors = ["", ""]
        self._conds = [threading.Condition(), threading.Condition()]
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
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
                self.errors[slot] = ""
        self.last_error = ""
        if not self.uids[0] and not self.uids[1]:
            return
        self._stop = threading.Event()
        cmd = camera_helper_command("--dual", *self.uids)
        if self.parallel:
            cmd.append("--parallel")
        threading.Thread(
            target=self._run_proc, args=(cmd, self._stop, sys.platform == "win32"), daemon=True,
        ).start()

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
                    proc.wait(timeout=1.5)
                except Exception:
                    pass

    def _run_proc(self, cmd: list[str], stopped: threading.Event, windows: bool) -> None:
        try:
            with self._lock:
                if stopped.is_set():
                    return
                proc = subprocess.Popen(
                    cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0,
                )
                self._proc = proc
        except OSError as exc:
            if not stopped.is_set():
                self.last_error = f"Cannot start camera helper: {exc}"
            return

        stdout = proc.stdout
        assert stdout is not None
        win_t0 = [time.monotonic()] * 2
        win_f = [0, 0]

        try:
            while not stopped.is_set():
                hdr = self._read_exact(stdout, 5)
                if not hdr:
                    break
                channel, length = struct.unpack(">BI", hdr)
                if channel >= (4 if windows else 2) or not 0 < length <= 10_000_000:
                    raise ValueError("Invalid camera packet.")
                payload = self._read_exact(stdout, length)
                if not payload:
                    break
                slot = channel % 2
                with self._conds[slot]:
                    if stopped.is_set():
                        break
                    if channel >= 2:
                        self.errors[slot] = payload.decode("utf-8", errors="replace")
                        self.latest_jpeg[slot] = None
                        self._conds[slot].notify_all()
                        continue
                    frame_time = time.time()
                    if windows:
                        frame_time, = struct.unpack_from(">d", payload)
                        payload = payload[8:]
                    self.latest_jpeg[slot] = payload
                    self.frame_counts[slot] += 1
                    self.last_frame_ts[slot] = frame_time
                    now = time.monotonic()
                    win_f[slot] += 1
                    if now - win_t0[slot] >= 2.0:
                        self.fps[slot] = round(win_f[slot] / (now - win_t0[slot]), 1)
                        win_f[slot] = 0
                        win_t0[slot] = now
                    self._conds[slot].notify_all()
            if not stopped.is_set():
                self.last_error = "Camera stream closed. Check and select the camera again."
        except Exception as exc:
            if not stopped.is_set():
                self.last_error = str(exc)
        finally:
            stdout.close()
            with self._lock:
                if proc is self._proc:
                    self._proc = None
                    proc.kill()
                    proc.wait()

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
            (self.errors[slot] or self.last_error or "Waiting for camera frames...")[:62],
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
                "error": self.errors[s] or self.last_error,
            }
            for s in (0, 1)
        }


serial_mgr = SerialManager()
dual_cam = DualCameraManager()
available_cameras: list[dict[str, Any]] = []
detach_trackers = [ParcelTracker(), ParcelTracker()]
auto_pick_slot = 0
pick_controller = PickController(
    lambda cmd: serial_mgr.send(cmd),
    lambda: serial_mgr.connected,
    lambda: dual_cam.uids[auto_pick_slot],
    lambda: dual_cam.latest_frame(auto_pick_slot),
)
pick_test_state: dict[str, Any] = {
    "running": False,
    "state": "idle",
    "message": "Sẵn sàng thử gắp thả.",
    "step": 0,
    "total_steps": 0,
    "step_label": "",
    "zone": None,
    "target": None,
}


def _read_pick_setup_blob() -> dict[str, Any]:
    if not PICK_SETUP_FILE.exists():
        return {}
    try:
        data = json.loads(PICK_SETUP_FILE.read_bytes())
        return data if isinstance(data, dict) else {}
    except (ValueError, OSError) as exc:
        raise HTTPException(409, "Không đọc được cấu hình gắp đã lưu.") from exc


def pick_setup_from_disk(camera_uid: str | None = None) -> PickSetup | None:
    raw = _read_pick_setup_blob()
    if not raw:
        return None
    try:
        cameras = raw.get("_cameras")
        if camera_uid and isinstance(cameras, dict) and camera_uid in cameras:
            return PickSetup.model_validate(cameras[camera_uid])
        if "camera_uid" in raw:
            setup = PickSetup.model_validate(raw)
            if camera_uid is None or setup.camera_uid == camera_uid:
                return setup
        return None
    except (ValueError, OSError) as exc:
        raise HTTPException(409, "Không đọc được cấu hình gắp đã lưu.") from exc


def require_manual():
    if pick_controller.active:
        raise HTTPException(409, "Đang chạy chế độ gắp thả tự động. Bấm Dừng trước khi thao tác tay.")
    if serial_mgr.arm_busy:
        raise HTTPException(409, "Đang chờ ESP32 xác nhận thao tác cánh tay.")


def handle_hardware_line(line: str):
    if line == "READY" and not pick_controller.active:
        serial_mgr.initial_stop_pending = True
        serial_mgr.belt_state = "UNKNOWN"
        serial_mgr.protocol = None
        serial_mgr.arm_capability = "waiting"
        serial_mgr.servo_pose_reported = False
        serial_mgr.send("STOP")
    elif line == "PROTO:2":
        serial_mgr.send("LINK:PING", log=False)
    if pick_controller.active:
        pick_controller.on_serial(line)


async def poll_serial_status():
    while True:
        if serial_mgr.connected:
            if serial_mgr.initial_stop_pending:
                serial_mgr.send("STOP", log=False)
                serial_mgr.send("BELT:STATUS", log=False)
                await asyncio.sleep(0.35)
                continue
            serial_mgr.send("BELT:STATUS", log=False)
            if serial_mgr.protocol is None:
                serial_mgr.send("PROTO?", log=False)
            elif serial_mgr.protocol == 2:
                serial_mgr.send("LINK:PING", log=False)
            if serial_mgr.sensor_input["status"] != "unsupported":
                serial_mgr.send("SENSOR:STATUS", log=False)
            if serial_mgr.arm_capability == "waiting":
                serial_mgr.send("ARM:CAPS", log=False)
            if not serial_mgr.servo_pose_reported and not serial_mgr.arm_busy:
                serial_mgr.send("GETPOS", log=False)
        await asyncio.sleep(1)


def startup_cameras(cameras: list[dict[str, Any]], points: list[dict]) -> list[dict[str, Any]]:
    """Chọn hai camera lúc khởi động, đặt camera của điểm mẫu lưu gần nhất vào ô Camera 1."""
    taught = points[-1]["camera_uid"] if points else None
    return sorted(cameras, key=lambda camera: camera["uid"] != taught)[:2]


@asynccontextmanager
async def lifespan(app: FastAPI):
    global available_cameras
    serial_mgr.set_loop(asyncio.get_running_loop())
    serial_mgr.on_line = handle_hardware_line
    if serial_mgr.connect()[0]:
        serial_mgr.send("STOP")
    available_cameras = await asyncio.to_thread(list_cameras)
    chosen = startup_cameras(available_cameras, SampleStore(PICK_SAMPLE_DB).points())
    uids = [chosen[i]["uid"] if i < len(chosen) else "" for i in range(2)]
    for slot in range(2):
        dual_cam.labels[slot] = (
            f"{chosen[slot]['name']} ({chosen[slot]['model']})" if slot < len(chosen) else "OFF"
        )
    # Bật cả 2 camera khi có đủ thiết bị; nếu USB bị nghẽn, đổi sang chế độ luân phiên trên web.
    dual_cam.start(uid0=uids[0], uid1=uids[1], parallel=True)
    telemetry = asyncio.create_task(poll_serial_status())
    try:
        yield
    finally:
        telemetry.cancel()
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
    slot: int = 0
    points: list[tuple[float, float]] | None = None
    camera_uid: str | None = None
    frame_size: tuple[int, int] | None = None
    auto_belt: bool = False


class MovePoseReq(BaseModel):
    pose: list[int] | None = None
    route: str | None = None


class PickTestReq(BaseModel):
    slot: int = 0
    mode: Literal["samples", "calibrated"] = "samples"
    zone: Literal["AUTO", "BAC", "TRUNG", "NAM", "ERROR"] = "AUTO"
    detector: Literal["auto", "background", "yolo"] = "auto"
    select_index: int | None = None
    dry_run: bool = True
    use_top_center: bool = False
    use_obb_rotate: bool = False


class AutoPickReq(BaseModel):
    slot: int = 0
    samples: bool = True


class DetachTrainCaptureReq(BaseModel):
    slot: int = 0
    category: Literal["empty", "object"] = "object"
    subcategory: Literal["normal", "multi", "damaged", "hard_light", "rotated"] = "normal"
    note: str = ""


@app.get("/", response_class=HTMLResponse)
async def index() -> HTMLResponse:
    return HTMLResponse(
        content=(BASE_DIR / "index.html").read_text(encoding="utf-8"),
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )


@app.get("/detach", response_class=HTMLResponse)
async def detach_page() -> HTMLResponse:
    return HTMLResponse(
        content=(BASE_DIR / "detach.html").read_text(encoding="utf-8"),
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )


@app.get("/detach-train", response_class=HTMLResponse)
async def detach_train_page() -> HTMLResponse:
    return HTMLResponse(
        content=(BASE_DIR / "detach_train.html").read_text(encoding="utf-8"),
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
        "available_cameras": available_cameras,
        "camera_provider": "opencv" if sys.platform == "win32" else "avfoundation",
        "cam_parallel_mode": dual_cam.parallel,
        "cameras": dual_cam.status_dict(),
        "pick_auto": pick_controller.status(),
        "pick_test": pick_test_state,
        "parcel_obb_ready": ParcelOBBLocator.default().available,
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
    camera = next((c for c in available_cameras if c["uid"] == req.uid), None)
    if req.uid and camera is None:
        raise HTTPException(404, "Camera không có trong danh sách thiết bị.")
    if req.uid and req.uid == dual_cam.uids[1 - slot_id]:
        raise HTTPException(409, "Camera này đang được dùng ở ô còn lại.")
    dual_cam.labels[slot_id] = f"{camera['name']} ({camera['model']})" if camera else "OFF"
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
        raise HTTPException(400, "Nhập từng lệnh UART. Dùng bảng thử cánh tay để di chuyển XYZ.")
    if command == "STOP":
        serial_mgr.interrupt_arm()
        ok = pick_controller.stop() if pick_controller.active else serial_mgr.send("STOP")
    else:
        if command not in {"PING", "GETPOS", "BELT:STATUS", "SENSOR:STATUS"}:
            require_manual()
        ok = serial_mgr.send(command)
    return {"ok": ok, "command": command}


@app.post("/api/system/start")
async def system_start():
    """Đợi tay về HOME trước khi thả băng chuyền."""
    async with arm_session() as stop_id:
        await read_home_pose()
        check_arm_session(stop_id)
        return {"ok": serial_mgr.send("RELEASE_OBJECT"), "action": "SYSTEM_START"}


@app.post("/api/system/estop")
async def system_estop():
    """Dừng khẩn cấp: ngắt ngay băng chuyền và dừng chuỗi chuyển động cánh tay."""
    serial_mgr.interrupt_arm()
    if pick_test_state["running"]:
        pick_test_state.update(running=False, state="stopped", message="Đã dừng khẩn cấp chu trình thử gắp thả.")
    ok = pick_controller.stop() if pick_controller.active else serial_mgr.send("STOP")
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
    async with arm_session():
        return {"ok": True, "pose": await read_home_pose()}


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


async def read_home_pose() -> list[int]:
    prefix = "HOME:DONE:" if serial_mgr.protocol == 2 else "POS_CURRENT:"
    return await serial_mgr.read_pose("HOME", prefix, timeout=25)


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


def _validate_slot(slot: int) -> int:
    if slot not in (0, 1):
        raise HTTPException(404, "Camera chỉ hỗ trợ slot 0 (Camera 1) hoặc 1 (Camera 2).")
    return slot


@app.get("/api/pick/setup")
def get_pick_setup(summary: bool = False, slot: int = 0):
    slot = _validate_slot(slot)
    camera_uid = dual_cam.uids[slot]
    setup = pick_setup_from_disk(camera_uid or None)
    if not summary:
        return setup
    background = belt_background(camera_uid) if camera_uid else None
    saved_bg_uids = list_saved_background_uids()
    return {
        "slot": slot,
        "camera_uid": camera_uid,
        "calibration_camera_uid": setup.camera_uid if setup else None,
        "calibration_frame_size": setup.frame_size if setup else None,
        "background_frame_size": background.size if background else None,
        "background_points": background.points if background else None,
        "saved_background_uids": saved_bg_uids,
        "parcel_obb_ready": ParcelOBBLocator.default().available,
    }


@app.post("/api/pick/setup")
async def save_pick_setup(setup: PickSetup, slot: int | None = None):
    require_manual()
    if slot is not None:
        slot = _validate_slot(slot)
        if setup.camera_uid != dual_cam.uids[slot]:
            raise HTTPException(409, f"Cấu hình phải dùng đúng thiết bị đang gán cho Camera {slot + 1}.")
    elif setup.camera_uid not in dual_cam.uids or not setup.camera_uid:
        raise HTTPException(409, "Cấu hình phải dùng đúng thiết bị đang gán cho Camera 1 hoặc Camera 2.")
    existing_blob = _read_pick_setup_blob() if PICK_SETUP_FILE.exists() else {}
    cameras = dict(existing_blob.get("_cameras", {})) if isinstance(existing_blob.get("_cameras"), dict) else {}
    if "camera_uid" in existing_blob and existing_blob["camera_uid"] not in cameras:
        cameras[existing_blob["camera_uid"]] = {
            k: v for k, v in existing_blob.items() if k != "_cameras"
        }
    dumped = setup.model_dump(mode="json")
    cameras[setup.camera_uid] = dumped
    payload = {**dumped, "_cameras": cameras}
    file = tempfile.NamedTemporaryFile(dir=PICK_SETUP_FILE.parent, delete=False)
    temp_path = Path(file.name)
    try:
        with file:
            file.write(json.dumps(payload).encode())
        temp_path.replace(PICK_SETUP_FILE)
    finally:
        temp_path.unlink(missing_ok=True)
    return {"ok": True, "motion_problem": setup.motion_problem()}


def pick_snapshot(slot: int = 0):
    slot = _validate_slot(slot)
    uid = dual_cam.uids[slot]
    jpeg, frame_time = dual_cam.latest_frame(slot)
    if not uid or jpeg is None or time.time() - frame_time > 2:
        raise HTTPException(409, f"Camera {slot + 1} chưa có khung hình mới.")
    image = decode_jpeg(jpeg)
    if image is None:
        raise HTTPException(409, f"Không đọc được khung hình Camera {slot + 1}.")
    return uid, jpeg, image


@lru_cache(maxsize=4)
def _load_belt_background_map(path: Path, modified: int) -> dict[str, tuple[list, BeltVision]]:
    data = json.loads(path.read_bytes())
    entries: dict[str, dict[str, Any]] = {}
    if isinstance(data.get("_cameras"), dict):
        entries.update(data["_cameras"])
    if "camera_uid" in data and "jpeg" in data and data["camera_uid"] not in entries:
        entries[data["camera_uid"]] = {
            "camera_uid": data["camera_uid"],
            "points": data["points"],
            "jpeg": data["jpeg"],
        }
    result: dict[str, tuple[list, BeltVision]] = {}
    for uid, entry in entries.items():
        try:
            image = decode_jpeg(base64.b64decode(entry["jpeg"]))
            if image is None:
                continue
            result[uid] = (entry["points"], BeltVision(image, entry["points"]))
        except (ValueError, KeyError, TypeError):
            continue
    return result


def list_saved_background_uids() -> list[str]:
    try:
        mapping = _load_belt_background_map(BELT_BACKGROUND_FILE, BELT_BACKGROUND_FILE.stat().st_mtime_ns)
        return list(mapping.keys())
    except (OSError, ValueError, KeyError):
        return []


def belt_background_entry(uid: str) -> tuple[list, BeltVision] | None:
    if not uid:
        return None
    try:
        mapping = _load_belt_background_map(BELT_BACKGROUND_FILE, BELT_BACKGROUND_FILE.stat().st_mtime_ns)
        return mapping.get(uid)
    except (OSError, ValueError, KeyError):
        return None


def belt_background(uid: str) -> BeltVision | None:
    entry = belt_background_entry(uid)
    return entry[1] if entry else None


@app.post("/api/pick/background")
async def capture_belt_background(req: BeltBackgroundReq):
    require_manual()
    slot = _validate_slot(req.slot)
    if serial_mgr.connected and serial_mgr.belt_state != "STOPPED":
        raise HTTPException(409, "Dừng băng chuyền và lấy vật ra trước khi chụp nền.")
    uid, jpeg, image = pick_snapshot(slot)
    height, width = image.shape[:2]
    points = req.points
    if (req.camera_uid is not None and req.camera_uid != uid
            or req.frame_size is not None and req.frame_size != (width, height)):
        points = None
    if req.auto_belt:
        points = detect_green_belt_quad(image)
    if points is None:
        existing_entry = belt_background_entry(uid)
        if not req.auto_belt and existing_entry and existing_entry[1].size == (width, height):
            points = existing_entry[0]
        else:
            detected_quad = detect_green_belt_quad(image)
            points = detected_quad if detected_quad is not None else [
                (0, 0), (width - 1, 0), (width - 1, height - 1), (0, height - 1)
            ]
    try:
        BeltVision(image, points)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

    existing_cameras: dict[str, Any] = {}
    if BELT_BACKGROUND_FILE.exists():
        try:
            old = json.loads(BELT_BACKGROUND_FILE.read_bytes())
            if isinstance(old.get("_cameras"), dict):
                existing_cameras.update(old["_cameras"])
            if "camera_uid" in old and "jpeg" in old and old["camera_uid"] not in existing_cameras:
                existing_cameras[old["camera_uid"]] = {
                    "camera_uid": old["camera_uid"],
                    "points": old["points"],
                    "jpeg": old["jpeg"],
                }
        except (OSError, ValueError):
            pass

    entry = {"camera_uid": uid, "points": points, "jpeg": base64.b64encode(jpeg).decode("ascii")}
    existing_cameras[uid] = entry
    data = {**entry, "_cameras": existing_cameras}
    file = tempfile.NamedTemporaryFile(dir=BELT_BACKGROUND_FILE.parent, delete=False)
    temp_path = Path(file.name)
    try:
        with file:
            file.write(json.dumps(data).encode())
        temp_path.replace(BELT_BACKGROUND_FILE)
    finally:
        temp_path.unlink(missing_ok=True)
    return {
        "ok": True,
        "slot": slot,
        "camera_uid": uid,
        "points": points,
        "jpeg": entry["jpeg"],
        "background": entry["jpeg"],
        "frame_size": [width, height],
    }


def _locate_on_image(
    uid: str,
    image: np.ndarray,
    *,
    calibrated: bool = True,
    detector: str = "auto",
    allow_multiple: bool = False,
    select_index: int | None = None,
    decode_zone: bool = True,
) -> dict[str, Any]:
    setup = pick_setup_from_disk(uid) if calibrated else None
    if setup is not None and setup.camera_uid == uid and detector != "yolo":
        vision = PickVision(setup)
        found = vision.locate(image, allow_multiple=allow_multiple, select_index=select_index)
        parcel = found.pop("parcel", None)
        if decode_zone and parcel is not None:
            found["zone"] = PickVision.zone_for(image, parcel)
        return found

    belt_vis = belt_background(uid)
    found = locate_parcel_smart(
        image,
        belt_vis,
        detector=detector,
        allow_multiple=allow_multiple,
        select_index=select_index,
        include_contour=True,
    )
    parcel = found.pop("parcel", None)
    # If calibrated 4-corner setup exists and YOLO was explicitly selected, still compute xy_mm.
    if setup is not None and setup.camera_uid == uid:
        pv = PickVision(setup)
        for obj in found.get("objects", []):
            ref_pt = obj.get("top_center_px") if setup.light_top and "top_center_px" in obj else obj["center_px"]
            obj["xy_mm"] = [round(v, 1) for v in pv.to_mm(ref_pt)]
        if found.get("status") == "located" and "center_px" in found:
            ref_pt = found.get("top_center_px") if setup.light_top and "top_center_px" in found else found["center_px"]
            found["xy_mm"] = pv.to_mm(ref_pt)
    if decode_zone:
        if parcel is not None and found.get("status") == "located":
            zinfo = PickVision.zone_for_bbox(image, found["bbox"])
            found["zone"] = zinfo["zone"]
            if zinfo["tracking_code"]:
                found["tracking_code"] = zinfo["tracking_code"]
        for obj in found.get("objects", []):
            if "bbox" in obj and "zone" not in obj:
                zinfo = PickVision.zone_for_bbox(image, obj["bbox"])
                obj["zone"] = zinfo["zone"]
                if zinfo["tracking_code"]:
                    obj["tracking_code"] = zinfo["tracking_code"]
    return found


@app.get("/api/pick/frame")
def get_pick_frame(
    locate: bool = False,
    calibrated: bool = True,
    slot: int = 0,
    detector: str = "auto",
    allow_multiple: bool = False,
    select_index: int | None = None,
):
    slot = _validate_slot(slot)
    uid, jpeg, image = pick_snapshot(slot)
    result: dict[str, Any] = {
        "slot": slot,
        "camera_uid": uid,
        "frame_size": [image.shape[1], image.shape[0]],
        "jpeg": base64.b64encode(jpeg).decode("ascii"),
    }
    if locate:
        result["target"] = _locate_on_image(
            uid,
            image,
            calibrated=calibrated,
            detector=detector,
            allow_multiple=allow_multiple,
            select_index=select_index,
            decode_zone=True,
        )
    return result


@app.get("/api/pick/live")
def locate_belt_live(
    after: float | None = None,
    slot: int = 0,
    detector: str = "auto",
    allow_multiple: bool = True,
    calibrated: bool = False,
):
    slot = _validate_slot(slot)
    jpeg, timestamp = dual_cam.latest_frame(slot)
    if jpeg is None or time.time() - timestamp > 1.5:
        return {"status": "offline"}
    if after == timestamp:
        return {"status": "unchanged"}
    image = decode_jpeg(jpeg)
    if image is None:
        return {"status": "offline"}
    uid = dual_cam.uids[slot]
    target = _locate_on_image(
        uid,
        image,
        calibrated=calibrated,
        detector=detector,
        allow_multiple=allow_multiple,
        decode_zone=False,
    )
    return {
        "status": "ready",
        "slot": slot,
        "camera_uid": uid,
        "frame_time": timestamp,
        "frame_size": [image.shape[1], image.shape[0]],
        "target": target,
    }


@app.post("/api/pick/pose")
async def get_pick_pose():
    require_manual()
    try:
        return {"pose": await serial_mgr.read_pose()}
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


def sample_camera(slot: int = 0):
    uid, jpeg, image = pick_snapshot(slot)
    vision = belt_background(uid)
    if vision is None:
        raise HTTPException(409, f"Chụp ảnh băng chuyền trống cho Camera {slot + 1} trước khi dạy điểm gắp.")
    if image.shape[1::-1] != vision.size:
        raise HTTPException(409, "Kích thước ảnh đã thay đổi. Chụp lại nền trống.")
    return uid, jpeg, image, vision


def current_sample_target(
    slot: int = 0,
    *,
    allow_multiple: bool = False,
    select_index: int | None = None,
    detector: str = "auto",
):
    uid, jpeg, image, vision = sample_camera(slot)
    target = locate_parcel_smart(
        image,
        vision,
        detector=detector,
        allow_multiple=allow_multiple,
        select_index=select_index,
        include_contour=False,
    )
    if target["status"] != "located":
        raise HTTPException(
            409,
            f"Đặt một vật trọn trong Camera {slot + 1} và đưa tay kẹp ra khỏi ảnh trước khi chụp ({target['status']}).",
        )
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
async def capture_pick_sample(slot: int = 0, allow_multiple: bool = False, select_index: int | None = None):
    require_manual()
    slot = _validate_slot(slot)
    if serial_mgr.belt_state != "STOPPED":
        raise HTTPException(409, "Dừng băng chuyền trước khi chụp mẫu.")
    uid, jpeg, vision, target = current_sample_target(
        slot, allow_multiple=allow_multiple, select_index=select_index
    )
    now = time.time()
    for key, draft in list(sample_drafts.items()):
        if now - draft.frame_time > SAMPLE_DRAFT_TTL:
            del sample_drafts[key]
    if len(sample_drafts) >= 8:
        del sample_drafts[next(iter(sample_drafts))]
    draft = SampleDraft(
        uuid.uuid4().hex,
        uid,
        vision.size,
        tuple(target["center_px"]),
        target["bbox"],
        now,
        jpeg,
    )
    sample_drafts[draft.key] = draft
    return {
        "id": draft.key,
        "slot": slot,
        "camera_uid": uid,
        "frame_size": draft.frame_size,
        "target": target,
        "jpeg": base64.b64encode(jpeg).decode("ascii"),
    }


def active_sample_draft(key: str):
    draft = sample_drafts.get(key)
    if draft is None or time.time() - draft.frame_time > SAMPLE_DRAFT_TTL:
        raise ValueError("Ảnh mẫu đã hết hạn. Chụp lại vật trước khi ghi điểm.")
    slot = 1 if dual_cam.uids[1] == draft.camera_uid else 0
    uid, jpeg, image = pick_snapshot(slot)
    if uid != draft.camera_uid or image.shape[1::-1] != draft.frame_size:
        raise ValueError(f"Camera {slot + 1} đã đổi sau khi chụp ảnh mẫu.")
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
def preview_sample_map(slot: int = 0, allow_multiple: bool = False, select_index: int | None = None):
    slot = _validate_slot(slot)
    uid, jpeg, vision, target = current_sample_target(
        slot, allow_multiple=allow_multiple, select_index=select_index
    )
    points = compatible_points(SampleStore(PICK_SAMPLE_DB), uid, vision.size)
    try:
        predicted = SampleMap(points, vision.size).predict(target["center_px"])
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {
        "slot": slot,
        "camera_uid": uid,
        "frame_size": vision.size,
        "target": target,
        "predicted": predicted,
        "jpeg": base64.b64encode(jpeg).decode("ascii"),
    }


async def move_arm_smoothly(target_pose: list[int], stop_id: int) -> list[int]:
    """Move all 6 servos safely to target_pose in <=14-deg synchronized segments while belt stays STOPPED."""
    if len(target_pose) != 6 or any(not (0 <= int(a) <= 180) for a in target_pose):
        raise ValueError("Tư thế mục tiêu phải gồm 6 góc từ 0° đến 180°.")
    goal = [int(a) for a in target_pose]
    current = await serial_mgr.read_pose()
    check_arm_session(stop_id)

    # 1. Move arm joints S0..S3 smoothly in <=14 deg segments via ARM:MOVE (keeps belt STOPPED).
    max_delta_03 = max(abs(goal[j] - current[j]) for j in range(4))
    if max_delta_03 > 0:
        if serial_mgr.arm_capability == "ready":
            segments = max(1, (max_delta_03 + 13) // 14)
            start_03 = current[:4]
            for seg in range(1, segments + 1):
                check_arm_session(stop_id)
                interp = [
                    round(start_03[j] + (goal[j] - start_03[j]) * seg / segments)
                    for j in range(4)
                ]
                waypoint = interp + current[4:]
                if waypoint != current:
                    cmd = "ARM:MOVE:" + ",".join(map(str, waypoint))
                    try:
                        current = await serial_mgr.read_pose(cmd, "ARM:DONE:", waypoint, timeout=10)
                    except ValueError:
                        serial_mgr.send("STOP")
                        raise
        else:
            for j in range(4):
                if current[j] != goal[j]:
                    check_arm_session(stop_id)
                    waypoint = current.copy()
                    waypoint[j] = goal[j]
                    try:
                        current = await serial_mgr.read_pose(
                            f"SERVO:{j}:{goal[j]}", expected=waypoint, timeout=8
                        )
                    except ValueError:
                        serial_mgr.send("STOP")
                        raise

    # 2. Rotate wrist S4 if needed.
    if current[4] != goal[4]:
        check_arm_session(stop_id)
        waypoint = current.copy()
        waypoint[4] = goal[4]
        try:
            current = await serial_mgr.read_pose(f"SERVO:4:{goal[4]}", expected=waypoint, timeout=8)
        except ValueError:
            serial_mgr.send("STOP")
            raise

    # 3. Actuate gripper S5 last (once arm is stationary at waypoint).
    if current[5] != goal[5]:
        check_arm_session(stop_id)
        waypoint = current.copy()
        waypoint[5] = goal[5]
        try:
            current = await serial_mgr.read_pose(f"SERVO:5:{goal[5]}", expected=waypoint, timeout=8)
        except ValueError:
            serial_mgr.send("STOP")
            raise

    return current


@app.post("/api/pick/move-pose")
async def move_to_saved_pose(req: MovePoseReq):
    """Safely move arm to a specified 6-servo pose or saved route pose while keeping belt STOPPED."""
    pose = req.pose
    if req.route:
        if req.route not in ROUTE_NAMES:
            raise HTTPException(400, "Tên tư thế tuyến không hợp lệ.")
        routes = effective_routes(SampleStore(PICK_SAMPLE_DB))
        if req.route not in routes:
            raise HTTPException(409, f"Chưa lưu tư thế {req.route}.")
        pose = routes[req.route]
    if pose is None or len(pose) != 6:
        raise HTTPException(400, "Cần truyền đủ 6 góc servo hoặc chọn một tư thế đã lưu.")
    async with arm_session() as stop_id:
        final_pose = await move_arm_smoothly(pose, stop_id)
        return {"ok": True, "pose": final_pose}


def _plan_single_pick_cycle(req: PickTestReq) -> dict[str, Any]:
    slot = _validate_slot(req.slot)
    uid, _, image = pick_snapshot(slot)
    found = _locate_on_image(
        uid,
        image,
        calibrated=(req.mode == "calibrated"),
        detector=req.detector,
        allow_multiple=True,
        select_index=req.select_index,
        decode_zone=(req.zone == "AUTO"),
    )
    if found.get("status") != "located":
        raise HTTPException(
            409,
            f"Chưa định vị được vật hợp lệ trên Camera {slot + 1} (trạng thái: {found.get('status')}).",
        )

    zone = req.zone if req.zone != "AUTO" else (found.get("zone") or "ERROR")
    if zone not in ZONES:
        zone = "ERROR"

    point_px = (
        found["top_center_px"]
        if req.use_top_center and "top_center_px" in found
        else found["center_px"]
    )
    store = SampleStore(PICK_SAMPLE_DB)

    if req.mode == "calibrated":
        setup = pick_setup_from_disk(uid)
        if setup is None or setup.camera_uid != uid:
            raise HTTPException(409, f"Chưa lưu hiệu chuẩn 4 mốc cho Camera {slot + 1}.")
        if "xy_mm" not in found:
            found["xy_mm"] = PickVision(setup).to_mm(point_px)
        needed = {
            "transit", "closed", f"{zone}_above", f"{zone}_down",
            *(f"pick_{c}_{lvl}" for c in range(4) for lvl in ("above", "down")),
        }
        missing = sorted(needed - setup.poses.keys())
        if missing:
            raise HTTPException(409, f"Còn thiếu tư thế hiệu chuẩn: {', '.join(missing)}.")
        try:
            above, down = interpolate_pick_poses(setup, found["xy_mm"])
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        routes = setup.poses
        prediction = {"above_pose": above, "pose": down, "method": "calibrated_bilinear"}
    else:
        size = (image.shape[1], image.shape[0])
        points = [
            p
            for p in compatible_points(store, uid, size)
            if p.get("above_pose") and p["above_pose"][:5] != p["pose"][:5]
        ]
        try:
            prediction = SampleMap(points, size).predict_with_fallback(point_px)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        if not prediction.get("above_pose"):
            raise HTTPException(409, "Điểm mẫu được dùng thiếu tư thế phía trên vật.")
        above, down = prediction["above_pose"][:5], prediction["pose"][:5]
        if above == down:
            raise HTTPException(409, "Tư thế phía trên và tư thế tiếp xúc gắp đang trùng nhau.")
        routes = effective_routes(store)
        needed = {"transit", "closed", f"{zone}_above", f"{zone}_down"}
        missing = sorted(needed - routes.keys())
        if missing:
            raise HTTPException(
                409,
                f"Cần dạy trước các tư thế: {', '.join(missing)} (trong Bước 5 → Dạy tư thế trung chuyển & khay thả).",
            )

    if routes["transit"][5] == routes["closed"][5]:
        raise HTTPException(409, "Góc mở kẹp tại transit phải khác góc đóng kẹp (closed).")
    if routes[f"{zone}_above"][:5] == routes[f"{zone}_down"][:5]:
        raise HTTPException(409, f"Tư thế trên và dưới của khay {zone} đang trùng nhau.")

    if req.use_obb_rotate and "angle_deg" in found:
        # Adjust S4 tool rotation around the interpolated wrist orientation.
        rot = max(0, min(180, round(90 + float(found["angle_deg"]))))
        above = [*above[:4], rot]
        down = [*down[:4], rot]

    steps = build_pick_steps(above, down, routes, zone)
    return {
        "slot": slot,
        "camera_uid": uid,
        "zone": zone,
        "tracking_code": found.get("tracking_code"),
        "target": found,
        "prediction": prediction,
        "transit_pose": list(routes["transit"]),
        "steps": steps,
    }


@app.post("/api/pick/test-cycle")
async def run_pick_test_cycle(req: PickTestReq):
    """Dry-run or execute a safe stationary 10-step pick-and-place test (belt stays STOPPED)."""
    plan = _plan_single_pick_cycle(req)
    if req.dry_run:
        return {"ok": True, "dry_run": True, **plan}

    async with arm_session() as stop_id:
        steps = plan["steps"]
        pick_test_state.update(
            running=True,
            state="running",
            message=f"Bắt đầu chu trình test gắp thả vào khay {plan['zone']}.",
            step=0,
            total_steps=len(steps),
            step_label="Đưa tay về điểm trung chuyển",
            zone=plan["zone"],
            target=plan["target"],
        )
        try:
            # First ensure arm starts from transit with gripper open.
            await move_arm_smoothly(plan["transit_pose"], stop_id)
            for item in steps:
                pick_test_state.update(
                    step=item["index"],
                    step_label=item["label"],
                    message=f"Bước {item['index']}/{len(steps)}: {item['label']}",
                )
                await move_arm_smoothly(item["pose"], stop_id)
                await asyncio.sleep(0.15)
            pick_test_state.update(
                running=False,
                state="done",
                message=f"Hoàn tất chu trình gắp thả vào khay {plan['zone']}.",
            )
            return {"ok": True, "dry_run": False, **plan}
        except ValueError as exc:
            pick_test_state.update(
                running=False,
                state="fault",
                message=str(exc),
            )
            raise


@app.get("/api/pick/test-status")
def get_pick_test_status():
    return {
        "pick_test": pick_test_state,
        "pick_auto": pick_controller.status(),
    }


@app.post("/api/pick/auto/camera-trial")
async def start_auto_camera_trial(req: AutoPickReq | None = None):
    global auto_pick_slot
    require_manual()
    slot = _validate_slot(req.slot if req else 0)
    if serial_mgr.belt_state != "STOPPED":
        raise HTTPException(409, "Dừng băng chuyền trước khi chạy thử dừng theo camera.")
    uid, _, image = pick_snapshot(slot)
    vision = belt_background(uid)
    if vision is None:
        raise HTTPException(409, f"Chụp ảnh nền trống cho Camera {slot + 1} trước khi chạy thử.")
    auto_pick_slot = slot
    found = await asyncio.to_thread(vision.locate, image)
    try:
        pick_controller.start_camera_trial(vision, found)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return pick_controller.status()


@app.post("/api/pick/auto/start")
async def start_auto_pick(req: AutoPickReq | None = None):
    global auto_pick_slot
    require_manual()
    slot = _validate_slot(req.slot if req else 0)
    samples_mode = req.samples if req else True
    if serial_mgr.taught_pose is not None:
        raise HTTPException(409, "Chờ đọc xong tư thế servo.")
    if serial_mgr.belt_state != "STOPPED":
        raise HTTPException(409, "Dừng băng chuyền trước khi bật gắp thả tự động.")
    auto_pick_slot = slot
    if samples_mode:
        uid, _, _, belt = sample_camera(slot)
        store = SampleStore(PICK_SAMPLE_DB)
        try:
            pick_controller.start(
                SamplePickVision(uid, belt, compatible_points(store, uid, belt.size), effective_routes(store))
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return pick_controller.status()
    uid, _, image = pick_snapshot(slot)
    setup = pick_setup_from_disk(uid)
    if setup is None or setup.camera_uid != uid:
        raise HTTPException(409, f"Chưa lưu hiệu chuẩn 4 mốc và tư thế cho Camera {slot + 1}.")
    if problem := setup.motion_problem():
        raise HTTPException(409, problem)
    if (image.shape[1], image.shape[0]) != setup.frame_size:
        raise HTTPException(409, "Độ phân giải camera đã đổi. Cần hiệu chuẩn lại.")
    try:
        pick_controller.start(PickVision(setup))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return pick_controller.status()


@app.post("/api/pick/auto/stop")
async def stop_auto_pick():
    serial_mgr.interrupt_arm()
    pick_controller.stop()
    return pick_controller.status()


@app.get("/api/pick/auto/status")
def get_auto_pick_status():
    return pick_controller.status()


def _run_detach_on_slot(
    slot: int,
    image: np.ndarray,
    *,
    detector: str = "hybrid",
    use_tracker: bool = True,
    rescue_crop: bool = True,
    confirm_reads: int = 2,
    max_attempts: int = 5,
) -> dict[str, Any]:
    uid = dual_cam.uids[slot]
    belt_vis = belt_background(uid) if uid else None
    setup = pick_setup_from_disk(uid) if uid else None
    if setup is not None and setup.camera_uid != uid:
        setup = None
    tracker = detach_trackers[slot] if use_tracker else None
    req_confirm = max(1, min(5, confirm_reads))
    req_attempts = max(req_confirm, min(15, max_attempts))
    result = analyze_detach_frame(
        image,
        belt_vision=belt_vis,
        pick_setup=setup,
        detector=detector,
        tracker=tracker,
        rescue_crop=rescue_crop,
        confirm_reads=req_confirm,
        max_attempts=req_attempts,
    )
    result["slot"] = slot
    result["camera_uid"] = uid
    return result


@app.get("/api/detach/live")
def detach_live(
    slot: int = 0,
    detector: Literal["hybrid", "yolo", "background"] = "hybrid",
    after: float | None = None,
    use_tracker: bool = True,
    rescue_crop: bool = True,
    confirm_reads: int = 2,
    max_attempts: int = 5,
):
    slot = _validate_slot(slot)
    jpeg, timestamp = dual_cam.latest_frame(slot)
    if jpeg is None or time.time() - timestamp > 2.0:
        return {"status": "offline", "slot": slot, "camera_uid": dual_cam.uids[slot]}
    if after is not None and after == timestamp:
        return {"status": "unchanged", "slot": slot, "frame_time": timestamp}
    image = decode_jpeg(jpeg)
    if image is None:
        return {"status": "offline", "slot": slot, "camera_uid": dual_cam.uids[slot]}
    result = _run_detach_on_slot(
        slot,
        image,
        detector=detector,
        use_tracker=use_tracker,
        rescue_crop=rescue_crop,
        confirm_reads=confirm_reads,
        max_attempts=max_attempts,
    )
    result["frame_time"] = timestamp
    return result


@app.get("/api/detach/snapshot")
def detach_snapshot(
    slot: int = 0,
    detector: Literal["hybrid", "yolo", "background"] = "hybrid",
    use_tracker: bool = True,
    rescue_crop: bool = True,
    confirm_reads: int = 2,
    max_attempts: int = 5,
):
    slot = _validate_slot(slot)
    uid, jpeg, image = pick_snapshot(slot)
    result = _run_detach_on_slot(
        slot,
        image,
        detector=detector,
        use_tracker=use_tracker,
        rescue_crop=rescue_crop,
        confirm_reads=confirm_reads,
        max_attempts=max_attempts,
    )
    result["camera_uid"] = uid
    result["jpeg"] = base64.b64encode(jpeg).decode("ascii")
    return result


@app.post("/api/detach/rescan/{track_id}")
def detach_rescan(track_id: int, slot: int = 0):
    slot = _validate_slot(slot)
    if not detach_trackers[slot].rescan(track_id):
        raise HTTPException(404, f"Không tìm thấy track #{track_id} trên Camera {slot + 1}.")
    return {"ok": True, "slot": slot, "track_id": track_id}


@app.post("/api/detach/reset")
def detach_reset(slot: int | None = None):
    if slot is None:
        for tracker in detach_trackers:
            tracker.reset()
        return {"ok": True, "reset": "all"}
    slot = _validate_slot(slot)
    detach_trackers[slot].reset()
    return {"ok": True, "reset": slot}


def capture_store() -> RealCaptureStore:
    return RealCaptureStore(DETACH_CAPTURE_DIR)


@app.get("/api/detach-train/list")
def detach_train_list(
    category: str | None = None,
    camera_tag: str | None = None,
    limit: int = 300,
):
    return capture_store().list_items(
        category=category or None,
        camera_tag=camera_tag or None,
        limit=limit,
    )


@app.post("/api/detach-train/capture")
def detach_train_capture(req: DetachTrainCaptureReq):
    slot = _validate_slot(req.slot)
    uid, jpeg, image = pick_snapshot(slot)
    store = capture_store()
    record = store.save(
        jpeg=jpeg,
        frame_size=(image.shape[1], image.shape[0]),
        slot=slot,
        camera_uid=uid,
        category=req.category,
        subcategory=req.subcategory,
        note=req.note,
    )
    summary = store.list_items(limit=1)
    return {"ok": True, "item": record, "counts": summary["counts"], "storage_dir": summary["storage_dir"]}


@app.get("/api/detach-train/image/{item_id}")
def detach_train_image(item_id: str):
    jpeg = capture_store().read_image(item_id)
    if jpeg is None:
        raise HTTPException(404, "Không tìm thấy ảnh đã chụp.")
    return Response(jpeg, media_type="image/jpeg")


@app.delete("/api/detach-train/item/{item_id}")
def detach_train_delete(item_id: str):
    store = capture_store()
    if not store.delete_item(item_id):
        raise HTTPException(404, "Không tìm thấy ảnh cần xóa.")
    return {"ok": True, "counts": store.list_items(limit=1)["counts"]}


@app.delete("/api/detach-train/clear")
def detach_train_clear(category: str | None = None, camera_tag: str | None = None):
    store = capture_store()
    removed = store.clear(category=category or None, camera_tag=camera_tag or None)
    return {"ok": True, "removed": removed, "counts": store.list_items(limit=1)["counts"]}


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
