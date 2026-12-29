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
from dataclasses import replace
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import cv2
import numpy as np
import serial
import serial.tools.list_ports
from fastapi import Request, FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel

BASE_DIR = Path(__file__).resolve().parent
CAM_HELPER = Path(os.environ.get("HTTM_CAM_HELPER", BASE_DIR / "cam_capture"))
CAM_FRAME_TTL = 5.0
WAIT_FOR_IPHONE = os.environ.get("HTTM_SIDE_CAMERA") == "iphone"

# Include the repository root when this file is run directly.
if not __package__:
    sys.path.insert(0, str(BASE_DIR.parent))

from backend.app.hardware.serial_transport import SerialTransport
from test_server.arm_kinematics import ArmGeometry, ArmSetup, GripRequest, JogRequest, JointJogRequest
from test_server.batch_scan import BatchScan
from test_server.parcel_history import EventWriter, ParcelHistory
from test_server.web_build import DIST, PAGES, ensure_web_build
from test_server import deepseek_advisor
from test_server.taught_line import AUTO_BELT_SPEED_PCT, TaughtLine
from test_server.pick_history import PickHistory
from test_server.grasp_observation import measure_open_grip, stationary_cylinder
from test_server.visual_gate import check_object_position, manual_references
from test_server.belt_detection import (
    BeltVision,
    ParcelOBBLocator,
    detect_green_belt_quad,
    locate_parcel_smart,
)
from test_server.detail_qr import detail_codes, preview_codes
from test_server.detach import ParcelTracker, analyze_detach_frame, line_overlay
from test_server.detach_train import DEFAULT_CAPTURE_DIR, RealCaptureStore
from test_server.pick_controller import PickController, read_zone
from test_server.box_line import (
    BoxLine, BINS, HOME as BOX_HOME, QR_READ_POSE, VALIDATED_ERR_BIN,
    DifficultAngleError, conveyor_spec, detect_belt_geometry,
)
from test_server.pick_samples import ROUTE_NAMES, SampleDraft, SampleMap, SamplePickVision, SampleStore
from test_server.teach import BOX_GROUP, match_box
from test_server.teach import EDGE_GUIDES, EDGE_RADIUS, EDGE_RADII, RAIL_MARKS, Frame, TeachStore, match_trial, preview_point, validate_cylinder, normalize_cylinder
from test_server.view_alignment import check_view, lift_view, project, rectify, same_camera_model
from test_server.picking import (
    ZONES,
    PickSetup,
    PickVision,
    build_pick_steps,
    decode_jpeg,
    interpolate_pick_poses,
    stable_target,
)

