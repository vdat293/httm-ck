"""Module giao tiếp UART với ESP32-S3 theo giao thức trong robot_teaching_web.ino.

Hỗ trợ 2 chế độ:
- Real Mode (mock_mode=False): Giao tiếp trực tiếp qua cổng Serial (115200 baud).
- Mock Mode (mock_mode=True): Giả lập toàn bộ phản hồi ESP32 để test khi chưa cắm mạch.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

try:
    import serial
except ImportError:  # pragma: no cover
    serial = None  # type: ignore

logger = logging.getLogger(__name__)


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
        self._serial: Any = None
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._reader_thread: threading.Thread | None = None
        self._callbacks: list[Callable[[str], None]] = []
        self._logs: deque[dict[str, Any]] = deque(maxlen=100)

    def add_event_callback(self, callback: Callable[[str], None]) -> None:
        self._callbacks.append(callback)

    def get_logs(self, limit: int = 30) -> list[dict[str, Any]]:
        return list(self._logs)[-limit:]

    def _record_log(self, direction: str, message: str) -> None:
        self._logs.append(
            {
                "ts": time.time(),
                "dir": direction,
                "msg": message,
            }
        )

    def connect(self) -> bool:
        """Mở kết nối Serial thật hoặc khởi động chế độ giả lập."""
        with self._lock:
            if self.state.mock_mode:
                self.state.connected = True
                self._emit_rx("READY")
                return True

            if serial is None:
                raise RuntimeError("Thư viện pyserial chưa được cài đặt.")

            try:
                self._serial = serial.Serial(
                    port=self.state.port,
                    baudrate=self.state.baudrate,
                    timeout=self._timeout,
                )
                self.state.connected = True
                self._stop_event.clear()
                self._reader_thread = threading.Thread(
                    target=self._read_loop, name="esp32-uart-reader", daemon=True
                )
                self._reader_thread.start()
                return True
            except Exception as exc:
                logger.warning("Không thể mở cổng %s (%s). Chuyển sang trạng thái chưa kết nối.", self.state.port, exc)
                self.state.connected = False
                return False

    def disconnect(self) -> None:
        with self._lock:
            self._stop_event.set()
            if self._serial is not None:
                try:
                    self._serial.close()
                except Exception:
                    pass
                self._serial = None
            self.state.connected = False

    def _read_loop(self) -> None:
        while not self._stop_event.is_set() and self._serial is not None:
            try:
                raw = self._serial.readline()
                if not raw:
                    continue
                line = raw.decode("utf-8", errors="replace").strip()
                if line:
                    self._emit_rx(line)
            except Exception as exc:
                logger.error("Lỗi đọc UART ESP32: %s", exc)
                time.sleep(0.2)

    def _emit_rx(self, line: str) -> None:
        self.state.last_rx = line
        self._record_log("RX", line)

        if line == "SENSOR:BLOCK":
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
                    self.state.servo_angles = [int(float(v)) for v in parts]
                except ValueError:
                    pass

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

    def send_command(self, command: str) -> str:
        """Gửi 1 dòng lệnh xuống ESP32 (tự thêm \\n) và trả về phản hồi trong chế độ mock."""
        cmd = command.strip()
        if not cmd:
            raise ValueError("Lệnh UART không được rỗng.")

        with self._lock:
            self.state.last_tx = cmd
            self._record_log("TX", cmd)

            if self.state.mock_mode:
                return self._handle_mock_command(cmd)

            if not self.state.connected or self._serial is None:
                raise RuntimeError("ESP32 chưa kết nối. Hãy kiểm tra cổng Serial hoặc bật esp32_mock_mode.")

            self._serial.write((cmd + "\n").encode("utf-8"))
            self._serial.flush()
            return "SENT"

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
        if direction:
            self.send_command(f"BELT:DIR:{direction.upper()}")
        if speed_pct is not None:
            self.send_command(f"BELT:SPEED:{speed_pct}")
        act = action.upper()
        if act == "START":
            return self.send_command("BELT:START")
        if act == "STOP":
            return self.send_command("BELT:STOP")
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
