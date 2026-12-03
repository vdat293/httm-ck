"""ESP32-S3 device state and correlated sorting commands over UART."""

from __future__ import annotations

import logging
import threading
import time
from uuid import uuid4
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from queue import Empty, SimpleQueue
from typing import Any

from .serial_transport import SerialTransport

logger = logging.getLogger(__name__)
ACK_TIMEOUT = 3.0
RUN_TIMEOUT = 155.0
LINK_TIMEOUT = 5.0


@dataclass
class ESP32State:
    connected: bool = False
    mock_mode: bool = True
    port: str = ""
    baudrate: int = 115200
    belt_state: str = "STOPPED"  # RUNNING | STOPPED
    belt_dir: str = "FWD"  # FWD | REV
    belt_speed_pct: int = 75
    belt_rpm: float = 0.0
    sensor_blocked: bool = False
    servo_angles: list[int] = field(default_factory=lambda: [77, 77, 100, 78, 90, 90])
    last_rx: str | None = None
    last_tx: str | None = None


@dataclass
class PendingRun:
    command_id: str
    on_result: Callable[[str], None]
    deadline: float
    acknowledged: bool = False


class ESP32SerialClient:
    """Client UART bất đồng bộ nhẹ (thread nền) kèm chế độ giả lập cho ESP32-S3."""

    def __init__(
        self,
        port: str,
        baudrate: int = 115200,
        timeout: float = 1.0,
        mock_mode: bool = True,
    ) -> None:
        self.state = ESP32State(
            connected=False,
            mock_mode=mock_mode,
            port=port,
            baudrate=baudrate,
        )
        self._timeout = timeout
        self._lock = threading.RLock()
        self._transport = SerialTransport(self._receive_line, self._link_lost)
        self._callbacks: list[Callable[[str], None]] = []
        self._logs: deque[dict[str, Any]] = deque(maxlen=100)
        self._reset_sync()
        self._retry_at = 0.0
        self._pending_run: PendingRun | None = None
        self._run_results: SimpleQueue[tuple[PendingRun, str]] = SimpleQueue()
        self.last_run: dict[str, str] | None = None

    def _reset_sync(self) -> None:
        self._sync_needed = True
        self._pong = False
        self._stopped = False
        self._pose_seen = False
        self._link_pong = False
        self._last_rx_at = 0.0
        self.protocol: int | None = None
        self.state.belt_state = "UNKNOWN"
        self.state.belt_rpm = 0.0
        self.state.sensor_blocked = False

    @property
    def ready(self) -> bool:
        return self.state.connected and (
            self.state.mock_mode
            or (not self._sync_needed and self._pong and self._stopped and self._pose_seen
                and (self.protocol == 1 or self._link_pong)
                and time.monotonic() - self._last_rx_at < LINK_TIMEOUT)
        )

    def add_event_callback(self, callback: Callable[[str], None]) -> None:
        self._callbacks.append(callback)

    def get_logs(self, limit: int = 30) -> list[dict[str, Any]]:
        return list(self._logs.copy())[-limit:]

    def _record_log(self, direction: str, message: str) -> None:
        self._logs.append(
            {
                "ts": time.time(),
                "dir": direction,
                "msg": message,
            }
        )

    def connect(self) -> bool:
        with self._lock:
            if self.state.connected:
                return True
            if self.state.mock_mode:
                self.state.belt_state = "STOPPED"
                self.state.connected = True
                self._emit_rx("READY")
                return True

            self._reset_sync()
            self._retry_at = time.monotonic() + 3
            try:
                self._transport.open(self.state.port, self.state.baudrate, self._timeout)
            except (OSError, RuntimeError) as exc:
                self._record_log("ERR", str(exc))
                return False
            self.state.connected = True
            self._last_rx_at = time.monotonic()
            return True

    def disconnect(self) -> None:
        with self._lock:
            if self.state.connected and not self.state.mock_mode:
                try:
                    self._transport.write("STOP")
                except RuntimeError:
                    pass
            self._transport.close()
            self.state.connected = False
            self._reset_sync()
        self._finish_run("ERROR:DISCONNECTED")

    def _link_lost(self, error: Exception) -> None:
        with self._lock:
            if self._transport.handle is not None:
                return
            self.state.connected = False
            self._reset_sync()
            self._record_log("ERR", str(error))
        self._finish_run("ERROR:LINK_LOST")

    def _receive_line(self, handle, line: str) -> None:
        with self._lock:
            if self._transport.handle is handle:
                self._emit_rx(line)

    def service(self) -> None:
        """Keep the port synchronized and expire commands without replaying motion."""
        if self.state.mock_mode:
            return
        now = time.monotonic()
        with self._lock:
            if not self.state.connected and (now < self._retry_at or not self.connect()):
                return
            if now - self._last_rx_at >= LINK_TIMEOUT:
                self.disconnect()
                return
            run = self._pending_run
            if run is not None and now >= run.deadline:
                self._finish_run("ERROR:DONE_TIMEOUT" if run.acknowledged else "ERROR:ACK_TIMEOUT")
                self._sync_needed = True
            try:
                if self._sync_needed:
                    self._pong = self._stopped = self._pose_seen = self._link_pong = False
                    self._transport.write("STOP")
                    self._sync_needed = False
                self._transport.write("PING")
                if self.protocol is None:
                    self._transport.write("PROTO?")
                elif self.protocol == 2:
                    self._transport.write("LINK:PING")
                self._transport.write("BELT:STATUS")
                if not self._pose_seen:
                    self._transport.write("GETPOS")
            except RuntimeError:
                pass  # Transport loss already clears connection state and pending work.

    def _emit_rx(self, line: str) -> None:
        self.state.last_rx = line
        self._last_rx_at = time.monotonic()
        self._record_log("RX", line)

        if line == "READY" and not self.state.mock_mode:
            self._reset_sync()
            self._last_rx_at = time.monotonic()
            self._finish_run("ERROR:ESP32_RESET")
        elif line == "PONG":
            self._pong = True
        elif line == "LINK:PONG":
            self._link_pong = True
        elif line == "PROTO:2":
            self.protocol = 2
        elif line == "ERROR:UNKNOWN_CMD:PROTO?":
            self.protocol = 1
        elif line in {"LOG:EMERGENCY_STOP", "ERROR:LINK_LOST", "ERROR:SORT_LINK_LOST"}:
            self.state.belt_state = "STOPPED"
            self.state.belt_rpm = 0
            self._finish_run("ERROR:STOPPED")
            if line.startswith("ERROR:"):
                self._sync_needed = True
        elif line == "SENSOR:BLOCK":
            self.state.sensor_blocked = True
        elif line == "SORT:HELD_CAMERA":
            self.state.belt_state = "STOPPED"
            self.state.belt_rpm = 0.0
        elif line == "SENSOR:CLEAR":
            self.state.sensor_blocked = False
        elif line.startswith("BELT_STATUS:"):
            self._parse_belt_status(line)
        elif line.startswith("POS_CURRENT:"):
            parts = line.split(":", 1)[1].split(",")
            if len(parts) == 6:
                try:
                    pose = [int(v) for v in parts]
                    if all(0 <= angle <= 180 for angle in pose):
                        self.state.servo_angles = pose
                        self._pose_seen = True
                except ValueError:
                    pass
        elif self._pending_run is not None:
            kind, _, content = line.partition(":")
            command_id, _, reason = content.partition(":")
            if command_id == self._pending_run.command_id:
                if kind == "ACK" and not self._pending_run.acknowledged:
                    self._pending_run.deadline = time.monotonic() + RUN_TIMEOUT
                    self._pending_run.acknowledged = True
                    self.last_run = {"id": command_id, "reply": "ACK"}
                elif kind == "DONE" and self._pending_run.acknowledged:
                    self._finish_run("DONE")
                elif kind == "ERROR":
                    self._finish_run("ERROR:" + reason)

        for cb in list(self._callbacks):
            try:
                cb(line)
            except Exception as exc:
                logger.error("Lỗi trong callback xử lý sự kiện ESP32 (%s): %s", line, exc)

    def _parse_belt_status(self, line: str) -> None:
        # Format: BELT_STATUS:rpm=<r>,duty=<d>,state=<S>
        body = line.split(":", 1)[1]
        for kv in body.split(","):
            if "=" not in kv:
                continue
            k, v = kv.split("=", 1)
            k = k.strip()
            v = v.strip()
            if k == "rpm":
                try:
                    self.state.belt_rpm = float(v)
                except ValueError:
                    pass
            elif k == "state":
                self.state.belt_state = v
                if v == "STOPPED":
                    self._stopped = True

    def send_command(self, command: str) -> str:
        """Gửi 1 dòng lệnh xuống ESP32 (tự thêm \\n) và trả về phản hồi trong chế độ mock."""
        cmd = command.strip()
        if not cmd:
            raise ValueError("Lệnh UART không được rỗng.")

        with self._lock:
            if self.state.mock_mode:
                self.state.last_tx = cmd
                self._record_log("TX", cmd)
                return self._handle_mock_command(cmd)

            diagnostic = cmd in {"PING", "STOP", "BELT:STOP", "BELT:STATUS", "GETPOS"}
            if not diagnostic and not self.ready:
                raise RuntimeError("ESP32 chưa đồng bộ lại trạng thái.")
            if self._pending_run is not None:
                if cmd == "BELT:STOP":
                    cmd = "STOP"
                elif not diagnostic:
                    raise RuntimeError("ESP32 đang thực hiện một lệnh phân loại.")
            self._transport.write(cmd)
            self.state.last_tx = cmd
            self._record_log("TX", cmd)
            return "SENT"

    def start_tracked_run(self, steps: str, on_result: Callable[[str], None]) -> tuple[str | None, str]:
        with self._lock:
            if not self.ready:
                return None, "ERROR:NOT_READY"
            if self._pending_run is not None:
                return None, "ERROR:RUN_BUSY"
            if not self.state.mock_mode and self.protocol != 2:
                return None, "ERROR:FIRMWARE_PROTOCOL"
            command_id = uuid4().hex
            self._pending_run = PendingRun(command_id, on_result, time.monotonic() + ACK_TIMEOUT)
            self.last_run = {"id": command_id, "reply": "SENT"}
            if self.state.mock_mode:
                self._emit_rx("ACK:" + command_id)
                self._handle_mock_command("RUN:" + steps)
                self._emit_rx("DONE:" + command_id)
                return command_id, "DONE"
            try:
                command = f"RUNID:{command_id}:{steps}"
                self._transport.write(command)
                self.state.last_tx = command
                self._record_log("TX", command)
            except (RuntimeError, ValueError):
                self._finish_run("ERROR:WRITE")
                return None, "ERROR:WRITE"
            return command_id, "SENT"

    def _finish_run(self, reply: str) -> None:
        with self._lock:
            run, self._pending_run = self._pending_run, None
            if run is not None:
                self.last_run = {"id": run.command_id, "reply": reply}
        if run is not None:
            if self.state.mock_mode:
                self._save_run_result(run, reply)
            else:
                self._run_results.put((run, reply))

    def save_run_results(self) -> None:
        """Persist replies away from the serial I/O thread."""
        while True:
            try:
                run, reply = self._run_results.get_nowait()
            except Empty:
                return
            self._save_run_result(run, reply)

    @staticmethod
    def _save_run_result(run: PendingRun, reply: str) -> None:
        try:
            run.on_result(reply)
        except Exception:
            logger.exception("Không thể cập nhật kết quả UART của lệnh %s.", run.command_id)

    def _handle_mock_command(self, cmd: str) -> str:
        """Giả lập chính xác các lệnh chính trong robot_teaching_web.ino."""
        if cmd == "PING":
            self._emit_rx("PONG")
            return "PONG"

        if cmd == "HOME":
            self.state.servo_angles = [77, 77, 100, 78, 90, 90]
            self._emit_rx("POS_CURRENT:77,77,100,78,90,90")
            self._emit_rx("DONE")
            return "DONE"

        if cmd == "STOP":
            self.state.belt_state = "STOPPED"
            self.state.belt_rpm = 0.0
            self._emit_rx("LOG:EMERGENCY_STOP")
            return "STOPPED"

        if cmd in ("BELT:START", "CONVEYOR:ON"):
            self.state.belt_state = "RUNNING"
            self.state.belt_rpm = round(self.state.belt_speed_pct * 0.85, 1)
            reply = f"BELT_STATUS:rpm={self.state.belt_rpm},duty={int(self.state.belt_speed_pct * 2.4)},state=RUNNING"
            self._emit_rx(reply)
            return reply

        if cmd in ("BELT:STOP", "CONVEYOR:OFF"):
            self.state.belt_state = "STOPPED"
            self.state.belt_rpm = 0.0
            reply = "BELT_STATUS:rpm=0.0,duty=0,state=STOPPED"
            self._emit_rx(reply)
            return reply

        if cmd.startswith("BELT:SPEED:"):
            pct = max(0, min(100, int(cmd.split(":")[-1])))
            self.state.belt_speed_pct = pct
            if self.state.belt_state == "RUNNING":
                self.state.belt_rpm = round(pct * 0.85, 1)
            reply = f"BELT_STATUS:rpm={self.state.belt_rpm},duty={int(pct * 2.4)},state={self.state.belt_state}"
            self._emit_rx(reply)
            return reply

        if cmd.startswith("BELT:DIR:"):
            direction = cmd.split(":")[-1].upper()
            if direction not in ("FWD", "REV"):
                self._emit_rx("ERROR:INVALID_DIR")
                return "ERROR:INVALID_DIR"
            self.state.belt_dir = direction
            self._emit_rx(f"LOG:BELT_DIR={direction}")
            return f"LOG:BELT_DIR={direction}"

        if cmd == "BELT:STATUS":
            reply = f"BELT_STATUS:rpm={self.state.belt_rpm},duty={int(self.state.belt_speed_pct * 2.4) if self.state.belt_state == 'RUNNING' else 0},state={self.state.belt_state}"
            self._emit_rx(reply)
            return reply

        if cmd.startswith("SERVO:"):
            parts = cmd.split(":")
            if len(parts) == 3:
                sid, angle = int(parts[1]), int(parts[2])
                if 0 <= sid < 6 and 0 <= angle <= 180:
                    self.state.servo_angles[sid] = angle
                    pos_str = ",".join(str(a) for a in self.state.servo_angles)
                    self._emit_rx(f"POS_CURRENT:{pos_str}")
                    return f"POS_CURRENT:{pos_str}"
            self._emit_rx("ERROR:INVALID_SERVO")
            return "ERROR:INVALID_SERVO"

        if cmd.startswith("RUN:"):
            steps_raw = cmd.split(":", 1)[1].split("|")
            last_step = steps_raw[-1].split(",")
            if len(last_step) == 6:
                try:
                    self.state.servo_angles = [int(float(v)) for v in last_step]
                except ValueError:
                    pass
            self.state.belt_state = "RUNNING"
            self.state.belt_rpm = round(self.state.belt_speed_pct * 0.85, 1)
            self._emit_rx("DONE")
            return "DONE"

        if cmd in ("NO_DETECT", "RELEASE_OBJECT"):
            self.state.belt_state = "RUNNING"
            self.state.belt_rpm = round(self.state.belt_speed_pct * 0.85, 1)
            reply = f"BELT_STATUS:rpm={self.state.belt_rpm},duty={int(self.state.belt_speed_pct * 2.4)},state=RUNNING"
            self._emit_rx(reply)
            return reply

        self._emit_rx(f"LOG:ACK:{cmd}")
        return f"LOG:ACK:{cmd}"

    # --- Helper methods cao cấp ---

    def ping(self) -> str:
        return self.send_command("PING")

    def home(self) -> str:
        return self.send_command("HOME")

    def stop(self) -> str:
        return self.send_command("STOP")

    def set_belt(self, action: str, speed_pct: int | None = None, direction: str | None = None) -> str:
        act = action.upper()
        if act == "STOP":
            return self.send_command("BELT:STOP")
        if direction:
            self.send_command(f"BELT:DIR:{direction.upper()}")
        if speed_pct is not None:
            self.send_command(f"BELT:SPEED:{speed_pct}")
        if act == "START":
            return self.send_command("BELT:START")
        return self.send_command("BELT:STATUS")

    def set_servo(self, servo_id: int, angle: int) -> str:
        return self.send_command(f"SERVO:{servo_id}:{angle}")

    def run_sequence(self, steps_payload: str) -> str:
        return self.send_command(f"RUN:{steps_payload}")

    def simulate_detect(self) -> None:
        """Giả lập IR 1 phát hiện bưu kiện đi vào."""
        self._emit_rx("SENSOR:BLOCK")

    def status_dict(self) -> dict[str, Any]:
        return {
            "connected": self.state.connected,
            "ready": self.ready,
            "protocol": self.protocol,
            "last_run": self.last_run,
            "mock_mode": self.state.mock_mode,
            "port": self.state.port,
            "baudrate": self.state.baudrate,
            "belt_state": self.state.belt_state,
            "belt_dir": self.state.belt_dir,
            "belt_speed_pct": self.state.belt_speed_pct,
            "belt_rpm": self.state.belt_rpm,
            "sensor_blocked": self.state.sensor_blocked,
            "servo_angles": list(self.state.servo_angles),
            "last_tx": self.state.last_tx,
            "last_rx": self.state.last_rx,
        }