PICK_SETUP_FILE = BASE_DIR / "pick_setup.json"
BELT_BACKGROUND_FILE = BASE_DIR / "belt_background.json"
ARM_SETUP_FILE = BASE_DIR / "arm_setup.json"
TEACH_DB = BASE_DIR / "teach.sqlite3"
REPORT_PROFILE_FILE = BASE_DIR / "report_profile.json"
teach_frames: dict[str, Frame] = {}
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
        cams_list.sort(
            key=lambda c: (0 if c.get("is_usb") else 1 if c.get("is_continuity") else 2, c.get("uid", ""))
        )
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
        self.pwm_outputs = None
        self.arm_capability = "waiting"
        self.arm_smooth_ready = False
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
        self.pwm_outputs = None
        self.arm_capability = "waiting"
        self.arm_smooth_ready = False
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
        elif not line.startswith("SORT:POSE:"):
            self._push_log("RX", line)
        if self.taught_pose and not self.taught_pose.done():
            if line in {"READY", "LOG:EMERGENCY_STOP", "ERROR:LINK_LOST"}:
                self.interrupt_arm()
            elif line == "ERROR:UNKNOWN_CMD:" + self.pose_command:
                self.taught_pose.set_exception(ValueError("Firmware hiện tại chưa hỗ trợ lệnh này."))
            elif (self.pose_command == "HOME" or self.pose_command.startswith(("ARM:MOVE:", "ARM:SMOOTH:", "SERVO:"))) and line.startswith("ERROR:ARM_"):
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
            if self.sensor_input.get("status") == "ready":
                self.sensor_input = {**self.sensor_input, "active": True, "at": now}
        elif line in {"SORT:HELD_CAMERA", "SORT:HELD_IR"}:
            self.belt_state = "STOPPED"
            if line == "SORT:HELD_IR" and self.sensor_input.get("status") == "ready":
                self.sensor_input = {**self.sensor_input, "active": True, "at": now}
        elif line in {"SORT:READY", "SORT:DONE"}:
            self.belt_state = "RUNNING"
            self.sensor_blocked = False
        elif line in {"LOG:EMERGENCY_STOP", "ERROR:SORT_LINK_LOST", "ERROR:LINK_LOST"}:
            self.belt_state = "STOPPED"
            self.belt_rpm = 0.0
        elif line == "SENSOR:CLEAR":
            self.sensor_blocked = False
            self.last_ir_event = {"blocked": False, "at": now}
            if self.sensor_input.get("status") == "ready":
                self.sensor_input = {**self.sensor_input, "active": False, "at": now}
        elif line == "ERROR:UNKNOWN_CMD:SENSOR:STATUS":
            self.sensor_input = {"status": "unsupported"}
        elif line.startswith("ARM:DIAG:"):
            bits = line.partition("outputs=")[2].split(",")[0]
            self.pwm_outputs = bits if len(bits) == 6 and set(bits) <= {"0", "1"} else None
        elif line.startswith("ARM:CAPS:XYZ1"):
            self.arm_capability = "ready"
            self.arm_smooth_ready = "SMOOTH1" in line
        elif line == "PROTO:2":
            self.protocol = 2
        elif line == "ERROR:UNKNOWN_CMD:PROTO?":
            self.protocol = 1
        elif line == "ERROR:UNKNOWN_CMD:ARM:CAPS":
            self.arm_capability = "unsupported"
            self.arm_smooth_ready = False
        elif line == "ERROR:BELT_STALL":
            self.belt_stalled = True
        elif line.startswith("SENSOR_LEVEL:"):
            fields = dict(item.split("=", 1) for item in line.split(":", 1)[1].split(",") if "=" in item)
            if fields.get("level") in {"HIGH", "LOW"} and fields.get("active") in {"0", "1"}:
                self.sensor_input = {
                    "status": "ready", "level": fields["level"], "active": fields["active"] == "1",
                    "gpio": fields.get("gpio"), "role": fields.get("role"), "at": now,
                    "ir_sort": fields.get("ir_sort") == "1",
                    "visual_gate": fields.get("visual_gate") == "1",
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
        self.detail_jpeg = [None, None]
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
                self.detail_jpeg[slot] = None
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
                # The camera helper writes packets only. Windows can supply a closed
                # console input handle when the server runs without a terminal.
                proc = subprocess.Popen(
                    cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, bufsize=0,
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
                if channel >= 4 or not 0 < length <= 10_000_000:
                    raise ValueError("Invalid camera packet.")
                payload = self._read_exact(stdout, length)
                if not payload:
                    break
                slot = channel % 2
                with self._conds[slot]:
                    if stopped.is_set():
                        break
                    if windows and channel >= 2:
                        self.errors[slot] = payload.decode("utf-8", errors="replace")
                        self.latest_jpeg[slot] = None
                        self._conds[slot].notify_all()
                        continue
                    frame_time = time.time()
                    if windows:
                        frame_time, = struct.unpack_from(">d", payload)
                        payload = payload[8:]
                    detail = None
                    if not windows and channel >= 2:
                        n, = struct.unpack_from(">I", payload)
                        if not 0 < n < len(payload)-4:
                            raise ValueError("Invalid paired camera packet.")
                        payload, detail = payload[4:4+n], payload[4+n:]
                    self.detail_jpeg[slot] = detail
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
        return self.paired_frame(slot)[:2]

    def paired_frame(self, slot: int):
        with self._conds[slot]:
            frame_time = self.last_frame_ts[slot]
            if time.time() - frame_time > CAM_FRAME_TTL:
                return None, frame_time, None
            return self.latest_jpeg[slot], frame_time, self.detail_jpeg[slot]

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
parcel_history = None
event_writer = None
batch_scan = BatchScan(lambda slot: (dual_cam.uids[slot], *dual_cam.paired_frame(slot)),
                       lambda msg: serial_mgr._push_log("AUTO", msg))
pick_controller = PickController(
    lambda cmd: serial_mgr.send(cmd, log=cmd != "SORT:POSE"),
    lambda: serial_mgr.connected and time.time()-serial_mgr.last_uart_report < 4,
    lambda: dual_cam.uids[auto_pick_slot],
    lambda: dual_cam.paired_frame(auto_pick_slot),
    report=lambda msg: serial_mgr._push_log("AUTO", msg),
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


def persist_pick(action, attempt, *args):
    if action == "begin_box":
        code, zone, stamp, center = args
        if batch_scan.active and batch_scan.slot == auto_pick_slot:
            batch_scan.begin_box(attempt, center, stamp)
        action, args = "begin_pick", (code, zone, stamp)
    if action == "resolve_pick":
        code, zone, stamp, shipment = args
        event = batch_scan.finish_box(attempt, code, zone, stamp, shipment)
        event_writer.submit(action, attempt, event, code, zone)
        return
    if action == "end_pick" and batch_scan.box_attempt and batch_scan.box_attempt[0] == attempt:
        batch_scan.box_attempt = None
    if action == "begin_pick":
        code, zone, stamp = args
        key = ("code", code)
        event = None
        if (code and batch_scan.active and batch_scan.slot == auto_pick_slot
                and abs(batch_scan.seen.get(key, 0) - stamp) < 4):
            event = batch_scan.events.get(key)
        event_writer.submit(action, attempt, event, code, zone, stamp)
    else:
        event_writer.submit(action, attempt, *args)


def handle_hardware_line(line: str):
    if line == "READY" and not pick_controller.active:
        serial_mgr.initial_stop_pending = True
        serial_mgr.belt_state = "UNKNOWN"
        serial_mgr.protocol = None
        serial_mgr.arm_capability = "waiting"
        serial_mgr.arm_smooth_ready = False
        serial_mgr.sensor_input = {"status": "waiting"}
        serial_mgr.servo_pose_reported = False
        serial_mgr.send("STOP")
    elif line == "PROTO:2":
        serial_mgr.send("LINK:PING", log=False)
    if pick_controller.active:
        completed = pick_controller.completed
        if pick_controller.guided and line == "SORT:DONE":
            serial_mgr.belt_state = "STOPPED"
        pick_controller.on_serial(line)
        if line == "SORT:DONE" and pick_controller.completed > completed:
            zone = (pick_controller.target or {}).get("zone", "ERROR")
            serial_mgr._push_log("AUTO", f"Đã hoàn tất chu trình #{pick_controller.completed} · {zone}")


async def poll_serial_status(wait_for_port=""):
    while True:
        # A restart with the USB hub absent may wait for the exact previous
        # controller. Never resume Auto or retry after a manual disconnect.
        if wait_for_port and not serial_mgr.connected and serial_mgr.port == wait_for_port:
            if wait_for_port in detect_serial_ports() and not pick_controller.active and not serial_mgr.arm_busy:
                serial_mgr.connect(wait_for_port)
        if serial_mgr.connected:
            wait_for_port = ""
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
    if WAIT_FOR_IPHONE:
        # Reserve slot 1 for the side view. Never substitute a built-in camera.
        cameras = [c for c in cameras if c.get("connected", True) and c.get("is_usb")
                   and not c.get("is_continuity")]
    limit = 1 if WAIT_FOR_IPHONE or os.environ.get("HTTM_SIDE_CAMERA") == "off" else 2
    return sorted(cameras, key=lambda c: (c["uid"] != taught, not same_camera_model(c["uid"], taught)))[:limit]


def attach_side_camera(devices):
    if (not WAIT_FOR_IPHONE or dual_cam.uids[1] or pick_controller.active
            or serial_mgr.arm_busy or pick_test_state["running"]
            or serial_mgr.belt_state != "STOPPED" or serial_mgr.belt_rpm != 0):
        return
    phones = [c for c in devices if c.get("is_continuity") and c.get("connected", True)
              and c["uid"] != dual_cam.uids[0]]
    if len(phones) == 1:
        phone = phones[0]
        dual_cam.labels[1] = f"{phone['name']} ({phone['model']})"
        dual_cam.start(uid1=phone["uid"])


def replacement_camera(uid, cameras, other_uid):
    matches = [c for c in cameras if c.get("connected", True) and c.get("is_usb")
               and c["uid"] != other_uid and same_camera_model(c["uid"], uid)]
    return next((c for c in matches if c["uid"] == uid), matches[0] if len(matches) == 1 else None)


async def reconnect_webcam():
    """Refresh a lost USB input only while idle. Never restart an Auto cycle."""
    global available_cameras
    while True:
        await asyncio.sleep(4)
        if pick_controller.active or serial_mgr.arm_busy or pick_test_state["running"]:
            continue
        selected = tuple(dual_cam.uids)
        if WAIT_FOR_IPHONE and not selected[1]:
            devices = await asyncio.to_thread(list_cameras)
            if devices and selected == tuple(dual_cam.uids):
                available_cameras = devices
                attach_side_camera(devices)
                if dual_cam.uids[1]:
                    continue
        for slot, uid in enumerate(selected):
            if not uid.startswith("0x") or dual_cam.latest_frame(slot)[0] is not None:
                continue
            devices = await asyncio.to_thread(list_cameras)
            if not devices:
                continue
            available_cameras = devices
            cam = replacement_camera(uid, devices, selected[1-slot])
            if (not cam or selected != tuple(dual_cam.uids) or dual_cam.latest_frame(slot)[0] is not None
                    or pick_controller.active or serial_mgr.arm_busy or pick_test_state["running"]):
                continue
            dual_cam.labels[slot] = f"{cam['name']} ({cam['model']})"
            dual_cam.start(**{f"uid{slot}": cam["uid"]})
            break


@asynccontextmanager
async def lifespan(app: FastAPI):
    global available_cameras, parcel_history, event_writer
    await asyncio.to_thread(ensure_web_build)
    PickHistory(TeachStore(TEACH_DB)).recover()
    serial_mgr.set_loop(asyncio.get_running_loop())
    serial_mgr.on_line = handle_hardware_line
    pinned = os.environ.get("HTTM_ESP32_PORT", "")
    if pinned and pinned not in detect_serial_ports():
        serial_mgr.port = pinned
    elif serial_mgr.connect(pinned or None)[0]:
        serial_mgr.send("STOP")
    available_cameras = await asyncio.to_thread(list_cameras)
    ref = TeachStore(TEACH_DB).reference("Mặc định")
    chosen = startup_cameras(available_cameras, [{"camera_uid": ref["camera"]}] if ref
                             else SampleStore(PICK_SAMPLE_DB).points())
    uids = [chosen[i]["uid"] if i < len(chosen) else "" for i in range(2)]
    for slot in range(2):
        dual_cam.labels[slot] = (
            f"{chosen[slot]['name']} ({chosen[slot]['model']})" if slot < len(chosen) else "OFF"
        )
    # Bật cả 2 camera khi có đủ thiết bị; nếu USB bị nghẽn, đổi sang chế độ luân phiên trên web.
    dual_cam.start(uid0=uids[0], uid1=uids[1], parallel=True)
    if not uids[0] and ref and WAIT_FOR_IPHONE and ref["camera"].startswith("0x"):
        # Keep the calibrated USB camera selected so reconnect_webcam can
        # restore its stream on a cold start without opening the laptop camera.
        dual_cam.uids[0] = ref["camera"]
    telemetry = asyncio.create_task(poll_serial_status(pinned if not serial_mgr.connected else ""))
    reconnect = asyncio.create_task(reconnect_webcam())
    try:
        if parcel_history is None:
            parcel_history = await asyncio.to_thread(ParcelHistory)
        event_writer = await asyncio.to_thread(EventWriter, parcel_history)
        batch_scan.persist = event_writer.submit
        pick_controller.event_sink = persist_pick
        # Load and initialize the locator before accepting Auto commands.
        locator = ParcelOBBLocator.default()
        if locator.available:
            try:
                await asyncio.to_thread(locator.locate, np.zeros((480,640,3), np.uint8))
            except Exception as exc:
                serial_mgr._push_log("ERR", f"Không khởi tạo được bộ định vị: {exc}")
        yield
    finally:
        batch_scan.stop()
        telemetry.cancel()
        reconnect.cancel()
        serial_mgr.disconnect()
        dual_cam.stop()
        batch_scan.persist = pick_controller.event_sink = None
        if event_writer:
            await asyncio.to_thread(event_writer.close)
            event_writer = None


_station = FastAPI(title="Temporary Hardware Test Server", lifespan=lifespan)


class CommandReq(BaseModel):
    command: str


class ConnectReq(BaseModel):
    port: str


class CamSelectReq(BaseModel):
    uid: str


class CamModeReq(BaseModel):
    parallel: bool
    uids: tuple[str, str] | None = None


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
    mode: Literal["samples", "calibrated", "taught"] = "samples"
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


_station.mount("/assets", StaticFiles(directory=DIST / "assets", check_dir=False), name="assets")


def station_page(name):
    async def serve():
        return FileResponse(DIST / f"{name}.html", media_type="text/html", headers={"Cache-Control": "no-store"})
    return serve


for page in PAGES:
    _station.add_api_route("/" if page == "index" else "/" + page, station_page(page),
                      methods=["GET"], name=page, include_in_schema=False)


def box_config(slot, *, lift_qr="off", allow_err_bin=None, continuous=True):
    if slot != 0:
        raise HTTPException(409, "Hộp IR sử dụng camera trên.")
    uid, _, image = pick_snapshot(slot)
    store = TeachStore(TEACH_DB)
    ref = store.reference(BOX_GROUP)
    view = check_view(ref, uid, image)
    belt = detect_belt_geometry(image)
    if view["state"] != "ok" and not belt["visible"]:
        raise HTTPException(409, "Chưa thấy mặt băng chuyền xanh trong khung camera. Chỉnh camera nhìn thấy băng chuyền.")
    if not ParcelOBBLocator.default().available or serial_mgr.arm_capability != "ready" or serial_mgr.protocol != 2:
        raise HTTPException(409, "Cần bộ định vị và ESP32 hỗ trợ di chuyển từng bước.")
    points = store.mapping(uid, image.shape[1::-1], BOX_GROUP).points
    if not points and ref is not None:
        points = store.mapping(ref["camera"], (ref["width"], ref["height"]), BOX_GROUP).points
    try:
        return BoxLine(
            uid, ref, points, execute_box,
            lift_qr=lift_qr, allow_err_bin=allow_err_bin, err_bin=VALIDATED_ERR_BIN, continuous=continuous,
        )
    except (ValueError, OSError) as exc:
        raise HTTPException(409, str(exc)) from exc


async def box_diagnosis(vision, issue, found):
    """One asynchronous, numeric-only diagnosis per cycle. Never supplies a servo target."""
    try:
        action = {
            "qr": "contrast",
            "position": "verify",
            "alignment": "verify" if (found.get("belt") or {}).get("visible") else "restore_view",
            "multiple": "clear_view",
            "cycle": "verify",
        }.get(issue, "verify")
        belt = found.get("belt")
        data = dict(issue=issue, local_action=action, ir_blocked=bool(serial_mgr.sensor_input.get("active")),
                    box_lifts=deepseek_advisor.box_context(getattr(vision, "all_points", vision.points)),
                    aligned=bool(found.get("aligned", issue != "alignment")),
                    belt_visible=bool(belt.get("visible")) if isinstance(belt, dict) else True,
                    ir_grasp_profile=conveyor_spec())
        if isinstance(belt, dict):
            data["conveyor"] = belt
        if "center_px" in found:
            data["center_px"] = [round(float(n), 1) for n in found["center_px"]]
        if "error_px" in found and "drift_px" in found:
            data.update(residual_px=found["error_px"], drift_px=found["drift_px"])
        if issue == "alignment":
            jpeg, _, _ = pick_controller.frame()
            data.update((await asyncio.to_thread(deepseek_advisor.measure, vision.ref,
                                                  vision.setup.camera_uid, decode_jpeg(jpeg), None))[0])
        result = await advisor.analyze(data, action, "Đang kiểm tra lại ảnh tại máy.", min_interval=3.0)
        if pick_controller.vision is not vision:
            return
        if issue == "qr" and result["action"] in ("red_channel", "contrast"):
            vision.recovery = result["action"]
        source = "DeepSeek" if result["source"] == "deepseek" else "Tại máy"
        serial_mgr._push_log("AUTO", source + " · " + (result.get("reason") or result["recommendation"]))
    except Exception:
        serial_mgr._push_log("AUTO", "Tiếp tục kiểm tra tại máy khi chẩn đoán không có kết quả.")


async def execute_box(controller, vision, found, before, plan, zone, *, belt_reading=None):
    """Run one pick after the IR hold. The controller handles retries and reporting."""
    lift_qr = getattr(vision, "lift_qr", "off")
    err_target = vision.validated_err_target() if hasattr(vision, "validated_err_target") else None
    if zone is None:
        if lift_qr != "fallback":
            raise ValueError("Sai khay hoặc tay chưa ở HOME.")
        if belt_reading is not None and getattr(vision, "expected_zone", None) not in (None, belt_reading[0]):
            raise ValueError("QR khác khay dự kiến. Chưa hạ tay.")
    elif zone == "ERR":
        if err_target is None:
            raise ValueError("Chưa có đường đi khay ERR được xác thực.")
    else:
        if getattr(vision, "expected_zone", None) not in (None, zone):
            raise ValueError("QR khác khay dự kiến. Chưa hạ tay.")
        if zone not in BINS:
            raise ValueError("Sai khay hoặc tay chưa ở HOME.")
    measured = getattr(vision, "measured", False)
    continuous_flex = bool(not measured and getattr(vision, "continuous", False) and not found.get("aligned", True))
    stop_id = serial_mgr.arm_stop_id
    if await serial_mgr.read_pose() != BOX_HOME:
        if continuous_flex:
            await move_arm_smoothly(BOX_HOME, stop_id)
        else:
            raise ValueError("Sai khay hoặc tay chưa ở HOME.")

    def report(text):
        if getattr(controller, "report", None):
            controller.report(text)
        elif hasattr(serial_mgr, "_push_log"):
            serial_mgr._push_log("AUTO", text)

    def guard():
        check_arm_session(stop_id)
        jpeg, stamp, *_ = controller.frame()
        if (controller.vision is not vision or controller.state != "picking" or not controller.connected()
                or controller.camera_uid() != vision.setup.camera_uid or not jpeg or not 0 <= time.time()-stamp < .8):
            raise ValueError("Mất hình, mất kết nối hoặc lượt gắp đã đổi.")

    async def occupied():
        guard()
        sensor = serial_mgr.sensor_input
        if sensor.get("active") and time.time() - sensor.get("at", 0) > 2:
            # Refresh stale IR reading before rejecting an occupied hold.
            serial_mgr.send("SENSOR:STATUS", log=False)
            wait_until = time.monotonic() + 0.5
            while time.monotonic() < wait_until:
                await asyncio.sleep(0.05)
                guard()
                sensor = serial_mgr.sensor_input
                if time.time() - sensor.get("at", 0) <= 2:
                    break
        if not sensor.get("active") or time.time()-sensor.get("at", 0) > 2:
            raise ValueError("IR không còn xác nhận hộp.")

    async def move(pose):
        guard()
        await move_arm_smoothly(pose, stop_id)
        guard()

    async def inspect(opened):
        last = time.time() + .18
        deadline = time.monotonic() + 3
        checks = []
        reason = "Chưa có đủ ảnh mới để xác nhận."
        while time.monotonic() < deadline:
            await asyncio.sleep(.04)
            guard()
            jpeg, stamp, *_ = controller.frame()
            if not jpeg or stamp <= last or time.time()-stamp > .15:
                continue
            last = stamp
            frame = decode_jpeg(jpeg)
            if frame is None:
                continue
            if opened:
                await occupied()
                try:
                    pins = await asyncio.to_thread(vision.check_open, before, frame, found)
                except ValueError as exc:
                    reason = str(exc)
                    checks.clear()
                    continue
                checks.append(pins)
                if np.ptp(checks, axis=0).max() > 4:
                    checks = [pins]
            else:
                ir_clear = (not serial_mgr.sensor_input.get("active", True)
                            and serial_mgr.sensor_input.get("at", 0) >= raised_at)
                if found.get("aligned", True):
                    result = await asyncio.to_thread(ParcelOBBLocator.default().locate, frame, reject_glare=True)
                    belt_clear = result["status"] == "empty"
                else:
                    belt_now = await asyncio.to_thread(detect_belt_geometry, frame)
                    belt_clear = bool(belt_now.get("visible"))
                    if belt_clear and "center_px" in found and not found.get("belt_only_fallback"):
                        result = await asyncio.to_thread(ParcelOBBLocator.default().locate, frame, reject_glare=True)
                        if result.get("status") == "located" and "center_px" in result:
                            if np.linalg.norm(np.subtract(result["center_px"], found["center_px"])) <= 35:
                                belt_clear = False
                if not belt_clear or not ir_clear:
                    reason = "Chưa xác nhận băng trống sau khi nâng. Đã dừng trước khi xoay."
                    checks.clear()
                    continue
                checks.append(True)
            if time.time()-stamp > .25:
                checks.clear()
            if len(checks) >= 3:
                return
        raise ValueError(reason)

    async def read_lifted_qr(expected_reading, confirmed_belt_zone):
        guard()
        if await serial_mgr.read_pose() != qr_pose:
            raise ValueError("Tay máy chưa đúng vị trí đưa hộp đọc QR.")
        last = time.time() + vision.lift_qr_settle
        deadline = time.monotonic() + vision.lift_qr_timeout
        previous_lifted = None
        candidate = None
        controller.message = "Đang đọc lại 2 ảnh QR mới tại vị trí đưa hộp."
        while time.monotonic() < deadline:
            await asyncio.sleep(.04)
            guard()
            jpeg, stamp, *detail = controller.frame()
            if not jpeg or stamp <= last or not 0 <= time.time()-stamp <= .5:
                continue
            last = stamp
            frame = await asyncio.to_thread(decode_jpeg, jpeg)
            if frame is None:
                continue
            try:
                lifted = await asyncio.to_thread(vision.locate_qr_pose, frame, found)
            except ValueError:
                previous_lifted = None
                candidate = None
                continue
            if lifted.get("status") != "located" or TaughtLine.ambiguous_reflection(lifted):
                # Fallback direct QR scan in QR_POSE_BOUNDS when box is dark/taped and OBB misses at QR pose.
                if continuous_flex:
                    fallback_contour = np.array([[150, 40], [540, 40], [540, 380], [150, 380]], dtype=np.int32)
                    try:
                        direct_reading = await asyncio.to_thread(
                            vision.read_qr_in_box, frame, fallback_contour, detail[0] if detail else None, read_zone,
                        )
                    except ValueError:
                        direct_reading = None
                    if direct_reading is not None and (expected_reading is None or direct_reading == expected_reading):
                        if candidate is None:
                            candidate = direct_reading
                            controller.message = "Đang xác nhận mã 1/2 tại vị trí đưa hộp."
                            continue
                        if direct_reading == candidate:
                            return direct_reading
                        candidate = None
                        continue
                previous_lifted = None
                candidate = None
                continue
            stable = previous_lifted is not None and stable_target(previous_lifted, lifted, vision.setup.frame_size[0])
            if not stable:
                candidate = None
            contour = lifted["parcel"]
            try:
                reading = await asyncio.to_thread(
                    vision.read_qr_in_box, frame, contour, detail[0] if detail else None, read_zone,
                )
            except ValueError:
                if lift_qr == "fallback" and err_target is not None:
                    previous_lifted = lifted
                    candidate = None
                    continue
                raise
            guard()
            if time.time() - stamp > 1.5:
                previous_lifted = None
                candidate = None
                continue
            if reading is None:
                previous_lifted = lifted
                continue
            if expected_reading is not None and reading != expected_reading:
                if lift_qr == "fallback" and err_target is not None:
                    previous_lifted = lifted
                    candidate = None
                    continue
                raise ValueError("Mã QR tại vị trí lift không khớp mã đã đọc trên băng. Đã dừng tại lift.")
            if confirmed_belt_zone is not None and reading[0] != confirmed_belt_zone:
                raise ValueError("Miền QR tại vị trí lift khác miền đã xác nhận trên băng. Đã dừng tại lift.")
            if candidate is not None and reading != candidate:
                if lift_qr == "fallback" and err_target is not None:
                    previous_lifted = lifted
                    candidate = None
                    continue
                raise ValueError("Mã QR trên hai ảnh tại vị trí lift không trùng nhau. Đã dừng tại lift.")
            if candidate is None:
                candidate = reading
                previous_lifted = lifted
                controller.message = "Đang xác nhận mã 1/2 tại vị trí đưa hộp."
                continue
            if stable:
                return reading
        return None

    grip, lift = plan["pose"], plan["above_pose"]
    hold_angle = int(grip[5])
    qr_pose = lift if measured else QR_READ_POSE + [hold_angle]
    yaw = grip[0]
    waypoint_base = list(plan["waypoint_pose"][:5]) if plan.get("waypoint_pose") else [yaw, 45, 60, 103, 90]
    mid_base = list(plan["mid_pose"][:5]) if plan.get("mid_pose") else None
    waypoint = waypoint_base + [55]
    mid_approach = (mid_base + [55]) if mid_base is not None else [yaw, 20, 24, 132, 90, 55]
    approach = lift[:5]+[55]
    if continuous_flex:
        try:
            await occupied()
        except ValueError:
            return "RETRY"
    else:
        await occupied()
    if zone == "ERR":
        controller.message = "Không đọc được QR · đang tiếp cận hộp với kẹp mở để chuyển sang khay ERR."
    elif zone is not None:
        controller.message = f"QR {zone} · đang tiếp cận hộp với kẹp mở."
    else:
        controller.message = "Chưa rõ QR trên băng · đang tiếp cận hộp với kẹp mở để đưa lên đọc QR."
    approach_path = (waypoint, mid_approach, approach, grip[:5]+[55])
    return_path = (waypoint, BOX_HOME)
    if measured:
        # Open at clearance, turn the base at lift height and only then lower.
        entry = ([77,45,60,103,90,90], [77,45,60,103,90,55], [77,28,36,122,90,55], waypoint)
        approach_path = (*entry, approach, mid_approach, grip[:5]+[55])
        return_path = (*reversed(entry), BOX_HOME)
    for pose in approach_path:
        if not continuous_flex:
            await occupied()
        await move(pose)
    if continuous_flex:
        await asyncio.sleep(0.25)
        guard()
    else:
        controller.message = "Đang xác nhận hai má kẹp trên ba ảnh mới."
        await inspect(True)
        await occupied()
        if await serial_mgr.read_pose() != grip[:5]+[55]:
            raise ValueError("Góc kẹp mở đã thay đổi.")
    if getattr(serial_mgr, "arm_smooth_ready", False):
        await move(grip[:5] + [hold_angle])
        if hold_angle > 90:
            await asyncio.sleep(0.25)
    else:
        close_steps = [a for a in (70, 82, 90) if a < hold_angle] + [hold_angle]
        for angle in close_steps:
            await move(grip[:5]+[angle])
        if hold_angle > 90:
            await asyncio.sleep(0.45)
    if measured:
        await move(plan["mid_pose"])
        mid_base = None
    await move(lift)
    if measured:
        lifted_at = time.time()
        serial_mgr.send("SENSOR:STATUS", log=False)
        for _ in range(20):
            await asyncio.sleep(.05)
            guard()
            sensor = serial_mgr.sensor_input
            if sensor.get("at", 0) >= lifted_at and sensor.get("active") is False:
                break
        else:
            raise ValueError("Chưa thấy IR trống sau khi nâng. Đã dừng trước khi xoay.")

    if zone == "ERR":
        target = err_target
        vision.last_lift_qr = dict(mode=lift_qr, status="err_routed", zone="ERR")
    else:
        target = BINS[zone] if zone is not None else None
    if lift_qr == "verify":
        if mid_base is not None:
            await move(mid_base + [hold_angle])
        controller.message = "Đang đưa hộp lên vị trí đọc đối chiếu QR trước camera."
        if qr_pose != lift:
            await move(qr_pose)
        lifted_reading = await read_lifted_qr(belt_reading, zone)
        if lifted_reading is not None:
            vision.last_lift_qr = dict(mode="verify", status="matched", zone=lifted_reading[0])
            report(f"Đọc đối chiếu QR tại vị trí đưa hộp khớp mã trên băng ({zone}).")
        else:
            vision.last_lift_qr = dict(mode="verify", status="unreadable", zone=zone)
            report(f"Chưa đọc lại được QR tại vị trí đưa hộp · giữ mã {zone} đã xác nhận trên băng.")
    elif lift_qr == "fallback" and zone is None:
        if mid_base is not None:
            await move(mid_base + [hold_angle])
        controller.message = "Đang đưa hộp lên vị trí đọc QR trước camera."
        if qr_pose != lift:
            await move(qr_pose)
        lifted_reading = await read_lifted_qr(belt_reading, None)
        if lifted_reading is not None:
            zone = lifted_reading[0]
            if getattr(vision, "expected_zone", None) not in (None, zone):
                raise ValueError("QR tại vị trí lift khác khay dự kiến. Đã dừng tại lift.")
            if zone not in BINS:
                raise ValueError("Miền QR tại vị trí lift không hợp lệ. Đã dừng tại lift.")
            target = BINS[zone]
            vision.lifted_reading = lifted_reading
            vision.last_lift_qr = dict(mode="fallback", status="confirmed", zone=zone)
            if isinstance(getattr(controller, "target", None), dict):
                controller.target["zone"] = zone
            if getattr(controller, "qr_ms", None) is None and getattr(controller, "held_at", 0):
                controller.qr_ms = round(1000 * (time.monotonic() - controller.held_at))
            report(f"Đã xác nhận QR {zone} trên 2 ảnh mới tại vị trí đưa hộp.")
        else:
            err_pose = vision.validated_err_target()
            if err_pose is not None:
                zone = "ERR"
                target = err_pose
                vision.last_lift_qr = dict(mode="fallback", status="err_routed", zone="ERR")
                if isinstance(getattr(controller, "target", None), dict):
                    controller.target["zone"] = "ERR"
                report("Chưa đọc được QR tại vị trí đưa hộp · chuyển mặc định sang khay ERR để xử lý lại.")
            else:
                vision.last_lift_qr = dict(mode="fallback", status="unreadable_stopped", zone=None)
                raise ValueError("Chưa xác nhận được 2 ảnh QR tại vị trí đưa hộp và chưa có đường đi khay ERR được xác thực. Đã dừng tại lift để kiểm tra.")
    elif mid_base is not None:
        await move(mid_base + [hold_angle])

    await move(waypoint_base+[hold_angle])
    raised_at = time.time()
    serial_mgr.send("SENSOR:STATUS", log=False)
    controller.message = "Kiểm tra IR và ảnh băng sau khi nâng."
    try:
        await inspect(False)
    except ValueError:
        if not continuous_flex:
            raise
        # Box was not lifted off IR: open gripper, return cleanly to HOME, and let continuous Auto keep running!
        controller.message = "Chưa nhấc được hộp · về HOME và tự chạy tiếp Auto."
        await move(waypoint)
        await move(BOX_HOME)
        return "RETRY"
    controller.message = f"Đang đưa hộp tới khay {zone}."
    turned = target[:1] + waypoint_base[1:5]
    await move(turned+[hold_angle])
    await move(target+[hold_angle])
    hold_sec = 0.6 if continuous_flex else 1.5
    controller.message = f"Đã tới khay {zone} · giữ kẹp {hold_sec:g} giây trước khi thả."
    await asyncio.sleep(hold_sec)
    controller.message = f"Đang mở kẹp tại khay {zone}."
    await move(target+[55])
    controller.message = "Đang trở về HOME."
    for pose in (turned+[55], *return_path):
        await move(pose)
    return zone


def line_pick_config(slot: int):
    """Choose an existing, complete pick configuration. Never infer drop-off angles."""
    uid, _, image = pick_snapshot(slot)
    size = image.shape[1::-1]
    setup = pick_setup_from_disk(uid)
    if setup and setup.camera_uid == uid and setup.frame_size == size and not setup.motion_problem():
        return PickVision(setup)
    store = SampleStore(PICK_SAMPLE_DB)
    routes = effective_routes(store)
    points = compatible_points(store, uid, size)
    belt = belt_background(uid)
    missing = []
    if belt is None or belt.size != size:
        missing.append("nền trống")
    if len([p for p in points if p["above_pose"] and p["above_pose"][:5] != p["pose"][:5]]) < 3:
        missing.append("3 điểm gắp có tư thế tiếp cận")
    if set(ROUTE_NAMES) - routes.keys():
        missing.append("tư thế trung chuyển, kẹp và khay thả")
    if missing:
        teach = TeachStore(TEACH_DB)
        group = "Mặc định"
        try:
            vision = TaughtLine(uid, teach.reference(group), teach.mapping(uid, size, group).points, store=teach)
        except ValueError as exc:
            raise HTTPException(409, f"{exc} Để chạy theo khay, cần " + ", ".join(missing) + ".") from exc
        view = check_view(vision.ref, uid, image)
        if view["state"] != "ok":
            raise HTTPException(409, view["message"])
        vision.description = f"{vision.description} {view['message']}"
        if not ParcelOBBLocator.default().available:
            raise HTTPException(409, "Thiếu mô hình nhận diện vật.")
        # An already covered beam holds the belt at startup. Report misalignment
        # here as well as checking it again after the ESP32 acknowledges the hold.
        if serial_mgr.sensor_input.get("active"):
            found = vision.locate(image)
            if vision.ambiguous_reflection(found):
                # The belt is held. Retry on fresh frames, never discard a box
                # from an ambiguous frame or use it to plan a grasp.
                for _ in range(2):
                    time.sleep(.06)
                    current_uid, _, image = pick_snapshot(slot)
                    if current_uid != uid:
                        raise HTTPException(409, "Camera đã đổi. Kiểm tra lại vùng gắp.")
                    found = vision.locate(image)
                    if not vision.ambiguous_reflection(found):
                        break
            if found["status"] != "located":
                reason = found.get("message") or "Cần đúng một vật trọn vẹn trong ảnh."
                raise HTTPException(409, f"IR đang bị chắn. {reason}")
            try:
                vision.check_position(found)
            except ValueError as exc:
                raise HTTPException(409, f"IR đang bị chắn. {exc}") from exc
        return vision
    try:
        return SamplePickVision(uid, belt, points, routes)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc



def require_ir():
    sensor = serial_mgr.sensor_input
    if not sensor.get("ir_sort") or time.time()-sensor.get("at",0) > 3:
        raise HTTPException(409, "Chưa nhận được xác nhận chế độ dừng IR từ ESP32.")


def require_visual_gate(vision):
    if not isinstance(vision, TaughtLine) or vision.store is None:
        return False
    if not serial_mgr.sensor_input.get("visual_gate"):
        raise HTTPException(409, "ESP32 chưa xác nhận hỗ trợ kiểm tra trước khi đóng kẹp.")
    if not any(manual_references(vision)) and not any(r.get("photo_stage") == "preclose" and r["rating"] == "good"
               and r["outcome"] == "success" for r in vision.reviews):
        raise HTTPException(409, "Thiếu ảnh kẹp mở từ lượt gắp tốt đã xác nhận.")
    return True


advisor = deepseek_advisor.Advisor()
difficult_angle_state: dict[str, Any] | None = None
difficult_angle_task: asyncio.Task | None = None


_difficult_cell_last_call: dict[tuple[float, float], float] = {}


def clear_difficult_angle_state() -> None:
    global difficult_angle_state
    difficult_angle_state = None


def trigger_difficult_angle_analysis(vision: BoxLine, exc: DifficultAngleError, found: dict) -> None:
    """Server-owned non-blocking DeepSeek diagnosis for difficult angles; deduplicated by (fx, fy) cell."""
    global difficult_angle_state, difficult_angle_task
    event_id = uuid.uuid4().hex[:12]
    diag = dict(exc.diagnostics)
    belt = found.get("belt") if isinstance(found, dict) else None
    allowed = bool(diag.get("allowed", False))
    meas = diag.get("measurement", {})
    fx_val, fy_val = meas.get("fx"), meas.get("fy")
    cell_key = (round(float(fx_val) / 0.03) * 0.03, round(float(fy_val) / 0.03) * 0.03) if (fx_val is not None and fy_val is not None) else None
    now_mono = time.monotonic()
    remote = vision.consult is not None
    skip_remote = not remote or (
        allowed
        and cell_key is not None
        and (now_mono - _difficult_cell_last_call.get(cell_key, -1e9)) < 60.0
    )
    difficult_angle_state = {
        "event_id": event_id,
        "at": time.time(),
        "status": "ready" if skip_remote else "analyzing",
        "allowed": allowed,
        "message": str(exc),
        "reasons": diag.get("reasons", []),
        "measurement": meas,
        "diagnostics": diag.get("diagnostics", {}),
        "required_action": diag.get("required_action", "teach_local_neighborhood"),
        "source": "local" if skip_remote else "pending",
        "reason": "",
        "note": (
            "Đã ghi nhận vị trí cần dạy thêm tại máy."
            if skip_remote
            else "Đang gửi số đo góc khó cho DeepSeek ghi nhận nền (không chặn tay gắp)…"
        ),
        "recommendation": deepseek_advisor.ACTIONS["check_teaching"],
    }
    if allowed:
        serial_mgr._push_log("AUTO", f"Ngoài vùng dạy ({', '.join(diag.get('reasons', []))}) · Auto vẫn gắp bằng nội suy mở rộng.")
    else:
        serial_mgr._push_log("AUTO", f"Góc khó ({', '.join(diag.get('reasons', []))}) · Đã dừng trước khi hạ tay.")
    if skip_remote:
        return
    if cell_key is not None:
        _difficult_cell_last_call[cell_key] = now_mono
    payload = {
        "event_id": event_id,
        "issue": "difficult_angle",
        "auto_continuing": allowed,
        "local_action": "check_teaching",
        "reasons": diag.get("reasons", []),
        "measurement": meas,
        "diagnostics": diag.get("diagnostics", {}),
        "belt_visible": bool(belt.get("visible")) if isinstance(belt, dict) else False,
        "conveyor": belt if isinstance(belt, dict) else None,
        "box_lifts": deepseek_advisor.box_context(getattr(vision, "all_points", vision.points)),
        "ir_grasp_profile": conveyor_spec(),
        "machine": {
            "belt_state": serial_mgr.belt_state,
            "ir_blocked": bool(serial_mgr.sensor_input.get("active")),
            "servo_angles": list(serial_mgr.servo_angles) if serial_mgr.servo_pose_reported else None,
        },
    }

    async def _run():
        global difficult_angle_state
        try:
            result = await advisor.analyze(
                payload, "check_teaching", str(exc), min_interval=0.0, urgent=True, event_id=event_id,
            )
            if difficult_angle_state is None or difficult_angle_state.get("event_id") != event_id:
                return
            difficult_angle_state = {
                **difficult_angle_state,
                "status": "ready",
                "source": result.get("source", "local"),
                "action": result.get("action", "check_teaching"),
                "reason": result.get("reason", ""),
                "note": result.get("note", ""),
                "recommendation": result.get("recommendation", deepseek_advisor.ACTIONS["check_teaching"]),
            }
            src = "DeepSeek" if result.get("source") == "deepseek" else "Tại máy"
            summary = result.get("reason") or result.get("note") or result.get("recommendation")
            serial_mgr._push_log("AUTO", f"{src} (góc khó) · {summary}")
        except Exception:
            if difficult_angle_state is not None and difficult_angle_state.get("event_id") == event_id:
                difficult_angle_state = {
                    **difficult_angle_state,
                    "status": "ready",
                    "source": "local",
                    "note": (
                        "DeepSeek chưa phản hồi; Auto vẫn tiếp tục gắp bình thường bằng nội suy tại máy."
                        if allowed
                        else "DeepSeek không phản hồi. Giữ dừng an toàn để kiểm tra góc gắp."
                    ),
                }

    try:
        asyncio.get_running_loop()
        difficult_angle_task = asyncio.create_task(_run())
    except RuntimeError:
        difficult_angle_task = None


@_station.get("/api/line/advisor")
def advisor_status():
    return {"configured": bool(deepseek_advisor.api_key()), "model": deepseek_advisor.MODEL}


def advisor_measurements(slot):
    def recent(index):
        jpeg, stamp = dual_cam.latest_frame(index)
        if not jpeg or not 0 <= time.time() - stamp <= .8:
            return None
        return decode_jpeg(jpeg)

    uid = dual_cam.uids[slot]
    frame, other = recent(slot), recent(1 - slot)
    ref = TeachStore(TEACH_DB).reference("Mặc định")
    data, action, message = deepseek_advisor.measure(ref, uid, frame, other)
    if uid != dual_cam.uids[slot]:
        raise HTTPException(409, "Camera vừa thay đổi. Hãy đo lại.")
    data["ir_blocked"] = bool(serial_mgr.sensor_blocked)
    data["multiple_objects"] = bool(batch_scan.slot == slot and len(batch_scan.objects) > 1)
    if (data["aligned"] or data.get("belt_visible")) and not line_readiness(slot, "box" if slot == 0 and TeachStore(TEACH_DB).reference(BOX_GROUP) else "pick")["ready"]:
        action = "check_teaching"
        message += " Đã thấy băng chuyền nhưng Auto còn điều kiện chưa đạt."
    if slot == 0 and ref is not None and uid and frame is not None:
        store = TeachStore(TEACH_DB)
        box_ref = store.reference(BOX_GROUP)
        if box_ref and box_ref["jpeg"] == ref["jpeg"]:
            points = store.mapping(uid, frame.shape[1::-1], BOX_GROUP).points
            if not points:
                points = store.mapping(box_ref["camera"], (box_ref["width"], box_ref["height"]), BOX_GROUP).points
            match = None
            if points and data["aligned"] and data["ir_blocked"] and not data["multiple_objects"]:
                view = check_view(box_ref, uid, frame)
                if view["state"] == "ok":
                    target = locate_parcel_smart(rectify(frame, view), detector="yolo",
                                                 allow_multiple=False, reject_glare=True)
                    match = match_box(target, points)
            samples = deepseek_advisor.box_context(points, match)
            if samples:
                data.update(box_lifts=samples, local_action=action)
    return data, action, message


@_station.get("/api/line/anchors")
def line_anchors(slot: int = 0):
    """Live calibration overlay, local only. Never call DeepSeek from this poll."""
    slot = _validate_slot(slot)
    if pick_controller.active or serial_mgr.arm_busy or serial_mgr.belt_state != "STOPPED":
        raise HTTPException(409, "Dừng máy trước khi căn camera.")
    uid, _, image = pick_snapshot(slot)
    ref = TeachStore(TEACH_DB).reference("Mặc định")
    data, _, message = deepseek_advisor.measure(ref, uid, image, None)
    return {"measurements": data, "message": message}


@_station.post("/api/line/advisor")
async def analyze_line(request: Request, slot: int = 0):
    # Do not expose a billable proxy to the LAN or accept third-party form posts.
    if (not request.client or request.client.host not in ("127.0.0.1", "::1")
            or request.headers.get("X-HTTM-Advisor") != "1"):
        raise HTTPException(403, "Mở trang bằng localhost trên máy điều khiển.")
    slot = _validate_slot(slot)
    def check_idle():
        require_manual()
        if serial_mgr.belt_state != "STOPPED" or pick_test_state["running"]:
            raise HTTPException(409, "Chỉ phân tích khi băng và tay máy đang dừng.")

    check_idle()
    uid = dual_cam.uids[slot]
    stop_id = serial_mgr.arm_stop_id
    measurements = await asyncio.to_thread(advisor_measurements, slot)
    check_idle()
    result = await advisor.analyze(*measurements)
    check_idle()
    if uid != dual_cam.uids[slot] or stop_id != serial_mgr.arm_stop_id:
        raise HTTPException(409, "Trạng thái đã đổi. Hãy phân tích lại.")
    return result


@_station.get("/api/line/readiness")
def line_readiness(slot: int = 0, mode: Literal["pick", "box"] = "pick",
                   lift_qr: Literal["off", "verify", "fallback"] | None = None,
                   allow_err_bin: bool | None = None,
                   continuous: bool = True):
    slot = _validate_slot(slot)
    try:
        require_ir()
        if mode != "box" and ((lift_qr is not None and lift_qr != "off") or allow_err_bin is True):
            raise HTTPException(409, "Tùy chọn đọc QR khi nâng chỉ dùng cho chế độ Hộp IR.")
        eff_lift = lift_qr if lift_qr is not None else "off"
        vision = (
            box_config(slot, lift_qr=eff_lift, allow_err_bin=allow_err_bin, continuous=continuous)
            if mode == "box" else line_pick_config(slot)
        )
        guided = require_visual_gate(vision)
        transit = vision.setup.poses["transit"]
        if not serial_mgr.servo_pose_reported or serial_mgr.servo_angles != transit:
            raise HTTPException(409, "Đưa tay về đúng tư thế trung chuyển đã lưu.")
        description = getattr(vision, "description", f"Auto · Băng {AUTO_BELT_SPEED_PCT}% · Dừng theo IR · Đọc mã và gắp thả theo vùng.")
        if guided:
            description += " Kiểm tra 3 ảnh khi kẹp đang mở."
        return {"ready": True, "visual_gate": guided or isinstance(vision, BoxLine), "trainable": isinstance(vision, TaughtLine),
                "lift_qr": getattr(vision, "lift_qr", "off") if isinstance(vision, BoxLine) else "off",
                "allow_err_bin": getattr(vision, "allow_err_bin", False) if isinstance(vision, BoxLine) else False,
                "continuous": getattr(vision, "continuous", True) if isinstance(vision, BoxLine) else True,
                "err_bin_validated": VALIDATED_ERR_BIN is not None,
                "description": description}
    except HTTPException as exc:
        return {"ready": False, "message": exc.detail}


@_station.get("/api/line/frame/{slot}")
async def line_frame(slot: int):
    jpeg, _ = dual_cam.latest_frame(_validate_slot(slot))
    if not jpeg:
        raise HTTPException(409, "Camera chưa có ảnh mới.")
    return Response(jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@_station.get("/api/line/status")
async def line_status():
    pick = pick_controller.status()
    scan = batch_scan
    events = [e for e in serial_mgr.logs if e["dir"] in {"AUTO", "SYS", "ERR"}
              or (e["dir"] == "RX" and e["msg"].startswith(("SORT:", "ERROR:", "LOG:EMERGENCY_STOP", "READY")))]
    return dict(online=serial_mgr.connected and time.time()-serial_mgr.last_uart_report < 5,
                belt=serial_mgr.belt_state, rpm=serial_mgr.belt_rpm,
                cameras=dual_cam.status_dict(), mode=("box" if isinstance(pick_controller.vision, BoxLine) else "pick") if pick["active"] else None,
                lift_qr=getattr(pick_controller.vision, "lift_qr", "off") if isinstance(pick_controller.vision, BoxLine) else None,
                lift_qr_result=getattr(pick_controller.vision, "last_lift_qr", None) if isinstance(pick_controller.vision, BoxLine) else None,
                allow_err_bin=getattr(pick_controller.vision, "allow_err_bin", False) if isinstance(pick_controller.vision, BoxLine) else False,
                continuous=getattr(pick_controller.vision, "continuous", True) if isinstance(pick_controller.vision, BoxLine) else True,
                err_bin_validated=VALIDATED_ERR_BIN is not None,
                pick_state=pick["state"], pending_review=pick["pending_review"],
                difficult_angle=difficult_angle_state,
                visual_gate=pick.get("guided", False) or isinstance(pick_controller.vision, BoxLine),
                consecutive_misses=pick["consecutive_misses"],
                observing=scan.active, scan_slot=scan.slot,
                slot=auto_pick_slot if pick["active"] else scan.slot,
                message=pick["message"] if pick["active"] or pick["state"] == "finished" else scan.message,
                fault=pick["message"] if pick["state"] == "fault" else None,
                scan_count=scan.count, pick_count=pick_controller.completed, qr_ms=pick_controller.qr_ms,
                training=pick_controller.training_status(),
                objects=scan.objects, size=scan.size, latest=scan.latest,
                events=events[-80:], testing=pick_test_state["running"])


@_station.post("/api/line/observe")
async def line_observe(slot: int = 0):
    """Read-only camera analysis, independent of motor control."""
    slot = _validate_slot(slot)
    if pick_controller.active and slot != auto_pick_slot:
        raise HTTPException(409, "Camera đang phục vụ Auto.")
    if batch_scan.active and slot != batch_scan.slot:
        batch_scan.stop()
    if not batch_scan.active:
        try:
            batch_scan.start(slot)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
    return {"ok": True}


@_station.post("/api/line/start")
async def line_start(slot: int = 0, mode: Literal["pick", "train", "ir_trial", "box"] = "pick",
                     expected_zone: Literal["BAC", "TRUNG", "NAM"] | None = None,
                     lift_qr: Literal["off", "verify", "fallback"] | None = None,
                     allow_err_bin: bool | None = None,
                     continuous: bool = True,
                     request: Request = None):
    global auto_pick_slot, difficult_angle_state
    slot = _validate_slot(slot)
    difficult_angle_state = None
    if mode != "box" and ((lift_qr is not None and lift_qr != "off") or allow_err_bin is True):
        raise HTTPException(409, "Tùy chọn đọc QR khi nâng chỉ dùng cho chế độ Hộp IR.")
    if allow_err_bin is True and expected_zone is not None:
        raise HTTPException(409, "Không thể bật khay ERR khi đã cố định khay dự kiến.")
    eff_lift = lift_qr if lift_qr is not None else "off"
    eff_allow_err = False if expected_zone is not None else allow_err_bin
    async with arm_session() as stop_id:
        vision = await asyncio.to_thread(
            (lambda s: box_config(s, lift_qr=eff_lift, allow_err_bin=eff_allow_err, continuous=continuous)) if mode == "box" else line_pick_config,
            slot,
        )
        if isinstance(vision, BoxLine):
            vision.on_cycle_start = clear_difficult_angle_state
            advisor_enabled = bool(
                request and request.client and request.client.host in ("127.0.0.1", "::1")
                and request.headers.get("X-HTTM-Advisor") == "1"
            )
            vision.on_difficult_angle = trigger_difficult_angle_analysis
            if advisor_enabled:
                vision.consult = box_diagnosis
        if expected_zone is not None:
            if not isinstance(vision, BoxLine):
                raise HTTPException(409, "Chỉ kiểm tra khay dự kiến trong chế độ hộp.")
            vision.expected_zone = expected_zone
        if mode == "train" and not isinstance(vision, TaughtLine):
            raise HTTPException(409, "Auto đang dùng cấu hình khay khác bộ trụ tím.")
        require_ir()
        ir_trial = mode == "ir_trial"
        if ir_trial and (serial_mgr.sensor_input.get("active") or serial_mgr.belt_state != "STOPPED"):
            raise HTTPException(409, "Chỉ cấp thử khi băng dừng và IR trống.")
        guided = False if ir_trial else require_visual_gate(vision)
        check_arm_session(stop_id)
        if not serial_mgr.status()["uart_live"] or serial_mgr.protocol != 2:
            raise HTTPException(409, "Kiểm tra kết nối ESP32 và giao thức điều khiển.")
        if not serial_mgr.servo_pose_reported or serial_mgr.servo_angles != vision.setup.poses["transit"]:
            raise HTTPException(409, "Đưa tay về đúng tư thế trung chuyển.")
        if dual_cam.uids[slot] != vision.setup.camera_uid or time.time()-dual_cam.latest_frame(slot)[1] > .8:
            raise HTTPException(409, "Camera đã đổi hoặc mất hình.")
        await line_observe(slot)
        auto_pick_slot = slot
        try:
            pick_controller.start(
                vision,
                use_ir=True,
                review_pause=isinstance(vision, TaughtLine) and vision.store is not None,
                auto_retry_miss=not ir_trial and isinstance(vision, TaughtLine), guided=guided, ir_trial=ir_trial,
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        serial_mgr._push_log("AUTO", "Chỉ chạy băng đến IR, không gắp." if ir_trial else getattr(vision, "description", "Đã bật Auto gắp thả theo khay."))
    return {"ok": True}


class PickReviewRequest(BaseModel):
    attempt_id: str | None = None
    rating: Literal["good", "needs_tune", "bad"] | None = None
    delta: list[int] | None = None
    note: str = ""


@_station.post("/api/line/review-continue")
async def line_review_continue(req: PickReviewRequest, request: Request):
    if request.scope.get("station_role") == "manager" and req.delta is not None:
        raise HTTPException(403, "Chỉ chủ quản được chỉnh góc servo.")
    if req.attempt_id is not None and req.attempt_id != (pick_controller.pending_review or {}).get("attempt_id"):
        raise HTTPException(409, "Lượt gắp đã thay đổi. Hãy xem ảnh của lượt hiện tại.")
    if not req.rating:
        raise HTTPException(400, "Chọn đánh giá Tốt (good) hoặc Chưa tốt (needs_tune) để tiếp tục.")
    try:
        return pick_controller.submit_review_and_continue(req.rating, delta=req.delta, note=req.note)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@_station.post("/api/line/stop")
async def line_stop():
    serial_mgr.interrupt_arm()
    if pick_controller.active:
        if not pick_controller.stop():
            raise HTTPException(503, "Chưa gửi được lệnh dừng đến ESP32.")
        serial_mgr._push_log("AUTO", "Đã yêu cầu dừng Auto gắp thả.")
    return {"ok": True}


@_station.get("/api/train-tay/history")
def train_history(slot: int = 0, before: int | None = None):
    uid = dual_cam.uids[_validate_slot(slot)]
    history = PickHistory(TeachStore(TEACH_DB))
    history.initialize()
    return history.page(TeachStore(TEACH_DB).calibration_uid(uid, "Mặc định"), "Mặc định", before)


@_station.get("/api/train-tay/history/{attempt_id}/image")
def train_history_image(attempt_id: str, kind: Literal["confirm", "before", "after"] = "confirm"):
    jpeg = PickHistory(TeachStore(TEACH_DB)).photo(attempt_id, kind)
    if not jpeg:
        raise HTTPException(404, "Không có ảnh cho lượt gắp này.")
    return Response(jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@_station.get("/api/train-tay/history/{attempt_id}/alignment")
def train_history_alignment(attempt_id: str):
    """Read-only image measurement. Never infer a servo correction from one view."""
    history = PickHistory(TeachStore(TEACH_DB))
    entry = history.get_attempt(attempt_id)
    if not entry:
        raise HTTPException(404, "Không tìm thấy lượt gắp.")
    if entry.get("photo_stage") != "preclose" or "confirm" not in entry["photos"]:
        return dict(measured=False, message="Thiếu ảnh trước khi đóng kẹp.")
    jpeg = history.photo(attempt_id, "confirm")
    try:
        return dict(measured=True, **measure_open_grip(decode_jpeg(jpeg) if jpeg else None))
    except ValueError as exc:
        return dict(measured=False, message=str(exc))
    except cv2.error:
        return dict(measured=False, message="Không đo được vị trí kẹp trên ảnh.")


@_station.post("/api/train-tay/history/{attempt_id}/review")
def train_history_review(attempt_id: str, req: PickReviewRequest):
    store = TeachStore(TEACH_DB)
    history = PickHistory(store)
    try:
        saved = history.set_review(attempt_id, req.rating, delta=req.delta, note=req.note)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if isinstance(pick_controller.vision, TaughtLine):
        pick_controller.vision.refresh_history()
    attempt = history.get_attempt(attempt_id)
    next_prediction = None
    if attempt:
        ref = store.reference(attempt["group_name"])
        if ref:
            size = (ref["width"], ref["height"])
            mapping = store.mapping(attempt["camera"], size, attempt["group_name"])
            vision = auto_mapping(store, mapping, attempt["camera"], attempt["group_name"])
            if vision:
                try:
                    next_prediction = vision.check_position({"center_px": attempt["center"]})
                except ValueError:
                    next_prediction = None
    return {"ok": True, **saved, "next_prediction": next_prediction}


@_station.post("/api/train-tay/history/{attempt_id}/promote")
def train_history_promote(attempt_id: str):
    if pick_controller.active:
        raise HTTPException(409, "Dừng Auto trước khi cập nhật điểm chuẩn.")
    store = TeachStore(TEACH_DB)
    history = PickHistory(store)
    attempt = history.get_attempt(attempt_id)
    if not attempt:
        raise HTTPException(404, "Không tìm thấy lượt gắp này.")
    if attempt["outcome"] != "success" or not attempt["review"] or attempt["review"]["rating"] != "good":
        raise HTTPException(409, "Chỉ cập nhật vào điểm chuẩn với lượt gắp thành công đã đánh giá Đạt chuẩn.")
    ref = store.reference(attempt["group_name"])
    if not ref or ref["camera"] != attempt["camera"]:
        raise HTTPException(409, "Thiếu khung chuẩn cho camera này.")
    size = (ref["width"], ref["height"])
    pose, lift = attempt["pose"], attempt["above_pose"]
    candidate_point = dict(
        id=attempt_id, center_px=list(attempt["center"]), pose=pose, outputs="111111",
        trial=dict(open_angle=TaughtLine.WAYPOINT[5], lift_pose=lift, source="reviewed"),
    )
    try:
        TaughtLine.validate_trial(candidate_point)
        existing = store.mapping(attempt["camera"], size, attempt["group_name"]).points
        updated_points = []
        replaced = False
        for p in existing:
            if not replaced and abs(p["center_px"][0] - attempt["center"][0]) < 5 and abs(p["center_px"][1] - attempt["center"][1]) < 5:
                updated_points.append({**p, "pose": pose, "outputs": "111111",
                                       "trial": {**(p.get("trial") or {}), "open_angle": TaughtLine.WAYPOINT[5], "lift_pose": lift, "source": "reviewed"}})
                replaced = True
            else:
                updated_points.append(p)
        if not replaced:
            updated_points.append(candidate_point)
        # Validate the resulting calibration map before writing to SQLite.
        TaughtLine(attempt["camera"], ref, updated_points, store=store)
        jpeg = history.photo(attempt_id, "before") or history.photo(attempt_id, "confirm")
        promoted = store.promote_pose(
            attempt_id, attempt["camera"], size, attempt["group_name"],
            attempt["center"][0], attempt["center"][1], pose, lift, jpeg,
            open_angle=TaughtLine.WAYPOINT[5], note=attempt["review"].get("note", ""),
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True, **promoted}


def _build_report_profile(slot: int = 0) -> dict:
    slot = _validate_slot(slot)
    store = TeachStore(TEACH_DB)
    group = "Mặc định"
    ref = store.reference(group)
    if not ref:
        raise HTTPException(409, "Chưa có khung chuẩn cho bộ mẫu Mặc định.")
    slot_uid = dual_cam.uids[slot]
    uid = slot_uid if slot_uid == ref["camera"] else ref["camera"]
    size = (ref["width"], ref["height"])
    mapping = store.mapping(uid, size, group)
    vision = auto_mapping(store, mapping, uid, group)
    if vision is None:
        raise HTTPException(409, "Chưa có đủ mẫu Auto để xuất trạng thái báo cáo.")
    return PickHistory(store).build_report_profile(uid, group, vision)


@_station.get("/api/train-tay/report-profile")
def train_report_profile(slot: int = 0):
    return _build_report_profile(slot)


@_station.post("/api/train-tay/report-profile/save")
def train_report_profile_save(slot: int = 0):
    profile = _build_report_profile(slot)
    REPORT_PROFILE_FILE.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".report_profile.", dir=REPORT_PROFILE_FILE.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(profile, fh, ensure_ascii=False, indent=2)
        os.replace(tmp_name, REPORT_PROFILE_FILE)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    return {"ok": True, "path": str(REPORT_PROFILE_FILE), "profile": profile}


@_station.get("/api/train-tay/preview")
def train_preview(x: int, y: int, slot: int = 0):
    """Read-only. Coordinates are in the registered view, never an arm target."""
    uid, _, image = pick_snapshot(slot)
    store = TeachStore(TEACH_DB)
    group = "Mặc định"
    mapping = store.mapping(uid, image.shape[1::-1], group)
    vision = auto_mapping(store, mapping, uid, group)
    if vision is None:
        raise HTTPException(409, "Chưa có đủ mẫu Auto cho camera này.")
    view = check_view(vision.ref, uid, image)
    if view["state"] != "ok":
        raise HTTPException(409, view["message"])
    try:
        return vision.check_position({"center_px": [x, y]})
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


def teach_xyz(pose):
    geometry = arm_setup_from_disk().geometry
    return geometry.forward(pose).model_dump() if geometry else None


def teach_group(group: str):
    group = group.strip()
    if not 1 <= len(group) <= 60:
        raise HTTPException(422, "Tên bộ mẫu cần từ 1 đến 60 ký tự.")
    return group


def teach_frame(key: str):
    frame = teach_frames.get(key)
    if not frame or time.time() - frame.timestamp > SAMPLE_DRAFT_TTL:
        raise HTTPException(409, "Ảnh đã hết hạn. Vui lòng chụp lại.")
    return frame


def trial_view(ref, uid, image, draft=None):
    view = check_view(ref, uid, image)
    if (view["state"] != "blocked" or not draft or draft.uid != uid
            or not draft.trial_center or not draft.source_jpeg or image.shape[1::-1] != draft.size):
        return view
    # The gripper can hide a belt edge after recording the center.
    initial = check_view(ref, uid, decode_jpeg(draft.source_jpeg))
    if initial["state"] == "ok":
        aligned = lift_view(ref, image, initial)
        if aligned:
            return {**aligned, "matrix": aligned["matrix"].tolist(), "message":"Đã khớp 4 mốc khi hạ tay."}
    return view


def require_teach_view(frame):
    ref = TeachStore(TEACH_DB).reference(frame.group)
    if ref is None:
        return
    if frame.uid not in dual_cam.uids:
        raise HTTPException(409, "Camera của ảnh đã ngắt.")
    uid, _, current = pick_snapshot(dual_cam.uids.index(frame.uid))
    for image in (decode_jpeg(frame.source_jpeg or frame.jpeg), current):
        check = trial_view(ref, uid, image, frame)
        if check["state"] != "ok":
            raise HTTPException(409, check["message"])


@_station.get("/teach/aruco.pdf")
def aruco_sheet():
    return FileResponse(BASE_DIR / "aruco.pdf", media_type="application/pdf")


@_station.post("/api/teach/reference")
async def teach_reference(slot: int = 0, group: str = "Mặc định"):
    """Initialize a new, empty calibration group without changing previous samples."""
    require_manual()
    group = teach_group(group)
    if serial_mgr.belt_state != "STOPPED":
        raise HTTPException(409, "Dừng băng chuyền trước khi lưu khung chuẩn.")
    uid, jpeg, image = pick_snapshot(slot)
    if image.shape[:2] != (480, 640):
        raise HTTPException(409, "Bố trí mốc này cần ảnh 640 × 480.")
    provisional = dict(camera=uid, width=640, height=480, jpeg=jpeg,
                       marks=json.dumps(RAIL_MARKS), aruco=None)
    check = check_view(provisional, uid, image)
    if check["state"] != "ok" or check.get("ids"):
        raise HTTPException(409, "Cần nhìn rõ năm mốc tự nhiên trước khi gắn mã.")
    try:
        TeachStore(TEACH_DB).register_view(group, uid, jpeg)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True}


@_station.post("/api/teach/register-markers")
async def register_markers(slot: int = 0, group: str = "Mặc định"):
    """Bind four stationary markers once, in the already taught coordinate system."""
    slot, group = _validate_slot(slot), teach_group(group)
    store = TeachStore(TEACH_DB)
    ref = store.reference(group)
    if ref is None:
        raise HTTPException(409, "Chưa có khung chuẩn để liên kết mã.")
    if ref["aruco"]:
        return {"registered": True}
    samples, raw = [], []
    previous = 0
    for i in range(3):
        if i:
            await asyncio.sleep(.22)
        require_manual()
        if not serial_mgr.connected or serial_mgr.belt_state != "STOPPED":
            raise HTTPException(409, "Dừng băng chuyền trước khi ghi nhận ArUco.")
        uid = dual_cam.uids[slot]
        jpeg, ts = dual_cam.latest_frame(slot)
        if not jpeg or ts <= previous or time.time()-ts > .6:
            raise HTTPException(409, "Cần ba khung hình mới để xác nhận mã.")
        previous = ts
        view = check_view(ref, uid, decode_jpeg(jpeg))
        if "candidate" not in view:
            raise HTTPException(409, "Cần thấy đủ bốn mã và năm mốc tự nhiên khi ghi nhận lần đầu.")
        samples.append(np.asarray(view["candidate"]))
        raw.append(project(np.linalg.inv(view["matrix"]), samples[-1]))
    if any(np.linalg.norm(np.ptp(batch, axis=0), axis=-1).max() > 1.5 for batch in (samples, raw)):
        raise HTTPException(409, "Mã chưa đứng yên. Đang chờ ba ảnh ổn định.")
    store.bind_markers(group, np.median(samples, axis=0).tolist())
    return {"registered": True}


def auto_mapping(store, mapping, uid, group):
    if group != "Mặc định":
        return None
    try:
        return TaughtLine(uid, store.reference(group), mapping.points, store=store)
    except ValueError:
        return None


@_station.get("/api/teach/check")
def teach_check(slot: int = 0, group: str = "Mặc định", trial_id: str | None = None):
    slot = _validate_slot(slot)
    group = teach_group(group)
    store = TeachStore(TEACH_DB)
    ref = store.reference(group)
    uid = dual_cam.uids[slot]
    jpeg, timestamp = dual_cam.latest_frame(slot)
    if not uid or not jpeg or time.time() - timestamp > 1:
        raise HTTPException(409, "Camera chưa có ảnh mới.")
    image = decode_jpeg(jpeg)
    if image is None:
        raise HTTPException(409, "Không đọc được ảnh.")
    draft = teach_frame(trial_id) if trial_id else None
    view = trial_view(ref, uid, image, draft)
    result = dict(view=view, timestamp=timestamp, camera_uid=uid)
    if view["state"] != "ok":
        return result
    image = rectify(image, view)
    mapping = store.mapping(uid, image.shape[1::-1], group)
    auto = auto_mapping(store, mapping, uid, group)
    try:
        target = (TaughtLine.detect_aligned(image) if group == "Mặc định" else
                  locate_parcel_smart(image, detector="yolo", allow_multiple=False, reject_glare=True))
    except (RuntimeError, OSError, ValueError, cv2.error):
        raise HTTPException(409, "Chưa đọc được vị trí vật.")
    if uid != dual_cam.uids[slot] or time.time()-timestamp > 1.5:
        raise HTTPException(409, "Khung hình đã cũ. Đang thử lại.")
    # A valid center is useful for teaching even before the first pose exists.
    # Keep match_trial strict for motion planning.
    if group == BOX_GROUP:
        obj = match_box(target, mapping.points)
    elif group == "Mặc định" and not any(p.get("trial") for p in mapping.points):
        obj = validate_cylinder(target, image) or dict(center_px=target["center_px"], untrained=True)
    else:
        obj = match_trial(target, image, mapping.points)
    if auto and "center_px" in obj:
        try:
            obj["prediction"] = auto.check_position(obj)
            obj["auto_method"] = obj["prediction"]["method"]
        except ValueError as exc:
            obj["auto_error"] = str(exc)
    return {**result, "object": obj}


@_station.get("/api/teach/map")
def teach_map(slot: int = 0, group: str = "Mặc định"):
    uid, _, image = pick_snapshot(slot)
    size = image.shape[1::-1]
    store = TeachStore(TEACH_DB)
    mapping = store.mapping(uid, size, teach_group(group))
    auto = auto_mapping(store, mapping, uid, group.strip())
    coverage = None
    if auto:
        coverage = dict(vertices=[p["center_px"] for p in auto.points], triangles=auto.mapping.triangles,
                        extension=auto.fit.outlines() if auto.fit else [],
                        row=[p["center_px"] for p in getattr(auto, "row", [])])
    return dict(camera_uid=uid, frame_size=size, points=mapping.points, auto=coverage,
                view=check_view(auto.ref, uid, image) if auto else None,
                edge_guides=EDGE_GUIDES, edge_radius=EDGE_RADIUS, edge_radii=EDGE_RADII,
                triangles=mapping.triangles, groups=store.groups())


@_station.post("/api/teach/capture")
async def teach_capture(slot: int = 0, group: str = "Mặc định", with_pose: bool = True):
    return await _capture_teach_frame(slot, group, with_pose)


async def _capture_teach_frame(slot, group, with_pose, draft=None):
    slot = _validate_slot(slot)
    group = teach_group(group)
    uid = dual_cam.uids[slot]
    pose = outputs = None
    if with_pose:
        async with arm_session() as stop_id:
            if serial_mgr.arm_capability == "ready":
                serial_mgr.pwm_outputs = None
                serial_mgr.send("ARM:DIAG")
            pose = await serial_mgr.read_pose()
            # Bracket one newly received frame with two matching pose reports.
            start = time.time()
            while True:
                jpeg, timestamp = dual_cam.latest_frame(slot)
                if time.time() - start > 1:
                    raise ValueError("Camera chưa có khung hình mới. Kiểm tra lại camera.")
                if jpeg and timestamp >= start:
                    break
                await asyncio.sleep(0.01)
            after = await serial_mgr.read_pose()
            check_arm_session(stop_id)
            if after != pose or time.time() - timestamp > 0.5:
                raise ValueError("Góc tay thay đổi hoặc phản hồi chậm. Giữ tay đứng yên và chụp lại.")
            outputs = serial_mgr.pwm_outputs
    else:
        jpeg, timestamp = dual_cam.latest_frame(slot)
    if not uid or uid != dual_cam.uids[slot] or not jpeg or time.time() - timestamp > 1:
        raise HTTPException(409, "Camera đã đổi hoặc mất ảnh. Chụp lại.")
    image = decode_jpeg(jpeg)
    if image is None:
        raise HTTPException(409, "Ảnh không đọc được.")
    view = trial_view(TeachStore(TEACH_DB).reference(group), uid, image, draft)
    if view["state"] == "blocked":
        raise HTTPException(409, view["message"])
    original = jpeg
    aligned = rectify(image, view)
    if aligned is not image:
        image = aligned
        jpeg = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 95])[1].tobytes()
    frame = Frame(uid, image.shape[1::-1], group, timestamp, jpeg, pose,
                  teach_xyz(pose) if pose else None, outputs, source_jpeg=original)
    try:
        target = await asyncio.to_thread(locate_parcel_smart, image, detector="yolo")
    except (RuntimeError, OSError, ValueError, cv2.error):
        # Manual point selection is available even when the model fails.
        target = {}
    key = uuid.uuid4().hex
    while len(teach_frames) >= 16:
        del teach_frames[next(iter(teach_frames))]
    teach_frames[key] = frame
    return dict(id=key, view=view, jpeg=base64.b64encode(jpeg).decode("ascii"), **frame.metadata(),
                center_px=target.get("center_px") if target.get("status") == "located" else None)


@_station.post("/api/teach/trial/start")
async def start_teach_trial(slot: int = 0, edge: Literal["top", "bottom"] | None = None):
    """Record the unobstructed target before jogging the arm into the image."""
    async with arm_session() as stop_id:
        shot = await teach_capture(slot, "Mặc định", with_pose=False)
        frame = teach_frame(shot["id"])
        if shot["view"]["state"] != "ok" or frame.size != (640, 480):
            raise ValueError("Cần khung chuẩn 640 × 480 cho bộ Mặc định.")
        image = rectify(decode_jpeg(frame.source_jpeg or frame.jpeg), shot["view"])
        target = await asyncio.to_thread(ParcelOBBLocator.default().locate, image, conf=.60,
                                         reject_glare=True, allow_multiple=False)
        target = normalize_cylinder(target, image)
        check_arm_session(stop_id)
        problem = validate_cylinder(target, image)
        if problem:
            raise ValueError(problem["message"])
        center = tuple(round(float(v)) for v in target["center_px"])
        frame.validate(*center)
        if edge:
            if np.linalg.norm(np.subtract(center, EDGE_GUIDES[edge])) > EDGE_RADII[edge]:
                raise ValueError("Tâm vật chưa nằm trong vòng hướng dẫn của mép đã chọn.")
            points = TeachStore(TEACH_DB).mapping(frame.uid, frame.size, frame.group).points
            if any(max(abs(a-b) for a,b in zip(center, p["center_px"])) < 5 for p in points):
                raise ValueError("Đã có mẫu sát tâm này. Chọn vị trí khác trong vòng để giữ mẫu cũ.")
        teach_frames[shot["id"]] = replace(frame, trial_center=center, trial_edge=edge)
        return {"id": shot["id"], "center_px": center, "edge": edge}


@_station.post("/api/teach/trial/{key}/{stage}")
async def record_trial_pose(key: str, stage: Literal["open", "grip", "lift"], slot: int = 0):
    draft = teach_frame(key)
    if not draft.trial_center or (draft.pose is None) != (stage != "lift"):
        raise HTTPException(409, "Cần ghi tâm vật, góc gắp rồi mới ghi góc nâng.")
    shot = await _capture_teach_frame(slot, draft.group, True, draft)
    current = teach_frames.pop(shot["id"])
    if (current.uid, current.size) != (draft.uid, draft.size) or current.timestamp <= draft.timestamp:
        raise HTTPException(409, "Camera hoặc thời điểm chụp không khớp. Hãy dạy lại.")
    if teach_frames.get(key) is not draft:
        raise HTTPException(409, "Mẫu đang dạy đã thay đổi.")
    require_teach_view(draft)
    if stage == "open":
        if current.outputs != "111111" or current.pose[4:] != [90, TaughtLine.WAYPOINT[5]]:
            raise HTTPException(409, "Hạ tay tới điểm gắp, giữ S4 = 90° và kẹp mở S5 = 63°.")
        try:
            measurement = measure_open_grip(decode_jpeg(current.source_jpeg),
                                            before=decode_jpeg(draft.source_jpeg) if draft.source_jpeg else None)
            check_object_position(measurement, shot["view"], draft.trial_center)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        reference = dict(pose=current.pose, measurement=measurement, at=current.timestamp)
        teach_frames[key] = replace(draft, trial_open=reference)
        return {"pose": current.pose, "message": measurement["message"]}
    if current.outputs != "111111" or current.pose[4:] != [90, 96]:
        raise HTTPException(409, "Cần đủ xung 6 khớp, S4 = 90° và S5 = 96°.")
    if stage == "grip":
        if draft.trial_open and current.pose[:5] != draft.trial_open["pose"][:5]:
            raise HTTPException(409, "Tay đã đổi góc sau ảnh kẹp mở. Mở kẹp và ghi lại ảnh tại điểm gắp.")
        teach_frames[key] = replace(draft, pose=current.pose, outputs=current.outputs, xyz=current.xyz,
                                    grip_jpeg=current.source_jpeg)
        return {"pose": current.pose}
    if draft.grip_jpeg and current.source_jpeg and stationary_cylinder(
            decode_jpeg(draft.grip_jpeg), decode_jpeg(current.source_jpeg)):
        raise HTTPException(409, "Tem và đáy trụ vẫn ở vị trí lúc đóng kẹp. Không lưu mẫu nâng.")
    trial = dict(open_angle=TaughtLine.WAYPOINT[5], lift_pose=current.pose, photo_stage="before")
    if draft.trial_open:
        trial["open_reference"] = draft.trial_open
    if draft.trial_edge:
        trial["edge"] = draft.trial_edge
    sample = replace(draft, trial=trial)
    try:
        TaughtLine.validate_trial(sample.metadata())
        TeachStore(TEACH_DB).save(key, sample, *draft.trial_center)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    del teach_frames[key]
    return {"id": key, "pose": current.pose}


@_station.post("/api/teach/{key}/save")
async def teach_save(key: str, x: int, y: int):
    require_manual()
    frame = teach_frame(key)
    require_teach_view(frame)
    try:
        TeachStore(TEACH_DB).save(key, frame, x, y)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    del teach_frames[key]
    return {"id": key}


@_station.get("/api/teach/{key}/predict")
def teach_predict(key: str, x: int, y: int):
    frame = teach_frame(key)
    require_teach_view(frame)
    store = TeachStore(TEACH_DB)
    mapping = store.mapping(frame.uid, frame.size, frame.group)
    auto = auto_mapping(store, mapping, frame.uid, frame.group)
    try:
        frame.validate(x, y)
        if auto:
            try:
                result = dict(auto.check_position({"center_px": [x, y]}), auto=True)
            except ValueError:
                if len(mapping.points) == len(auto.points):
                    raise
                result = preview_point(mapping, [x, y])
        else:
            result = preview_point(mapping, [x, y])
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    active = [p for p in mapping.points if p["id"] in result["samples"]]
    uncertain = [i for i in range(6) if any((p["outputs"] or "000000")[i] != "1" for p in active)]
    return {**result, "xyz": teach_xyz(result["pose"]), "uncertain": uncertain}


@_station.get("/api/teach/{key}/image")
def teach_photo(key: str):
    jpeg = TeachStore(TEACH_DB).photo(key)
    if not jpeg:
        raise HTTPException(404, "Không tìm thấy ảnh.")
    return Response(jpeg, media_type="image/jpeg")


@_station.delete("/api/teach/{key}")
async def teach_delete(key: str):
    require_manual()
    if not TeachStore(TEACH_DB).delete(key):
        raise HTTPException(404, "Không tìm thấy mẫu.")
    return {"ok": True}


@_station.get("/api/status")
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


@_station.post("/api/cam/refresh")
async def refresh_cameras():
    global available_cameras
    available_cameras = await asyncio.to_thread(list_cameras)
    return {"ok": True, "available_cameras": available_cameras}


@_station.post("/api/cam/mode")
async def set_cam_mode(req: CamModeReq):
    global WAIT_FOR_IPHONE
    require_manual()
    if req.uids is None:
        dual_cam.start(parallel=req.parallel)
    else:
        # Validate the entire preset before stopping either stream.
        devices = {c["uid"]: c for c in available_cameras if c.get("connected", True)}
        first, second = req.uids
        if first == second:
            raise HTTPException(409, "Chọn hai nguồn hình khác nhau hoặc chỉ bật một camera.")
        if any(uid and uid not in devices for uid in req.uids):
            raise HTTPException(409, "Nguồn hình đã thay đổi. Tìm lại camera trong Thiết lập.")
        WAIT_FOR_IPHONE = False
        dual_cam.labels = [f"{devices[uid]['name']} ({devices[uid]['model']})" if uid else "OFF"
                           for uid in req.uids]
        dual_cam.start(uid0=first, uid1=second, parallel=req.parallel)
    return {"ok": True, "parallel": dual_cam.parallel}


@_station.post("/api/cam/{slot_id}/select")
async def select_cam(slot_id: int, req: CamSelectReq):
    global WAIT_FOR_IPHONE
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
        # An explicit selection (including OFF) overrides automatic discovery.
        WAIT_FOR_IPHONE = False
        dual_cam.start(uid1=req.uid)
    return {"ok": True, "slot": slot_id, "uid": req.uid}


@_station.get("/api/cam/{slot_id}/scan")
def scan_camera(slot_id: int, after: float | None = None):
    if slot_id not in (0, 1):
        raise HTTPException(status_code=404, detail="Camera không tồn tại.")
    jpeg, frame_time, detail = dual_cam.paired_frame(slot_id)
    if jpeg is None:
        return {"status": "offline"}
    if after == frame_time:
        return {"status": "unchanged"}

    image = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
    decoded = detail_codes(detail, image.shape[1::-1]) if detail and image is not None else []
    if not decoded and detail and image is not None:
        targets = locate_parcel_smart(image, detector="yolo", allow_multiple=True)
        for obj in targets.get("objects", []):
            decoded.extend(detail_codes(detail, image.shape[1::-1], obj["bbox"]))
    if not decoded:
        decoded = preview_codes(image)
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
        for code in decoded
    ]
    frame_size = [image.shape[1], image.shape[0]] if image is not None else None
    return {"status": "ready", "frame_time": frame_time, "frame_size": frame_size, "codes": codes}


@_station.post("/api/serial/connect")
async def serial_connect(req: ConnectReq):
    require_manual()
    ok, msg = serial_mgr.connect(req.port)
    return {"ok": ok, "message": msg, "status": serial_mgr.status()}


@_station.post("/api/serial/disconnect")
async def serial_disconnect():
    require_manual()
    serial_mgr.disconnect()
    return {"ok": True, "status": serial_mgr.status()}


@_station.post("/api/serial/command")
async def serial_command(req: CommandReq):
    command = req.command.strip()
    if "\r" in command or "\n" in command or command.startswith(("SORT:", "ARM:MOVE:", "ARM:SMOOTH:")):
        raise HTTPException(400, "Nhập từng lệnh UART. Dùng bảng thử cánh tay để di chuyển XYZ.")
    if command == "STOP":
        serial_mgr.interrupt_arm()
        ok = pick_controller.stop("Đã dừng khẩn cấp.") if pick_controller.active else serial_mgr.send("STOP")
    else:
        if command not in {"PING", "GETPOS", "BELT:STATUS", "SENSOR:STATUS"}:
            require_manual()
        ok = serial_mgr.send(command)
    return {"ok": ok, "command": command}


@_station.post("/api/system/start")
async def system_start():
    """Đợi tay về HOME trước khi thả băng chuyền."""
    async with arm_session() as stop_id:
        await read_home_pose()
        check_arm_session(stop_id)
        return {"ok": serial_mgr.send("RELEASE_OBJECT"), "action": "SYSTEM_START"}


@_station.post("/api/system/estop")
async def system_estop():
    """Dừng khẩn cấp: ngắt ngay băng chuyền và dừng chuỗi chuyển động cánh tay."""
    batch_scan.stop("Đã yêu cầu dừng khẩn cấp.")
    serial_mgr.interrupt_arm()
    if pick_test_state["running"]:
        pick_test_state.update(running=False, state="stopped", message="Đã dừng khẩn cấp chu trình thử gắp thả.")
    ok = pick_controller.stop("Đã dừng khẩn cấp.") if pick_controller.active else serial_mgr.send("STOP")
    return {"ok": ok, "action": "EMERGENCY_STOP"}


@_station.post("/api/belt/start")
async def belt_start():
    require_manual()
    return {"ok": serial_mgr.send("BELT:START")}


@_station.post("/api/belt/stop")
async def belt_stop():
    require_manual()
    return {"ok": serial_mgr.send("BELT:STOP")}


@_station.post("/api/belt/dir/{direction}")
async def belt_dir(direction: str):
    require_manual()
    d = direction.upper()
    if d not in ("FWD", "REV"):
        return JSONResponse({"ok": False, "error": "Invalid direction"}, status_code=400)
    return {"ok": serial_mgr.send(f"BELT:DIR:{d}")}


@_station.post("/api/belt/speed")
async def belt_speed(req: SpeedReq):
    require_manual()
    pct = max(0, min(100, req.speed_pct))
    return {"ok": serial_mgr.send(f"BELT:SPEED:{pct}")}


@_station.post("/api/arm/home")
async def arm_home():
    async with arm_session():
        return {"ok": True, "pose": await read_home_pose()}


@_station.post("/api/arm/servo")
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


@_station.get("/api/arm/setup")
def get_arm_setup():
    return arm_setup_from_disk()


@_station.post("/api/arm/geometry")
async def set_arm_geometry(geometry: ArmGeometry):
    require_manual()
    setup = arm_setup_from_disk()
    setup.geometry = geometry
    save_arm_setup(setup)
    return setup


@_station.post("/api/arm/position")
async def arm_position():
    async with arm_session():
        pose = await serial_mgr.read_pose()
        geometry = arm_setup_from_disk().geometry
        return {"pose": pose, "xyz": geometry.forward(pose) if geometry else None}


@_station.post("/api/arm/jog")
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


@_station.post("/api/arm/joint")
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


@_station.post("/api/arm/gripper")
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


@_station.post("/api/line/grip/{action}")
async def line_grip(action: str):
    # Use the same movement interlocks and calibrated angles as the console.
    if action not in ("open", "close"):
        raise HTTPException(400, "Chỉ cho phép mở hoặc đóng kẹp.")
    result = await arm_gripper(GripRequest(action=action))
    return {"ok": True, "pose": result["pose"]}


def _validate_slot(slot: int) -> int:
    if slot not in (0, 1):
        raise HTTPException(404, "Camera chỉ hỗ trợ slot 0 (Camera 1) hoặc 1 (Camera 2).")
    return slot


@_station.get("/api/pick/setup")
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


@_station.post("/api/pick/setup")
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
    return _timestamped_snapshot(slot)[:3]


def _timestamped_snapshot(slot: int):
    slot = _validate_slot(slot)
    uid = dual_cam.uids[slot]
    jpeg, frame_time = dual_cam.latest_frame(slot)
    if not uid or jpeg is None or time.time() - frame_time > 2:
        raise HTTPException(409, f"Camera {slot + 1} chưa có khung hình mới.")
    image = decode_jpeg(jpeg)
    if image is None:
        raise HTTPException(409, f"Không đọc được khung hình Camera {slot + 1}.")
    return uid, jpeg, image, frame_time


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


@_station.post("/api/pick/background")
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
    keep_contour: bool = False,
) -> dict[str, Any]:
    setup = pick_setup_from_disk(uid) if calibrated else None
    if setup is not None and setup.camera_uid == uid and detector != "yolo":
        vision = PickVision(setup)
        found = vision.locate(image, allow_multiple=allow_multiple, select_index=select_index)
        parcel = found.get("parcel") if keep_contour else found.pop("parcel", None)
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
    parcel = found.get("parcel") if keep_contour else found.pop("parcel", None)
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


@_station.get("/api/pick/frame")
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


@_station.get("/api/pick/live")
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


@_station.post("/api/pick/pose")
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


@_station.get("/api/pick/samples")
def list_pick_samples():
    store = SampleStore(PICK_SAMPLE_DB)
    return {"points": store.points(), "routes": effective_routes(store)}


@_station.post("/api/pick/samples/capture")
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


@_station.post("/api/pick/samples/{key}/above")
async def get_sample_above(key: str):
    async with arm_session() as stop_id:
        draft, _ = active_sample_draft(key)
        pose = await serial_mgr.read_pose()
        check_arm_session(stop_id)
        draft.above_pose = pose
        return {"above_pose": pose}


@_station.post("/api/pick/samples/{key}/save")
async def save_pick_sample(key: str):
    async with arm_session() as stop_id:
        draft, grip_photo = active_sample_draft(key)
        pose = await serial_mgr.read_pose()
        check_arm_session(stop_id)
        store = SampleStore(PICK_SAMPLE_DB)
        store.save(draft, pose, grip_photo, time.time())
        del sample_drafts[key]
        return {"id": key, "center_px": draft.center_px, "pose": pose, "above_pose": draft.above_pose}


@_station.get("/api/pick/samples/{key}/image")
def get_sample_image(key: str, at_grip: bool = False):
    jpeg = SampleStore(PICK_SAMPLE_DB).photo(key, at_grip)
    if jpeg is None:
        raise HTTPException(404, "Không tìm thấy ảnh điểm mẫu.")
    return Response(jpeg, media_type="image/jpeg")


@_station.delete("/api/pick/samples/{key}")
async def delete_pick_sample(key: str):
    require_manual()
    if not SampleStore(PICK_SAMPLE_DB).delete(key):
        raise HTTPException(404, "Không tìm thấy điểm mẫu.")
    return {"ok": True}


@_station.post("/api/pick/samples/route/{name}")
async def save_sample_route(name: str):
    if name not in ROUTE_NAMES:
        raise HTTPException(400, "Tư thế không hợp lệ.")
    async with arm_session() as stop_id:
        pose = await serial_mgr.read_pose()
        check_arm_session(stop_id)
        SampleStore(PICK_SAMPLE_DB).save_route(name, pose)
        return {"pose": pose}


@_station.get("/api/pick/samples/preview")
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
    """Use synchronized firmware motion when available, with segmented moves for legacy boards."""
    if len(target_pose) != 6 or any(not (0 <= int(a) <= 180) for a in target_pose):
        raise ValueError("Tư thế mục tiêu phải gồm 6 góc từ 0° đến 180°.")
    goal = [int(a) for a in target_pose]
    current = await serial_mgr.read_pose()
    check_arm_session(stop_id)

    # 1. Move arm joints smoothly while belt stays STOPPED.
    # When firmware supports ARM:SMOOTH, send ONE continuous synchronized quintic S-curve (no 14° stop-start jerks!).
    if getattr(serial_mgr, "arm_smooth_ready", False) and current[:5] != goal[:5]:
        check_arm_session(stop_id)
        waypoint = goal[:5] + [current[5]]
        cmd = "ARM:SMOOTH:" + ",".join(map(str, waypoint))
        try:
            current = await serial_mgr.read_pose(cmd, "ARM:DONE:", waypoint, timeout=12)
        except ValueError:
            serial_mgr.send("STOP")
            raise
    else:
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


@_station.post("/api/pick/move-pose")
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
    uid = dual_cam.uids[slot]
    automatic = req.zone == "AUTO"
    zone = req.zone
    for index in range(2 if automatic else 1):
        jpeg, stamp, detail = dual_cam.paired_frame(slot)
        image = decode_jpeg(jpeg) if jpeg else None
        if not uid or dual_cam.uids[slot] != uid or image is None or time.time() - stamp > 2:
            raise HTTPException(409, "Camera đã đổi hoặc mất hình.")
        found = _locate_on_image(
            uid, image, calibrated=(req.mode == "calibrated"), detector=req.detector,
            allow_multiple=True, select_index=req.select_index, decode_zone=False, keep_contour=automatic,
        )
        if found.get("status") != "located":
            raise HTTPException(409, f"Chưa định vị được vật trên Camera {slot + 1} ({found.get('status')}).")
        if not automatic:
            break
        contour = found.pop("parcel", None)
        if contour is None:
            raise HTTPException(409, "Không xác định được vùng tem trên kiện.")
        if index and (stamp <= first_stamp or not stable_target(previous, found, image.shape[1])):
            raise HTTPException(409, "Cần hai ảnh mới của cùng một kiện đứng yên.")
        try:
            reading = read_zone(image, contour, detail)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        if reading is None or time.time() - stamp > .8 or dual_cam.uids[slot] != uid:
            raise HTTPException(409, "Chưa xác nhận được mã trên ảnh mới.")
        if not index:
            previous, first_stamp, first_reading = found, stamp, reading
            time.sleep(.12)
        elif reading != first_reading:
            raise HTTPException(409, "Mã trên hai ảnh không trùng nhau.")
        else:
            from backend.app.ai.decoder import parse_parcel_payload
            found["zone"] = zone = reading[0]
            found["tracking_code"] = parse_parcel_payload(reading[1]).tracking_code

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


async def plan_taught_cycle(slot: int):
    """One stationary cycle, using the same camera checks and trajectory as IR Auto."""
    slot = _validate_slot(slot)
    uid = dual_cam.uids[slot]
    store = TeachStore(TEACH_DB)
    group = "Mặc định"
    vision = TaughtLine(uid, store.reference(group), store.mapping(uid, (640, 480), group).points, store=store)
    previous = None
    for frame_index in range(2):
        jpeg, stamp, detail = dual_cam.paired_frame(slot)
        if not jpeg or time.time() - stamp > .6 or dual_cam.uids[slot] != uid:
            raise ValueError("Camera đã đổi hoặc mất hình.")
        image = decode_jpeg(jpeg)
        found = await asyncio.to_thread(vision.locate, image)
        if found["status"] != "located":
            raise ValueError(found.get("message") or "Cần đúng một trụ tím trong ảnh.")
        if previous is None:
            previous, first_stamp = found, stamp
        elif stamp <= first_stamp or not stable_target(previous, found, 640):
            raise ValueError("Tâm vật chưa ổn định qua hai ảnh mới.")
        reading = await asyncio.to_thread(read_zone, image, found.pop("parcel"), detail)
        if reading is None:
            raise ValueError("Chưa đọc được mã trên cả hai ảnh. Kiểm tra tem.")
        if frame_index == 0:
            first_reading = reading
            await asyncio.sleep(.12)
        elif first_reading != reading:
            raise ValueError("Mã trên hai ảnh không trùng nhau. Kiểm tra tem.")
    found = vision.combine(previous, found)
    prediction = vision.check_position(found)
    zone = reading[0]
    poses = vision.steps(found, zone)
    if time.time() - stamp > .8 or dual_cam.uids[slot] != uid:
        raise ValueError("Ảnh quá cũ hoặc camera đã đổi.")
    labels = ("Mở kẹp", "Tiếp cận", "Hạ kẹp", "Gắp", "Nâng", "Nâng tới điểm trung chuyển",
              "Quay tới điểm thả", "Hạ vật", "Thả", "Mở rộng kẹp", "Nâng kẹp", "Quay về", "HOME")
    steps = [dict(index=i, label=label, pose=pose)
             for i, (label, pose) in enumerate(zip(labels, poses, strict=True), 1)]
    return dict(slot=slot, camera_uid=uid, zone=zone, target={"center_px": found["center_px"]},
                prediction=prediction, transit_pose=vision.HOME, steps=steps)


@_station.post("/api/pick/test-cycle")
async def run_pick_test_cycle(req: PickTestReq):
    """Preview or execute one pick and place with the belt stopped."""
    if req.mode != "taught":
        plan = await asyncio.to_thread(_plan_single_pick_cycle, req)
        if req.dry_run:
            return {"ok": True, "dry_run": True, **plan}

    async with arm_session() as stop_id:
        if req.mode == "taught":
            if serial_mgr.arm_capability != "ready" or await serial_mgr.read_pose() != TaughtLine.HOME:
                raise ValueError("Cần ESP32 sẵn sàng và tay ở HOME.")
            plan = await plan_taught_cycle(req.slot)
            check_arm_session(stop_id)
            if req.dry_run:
                return {"ok": True, "dry_run": True, **plan}
        steps = plan["steps"]
        destination = "điểm thả chung" if req.mode == "taught" else "khay " + plan["zone"]
        pick_test_state.update(
            running=True,
            state="running",
            message=f"Bắt đầu chu trình test gắp thả tới {destination}.",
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
                check_arm_session(stop_id)
                if req.mode == "taught" and dual_cam.uids[plan["slot"]] != plan["camera_uid"]:
                    raise ValueError("Camera đã đổi. Dừng thử gắp.")
                pick_test_state.update(
                    step=item["index"],
                    step_label=item["label"],
                    message=f"Bước {item['index']}/{len(steps)}: {item['label']}",
                )
                await move_arm_smoothly(item["pose"], stop_id)
                await asyncio.sleep(0.15)
            check_arm_session(stop_id)
            pick_test_state.update(
                running=False,
                state="done",
                message=f"Hoàn tất chu trình gắp thả tới {destination}.",
            )
            return {"ok": True, "dry_run": False, **plan}
        except ValueError as exc:
            pick_test_state.update(
                running=False,
                state="fault",
                message=str(exc),
            )
            raise


@_station.get("/api/pick/test-status")
def get_pick_test_status():
    return {
        "pick_test": pick_test_state,
        "pick_auto": pick_controller.status(),
    }


@_station.post("/api/pick/auto/camera-trial")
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


@_station.post("/api/pick/auto/start")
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


@_station.post("/api/pick/auto/stop")
async def stop_auto_pick():
    serial_mgr.interrupt_arm()
    pick_controller.stop()
    return pick_controller.status()


@_station.get("/api/pick/auto/status")
def get_auto_pick_status():
    return pick_controller.status()


def _run_detach_on_slot(
    slot: int,
    image: np.ndarray,
    *,
    frame_time: float,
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
    req_confirm = max(2, min(5, confirm_reads))
    req_attempts = max(req_confirm, min(15, max_attempts))
    result = analyze_detach_frame(
        image,
        belt_vision=belt_vis,
        pick_setup=setup,
        detector=detector,
        tracker=tracker,
        frame_time=frame_time,
        rescue_crop=rescue_crop,
        confirm_reads=req_confirm,
        max_attempts=req_attempts,
    )
    result["slot"] = slot
    result["camera_uid"] = uid
    return result


@_station.get("/api/detach/live")
def detach_live(
    slot: int = 0,
    detector: Literal["hybrid", "yolo", "background"] = "hybrid",
    after: float | None = None,
    use_tracker: bool = True,
    rescue_crop: bool = True,
    confirm_reads: int = 2,
    max_attempts: int = 5,
    overlay_only: bool = False,
):
    slot = _validate_slot(slot)
    uid = dual_cam.uids[slot]
    jpeg, timestamp = dual_cam.latest_frame(slot)
    if jpeg is None or time.time() - timestamp > 2.0:
        return {"status": "offline", "slot": slot, "camera_uid": dual_cam.uids[slot]}
    if after is not None and after == timestamp:
        return {"status": "unchanged", "slot": slot, "frame_time": timestamp}
    image = decode_jpeg(jpeg)
    if image is None:
        return {"status": "offline", "slot": slot, "camera_uid": dual_cam.uids[slot]}
    if overlay_only:
        overlay = line_overlay(image)
        if uid != dual_cam.uids[slot] or time.time() - timestamp > .65:
            return {"status": "offline", "slot": slot, "camera_uid": uid}
        return {**overlay, "slot": slot, "frame_time": timestamp, "camera_uid": uid}
    result = _run_detach_on_slot(
        slot,
        image,
        detector=detector,
        use_tracker=use_tracker,
        frame_time=timestamp,
        rescue_crop=rescue_crop,
        confirm_reads=confirm_reads,
        max_attempts=max_attempts,
    )
    result["frame_time"] = timestamp
    return result


@_station.get("/api/detach/snapshot")
def detach_snapshot(
    slot: int = 0,
    detector: Literal["hybrid", "yolo", "background"] = "hybrid",
    use_tracker: bool = True,
    rescue_crop: bool = True,
    confirm_reads: int = 2,
    max_attempts: int = 5,
):
    slot = _validate_slot(slot)
    uid, jpeg, image, timestamp = _timestamped_snapshot(slot)
    result = _run_detach_on_slot(
        slot,
        image,
        detector=detector,
        use_tracker=use_tracker,
        frame_time=timestamp,
        rescue_crop=rescue_crop,
        confirm_reads=confirm_reads,
        max_attempts=max_attempts,
    )
    result["camera_uid"] = uid
    result["jpeg"] = base64.b64encode(jpeg).decode("ascii")
    return result


@_station.post("/api/detach/rescan/{track_id}")
def detach_rescan(track_id: int, slot: int = 0):
    slot = _validate_slot(slot)
    if not detach_trackers[slot].rescan(track_id):
        raise HTTPException(404, f"Không tìm thấy track #{track_id} trên Camera {slot + 1}.")
    return {"ok": True, "slot": slot, "track_id": track_id}


@_station.post("/api/detach/reset")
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


@_station.get("/api/detach-train/list")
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


@_station.post("/api/detach-train/capture")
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


@_station.get("/api/detach-train/image/{item_id}")
def detach_train_image(item_id: str):
    jpeg = capture_store().read_image(item_id)
    if jpeg is None:
        raise HTTPException(404, "Không tìm thấy ảnh đã chụp.")
    return Response(jpeg, media_type="image/jpeg")


@_station.delete("/api/detach-train/item/{item_id}")
def detach_train_delete(item_id: str):
    store = capture_store()
    if not store.delete_item(item_id):
        raise HTTPException(404, "Không tìm thấy ảnh cần xóa.")
    return {"ok": True, "counts": store.list_items(limit=1)["counts"]}


@_station.delete("/api/detach-train/clear")
def detach_train_clear(category: str | None = None, camera_tag: str | None = None):
    store = capture_store()
    removed = store.clear(category=category or None, camera_tag=camera_tag or None)
    return {"ok": True, "removed": removed, "counts": store.list_items(limit=1)["counts"]}


def mjpeg_generator(slot_id: int, session_valid=None):
    cond = dual_cam._conds[slot_id]
    last_sent = -1
    check_at = 0
    while True:
        if session_valid and time.monotonic() >= check_at:
            if not session_valid():
                return
            check_at = time.monotonic() + 2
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


@_station.get("/api/cam/{slot_id}/stream")
async def cam_stream(slot_id: int, request: Request):
    if slot_id not in (0, 1):
        return JSONResponse({"ok": False, "error": "Invalid camera slot"}, status_code=404)
    return StreamingResponse(
        mjpeg_generator(slot_id, request.scope.get("station_session")),
        media_type="multipart/x-mixed-replace; boundary=frame",
    )


@_station.websocket("/ws/logs")
async def ws_logs(ws: WebSocket):
    await ws.accept()
    serial_mgr._ws_clients.add(ws)
    try:
        await ws.send_json({
            "type": "init",
            "logs": list(serial_mgr.logs)[-100:],
            "status": serial_mgr.status(),
        })
        valid = ws.scope.get("station_session")
        while not valid or await asyncio.to_thread(valid):
            try:
                await asyncio.wait_for(ws.receive_text(), timeout=2)
            except asyncio.TimeoutError:
                continue
        await ws.close(code=1008)
    except WebSocketDisconnect:
        pass
    finally:
        serial_mgr._ws_clients.discard(ws)


def mobile_snapshot():
    online = serial_mgr.connected and time.time() - serial_mgr.last_uart_report < 5
    return {
        "online": online,
        "belt": serial_mgr.belt_state if online else "UNKNOWN",
        "observing": batch_scan.active,
        "storage_error": bool(event_writer and event_writer.failed),
        "counts": dict(batch_scan.zone_counts),
        "recent": list(batch_scan.recent),
    }


def create_service(port, *, local_dashboard=False):
    from test_server.mobile_auth import Accounts
    from test_server.mobile_view import mobile_app
    global parcel_history
    accounts = Accounts()
    handoff = accounts.provision()
    if handoff:
        print("Tệp bàn giao mật khẩu cá nhân:", handoff)
    if not any(role == "admin" for _, role in accounts.list_users()):
        raise RuntimeError("Chạy quan_ly_mobile.bat để tạo tài khoản chủ quản.")
    parcel_history = ParcelHistory()
    return mobile_app(_station, mobile_snapshot, port, accounts=accounts, history=parcel_history,
                      local_dashboard=local_dashboard)


# External ASGI deployments may sit behind a proxy. Require login there.
_service = None


async def app(scope, receive, send):
    global _service
    if _service is None:
        _service = create_service(int(os.environ.get("TEST_SERVER_PORT", "8099")))
    await _service(scope, receive, send)


if __name__ == "__main__":
    import uvicorn
    from test_server.mobile_tls import certificate
    from test_server.mobile_view import addresses, print_mobile_urls

    port = int(os.environ.get("TEST_SERVER_PORT", "8099"))
    mobile = os.environ.get("HTTM_MOBILE") == "1"
    cert, key = certificate(addresses() if mobile else [])
    if mobile:
        print_mobile_urls(port)
    local_dashboard = os.environ.get("HTTM_REQUIRE_LOGIN", "0") == "0"
    if local_dashboard:
        print(f"Dashboard toàn quyền tại máy chủ: https://127.0.0.1:{port}/")
    uvicorn.run(create_service(port, local_dashboard=local_dashboard), host="0.0.0.0" if mobile else "127.0.0.1",
                port=port, timeout_graceful_shutdown=3,
                proxy_headers=False, ssl_certfile=cert, ssl_keyfile=key)
