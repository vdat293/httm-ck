"""Coordinate the automatic pick cycle on the FastAPI event loop."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable

from test_server.belt_detection import BeltVision
from test_server.pick_samples import SamplePickVision
from test_server.picking import PickVision, decode_jpeg, stable_target


logger = logging.getLogger(__name__)
SETTLE_SECONDS = 0.65
LOCATE_TIMEOUT_SECONDS = 5
PICK_TIMEOUT_SECONDS = 55  # Ten steps at up to 2.7 s of interpolation + 2 s pause each.
CAMERA_MAX_AGE = 0.8
TRIAL_TIMEOUT_SECONDS = 10

VISION_ERRORS = {
    "size_changed": "Độ phân giải camera đã đổi. Cần hiệu chuẩn lại.",
    "empty": "Không thấy vật trong vùng gắp.",
    "multiple": "Thấy nhiều vật trong vùng gắp.",
    "edge": "Vật chạm mép vùng gắp.",
    "partial": "Vật đang ở mép ảnh. Chờ thấy trọn vật.",
    "no_top": "Không xác định được một mặt nắp sáng.",
    "scene_changed": "Ảnh đã thay đổi nhiều. Kiểm tra camera và ảnh nền trống.",
}


class PickController:
    def __init__(self, send, connected, camera_uid, frame):
        self.send: Callable[[str], bool] = send
        self.connected = connected
        self.camera_uid = camera_uid
        self.frame = frame
        self.state = "idle"
        self.message = "Đang chờ bật chế độ tự động."
        self.target = None
        self.vision: PickVision | SamplePickVision | None = None
        self.heartbeat: asyncio.Task | None = None
        self.worker: asyncio.Task | None = None
        self.watcher: asyncio.Task | None = None
        self.camera_trial = False
        self.trial_stop_reason: str | None = None
        self.deadline = 0.0

    @property
    def active(self) -> bool:
        return self.vision is not None or self.camera_trial

    def status(self) -> dict:
        return {"state": self.state, "message": self.message, "target": self.target, "active": self.active}

    def start(self, vision: PickVision | SamplePickVision) -> None:
        if self.active:
            raise ValueError("Chế độ tự động đang chạy.")
        self.vision = vision
        self.target = None
        self.state, self.message = "arming", "Đang kiểm tra điểm trung chuyển với ESP32."
        self.deadline = time.monotonic() + 3
        transit = ",".join(map(str, vision.setup.poses["transit"]))
        if not self.send(f"SORT:ARM:{transit}"):
            self.stop("Không gửi được lệnh bật chế độ tự động.")
            raise ValueError(self.message)
        self.heartbeat = asyncio.create_task(self.keep_alive())

    def start_camera_trial(self, vision: BeltVision, found: dict) -> None:
        if self.active or not self.connected():
            raise ValueError("ESP32 chưa kết nối hoặc đang chạy chế độ tự động.")
        self.target = None
        if found["status"] == "multiple":
            raise ValueError("Vùng camera đang có nhiều vật. Chạy thử với từng vật.")
        if found["status"] not in {"located", "partial", "empty"}:
            raise ValueError("Khung hình đã thay đổi. Kiểm tra lại ảnh nền trống.")
        self.camera_trial = True
        if found["status"] == "located":
            self.stop_trial("Camera 1 đã thấy trọn vật. Giữ băng chuyền dừng.")
            return
        self.state, self.message = "trial", "Băng chuyền đang chạy. Chờ vật vào trọn khung camera."
        if not self.send("BELT:START"):
            self.stop("Không gửi được lệnh bật băng chuyền.")
            raise ValueError(self.message)
        self.watcher = asyncio.create_task(self.watch_camera(trial_vision=vision))

    def stop(self, fault: str | None = None, *, send_stop: bool = True) -> bool:
        self.vision = None
        self.camera_trial = False
        self.trial_stop_reason = None
        self.deadline = 0
        current = asyncio.current_task()
        for task in (self.heartbeat, self.worker, self.watcher):
            if task is not None and task is not current:
                task.cancel()
        self.heartbeat = self.worker = self.watcher = None
        self.state = "fault" if fault else "idle"
        self.message = fault or "Đã yêu cầu dừng cánh tay và băng chuyền."
        return self.send("STOP") if send_stop else True

    def stop_trial(self, message: str):
        self.trial_stop_reason = message
        self.state, self.message = "trial_stopping", message + " Đang chờ ESP32 xác nhận."
        if not self.send("BELT:STOP"):
            self.stop("Không gửi được lệnh dừng băng chuyền.")
            return
        current = asyncio.current_task()
        if self.watcher is not None and self.watcher is not current:
            self.watcher.cancel()
        self.watcher = asyncio.create_task(self.confirm_trial_stop(message))

    async def confirm_trial_stop(self, message: str):
        await asyncio.sleep(0.9)
        if self.state == "trial_stopping":
            self.stop(message + " ESP32 chưa xác nhận đã dừng.")

    async def keep_alive(self):
        while self.active:
            await asyncio.sleep(1)
            if not self.connected() or not self.send("SORT:PING"):
                self.stop("Mất liên lạc với ESP32.")
            elif self.deadline and time.monotonic() >= self.deadline:
                self.stop("ESP32 chưa xác nhận chu trình. Đã yêu cầu dừng.")

    def on_serial(self, line: str) -> None:
        if not self.active:
            return
        if self.camera_trial:
            if self.state == "trial_stopping" and line.startswith("BELT_STATUS:") and ",state=STOPPED" in line:
                reason = self.trial_stop_reason
                self.stop(send_stop=False)
                self.state, self.message = "holding", f"{reason} ESP32 xác nhận băng chuyền đã dừng."
                return
        if line == "DETECT" and self.state in {"trial", "waiting"}:
            # Older firmware can stop its motor locally on IR before the web acts.
            self.stop("ESP32 đã gửi DETECT trước khi Camera 1 yêu cầu dừng. Kiểm tra phiên bản firmware.",
                      send_stop=False)
            return
        if line.startswith("ERROR:"):
            reasons = {
                "ERROR:BELT_STALL": "Băng chuyền báo tốc độ gần 0 khi đang cấp lực. Kiểm tra băng chuyền và encoder.",
                "ERROR:SORT_TRANSIT": "Cánh tay cần ở đúng tư thế trung chuyển đã lưu.",
                "ERROR:SORT_BUSY": "ESP32 đang xử lý lệnh khác. Dừng hệ thống trước khi bật tự động.",
                "ERROR:DETECT_TIMEOUT": "ESP32 đã hết thời gian chờ định vị.",
                "ERROR:SORT_LINK_LOST": "ESP32 đã dừng vì mất liên lạc.",
                "ERROR:SORT_NO_HELD_OBJECT": "Cảm biến không còn thấy vật tại điểm dừng.",
            }
            self.stop(reasons.get(line, f"ESP32 báo lỗi ({line})."))
        elif line in {"READY", "LOG:EMERGENCY_STOP"}:
            self.stop("ESP32 đã khởi động lại hoặc nhận lệnh dừng.", send_stop=line == "READY")
        elif line == "SORT:READY" and self.state == "arming":
            self.state, self.message = "waiting", "Đang chờ vật vào trọn vùng gắp."
            self.deadline = 0
            self.watcher = asyncio.create_task(self.watch_camera())
        elif line == "SORT:HELD_CAMERA" and self.state == "requesting_hold":
            if self.watcher is not None:
                self.watcher.cancel()
            self.state, self.message = "locating", "Băng chuyền đã dừng. Đang định vị vật."
            self.deadline = time.monotonic() + 12
            self.worker = asyncio.create_task(self.locate_and_pick(self.vision))
        elif line == "SORT:DONE" and self.state == "picking":
            self.state, self.message = "waiting", "Đã chạy hết chuỗi gắp thả. Đang chờ vật tiếp theo."
            self.deadline = 0
            self.watcher = asyncio.create_task(self.watch_camera())

    async def watch_camera(self, *, trial_vision: BeltVision | None = None):
        trial = trial_vision is not None
        expected_state = "trial" if trial else "waiting"
        uid = self.camera_uid()
        vision = trial_vision if trial else self.vision
        started = time.monotonic()
        last_frame = 0.0
        seen = 0
        try:
            while self.state == expected_state:
                await asyncio.sleep(0.055)
                if not self.connected() or self.camera_uid() != uid:
                    self.stop("Mất kết nối ESP32 hoặc Camera 1 đã đổi.")
                    return
                if trial and time.monotonic() - started >= TRIAL_TIMEOUT_SECONDS:
                    self.stop_trial("Hết thời gian thử mà chưa xác nhận vật vào trọn khung.")
                    return
                jpeg, timestamp = self.frame()
                if jpeg is None or time.time() - timestamp > CAMERA_MAX_AGE:
                    self.stop("Camera 1 ngừng gửi ảnh. Đã yêu cầu dừng băng chuyền.")
                    return
                if timestamp <= last_frame:
                    continue
                last_frame = timestamp
                image = await asyncio.to_thread(decode_jpeg, jpeg)
                if image is None:
                    self.stop("Không đọc được ảnh Camera 1.")
                    return
                found = await asyncio.to_thread(vision.locate, image)
                if self.state != expected_state:
                    return
                if found["status"] in {"size_changed", "scene_changed"}:
                    self.stop("Ảnh Camera 1 đã thay đổi. Kiểm tra lại ảnh nền trước khi chạy tiếp.")
                    return
                seen = seen + 1 if found["status"] == "located" else 0
                if seen < 2:
                    continue
                if trial:
                    self.stop_trial("Camera 1 đã thấy trọn vật.")
                elif self.send("SORT:HOLD"):
                    self.state, self.message = "requesting_hold", "Camera 1 đã thấy trọn vật. Đang yêu cầu dừng."
                    self.deadline = time.monotonic() + 2
                else:
                    self.stop("Không gửi được lệnh dừng theo camera.")
                return
        except Exception:
            self.stop("Lỗi theo dõi Camera 1. Đã yêu cầu dừng băng chuyền.")
            logger.exception("Camera stop monitoring failed")

    async def locate_and_pick(self, vision: PickVision | SamplePickVision):
        try:
            # Let the conveyor coast to rest and require two independent post-stop frames.
            settle = time.time() + SETTLE_SECONDS
            deadline = time.monotonic() + LOCATE_TIMEOUT_SECONDS
            previous = None
            last_frame_time = settle
            problem = "Camera chưa có khung hình mới sau khi dừng."
            while time.monotonic() < deadline:
                await asyncio.sleep(0.08)
                if self.camera_uid() != vision.setup.camera_uid:
                    self.stop("Camera gắp đã thay đổi.")
                    return
                jpeg, frame_time = self.frame()
                if jpeg is None or frame_time < last_frame_time + 0.12:
                    continue
                last_frame_time = frame_time
                image = await asyncio.to_thread(decode_jpeg, jpeg)
                found = await asyncio.to_thread(vision.locate, image)
                if found["status"] in {"size_changed", "scene_changed"}:
                    self.stop(VISION_ERRORS[found["status"]])
                    return
                if found["status"] != "located":
                    problem = VISION_ERRORS[found["status"]]
                    previous = None
                    continue
                if previous is not None and stable_target(previous, found, vision.setup.frame_size[0]):
                    zone = await asyncio.to_thread(vision.zone_for, image, found.pop("parcel"))
                    if time.time() - frame_time > 1.5:
                        problem = "Khung hình định vị đã quá cũ."
                        previous = None
                        continue
                    if self.vision is not vision or self.state != "locating":
                        return
                    try:
                        sequence = vision.sequence(found, zone)
                    except ValueError as exc:
                        self.stop(str(exc))
                        return
                    if self.send(f"SORT:PICK:{sequence}"):
                        self.target = {**found, "zone": zone}
                        self.state, self.message = "picking", f"Đang chạy chuỗi gắp thả vào khay {zone}."
                        self.deadline = time.monotonic() + PICK_TIMEOUT_SECONDS
                    else:
                        self.stop("Không gửi được chuỗi gắp đến ESP32.")
                    return
                previous = found
                problem = "Vị trí gắp chưa ổn định giữa hai khung hình."
            self.stop(problem)
        except Exception:
            self.stop("Lỗi xử lý định vị. Xem log máy chủ.")
            logger.exception("Automatic picking failed")
